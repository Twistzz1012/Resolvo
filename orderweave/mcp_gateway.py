from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import ROOT_DIR


SERVER_MODULES = {
    "orders": "orderweave.mcp_servers.orders",
    "knowledge": "orderweave.mcp_servers.knowledge",
    "aftersales": "orderweave.mcp_servers.aftersales",
    "tickets": "orderweave.mcp_servers.tickets",
}
TRUSTED_PARAMS = {"trusted_actor_id", "trusted_session_id"}


class MCPGatewayError(Exception):
    pass


class MCPGateway:
    """Persistent stdio MCP client pool with trusted-context injection.

    The LLM sees tool schemas without trusted_* fields. The gateway rejects any
    attempt by the model to supply them, then injects values from the verified
    session context before calling the MCP server.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        now: str | None = None,
        timeout: float = 45.0,
        log_dir: str | Path | None = None,
        python: str | None = None,
    ):
        self.db_path = str(db_path)
        self.now = now
        self.timeout = timeout
        self.log_dir = Path(log_dir) if log_dir else ROOT_DIR / "var" / "mcp-logs"
        self.python = python or sys.executable
        self._stack = AsyncExitStack()
        self._sessions: dict[str, ClientSession] = {}
        self._log_files: list[Any] = []
        self._tools: dict[str, dict[str, Any]] = {}
        self._tool_server: dict[str, str] = {}
        self._started = False

    async def start(self) -> "MCPGateway":
        if self._started:
            return self
        self.log_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["ORDERWEAVE_DB"] = self.db_path
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if self.now:
            env["ORDERWEAVE_NOW"] = self.now
        env["PYTHONPATH"] = str(ROOT_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        for server_name, module in SERVER_MODULES.items():
            errlog_path = self.log_dir / f"{server_name}.log"
            errlog = open(errlog_path, "a", encoding="utf-8")
            self._log_files.append(errlog)
            params = StdioServerParameters(
                command=self.python,
                args=["-m", module],
                env=env,
                cwd=str(ROOT_DIR),
                encoding="utf-8",
                encoding_error_handler="replace",
            )
            read_stream, write_stream = await self._stack.enter_async_context(
                stdio_client(params, errlog=errlog)
            )
            session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            result = await session.list_tools()
            for tool in result.tools:
                schema = copy.deepcopy(tool.inputSchema or {"type": "object", "properties": {}})
                self._tools[tool.name] = {
                    "name": tool.name,
                    "description": tool.description or "",
                    "inputSchema": schema,
                    "annotations": tool.annotations.model_dump() if tool.annotations else None,
                }
                self._tool_server[tool.name] = server_name
            self._sessions[server_name] = session
        self._started = True
        return self

    async def close(self) -> None:
        try:
            await self._stack.aclose()
        finally:
            for f in self._log_files:
                try:
                    f.close()
                except Exception:
                    pass
        self._started = False

    async def __aenter__(self) -> "MCPGateway":
        return await self.start()

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    def tool_names(self) -> list[str]:
        return sorted(self._tools)

    def public_input_schema(self, tool_name: str) -> dict[str, Any]:
        schema = copy.deepcopy(self._tools[tool_name]["inputSchema"])
        props = schema.get("properties", {})
        for hidden in TRUSTED_PARAMS:
            props.pop(hidden, None)
        if "required" in schema:
            schema["required"] = [x for x in schema["required"] if x not in TRUSTED_PARAMS]
            if not schema["required"]:
                schema.pop("required")
        return schema

    def openai_tool(self, tool_name: str) -> dict[str, Any]:
        meta = self._tools[tool_name]
        return {
            "type": "function",
            "function": {
                "name": tool_name,
                "description": meta["description"],
                "parameters": self.public_input_schema(tool_name),
            },
        }

    async def call(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
        *,
        actor_customer_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        if tool_name not in self._tools:
            return {"ok": False, "error": {"code": "TOOL_NOT_FOUND", "message": f"没有名为 {tool_name} 的工具。"}}
        args = dict(arguments or {})
        schema = self._tools[tool_name]["inputSchema"]
        allowed_public = set(self.public_input_schema(tool_name).get("properties", {}))
        for key in args:
            if key in TRUSTED_PARAMS or key not in allowed_public:
                return {
                    "ok": False,
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": f"工具 {tool_name} 不接受参数 {key}。",
                    },
                }
        try:
            jsonschema.validate(args, self.public_input_schema(tool_name))
        except jsonschema.ValidationError as exc:
            return {
                "ok": False,
                "error": {"code": "INVALID_ARGUMENT", "message": f"工具参数校验失败：{exc.message}"},
            }
        full_args = dict(args)
        for hidden, value in (
            ("trusted_actor_id", actor_customer_id),
            ("trusted_session_id", session_id),
        ):
            if hidden in schema.get("properties", {}):
                full_args[hidden] = value
        session = self._sessions[self._tool_server[tool_name]]
        try:
            result = await asyncio.wait_for(
                session.call_tool(tool_name, full_args), timeout=self.timeout
            )
        except asyncio.TimeoutError:
            return {"ok": False, "error": {"code": "TOOL_TIMEOUT", "message": f"工具 {tool_name} 调用超时。"}}
        except Exception as exc:
            return {
                "ok": False,
                "error": {"code": "TOOL_TRANSPORT_ERROR", "message": f"工具调用失败：{type(exc).__name__}: {exc}"},
            }
        texts = []
        for block in getattr(result, "content", []) or []:
            text = getattr(block, "text", None)
            if text:
                texts.append(text)
        parsed: Any = None
        if texts:
            raw = "\n".join(texts)
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"ok": not bool(getattr(result, "isError", False)), "text": raw}
        if getattr(result, "isError", False):
            message = raw if texts else "MCP 服务返回错误。"
            return {"ok": False, "error": {"code": "TOOL_ERROR", "message": message}}
        if isinstance(parsed, dict):
            return parsed
        if parsed is None:
            return {"ok": True, "result": None}
        return {"ok": True, "result": parsed}


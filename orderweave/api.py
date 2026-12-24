from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import ROOT_DIR, Settings, get_settings
from .orchestrator import OrchestratorError, OrderWeaveOrchestrator
from .store import StateConflict, StoreError


logger = logging.getLogger("orderweave.api")
STATIC_DIR = Path(__file__).resolve().parent / "static"


class LoginRequest(BaseModel):
    phone: str = Field(min_length=3, max_length=30)
    code: str = Field(min_length=1, max_length=12)
    mode: Literal["multi", "single"] = "multi"


class MessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class ConfirmRequest(BaseModel):
    decision: Literal["confirm", "cancel"]


class OperatorReplyRequest(BaseModel):
    agent_name: str = Field(default="演示坐席", max_length=40)
    content: str = Field(min_length=1, max_length=2000)


class OperatorNameRequest(BaseModel):
    agent_name: str = Field(default="演示坐席", max_length=40)


def _orch(request: Request) -> OrderWeaveOrchestrator:
    orch = getattr(request.app.state, "orchestrator", None)
    if orch is None:
        raise HTTPException(status_code=503, detail="服务尚未启动。")
    return orch


def create_app(
    settings: Settings | None = None,
    *,
    orchestrator: OrderWeaveOrchestrator | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned = False
        if getattr(app.state, "orchestrator", None) is None:
            app.state.orchestrator = OrderWeaveOrchestrator(settings or get_settings())
            owned = True
        await app.state.orchestrator.start()
        try:
            yield
        finally:
            if owned:
                await app.state.orchestrator.stop()

    app = FastAPI(title="OrderWeave", version="0.1.0", lifespan=lifespan)
    if orchestrator is not None:
        app.state.orchestrator = orchestrator
    app.state.owns_orchestrator = False

    @app.exception_handler(OrchestratorError)
    async def orchestrator_error_handler(request: Request, exc: OrchestratorError):
        status = 401 if exc.code == "AUTH_FAILED" else (404 if exc.code in ("SESSION_NOT_FOUND", "CUSTOMER_NOT_FOUND", "TICKET_NOT_FOUND") else 400)
        return JSONResponse(status_code=status, content={"ok": False, "error": {"code": exc.code, "message": exc.message}})

    @app.exception_handler(StoreError)
    async def store_error_handler(request: Request, exc: StoreError):
        status = 404 if exc.code.endswith("NOT_FOUND") else 409
        return JSONResponse(status_code=status, content={"ok": False, "error": {"code": exc.code, "message": exc.message}})

    @app.exception_handler(StateConflict)
    async def state_conflict_handler(request: Request, exc: StateConflict):
        return JSONResponse(
            status_code=409,
            content={"ok": False, "error": {"code": "STATE_CONFLICT", "message": str(exc)}},
        )

    @app.get("/", include_in_schema=False)
    async def user_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/agent", include_in_schema=False)
    async def agent_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "agent.html")

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        orch = _orch(request)
        return {"ok": True, "service": "orderweave", "config": orch.settings.public_summary()}

    @app.get("/api/demo/customers")
    async def demo_customers(request: Request) -> dict[str, Any]:
        orch = _orch(request)
        customers = orch.list_demo_customers()
        return {
            "customers": [
                {"customer_id": c["customer_id"], "name": c["name"], "phone": c["phone"], "phone_masked": c["phone"][:3] + "****" + c["phone"][-4:], "demo_code": c["sms_code"]}
                for c in customers
            ],
            "note": "本地演示数据；演示验证码固定为 123456，不代表生产鉴权方案。",
        }

    @app.post("/api/auth/login")
    async def login(request: Request, body: LoginRequest) -> dict[str, Any]:
        orch = _orch(request)
        customer = orch.authenticate(body.phone, body.code)
        state = await orch.new_session(customer["customer_id"], body.mode)
        return {"ok": True, "customer": customer, "state": state.model_dump(), "snapshot": orch.snapshot(state.session_id)}

    @app.get("/api/sessions/{session_id}")
    async def session_snapshot(request: Request, session_id: str) -> dict[str, Any]:
        orch = _orch(request)
        try:
            snap = orch.snapshot(session_id)
        except StoreError as exc:
            raise OrchestratorError("SESSION_NOT_FOUND", exc.message) from exc
        return {"ok": True, **snap}

    @app.post("/api/sessions/{session_id}/messages")
    async def send_message(request: Request, session_id: str, body: MessageRequest) -> dict[str, Any]:
        orch = _orch(request)
        try:
            result = await orch.handle_user_message(session_id, body.content)
        except StoreError as exc:
            raise OrchestratorError("SESSION_NOT_FOUND", exc.message) from exc
        return {"ok": True, **result.model_dump()}

    @app.post("/api/sessions/{session_id}/confirm")
    async def confirm_action(request: Request, session_id: str, body: ConfirmRequest) -> dict[str, Any]:
        orch = _orch(request)
        text = "确认" if body.decision == "confirm" else "取消"
        try:
            result = await orch.handle_user_message(session_id, text)
        except StoreError as exc:
            raise OrchestratorError("SESSION_NOT_FOUND", exc.message) from exc
        return {"ok": True, **result.model_dump(), "snapshot": orch.snapshot(session_id)}

    @app.get("/api/sessions/{session_id}/trace")
    async def session_trace(request: Request, session_id: str) -> dict[str, Any]:
        orch = _orch(request)
        snap = orch.snapshot(session_id)
        return {"ok": True, "trace": snap["trace"], "pending_action": snap["pending_action"], "ticket": snap["ticket"], "state": snap["state"]}

    # ---------------- human operator console APIs ----------------

    @app.get("/api/agent/tickets")
    async def tickets(request: Request, status: str | None = Query(default=None)) -> dict[str, Any]:
        orch = _orch(request)
        if status not in (None, "open", "claimed", "resolved"):
            raise HTTPException(status_code=400, detail="status 不合法")
        return {"ok": True, "tickets": orch.list_tickets(status)}

    @app.get("/api/agent/tickets/{ticket_id}")
    async def ticket_detail(request: Request, ticket_id: str) -> dict[str, Any]:
        orch = _orch(request)
        return {"ok": True, "ticket": orch.ticket_detail(ticket_id)}

    @app.post("/api/agent/tickets/{ticket_id}/claim")
    async def ticket_claim(request: Request, ticket_id: str, body: OperatorNameRequest) -> dict[str, Any]:
        orch = _orch(request)
        return {"ok": True, "ticket": orch.operator_claim(ticket_id, body.agent_name)}

    @app.post("/api/agent/tickets/{ticket_id}/reply")
    async def ticket_reply(request: Request, ticket_id: str, body: OperatorReplyRequest) -> dict[str, Any]:
        orch = _orch(request)
        msg = await orch.operator_reply(ticket_id, body.agent_name, body.content)
        return {"ok": True, "message": msg, "ticket": orch.ticket_detail(ticket_id)}

    @app.post("/api/agent/tickets/{ticket_id}/resolve")
    async def ticket_resolve(request: Request, ticket_id: str, body: OperatorNameRequest) -> dict[str, Any]:
        orch = _orch(request)
        ticket = await orch.operator_resolve(ticket_id, body.agent_name)
        detail = orch.ticket_detail(ticket_id)
        return {"ok": True, "ticket": ticket, "session_state": orch.snapshot(detail["session_id"])["state"]}

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("ORDERWEAVE_HOST", "127.0.0.1"),
        port=int(os.environ.get("ORDERWEAVE_PORT", "8000")),
    )

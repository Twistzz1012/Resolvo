from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings
from .schemas import Intent, TriageResult, Usage


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    parse_error: str | None = None


@dataclass
class ModelReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None


@dataclass
class TriageOutcome:
    result: TriageResult
    usage: Usage = field(default_factory=Usage)
    raw: str | None = None


class ModelError(Exception):
    pass


class ChatModel(Protocol):
    name: str

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        meta: dict[str, Any] | None = None,
    ) -> ModelReply: ...

    async def triage(
        self,
        messages: list[dict[str, Any]],
        *,
        state: Any = None,
        meta: dict[str, Any] | None = None,
    ) -> TriageOutcome: ...


def _safe_json_loads(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                value = json.loads(text[start : end + 1])
                return value if isinstance(value, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def parse_triage_result(raw: str) -> TriageResult:
    data = _safe_json_loads(raw)
    if not data:
        return TriageResult(parse_error="Triage output is not valid JSON", intents=[], needs_clarification=True)
    raw_intents = data.get("intents")
    if raw_intents is None:
        raw_intents = data.get("intent")
    if isinstance(raw_intents, str):
        raw_intents = [{"name": raw_intents}]
    normalized: list[dict[str, Any]] = []
    allowed = {"order_service", "product_consult", "policy_faq", "tech_support", "return_exchange", "human_service", "other"}
    for item in raw_intents or []:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("intent") or item.get("label")
        if name in allowed:
            entry = {k: item[k] for k in ("name", "subtype", "confidence", "evidence") if k in item}
            normalized.append(entry)
    data = dict(data)
    data["intents"] = normalized
    # Clean common aliases for sentiment/risk.
    if isinstance(data.get("sentiment"), str) and data["sentiment"] not in {"neutral", "positive", "frustrated", "angry"}:
        data["sentiment"] = "neutral"
    if data.get("risk_level") not in {"low", "medium", "high"}:
        data["risk_level"] = "low"
    try:
        return TriageResult.model_validate(data)
    except Exception as exc:
        return TriageResult(
            parse_error=f"Triage schema validation failed: {type(exc).__name__}",
            intents=[Intent(name="other", confidence=0.2, evidence="解析失败")],
            needs_clarification=True,
        )


class OpenAICompatibleModel:
    """Anthropic-independent runtime using any /chat/completions compatible endpoint."""

    def __init__(self, settings: Settings):
        if not settings.openai_api_key.strip():
            raise ModelError("未配置 ORDERWEAVE_OPENAI_API_KEY，无法使用 OpenAI 兼容模型。")
        from openai import AsyncOpenAI

        self.settings = settings
        self.name = settings.openai_model
        self._client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            timeout=settings.openai_timeout_seconds,
            max_retries=1,
        )

    def _usage(self, resp: Any) -> Usage:
        u = getattr(resp, "usage", None)
        if not u:
            return Usage(model_calls=1)
        p = int(getattr(u, "prompt_tokens", 0) or 0)
        c = int(getattr(u, "completion_tokens", 0) or 0)
        t = int(getattr(u, "total_tokens", p + c) or (p + c))
        return Usage(prompt_tokens=p, completion_tokens=c, total_tokens=t, model_calls=1)

    async def _chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": self.settings.openai_model,
            "messages": messages,
            "temperature": self.settings.openai_temperature,
            "max_tokens": max_tokens or self.settings.openai_max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            return await self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            # Some OpenAI-compatible gateways do not accept response_format. Retry plain.
            if json_mode and any(s in str(exc).lower() for s in ("response_format", "json mode", "json_object")):
                kwargs.pop("response_format", None)
                return await self._client.chat.completions.create(**kwargs)
            raise ModelError(f"模型调用失败：{type(exc).__name__}: {exc}") from exc

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        meta: dict[str, Any] | None = None,
    ) -> ModelReply:
        resp = await self._chat(messages, tools or None)
        if not getattr(resp, "choices", None):
            raise ModelError("模型返回没有 choices。")
        msg = resp.choices[0].message
        content = getattr(msg, "content", None) or ""
        if isinstance(content, list):
            content = "".join(
                (part.get("text", "") if isinstance(part, dict) else getattr(part, "text", ""))
                for part in content
            )
        calls: list[ToolCall] = []
        for tc in getattr(msg, "tool_calls", None) or []:
            fn = getattr(tc, "function", None)
            name = getattr(fn, "name", None) or ""
            raw_args = getattr(fn, "arguments", None) or "{}"
            parse_error = None
            try:
                args = json.loads(raw_args)
                if not isinstance(args, dict):
                    args = {}
                    parse_error = "tool arguments must be a JSON object"
            except Exception:
                args = {}
                parse_error = "tool arguments are not valid JSON"
            calls.append(ToolCall(id=getattr(tc, "id", None) or f"call_{len(calls)}", name=name, arguments=args, parse_error=parse_error))
        return ModelReply(
            content=content,
            tool_calls=calls,
            usage=self._usage(resp),
            finish_reason=getattr(resp.choices[0], "finish_reason", None),
        )

    async def triage(
        self,
        messages: list[dict[str, Any]],
        *,
        state: Any = None,
        meta: dict[str, Any] | None = None,
    ) -> TriageOutcome:
        resp = await self._chat(messages, None, json_mode=True, max_tokens=min(600, self.settings.openai_max_tokens))
        usage = self._usage(resp)
        content = ""
        if getattr(resp, "choices", None):
            content = getattr(resp.choices[0].message, "content", None) or ""
        result = parse_triage_result(content)
        return TriageOutcome(result=result, usage=usage, raw=content)


def build_model(settings: Settings) -> ChatModel:
    provider = settings.effective_provider()
    if provider == "openai":
        return OpenAICompatibleModel(settings)
    from .offline import OfflineRuleModel

    return OfflineRuleModel()


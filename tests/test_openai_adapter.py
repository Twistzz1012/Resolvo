from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from orderweave.config import Settings
from orderweave.model import OpenAICompatibleModel


def _response(content=None, tool_calls=None, usage=(10, 5, 15)):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=content, tool_calls=tool_calls or []),
            finish_reason="tool_calls" if tool_calls else "stop",
        )],
        usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1], total_tokens=usage[2]),
    )


def _model_with(responses):
    settings = Settings(
        llm_provider="openai", openai_api_key="local-test-key",
        openai_base_url="http://127.0.0.1:9", openai_model="fake-model",
        openai_temperature=0.0, openai_max_tokens=500,
    )
    model = OpenAICompatibleModel(settings)
    queue = list(responses)
    calls = []

    class Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    model._client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    return model, calls


async def test_openai_tool_call_shapes_and_usage():
    tool_call = SimpleNamespace(
        id="call_abc", type="function",
        function=SimpleNamespace(name="get_orders", arguments="{}"),
    )
    bad_call = SimpleNamespace(
        id="call_bad", type="function",
        function=SimpleNamespace(name="get_order", arguments="{not-json"),
    )
    model, calls = _model_with([
        _response(tool_calls=[tool_call, bad_call], usage=(120, 30, 150)),
        _response(content="已为您查询。", usage=(50, 10, 60)),
    ])
    tools = [{"type": "function", "function": {"name": "get_orders", "description": "get", "parameters": {"type": "object", "properties": {}}}}]
    reply = await model.complete([{"role": "user", "content": "查订单"}], tools)
    assert reply.content == ""
    assert [c.name for c in reply.tool_calls] == ["get_orders", "get_order"]
    assert reply.tool_calls[0].arguments == {}
    assert reply.tool_calls[1].parse_error
    assert reply.usage.model_calls == 1 and reply.usage.prompt_tokens == 120 and reply.usage.total_tokens == 150
    sent = calls[0]
    assert sent["model"] == "fake-model" and sent["tools"] == tools and sent["tool_choice"] == "auto"
    assert sent["temperature"] == 0.0
    final = await model.complete([{"role": "user", "content": "查订单"}], tools)
    assert final.content == "已为您查询。" and final.tool_calls == []


async def test_openai_triage_json_mode_and_parse():
    content = json.dumps({
        "intents": [{"name": "return_exchange", "confidence": 0.93, "evidence": "想退"}],
        "slots": {"reason_code": "quality_issue"}, "sentiment": "frustrated",
        "human_request": False, "risk_level": "low", "needs_clarification": False,
    }, ensure_ascii=False)
    model, calls = _model_with([_response(content=content, usage=(80, 25, 105))])
    outcome = await model.triage([{"role": "user", "content": "耳机坏了想退"}])
    assert outcome.result.primary().name == "return_exchange"
    assert outcome.usage.model_calls == 1 and outcome.usage.completion_tokens == 25
    sent = calls[0]
    assert sent["response_format"] == {"type": "json_object"}
    assert "tools" not in sent and sent["max_tokens"] == 500


async def test_openai_triage_retries_without_json_mode_on_unsupported_gateway():
    good = json.dumps({"intents": [{"name": "policy_faq", "confidence": 0.9}], "risk_level": "low"})
    model, calls = _model_with([
        Exception("BadRequest: response_format json_object is not supported"),
        _response(content=good, usage=(30, 10, 40)),
    ])
    outcome = await model.triage([{"role": "user", "content": "退货运费谁出"}])
    assert outcome.result.primary().name == "policy_faq"
    assert len(calls) == 2 and "response_format" in calls[0] and "response_format" not in calls[1]


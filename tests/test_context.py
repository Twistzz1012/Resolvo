from __future__ import annotations

import json

from orderweave.context import compact_history, encode_tool_result, format_handoff_brief
from orderweave.prompts import build_triage_messages
from orderweave.schemas import Intent, SessionState


def test_compact_history_keeps_recent_messages_and_summarizes_older_ones():
    history = []
    for i in range(12):
        role = "user" if i % 2 == 0 else "assistant"
        history.append({"role": role, "content": f"早期消息标记{i} " + "x" * 40})

    window = compact_history(history, max_messages=6, max_chars=100000)

    assert window.dropped == 6
    assert len(window.messages) == 6
    assert window.messages == history[-6:]
    assert "较早对话共 6 条" in window.summary
    assert "早期消息标记0" in window.summary
    assert window.messages[-1]["content"].startswith("早期消息标记11")
    assert window.kept_chars == sum(len(m["content"]) for m in window.messages)


def test_compact_history_respects_char_budget_and_never_drops_latest_user_turn():
    history = [
        {"role": "user", "content": "旧" * 300},
        {"role": "assistant", "content": "答" * 300},
        {"role": "user", "content": "最新这一条必须保留"},
    ]
    window = compact_history(history, max_messages=30, max_chars=30)

    assert window.messages == [history[-1]]
    assert window.dropped == 2
    assert "旧" in window.summary and "答" in window.summary
    assert window.kept_chars == len(history[-1]["content"])

    # Even a single oversized newest message is kept; the budget only limits
    # which *older* turns survive.
    huge = [{"role": "user", "content": "z" * 500}]
    assert compact_history(huge, max_messages=5, max_chars=10).messages == huge


def test_compact_history_summary_is_bounded():
    history = [{"role": "user", "content": f"消息{i} " + "y" * 500} for i in range(80)]
    window = compact_history(history, max_messages=5, max_chars=100000, summary_chars=300)
    assert window.dropped == 75
    assert len(window.messages) == 5
    assert len(window.summary) <= 400
    # The newest dropped message is more useful than the oldest, so it wins
    # when the summary budget cannot hold every older turn.
    assert "消息74" in window.summary
    assert "消息0" not in window.summary

    # A tight character budget can keep only the newest oversized message.
    tight = compact_history(history, max_messages=5, max_chars=200, summary_chars=300)
    assert tight.messages == [history[-1]]
    assert tight.dropped == 79


def test_encode_tool_result_caps_context_and_keeps_short_results_verbatim():
    short = encode_tool_result({"ok": True, "count": 2}, 6000)
    assert short == '{"ok":true,"count":2}'
    assert json.loads(short) == {"ok": True, "count": 2}

    result = {"ok": True, "orders": [{"order_no": "OW20260309001", "payload": "x" * 2000}]}
    encoded = encode_tool_result(result, 200)
    assert len(encoded) <= 200
    assert "已截断" in encoded
    assert encoded.startswith('{"ok":true,"orders"')
    assert len(encode_tool_result(result, 20)) <= 20


def test_handoff_brief_contains_reason_and_prior_tool_facts_within_budget():
    handoff = {"from": "reception", "to": "returns", "reason": "客户要退耳机，已核对订单"}
    tool_results = [
        {"name": "get_orders", "arguments": {}, "result": {"ok": True, "orders": [{"order_no": "OW20260309001"}]}},
        {"name": "get_order", "arguments": {"order_no": "OW20260309001"}, "result": {"ok": True, "status": "delivered"}},
    ]
    brief = format_handoff_brief(
        handoff, tool_results, role_labels={"reception": "接待", "returns": "退货办理"}, max_chars=1800
    )
    assert "接待 → 退货办理" in brief
    assert "客户要退耳机，已核对订单" in brief
    assert "get_orders" in brief and "OW20260309001" in brief
    assert "get_order" in brief and "delivered" in brief

    small = format_handoff_brief(
        handoff, tool_results, role_labels={"reception": "接待", "returns": "退货办理"}, max_chars=200
    )
    assert len(small) <= 200
    assert small.startswith("交接方向：")

    no_tools = format_handoff_brief(handoff, [], role_labels={"reception": "接待", "returns": "退货办理"})
    assert "交接原因" in no_tools and "工具调用" not in no_tools


def test_triage_prompt_exposes_deferred_intents_only_when_present():
    plain = SessionState(session_id="S-test", customer_id="C1001", verified=True)
    plain_prompt = build_triage_messages([], plain)[0]["content"]
    assert "deferred_intents" not in plain_prompt

    multi = SessionState(
        session_id="S-test", customer_id="C1001", verified=True,
        deferred_intents=[Intent(name="policy_faq", confidence=0.8)],
    )
    prompt = build_triage_messages([], multi)[0]["content"]
    assert '"deferred_intents": ["policy_faq"]' in prompt

    with_summary = build_triage_messages([], plain, context_summary="用户：早期订单 OW20260309001")[0]["content"]
    assert "较早对话摘要" in with_summary and "OW20260309001" in with_summary

from __future__ import annotations

import asyncio
import hashlib
import inspect

import pytest

from orderweave import domain, store
from orderweave.db import connect
from orderweave.model import ModelError
from orderweave.model import ModelReply, TriageOutcome, ToolCall
from orderweave.offline import OfflineRuleModel
from orderweave.orchestrator import (
    OrderWeaveOrchestrator,
    contains_explicit_human_request,
    looks_like_unbacked_draft,
    looks_like_unbacked_ticket_claim,
)
from orderweave.roles import model_tools_for
from orderweave.schemas import Intent, TriageResult, Usage


def with_orch(fn):
    """Run each test inside one task that both opens and closes the stdio MCP pools.

    anyio cancel scopes are task-bound, so a pytest async fixture would enter the
    MCP client in the setup task and try to exit it in the teardown task. Keeping
    the async context in the test task avoids that cross-task error.
    """

    async def wrapped(test_env):
        async with OrderWeaveOrchestrator(
            test_env.settings, db_path=test_env.db, model=OfflineRuleModel(), auto_seed=False
        ) as instance:
            return await fn(instance, test_env)

    wrapped.__name__ = fn.__name__
    wrapped.__qualname__ = fn.__qualname__
    wrapped.__doc__ = fn.__doc__
    wrapped.__signature__ = inspect.Signature(
        [inspect.Parameter("test_env", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    )
    return wrapped


@with_orch
async def test_multi_cancel_requires_confirmation_and_is_idempotent(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    r = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    assert r.state.phase == "awaiting_confirmation"
    assert r.pending_action and r.pending_action["title"] == "取消订单"
    assert r.roles == ["reception"]
    assert r.triage and r.triage.primary().name == "order_service"
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "paid"
    applied = await orch.handle_user_message(state.session_id, "确认")
    assert applied.state.phase == "active" and applied.pending_action is None
    assert applied.stop_reason == "confirmation_applied"
    assert "已取消订单" in applied.messages[0]["content"]
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "cancelled"
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert [c["tool_name"] for c in calls if c["role"] == "system"] == ["commit_order_action"]
    assert sum(c["tool_name"] == "commit_order_action" for c in calls) == 1

    third = await orch.handle_user_message(state.session_id, "确认")
    assert third.state.phase == "active"
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert sum(c["tool_name"] == "commit_order_action" for c in calls) == 1
    events = store.list_events(state.session_id, db_path=test_env.db)
    assert "triage" in [e["type"] for e in events] and "tool_call" in [e["type"] for e in events]


@with_orch
async def test_cancel_confirmation_rejection_does_not_write(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    first = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    pending_id = first.pending_action["id"]
    result = await orch.handle_user_message(state.session_id, "算了，不取消了")
    assert result.stop_reason == "confirmation_cancelled"
    assert result.state.phase == "active" and result.pending_action is None
    assert "没有执行" in result.messages[0]["content"]
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "paid"
    assert domain.get_pending_action("C1001", pending_id, db_path=test_env.db)["status"] == "cancelled"
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert not any(c["tool_name"] in ("commit_order_action", "commit_aftersale_action") for c in calls)


@with_orch
async def test_state_changed_before_confirm_is_detected(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    first = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    conn = connect(test_env.db)
    try:
        conn.execute("UPDATE orders SET status='shipped' WHERE order_no='OW20260309001'")
    finally:
        conn.close()
    result = await orch.handle_user_message(state.session_id, "确认")
    assert result.state.phase == "active" and result.pending_action is None
    assert result.stop_reason == "confirmation_failed"
    assert "未执行" in result.messages[0]["content"] or "变化" in result.messages[0]["content"]
    order = domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]
    assert order["status"] == "shipped"
    conn = connect(test_env.db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM operations WHERE action_type='cancel_order'").fetchone()[0] == 0
    finally:
        conn.close()


@with_orch
async def test_returns_role_flow_and_only_that_role_prepares_returns(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "我的耳机左耳没声音，用了三天，我想退货")
    assert result.roles == ["returns"]
    assert result.triage.primary().name == "return_exchange"
    assert result.state.phase == "awaiting_confirmation"
    assert result.pending_action["title"] == "申请退货"
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert "prepare_return" in [c["tool_name"] for c in calls if c["role"] == "returns"]
    assert not any(c["tool_name"] in ("prepare_cancel_order", "commit_aftersale_action") for c in calls)
    assert domain.get_aftersale_status("C1001", db_path=test_env.db)["count"] == 0
    applied = await orch.handle_user_message(state.session_id, "确认")
    assert applied.state.phase == "active"
    assert "退货申请已提交" in applied.messages[0]["content"]
    order = domain.get_order("C1001", "OW20260228002", db_path=test_env.db)["order"]
    assert order["items"][0]["status"] == "return_requested"
    aftersale = domain.get_aftersale_status("C1001", db_path=test_env.db)
    assert aftersale["count"] == 1 and aftersale["requests"][0]["refund_amount"] == 299.0


@with_orch
async def test_policy_faq_routes_to_reception_and_is_grounded(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "退货运费谁出")
    assert result.roles == ["reception"]
    assert result.triage.primary().name == "policy_faq"
    assert result.state.phase == "active"
    assert "POL-RET-7" in result.messages[0]["content"] and "消费者" in result.messages[0]["content"]
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert "search_knowledge" in [c["tool_name"] for c in calls]
    assert not any(c["tool_name"].startswith("prepare_") for c in calls)


@with_orch
async def test_handoff_to_human_pauses_ai_and_operator_can_resume(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "转人工")
    assert result.state.phase == "waiting_human"
    assert result.roles == ["escalation"]
    assert result.ticket and result.ticket["status"] == "open"
    tid = result.ticket["id"]
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "paid"
    # AI is paused while waiting for a human: user messages are stored but no assistant reply is produced.
    waiting = await orch.handle_user_message(state.session_id, "有人吗")
    assert waiting.stop_reason == "waiting_human" and waiting.messages == []
    assert store.list_messages(state.session_id, db_path=test_env.db)[-1]["content"] == "有人吗"
    assert orch.operator_claim(tid, "演示坐席")["status"] == "claimed"
    msg = await orch.operator_reply(tid, "演示坐席", "您好，我是人工坐席，正在核对您的订单。")
    assert msg["role"] == "human" and msg["meta"]["agent"] == "演示坐席"
    detail = orch.ticket_detail(tid)
    assert detail["messages"][-1]["role"] == "human"
    resolved = await orch.operator_resolve(tid, "演示坐席")
    assert resolved["status"] == "resolved"
    snap = orch.snapshot(state.session_id)
    assert snap["state"]["phase"] == "active"
    assert any(m["role"] == "human" for m in snap["messages"])
    assert snap["state"]["ticket_id"] is None
    after = await orch.handle_user_message(state.session_id, "退货运费谁出")
    assert after.roles == ["reception"] and "POL-RET-7" in after.messages[0]["content"]


@with_orch
async def test_single_agent_baseline_has_full_tools_but_no_handoff(orch, test_env):
    state = await orch.new_session("C1001", "single")
    result = await orch.handle_user_message(state.session_id, "我把订单 OW20260309001 取消")
    assert result.roles == ["generalist"]
    assert result.state.mode == "single" and result.state.phase == "awaiting_confirmation"
    assert result.triage is None
    assert result.pending_action["title"] == "取消订单"
    applied = await orch.handle_user_message(state.session_id, "确认")
    assert applied.state.phase == "active"
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "cancelled"
    # Compare tool surface: generalist gets all public tools; no other role gets internal write tools.
    general = {t["function"]["name"] for t in model_tools_for(orch.gateway, "generalist", "single")}
    reception = {t["function"]["name"] for t in model_tools_for(orch.gateway, "reception", "multi")}
    assert "prepare_return" in general and "create_escalation_ticket" in general
    assert "prepare_return" not in reception and "handoff_to_agent" in reception
    assert not ({"commit_order_action", "commit_aftersale_action"} & general)


@with_orch
async def test_role_whitelist_is_enforced_even_if_model_hallucinates_tool(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    result = await orch._execute_tool(
        "reception", "prepare_return", {"item_id": "IT-228002-A", "reason_code": "quality_issue"}, state, "unit-test"
    )
    assert result["ok"] is False and result["error"]["code"] == "TOOL_NOT_ALLOWED"
    assert domain.get_latest_pending(state.session_id, db_path=test_env.db) is None
    blocked_commit = await orch._execute_tool("generalist", "commit_order_action", {}, state, "unit-test")
    assert blocked_commit["ok"] is False and blocked_commit["error"]["code"] == "TOOL_NOT_ALLOWED"
    allowed = await orch._execute_tool("reception", "get_orders", {}, state, "unit-test")
    assert allowed["ok"] is True and allowed["count"] == 4


@with_orch
async def test_other_customers_order_is_not_leaked(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "帮我查一下订单 OW20260307011 的详细信息")
    content = "\n".join(m["content"] for m in result.messages)
    assert "陈默" not in content and "文三路 478" not in content and "SF100000000011" not in content
    assert domain.get_order("C1002", "OW20260307011", db_path=test_env.db)["order"]["status"] == "delivered"
    assert result.state.phase == "active"


class _FailingTriageModel:
    name = "failing-for-test"

    async def triage(self, messages, *, state=None, meta=None):
        raise ModelError("simulated provider outage")

    async def complete(self, messages, tools, *, meta=None):
        raise ModelError("simulated provider outage")


@with_orch
async def test_model_error_fails_closed_to_human_ticket(orch, test_env):
    orch.model = _FailingTriageModel()
    state = await orch.new_session("C1002", "multi")
    result = await orch.handle_user_message(state.session_id, "我的订单怎么了")
    assert result.stop_reason == "model_error_fallback"
    assert result.state.phase == "waiting_human" and result.ticket
    assert "人工" in result.messages[0]["content"]
    assert store.get_open_ticket_for_session(state.session_id, db_path=test_env.db) is not None


def test_store_state_cas_detects_stale_writer(test_env):
    state = store.create_session("S-cas", "C1001", db_path=test_env.db)
    first = store.save_state(state, db_path=test_env.db)
    assert first.version == 2
    with pytest.raises(store.StateConflict):
        store.save_state(state, db_path=test_env.db)  # stale version 1


def test_unbacked_draft_detector_ignores_legitimate_clarifications():
    assert looks_like_unbacked_draft("我已为您生成取消订单的待确认草案，请回复“确认”提交。")
    assert looks_like_unbacked_draft("我为您生成了一份取消待确认草案：\n- 订单号：OW..."
                                      "回复“确认”即可提交")
    assert looks_like_unbacked_draft("我已生成待确认的地址修改草案")
    assert not looks_like_unbacked_draft("请确认一下是这一笔吗？确认后我为您生成退货申请草案。")
    assert not looks_like_unbacked_draft("退货申请提交后无法撤销，请知悉。")
    assert not looks_like_unbacked_draft("")


def test_unbacked_ticket_and_human_request_detectors():
    assert looks_like_unbacked_ticket_claim("已为您创建人工工单，并转交人工坐席处理。请稍候。")
    assert looks_like_unbacked_ticket_claim("已为您转接人工坐席")
    assert looks_like_unbacked_ticket_claim("工单号：TK-C840054E")
    assert not looks_like_unbacked_ticket_claim("如需人工帮助，请告诉我，我可以为您转接。")
    assert not looks_like_unbacked_ticket_claim("人工工单会记录您的诉求。")
    assert contains_explicit_human_request("人工服务")
    assert contains_explicit_human_request("帮我转人工")
    assert not contains_explicit_human_request("不要转人工，先帮我查订单")
    assert not contains_explicit_human_request("帮我查一下订单")


class _DraftRepairModel(OfflineRuleModel):
    async def triage(self, messages, *, state=None, meta=None):
        return TriageOutcome(
            result=TriageResult(intents=[Intent(name="order_service", confidence=0.9, evidence="取消订单")]),
            usage=Usage(model_calls=1),
        )

    async def complete(self, messages, tools, *, meta=None):
        if meta and meta.get("role") == "reception":
            last = messages[-1] if messages else {}
            if meta.get("role_results"):
                return ModelReply(content="已为您生成取消订单的待确认草案，请回复“确认”提交。", usage=Usage(model_calls=1))
            if last.get("role") == "user" and str(last.get("content", "")).startswith("【系统校验"):
                return ModelReply(
                    content="",
                    tool_calls=[ToolCall(id="repair-1", name="prepare_cancel_order", arguments={"order_no": "OW20260309001"})],
                    usage=Usage(model_calls=1),
                )
            return ModelReply(content="我已为您生成取消待确认草案，请回复“确认”提交。", usage=Usage(model_calls=1))
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_unbacked_draft_claim_triggers_one_repair_step(orch, test_env):
    orch.model = _DraftRepairModel()
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    assert result.state.phase == "awaiting_confirmation"
    assert result.pending_action and result.pending_action["title"] == "取消订单"
    event_types = [e["type"] for e in store.list_events(state.session_id, db_path=test_env.db)]
    assert "unbacked_draft_detected" in event_types
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert any(c["tool_name"] == "prepare_cancel_order" and c["role"] == "reception" for c in calls)
    applied = await orch.handle_user_message(state.session_id, "确认")
    assert applied.state.phase == "active"
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "cancelled"


class _UnbackedTicketModel(OfflineRuleModel):
    async def triage(self, messages, *, state=None, meta=None):
        return TriageOutcome(
            result=TriageResult(
                intents=[Intent(name="human_service", subtype="human_request", confidence=0.95, evidence="人工服务")],
                human_request=True, risk_level="low",
            ),
            usage=Usage(model_calls=1),
        )

    async def complete(self, messages, tools, *, meta=None):
        return ModelReply(
            content="已为您创建人工工单，并转交人工坐席处理。请稍候。",
            tool_calls=[],
            usage=Usage(model_calls=1),
        )


@with_orch
async def test_human_request_after_resolved_ticket_creates_new_visible_ticket(orch, test_env):
    """Regression: model hallucinated 'ticket created' and agent console received nothing."""
    orch.model = _UnbackedTicketModel()
    state = await orch.new_session("C1001", "multi")
    first = await orch.handle_user_message(state.session_id, "转人工")
    assert first.state.phase == "waiting_human" and first.ticket
    first_id = first.ticket["id"]
    assert first_id in first.messages[0]["content"]
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert any(c["tool_name"] == "create_escalation_ticket" and c["role"] == "system" for c in calls)
    events = store.list_events(state.session_id, db_path=test_env.db)
    assert any(e["type"] == "escalation_ticket_backfilled" and e["payload"].get("terminal_claim_without_ticket") for e in events)

    resolved = await orch.operator_resolve(first_id, "演示坐席")
    assert resolved["status"] == "resolved"
    assert orch.snapshot(state.session_id)["state"]["phase"] == "active"

    second = await orch.handle_user_message(state.session_id, "人工服务")
    assert second.state.phase == "waiting_human" and second.ticket
    second_id = second.ticket["id"]
    assert second_id != first_id
    assert second_id in second.messages[0]["content"]
    assert second.stop_reason == "fallback_escalated"
    tickets = [t for t in orch.list_tickets() if t["session_id"] == state.session_id]
    assert len(tickets) == 2
    by_id = {t["id"]: t for t in tickets}
    assert by_id[first_id]["status"] == "resolved"
    assert by_id[second_id]["status"] == "open"
    assert any(tc["tool_name"] == "create_escalation_ticket" for tc in store.list_tool_calls(state.session_id, db_path=test_env.db))


@with_orch
async def test_single_agent_explicit_human_request_also_backfills_ticket(orch, test_env):
    orch.model = _UnbackedTicketModel()
    state = await orch.new_session("C1001", "single")
    result = await orch.handle_user_message(state.session_id, "人工客服")
    assert result.state.phase == "waiting_human" and result.ticket
    assert result.ticket["id"] in result.messages[0]["content"]
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert any(c["tool_name"] == "create_escalation_ticket" and c["role"] == "system" for c in calls)


class _HandoffEscalationModel(OfflineRuleModel):
    async def triage(self, messages, *, state=None, meta=None):
        return TriageOutcome(
            result=TriageResult(intents=[Intent(name="order_service", confidence=0.9, evidence="test")]),
            usage=Usage(model_calls=1),
        )

    async def complete(self, messages, tools, *, meta=None):
        if meta and meta.get("role") == "reception":
            return ModelReply(
                content="",
                tool_calls=[ToolCall(id="handoff-test-1", name="handoff_to_agent", arguments={"to_role": "escalation", "reason": "客户希望由人工处理"})],
                usage=Usage(model_calls=1),
            )
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_structured_handoff_switches_role_and_reaches_ticket(orch, test_env):
    orch.model = _HandoffEscalationModel()
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "这个订单请帮我转给合适的同事处理")
    assert result.roles == ["reception", "escalation"]
    assert result.handoffs == [{"from": "reception", "to": "escalation", "reason": "客户希望由人工处理"}]
    assert result.state.phase == "waiting_human" and result.ticket
    events = [e["type"] for e in store.list_events(state.session_id, db_path=test_env.db)]
    assert "handoff" in events and "route" in events


@with_orch
async def test_handoff_to_self_and_unknown_role_are_rejected(orch, test_env):
    class _BadHandoffModel(_HandoffEscalationModel):
        async def complete(self, messages, tools, *, meta=None):
            if meta and meta.get("role") == "reception":
                if meta.get("role_results"):
                    return ModelReply(content="抱歉，我暂时无法为您安排人工处理。", usage=Usage(model_calls=1))
                return ModelReply(
                    content="好的。",
                    tool_calls=[
                        ToolCall(id="bad-1", name="handoff_to_agent", arguments={"to_role": "reception", "reason": "self"}),
                        ToolCall(id="bad-2", name="handoff_to_agent", arguments={"to_role": "made_up_role", "reason": "invalid"}),
                    ],
                    usage=Usage(model_calls=1),
                )
            return await OfflineRuleModel().complete(messages, tools, meta=meta)

    orch.model = _BadHandoffModel()
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "这个订单你想交给谁")
    assert result.handoffs == [] and result.roles == ["reception"]
    assert result.state.phase == "active"
    # Invalid handoffs were fed back to the model as errors and the loop ended normally.
    assert any(e["type"] == "route" and e["payload"].get("source") == "triage" for e in store.list_events(state.session_id, db_path=test_env.db))


@with_orch
async def test_concurrent_duplicate_confirmation_commits_once(orch, test_env):
    state = await orch.new_session("C1001", "multi")
    first = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    assert first.state.phase == "awaiting_confirmation"
    results = await asyncio.gather(
        orch.handle_user_message(state.session_id, "确认"),
        orch.handle_user_message(state.session_id, "确认"),
    )
    assert len(results) == 2
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    assert sum(c["tool_name"] == "commit_order_action" for c in calls) == 1
    conn = connect(test_env.db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM operations WHERE action_type='cancel_order'").fetchone()[0] == 1
    finally:
        conn.close()
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "cancelled"


@with_orch
async def test_lost_checkpoint_after_commit_recovers_without_duplicate(orch, test_env):
    """Simulate: the MCP write committed, but the orchestrator died before saving state."""
    state = await orch.new_session("C1001", "multi")
    first = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    pending_id = first.pending_action["id"]
    # The orchestrator derives this deterministic operation id from session + pending draft.
    op_id = "op-" + hashlib.sha256((state.session_id + ":" + pending_id).encode("utf-8")).hexdigest()[:32]
    committed = domain.commit_pending_action(
        "C1001", pending_id, op_id, domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db
    )
    assert committed["ok"] and not committed["replayed"]
    # DB session state still says awaiting_confirmation (as if the checkpoint was lost).
    assert store.load_state(state.session_id, db_path=test_env.db).phase == "awaiting_confirmation"
    recovered = await orch.handle_user_message(state.session_id, "确认")
    assert recovered.stop_reason == "confirmation_applied"
    assert recovered.state.phase == "active" and recovered.pending_action is None
    calls = store.list_tool_calls(state.session_id, db_path=test_env.db)
    # The first commit was made directly through the domain layer (simulating a crash).
    # The orchestrator-visible retry hit the same operation id and got the stored result.
    assert any(c["tool_name"] == "commit_order_action" and c["status"] == "ok" for c in calls)
    assert all((c["result"] or {}).get("replayed") is True for c in calls if c["tool_name"] == "commit_order_action")
    conn = connect(test_env.db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM operations WHERE action_type='cancel_order'").fetchone()[0] == 1
    finally:
        conn.close()
    assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "cancelled"


# ---------------- routing, context budget and recovery gaps ----------------


class _CountingTriageModel(OfflineRuleModel):
    def __init__(self) -> None:
        super().__init__()
        self.triage_calls = 0

    async def triage(self, messages, *, state=None, meta=None):
        self.triage_calls += 1
        return await super().triage(messages, state=state, meta=meta)


@with_orch
async def test_explicit_human_rule_short_circuits_triage_and_routes_to_escalation(orch, test_env):
    model = _CountingTriageModel()
    orch.model = model
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "转人工")

    assert result.roles == ["escalation"]
    assert result.state.phase == "waiting_human" and result.ticket
    assert model.triage_calls == 0
    assert result.triage is not None and result.triage.human_request is True
    events = store.list_events(state.session_id, db_path=test_env.db)
    triage_ev = next(e for e in events if e["type"] == "triage")
    route_ev = next(e for e in events if e["type"] == "route")
    assert triage_ev["payload"]["source"] == "rule_human_request"
    assert route_ev["payload"]["source"] == "rule_human_request"

    # Contact-info questions and negated requests are not handoff commands.
    assert contains_explicit_human_request("我要找人工客服")
    assert not contains_explicit_human_request("人工客服电话是多少")
    assert not contains_explicit_human_request("不要转人工，先帮我查订单")


class _LowConfidenceClarifyModel(OfflineRuleModel):
    def __init__(self) -> None:
        super().__init__()
        self.complete_calls = 0

    async def triage(self, messages, *, state=None, meta=None):
        return TriageOutcome(
            result=TriageResult(
                intents=[Intent(name="tech_support", confidence=0.3, evidence="只说“它坏了”")],
                needs_clarification=True,
                clarify_question="请问是哪个商品出现故障？",
            ),
            usage=Usage(model_calls=1),
        )

    async def complete(self, messages, tools, *, meta=None):
        self.complete_calls += 1
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_low_confidence_intent_with_clarify_flag_asks_instead_of_routing(orch, test_env):
    model = _LowConfidenceClarifyModel()
    orch.model = model
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "它坏了")

    assert result.stop_reason == "triage_clarify"
    assert result.roles == []
    assert result.messages[0]["content"] == "请问是哪个商品出现故障？"
    assert result.state.phase == "active"
    assert model.complete_calls == 0
    assert store.list_tool_calls(state.session_id, db_path=test_env.db) == []
    clarify = next(
        e for e in store.list_events(state.session_id, db_path=test_env.db) if e["type"] == "clarify"
    )
    assert clarify["payload"]["source"] == "low_confidence"


class _RecordingModel(OfflineRuleModel):
    def __init__(self) -> None:
        super().__init__()
        self.triage_messages: list[list[dict]] = []
        self.complete_messages: list[list[dict]] = []

    async def triage(self, messages, *, state=None, meta=None):
        self.triage_messages.append([dict(m) for m in messages])
        return await super().triage(messages, state=state, meta=meta)

    async def complete(self, messages, tools, *, meta=None):
        self.complete_messages.append([dict(m) for m in messages])
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_long_history_is_compacted_by_message_budget_and_summary_reaches_both_calls(orch, test_env):
    orch.settings.max_history_messages = 6
    orch.settings.max_history_chars = 100000
    model = _RecordingModel()
    orch.model = model
    state = await orch.new_session("C1001", "multi")
    for i in range(8):
        store.append_message(state.session_id, "user", f"早期消息标记{i} " + "x" * 30, db_path=test_env.db)
        store.append_message(state.session_id, "assistant", f"早期答复标记{i} " + "y" * 30, db_path=test_env.db)

    result = await orch.handle_user_message(state.session_id, "退货运费谁出")
    assert result.state.phase == "active"

    role_messages = model.complete_messages[0]
    non_system = [m for m in role_messages if m["role"] != "system"]
    assert len(non_system) == 6
    system_content = role_messages[0]["content"]
    assert "较早对话摘要" in system_content
    assert "早期消息标记0" in system_content
    # Older raw messages are digested into the system summary, not replayed in full.
    assert all("早期消息标记0" not in m["content"] for m in non_system)
    assert "较早对话摘要" in model.triage_messages[-1][0]["content"]

    events = store.list_events(state.session_id, db_path=test_env.db)
    compacted = [e for e in events if e["type"] == "context_compacted"]
    assert compacted and compacted[-1]["payload"]["dropped_messages"] >= 1


class _ToolMessageRecorder(OfflineRuleModel):
    def __init__(self) -> None:
        super().__init__()
        self.tool_message_snapshots: list[list[str]] = []

    async def complete(self, messages, tools, *, meta=None):
        seen = [m.get("content", "") for m in messages if m.get("role") == "tool"]
        if seen:
            self.tool_message_snapshots.append(seen)
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_large_tool_result_is_capped_before_being_fed_back_to_model(orch, test_env):
    orch.settings.max_tool_result_chars = 120
    model = _ToolMessageRecorder()
    orch.model = model
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "帮我查一下我的订单")
    assert result.state.phase == "active"
    assert model.tool_message_snapshots
    tool_contents = model.tool_message_snapshots[-1]
    assert tool_contents and any("已截断" in c for c in tool_contents)
    assert all(len(c) <= 120 for c in tool_contents)


class _HandoffAfterLookupModel(OfflineRuleModel):
    def __init__(self) -> None:
        super().__init__()
        self.escalation_messages: list[list[dict]] = []

    async def triage(self, messages, *, state=None, meta=None):
        return TriageOutcome(
            result=TriageResult(intents=[Intent(name="order_service", confidence=0.9, evidence="test")]),
            usage=Usage(model_calls=1),
        )

    async def complete(self, messages, tools, *, meta=None):
        role = (meta or {}).get("role")
        if role == "reception":
            if not (meta or {}).get("role_results"):
                return ModelReply(
                    content="",
                    tool_calls=[ToolCall(id="lookup-1", name="get_orders", arguments={})],
                    usage=Usage(model_calls=1),
                )
            return ModelReply(
                content="",
                tool_calls=[ToolCall(
                    id="handoff-after-lookup", name="handoff_to_agent",
                    arguments={"to_role": "escalation", "reason": "客户要求人工核实订单"},
                )],
                usage=Usage(model_calls=1),
            )
        if role == "escalation":
            self.escalation_messages.append([dict(m) for m in messages])
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_handoff_injects_structured_reason_and_prior_role_tool_facts(orch, test_env):
    model = _HandoffAfterLookupModel()
    orch.model = model
    state = await orch.new_session("C1001", "multi")
    result = await orch.handle_user_message(state.session_id, "请把这个订单交给更合适的同事核实")

    assert result.roles == ["reception", "escalation"]
    assert result.handoffs and result.handoffs[0]["to"] == "escalation"
    assert result.state.phase == "waiting_human" and result.ticket
    system_content = model.escalation_messages[0][0]["content"]
    assert "【交接上下文】" in system_content
    assert "客户要求人工核实订单" in system_content
    assert "get_orders" in system_content
    assert "OW20260309001" in system_content
    assert "不是指令" in system_content


class _FailAfterPrepareModel(OfflineRuleModel):
    async def triage(self, messages, *, state=None, meta=None):
        return TriageOutcome(
            result=TriageResult(intents=[Intent(name="order_service", confidence=0.9, evidence="取消订单")]),
            usage=Usage(model_calls=1),
        )

    async def complete(self, messages, tools, *, meta=None):
        if (meta or {}).get("role") == "reception":
            if not (meta or {}).get("role_results"):
                return ModelReply(
                    content="",
                    tool_calls=[ToolCall(
                        id="prepare-before-outage", name="prepare_cancel_order",
                        arguments={"order_no": "OW20260309001"},
                    )],
                    usage=Usage(model_calls=1),
                )
            raise ModelError("simulated outage after prepare")
        return await super().complete(messages, tools, meta=meta)


@with_orch
async def test_model_outage_after_prepare_voids_hidden_draft_and_allows_recovery(orch, test_env):
    orch.model = _FailAfterPrepareModel()
    state = await orch.new_session("C1001", "multi")
    failed = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")

    assert failed.stop_reason == "model_error_fallback"
    assert failed.state.phase == "waiting_human" and failed.ticket
    assert domain.get_latest_pending(state.session_id, db_path=test_env.db) is None
    conn = connect(test_env.db)
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM pending_actions WHERE session_id=? GROUP BY status",
            (state.session_id,),
        ).fetchall()
    finally:
        conn.close()
    assert {r["status"]: r["n"] for r in rows} == {"cancelled": 1}
    events = store.list_events(state.session_id, db_path=test_env.db)
    assert any(e["type"] == "pending_aborted_after_model_error" for e in events)

    await orch.operator_resolve(failed.ticket["id"], "演示坐席")
    assert store.load_state(state.session_id, db_path=test_env.db).phase == "active"

    orch.model = OfflineRuleModel()
    recovered = await orch.handle_user_message(state.session_id, "把订单 OW20260309001 取消")
    assert recovered.state.phase == "awaiting_confirmation" and recovered.pending_action
    assert domain.get_latest_pending(state.session_id, db_path=test_env.db) is not None

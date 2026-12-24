from __future__ import annotations

import pytest

from orderweave import domain, store
from orderweave.db import connect


def new_session(env, customer="C1001", sid="S-test"):
    store.create_session(sid, customer, db_path=env.db)
    return sid


def test_return_happy_path_is_draft_then_idempotent_commit(test_env):
    sid = new_session(test_env)
    result = domain.prepare_return(sid, "C1001", "IT-228002-A", "quality_issue", db_path=test_env.db)
    assert result["ok"] is True
    pending = result["pending_action"]
    assert pending["title"] == "申请退货"
    lines = {x["label"]: x["value"] for x in pending["lines"]}
    assert "299.00" in lines["退款金额"]
    # Preparing the quote must not change business state.
    order = domain.get_order("C1001", "OW20260228002", db_path=test_env.db)["order"]
    assert order["items"][0]["status"] == "normal"
    assert domain.get_aftersale_status("C1001", db_path=test_env.db)["count"] == 0

    first = domain.commit_pending_action(
        "C1001", pending["id"], "op-test-return-001", domain.ALLOWED_AFTERSALE_ACTIONS, db_path=test_env.db
    )
    assert first["ok"] is True and first["replayed"] is False
    assert first["refund_amount"] == 299.0 and first["status"] == "submitted"
    again = domain.commit_pending_action(
        "C1001", pending["id"], "op-test-return-001", domain.ALLOWED_AFTERSALE_ACTIONS, db_path=test_env.db
    )
    assert again["replayed"] is True and again["request_id"] == first["request_id"]
    different_op = domain.commit_pending_action(
        "C1001", pending["id"], "op-test-return-002", domain.ALLOWED_AFTERSALE_ACTIONS, db_path=test_env.db
    )
    assert different_op["replayed"] is True and different_op["request_id"] == first["request_id"]
    conn = connect(test_env.db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM return_requests").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
    finally:
        conn.close()
    order = domain.get_order("C1001", "OW20260228002", db_path=test_env.db)["order"]
    assert order["items"][0]["status"] == "return_requested"
    assert order["items"][0]["after_sale"]["kind"] == "return"
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_return(sid, "C1001", "IT-228002-A", "quality_issue", db_path=test_env.db)
    assert e.value.code == "ITEM_NOT_ELIGIBLE"


def test_return_windows_and_reason_exclusions(test_env, monkeypatch):
    # Delivered 3 days ago: both quality issue and change-of-mind are in-window.
    sid = new_session(test_env, sid="S-window")
    assert domain.prepare_return(sid, "C1001", "IT-228002-A", "change_mind", db_path=test_env.db)["ok"]
    # New day: change_mind expired, quality issue still allowed until day 15.
    monkeypatch.setenv("ORDERWEAVE_NOW", "2026-03-15T10:00:00+08:00")
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_return("S-window", "C1001", "IT-228002-A", "change_mind", db_path=test_env.db)
    assert e.value.code == "NOT_ELIGIBLE" and "7" in e.value.message
    # Replace the pending quote with a quality quote; still inside the 15-day window at day 8.
    ok = domain.prepare_return("S-window", "C1001", "IT-228002-A", "quality_issue", db_path=test_env.db)
    assert ok["ok"]
    monkeypatch.setenv("ORDERWEAVE_NOW", "2026-03-23T10:00:00+08:00")
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_return("S-window", "C1001", "IT-228002-A", "quality_issue", db_path=test_env.db)
    assert e.value.code == "NOT_ELIGIBLE" and "15" in e.value.message
    # A long-expired keyboard cannot be returned for quality issue.
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_return("S-window", "C1001", "IT-110003-A", "quality_issue", db_path=test_env.db)
    assert e.value.code == "NOT_ELIGIBLE"
    # Non-returnable hygiene product: change of mind is rejected, quality issue is not blocked by that flag.
    sid3 = new_session(test_env, "C1003", "S-window-3")
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_return(sid3, "C1003", "IT-308023-A", "change_mind", db_path=test_env.db)
    assert e.value.code == "NOT_ELIGIBLE" and "贴身" in e.value.message
    assert domain.prepare_return(sid3, "C1003", "IT-308023-A", "quality_issue", db_path=test_env.db)["ok"]
    # Exchange is only for quality-style reasons.
    sid2 = new_session(test_env, "C1002", "S-window-2")
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_exchange(sid2, "C1002", "IT-307011-A", "change_mind", db_path=test_env.db)
    assert e.value.code == "NOT_ELIGIBLE"
    assert domain.prepare_exchange(sid2, "C1002", "IT-307011-A", "quality_issue", db_path=test_env.db)["ok"]


def test_cancel_ownership_and_superseding(test_env):
    sid = new_session(test_env)
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_cancel_order(sid, "C1001", "OW20260228002", db_path=test_env.db)
    assert e.value.code == "NOT_CANCELABLE"
    first = domain.prepare_cancel_order(sid, "C1001", "OW20260309001", db_path=test_env.db)["pending_action"]
    second = domain.prepare_cancel_order(sid, "C1001", "OW20260309001", db_path=test_env.db)["pending_action"]
    assert first["id"] != second["id"]
    with pytest.raises(domain.DomainError) as e:
        domain.commit_pending_action("C1001", first["id"], "op-test-cancel-001", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert e.value.code == "PENDING_NOT_ACTIVE"
    with pytest.raises(domain.DomainError) as e:
        domain.commit_pending_action("C1002", second["id"], "op-test-cancel-002", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert e.value.code == "PENDING_NOT_FOUND"
    committed = domain.commit_pending_action("C1001", second["id"], "op-test-cancel-003", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert committed["ok"] and committed["refund_amount"] == 299.0
    order = domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]
    assert order["status"] == "cancelled"
    replay = domain.commit_pending_action("C1001", second["id"], "op-test-cancel-003", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert replay["replayed"] is True and replay["status"] == "cancelled"


def test_address_stale_state_expiry_and_void(test_env, monkeypatch):
    sid = new_session(test_env)
    original = domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["address"]
    draft = domain.prepare_address_change(sid, "C1001", "OW20260309001", "上海市黄浦区南京东路 1 号", db_path=test_env.db)["pending_action"]
    conn = connect(test_env.db)
    try:
        conn.execute("UPDATE orders SET address=? WHERE order_no=?", ("被其他会话改掉的地址 123 号", "OW20260309001"))
    finally:
        conn.close()
    with pytest.raises(domain.DomainError) as e:
        domain.commit_pending_action("C1001", draft["id"], "op-test-addr-001", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert e.value.code == "STATE_CHANGED"
    # Restore, create another draft, then let its quote expire.
    conn = connect(test_env.db)
    try:
        conn.execute("UPDATE orders SET address=? WHERE order_no=?", (original, "OW20260309001"))
    finally:
        conn.close()
    draft2 = domain.prepare_address_change(sid, "C1001", "OW20260309001", "上海市黄浦区南京东路 1 号", db_path=test_env.db)["pending_action"]
    monkeypatch.setenv("ORDERWEAVE_NOW", "2026-03-10T10:31:00+08:00")
    with pytest.raises(domain.DomainError) as e:
        domain.commit_pending_action("C1001", draft2["id"], "op-test-addr-002", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert e.value.code == "PENDING_EXPIRED"
    monkeypatch.setenv("ORDERWEAVE_NOW", "2026-03-10T10:00:00+08:00")
    draft3 = domain.prepare_cancel_order(sid, "C1001", "OW20260309001", db_path=test_env.db)["pending_action"]
    voided = domain.void_pending_action("C1001", draft3["id"], domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert voided["ok"]
    with pytest.raises(domain.DomainError) as e:
        domain.commit_pending_action("C1001", draft3["id"], "op-test-cancel-void", domain.ALLOWED_ORDER_ACTIONS, db_path=test_env.db)
    assert e.value.code == "PENDING_NOT_ACTIVE"


def test_address_validation_and_exchange(test_env):
    sid = new_session(test_env)
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_address_change(sid, "C1001", "OW20260309001", "短", db_path=test_env.db)
    assert e.value.code == "INVALID_ADDRESS"
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_exchange(sid, "C1001", "IT-228002-A", "change_mind", db_path=test_env.db)
    assert e.value.code == "NOT_ELIGIBLE"
    exchanged = domain.prepare_exchange(sid, "C1001", "IT-228002-A", "quality_issue", db_path=test_env.db)["pending_action"]
    assert exchanged["title"] == "申请换货" and "¥0" not in str(exchanged["lines"])
    committed = domain.commit_pending_action("C1001", exchanged["id"], "op-test-exchange-001", domain.ALLOWED_AFTERSALE_ACTIONS, db_path=test_env.db)
    assert committed["kind"] == "exchange" and committed["refund_amount"] == 0.0
    order = domain.get_order("C1001", "OW20260228002", db_path=test_env.db)["order"]
    assert order["items"][0]["status"] == "exchange_requested"


def test_cross_account_isolation_and_search(test_env):
    with pytest.raises(domain.DomainError) as e:
        domain.get_order("C1001", "OW20260307011", db_path=test_env.db)
    assert e.value.code == "ORDER_NOT_FOUND"
    sid = new_session(test_env)
    with pytest.raises(domain.DomainError) as e:
        domain.prepare_cancel_order(sid, "C1001", "OW20260307011", db_path=test_env.db)
    assert e.value.code == "ORDER_NOT_FOUND"
    assert domain.search_knowledge("退货运费谁出", db_path=test_env.db)["hits"][0]["source_id"] == "POL-RET-7"
    guide = domain.get_troubleshooting_guide(sku="AUD-X1", db_path=test_env.db)["guide"]
    assert guide["guide_id"] == "GUIDE-AUD-X1" and len(guide["steps"]) >= 4
    product = domain.search_products("静界 X1 续航 防水", db_path=test_env.db)["products"][0]
    assert product["sku"] == "AUD-X1"


def test_ticket_idempotency_and_customer_scope(test_env):
    new_session(test_env, "C1001", "S-ticket-1")
    new_session(test_env, "C1002", "S-ticket-2")
    a = domain.create_escalation_ticket(
        "S-ticket-1", "C1001", "human_request", "high", "客户要求人工核实退款进度。", db_path=test_env.db
    )["ticket"]
    again = domain.create_escalation_ticket(
        "S-ticket-1", "C1001", "human_request", "high", "重复内容不应产生新工单。", db_path=test_env.db
    )
    assert again["existing"] is True and again["ticket"]["id"] == a["id"]
    b = domain.create_escalation_ticket(
        "S-ticket-2", "C1002", "complaint", "normal", "另一位客户的投诉。", db_path=test_env.db
    )["ticket"]
    assert b["id"] != a["id"]
    with pytest.raises(domain.DomainError) as e:
        domain.create_escalation_ticket("S-ticket-1", "C1002", "other", "normal", "不应允许的跨账号操作", db_path=test_env.db)
    assert e.value.code == "SESSION_NOT_FOUND"


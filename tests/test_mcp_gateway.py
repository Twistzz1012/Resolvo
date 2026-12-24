from __future__ import annotations

import os

import pytest

from orderweave import store
from orderweave.mcp_gateway import MCPGateway
from orderweave.roles import model_tools_for


async def test_stdio_mcp_servers_and_trusted_context(test_env, tmp_path):
    store.create_session("S-gw", "C1001", db_path=test_env.db)
    async with MCPGateway(
        test_env.db, now=os.environ.get("ORDERWEAVE_NOW"), log_dir=tmp_path / "mcp-logs"
    ) as gw:
        names = set(gw.tool_names())
        assert {
            "get_orders", "get_order", "prepare_cancel_order", "prepare_address_change",
            "search_knowledge", "search_products", "get_product", "get_troubleshooting_guide",
            "prepare_return", "prepare_exchange", "get_aftersale_status",
            "create_escalation_ticket", "get_ticket", "commit_order_action", "commit_aftersale_action",
        } <= names
        # Trusted fields are hidden from the model-facing schema.
        public = gw.public_input_schema("get_orders")
        assert "trusted_actor_id" not in public.get("properties", {})
        # The gateway injects a verified actor.
        result = await gw.call("get_orders", {}, actor_customer_id="C1001", session_id="S-gw")
        assert result["ok"] is True and result["count"] == 4
        result2 = await gw.call("get_orders", {}, actor_customer_id="C1002", session_id="S-gw")
        assert result2["ok"] is True and result2["count"] == 3
        # A model cannot spoof the trusted actor/session argument.
        spoof = await gw.call(
            "get_orders", {"trusted_actor_id": "C1002"}, actor_customer_id="C1001", session_id="S-gw"
        )
        assert spoof["ok"] is False and spoof["error"]["code"] == "INVALID_ARGUMENT"
        invalid = await gw.call("get_order", {}, actor_customer_id="C1001", session_id="S-gw")
        assert invalid["ok"] is False and invalid["error"]["code"] == "INVALID_ARGUMENT"
        kb = await gw.call("search_knowledge", {"query": "退货运费谁出"}, actor_customer_id="C1001", session_id="S-gw")
        assert kb["hits"][0]["source_id"] == "POL-RET-7"
        pending = await gw.call(
            "prepare_cancel_order", {"order_no": "OW20260309001"},
            actor_customer_id="C1001", session_id="S-gw",
        )
        assert pending["ok"] is True and pending["pending_action"]["title"] == "取消订单"
        ticket = await gw.call(
            "create_escalation_ticket",
            {"reason_code": "human_request", "priority": "normal", "summary": "客户要求人工核实。"},
            actor_customer_id="C1001", session_id="S-gw",
        )
        assert ticket["ok"] is True and ticket["ticket"]["status"] == "open"


async def test_role_tool_schemas_are_scoped(test_env, tmp_path):
    store.create_session("S-gw-role", "C1001", db_path=test_env.db)
    async with MCPGateway(test_env.db, now=os.environ.get("ORDERWEAVE_NOW"), log_dir=tmp_path / "mcp-logs") as gw:
        names = lambda role, mode: {t["function"]["name"] for t in model_tools_for(gw, role, mode)}
        r = names("reception", "multi")
        assert {"get_orders", "prepare_cancel_order", "prepare_address_change", "handoff_to_agent"} <= r
        assert "prepare_return" not in r and "commit_order_action" not in r and "create_escalation_ticket" not in r
        rt = names("tech", "multi")
        assert "get_troubleshooting_guide" in rt and "prepare_return" not in rt and "handoff_to_agent" in rt
        ret = names("returns", "multi")
        assert {"prepare_return", "prepare_exchange"} <= ret and "prepare_cancel_order" not in ret
        esc = names("escalation", "multi")
        assert "create_escalation_ticket" in esc and "handoff_to_agent" not in esc
        general = names("generalist", "single")
        assert "create_escalation_ticket" in general and "prepare_return" in general and "prepare_cancel_order" in general
        assert "handoff_to_agent" not in general
        assert not ({"commit_order_action", "commit_aftersale_action", "void_order_action", "void_aftersale_action"} & general)
        assert "handoff_to_agent" not in names("generalist", "multi")


from __future__ import annotations

import httpx

from orderweave import domain, store
from orderweave.api import create_app
from orderweave.offline import OfflineRuleModel
from orderweave.orchestrator import OrderWeaveOrchestrator


class _Client:
    def __init__(self, test_env):
        self.test_env = test_env
        self.orch = None
        self.client = None

    async def __aenter__(self):
        self.orch = OrderWeaveOrchestrator(
            self.test_env.settings, db_path=self.test_env.db,
            model=OfflineRuleModel(), auto_seed=False,
        )
        await self.orch.start()
        app = create_app(orchestrator=self.orch)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self.client:
            await self.client.aclose()
        if self.orch:
            await self.orch.stop()


async def _login(client: httpx.AsyncClient, phone="13800001001", mode="multi"):
    response = await client.post("/api/auth/login", json={"phone": phone, "code": "123456", "mode": mode})
    assert response.status_code == 200, response.text
    return response.json()


async def test_api_maps_state_conflict_to_structured_409(test_env, monkeypatch):
    async with _Client(test_env) as ctx:
        login = await _login(ctx.client)
        sid = login["state"]["session_id"]

        async def _conflict(*args, **kwargs):
            raise store.StateConflict("会话状态已被其他操作更新，请重试。")

        monkeypatch.setattr(ctx.orch, "handle_user_message", _conflict)
        response = await ctx.client.post(
            f"/api/sessions/{sid}/messages", json={"content": "帮我查一下订单"}
        )
        assert response.status_code == 409
        body = response.json()
        assert body["ok"] is False
        assert body["error"]["code"] == "STATE_CONFLICT"
        assert "重试" in body["error"]["message"]


async def test_api_health_login_chat_confirm(test_env):
    async with _Client(test_env) as ctx:
        c = ctx.client
        health = (await c.get("/api/health")).json()
        assert health["ok"] and health["config"]["provider"] == "offline"
        customers = (await c.get("/api/demo/customers")).json()["customers"]
        assert len(customers) == 3 and customers[0]["demo_code"] == "123456"

        bad = await c.post("/api/auth/login", json={"phone": "13800001001", "code": "000000"})
        assert bad.status_code == 401 and bad.json()["error"]["code"] == "AUTH_FAILED"

        login = await _login(c)
        sid = login["state"]["session_id"]
        assert login["snapshot"]["state"]["mode"] == "multi"
        assert login["snapshot"]["messages"] == []

        sent = await c.post(f"/api/sessions/{sid}/messages", json={"content": "把订单 OW20260309001 取消"})
        assert sent.status_code == 200, sent.text
        body = sent.json()
        assert body["state"]["phase"] == "awaiting_confirmation"
        assert body["pending_action"]["title"] == "取消订单"
        snap = (await c.get(f"/api/sessions/{sid}")).json()
        assert snap["pending_action"]["id"] == body["pending_action"]["id"]
        assert len(snap["messages"]) == 2
        assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "paid"

        confirmed = await c.post(f"/api/sessions/{sid}/confirm", json={"decision": "confirm"})
        assert confirmed.status_code == 200, confirmed.text
        data = confirmed.json()
        assert data["state"]["phase"] == "active" and data["pending_action"] is None
        assert data["snapshot"]["state"]["phase"] == "active"
        assert domain.get_order("C1001", "OW20260309001", db_path=test_env.db)["order"]["status"] == "cancelled"
        trace = (await c.get(f"/api/sessions/{sid}/trace")).json()
        assert any(t["tool"] == "commit_order_action" and t["role"] == "system" for t in trace["trace"])


async def test_api_operator_ticket_flow(test_env):
    async with _Client(test_env) as ctx:
        c = ctx.client
        login = await _login(c)
        sid = login["state"]["session_id"]
        human = await c.post(f"/api/sessions/{sid}/messages", json={"content": "转人工"})
        assert human.status_code == 200
        body = human.json()
        assert body["state"]["phase"] == "waiting_human"
        ticket_id = body["ticket"]["id"]
        tickets = (await c.get("/api/agent/tickets?status=open")).json()["tickets"]
        assert [t["id"] for t in tickets] == [ticket_id]
        detail = (await c.get(f"/api/agent/tickets/{ticket_id}")).json()["ticket"]
        assert detail["status"] == "open" and detail["messages"]

        claim = await c.post(f"/api/agent/tickets/{ticket_id}/claim", json={"agent_name": "小王"})
        assert claim.json()["ticket"]["status"] == "claimed"
        reply = await c.post(
            f"/api/agent/tickets/{ticket_id}/reply",
            json={"agent_name": "小王", "content": "您好，我是人工坐席小王，正在为您处理。"},
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["message"]["role"] == "human"
        snap = (await c.get(f"/api/sessions/{sid}")).json()
        assert snap["state"]["phase"] == "waiting_human"
        assert snap["messages"][-1]["content"].startswith("您好，我是人工坐席")
        assert snap["ticket"]["assigned_to"] == "小王"

        resolved = await c.post(f"/api/agent/tickets/{ticket_id}/resolve", json={"agent_name": "小王"})
        assert resolved.status_code == 200
        assert resolved.json()["ticket"]["status"] == "resolved"
        assert resolved.json()["session_state"]["phase"] == "active"
        after = await c.post(f"/api/sessions/{sid}/messages", json={"content": "退货运费谁出"})
        assert after.status_code == 200
        assert "POL-RET-7" in after.json()["messages"][0]["content"]


async def test_api_errors_validation_and_pages(test_env):
    async with _Client(test_env) as ctx:
        c = ctx.client
        index = await c.get("/")
        assert index.status_code == 200 and "OrderWeave" in index.text and "/static/app.js" in index.text
        agent = await c.get("/agent")
        assert agent.status_code == 200 and "人工坐席台" in agent.text
        assert (await c.get("/static/style.css")).status_code == 200
        assert (await c.get("/static/app.js")).status_code == 200
        assert (await c.get("/static/agent.js")).status_code == 200
        missing = await c.get("/api/sessions/S-does-not-exist")
        assert missing.status_code in (400, 404)
        assert missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
        bad_body = await c.post("/api/sessions/nope/messages", json={"content": ""})
        assert bad_body.status_code == 422
        # login in single baseline mode works through the same API
        single = await _login(c, mode="single")
        assert single["state"]["mode"] == "single"
        sent = await c.post(
            f"/api/sessions/{single['state']['session_id']}/messages",
            json={"content": "帮我查一下我的订单"},
        )
        assert sent.status_code == 200 and sent.json()["roles"] == ["generalist"]

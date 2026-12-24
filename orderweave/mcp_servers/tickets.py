from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .. import domain, store
from .common import safe_call


mcp = FastMCP("orderweave-tickets")


@mcp.tool()
def create_escalation_ticket(
    reason_code: str, priority: str, summary: str,
    trusted_session_id: str, trusted_actor_id: str,
) -> dict:
    """创建人工升级工单并转交人工坐席队列。
    reason_code: human_request(用户要人工)、complaint(投诉)、tech_unresolved(技术未解决)、
    policy_exception(政策例外)、other；priority: low/normal/high/urgent。
    summary 写清客户诉求、已验证事实与已尝试动作。创建后 AI 不再自动回复。"""
    return safe_call(
        domain.create_escalation_ticket, session_id=trusted_session_id,
        customer_id=trusted_actor_id, reason_code=reason_code, priority=priority, summary=summary,
    )


@mcp.tool()
def get_ticket(ticket_id: str, trusted_actor_id: str) -> dict:
    """查询当前客户名下工单状态。"""
    try:
        out = domain.get_ticket(ticket_id)
    except domain.DomainError as exc:
        return exc.as_dict()
    if out.get("ticket", {}).get("customer_id") != trusted_actor_id:
        return {"ok": False, "error": {"code": "TICKET_NOT_FOUND", "message": "工单不存在。"}}
    return out


if __name__ == "__main__":
    mcp.run(transport="stdio")


from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .. import domain
from .common import safe_call


mcp = FastMCP("orderweave-aftersales")


@mcp.tool()
def get_aftersale_status(order_no: str | None = None, trusted_actor_id: str = "") -> dict:
    """查询当前客户已提交的退货/换货申请及状态，可按订单号过滤。"""
    return safe_call(domain.get_aftersale_status, customer_id=trusted_actor_id, order_no=order_no)


@mcp.tool()
def prepare_return(
    item_id: str, reason_code: str, trusted_session_id: str, trusted_actor_id: str
) -> dict:
    """校验退货资格并创建“申请退货”待确认草案（不直接提交）。
    reason_code 可选：quality_issue(质量问题)、wrong_item(发错货)、missing_part(少件/缺件)、
    damaged(运输破损)、change_mind(七天无理由)。提交前必须让用户确认报价。"""
    return safe_call(
        domain.prepare_return, session_id=trusted_session_id, customer_id=trusted_actor_id,
        item_id=item_id, reason_code=reason_code,
    )


@mcp.tool()
def prepare_exchange(
    item_id: str, reason_code: str, trusted_session_id: str, trusted_actor_id: str
) -> dict:
    """校验换货资格并为质量问题创建“申请换货”待确认草案（不直接提交）。
    reason_code 不支持 change_mind；可传 quality_issue、wrong_item、missing_part、damaged。"""
    return safe_call(
        domain.prepare_exchange, session_id=trusted_session_id, customer_id=trusted_actor_id,
        item_id=item_id, reason_code=reason_code,
    )


@mcp.tool()
def commit_aftersale_action(pending_id: str, operation_id: str, trusted_actor_id: str) -> dict:
    """【仅系统调用】执行已由用户确认的退货/换货草案。模型不可直接调用。"""
    return safe_call(
        domain.commit_pending_action, customer_id=trusted_actor_id, pending_id=pending_id,
        operation_id=operation_id, allowed_types=domain.ALLOWED_AFTERSALE_ACTIONS,
    )


@mcp.tool()
def void_aftersale_action(pending_id: str, trusted_actor_id: str) -> dict:
    """【仅系统调用】作废用户已放弃的退货/换货待确认草案。"""
    return safe_call(
        domain.void_pending_action, customer_id=trusted_actor_id, pending_id=pending_id,
        allowed_types=domain.ALLOWED_AFTERSALE_ACTIONS,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")


from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .. import domain
from .common import safe_call


mcp = FastMCP("orderweave-orders")


@mcp.tool()
def get_orders(trusted_actor_id: str) -> dict:
    """查询当前登录客户的订单列表。返回订单号、状态、商品、金额、地址和物流摘要。"""
    return safe_call(domain.get_orders, customer_id=trusted_actor_id)


@mcp.tool()
def get_order(order_no: str, trusted_actor_id: str) -> dict:
    """查询当前登录客户的一笔订单详情，包括商品 item_id、状态、金额、地址、物流和售后记录。"""
    return safe_call(domain.get_order, customer_id=trusted_actor_id, order_no=order_no)


@mcp.tool()
def prepare_cancel_order(order_no: str, trusted_session_id: str, trusted_actor_id: str) -> dict:
    """为待发货订单创建“取消订单”待确认草案。不会直接取消；用户确认后由系统执行。"""
    return safe_call(
        domain.prepare_cancel_order, session_id=trusted_session_id,
        customer_id=trusted_actor_id, order_no=order_no,
    )


@mcp.tool()
def prepare_address_change(
    order_no: str, new_address: str, trusted_session_id: str, trusted_actor_id: str
) -> dict:
    """为待发货订单创建“修改收货地址”待确认草案。不会直接修改；用户确认后由系统执行。"""
    return safe_call(
        domain.prepare_address_change, session_id=trusted_session_id,
        customer_id=trusted_actor_id, order_no=order_no, new_address=new_address,
    )


@mcp.tool()
def commit_order_action(pending_id: str, operation_id: str, trusted_actor_id: str) -> dict:
    """【仅系统调用】执行已由用户确认的取消订单或改地址草案。模型不可直接调用。"""
    return safe_call(
        domain.commit_pending_action, customer_id=trusted_actor_id, pending_id=pending_id,
        operation_id=operation_id, allowed_types=domain.ALLOWED_ORDER_ACTIONS,
    )


@mcp.tool()
def void_order_action(pending_id: str, trusted_actor_id: str) -> dict:
    """【仅系统调用】作废用户已放弃的订单类待确认草案。"""
    return safe_call(
        domain.void_pending_action, customer_id=trusted_actor_id, pending_id=pending_id,
        allowed_types=domain.ALLOWED_ORDER_ACTIONS,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")


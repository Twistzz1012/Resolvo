from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .. import domain
from .common import safe_call


mcp = FastMCP("orderweave-knowledge")


@mcp.tool()
def search_knowledge(query: str, category: str | None = None) -> dict:
    """检索退货、取消、改地址、运费、退款、保修等官方政策。返回 source_id 与政策原文，回答时请引用来源。"""
    return safe_call(domain.search_knowledge, query=query, category=category)


@mcp.tool()
def search_products(query: str) -> dict:
    """按名称或用途检索商品，返回 SKU、名称、价格、规格和保修信息。"""
    return safe_call(domain.search_products, query=query)


@mcp.tool()
def get_product(sku: str) -> dict:
    """按 SKU 精确查询商品参数、价格、保修与是否支持七天无理由退货。"""
    return safe_call(domain.get_product, sku=sku)


@mcp.tool()
def get_troubleshooting_guide(symptom: str = "", sku: str | None = None) -> dict:
    """获取商品官方排障指南。已知 SKU 时优先传 sku，同时可附 symptom；返回逐步操作步骤和 guide_id。"""
    return safe_call(domain.get_troubleshooting_guide, symptom=symptom, sku=sku)


if __name__ == "__main__":
    mcp.run(transport="stdio")


from __future__ import annotations

from .schemas import IntentName, Role
from .mcp_gateway import MCPGateway


ROLE_LABELS = {
    "reception": "接待",
    "tech": "技术支持",
    "returns": "退货办理",
    "escalation": "人工升级",
    "generalist": "单 Agent 综合客服",
}

INTENT_TO_ROLE: dict[str, Role] = {
    "order_service": "reception",
    "product_consult": "reception",
    "policy_faq": "reception",
    "tech_support": "tech",
    "return_exchange": "returns",
    "human_service": "escalation",
    "other": "reception",
}
ROLE_TO_INTENT: dict[str, IntentName] = {
    "reception": "order_service",
    "tech": "tech_support",
    "returns": "return_exchange",
    "escalation": "human_service",
}

RECEPTION_TOOLS = {
    "get_orders", "get_order", "search_knowledge", "search_products", "get_product",
    "prepare_cancel_order", "prepare_address_change", "get_aftersale_status",
}
TECH_TOOLS = {
    "get_orders", "get_order", "search_knowledge", "search_products", "get_product",
    "get_troubleshooting_guide",
}
RETURNS_TOOLS = {
    "get_orders", "get_order", "search_knowledge", "get_product", "get_aftersale_status",
    "prepare_return", "prepare_exchange",
}
ESCALATION_TOOLS = {
    "get_orders", "get_order", "search_knowledge", "create_escalation_ticket", "get_ticket",
}

INTERNAL_TOOLS = {
    "commit_order_action", "commit_aftersale_action", "void_order_action", "void_aftersale_action",
}

ROLE_TOOLS: dict[str, set[str]] = {
    "reception": RECEPTION_TOOLS,
    "tech": TECH_TOOLS,
    "returns": RETURNS_TOOLS,
    "escalation": ESCALATION_TOOLS,
    "generalist": set().union(
        RECEPTION_TOOLS, TECH_TOOLS, RETURNS_TOOLS, ESCALATION_TOOLS
    ),
    "system": set().union(
        RECEPTION_TOOLS, TECH_TOOLS, RETURNS_TOOLS, ESCALATION_TOOLS, INTERNAL_TOOLS
    ),
}

HANDOFF_TOOL = {
    "type": "function",
    "function": {
        "name": "handoff_to_agent",
        "description": (
            "把当前会话交接给更合适的专职角色，并附上结构化原因。只有在当前角色无法完成、"
            "需要退换货政策办理或需要人工介入时调用。调用后由编排层交接，不要自己继续回答。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "to_role": {
                    "type": "string",
                    "enum": ["reception", "tech", "returns", "escalation"],
                    "description": "接收会话的角色：reception 接待、tech 技术支持、returns 退货办理、escalation 人工升级。",
                },
                "reason": {
                    "type": "string",
                    "description": "简短说明交接原因和已验证的关键事实，不超过 300 字。",
                },
            },
            "required": ["to_role", "reason"],
        },
    },
}


def model_tools_for(gateway: MCPGateway, role: str, mode: str) -> list[dict]:
    """Return OpenAI-format tools allowed for this role; internal writes are never exposed."""
    allowed = ROLE_TOOLS[role] - INTERNAL_TOOLS
    tools = [gateway.openai_tool(name) for name in sorted(allowed) if name in gateway.tool_names()]
    if mode == "multi" and role in ("reception", "tech", "returns"):
        tools.append(HANDOFF_TOOL)
    return tools


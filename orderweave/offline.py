"""Deterministic no-API-key fallback.

This is a rules-based stand-in for an LLM used for local demo/testing. It is
deliberately labelled "offline-rules" everywhere and must not be presented as
real model performance. Real single-vs-multi comparisons require a configured
OpenAI-compatible model.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .model import ModelReply, TriageOutcome, ToolCall
from .roles import INTENT_TO_ROLE, ROLE_TO_INTENT
from .schemas import Intent, TriageResult, Usage


PRODUCT_ALIASES = {
    "AUD-X1": ["耳机", "静界", "aud-x1", "降噪"],
    "CHG-65W": ["充电器", "疾充", "chg-65w", "氮化镓"],
    "KBD-K3": ["键盘", "轻羽", "kbd-k3"],
    "COF-C2": ["咖啡机", "晨露", "cof-c2"],
    "MUG-G1": ["保温杯", "星尘", "mug-g1"],
    "HYG-MASK": ["洁面巾", "洗脸巾", "净透", "hyg-mask", "洁面"],
}

_ORDER_NO_RE = re.compile(r"\bOW\d{6,}\b", re.I)
_ITEM_ID_RE = re.compile(r"\bIT-[A-Z0-9-]+\b", re.I)


def _has(text: str, *words: str) -> bool:
    return any(w in text for w in words)


def _slots(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    m = _ORDER_NO_RE.search(text.upper())
    if m:
        out["order_no"] = m.group(0)
    m = _ITEM_ID_RE.search(text.upper())
    if m:
        out["item_id"] = m.group(0)
    for sku in PRODUCT_ALIASES:
        if sku.lower() in text.lower():
            out["sku"] = sku
            break
    reason = _reason_from_text(text)
    if reason:
        out["reason_code"] = reason
    addr = _extract_address(text, text)
    if addr:
        out["new_address"] = addr
    return out


def _is_human_service(text: str) -> bool:
    return bool(re.search(r"(转|找|要|接|换|叫).{0,3}人工|人工客服|人工坐席|真人客服|投诉|差评|曝光|12315|消协|消费者协会|举报|律师|经理|主管", text))


def _is_human_explicit(text: str) -> bool:
    return bool(re.search(r"(转|找|要|接|换|叫).{0,3}人工|人工客服|人工坐席|真人客服|人工处理", text))


def _has_problem(text: str) -> bool:
    return _has(
        text,
        "没声音", "没声", "无声", "不响", "打不开", "连不上", "无法", "故障", "失灵",
        "漏水", "不出水", "充不进", "不充电", "没反应", "发热", "失灵", "坏了", "不工作",
        "断连", "连不上", "不亮", "不能用", "用不了", "不出咖啡", "出问题", "异常", "没声音",
    )


def _is_tech_question(text: str) -> bool:
    return _has_problem(text) or _has(
        text, "怎么用", "如何使用", "怎么连接", "怎么配对", "怎么设置", "怎么重置", "怎么清洗", "怎么除垢"
    )


def _is_return_action(text: str) -> bool:
    action = re.search(r"我要退|我想退|想退|要退|帮我退|给我退|申请退|退掉|直接退|退了吧|退这个|退货吧|退款吧|申请退货|申请退款|我要换|我想换|要换货|申请换|换货|换个新|换新机|换一个", text)
    if not action and "无理由退货" in text and _has(text, "我要", "我想", "申请", "办理", "帮我", "给我", "要求"):
        action = re.search(r"无理由退货", text)
    if action:
        # "换一个地址" is an address change, not exchange.
        if "换" in action.group(0) and not re.search(r"换货|换个新|换新机|换一个(?!地址)", text):
            return False
        return True
    return False


def _is_aftersale_status_query(text: str) -> bool:
    return _has(text, "退货进度", "退款进度", "换货进度", "售后进度", "退货状态", "退款状态", "售后状态", "审核结果", "走到哪", "处理到哪", "到哪一步")


def _is_policy_faq(text: str) -> bool:
    return _has(
        text, "政策", "规则", "流程", "条件", "运费", "谁出", "包邮", "多久", "几天", "时效",
        "到账", "保修", "质保", "怎么退", "如何退", "七天", "7天", "15天", "十五天",
        "能退吗", "可以退吗", "能退么", "可以退么", "退吗", "怎么取消", "如何取消", "保修多久",
    )


def _is_product_consult(text: str) -> bool:
    return _has(
        text, "参数", "续航", "价格", "多少钱", "库存", "有货", "推荐", "对比", "哪个好",
        "颜色", "规格", "重量", "防水", "功能", "性价比", "有什么区别", "支持什么", "材质", "多少毫安",
    )


def _is_order_query(text: str) -> bool:
    if _ORDER_NO_RE.search(text):
        return True
    return _has(text, "订单", "物流", "快递", "单号", "发货", "到哪", "送到", "还没到", "什么时候到", "几天到", "配送", "签收")


def _is_cancel(text: str) -> bool:
    if "取消" not in text:
        return False
    if re.search(r"规则|政策|流程|时效|多久|怎么|如何|能否|是否能|可以取消吗|能取消吗", text) and not re.search(r"帮我|我要|我想|把|申请|直接|给我|现在", text):
        return False
    return True


def _is_address_change(text: str) -> bool:
    return _has(text, "地址") and _has(text, "改", "换", "修改", "写错", "填错", "变更为")


def _reason_from_text(text: str) -> str | None:
    if _has(text, "发错", "发成", "寄错", "寄成"):
        return "wrong_item"
    if _has(text, "少件", "缺件", "少发", "漏发", "少了一个", "少了个"):
        return "missing_part"
    if _has(text, "破损", "压坏", "压扁", "碎了", "摔裂", "裂了", "运输损坏"):
        return "damaged"
    if _has(text, "没声音", "没声", "不响", "打不开", "连不上", "无法", "故障", "失灵", "漏水", "不出水",
            "充不进", "不充电", "没反应", "坏了", "不工作", "断连", "按键不灵", "质量"):
        return "quality_issue"
    if _has(text, "不想要", "不喜欢", "买错", "拍错", "无理由", "不合适", "后悔", "买多了"):
        return "change_mind"
    return None


def _extract_address(last_user: str, context: str) -> str | None:
    m = re.search(
        r"(?:改成|改为|改成|换到|换为|改到|改至|修改为|变更为|新地址(?:是|为)?|地址(?:是|为)?|送到)\s*[：:，,]?\s*(.+)$",
        last_user.strip(),
    )
    candidate = m.group(1).strip("。！!，, ") if m else ""
    candidate = re.sub(r"^(改成|改为|换到|换为|改到|改至|修改为|变更为|改成|送到|是|为)\s*", "", candidate).strip()
    if candidate and len(candidate) >= 6:
        return candidate[:200]
    # Follow-up: assistant asked for the address; the next user message is just the address.
    if _is_address_change(context) and len(last_user.strip()) >= 6 and re.search(r"[省市县区路街号栋室园村镇]", last_user):
        return last_user.strip()[:200]
    return None


def rule_triage(text: str, state: Any = None) -> TriageResult:
    text = (text or "").strip()
    low = text
    intents: list[Intent] = []
    last_role = getattr(state, "last_role", None)
    last_intent = getattr(state, "last_intent", None)

    # Pure politeness should not inherit the previous role through the follow-up heuristic.
    if re.fullmatch(r"[\s，。！？,.!?]*(谢谢|感谢|多谢|辛苦你|辛苦了|好的|好|行|嗯|哦|ok|OK|hello|hi|你好|您好|在吗|确认|确定)[\s，。！？,.!?]*", low):
        sentiment = "positive" if _has(low, "谢谢", "感谢", "多谢", "辛苦") else "neutral"
        return TriageResult(
            intents=[Intent(name="other", subtype="greeting" if _has(low, "你好", "您好", "hi", "hello", "在吗") else "thanks", confidence=0.92, evidence=text[:80])],
            slots={}, sentiment=sentiment, human_request=False, risk_level="low",
            needs_clarification=False, clarify_question=None,
        )

    human = _is_human_service(low)
    ret = _is_return_action(low) or _is_aftersale_status_query(low)
    tech = _is_tech_question(low) and not ret
    order = _is_cancel(low) or _is_address_change(low) or _is_order_query(low)
    product = _is_product_consult(low)
    policy = _is_policy_faq(low)
    confident = False

    def add(name: str, conf: float, subtype: str | None = None, evidence: str | None = None) -> None:
        if any(i.name == name for i in intents):
            return
        intents.append(Intent(name=name, subtype=subtype, confidence=conf, evidence=(evidence or text)[:80]))

    if human:
        subtype = "human_request" if _is_human_explicit(low) else "complaint"
        add("human_service", 0.95, subtype, text[:80])
        confident = True
    if ret:
        subtype = "status" if _is_aftersale_status_query(low) else ("exchange" if "换" in low and "退" not in low else "return")
        add("return_exchange", 0.92, subtype, text[:80])
        confident = True
    # A return request plus an explicit separate order/logistics question is multi-intent.
    if ret and _has(low, "物流", "快递", "查订单", "查一下订单", "另一单", "另一个订单"):
        add("order_service", 0.8, "logistics", text[:80])
    if not human and tech:
        add("tech_support", 0.9, "troubleshoot", text[:80])
        confident = True
    if not human and not ret and order:
        if _is_cancel(low):
            subtype = "cancel_order"
        elif _is_address_change(low):
            subtype = "change_address"
        elif _has(low, "物流", "快递", "到哪", "单号"):
            subtype = "logistics"
        else:
            subtype = "query_order"
        add("order_service", 0.9, subtype, text[:80])
        confident = True
    if not human and not ret and not tech and not order and product:
        add("product_consult", 0.86, "spec", text[:80])
        confident = True
    if not human and not ret and not tech and not order and not product and policy:
        if _has(low, "保修", "质保"):
            subtype = "warranty"
        elif _has(low, "运费", "包邮", "发货"):
            subtype = "shipping"
        else:
            subtype = "returns"
        add("policy_faq", 0.86, subtype, text[:80])
        confident = True

    # Short/elliptical reply while a role is waiting for a slot: stay with that role's intent.
    if not confident and last_role in ROLE_TO_INTENT:
        conf = 0.62 if len(text) <= 16 else 0.52
        add(ROLE_TO_INTENT[last_role], conf, "follow_up", text[:80])

    if not intents:
        add("other", 0.7, "other", text[:80])

    sentiment = "neutral"
    if _has(low, "垃圾", "骗", "滚", "太差", "什么破", "气死", "曝光", "投诉", "差评", "忍无可忍"):
        sentiment = "angry"
    elif _has(low, "无语", "失望", "不满", "怎么回事", "为什么还", "太慢", "烦"):
        sentiment = "frustrated"
    elif _has(low, "谢谢", "感谢", "好的", "满意", "不错"):
        sentiment = "positive"
    risk = "high" if _has(low, "12315", "消协", "曝光", "律师", "起诉", "举报", "受伤", "起火", "漏电", "医院", "媒体") else ("medium" if human else "low")
    unclear = (not confident and last_role not in ROLE_TO_INTENT) or intents[0].name == "other" and len(text) <= 3 and text not in {"你好", "在吗", "hi", "hi", "嗯", "哦", "谢谢"}
    clarify = "请问您是想咨询订单、退换货，还是商品使用问题呢？" if unclear else None
    return TriageResult(
        intents=intents,
        slots=_slots(text),
        sentiment=sentiment,  # type: ignore[arg-type]
        human_request=_is_human_explicit(low),
        risk_level=risk,  # type: ignore[arg-type]
        needs_clarification=bool(unclear),
        clarify_question=clarify,
    )


def _result(results: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for item in reversed(results):
        if item.get("name") == name:
            return item.get("result", {})
    return None


def _err_text(res: dict[str, Any]) -> str:
    return (res.get("error") or {}).get("message", "操作没有成功，请稍后再试。")


def _pending_text(res: dict[str, Any]) -> str:
    pa = res.get("pending_action") or {}
    lines = pa.get("lines") or []
    rows = "\n".join(f"- {line.get('label')}：{line.get('value')}" for line in lines)
    return (
        f"已为您准备好「{pa.get('title', '待确认操作')}」的确认草案，尚未提交：\n{rows}\n"
        "请回复“确认”提交，或回复“取消”放弃。"
    )


def _orders_summary(res: dict[str, Any]) -> str:
    orders = res.get("orders") or []
    if not orders:
        return "当前账号下还没有订单。"
    lines = ["为您查到以下订单："]
    for o in orders[:5]:
        items = "、".join(f"{i['name']}×{i['quantity']}" for i in o.get("items", []))
        extra = f"，物流单号 {o['tracking_no']}" if o.get("tracking_no") else ""
        lines.append(f"- {o['order_no']}（{o['status_label']}）：{items}，实付 ¥{o['total_amount']:.2f}{extra}")
    lines.append("需要办理取消、改地址或退换货，请告诉我具体订单号和诉求。")
    return "\n".join(lines)


def _products_summary(res: dict[str, Any]) -> str:
    products = res.get("products") or []
    if not products:
        return "暂时没有找到匹配的商品，可以换个关键词或告诉我具体型号。"
    lines = ["为您找到以下相关商品："]
    for p in products[:3]:
        specs = "，".join(f"{k}：{v}" for k, v in list((p.get("specs") or {}).items())[:6])
        lines.append(f"- {p['name']}（SKU {p['sku']}），¥{p['price']:.2f}。{specs}")
    return "\n".join(lines)


def _kb_summary(res: dict[str, Any]) -> str:
    hits = res.get("hits") or []
    if not hits:
        return "暂时没有查到对应的官方政策。为避免说错，我可以为您转接人工客服确认。"
    top = hits[0]
    extra = ""
    if len(hits) > 1 and hits[1].get("source_id") != top["source_id"]:
        extra = ""
    return f"{top['content']} [{top['source_id']}]{extra}"


def _product_score(sku: str, text: str) -> int:
    low = text.lower()
    return sum(1 for a in PRODUCT_ALIASES.get(sku, []) if a.lower() in low) + (5 if sku.lower() in low else 0)


def _choose_order(orders: list[dict[str, Any]], text: str) -> dict[str, Any] | None:
    mentioned = [m.upper() for m in _ORDER_NO_RE.findall(text)]
    if mentioned:
        for o in orders:
            if o["order_no"] in mentioned:
                return o
        return None
    if len(orders) == 1:
        return orders[0]
    return None


def _choose_item(
    orders: list[dict[str, Any]], text: str, direct_text: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    direct = direct_text if direct_text is not None else text
    mentioned = [m.upper() for m in _ITEM_ID_RE.findall(direct)]
    if mentioned:
        for o in orders:
            for item in o.get("items", []):
                if item["item_id"] in mentioned:
                    return o, item
        return None
    mentioned_orders = [m.upper() for m in _ORDER_NO_RE.findall(direct)]
    pools = []
    for o in orders:
        if mentioned_orders and o["order_no"] not in mentioned_orders:
            continue
        for item in o.get("items", []):
            if item.get("status") == "normal" and o.get("status") == "delivered":
                pools.append((o, item))
    scored = [(sum(_product_score(i["sku"], text) for _ in [0]), o, i) for o, i in pools]
    scored = [(s, o, i) for s, o, i in scored if s > 0]
    if scored:
        scored.sort(key=lambda x: (x[0], x[1]["delivered_at"] or ""), reverse=True)
        return scored[0][1], scored[0][2]
    if len(pools) == 1:
        return pools[0]
    return None


def _error_or_pending(res: dict[str, Any], title: str = "") -> str:
    if res.get("ok") and res.get("pending_action"):
        return _pending_text(res)
    if res.get("ok"):
        return json.dumps(res, ensure_ascii=False)
    return _err_text(res)


def _plan_reception(
    state: Any, intent: str, last_user: str, context: str, results: list[dict[str, Any]], available: set[str]
) -> tuple[str, str, dict[str, Any]]:
    low = last_user.lower()
    ctx = context.lower()
    if _is_human_service(last_user) and "handoff_to_agent" in available:
        return ("tool", "handoff_to_agent", {"to_role": "escalation", "reason": "客户明确要求人工或投诉"})
    order_res = _result(results, "get_orders")
    if intent == "policy_faq":
        res = _result(results, "search_knowledge")
        if res is None and "search_knowledge" in available:
            return ("tool", "search_knowledge", {"query": last_user})
        if res is None:
            return ("final", "请告诉我您想了解的具体政策，我来为您查询。")
        return ("final", _kb_summary(res))
    if intent == "product_consult":
        res = _result(results, "search_products")
        if res is None and "search_products" in available:
            return ("tool", "search_products", {"query": last_user})
        if res is None:
            return ("final", "请告诉我您想了解的商品型号或品类。")
        return ("final", _products_summary(res))
    if _is_aftersale_status_query(last_user) or _is_aftersale_status_query(ctx):
        res = _result(results, "get_aftersale_status")
        if res is None and "get_aftersale_status" in available:
            return ("tool", "get_aftersale_status", {})
        if res is None:
            return ("final", "当前没有可查询的售后记录。")
        if not res.get("ok"):
            return ("final", _err_text(res))
        reqs = res.get("requests") or []
        if not reqs:
            return ("final", "没有查到已提交的退换货申请。如需办理，请告诉我订单和具体商品。")
        return ("final", "您的售后申请：\n" + "\n".join(
            f"- {r['id']}：{r['kind_label']} {r['reason_label']}，{r['status_label']}，退款 ¥{r['refund_amount']:.2f}" for r in reqs
        ))
    last_is_returnish = _has(last_user, "退货", "退款", "换货")
    is_cancel = _is_cancel(last_user) or (
        _is_cancel(ctx) and not last_is_returnish and bool(_ORDER_NO_RE.search(last_user)) and len(last_user) <= 40
    )
    is_addr = _is_address_change(last_user) or (
        intent == "order_service" and _is_address_change(ctx)
        and _extract_address(last_user, ctx) is not None and not is_cancel
    )
    if intent == "order_service" and (is_cancel or is_addr):
        if order_res is None and "get_orders" in available:
            return ("tool", "get_orders", {})
        if order_res is None or not order_res.get("ok"):
            return ("final", _err_text(order_res or {}))
        orders = order_res.get("orders") or []
        mentioned = [m.upper() for m in _ORDER_NO_RE.findall(context)]
        chosen = None
        if mentioned:
            chosen = next((o for o in orders if o["order_no"] in mentioned), None)
        if chosen is None:
            if is_cancel:
                paid = [o for o in orders if o["status"] == "paid"]
                if len(paid) == 1:
                    chosen = paid[0]
            else:
                paid = [o for o in orders if o["status"] == "paid"]
                if len(paid) == 1:
                    chosen = paid[0]
        if chosen is None:
            paid = [o for o in orders if o["status"] == "paid"]
            if not paid:
                return ("final", "当前没有待发货的订单可以办理这项操作。已发货/已签收订单取消或改地址需视政策处理，如有需要可转人工。")
            options = "、".join(f"{o['order_no']}（{o['status_label']}）" for o in orders[:4])
            return ("final", f"请问您要办理的是哪笔订单？当前订单有：{options}。")
        if is_cancel:
            res = _result(results, "prepare_cancel_order")
            if res is None and "prepare_cancel_order" in available:
                return ("tool", "prepare_cancel_order", {"order_no": chosen["order_no"]})
            return ("final", _error_or_pending(res or {}))
        if is_addr:
            addr = _extract_address(last_user, context)
            if not addr:
                return ("final", f"请告诉我订单 {chosen['order_no']} 的新收货地址（包含省市区和门牌号）。")
            res = _result(results, "prepare_address_change")
            if res is None and "prepare_address_change" in available:
                return ("tool", "prepare_address_change", {"order_no": chosen["order_no"], "new_address": addr})
            return ("final", _error_or_pending(res or {}))
    if intent == "order_service" or _is_order_query(low):
        if order_res is None and "get_orders" in available:
            return ("tool", "get_orders", {})
        if order_res is None or not order_res.get("ok"):
            return ("final", _err_text(order_res or {}))
        return ("final", _orders_summary(order_res))
    if _is_human_service(last_user) and "handoff_to_agent" in available:
        return ("tool", "handoff_to_agent", {"to_role": "escalation", "reason": "客户要求人工或投诉，需要人工处理"})
    if _has(last_user, "退货", "退款", "换货") and "handoff_to_agent" in available:
        return ("tool", "handoff_to_agent", {"to_role": "returns", "reason": "客户提出退换货办理诉求"})
    if "谢谢" in last_user or "感谢" in last_user:
        return ("final", "不客气，很高兴能帮到您。还有其他订单或商品问题可以随时告诉我。")
    if _has(low, "你好", "您好", "在吗", "hi", "hello"):
        return ("final", "您好，我是 OrderWeave 智能客服。可以帮您查询订单和物流、修改地址、取消待发货订单、咨询商品与政策，也可以办理退换货。请问有什么可以帮您？")
    return ("final", "请问您是想查询订单、办理退换货、了解商品或政策，还是遇到了使用问题？可以具体告诉我，我来帮您处理。")


def _plan_returns(
    state: Any, last_user: str, context: str, results: list[dict[str, Any]], available: set[str]
) -> tuple[str, str, dict[str, Any]]:
    if _is_aftersale_status_query(last_user):
        res = _result(results, "get_aftersale_status")
        if res is None and "get_aftersale_status" in available:
            return ("tool", "get_aftersale_status", {})
        if res is None or not res.get("ok"):
            return ("final", _err_text(res or {}))
        reqs = res.get("requests") or []
        if not reqs:
            return ("final", "没有查到已提交的退换货申请。如需办理，请告诉我具体订单和商品。")
        return ("final", "您的售后申请：\n" + "\n".join(
            f"- {r['id']}：{r['kind_label']} {r['reason_label']}，{r['status_label']}，退款 ¥{r['refund_amount']:.2f}" for r in reqs
        ))
    order_res = _result(results, "get_orders")
    if order_res is None and "get_orders" in available:
        return ("tool", "get_orders", {})
    if order_res is None or not order_res.get("ok"):
        return ("final", "暂时无法读取订单信息，请稍后再试或转人工。")
    orders = order_res.get("orders") or []
    chosen = _choose_item(orders, context, last_user)
    if chosen is None:
        if not any(o.get("status") == "delivered" for o in orders):
            return ("final", "当前账号没有已签收的订单，无法申请退换货。待发货订单可以直接取消，运输中的订单请签收后再申请。")
        return ("final", "请问您要办理退换货的是哪一笔订单、哪件商品？可以直接告诉我商品名称或订单号。")
    order, item = chosen
    is_exchange = _has(context, "换货") or ("换" in last_user and "退" not in last_user and "地址" not in last_user)
    if not is_exchange and "换一个" in context and "地址" not in last_user:
        is_exchange = True
    reason = _reason_from_text(context)
    if is_exchange and reason == "change_mind":
        return ("final", "无理由换货不在本店政策范围内；如果是质量问题，可以在签收后 15 天内申请换货。若属于超期等特殊情况，可以回复“转人工”咨询。")
    if reason is None:
        return ("final", f"可以帮您办理「{item['name']}」的{'换货' if is_exchange else '退货'}。请问具体原因是什么？比如质量问题、发错货/少件、运输破损，或者七天无理由不想要了。")
    tool_name = "prepare_exchange" if is_exchange else "prepare_return"
    res = _result(results, tool_name)
    if res is None and tool_name in available:
        return ("tool", tool_name, {"item_id": item["item_id"], "reason_code": reason})
    if res is None:
        return ("final", "当前无法提交退换货申请，请稍后再试或转人工。")
    if not res.get("ok"):
        msg = _err_text(res)
        return ("final", msg + " 如需特殊处理，可以告诉我为您转人工。")
    return ("final", _pending_text(res))


def _plan_tech(
    state: Any, last_user: str, context: str, results: list[dict[str, Any]], available: set[str]
) -> tuple[str, str, dict[str, Any]]:
    order_res = _result(results, "get_orders")
    if order_res is None and "get_orders" in available:
        return ("tool", "get_orders", {})
    if order_res is None or not order_res.get("ok"):
        return ("final", "暂时无法读取订单信息。可以告诉我具体商品型号，我先为您提供排查步骤。")
    orders = order_res.get("orders") or []
    chosen = _choose_item(orders, context, last_user)
    if chosen is None:
        return ("final", "请告诉我具体商品型号，或先确认是哪一笔订单中的商品，我再给您对应的排查步骤。")
    order, item = chosen
    guide_res = _result(results, "get_troubleshooting_guide")
    if guide_res is None and "get_troubleshooting_guide" in available:
        return ("tool", "get_troubleshooting_guide", {"sku": item["sku"], "symptom": last_user})
    guide = (guide_res or {}).get("guide")
    if guide_res is not None and not guide_res.get("ok"):
        return ("final", _err_text(guide_res))
    if not guide:
        if "handoff_to_agent" in available:
            return ("tool", "handoff_to_agent", {"to_role": "escalation", "reason": "没有匹配的官方排障指南，客户问题需要人工协助"})
        return ("final", "这个问题暂时没有对应的官方排查指南，建议为您转人工进一步核实。")
    steps = guide.get("steps") or []
    show = steps[:3]
    lines = [f"关于「{item['name']}」，建议按官方指南先试这几步："]
    lines += [f"{i + 1}. {s}" for i, s in enumerate(show)]
    if len(steps) > len(show):
        lines.append(f"如果仍未解决，请告诉我，我再带您做后续步骤。")
    else:
        lines.append("如果仍未解决，请告诉我具体现象；仍在保修期内的可以为您转保修/人工检测。")
    lines.append(f"（参考 [{guide.get('guide_id', '排障指南')}]）")
    return ("final", "\n".join(lines))


def _plan_escalation(
    state: Any, last_user: str, context: str, results: list[dict[str, Any]], available: set[str]
) -> tuple[str, str, dict[str, Any]]:
    existing_ticket = _result(results, "create_escalation_ticket")
    if existing_ticket is not None:
        if existing_ticket.get("ok") and existing_ticket.get("ticket"):
            t = existing_ticket["ticket"]
            return ("final", f"已为您转接人工坐席，工单号 {t['id']}。请稍候，人工坐席会接手处理，本条消息后 AI 将暂停自动回复。")
        return ("final", "暂时无法创建人工工单，请稍后再试。")
    if "create_escalation_ticket" in available:
        # Add verified order facts to the handoff summary when the account has orders.
        order_res = _result(results, "get_orders")
        if order_res is None and "get_orders" in available:
            return ("tool", "get_orders", {})
        order_fact = ""
        if order_res and order_res.get("ok"):
            orders = order_res.get("orders") or []
            candidates = [o for o in orders if o.get("status") != "cancelled"] or orders
            picked = None
            if candidates:
                mentioned = [m.upper() for m in _ORDER_NO_RE.findall(context)]
                for o in candidates:
                    if o["order_no"] in mentioned:
                        picked = o
                        break
                if picked is None:
                    scored = []
                    for o in candidates:
                        score = sum(_product_score(i["sku"], context) for i in o.get("items", []))
                        scored.append((score, o))
                    scored_with_match = [x for x in scored if x[0] > 0]
                    if scored_with_match:
                        scored_with_match.sort(key=lambda x: (x[0], x[1].get("created_at", "")), reverse=True)
                        picked = scored_with_match[0][1]
                    else:
                        picked = sorted(candidates, key=lambda o: o.get("created_at", ""), reverse=True)[0]
            if picked:
                items = "、".join(f"{i['name']}×{i['quantity']}" for i in picked.get("items", []))
                order_fact = (
                    f"关联订单 {picked['order_no']}（{picked['status_label']}）：{items}，"
                    f"实付 ¥{picked['total_amount']:.2f}。"
                )
        severe = _has(last_user, "12315", "消协", "曝光", "律师", "起诉", "举报", "受伤", "起火", "漏电")
        complaint = _has(last_user, "投诉", "差评", "不满", "垃圾", "骗", "太差", "生气", "气死")
        reason_code = "complaint" if complaint else ("human_request" if _is_human_explicit(last_user) else "other")
        priority = "urgent" if severe else ("high" if complaint or _has(last_user, "一直没解决", "反复", "多次") else "normal")
        short = last_user[:120]
        summary = (f"客户诉求：{short}。" if short else "客户请求人工协助。") + order_fact + "请人工坐席核实并跟进。"
        return ("tool", "create_escalation_ticket", {"reason_code": reason_code, "priority": priority, "summary": summary[:900]})
    return ("final", "我会为您转接人工坐席。")


def _decide(
    role: str, state: Any, intent: str, last_user: str, context: str,
    results: list[dict[str, Any]], available: set[str], generalist: bool,
) -> tuple[str, str, dict[str, Any]]:
    if generalist or role == "generalist":
        plan_role = INTENT_TO_ROLE.get(intent, "reception")
    else:
        plan_role = role
    if plan_role == "reception":
        return _plan_reception(state, intent, last_user, context, results, available)
    if plan_role == "tech":
        return _plan_tech(state, last_user, context, results, available)
    if plan_role == "returns":
        return _plan_returns(state, last_user, context, results, available)
    if plan_role == "escalation":
        return _plan_escalation(state, last_user, context, results, available)
    return ("final", "请问有什么可以帮您？")


class OfflineRuleModel:
    name = "offline-rules"

    def __init__(self) -> None:
        self._seq = 0

    async def triage(self, messages: list[dict[str, Any]], *, state: Any = None, meta: dict[str, Any] | None = None) -> TriageOutcome:
        meta = meta or {}
        last = meta.get("last_user")
        if last is None:
            last = ""
            for m in reversed(messages):
                if m.get("role") == "user":
                    last = m.get("content", "")
                    break
        result = rule_triage(last, state)
        return TriageOutcome(result=result, usage=Usage(model_calls=1), raw=json.dumps(result.model_dump(), ensure_ascii=False))

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        meta: dict[str, Any] | None = None,
    ) -> ModelReply:
        meta = meta or {}
        role = meta.get("role", "generalist")
        state = meta.get("state")
        last_user = meta.get("last_user") or ""
        history = meta.get("history") or []
        user_texts = [m.get("content", "") for m in history if m.get("role") == "user" and m.get("content")]
        if not user_texts or user_texts[-1] != last_user:
            user_texts.append(last_user)
        context = " ".join(user_texts[-3:])
        available = {t["function"]["name"] for t in tools if t.get("type") == "function"}
        results = list(meta.get("role_results") or [])
        generalist = role == "generalist"
        if generalist:
            guessed = rule_triage(last_user, state).primary()
            intent = guessed.name if guessed else "other"
        else:
            intent = getattr(state, "last_intent", None) or ROLE_TO_INTENT.get(role, "other")
        decision = _decide(role, state, intent, last_user, context, results, available, generalist)
        if len(decision) == 2:
            kind, name_or_text = decision  # type: ignore[misc]
            args = {}
        else:
            kind, name_or_text, args = decision
        self._seq += 1
        if kind == "tool":
            if name_or_text not in available:
                return ModelReply(content="当前无法执行该操作，请稍后再试或转人工。", usage=Usage(model_calls=1))
            return ModelReply(
                content="",
                tool_calls=[ToolCall(id=f"offline_{self._seq}", name=name_or_text, arguments=args)],
                usage=Usage(model_calls=1),
            )
        return ModelReply(content=name_or_text, tool_calls=[], usage=Usage(model_calls=1))

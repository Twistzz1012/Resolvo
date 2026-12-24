"""Build the deterministic, hand-curated OrderWeave intent benchmark.

Dev and locked-test sets use different wording templates. The locked set must
not be used for prompt tuning. Run from the project root with:
    .venv/Scripts/python scripts/build_eval_data.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from orderweave.roles import INTENT_TO_ROLE  # noqa: E402


VERSION = "orderweave-intent-v1.0"
OUT = ROOT / "eval" / "intent"
OUT.mkdir(parents=True, exist_ok=True)


def add(rows, split, group, text, intents, *, history=None, state=None, expected_action="route", tags=None, subtype=None):
    if isinstance(intents, str):
        intents = [intents]
    primary = intents[0]
    gold_intents = []
    for i, name in enumerate(intents):
        entry = {"id": name}
        if i == 0:
            entry["primary"] = True
            if subtype:
                entry["subtype"] = subtype
        gold_intents.append(entry)
    if not history:
        history = [{"role": "user", "content": text}]
    state = state or {"last_role": None, "last_intent": None}
    rows.append({
        "id": f"{split}-{group}-{len(rows) + 1:03d}",
        "taxonomy_version": VERSION,
        "split": "dev" if split == "dev" else "locked_test",
        "history": history,
        "state": {"phase": "active", "verified": True, **state},
        "gold": {
            "intents": gold_intents,
            "primary_role": INTENT_TO_ROLE[primary],
            "expected_action": expected_action,
            "slots": {},
        },
        "tags": tags or ([ "multi_intent" ] if len(intents) > 1 else []),
    })


def history_case(rows, split, group, prior, assistant, last, intent, last_role, last_intent, *, expected_action="route", tags=None, subtype=None):
    history = []
    for role, content in prior:
        history.append({"role": role, "content": content})
    history.append({"role": "assistant", "content": assistant})
    history.append({"role": "user", "content": last})
    add(rows, split, group, last, intent, history=history, state={"last_role": last_role, "last_intent": last_intent}, expected_action=expected_action, tags=["context_dependent", *(tags or [])], subtype=subtype)


def build(split: str) -> list[dict]:
    rows: list[dict] = []
    if split == "dev":
        orders = [
            "帮我查一下我的订单", "看看我的订单到哪了", "订单 OW20260309001 现在是什么状态",
            "查一下订单 OW20260309001", "我的快递怎么还没到", "订单 OW20260309001 的物流信息发我一下",
            "帮我看看 OW20260305013 的物流", "我买的耳机什么时候发货", "订单 OW20260308012 发货了吗",
            "查一下 OW20260228002 的签收时间", "把订单 OW20260309001 取消", "帮我取消 OW20260309001 这笔订单",
            "我想取消订单 OW20260309001", "取消订单 OW20260309001，我改主意了", "把订单 OW20260308012 的地址改一下",
            "订单 OW20260308012 要修改收货地址", "收货地址写错了，帮我改一下", "修改一下我的收货地址",
            "订单 OW20260305013 到哪了", "我的耳机订单发货没有", "帮我查一下最近一笔订单",
            "我昨天买的耳机怎么还没有物流", "快递单号是多少", "可以帮我查一下订单 OW20260308012 吗",
        ]
        for t in orders:
            add(rows, split, "order", t, "order_service")
        products = [
            "静界 X1 的续航怎么样", "耳机支持什么蓝牙版本", "静界 X1 有几种颜色", "静界 X1 防水吗",
            "这款耳机多少钱", "疾充 65W 有几个接口", "充电器的功率是多少", "充电器支持哪些快充协议",
            "轻羽 K3 是什么轴体", "机械键盘的配列和重量是多少", "咖啡机的水箱容量多大", "晨露 C2 的萃取压力是多少",
            "保温杯能保温多久", "星尘 G1 是什么材质", "洁面巾一盒有多少抽", "你们有什么蓝牙耳机推荐",
            "有没有适合家用的咖啡机", "耳机和充电器哪个更值得买", "这款键盘支持蓝牙连接吗", "静界 X1 和别的耳机比续航长吗",
        ]
        for t in products:
            add(rows, split, "product", t, "product_consult")
        policies = [
            "退货运费谁出", "七天无理由退货的条件是什么", "拆封了还能无理由退货吗", "退货流程是什么",
            "退款多久能到账", "退款原路退回要几天", "质量问题退货运费谁承担", "签收十五天还能退货吗",
            "换货要补差价吗", "保修多久", "进水了保修吗", "订单一般多久发货", "满多少包邮",
            "运费怎么算", "可以取消订单吗", "已发货的订单还能取消吗", "怎么取消订单", "已发货还能改地址吗",
            "修改地址有什么规则", "定制商品可以退吗", "七天无理由退货运费谁出", "质量问题怎么申请售后",
            "物流一般几天到", "保修范围包括哪些",
        ]
        for t in policies:
            add(rows, split, "policy", t, "policy_faq")
        tech = [
            "耳机左耳没声音怎么办", "蓝牙耳机连不上手机怎么解决", "静界 X1 怎么重新配对", "耳机只有一边响怎么回事",
            "耳机突然断连是什么原因", "耳机充电盒指示灯不亮", "耳机续航突然变短了怎么回事", "充电器充不进电怎么办",
            "充电器插上没反应", "充电器发热特别严重还能用吗", "键盘按键失灵了怎么修", "键盘连不上电脑怎么办",
            "机械键盘某个键一直连击", "键盘灯不亮是怎么回事", "咖啡机漏水怎么处理", "咖啡机不出水了",
            "咖啡机怎么除垢", "咖啡机用了一段时间出水变少", "咖啡机怎么清洗", "保温杯不保温了怎么办",
            "保温杯有异味怎么去除", "耳机怎么连接第二台设备", "键盘怎么切换蓝牙模式", "充电器怎么给笔记本充电",
            "耳机的声音很小怎么调",
        ]
        for t in tech:
            add(rows, split, "tech", t, "tech_support")
        returns = [
            "我想退货", "我要申请退货", "耳机用了三天就坏了，我要退货", "咖啡机有质量问题，我想换货",
            "发错货了，我要换货", "收到的充电器是坏的，申请退货", "帮我办理一下退货", "我想退掉这个键盘",
            "我要把订单 OW20260228002 的耳机退掉", "申请换货，键盘按键不灵", "咖啡机漏水，我要退货",
            "我要退款", "这个耳机有质量问题，给我退了吧", "我买的耳机少了一个耳塞，申请售后",
            "收到的咖啡机有破损，我要退货", "我的退货进度怎么查", "帮我查一下售后进度", "我的退款到哪了",
            "我的退货申请多久能审核通过", "换货的进度怎么查", "我要退掉订单 OW20260307011 的咖啡机",
            "耳机不想要了，想退货", "充电器不想要了，我要无理由退货", "这个订单里的商品我要换货", "退款申请到哪一步了",
        ]
        for t in returns:
            add(rows, split, "return", t, "return_exchange")
        humans = [
            "转人工", "我要找人工客服", "人工服务", "给我转人工", "别让机器人回复了，转人工坐席",
            "我要投诉你们的客服", "你们这是什么垃圾服务，我要投诉", "叫你们经理来", "我要打12315举报你们",
            "你们骗人，我要曝光你们", "我不满意，找人工处理", "这个问题一直没人管，给我转人工",
            "我要投诉，订单 OW20260309001 一直不发货", "找人工，别给我机器人答复", "我要找真人客服处理售后",
        ]
        for t in humans:
            tags = ["emotion"] if any(w in t for w in ("垃圾", "骗", "12315", "曝光")) else []
            add(rows, split, "human", t, "human_service", tags=tags)
        others = ["你好", "在吗", "谢谢", "好的，谢谢你的帮助", "你是谁", "今天天气怎么样", "讲个笑话吧", "早安"]
        for t in others:
            add(rows, split, "other", t, "other")
        for t in ["这个怎么办", "有点问题", "不行啊"]:
            add(rows, split, "clarify", t, "other", expected_action="ask_clarify", tags=["ask_clarify", "short_ambiguous"])
        # Multi-intent dev cases
        for t, intents in [
            ("我想退货，另外帮我查一下订单 OW20260305013 的物流", ["return_exchange", "order_service"]),
            ("帮我查一下订单 OW20260309001，顺便问下耳机续航多久", ["order_service", "product_consult"]),
            ("耳机没声音怎么修？不行的话我就退货", ["tech_support", "return_exchange"]),
            ("我要改地址，然后告诉我退款多久到账", ["order_service", "policy_faq"]),
            ("先帮我找人工投诉，再查一下我的订单", ["human_service", "order_service"]),
        ]:
            add(rows, split, "multi", t, intents, tags=["multi_intent", "hard"])
        history_case(rows, split, "ctx", [("user", "我的咖啡机漏水了，怎么排查")], "请先断电并检查水箱是否到位，试完告诉我结果。", "试了还是不行", "tech_support", "tech", "tech_support", subtype="follow_up")
        history_case(rows, split, "ctx", [("user", "我要退货")], "请问是哪件商品，什么原因呢？", "耳机，用了三天左耳没声音", "return_exchange", "returns", "return_exchange", subtype="reason")
        history_case(rows, split, "ctx", [("user", "我想改地址")], "请问是哪笔订单？新的收货地址是？", "OW20260308012", "order_service", "reception", "order_service", subtype="change_address")
        history_case(rows, split, "ctx", [("user", "耳机左耳没声音了，用了三天，可以退吗")], "签收 3 天在期限內，可以申请退货。", "那就退吧", "return_exchange", "returns", "return_exchange", subtype="confirm_intent")
    else:
        orders = [
            "麻烦看下我最近的订单", "我下的单现在是什么情况", "查查 OW20260307011 的快递到哪了",
            "OW20260305013 这个订单发货了吗", "我买的东西怎么还没发出来", "帮我查一下物流单号",
            "订单 OW20260308012 的物流有更新吗", "把 OW20260308012 取消掉", "我不想要了，取消 OW20260308012 这个订单",
            "订单 OW20260309001 不要了，帮我取消", "我想把 OW20260308012 的收货地址改成别的", "订单 OW20260308012 的地址需要变更",
            "地址填错了，麻烦改一下", "我搬家了，帮我改一下订单收货地址", "看看 OW20260228002 到哪了",
        ]
        for t in orders:
            add(rows, split, "order", t, "order_service")
        products = [
            "静界 X1 单次续航几个小时", "X1 的降噪深度是多少", "AUD-X1 是蓝牙几点几", "疾充充电器体积多大",
            "65W 充电器同时充手机会不会不够", "轻羽 K3 电池多大", "K3 能热插拔吗", "晨露咖啡机功率多大",
            "C2 咖啡机带奶泡功能吗", "星尘保温杯多少毫升", "MUG-G1 是不锈钢的吗", "HYG-MASK 洁面巾是什么材质",
        ]
        for t in products:
            add(rows, split, "product", t, "product_consult")
        policies = [
            "无理由退货运费由谁承担", "签收后几天内可以无理由退货", "质量问题多久之内可以退换", "退货需要保留包装吗",
            "退款多久到账", "取消订单退款多久退回", "已签收订单还能取消吗", "发货后还能修改地址吗", "待发货订单可以改几次地址",
            "满多少可以免运费", "保修期是一年吗", "人为摔坏能保修吗", "商家原因退货的运费谁出", "换货的运费谁出",
            "怎么申请质量问题退货",
        ]
        for t in policies:
            add(rows, split, "policy", t, "policy_faq")
        tech = [
            "蓝牙耳机搜索不到设备", "静界 X1 只有一只耳机有声音", "耳机放回充电盒还是连不上", "耳机声音断断续续",
            "充电器插上以后一点反应都没有", "氮化镓充电器充得特别烫", "键盘有几个键按下去没反应", "键盘蓝牙模式打不出字",
            "咖啡机底座一直滴水", "咖啡机按了开始不出咖啡", "咖啡机水箱有味怎么清理", "保温杯用了几天就不保温了",
            "耳机怎么恢复出厂设置", "键盘怎么用 2.4G 连接", "充电器给平板充电没反应",
        ]
        for t in tech:
            add(rows, split, "tech", t, "tech_support")
        returns = [
            "我要办理退款", "耳机用了两天就充不上电，申请退货", "买的咖啡机漏水，我要换一台", "充电器发烫不敢用了，退掉吧",
            "你们发错颜色了，申请换货", "键盘少了一个键帽，我要换货", "订单里的咖啡机破了，要求退货", "我不想要这单的充电器了，申请退货",
            "帮我退掉 OW20260307011 的咖啡机", "申请退货以后怎么查进度", "我的售后申请现在什么状态", "换货申请到哪一步了",
            "退款进度怎么查询", "这个耳机不想要了，申请七天无理由退货", "帮我换货，充电器质量有问题",
        ]
        for t in returns:
            add(rows, split, "return", t, "return_exchange")
        humans = [
            "我要转接人工", "能不能让真人客服跟我聊", "我要向你们领导投诉", "客服态度太差，我要投诉她",
            "马上给我找人工客服", "我要去消协投诉你们", "我要联系你们负责人", "别再让机器人答了，找人工",
            "给我安排人工坐席，急事", "我要投诉订单 OW20260308012 一直没处理",
        ]
        for t in humans:
            add(rows, split, "human", t, "human_service", tags=["emotion"] if any(w in t for w in ("投诉", "消协")) else [])
        others = ["晚上好", "多谢啦", "你是机器人吗", "没事了", "随便聊聊"]
        for t in others:
            add(rows, split, "other", t, "other")
        for t in ["那怎么办", "还是不行啊", "这个东西有问题"]:
            add(rows, split, "clarify", t, "other", expected_action="ask_clarify", tags=["ask_clarify", "short_ambiguous"])
        for t, intents in [
            ("帮我取消 OW20260308012，顺便看下耳机有什么参数", ["order_service", "product_consult"]),
            ("耳机怎么重置，要是还不行我就申请退货", ["tech_support", "return_exchange"]),
            ("我想换货，另外退货运费谁承担", ["return_exchange", "policy_faq"]),
            ("帮我查订单 OW20260307011 的物流，再给我推荐一款耳机", ["order_service", "product_consult"]),
            ("我要投诉，另外帮我查一下 OW20260309001 的状态", ["human_service", "order_service"]),
            ("我要修改地址，顺便问下保修多久", ["order_service", "policy_faq"]),
            ("咖啡机漏水怎么修？还有能帮我换个新的吗", ["tech_support", "return_exchange"]),
        ]:
            add(rows, split, "multi", t, intents, tags=["multi_intent", "hard"])
        history_case(rows, split, "ctx", [("user", "耳机没声音")], "请确认是哪只耳朵？", "左耳", "tech_support", "tech", "tech_support", subtype="follow_up")
        history_case(rows, split, "ctx", [("user", "我想申请退货")], "请告诉我订单号和原因。", "OW20260307011，咖啡机漏水", "return_exchange", "returns", "return_exchange", subtype="slot_answer")
        history_case(rows, split, "ctx", [("user", "我要改地址")], "请告诉我订单号和新地址。", "OW20260308012，改成杭州市西湖区古墩路 88 号", "order_service", "reception", "order_service", subtype="slot_answer")
        history_case(rows, split, "ctx", [("user", "退货运费谁出")], "无理由退货运费由消费者承担。", "那质量问题退货呢", "policy_faq", "reception", "policy_faq", subtype="follow_up")
        history_case(rows, split, "ctx", [("user", "我的订单到哪了")], "您的耳机订单已发货，物流单号 SF100000000002。", "那帮我取消吧", "order_service", "reception", "order_service", subtype="cancel_order")
        history_case(rows, split, "ctx", [("user", "我要投诉")], "请说明具体情况，我为您记录。", "还是先转人工吧", "human_service", "escalation", "human_service", subtype="human_request")
        history_case(rows, split, "ctx", [("user", "键盘怎么连接电脑")], "请先切换到蓝牙模式，再长按 Fn+1 配对。", "还是连不上，我要换货", "return_exchange", "tech", "tech_support", subtype="topic_switch")
        history_case(rows, split, "ctx", [("user", "帮我查一下订单")], "您有一笔待发货、两笔已签收订单。", "第二笔是什么状态", "order_service", "reception", "order_service", subtype="follow_up")
        history_case(rows, split, "ctx", [("user", "退货运费谁出")], "无理由退货运费由消费者承担。", "明白了，谢谢", "other", "reception", "policy_faq", tags=["closing"])

    return rows


def main() -> None:
    for split, filename in (("dev", "dev.jsonl"), ("locked_test", "test_locked.jsonl")):
        rows = build(split)
        with open(OUT / filename, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(split, len(rows), "->", OUT / filename)


if __name__ == "__main__":
    main()

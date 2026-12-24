from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .clock import iso_utc, now_utc
from .db import connect, init_db, resolve_db_path


POLICIES = [
    {
        "id": "POL-RET-7",
        "title": "七天无理由退货",
        "category": "returns",
        "content": (
            "自签收次日起 7 个自然日内，商品完好、配件和包装齐全、不影响二次销售的，可申请无理由退货。"
            "无理由退货运费由消费者承担，退款金额为商品实付金额，不含原订单运费；"
            "定制商品、已拆封的贴身用品、已激活的数字商品等不适用无理由退货。"
            "退货申请提交后由仓库在收到退货后验收，验收通过后 1-3 个工作日内原路退款。"
        ),
        "keywords": "七天无理由 7天 退货 退货政策 退货运费 运费谁出 退货条件 包装 拆封 退款 多久到账 流程 规则",
    },
    {
        "id": "POL-RET-QUALITY",
        "title": "质量问题退换货",
        "category": "returns",
        "content": (
            "签收后 15 个自然日内出现非人为的质量问题，可以申请退货、换货或维修。"
            "需要提供故障照片或视频，售后审核通过后寄回，质量问题产生的退货运费由商家承担。"
            "退货验收通过后 1-3 个工作日内原路退款；换货为同型号同规格更换，不补差价。"
        ),
        "keywords": "质量问题 坏了 故障 十五天 15天 退换货 换货 运费 商家承担 审核 照片 视频 保修",
    },
    {
        "id": "POL-CANCEL",
        "title": "取消订单规则",
        "category": "orders",
        "content": (
            "订单状态为“待发货”时可以取消订单，取消后按原支付方式退回全部实付款，"
            "预计 1-3 个工作日到账。订单已发货后不能直接取消，可联系承运商拒收，"
            "签收后按退货规则申请退货。已签收订单不支持取消。"
        ),
        "keywords": "取消订单 取消 待发货 未发货 已发货 拒收 退款 到账 订单状态",
    },
    {
        "id": "POL-ADDRESS",
        "title": "修改收货地址",
        "category": "orders",
        "content": (
            "待发货订单可以在发货前修改一次收货地址；已发货订单不能修改地址，"
            "可联系承运商尝试改派或拒收。修改地址不会改变订单金额和商品。"
            "提交前请核对收件人、手机号和详细地址。"
        ),
        "keywords": "修改地址 改地址 收货地址 地址写错 发货前 待发货 已发货 改派",
    },
    {
        "id": "POL-SHIP",
        "title": "配送与运费说明",
        "category": "orders",
        "content": (
            "现货订单一般在付款后 24 小时内发货，偏远地区可能延迟。单笔订单商品实付满 199 元包邮，"
            "不满 199 元收取 8 元基础运费。物流单号在发货后可在订单详情中查看。"
            "签收前请检查外包装，发现破损可拒收。"
        ),
        "keywords": "配送 运费 包邮 199 发货时间 多久发货 多久到 物流 快递 单号 偏远地区 签收",
    },
    {
        "id": "POL-WARRANTY",
        "title": "保修政策",
        "category": "warranty",
        "content": (
            "数码、小家电类商品自签收次日起提供 12 个月有限保修，覆盖非人为的制造缺陷；"
            "进水、摔坏、私自拆修不在保修范围内。保修期内可联系人工客服登记检测，"
            "符合保修条件的维修不收取人工费和零件费。"
        ),
        "keywords": "保修 质保 保修多久 维修 一年 12个月 进水 人为损坏 检测",
    },
    {
        "id": "POL-REFUND",
        "title": "退款到账时间",
        "category": "returns",
        "content": (
            "取消订单的退款预计 1-3 个工作日原路退回；退货退款在仓库验收通过后 1-3 个工作日内原路退回。"
            "银行卡或第三方支付渠道可能有额外处理时间，具体以支付机构为准。"
        ),
        "keywords": "退款 到账 多久 几天 原路退回 退款时效 验收 工作日",
    },
]


GUIDES = [
    {
        "id": "GUIDE-AUD-X1",
        "sku": "AUD-X1",
        "title": "静界 X1 单耳无声 / 连接异常排查",
        "keywords": "左耳 右耳 单耳 没声音 无声 不响 连不上 断连 配对 蓝牙 充电 指示灯",
        "steps": [
            "将两只耳机放回充电盒，确认充电盒和耳机指示灯正常亮起，充电 10 分钟后再试。",
            "在手机蓝牙列表中忽略/取消配对“静界 X1”，关闭手机蓝牙 10 秒后重新打开。",
            "两只耳机同时放回充电盒并保持盒盖打开，长按充电盒按键 10 秒，直到指示灯快闪，恢复双耳配对。",
            "重新连接后播放音乐，分别调高两只耳机的音量，确认不是单侧音量被调到最低。",
            "若重置后仍然单耳无声，记录固件版本并申请换货或保修检测；不要自行拆机，以免影响保修。",
        ],
    },
    {
        "id": "GUIDE-CHG-65W",
        "sku": "CHG-65W",
        "title": "疾充 65W 充电器无法充电排查",
        "keywords": "不充电 充不进 没反应 无法充电 发热 接口 充电器 指示灯",
        "steps": [
            "更换一个确认有电的墙插，并检查插头是否插紧。",
            "换一根确认可用的数据线，清理设备和充电器接口中的异物。",
            "只用单口给一台设备充电，避免多口总功率超过 65W 后触发保护。",
            "拔下充电器静置 5 分钟散热后重试；外壳明显鼓包、烧焦或冒烟时请立即停止使用。",
            "更换线材和插座后仍无法充电，请申请换货或保修检测，并保留故障照片。",
        ],
    },
    {
        "id": "GUIDE-KBD-K3",
        "sku": "KBD-K3",
        "title": "轻羽 K3 键盘按键失灵 / 连接异常排查",
        "keywords": "键盘 按键 失灵 连击 打不出字 连接 灯不亮 蓝牙 2.4G 轴体",
        "steps": [
            "把键盘切换到对应的连接模式（有线 / 2.4G / 蓝牙），确认开关方向和电量。",
            "有线连接时换一个 USB 口，避免使用无源扩展坞。",
            "蓝牙模式下长按 Fn+1/2/3 三秒重新配对，并在电脑上删除旧设备记录。",
            "用拔键器取下失灵的键帽，检查是否有碎屑遮挡轴体，轻吹清理后再测试。",
            "多个按键同时失灵或进液后请停止使用，申请换货或保修检测。",
        ],
    },
    {
        "id": "GUIDE-COF-C2",
        "sku": "COF-C2",
        "title": "晨露 C2 咖啡机漏水 / 不出水排查",
        "keywords": "咖啡机 漏水 不出水 不出咖啡 滴漏 水箱 蒸汽 清洗 除垢",
        "steps": [
            "断电并等待机器冷却，检查水箱是否完全推到位、水箱密封圈是否变形或有异物。",
            "倒掉积水，确认滴水盘安装到位；只使用常温纯净水，不要加超过 MAX 刻度的水。",
            "执行一次清水冲洗：空水箱装入清水，按说明书选择清洗程序，检查出水口是否堵塞。",
            "若出水量变小，按说明书进行除垢；使用除垢剂后必须再用清水循环冲洗两遍。",
            "确认水箱和滴水盘都正常后仍漏水，请拍摄漏水位置视频并申请换货或保修检测。",
        ],
    },
]


PRODUCTS = [
    {
        "sku": "AUD-X1",
        "name": "静界 X1 主动降噪蓝牙耳机",
        "category": "数码",
        "price": 299.0,
        "description": "入耳式主动降噪蓝牙耳机，支持双设备连接，单次续航 8 小时，搭配充电盒总续航 30 小时。",
        "specs": {"颜色": "雾白", "蓝牙版本": "5.3", "续航": "单次 8 小时 / 总计 30 小时", "降噪": "最高 -42dB 主动降噪", "防护": "IPX4"},
        "keywords": "耳机 蓝牙 降噪 静界 X1 续航 颜色 参数 重量 防水 规格 价格",
        "warranty_months": 12,
        "returnable": 1,
    },
    {
        "sku": "CHG-65W",
        "name": "疾充 65W 氮化镓充电器",
        "category": "数码",
        "price": 129.0,
        "description": "双 Type-C 加 USB-A 三口快充，氮化镓方案，可同时给手机和轻薄笔记本充电。",
        "specs": {"功率": "65W 最大", "接口": "2×USB-C + 1×USB-A", "协议": "PD 3.0 / PPS / QC 4+", "尺寸": "55×45×30mm"},
        "keywords": "充电器 氮化镓 快充 65W 接口 功率 充电 参数 规格 价格",
        "warranty_months": 12,
        "returnable": 1,
    },
    {
        "sku": "KBD-K3",
        "name": "轻羽 K3 三模机械键盘",
        "category": "数码",
        "price": 399.0,
        "description": "87 键三模机械键盘，支持有线、2.4G 和蓝牙，热插拔轴体，PBT 键帽。",
        "specs": {"配列": "87 键", "连接": "有线 / 2.4G / 蓝牙", "轴体": "线性红轴", "电池": "4000mAh"},
        "keywords": "键盘 机械键盘 三模 轴体 配列 续航 按键 规格 参数 价格",
        "warranty_months": 12,
        "returnable": 1,
    },
    {
        "sku": "COF-C2",
        "name": "晨露 C2 家用咖啡机",
        "category": "小家电",
        "price": 699.0,
        "description": "半自动意式咖啡机，1.2L 可拆水箱，20Bar 萃取压力，带蒸汽奶泡功能。",
        "specs": {"水箱": "1.2L 可拆卸", "压力": "20Bar", "功率": "1100W", "功能": "萃取 / 奶泡"},
        "keywords": "咖啡机 家用 意式 水箱 压力 奶泡 参数 规格 价格",
        "warranty_months": 12,
        "returnable": 1,
    },
    {
        "sku": "MUG-G1",
        "name": "星尘 G1 真空保温杯",
        "category": "家居",
        "price": 89.0,
        "description": "316 不锈钢内胆，500ml 容量，六小时长效保温。",
        "specs": {"容量": "500ml", "材质": "316 不锈钢", "保温": "6 小时", "重量": "280g"},
        "keywords": "保温杯 杯子 容量 材质 保温 参数 规格 价格",
        "warranty_months": 12,
        "returnable": 1,
    },
    {
        "sku": "HYG-MASK",
        "name": "净透 M2 一次性洁面巾（已拆封礼盒）",
        "category": "个护",
        "price": 59.0,
        "description": "一次性洁面巾，亲肤无纺布。根据售后政策，已拆封的贴身用品不支持七天无理由退货。",
        "specs": {"规格": "80 抽×3 盒", "材质": "植物纤维", "适用": "洁面 / 卸妆"},
        "keywords": "洁面巾 一次性 洁面 个护 贴身 拆封 不退货 参数 规格 价格",
        "warranty_months": 0,
        "returnable": 0,
    },
]


CUSTOMERS = [
    {"customer_id": "C1001", "name": "林晓", "phone": "13800001001", "sms_code": "123456"},
    {"customer_id": "C1002", "name": "陈默", "phone": "13800001002", "sms_code": "123456"},
    {"customer_id": "C1003", "name": "周宁", "phone": "13800001003", "sms_code": "123456"},
]


def _order(
    order_no: str,
    customer_id: str,
    status: str,
    age_days: int,
    *,
    delivered_days_ago: int | None = None,
    shipped_days_ago: int | None = None,
    tracking_no: str | None = None,
    address: str,
    items: list[tuple[str, str, int, float, str]],
    shipping_fee: float = 0.0,
    now: datetime,
) -> tuple[dict, list[dict]]:
    created = now - timedelta(days=age_days)
    shipped = now - timedelta(days=shipped_days_ago) if shipped_days_ago is not None else None
    delivered = now - timedelta(days=delivered_days_ago) if delivered_days_ago is not None else None
    subtotal = sum(qty * price for _, _, qty, price, _ in items)
    order = {
        "order_no": order_no,
        "customer_id": customer_id,
        "status": status,
        "created_at": iso_utc(created),
        "paid_at": iso_utc(created),
        "shipped_at": iso_utc(shipped) if shipped else None,
        "delivered_at": iso_utc(delivered) if delivered else None,
        "recipient": next(c["name"] for c in CUSTOMERS if c["customer_id"] == customer_id),
        "recipient_phone": next(c["phone"] for c in CUSTOMERS if c["customer_id"] == customer_id),
        "address": address,
        "shipping_fee": shipping_fee,
        "total_amount": round(subtotal + shipping_fee, 2),
        "tracking_no": tracking_no,
    }
    item_rows = [
        {
            "item_id": item_id,
            "order_no": order_no,
            "sku": sku,
            "name": product_names[sku],
            "quantity": qty,
            "unit_price": price,
            "status": status_item,
        }
        for item_id, sku, qty, price, status_item in items
    ]
    return order, item_rows


product_names = {p["sku"]: p["name"] for p in PRODUCTS}


def build_orders(now: datetime) -> list[tuple[dict, list[dict]]]:
    specs = [
        # C1001 林晓
        (
            "OW20260309001", "C1001", "paid", 1,
            {"address": "上海市浦东新区世纪大道 100 号 8 栋 1202 室"},
            [("IT-309001-A", "AUD-X1", 1, 299.0, "normal")],
        ),
        (
            "OW20260228002", "C1001", "delivered", 12,
            {
                "address": "上海市浦东新区世纪大道 100 号 8 栋 1202 室",
                "delivered_days_ago": 3, "shipped_days_ago": 11,
                "tracking_no": "SF100000000002",
            },
            [("IT-228002-A", "AUD-X1", 1, 299.0, "normal")],
        ),
        (
            "OW20260110003", "C1001", "delivered", 80,
            {
                "address": "上海市浦东新区世纪大道 100 号 8 栋 1202 室",
                "delivered_days_ago": 75, "shipped_days_ago": 78,
                "tracking_no": "SF100000000003",
            },
            [("IT-110003-A", "KBD-K3", 1, 399.0, "normal")],
        ),
        (
            "OW20260220004", "C1001", "delivered", 30,
            {
                "address": "上海市浦东新区世纪大道 100 号 8 栋 1202 室",
                "delivered_days_ago": 20, "shipped_days_ago": 22,
                "tracking_no": "SF100000000004",
            },
            [("IT-220004-A", "COF-C2", 1, 699.0, "normal")],
        ),
        # C1002 陈默
        (
            "OW20260307011", "C1002", "delivered", 8,
            {
                "address": "杭州市西湖区文三路 478 号 2 幢 501 室",
                "delivered_days_ago": 2, "shipped_days_ago": 7,
                "tracking_no": "SF100000000011",
            },
            [("IT-307011-A", "COF-C2", 1, 699.0, "normal")],
        ),
        (
            "OW20260308012", "C1002", "paid", 2,
            {"address": "杭州市西湖区文三路 478 号 2 幢 501 室"},
            [("IT-308012-A", "CHG-65W", 1, 129.0, "normal"), ("IT-308012-B", "MUG-G1", 1, 89.0, "normal")],
        ),
        (
            "OW20260305013", "C1002", "shipped", 3,
            {
                "address": "杭州市西湖区文三路 478 号 2 幢 501 室",
                "shipped_days_ago": 1, "tracking_no": "SF100000000013",
            },
            [("IT-305013-A", "KBD-K3", 1, 399.0, "normal")],
        ),
        # C1003 周宁
        (
            "OW20260302021", "C1003", "delivered", 10,
            {
                "address": "北京市朝阳区建国路 88 号 SOHO 现代城 A 座 1806",
                "delivered_days_ago": 5, "shipped_days_ago": 9,
                "tracking_no": "SF100000000021",
            },
            [("IT-302021-A", "AUD-X1", 1, 299.0, "normal")],
        ),
        (
            "OW20260301022", "C1003", "delivered", 14,
            {
                "address": "北京市朝阳区建国路 88 号 SOHO 现代城 A 座 1806",
                "delivered_days_ago": 12, "shipped_days_ago": 13,
                "tracking_no": "SF100000000022",
            },
            [("IT-301022-A", "CHG-65W", 1, 129.0, "normal")],
        ),
        (
            "OW20260308023", "C1003", "delivered", 4,
            {
                "address": "北京市朝阳区建国路 88 号 SOHO 现代城 A 座 1806",
                "delivered_days_ago": 2, "shipped_days_ago": 3,
                "tracking_no": "SF100000000023",
            },
            [("IT-308023-A", "HYG-MASK", 1, 59.0, "normal")],
            {"shipping_fee": 8.0},
        ),
    ]
    result = []
    for order_no, customer_id, status, age_days, extra, items, *rest in specs:
        shipping_fee = rest[0].get("shipping_fee", 0.0) if rest else 0.0
        order, item_rows = _order(
            order_no, customer_id, status, age_days,
            address=extra["address"],
            delivered_days_ago=extra.get("delivered_days_ago"),
            shipped_days_ago=extra.get("shipped_days_ago"),
            tracking_no=extra.get("tracking_no"),
            items=items, shipping_fee=shipping_fee, now=now,
        )
        result.append((order, item_rows))
    return result


def seed_demo(db_path: str | Path | None = None, *, now: datetime | None = None, reset: bool = False) -> Path:
    """Create tables and deterministic demo data. Safe to call repeatedly."""
    path = resolve_db_path(db_path)
    init_db(path, reset=reset)
    now = now or now_utc()
    conn = connect(path)
    try:
        existing = conn.execute("SELECT value FROM meta WHERE key='seeded_at'").fetchone()
        if existing and not reset:
            return path
        conn.execute("BEGIN IMMEDIATE")
        for c in CUSTOMERS:
            conn.execute(
                "INSERT OR REPLACE INTO customers(customer_id, name, phone, sms_code) VALUES(?,?,?,?)",
                (c["customer_id"], c["name"], c["phone"], c["sms_code"]),
            )
        for p in PRODUCTS:
            conn.execute(
                """INSERT OR REPLACE INTO products
                (sku, name, category, price, description, specs_json, keywords, warranty_months, returnable)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    p["sku"], p["name"], p["category"], p["price"], p["description"],
                    json.dumps(p["specs"], ensure_ascii=False), p["keywords"],
                    p["warranty_months"], p["returnable"],
                ),
            )
        for pol in POLICIES:
            conn.execute(
                "INSERT OR REPLACE INTO policies(id, title, category, content, keywords, version) VALUES(?,?,?,?,?,?)",
                (pol["id"], pol["title"], pol["category"], pol["content"], pol["keywords"], "v1"),
            )
        for g in GUIDES:
            conn.execute(
                "INSERT OR REPLACE INTO troubleshooting_guides(id, sku, title, keywords, steps_json) VALUES(?,?,?,?,?)",
                (g["id"], g["sku"], g["title"], g["keywords"], json.dumps(g["steps"], ensure_ascii=False)),
            )
        for order, items in build_orders(now):
            cols = list(order.keys())
            conn.execute(
                f"INSERT OR REPLACE INTO orders({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
                [order[c] for c in cols],
            )
            for item in items:
                icols = list(item.keys())
                conn.execute(
                    f"INSERT OR REPLACE INTO order_items({','.join(icols)}) VALUES({','.join('?' for _ in icols)})",
                    [item[c] for c in icols],
                )
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('seeded_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (iso_utc(now),),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return path


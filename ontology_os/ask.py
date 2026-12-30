"""智能问数最小版：自然语言问题 -> 规则解析 -> 本体对象查询 -> 带出处回答。

不依赖外部大模型：靠本体定义（对象类型/属性中文名）+ 同义词表 +
常见问法模式解析。解析不了明确说不懂并给示例，绝不编数。
口径：只查已发布本体定义下的对象数据；回答带解析结果、命中对象
主键与筛选口径，出处可复核（对象浏览器按主键可查）。
"""

import re

EXAMPLES = [
    "延期采购订单有多少？",
    "按供应商统计延期采购订单数量",
    "采购订单订购数量总和是多少？",
    "平均延期天数是多少？",
    "哪些库存低于安全库存？",
    "海运中的货物有几票？",
    "按仓库统计可用库存总和",
    "A级供应商有几家？",
]

# 对象类型同义词（display_name 之外常见叫法）；长词优先匹配
TYPE_ALIASES = {
    "purchase_order": ["采购订单", "采购单", "订单"],
    "supplier": ["供应商"],
    "material": ["物料"],
    "inventory": ["库存"],
    "receipt": ["到货单", "收货单"],
    "customer_order": ["客户订单", "销售订单"],
    "cargo_shipment": ["货物", "箱单", "货"],
    "shipping_container": ["集装箱", "箱子"],
    "carrier": ["承运商"],
    "port": ["港口", "场站"],
    "tracking_event": ["轨迹事件", "轨迹"],
    "external_event": ["外部事件"],
}

# 字段同义词（属性 display_name 之外）
FIELD_ALIASES = {
    "qty": ["订购数量", "数量"],
    "delay_days": ["延期天数", "延期"],
    "available_qty": ["可用库存", "库存量", "库存数量"],
    "safety_stock": ["安全库存"],
    "received_qty": ["已到数量", "到货数量"],
    "eta_delay_days": ["eta偏差", "偏差天数", "延误天数"],
    "expedite_count": ["催交次数"],
    "supplier_code": ["供应商"],
    "warehouse": ["仓库"],
    "status": ["状态"],
    "tier": ["等级", "级别"],
    "material_code": ["物料"],
    "carrier_code": ["承运商"],
    "transport_mode": ["运输方式"],
    "destination_port": ["目的港"],
    "origin_port": ["起运港"],
    "congestion_level": ["拥堵等级", "拥堵"],
}

# 状态值中文叫法 -> (字段, 值)；仅对含该字段的类型生效
VALUE_ALIASES = [
    ("冻结", "status", "frozen"),
    ("未关闭", "status", "open"),
    ("进行中", "status", "open"),
    ("海运中", "status", "on_vessel"),
    ("海上", "transport_mode", "sea"),
    ("海运", "transport_mode", "sea"),
    ("陆运", "transport_mode", "land"),
    ("清关", "status", "customs"),
    ("待决策", "decision_status", "pending"),
    ("拥堵严重", "congestion_level", "high"),
]

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _num(text):
    text = text.strip()
    if text in CN_NUM:
        return CN_NUM[text]
    try:
        return float(text) if "." in text else int(text)
    except ValueError:
        return None


def _fmt(value):
    if isinstance(value, float):
        return str(int(value)) if value == int(value) else f"{value:.2f}"
    return str(value)


class AskEngine:
    def __init__(self, ontology, objects, allocations=None):
        self.ontology = ontology
        self.objects = objects
        # 采购订单 -> 客户订单的分配关联（影响类问法靠它遍历，
        # 条件先在采购订单上过滤，再沿关联答客户订单清单）
        self.allocations = allocations or []
        self.types = {ot["id"]: ot for ot in ontology["object_types"]}

    # ------------------------------------------------------------ 解析
    def _match_type(self, q):
        """最长同义词优先；「客户订单」不能被「订单」抢走。

        例外：「A级供应商延期最严重的订单」问的是订单，供应商等级只是
        筛选条件，不能因为「供应商」比「订单」长就把类型抢走。
        """
        if re.search(r"[abc]\s*级供应商", q) and "订单" in q \
                and "purchase_order" in self.types:
            return "purchase_order", "订单"
        best = None
        for type_id, ot in self.types.items():
            names = [ot.get("display_name", "")] + TYPE_ALIASES.get(type_id, [])
            for name in names:
                if name and name in q:
                    if best is None or len(name) > len(best[1]):
                        best = (type_id, name)
        return best  # (type_id, 命中的叫法) 或 None

    def _fields_of(self, type_id):
        return {p["id"]: p for p in self.types[type_id]["properties"]}

    def _match_field(self, q, type_id, exclude=()):
        fields = self._fields_of(type_id)
        best = None
        for fid, prop in fields.items():
            if fid in exclude:
                continue
            names = [prop.get("display_name", "")] + FIELD_ALIASES.get(fid, [])
            for name in names:
                if name and name.lower() in q:
                    if best is None or len(name) > len(best[1]):
                        best = (fid, name)
        return best[0] if best else None

    def _numeric_fields(self, type_id, objs):
        out = []
        for fid in self._fields_of(type_id):
            vals = [o.get(fid) for o in objs]
            if vals and all(isinstance(v, (int, float))
                            and not isinstance(v, bool)
                            for v in vals if v is not None) \
                    and any(v is not None for v in vals):
                out.append(fid)
        return out

    def _parse_filters(self, q, type_id, objs):
        """返回 (谓词列表[(说明, fn)], 已消费说明)。只认明确模式。"""
        fields = self._fields_of(type_id)
        filters = []

        # 否定延期：「没有延期/未延期」是 delay_days = 0，不能反着筛
        no_delay = bool(re.search(r"(没有|未|不|无)延期", q))
        if "delay_days" in fields and no_delay:
            filters.append(("延期天数 = 0（未延期）",
                            lambda o: (o.get("delay_days") or 0) == 0))
        # 区间：「延期天数在3到7天之间」两端都含，不能只剩延期 > 0
        range_m = None
        if "delay_days" in fields:
            range_m = re.search(
                r"(?:延期(?:天数)?)?\s*(?:在)?\s*"
                r"([0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十])\s*"
                r"(?:到|至|-|~)\s*"
                r"([0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十])\s*"
                r"(?:天)?\s*之间", q)
            if range_m:
                lo, hi = _num(range_m.group(1)), _num(range_m.group(2))
                if lo is not None and hi is not None:
                    filters.append((
                        f"延期天数在 {_fmt(lo)} 到 {_fmt(hi)} 之间",
                        lambda o, lo=lo, hi=hi:
                        lo <= (o.get("delay_days") or 0) <= hi))
        # 延期：delay_days > 0（「延期订单」）；带阈值走下面数值比较
        if "delay_days" in fields and "延期" in q and not no_delay \
                and not range_m \
                and not re.search(r"延期(天数)?\s*(超过|大于|>|至少|不少于)", q):
            filters.append(("延期天数 > 0",
                            lambda o: (o.get("delay_days") or 0) > 0))
        # ETA 偏差 > 0
        if "eta_delay_days" in fields and ("偏差" in q or "延误" in q) \
                and not re.search(r"(超过|大于|>|至少)", q):
            filters.append(("ETA 偏差天数 > 0",
                            lambda o: (o.get("eta_delay_days") or 0) > 0))
        # 低于安全库存
        if {"available_qty", "safety_stock"} <= set(fields) \
                and "安全库存" in q and ("低于" in q or "不足" in q
                                         or "小于" in q):
            filters.append(("可用库存 < 安全库存",
                            lambda o: (o.get("available_qty") or 0)
                            < (o.get("safety_stock") or 0)))
        # 数值比较：<字段叫法>(超过|大于|>|至少|不少于|低于|小于|<|等于|=) N
        for fid in self._numeric_fields(type_id, objs):
            names = [fields[fid].get("display_name", "")] \
                + FIELD_ALIASES.get(fid, [])
            for name in sorted({n for n in names if n}, key=len, reverse=True):
                m = re.search(
                    re.escape(name.lower())
                    + r"\s*(超过|大于|>|至少|不少于|不低于|低于|小于|<|等于|=)"
                    r"\s*([0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十])", q)
                if not m:
                    continue
                op, raw = m.group(1), _num(m.group(2))
                if raw is None:
                    continue
                label = fields[fid].get("display_name", fid)
                if op in ("超过", "大于", ">"):
                    filters.append((f"{label} > {_fmt(raw)}",
                                    lambda o, f=fid, v=raw:
                                    (o.get(f) or 0) > v))
                elif op in ("至少", "不少于", "不低于"):
                    filters.append((f"{label} ≥ {_fmt(raw)}",
                                    lambda o, f=fid, v=raw:
                                    (o.get(f) or 0) >= v))
                elif op in ("低于", "小于", "<"):
                    filters.append((f"{label} < {_fmt(raw)}",
                                    lambda o, f=fid, v=raw:
                                    (o.get(f) or 0) < v))
                else:
                    filters.append((f"{label} = {_fmt(raw)}",
                                    lambda o, f=fid, v=raw: o.get(f) == v))
                break
        # 状态/枚举值中文叫法；「未冻结」是否定，不能按「冻结」筛
        for word, fid, value in VALUE_ALIASES:
            if fid not in fields or word not in q:
                continue
            label = fields[fid].get("display_name", fid)
            if re.search(r"(未|没|不|非)" + re.escape(word), q):
                filters.append((f"{label} ≠ {value}（未{word}）",
                                lambda o, f=fid, v=value: o.get(f) != v))
            else:
                filters.append((f"{label} = {value}（{word}）",
                                lambda o, f=fid, v=value: o.get(f) == v))
        # 等级 A/B/C 级：本类型有 tier 直接筛；采购订单经供应商关联筛，
        # 不能把等级条件 silently 丢掉答成全部订单。
        tier_m = re.search(r"([ABCabc])\s*级", q)
        if tier_m and "tier" in fields:
            tier = tier_m.group(1).upper()
            filters.append((f"供应商等级 = {tier}",
                            lambda o, v=tier: o.get("tier") == v))
        elif tier_m and "supplier_code" in fields:
            tier = tier_m.group(1).upper()
            codes = {str(o.get("supplier_code"))
                     for o in self.objects.get("supplier", [])
                     if o.get("tier") == tier}
            filters.append((
                f"供应商等级 = {tier}（经供应商关联）",
                lambda o, codes=codes:
                str(o.get("supplier_code")) in codes))
        # 编码直查：问题里出现某对象主键/编码值（如 SUP-001、MAT-001）
        for fid in fields:
            if not (fid.endswith("_code") or fid == self.types[type_id]
                    ["primary_key"]):
                continue
            values = {str(o.get(fid)) for o in objs if o.get(fid)}
            for value in sorted(values):
                if value.lower() in q:
                    label = fields[fid].get("display_name", fid)
                    filters.append((f"{label} = {value}",
                                    lambda o, f=fid, v=value:
                                    str(o.get(f)) == v))
        # 去重（同说明只留一条）
        seen, uniq = set(), []
        for desc, fn in filters:
            if desc not in seen:
                seen.add(desc)
                uniq.append((desc, fn))
        return uniq

    def _parse_aggregation(self, q, type_id, objs, group_field):
        """返回 (kind, field_id)；kind: count/sum/avg/max/min/list。"""
        numeric = self._numeric_fields(type_id, objs)
        wants_list = any(w in q for w in ("哪些", "列出", "都有什么", "清单"))
        # 「哪些库存低于安全库存，一共有多少」清单回答本身带条数，
        # 不能被「多少」带偏成对某个字段求和。
        if wants_list and not any(w in q for w in
                                  ("总和", "合计", "平均", "最大", "最小")):
            return "list", None
        field = self._match_field(q, type_id,
                                  exclude=(group_field,) if group_field
                                  else ())
        if field not in numeric:
            # 「A级供应商延期最严重的订单」最长字段命中是供应商编码，
            # 但聚合要的是数值字段（延期天数），在数值字段里再找一遍。
            field = None
            fields = self._fields_of(type_id)
            best_len = 0
            for fid in numeric:
                names = [fields[fid].get("display_name", "")] \
                    + FIELD_ALIASES.get(fid, [])
                for name in names:
                    if name and name.lower() in q \
                            and len(name) > best_len:
                        field, best_len = fid, len(name)
        if any(w in q for w in ("平均", "均值")):
            return ("avg", field) if field else (None, None)
        if any(w in q for w in ("总和", "合计", "总共", "一共")):
            # 「一共有多少」是计数；带数值字段才求和
            if field:
                return "sum", field
            return "count", None
        if any(w in q for w in ("最大", "最高", "最多", "最严重",
                                "最长", "最久")):
            return ("max", field) if field else (None, None)
        if any(w in q for w in ("最小", "最低", "最少", "最轻",
                                "最短")):
            return ("min", field) if field else (None, None)
        if any(w in q for w in ("多少", "几", "数量", "个数", "家", "票",
                                "单", "统计", "分组")):
            # 「订购数量是多少」问的是字段值求和，不是计数
            if field and "是多少" in q:
                return "sum", field
            return "count", None
        if field and "是多少" in q:
            return "sum", field
        return None, None

    def _parse_group(self, q, type_id):
        m = re.search(r"按(.+?)(统计|分组|汇总|看|算)", q)
        if not m:
            m = re.search(r"各(.+?)(的|有|是)", q)
        if not m:
            return None
        seg = m.group(1)
        return self._match_field(seg, type_id)

    def _group_label(self, field_id, value):
        """编码值反查名称（如 SUP-001 -> 华强精密），查不到原样。"""
        for ot in self.ontology["object_types"]:
            if ot["primary_key"] == field_id:
                for o in self.objects.get(ot["id"], []):
                    if str(o.get(field_id)) == str(value) and o.get("name"):
                        return f"{value} {o['name']}"
        return str(value)

    # ------------------------------------------------------------ 回答
    # 一句话多个问题时的意图词；双条件单意图（如「延期超过3天，
    # 未冻结的订单有几单」）只有一个意图，不拆。
    _INTENT_WORDS = ("多少", "几", "哪", "哪些", "平均", "总和", "合计",
                     "最大", "最小", "最严重", "最久", "统计", "列出")
    _UNSUPPORTED = ("或者", "还是", "占比", "比例", "同比", "环比",
                    "为什么", "原因", "预测", "明天", "下周", "下个月")

    def ask(self, question):
        """复合句入口：能拆成逐个可解析的问题就逐个答并合并；
        拆不开或含不支持的问法就明说没听懂，绝不只答一半冒充全答。"""
        q_raw = (question or "").strip()
        q = q_raw.lower()
        if not q:
            return self._unknown(q_raw, "问题为空")
        if any(w in q for w in self._UNSUPPORTED):
            return self._unknown(
                q_raw, "这类问法（选择/占比/原因/预测等）目前不支持，"
                       "请拆成计数、求和、平均、最大/最小或清单逐个问")
        # 「延期超过3天影响哪些客户订单」：条件在采购订单上，
        # 答案在客户订单上，必须先过滤再沿 allocations 关联，
        # 不能因为客户订单没有延期字段就把条件丢掉答全量清单。
        if "客户订单" in q and "影响" in q and "延期" in q:
            return self._ask_impact(q_raw, q)
        # 单句里同时要两种聚合（「平均和最大延期天数」）且没有分句，
        # 只答一种就是答非所问，明说拆开问。
        agg_groups = [
            any(w in q for w in ("平均", "均值")),
            any(w in q for w in ("总和", "合计")),
            any(w in q for w in ("最大", "最高", "最严重", "最久", "最长")),
            any(w in q for w in ("最小", "最低", "最轻", "最短")),
        ]
        if sum(agg_groups) > 1 and not re.search(r"[，,；;]", q_raw) \
                and not ("按" in q and "哪" in q):
            return self._unknown(
                q_raw, "一句话里同时问了两种算法，请拆开逐个问"
                       "（如先问平均、再问最大）")
        # 「采购订单和客户订单各有多少」：两类对象分别计数
        each_m = re.search(r"(.+?)和(.+?)各有(多少|几)", q)
        if each_m:
            parts = []
            for seg in (each_m.group(1), each_m.group(2)):
                matched = self._match_type(seg)
                if not matched:
                    return self._unknown(
                        q_raw, f"没认出「{seg}」是哪类对象，请拆开逐个问")
                name = self.types[matched[0]].get(
                    "display_name", matched[0])
                parts.append(self._ask_single(f"{name}有多少"))
            return self._combine(q_raw, parts)
        clauses = [c.strip(" ？?。") for c in re.split(r"[，,；;]", q_raw)]
        clauses = [c for c in clauses if c]
        intent_clauses = [
            c for c in clauses
            if any(w in c.lower() for w in self._INTENT_WORDS)]
        # 清单+计数、分组+最多哪家在单句里已能完整回答，不拆
        single_ok = (
            any(w in q for w in ("哪些", "列出", "清单"))
            and not any(w in q for w in ("平均", "总和", "最大", "最小"))
        ) or ("按" in q and ("统计" in q or "分组" in q)
              and any(w in q for w in ("最多", "最高", "最少", "最低")))
        if len(clauses) > 1 and len(intent_clauses) > 1 and not single_ok:
            parts = []
            for clause in clauses:
                part = self._ask_single(clause)
                if not part["understood"] and parts \
                        and parts[-1]["understood"]:
                    # 后半句省略对象/字段时继承前半句语境再试一次
                    prev = parts[-1]["parsed"] or {}
                    prev_name = prev.get("object_type_name", "")
                    retry = f"{prev_name}{clause}"
                    if prev.get("object_type") == "purchase_order" \
                            and any(w in clause for w in
                                    ("最严重", "最久", "最长")):
                        retry = f"{prev_name}延期{clause}"
                    part = self._ask_single(retry)
                if not part["understood"]:
                    return self._unknown(
                        q_raw, f"一句话里有多个问题，其中「{clause}」"
                               "没听懂，请拆开逐个问")
                parts.append(part)
            return self._combine(q_raw, parts)
        return self._ask_single(question)

    def _combine(self, question, parts):
        """合并多个子问题的回答：答案逐条列，口径与出处合并保留。"""
        answers = []
        for part in parts:
            text = part["answer"].rstrip("。")
            answers.append(text)
        source_ids = []
        for part in parts:
            for sid in (part.get("provenance") or {}).get("source_ids", []):
                if sid not in source_ids:
                    source_ids.append(sid)
        return {
            "understood": True,
            "question": question,
            "answer": "；".join(answers) + "。",
            "value": None,
            "rows": [],
            "parts": parts,
            "parsed": {"compound": True,
                       "parts": [p["parsed"] for p in parts]},
            "provenance": {
                "caliber": "；".join(
                    (p.get("provenance") or {}).get("caliber", "")
                    for p in parts),
                "scanned": sum(
                    (p.get("provenance") or {}).get("scanned", 0)
                    for p in parts),
                "matched": sum(
                    (p.get("provenance") or {}).get("matched", 0)
                    for p in parts),
                "source_ids": source_ids,
                "definition": "已发布本体定义",
            },
            "examples": EXAMPLES,
        }

    def _ask_impact(self, q_raw, q):
        """延期条件 -> 采购订单过滤 -> allocations 关联 -> 客户订单清单。"""
        if not self.allocations:
            return self._unknown(
                q_raw, "没有采购订单与客户订单的关联数据，"
                       "无法按延期条件算影响范围")
        m = re.search(
            r"延期(?:天数)?\s*(超过|大于|>|至少|不少于|不低于)\s*"
            r"([0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十])", q)
        if m:
            threshold = _num(m.group(2))
            if m.group(1) in ("至少", "不少于", "不低于"):
                cond = lambda d: d >= threshold
                cond_label = f"采购订单延期天数 ≥ {_fmt(threshold)}"
            else:
                cond = lambda d: d > threshold
                cond_label = f"采购订单延期天数 > {_fmt(threshold)}"
        elif re.search(r"(没有|未|不|无)延期", q):
            return self._unknown(
                q_raw, "「未延期影响哪些客户订单」口径不清，"
                       "请换成延期阈值问法（如延期超过3天影响哪些客户订单）")
        else:
            cond = lambda d: d > 0
            cond_label = "采购订单延期天数 > 0"
        pos = {str(o.get("po_no")): o
               for o in self.objects.get("purchase_order", [])}
        sos = {str(o.get("so_no")): o
               for o in self.objects.get("customer_order", [])}
        hit, excluded = [], []
        for alloc in self.allocations:
            po = pos.get(str(alloc.get("po_no")))
            so = sos.get(str(alloc.get("so_no")))
            if po is None or so is None:
                continue
            delay = po.get("delay_days") or 0
            entry = (str(alloc["so_no"]), str(alloc["po_no"]), delay)
            (hit if cond(delay) else excluded).append(entry)
        # 同一客户订单被多张采购订单影响时只列一次，出处保留全部
        seen, rows = set(), []
        for so_no, po_no, delay in hit:
            if so_no in seen:
                continue
            seen.add(so_no)
            rows.append({**sos[so_no], "via_po_no": po_no,
                         "po_delay_days": delay})
        names = "、".join(
            f"{r['so_no']}（经 {r['via_po_no']}，延期 "
            f"{_fmt(r['po_delay_days'])} 天）" for r in rows) or "无"
        excluded_text = "、".join(
            f"{so_no}（经 {po_no}，延期 {_fmt(delay)} 天，未达条件）"
            for so_no, po_no, delay in excluded)
        caliber = (
            f"筛选：{cond_label}，先过滤采购订单再经 allocations "
            f"关联客户订单；命中 {len(rows)} 条"
            + (f"；筛掉：{excluded_text}" if excluded_text else ""))
        answer = (f"受影响的客户订单共 {len(rows)} 条：{names}。")
        return {
            "understood": True, "question": q_raw, "answer": answer,
            "value": len(rows), "rows": rows,
            "parsed": {
                "object_type": "customer_order",
                "object_type_name": "客户订单",
                "matched_word": "客户订单",
                "filters": [cond_label + "（经 allocations 关联）"],
                "aggregation": "list", "aggregation_field": None,
                "group_by": None,
            },
            "provenance": {
                "caliber": caliber,
                "scanned": len(pos) + len(sos),
                "matched": len(rows),
                "source_ids": [r["so_no"] for r in rows],
                "definition": "已发布本体定义",
            },
            "examples": EXAMPLES,
        }

    def _ask_single(self, question):
        q_raw = (question or "").strip()
        q = q_raw.lower()
        if not q:
            return self._unknown(q_raw, "问题为空")
        matched = self._match_type(q)
        if not matched:
            # 只提字段没提类型（如「平均延期天数」）：按字段反推类型，
            # 多个类型都有该字段时按常用顺序取第一个，口径里明示。
            for type_id in ("purchase_order", "inventory", "cargo_shipment",
                            "supplier", "receipt", "customer_order"):
                if type_id in self.types and self._match_field(q, type_id):
                    matched = (type_id, self._match_field(q, type_id))
                    break
        if not matched:
            return self._unknown(q_raw, "没认出要查哪类对象")
        type_id, type_word = matched
        ot = self.types[type_id]
        objs = list(self.objects.get(type_id, []))
        group_field = self._parse_group(q, type_id)
        kind, agg_field = self._parse_aggregation(q, type_id, objs,
                                                  group_field)
        # 「按供应商统计延期数量，最多的是哪家」：分组计数后报最高组，
        # 不能被「最多」带偏成对订购数量求最大值。
        group_top = None
        if group_field and "哪" in q:
            if any(w in q for w in ("最多", "最高")):
                group_top, kind, agg_field = "max", "count", None
            elif any(w in q for w in ("最少", "最低")):
                group_top, kind, agg_field = "min", "count", None
        if kind is None:
            return self._unknown(
                q_raw, f"认出了「{ot.get('display_name', type_id)}」，"
                       "但没认出要算什么（计数/求和/平均/列出）")
        filters = self._parse_filters(q, type_id, objs)
        # 护栏：问题里带了条件词、但一个筛选都没解析出来时，
        # 绝不把未过滤的清单/计数端出来，整句诚实拒答。
        # （延期极值/平均的筛选在下面才移除，不受此护栏影响：
        # 那些问法 filters 里本来就有延期条件。）
        if kind in ("list", "count") and not filters:
            cond_words = [w for w in ("延期", "冻结", "超过", "大于",
                                      "至少", "低于安全库存", "海运中",
                                      "清关", "拥堵")
                          if w in q]
            if cond_words:
                return self._unknown(
                    q_raw, f"条件「{'、'.join(cond_words)}」没能解析到"
                           f"「{ot.get('display_name', type_id)}」的字段上，"
                           "不拿未过滤的结果冒充")
        if agg_field == "delay_days" and kind in ("avg", "max", "min", "sum"):
            # 「平均延期天数」问的是全部订单的延期分布，不先筛掉未延期
            filters = [(d, fn) for d, fn in filters
                       if d != "延期天数 > 0"]
        matched_objs = [o for o in objs
                        if all(fn(o) for _, fn in filters)]
        pk = ot["primary_key"]
        fields = self._fields_of(type_id)
        agg_label = {"count": "数量", "list": "清单"}.get(kind) or (
            f"{fields[agg_field].get('display_name', agg_field)}"
            f"{ {'sum': '总和', 'avg': '平均', 'max': '最大值', 'min': '最小值'}[kind] }")
        caliber = (f"对象类型「{ot.get('display_name', type_id)}」"
                   f"（{type_id}），共 {len(objs)} 条"
                   + ("；筛选：" + "、".join(d for d, _ in filters)
                      if filters else "；无筛选")
                   + f"；命中 {len(matched_objs)} 条；聚合：{agg_label}"
                   + (f"，按{fields[group_field].get('display_name', group_field)}分组"
                      if group_field else ""))
        parsed = {
            "object_type": type_id,
            "object_type_name": ot.get("display_name", type_id),
            "matched_word": type_word,
            "filters": [d for d, _ in filters],
            "aggregation": kind,
            "aggregation_field": agg_field,
            "group_by": group_field,
        }
        provenance = {
            "caliber": caliber,
            "scanned": len(objs),
            "matched": len(matched_objs),
            "source_ids": [str(o.get(pk)) for o in matched_objs],
            "definition": "已发布本体定义",
        }

        def agg(rows):
            if kind == "count":
                return len(rows)
            vals = [o.get(agg_field) for o in rows
                    if isinstance(o.get(agg_field), (int, float))]
            if not vals:
                return None
            if kind == "sum":
                return sum(vals)
            if kind == "avg":
                return round(sum(vals) / len(vals), 2)
            if kind == "max":
                return max(vals)
            return min(vals)

        if group_field:
            groups = {}
            for o in matched_objs:
                groups.setdefault(o.get(group_field), []).append(o)
            rows = [{"group": self._group_label(group_field, key),
                     "value": agg(rows_), "count": len(rows_),
                     "source_ids": [str(o.get(pk)) for o in rows_]}
                    for key, rows_ in sorted(groups.items(),
                                             key=lambda kv: str(kv[0]))]
            answer = (f"按{fields[group_field].get('display_name', group_field)}"
                      f"分组，{ot.get('display_name', type_id)}"
                      f"{agg_label}：" + "；".join(
                          f"{r['group']} {_fmt(r['value'])}" for r in rows)
                      + "。")
            if group_top and rows:
                best = (max if group_top == "max" else min)(
                    r["value"] for r in rows)
                picks = [r for r in rows if r["value"] == best]
                word = "最多" if group_top == "max" else "最少"
                names = "、".join(r["group"] for r in picks)
                tie = "，并列" if len(picks) > 1 else ""
                answer += (f"其中{word}的是 {names}"
                           f"（{_fmt(best)}{tie}）。")
            return {"understood": True, "question": q_raw, "answer": answer,
                    "value": None, "rows": rows, "parsed": parsed,
                    "provenance": provenance, "examples": EXAMPLES}
        if kind == "list":
            rows = [{pk: o.get(pk),
                     **{fid: o.get(fid) for fid in fields if fid != pk}}
                    for o in matched_objs]
            names = "、".join(str(o.get(pk)) for o in matched_objs) or "无"
            answer = (f"符合条件的{ot.get('display_name', type_id)}"
                      f"共 {len(matched_objs)} 条：{names}。")
            return {"understood": True, "question": q_raw, "answer": answer,
                    "value": len(matched_objs), "rows": rows,
                    "parsed": parsed, "provenance": provenance,
                    "examples": EXAMPLES}
        value = agg(matched_objs)
        if value is None:
            answer = (f"符合条件的{ot.get('display_name', type_id)}"
                      f"共 {len(matched_objs)} 条，{agg_label}无数据可算。")
        elif kind in ("max", "min"):
            # 「延期最严重的订单是哪张」要的是对象本身，不只是极值
            top = [str(o.get(pk)) for o in matched_objs
                   if o.get(agg_field) == value]
            answer = (f"{ot.get('display_name', type_id)}{agg_label}"
                      f"为 {_fmt(value)}，对应对象：{'、'.join(top)}"
                      f"（命中 {len(matched_objs)} 条）。")
        else:
            answer = (f"{ot.get('display_name', type_id)}{agg_label}"
                      f"为 {_fmt(value)}"
                      f"（命中 {len(matched_objs)} 条）。")
        return {"understood": True, "question": q_raw, "answer": answer,
                "value": value, "rows": [], "parsed": parsed,
                "provenance": provenance, "examples": EXAMPLES}

    def _unknown(self, question, reason):
        return {
            "understood": False,
            "question": question,
            "answer": f"这个问题我没听懂（{reason}），不编数。"
                      "可以换个问法，试试下面的示例。",
            "value": None, "rows": [], "parsed": None,
            "provenance": None, "examples": EXAMPLES,
        }

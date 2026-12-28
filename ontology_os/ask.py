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
    def __init__(self, ontology, objects):
        self.ontology = ontology
        self.objects = objects
        self.types = {ot["id"]: ot for ot in ontology["object_types"]}

    # ------------------------------------------------------------ 解析
    def _match_type(self, q):
        """最长同义词优先；「客户订单」不能被「订单」抢走。"""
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

        # 延期：delay_days > 0（「延期订单」）；带阈值走下面数值比较
        if "delay_days" in fields and "延期" in q \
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
        # 状态/枚举值中文叫法
        for word, fid, value in VALUE_ALIASES:
            if fid in fields and word in q:
                label = fields[fid].get("display_name", fid)
                filters.append((f"{label} = {value}（{word}）",
                                lambda o, f=fid, v=value: o.get(f) == v))
        # 等级 A/B/C 级
        if "tier" in fields:
            m = re.search(r"([ABCabc])\s*级", q)
            if m:
                tier = m.group(1).upper()
                filters.append((f"供应商等级 = {tier}",
                                lambda o, v=tier: o.get("tier") == v))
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
        if wants_list and not any(w in q for w in
                                  ("多少", "几", "总和", "合计", "平均")):
            return "list", None
        field = self._match_field(q, type_id,
                                  exclude=(group_field,) if group_field
                                  else ())
        if field not in numeric:
            field = None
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
    def ask(self, question):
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
        if kind is None:
            return self._unknown(
                q_raw, f"认出了「{ot.get('display_name', type_id)}」，"
                       "但没认出要算什么（计数/求和/平均/列出）")
        filters = self._parse_filters(q, type_id, objs)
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

"""对象集（阶段 1）：按类型 + 过滤条件圈一组对象，保存后可复用。

设计见 docs/object-sets.md。两种形态（ROADMAP 阶段 1 口径）：
  - dynamic：{object_type, filter} 查询定义，每次求值按当前数据持续命中，
    对象状态变了集合成员随之增减（工作台队列的形态）。
  - static：{object_type, object_ids} 主键列表，成员固定；对象被删时
    求值结果以 missing_ids 明示，不静默丢弃。

过滤 DSL 是声明式 JSON（不用表达式字符串，避免与规则三联体的表达式
求值混口径，也便于配置面将来做表单编辑）：
  {"all": [条件...]} / {"any": [条件...]} / {"not": 条件} 可嵌套，
  叶子条件 {property, op, value}，op 见 OPS。裸列表等价于 {"all": [...]}，
  空过滤 = 该类型全部对象。

本模块是纯函数：只读已发布本体定义做校验、只读对象数据求值，
不读库、不改输入。持久化与批量动作衔接在 store.py，HTTP 入口在 server.py。
"""

import copy
import re

OPS = ("eq", "ne", "gt", "gte", "lt", "lte",
       "in", "not_in", "contains", "exists", "not_exists", "between")
KINDS = ("dynamic", "static")
MAX_FILTER_DEPTH = 5
MAX_CONDITIONS = 50
MAX_STATIC_IDS = 1000
_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ObjectSetError(Exception):
    """对象集定义不合法（HTTP 422）；errors 是给人看的错误清单。"""

    def __init__(self, message, errors=None):
        super().__init__(message)
        self.errors = errors or [message]


def _object_type(ontology, type_id):
    for ot in ontology.get("object_types", []):
        if ot.get("id") == type_id:
            return ot
    return None


def _property_ids(type_def):
    props = {p["id"] for p in type_def.get("properties", []) if p.get("id")}
    if type_def.get("primary_key"):
        props.add(type_def["primary_key"])
    return props


def _validate_condition(cond, props, errors, where, depth, counter):
    counter[0] += 1
    if counter[0] > MAX_CONDITIONS:
        errors.append(f"过滤条件超过上限 {MAX_CONDITIONS} 条")
        return
    if depth > MAX_FILTER_DEPTH:
        errors.append(f"{where} 嵌套过深（上限 {MAX_FILTER_DEPTH} 层）")
        return
    if isinstance(cond, list):
        for i, item in enumerate(cond):
            _validate_condition(item, props, errors, f"{where}[{i}]",
                                depth + 1, counter)
        return
    if not isinstance(cond, dict) or not cond:
        errors.append(f"{where} 必须是条件对象或条件列表")
        return
    groups = [k for k in ("all", "any", "not") if k in cond]
    if groups:
        if len(groups) > 1 or len(cond) > 1:
            errors.append(f"{where} 分组条件只能含 all / any / not 之一")
            return
        key = groups[0]
        if key == "not":
            _validate_condition(cond["not"], props, errors,
                                f"{where}.not", depth + 1, counter)
        elif not isinstance(cond[key], list):
            errors.append(f"{where}.{key} 必须是条件列表")
        else:
            for i, item in enumerate(cond[key]):
                _validate_condition(item, props, errors,
                                    f"{where}.{key}[{i}]", depth + 1, counter)
        return
    prop, op = cond.get("property"), cond.get("op")
    if not prop:
        errors.append(f"{where} 缺少 property")
    elif props and prop not in props:
        errors.append(f"{where} 的 property {prop} 不属于该对象类型的属性")
    if op not in OPS:
        errors.append(f"{where} 的 op 必须是 {'/'.join(OPS)} 之一：{op!r}")
        return
    if op in ("exists", "not_exists"):
        return
    if "value" not in cond:
        errors.append(f"{where} op={op} 必须给 value")
        return
    value = cond["value"]
    if op in ("in", "not_in") and not isinstance(value, list):
        errors.append(f"{where} op={op} 的 value 必须是列表")
    if op == "between" and not (isinstance(value, list) and len(value) == 2):
        errors.append(f"{where} op=between 的 value 必须是 [下限, 上限]")


def normalize_definition(ontology, definition):
    """校验并补齐对象集定义，返回可保存的规范形（不含时间戳/作者，
    那些由 Store 落库时补）。不合法抛 ObjectSetError 带错误清单。"""
    if not isinstance(definition, dict):
        raise ObjectSetError("对象集定义必须是对象")
    errors = []
    set_id = definition.get("id")
    if not set_id or not _ID_RE.match(str(set_id)):
        errors.append("对象集 id 须为小写字母开头的蛇形标识"
                      "（^[a-z][a-z0-9_]{0,63}$）")
    type_id = definition.get("object_type")
    type_def = _object_type(ontology, type_id) if type_id else None
    if not type_id:
        errors.append("对象集必须给 object_type")
    elif type_def is None:
        errors.append(f"object_type 不在已发布定义中：{type_id}")
    kind = definition.get("kind") or (
        "static" if definition.get("object_ids") else "dynamic")
    if kind not in KINDS:
        errors.append(f"kind 必须是 {'/'.join(KINDS)} 之一：{kind!r}")
        kind = "dynamic"
    normalized = {
        "id": set_id,
        "display_name": definition.get("display_name") or set_id,
        "description": definition.get("description") or "",
        "object_type": type_id,
        "kind": kind,
    }
    if kind == "dynamic":
        filt = definition.get("filter")
        if filt is None:
            filt = {"all": []}
        props = _property_ids(type_def) if type_def else set()
        _validate_condition(filt, props, errors, "filter", 0, [0])
        normalized["filter"] = copy.deepcopy(filt)
    else:
        raw_ids = definition.get("object_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            errors.append("static 对象集必须给非空 object_ids 主键列表")
            raw_ids = []
        if len(raw_ids) > MAX_STATIC_IDS:
            errors.append(f"object_ids 超过上限 {MAX_STATIC_IDS} 条")
        seen, ids = set(), []
        for raw in raw_ids:
            value = str(raw)
            if value not in seen:  # 去重保序：重复主键没有语义
                seen.add(value)
                ids.append(value)
        normalized["object_ids"] = ids
    if errors:
        raise ObjectSetError("对象集定义不合法：" + "；".join(errors), errors)
    return normalized


def _compare(actual, op, value):
    """叶子比较。类型不可比（如字符串与数字比大小）一律不命中，
    不抛错：数据形状漂移时集合变小是可观察的，崩溃不是。"""
    if op == "exists":
        return actual is not None
    if op == "not_exists":
        return actual is None
    if actual is None:
        return op == "ne" and value is not None
    try:
        if op == "eq":
            return actual == value
        if op == "ne":
            return actual != value
        if op == "gt":
            return actual > value
        if op == "gte":
            return actual >= value
        if op == "lt":
            return actual < value
        if op == "lte":
            return actual <= value
        if op == "in":
            return actual in value
        if op == "not_in":
            return actual not in value
        if op == "contains":
            return str(value).lower() in str(actual).lower()
        if op == "between":
            return value[0] <= actual <= value[1]
    except TypeError:
        return False
    return False


def matches(cond, obj):
    """对象是否命中过滤条件（定义已过 normalize_definition 校验）。"""
    if cond is None:
        return True
    if isinstance(cond, list):
        return all(matches(item, obj) for item in cond)
    if "all" in cond:
        return all(matches(item, obj) for item in cond["all"])
    if "any" in cond:
        return any(matches(item, obj) for item in cond["any"])
    if "not" in cond:
        return not matches(cond["not"], obj)
    return _compare(obj.get(cond.get("property")),
                    cond.get("op"), cond.get("value"))


def evaluate(ontology, objects, definition, limit=None):
    """按定义求值，返回 {object_set, object_type, kind, count,
    object_ids, objects, missing_ids, truncated}。

    dynamic 按对象现有顺序（Store 载入时已按主键排序）返回命中；
    static 按 object_ids 声明顺序返回，找不到的主键进 missing_ids。
    limit 只截断 objects 明细，count/object_ids 始终是全量，
    批量处置据此能看到自己将作用于多少对象。
    """
    definition = normalize_definition(ontology, definition)
    type_id = definition["object_type"]
    type_def = _object_type(ontology, type_id)
    pk_field = type_def["primary_key"]
    pool = objects.get(type_id, [])
    missing_ids = []
    if definition["kind"] == "static":
        by_pk = {str(o.get(pk_field)): o for o in pool}
        hit = []
        for pk in definition["object_ids"]:
            if pk in by_pk:
                hit.append(by_pk[pk])
            else:
                missing_ids.append(pk)
    else:
        hit = [o for o in pool if matches(definition["filter"], o)]
    object_ids = [str(o.get(pk_field)) for o in hit]
    shown = hit if limit is None else hit[:max(0, int(limit))]
    return {
        "object_set": definition,
        "object_type": type_id,
        "kind": definition["kind"],
        "count": len(hit),
        "object_ids": object_ids,
        "objects": copy.deepcopy(shown),
        "missing_ids": missing_ids,
        "truncated": len(shown) < len(hit),
    }

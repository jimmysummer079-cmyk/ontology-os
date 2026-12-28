"""派生属性声明化（阶段 1）：定义声明、运行时求值。

派生属性不再是 Store 里写死的两个函数调用，而是本体定义
``ontology.derived_properties`` 中的声明：

  {id, display_name, object_type, type, function_ref, parameters,
   inputs: [{alias, object_type, cardinality, match}], breakdown_key}

- ``function_ref`` 只能引用本模块注册的内置纯函数，不接受任意代码/
  表达式（与规则受限求值器同一信任边界）；
- ``parameters`` 是配置面可看可改的数值/布尔参数，发布校验按
  PARAMETER_SPECS 查未知键、类型与范围；
- ``inputs`` 声明求值要读的关联对象：match 是
  {目标对象字段: 关联对象字段} 的等值匹配，cardinality=one 取首个、
  many 取全部；
- 运行时按已发布声明求值，草稿改动发布后才生效（与规则/动作同口径）。

旧已发布定义没有 derived_properties 键时，用 DEFAULT_DERIVED_PROPERTIES
兼容（与种子声明等价）；显式声明为空数组表示该本体没有派生属性。
"""

import copy

from . import functions

# function_ref -> {参数名: (默认值, 最小值, 最大值, 中文标签)}
# 布尔参数的范围写 (默认, None, None, 标签)。
PARAMETER_SPECS = {
    "delay_risk_score": {
        "delay_weight": (40, 0, 100, "延期天数权重（满分）"),
        "delay_cap_days": (14, 1, 365, "延期天数封顶（天）"),
        "tier_a_points": (20, 0, 100, "A 级供应商分"),
        "tier_b_points": (12, 0, 100, "B 级供应商分"),
        "tier_c_points": (5, 0, 100, "C 级供应商分"),
        "tier_unknown_points": (10, 0, 100, "未知等级供应商分"),
        "inventory_weight": (25, 0, 100, "库存缺口权重（满分）"),
        "missing_inventory_points": (12.5, 0, 100, "无库存记录中性分"),
        "receipt_weight": (15, 0, 100, "未到货比例权重（满分）"),
        "precision": (1, 0, 6, "保留小数位"),
    },
    "kit_rate": {
        "include_inventory": (True, None, None, "计入可用库存"),
        "include_receipts": (True, None, None, "计入已到货量"),
        "precision": (3, 0, 6, "保留小数位"),
    },
}

FUNCTION_REFS = tuple(PARAMETER_SPECS)


def default_parameters(function_ref):
    return {name: spec[0]
            for name, spec in PARAMETER_SPECS.get(function_ref, {}).items()}


def parameter_errors(function_ref, parameters):
    """参数校验错误清单（发布校验与运行时共用），空 = 合法。"""
    if function_ref not in PARAMETER_SPECS:
        return [f"function_ref 未注册：{function_ref}"
                f"（可选：{', '.join(FUNCTION_REFS)}）"]
    if parameters is None:
        return []
    if not isinstance(parameters, dict):
        return ["parameters 必须是对象"]
    errors = []
    specs = PARAMETER_SPECS[function_ref]
    for name, value in parameters.items():
        if name not in specs:
            errors.append(f"parameters 含未知参数：{name}"
                          f"（{function_ref} 可用：{', '.join(specs)}）")
            continue
        default, lo, hi, _label = specs[name]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                errors.append(f"parameters.{name} 必须是布尔值：{value!r}")
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"parameters.{name} 必须是数字：{value!r}")
        elif not lo <= value <= hi:
            errors.append(f"parameters.{name} 超出范围 [{lo}, {hi}]：{value}")
    return errors


def normalize_parameters(function_ref, parameters):
    """补齐默认值；非法参数抛 ValueError（调用方转成清单式错误）。"""
    errors = parameter_errors(function_ref, parameters)
    if errors:
        raise ValueError("；".join(errors))
    merged = default_parameters(function_ref)
    merged.update(parameters or {})
    return merged


DEFAULT_DERIVED_PROPERTIES = [
    {
        "id": "delay_risk_score",
        "display_name": "延期风险分",
        "description": "0-100，越高越危险：延期天数、供应商等级、库存缺口、"
                       "未到货比例四项加权。权重在 parameters 里声明，"
                       "配置面可改，发布后运行时按新权重求值。",
        "object_type": "purchase_order",
        "type": "number",
        "unit": "分",
        "function_ref": "delay_risk_score",
        "parameters": default_parameters("delay_risk_score"),
        "inputs": [
            {"alias": "supplier", "object_type": "supplier",
             "cardinality": "one", "match": {"supplier_code": "supplier_code"}},
            {"alias": "inventory", "object_type": "inventory",
             "cardinality": "many", "match": {"material_code": "material_code"}},
            {"alias": "receipts", "object_type": "receipt",
             "cardinality": "many", "match": {"po_no": "po_no"}},
        ],
        "breakdown_key": "risk_factors",
    },
    {
        "id": "kit_rate",
        "display_name": "齐套率",
        "description": "0-1：可用库存 + 已到货能覆盖订购量的比例。"
                       "是否计入库存/到货在 parameters 里声明。",
        "object_type": "purchase_order",
        "type": "number",
        "unit": "比例",
        "function_ref": "kit_rate",
        "parameters": default_parameters("kit_rate"),
        "inputs": [
            {"alias": "inventory", "object_type": "inventory",
             "cardinality": "many", "match": {"material_code": "material_code"}},
            {"alias": "receipts", "object_type": "receipt",
             "cardinality": "many", "match": {"po_no": "po_no"}},
        ],
        "breakdown_key": "kit_breakdown",
    },
]


def definitions_for(ontology, object_type=None):
    """已发布声明清单（深拷贝）；缺键用兼容默认，空数组表示无派生属性。"""
    declared = (ontology or {}).get("derived_properties")
    if declared is None:
        declared = DEFAULT_DERIVED_PROPERTIES
    if not isinstance(declared, list):
        return []
    result = [copy.deepcopy(d) for d in declared if isinstance(d, dict)]
    if object_type is not None:
        result = [d for d in result if d.get("object_type") == object_type]
    return result


def evaluate(definition, target, inputs):
    """按声明求值，返回 (value, breakdown)。

    inputs 是 {alias: 对象或对象列表}，由 Store 按声明的 match 解析；
    缺失的 alias 按空处理（函数内部有中性口径），不静默编造数据。
    """
    function_ref = definition.get("function_ref")
    params = normalize_parameters(function_ref, definition.get("parameters"))
    inputs = inputs or {}
    if function_ref == "delay_risk_score":
        result = functions.delay_risk_score(
            target, inputs.get("supplier"), inputs.get("inventory") or [],
            inputs.get("receipts") or [], parameters=params)
        return result["score"], result["factors"]
    if function_ref == "kit_rate":
        result = functions.kit_rate(
            target, inputs.get("inventory") or [],
            inputs.get("receipts") or [], parameters=params)
        return result["rate"], result["breakdown"]
    raise ValueError(f"function_ref 未注册：{function_ref}")

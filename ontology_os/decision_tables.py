"""决策表最小版：规则三联体的表形态。

语义见 docs/decision-tables.md。要点：
- 命中策略 hit_policy: first（首行命中即停）/ collect（收集全部命中行）。
- 条件列 condition_columns 与三联体 bindings 同形态（alias/label_zh）；
  单元格是一元测试片段（如 "> 3"、"== 'A'"），空单元格表示任意。
  拼成完整表达式后复用 ontology_os.rules 的校验与求值，不新造表达式语言。
- 动作列 action_columns 给出输出字段；单元格为常量，或
  {"expression": "..."} 时在上下文中求值。
- 整表即一条三联体：prose_zh 是语文原文，生成表达式是机执行形态，
  条件列即字段绑定；中文投影复用 rules.chinese_projection 逐行生成。
"""

import json

from . import rules


class DecisionTableError(ValueError):
    """决策表定义或求值错误，携带可给人看的诊断。"""


def _cell_expression(alias, cell):
    """把条件单元格拼成完整表达式；空单元格返回 None（任意）。"""
    if cell is None or (isinstance(cell, str) and not cell.strip()):
        return None
    if not isinstance(cell, str):
        raise DecisionTableError(f"条件单元格必须是字符串，收到 {type(cell).__name__}")
    text = cell.strip()
    if text[0] in "<>=!" or text.startswith(("in ", "not in ")):
        return f"{alias} {text}"
    return text  # 已是完整表达式


def _row_expression(table, row):
    parts = []
    for col, cell in zip(table["condition_columns"], row.get("conditions", [])):
        expr = _cell_expression(col["alias"], cell)
        if expr:
            parts.append(expr)
    return " and ".join(parts) if parts else "1 == 1"


def validate_table(table):
    """校验决策表定义，返回 {ok, errors, warnings}，不抛异常。"""
    errors, warnings = [], []
    if not isinstance(table, dict):
        return {"ok": False, "errors": ["决策表定义必须是对象"], "warnings": []}
    if table.get("hit_policy", "first") not in ("first", "collect"):
        errors.append(f"hit_policy 只支持 first/collect，收到 {table.get('hit_policy')!r}")
    cond_cols = table.get("condition_columns") or []
    act_cols = table.get("action_columns") or []
    rows = table.get("rows") or []
    if not cond_cols:
        errors.append("condition_columns 不能为空")
    if not act_cols:
        errors.append("action_columns 不能为空")
    if not rows:
        errors.append("rows 不能为空")
    act_names = [c.get("name") for c in act_cols]
    if len(set(act_names)) != len(act_names):
        errors.append("action_columns 的 name 不能重复")
    seen_ids = set()
    has_fallback = False
    earlier = []
    for row in rows:
        rid = row.get("id")
        if not rid:
            errors.append("每行必须有 id")
        elif rid in seen_ids:
            errors.append(f"行 id 重复：{rid}")
        seen_ids.add(rid)
        conditions = row.get("conditions", [])
        actions = row.get("actions", [])
        if len(conditions) != len(cond_cols):
            errors.append(f"行 {rid} 条件数 {len(conditions)} 与条件列数 {len(cond_cols)} 不齐")
            continue
        if len(actions) != len(act_cols):
            errors.append(f"行 {rid} 动作数 {len(actions)} 与动作列数 {len(act_cols)} 不齐")
        if all(not (isinstance(c, str) and c.strip()) for c in conditions):
            has_fallback = True
        # 重叠/不可达：first 策略下，前行条件全空或与本行完全相同则本行不可达
        if table.get("hit_policy", "first") == "first":
            for prev_id, prev_conditions in earlier:
                if all(not (isinstance(c, str) and c.strip()) for c in prev_conditions) \
                        or prev_conditions == conditions:
                    warnings.append(f"行 {rid} 被前行 {prev_id} 覆盖，first 策略下不可达")
                    break
        earlier.append((rid, conditions))
        # 表达式校验（复用规则校验器），诊断带行定位
        try:
            expr = _row_expression(table, row)
        except DecisionTableError as exc:
            errors.append(f"行 {rid}：{exc}")
            continue
        diag = rules.validate(expr)
        if not diag["ok"]:
            errors.append(f"行 {rid} 表达式不合法：{'；'.join(diag['errors'])}（{expr}）")
        for value in actions:
            if isinstance(value, dict) and "expression" in value:
                diag = rules.validate(value["expression"])
                if not diag["ok"]:
                    errors.append(f"行 {rid} 动作表达式不合法：{'；'.join(diag['errors'])}")
    if rows and not has_fallback:
        warnings.append("没有全空兜底行，上下文可能无命中（空洞）")
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def table_projection_zh(table):
    """逐行中文投影：条件列别名换中文标签，复用三联体投影。"""
    bindings = [{"alias": c["alias"], "label_zh": c.get("label_zh", c["alias"])}
                for c in table.get("condition_columns", [])]
    lines = []
    for row in table.get("rows", []):
        expr = _row_expression(table, row)
        actions = "，".join(
            f"{col.get('label_zh', col['name'])}={value}"
            for col, value in zip(table.get("action_columns", []), row.get("actions", [])))
        if expr == "1 == 1":  # 全空兜底行，别把内部恒真式露给人看
            lines.append(f"{row.get('id')}：任意情况（无条件兜底），{actions}")
            continue
        projection = rules.chinese_projection({"expression": expr, "bindings": bindings})
        lines.append(f"{row.get('id')}：当 {projection} 时，{actions}")
    return lines


def evaluate_table(table, context):
    """输入决策表定义 + 上下文，输出命中行与结果。

    返回 {hit_policy, hit_rows: [行 id], results: [动作 dict],
    hits: [{row_id, prose_zh, projection_zh, result, explanation_zh}],
    explanation_zh: 中文命中解释, projection_zh: [逐行中文投影],
    warnings}。无命中时 hit_rows/results/hits 为空，不抛异常；
    定义不合法或求值失败抛 DecisionTableError。
    """
    diag = validate_table(table)
    if not diag["ok"]:
        raise DecisionTableError("决策表定义不合法：" + "；".join(diag["errors"]))
    projections = table_projection_zh(table)
    hit_rows, results, hits = [], [], []
    for row, projection in zip(table["rows"], projections):
        expr = _row_expression(table, row)
        try:
            matched = bool(rules.evaluate(expr, context))
        except rules.ExpressionError as exc:
            raise DecisionTableError(f"行 {row.get('id')} 求值失败：{exc}") from exc
        if not matched:
            continue
        result = {}
        for col, value in zip(table["action_columns"], row.get("actions", [])):
            if isinstance(value, dict) and "expression" in value:
                try:
                    value = rules.evaluate(value["expression"], context)
                except rules.ExpressionError as exc:
                    raise DecisionTableError(f"行 {row.get('id')} 动作求值失败：{exc}") from exc
            result[col["name"]] = value
        hit_rows.append(row["id"])
        results.append(result)
        hits.append({
            "row_id": row["id"],
            "prose_zh": row.get("prose_zh", ""),
            "projection_zh": projection,
            "result": result,
            "explanation_zh": "命中行 {}：{}".format(
                row["id"], projection.split("：", 1)[-1]),
        })
        if table.get("hit_policy", "first") == "first":
            break
    if hits:
        policy_zh = "首行命中即停" if table.get("hit_policy", "first") == "first" \
            else "收集全部命中行"
        explanation = (f"命中策略 {table.get('hit_policy', 'first')}"
                       f"（{policy_zh}）："
                       + "；".join(h["explanation_zh"] for h in hits))
    else:
        explanation = "无命中行：当前输入落在规则空洞里，没有任何一行条件成立"
    return {
        "hit_policy": table.get("hit_policy", "first"),
        "hit_rows": hit_rows,
        "results": results,
        "hits": hits,
        "explanation_zh": explanation,
        "projection_zh": projections,
        "warnings": diag["warnings"],
    }


DEMO_TABLE = {
    "id": "delay_escalation_table",
    "prose_zh": "供应商交付延期处置分级",
    "hit_policy": "first",
    "condition_columns": [
        {"alias": "order.delay_days", "label_zh": "采购订单.延期天数"},
        {"alias": "supplier.tier", "label_zh": "供应商.等级"},
    ],
    "action_columns": [{"name": "action", "label_zh": "处置动作"}],
    "rows": [
        {"id": "r1", "prose_zh": "A 级供应商延期超 3 天须升级",
         "conditions": ["> 3", "== 'A'"], "actions": ["escalate"]},
        {"id": "r2", "prose_zh": "延期超 7 天复核改期",
         "conditions": ["> 7", ""], "actions": ["reschedule_review"]},
        {"id": "r3", "prose_zh": "其余观察",
         "conditions": ["", ""], "actions": ["watch"]},
    ],
}

DEMO_CONTEXT = {"order": {"delay_days": 5}, "supplier": {"tier": "A"}}


def main():
    """演示入口：python3 -m ontology_os.decision_tables"""
    print(json.dumps(evaluate_table(DEMO_TABLE, DEMO_CONTEXT),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""规则三联体的表达式求值与校验。

业务逻辑线（读代码顺序）：
  语文原文 prose_zh（人读） -> 表达式 expression（机执行） -> 字段绑定 bindings
  （表达式里的别名对应哪个对象.属性、哪张物理表.列）。
本模块只负责中间那段：把表达式在给定上下文里求值，并对残缺表达式给出诊断。

引擎选择（zen 适配点）：
  1. 若环境装了 zen-engine（GoRules ZEN，MIT，`pip install zen-engine==2.1.8`），
     直接用 zen.evaluate_expression / zen.validate_expression —— 这是架构设计 §6
     的目标引擎，强类型、带编译诊断。
  2. 否则用下面的受限安全求值器：用 ast 解析后只允许白名单节点
     （比较、and/or/not、加减乘除、属性链、常量），绝不 eval 任意代码、
     不允许函数调用/下标/下划线属性。样例规则只用这个子集，两引擎结果一致
     （tests 里对三联体自带 tests 逐条断言）。
"""

import ast
import re

try:  # zen 是可选依赖：装了就用，没装零依赖也能跑
    import zen as _zen
except ImportError:  # pragma: no cover - 取决于环境
    _zen = None

ENGINE = "zen-engine" if _zen is not None else "builtin-restricted"


class ExpressionError(ValueError):
    """表达式语法/求值错误，携带可给人看的诊断。"""

    def __init__(self, message, expression=None):
        super().__init__(message)
        self.expression = expression


def validate(expression):
    """校验表达式，返回诊断 dict：{ok: bool, engine, errors: [str]}。不抛异常。"""
    if not isinstance(expression, str) or not expression.strip():
        return {"ok": False, "engine": ENGINE, "errors": ["表达式为空"]}
    if _zen is not None:
        diag = _zen.validate_expression(expression)
        if diag is None:
            return {"ok": True, "engine": ENGINE, "errors": []}
        return {"ok": False, "engine": ENGINE,
                "errors": [f"{diag.get('type', 'error')}: {diag.get('source', diag)}"]}
    try:
        _parse(expression)
    except ExpressionError as exc:
        return {"ok": False, "engine": ENGINE, "errors": [str(exc)]}
    return {"ok": True, "engine": ENGINE, "errors": []}


def evaluate(expression, context):
    """在 context（如 {"order": {...}, "supplier": {...}}）中求值，返回 bool/值。

    残缺表达式或引用了上下文里没有的字段时抛 ExpressionError（带诊断），
    调用方据此拒绝动作并把原因回给用户，而不是默默当 False。
    """
    diag = validate(expression)
    if not diag["ok"]:
        raise ExpressionError("表达式不合法：" + "；".join(diag["errors"]), expression)
    if _zen is not None:
        try:
            return _zen.evaluate_expression(expression, context)
        except RuntimeError as exc:  # zen 把诊断塞在异常消息里
            raise ExpressionError(f"zen 求值失败：{exc}", expression) from exc
    return _eval_node(_parse(expression).body, context, expression)


# ---------------------------------------------------------------- 受限求值器
_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_CMP = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)


def _parse(expression):
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        col = exc.offset or len(expression)
        raise ExpressionError(
            f"语法错误（第 {col} 列附近）：{exc.msg}；表达式：{expression!r}",
            expression) from exc
    _check(tree.body, expression)
    return tree


def _check(node, expression):
    """白名单检查：任何不在名单里的节点（调用、下标、推导式…）一律拒绝。"""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        for v in node.values:
            _check(v, expression)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
        _check(node.operand, expression)
    elif isinstance(node, ast.Compare) and all(isinstance(o, _ALLOWED_CMP) for o in node.ops):
        _check(node.left, expression)
        for c in node.comparators:
            _check(c, expression)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, _ALLOWED_BINOPS):
        _check(node.left, expression)
        _check(node.right, expression)
    elif isinstance(node, ast.Attribute):
        if node.attr.startswith("_"):
            raise ExpressionError(f"不允许访问属性 {node.attr!r}", expression)
        _check(node.value, expression)
    elif isinstance(node, ast.Name):
        if node.id.startswith("_"):
            raise ExpressionError(f"不允许使用名称 {node.id!r}", expression)
    elif isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str, bool)):
        pass
    else:
        raise ExpressionError(
            f"不支持的表达式成分：{type(node).__name__}"
            "（只允许比较、and/or/not、四则运算、字段引用与常量）", expression)


def _eval_node(node, context, expression):
    if isinstance(node, ast.BoolOp):
        values = [_eval_node(v, context, expression) for v in node.values]
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.UnaryOp):
        val = _eval_node(node.operand, context, expression)
        return (not val) if isinstance(node.op, ast.Not) else -val
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, context, expression)
        right = _eval_node(node.right, context, expression)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        return left / right
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, context, expression)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval_node(comp, context, expression)
            # 注意不能用 dict 字面量分发：会把所有比较都先算一遍（如 int 的 in 直接报错）
            if isinstance(op, ast.Eq):
                ok = left == right
            elif isinstance(op, ast.NotEq):
                ok = left != right
            elif isinstance(op, ast.Lt):
                ok = left < right
            elif isinstance(op, ast.LtE):
                ok = left <= right
            elif isinstance(op, ast.Gt):
                ok = left > right
            elif isinstance(op, ast.GtE):
                ok = left >= right
            elif isinstance(op, ast.In):
                ok = left in right
            else:  # NotIn
                ok = left not in right
            if not ok:
                return False
            left = right
        return True
    if isinstance(node, ast.Attribute):
        base = _eval_node(node.value, context, expression)
        if not isinstance(base, dict) or node.attr not in base:
            raise ExpressionError(f"上下文字段不存在：{node.attr}", expression)
        return base[node.attr]
    if isinstance(node, ast.Name):
        if node.id not in context:
            raise ExpressionError(f"上下文缺少对象：{node.id}", expression)
        return context[node.id]
    if isinstance(node, ast.Constant):
        return node.value
    raise ExpressionError(f"不支持的表达式成分：{type(node).__name__}", expression)


def chinese_projection(rule):
    """中文投影：把表达式里的别名换成绑定中文标签、运算符换成中文符号。

    确定性拼句、不经 LLM —— 审核者读到的就是执行的（架构设计 §6）。
    例：order.delay_days > 3 and supplier.tier == 'A'
        -> 采购订单.延期天数 > 3 且 供应商.等级 = 'A'
    """
    text = rule["expression"]
    for b in sorted(rule.get("bindings", []), key=lambda x: -len(x["alias"])):
        text = text.replace(b["alias"], b["label_zh"])
    for src, dst in [("<=", "≤"), (">=", "≥"), ("!=", "≠"), ("==", "="),
                     (" and ", " 且 "), (" or ", " 或 "), ("not ", "非 ")]:
        text = text.replace(src, dst)
    return text


_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _numbers_in(text):
    """抽文本里的数字（阿拉伯 + 简单中文数字），归一为 int/float 集合。"""
    nums = set()
    for raw in re.findall(r"\d+(?:\.\d+)?", text or ""):
        value = float(raw)
        nums.add(int(value) if value.is_integer() else value)
    for ch in (text or ""):
        if ch in _CN_NUM:
            nums.add(_CN_NUM[ch])
    return nums


def prose_projection_check(rule):
    """语文原文与中文投影的数字一致性检查（Miller P0）。

    规则收紧（如延期 >3 改 >2）后若语文原文没同步，原文里的 3 在投影里
    找不到 -> mismatch，界面醒目提示语文原文可能过期。只查「原文数字
    不在投影中」一个方向：投影可含原文未提的下限（如 >= 0），不误报。
    """
    projection = chinese_projection(rule) if rule.get("expression") else ""
    prose_nums = _numbers_in(rule.get("prose_zh", ""))
    proj_nums = _numbers_in(projection)
    missing = sorted(prose_nums - proj_nums)
    return {
        "mismatch": bool(missing),
        "prose_numbers": sorted(prose_nums),
        "projection_numbers": sorted(proj_nums),
        "missing_in_projection": missing,
        "message": (
            f"⚠ 语文原文与中文投影数字不一致：原文含 {missing}，"
            f"投影为「{projection}」。语文原文可能已过期，"
            "请同步修改语文原文（或确认表达式写对了）后再发布。"
            if missing else ""),
    }

"""发布前定义校验（P0-3）：结构模式 + 语义对齐 + 规则样例门禁。

草稿期允许暂时不一致，发布这一关把住坏定义：
  - 结构：字段类型/必填/枚举，形状错误给清单而不是运行时 500；
  - 语义：链接两端与连接键可解析、绑定与表达式标识符对齐、
    绑定对象/属性存在、属性 id 唯一且主键在属性内、backing 合法、
    动作参数与提交条件引用合法、api 名不冲突；
  - 样例：规则自带真/假样例逐条求值，期望不符拒绝发布。
动作参数推导字段（如 reschedule_days，binding.property 标注「推导」
或 binding.derived=true）不要求是对象属性。
返回错误清单，空 = 可发布。
"""

import ast

from . import derived as derived_props, function_runtime, rules as rule_engine

PROP_TYPES = {"string", "integer", "number", "boolean", "date",
              "datetime", "enum"}
PARAM_TYPES = {"string", "integer", "number", "boolean", "date"}
CARDINALITIES = {"one_to_one", "one_to_many", "many_to_one", "many_to_many"}
CONFLICT_POLICIES = {"most_recent_wins", "user_edits_win",
                     "source_of_truth_wins"}
RULE_KINDS = {"validation", "decision", "derivation", "assertion"}
BACKING_KINDS = {"foreign_key", "join_table"}


def _is_str(value):
    return isinstance(value, str) and bool(value.strip())


def _dup_ids(items, label, errors):
    ids = [i.get("id") if isinstance(i, dict) else None for i in items]
    for dup in sorted({i for i in ids if i and ids.count(i) > 1}):
        errors.append(f"{label} id 重复：{dup}")
    if any(not _is_str(i) for i in ids):
        errors.append(f"存在缺少 id 的{label}")
    return {i for i in ids if _is_str(i)}


def _expression_paths(expression):
    """表达式里引用的字段路径集合，如 {order.delay_days, supplier.tier}。"""
    paths = set()

    def chain(node):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        return None

    tree = ast.parse(expression, mode="eval")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            path = chain(node)
            if path:
                paths.add(path)
        elif isinstance(node, ast.Name):
            paths.add(node.id)
    # 只保留最长路径（order.delay_days 覆盖 order）
    return {p for p in paths
            if not any(q != p and q.startswith(p + ".") for q in paths)}


def _validate_object_types(ontology, errors):
    ots = ontology.get("object_types")
    if not isinstance(ots, list):
        errors.append("ontology.object_types 必须是数组")
        return {}
    type_ids = _dup_ids(ots, "对象类型", errors)
    by_id = {}
    for ot in ots:
        if not isinstance(ot, dict) or not _is_str(ot.get("id")):
            continue
        by_id[ot["id"]] = ot
        label = f"对象类型 {ot['id']}"
        if not _is_str(ot.get("display_name")):
            errors.append(f"{label} 缺 display_name")
        props = ot.get("properties")
        if not isinstance(props, list):
            errors.append(f"{label} properties 必须是数组")
            props = []
        prop_ids = _dup_ids(props, f"{label} 属性", errors)
        backing = ot.get("backing") or {}
        if not isinstance(backing, dict):
            errors.append(f"{label} backing 必须是对象")
            backing = {}
        tables = backing.get("tables") or []
        if not isinstance(tables, list) or \
                not all(_is_str(t) for t in tables):
            errors.append(f"{label} backing.tables 必须是字符串数组")
            tables = []
        if backing.get("conflict_policy") not in CONFLICT_POLICIES | {None}:
            errors.append(f"{label} conflict_policy 不合法："
                          f"{backing.get('conflict_policy')}")
        for join in backing.get("joins") or []:
            if not isinstance(join, dict) or not _is_str(join.get("on")):
                errors.append(f"{label} backing.joins 每项须含 on")
                continue
            for side in ("left", "right"):
                if join.get(side) and tables and join[side] not in tables:
                    errors.append(f"{label} join 的 {side} 表不在 "
                                  f"backing.tables：{join[side]}")
        for prop in props:
            if not isinstance(prop, dict) or not _is_str(prop.get("id")):
                continue
            plabel = f"{label} 属性 {prop['id']}"
            if prop.get("type") not in PROP_TYPES:
                errors.append(f"{plabel} type 不合法：{prop.get('type')}")
            source = prop.get("source")
            if source is not None:
                if not isinstance(source, dict) or \
                        not _is_str(source.get("column")):
                    errors.append(f"{plabel} source 须含 column")
                elif source.get("table") and tables and \
                        source["table"] not in tables:
                    errors.append(f"{plabel} source.table 不在 "
                                  f"backing.tables：{source['table']}")
        pk = ot.get("primary_key")
        if not _is_str(pk):
            errors.append(f"{label} 缺 primary_key")
        elif prop_ids and pk not in prop_ids:
            errors.append(f"{label} primary_key 不在属性内：{pk}")
        title = ot.get("title_key")
        if title and prop_ids and title not in prop_ids:
            errors.append(f"{label} title_key 不在属性内：{title}")
        machine = ot.get("state_machine")
        if machine is not None:
            transitions = machine.get("transitions") if \
                isinstance(machine, dict) else None
            if not isinstance(transitions, dict) or not transitions or \
                    not all(isinstance(v, list) for v in
                            transitions.values()):
                errors.append(f"{label} state_machine.transitions 须为"
                              "非空对象（状态 -> 可转状态数组）")
            elif machine.get("property", "status") not in prop_ids:
                errors.append(f"{label} state_machine.property 不在属性内："
                              f"{machine.get('property')}")
    return by_id


def _validate_links(ontology, by_id, errors):
    links = ontology.get("link_types")
    if not isinstance(links, list):
        errors.append("ontology.link_types 必须是数组")
        return
    _dup_ids(links, "链接类型", errors)
    api_seen = {}
    for link in links:
        if not isinstance(link, dict) or not _is_str(link.get("id")):
            continue
        label = f"链接 {link['id']}"
        if link.get("cardinality") not in CARDINALITIES:
            errors.append(f"{label} cardinality 不合法："
                          f"{link.get('cardinality')}")
        sides = {}
        for side in ("from", "to"):
            spec = link.get(side)
            if not isinstance(spec, dict) or not _is_str(spec.get("type")):
                errors.append(f"{label} {side}.type 不能为空")
                continue
            sides[side] = spec
            if spec["type"] not in by_id:
                errors.append(f"{label} 的 {side} 端引用了不存在的"
                              f"对象类型：{spec['type']}")
            api = spec.get("api")
            if not _is_str(api):
                errors.append(f"{label} {side}.api 不能为空")
            else:
                key = (spec["type"], api)
                if key in api_seen and api_seen[key] != link["id"]:
                    errors.append(f"对象类型 {spec['type']} 的 api 名冲突："
                                  f"{api}（{api_seen[key]} 与 {link['id']}）")
                api_seen[key] = link["id"]
        backing = link.get("backing") or {}
        if not isinstance(backing, dict):
            errors.append(f"{label} backing 必须是对象")
            continue
        kind = backing.get("kind", "foreign_key")
        if kind not in BACKING_KINDS:
            errors.append(f"{label} backing.kind 不合法：{kind}")
            continue
        if kind == "join_table":
            for field in ("table", "from_column", "to_column"):
                if not _is_str(backing.get(field)):
                    errors.append(f"{label} 中间表链接缺 {field}")
            continue
        if backing.get("from_property") or backing.get("to_property"):
            if not (backing.get("from_property")
                    and backing.get("to_property")):
                errors.append(f"{label} 连接键须成对声明 "
                              "backing.from_property 与 to_property")
                continue
            for side, field in (("from", "from_property"),
                                ("to", "to_property")):
                spec = sides.get(side)
                if not spec or spec["type"] not in by_id:
                    continue
                props = {q.get("id") for q in
                         by_id[spec["type"]].get("properties") or []
                         if isinstance(q, dict)}
                if backing[field] not in props:
                    errors.append(f"{label} 连接键 {field}="
                                  f"{backing[field]} 不是对象类型 "
                                  f"{spec['type']} 的属性")
            continue  # 显式连接键，遍历可解析
        if len(sides) < 2:
            continue
        from_type, to_type = sides["from"]["type"], sides["to"]["type"]
        if from_type not in by_id or to_type not in by_id:
            continue
        from_pk = by_id[from_type].get("primary_key")
        to_pk = by_id[to_type].get("primary_key")
        from_props = {p.get("id") for p in
                      by_id[from_type].get("properties") or []
                      if isinstance(p, dict)}
        to_props = {p.get("id") for p in
                    by_id[to_type].get("properties") or []
                    if isinstance(p, dict)}
        from_has, to_has = to_pk in from_props, from_pk in to_props
        if from_type == to_type:
            errors.append(f"{label} 是自链接，须显式声明 "
                          "backing.from_property/to_property")
        elif from_has and to_has:
            errors.append(f"{label} 两侧都带对方主键同名属性，连接键歧义，"
                          "须显式声明 backing.from_property/to_property")
        elif not from_has and not to_has:
            errors.append(f"{label} 两侧都没有对方主键同名属性，"
                          "无法推导连接键，须显式声明 "
                          "backing.from_property/to_property")


def validate_link_type(link, object_types, existing_links=()):
    """单条链接校验（草稿保存时提前拦截，口径与发布一致）。

    返回只与该链接相关的错误清单，空 = 可保存。"""
    by_id = {o["id"]: o for o in object_types or []
             if isinstance(o, dict) and _is_str(o.get("id"))}
    ontology = {"link_types": list(existing_links or []) + [link]}
    errors = []
    _validate_links(ontology, by_id, errors)
    link_id = link.get("id") if isinstance(link, dict) else None
    return [e for e in errors
            if link_id and (f"链接 {link_id}" in e or f"与 {link_id}）" in e)]


def _validate_actions(ontology, by_id, rule_ids, errors,
                      function_ids=()):
    actions = ontology.get("action_types")
    if not isinstance(actions, list):
        errors.append("ontology.action_types 必须是数组")
        return
    _dup_ids(actions, "动作类型", errors)
    for action in actions:
        if not isinstance(action, dict) or not _is_str(action.get("id")):
            continue
        label = f"动作 {action['id']}"
        if action.get("target_type") not in by_id:
            errors.append(f"{label} 的目标类型不存在："
                          f"{action.get('target_type')}")
        params = action.get("parameters") or []
        if not isinstance(params, list):
            errors.append(f"{label} parameters 必须是数组")
            params = []
        _dup_ids(params, f"{label} 参数", errors)
        for param in params:
            if isinstance(param, dict) and \
                    param.get("type") not in PARAM_TYPES:
                errors.append(f"{label} 参数 {param.get('id')} type "
                              f"不合法：{param.get('type')}")
        criteria = action.get("submission_criteria") or []
        if not isinstance(criteria, list):
            errors.append(f"{label} submission_criteria 必须是数组")
            continue
        for item in criteria:
            ref = str(item)
            ref_id = ref[len("rule:"):] if ref.startswith("rule:") else ref
            if ref_id not in rule_ids:
                errors.append(f"{label} 的提交条件引用了不存在的规则：{item}")
        function_ref = action.get("function_ref")
        if function_ref is not None:
            if function_ref not in set(function_ids):
                errors.append(f"{label} 的 function_ref 未声明："
                              f"{function_ref}")
            if action.get("edit_ops"):
                errors.append(f"{label} function_ref 与 edit_ops "
                              "只能二选一（第一版不叠加）")
        cumulative = action.get("cumulative_limit")
        if cumulative is not None:
            if not isinstance(cumulative, dict) or \
                    not isinstance(cumulative.get("max_days"), (int, float)):
                errors.append(f"{label} cumulative_limit 须含数字 max_days")


def _validate_rules(rules, by_id, errors):
    if not isinstance(rules, list):
        errors.append("rules 必须是数组")
        return set()
    rule_ids = _dup_ids(rules, "规则", errors)
    for rule in rules:
        if not isinstance(rule, dict) or not _is_str(rule.get("id")):
            continue
        label = f"规则 {rule['id']}"
        if rule.get("kind", "validation") not in RULE_KINDS:
            errors.append(f"{label} kind 不合法：{rule.get('kind')}")
        for field in ("display_name", "prose_zh", "expression"):
            if not _is_str(rule.get(field)):
                errors.append(f"{label} 缺 {field}")
        expression = rule.get("expression") or ""
        diag = rule_engine.validate(expression)
        if not diag["ok"]:
            errors.append(f"{label} 表达式不合法："
                          + "；".join(diag["errors"]))
            continue
        bindings = rule.get("bindings") or []
        if not isinstance(bindings, list):
            errors.append(f"{label} bindings 必须是数组")
            bindings = []
        aliases = []
        for binding in bindings:
            if not isinstance(binding, dict) or \
                    not _is_str(binding.get("alias")):
                errors.append(f"{label} 存在缺 alias 的绑定")
                continue
            aliases.append(binding["alias"])
            if not _is_str(binding.get("label_zh")):
                errors.append(f"{label} 绑定 {binding['alias']} 缺 label_zh")
            ot_id = binding.get("object_type")
            if ot_id not in by_id:
                errors.append(f"{label} 绑定 {binding['alias']} 的对象类型"
                              f"不存在：{ot_id}")
                continue
            prop = binding.get("property") or ""
            prop_ids = {p.get("id") for p in
                        by_id[ot_id].get("properties") or []
                        if isinstance(p, dict)}
            derived = binding.get("derived") or "推导" in str(prop)
            if not derived and prop not in prop_ids:
                errors.append(f"{label} 绑定 {binding['alias']} 的属性"
                              f"不存在于 {ot_id}：{prop}")
        if len(aliases) != len(set(aliases)):
            errors.append(f"{label} 绑定 alias 重复")
        try:
            paths = _expression_paths(expression)
        except SyntaxError:
            paths = set()
        for path in sorted(paths):
            if not any(path == a or path.startswith(a + ".") or
                       a.startswith(path + ".") for a in aliases):
                errors.append(f"{label} 表达式引用了未绑定的字段：{path}")
        for alias in aliases:
            if not any(alias == p or alias.startswith(p + ".") or
                       p.startswith(alias + ".") for p in paths):
                errors.append(f"{label} 绑定未被表达式使用：{alias}")
        tests = rule.get("tests") or []
        if not isinstance(tests, list):
            errors.append(f"{label} tests 必须是数组")
            continue
        expects = {c.get("expect") for c in tests if isinstance(c, dict)}
        if expects != {True, False}:
            errors.append(
                f"{label} 自带样例须至少保留真、假各一条（当前期望集 "
                f"{sorted(str(e) for e in expects) or '空'}）；删空或只剩单侧"
                "会绕过发布门禁，请在规则编辑器「自带样例」补齐后重新发布")
        for i, case in enumerate(tests):
            if not isinstance(case, dict) or \
                    not isinstance(case.get("input"), dict) or \
                    not isinstance(case.get("expect"), bool):
                errors.append(f"{label} 自带样例 #{i + 1} 形状不合法"
                              "（须含 input 对象与 expect 布尔）")
                continue
            try:
                got = bool(rule_engine.evaluate(expression, case["input"]))
            except Exception as exc:  # 样例求值失败即定义坏，清单式报告
                errors.append(f"{label} 自带样例 #{i + 1} 求值失败：{exc}")
                continue
            if got != case["expect"]:
                errors.append(
                    f"{label} 自带样例 #{i + 1} 期望 {case['expect']}，实际 {got}"
                    "；表达式改动后请同步样例：在规则编辑器「自带样例」里"
                    "改输入/期望，或点「按当前表达式同步期望」后保存草稿再发布")
    return rule_ids


def _validate_derived_properties(ontology, by_id, errors):
    """派生属性声明校验：引用存在、function_ref 已注册、参数合法、
    inputs 的匹配字段两端都是真实属性。缺键 = 旧定义兼容默认，不报错；
    显式空数组 = 无派生属性。"""
    declared = ontology.get("derived_properties")
    if declared is None:
        return
    if not isinstance(declared, list):
        errors.append("ontology.derived_properties 必须是数组")
        return
    _dup_ids(declared, "派生属性", errors)
    for item in declared:
        if not isinstance(item, dict) or not _is_str(item.get("id")):
            continue
        label = f"派生属性 {item['id']}"
        if not _is_str(item.get("display_name")):
            errors.append(f"{label} 缺 display_name")
        target_type = item.get("object_type")
        if target_type not in by_id:
            errors.append(f"{label} 的 object_type 不存在：{target_type}")
            continue
        if item.get("type", "number") not in PROP_TYPES:
            errors.append(f"{label} type 不合法：{item.get('type')}")
        target_props = {q.get("id") for q in
                        by_id[target_type].get("properties") or []
                        if isinstance(q, dict)}
        if item["id"] in target_props:
            errors.append(f"{label} 与 {target_type} 的普通属性同名，"
                          "派生属性 id 不能占用属性 id")
        for err in derived_props.parameter_errors(
                item.get("function_ref"), item.get("parameters")):
            errors.append(f"{label} {err}")
        inputs = item.get("inputs") or []
        if not isinstance(inputs, list):
            errors.append(f"{label} inputs 必须是数组")
            continue
        aliases = []
        for spec in inputs:
            if not isinstance(spec, dict) or not _is_str(spec.get("alias")):
                errors.append(f"{label} inputs 每项须含 alias")
                continue
            aliases.append(spec["alias"])
            ilabel = f"{label} 输入 {spec['alias']}"
            if spec.get("cardinality", "many") not in ("one", "many"):
                errors.append(f"{ilabel} cardinality 只能是 one/many："
                              f"{spec.get('cardinality')}")
            input_type = spec.get("object_type")
            if input_type not in by_id:
                errors.append(f"{ilabel} 的 object_type 不存在：{input_type}")
                continue
            input_props = {q.get("id") for q in
                           by_id[input_type].get("properties") or []
                           if isinstance(q, dict)}
            match = spec.get("match")
            if not isinstance(match, dict) or not match:
                errors.append(f"{ilabel} match 须为非空对象"
                              "（{目标字段: 关联字段}）")
                continue
            for target_field, input_field in match.items():
                if target_field not in target_props:
                    errors.append(f"{ilabel} match 目标字段不是 "
                                  f"{target_type} 的属性：{target_field}")
                if input_field not in input_props:
                    errors.append(f"{ilabel} match 关联字段不是 "
                                  f"{input_type} 的属性：{input_field}")
        if len(aliases) != len(set(aliases)):
            errors.append(f"{label} inputs alias 重复")


def _validate_functions(ontology, by_id, errors):
    """沙箱函数声明校验：源码扫描、inputs/edit_targets 引用、limits。

    缺键 = 无沙箱函数（旧定义兼容）；显式空数组同义。返回函数 id 集。
    """
    declared = ontology.get("functions")
    if declared is None:
        return set()
    if not isinstance(declared, list):
        errors.append("ontology.functions 必须是数组")
        return set()
    _dup_ids(declared, "函数", errors)
    function_ids = set()
    for item in declared:
        if not isinstance(item, dict) or not _is_str(item.get("id")):
            continue
        function_ids.add(item["id"])
        label = f"函数 {item['id']}"
        if not _is_str(item.get("display_name")):
            errors.append(f"{label} 缺 display_name")
        if item.get("runtime", "python-subprocess") != "python-subprocess":
            errors.append(f"{label} runtime 只支持 python-subprocess："
                          f"{item.get('runtime')}")
        for err in function_runtime.validate_source(
                item.get("source"), item.get("entrypoint") or "main"):
            errors.append(f"{label} {err}")
        try:
            function_runtime.normalize_limits(item.get("limits"))
        except function_runtime.FunctionError as exc:
            errors.append(f"{label} {exc}")
        target_type = item.get("target_type")
        target_props = set()
        if target_type is not None:
            if target_type not in by_id:
                errors.append(f"{label} 的 target_type 不存在：{target_type}")
            else:
                target_props = {q.get("id") for q in
                                by_id[target_type].get("properties") or []
                                if isinstance(q, dict)}
        inputs = item.get("inputs") or []
        if not isinstance(inputs, list):
            errors.append(f"{label} inputs 必须是数组")
            inputs = []
        aliases = []
        for spec in inputs:
            if not isinstance(spec, dict) or not _is_str(spec.get("alias")):
                errors.append(f"{label} inputs 每项须含 alias")
                continue
            aliases.append(spec["alias"])
            ilabel = f"{label} 输入 {spec['alias']}"
            if spec.get("cardinality", "many") not in ("one", "many"):
                errors.append(f"{ilabel} cardinality 只能是 one/many")
            input_type = spec.get("object_type")
            if input_type not in by_id:
                errors.append(f"{ilabel} 的 object_type 不存在：{input_type}")
                continue
            input_props = {q.get("id") for q in
                           by_id[input_type].get("properties") or []
                           if isinstance(q, dict)}
            match = spec.get("match")
            if not isinstance(match, dict) or not match:
                errors.append(f"{ilabel} match 须为非空对象")
                continue
            for target_field, input_field in match.items():
                if target_props and target_field not in target_props:
                    errors.append(f"{ilabel} match 目标字段不是 "
                                  f"{target_type} 的属性：{target_field}")
                if input_field not in input_props:
                    errors.append(f"{ilabel} match 关联字段不是 "
                                  f"{input_type} 的属性：{input_field}")
        if len(aliases) != len(set(aliases)):
            errors.append(f"{label} inputs alias 重复")
        edit_targets = item.get("edit_targets")
        if not isinstance(edit_targets, list) or not edit_targets:
            errors.append(f"{label} edit_targets 必须是非空数组"
                          "（声明可改的对象类型与属性白名单）")
            continue
        for spec in edit_targets:
            if not isinstance(spec, dict):
                errors.append(f"{label} edit_targets 每项须为对象")
                continue
            edit_type = spec.get("object_type")
            if edit_type not in by_id:
                errors.append(f"{label} edit_targets 类型不存在：{edit_type}")
                continue
            if by_id[edit_type].get("readonly"):
                errors.append(f"{label} edit_targets 指向只读类型 "
                              f"{edit_type}，拒绝")
            props = {q.get("id") for q in
                     by_id[edit_type].get("properties") or []
                     if isinstance(q, dict)}
            declared_props = spec.get("properties")
            if not isinstance(declared_props, list) or not declared_props:
                errors.append(f"{label} edit_targets[{edit_type}] "
                              "properties 必须是非空数组")
                continue
            for prop in declared_props:
                if prop not in props:
                    errors.append(f"{label} edit_targets[{edit_type}] "
                                  f"属性不存在：{prop}")
                if prop == by_id[edit_type].get("primary_key"):
                    errors.append(f"{label} edit_targets[{edit_type}] "
                                  "不能包含主键")
    return function_ids


def validate_definitions(ontology, rules):
    """发布前校验，返回错误清单（空 = 可发布）。"""
    errors = []
    if not isinstance(ontology, dict):
        return ["ontology 必须是对象"]
    by_id = _validate_object_types(ontology, errors)
    _validate_links(ontology, by_id, errors)
    _validate_derived_properties(ontology, by_id, errors)
    function_ids = _validate_functions(ontology, by_id, errors)
    rule_ids = _validate_rules(rules, by_id, errors)
    _validate_actions(ontology, by_id, rule_ids, errors,
                      function_ids=function_ids)
    return errors

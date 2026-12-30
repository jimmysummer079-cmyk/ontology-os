"""运行态存储与动作引擎（MVP：SQLite 持久化 + 定义草稿/发布/回滚）。

一条业务线从头到尾（对照 examples/supply-chain/ 三个 JSON 读）：
  seed.json 种子数据（虚构的供应商/物料/采购订单…）
    -> ontology.json 本体定义（对象/属性/链接 + 对象↔表/字段映射）
    -> rules.json 规则三联体（语文原文 + 表达式 + 字段绑定）
    -> 本模块动作引擎：按已发布动作定义执行（target_type 找目标、
       submission_criteria 逐条真查、edit_ops 声明式编辑，见 apply_action）
    -> edits + 审计：动作改了什么落 edits 表，每次动作（成功或拒绝）
       都写 audit 表，谁/何时/改了什么/依据哪条规则

定义生命周期（架构设计 §4.3 发布生效）：
  配置编辑只改草稿（meta 表），运行时（ontology/rules/workbench/actions）
  只用已发布版；publish 校验通过后草稿快照为不可变新版本、指针切换；
  rollback 只切指针回历史版本，数据 edits/审计不回滚。
  首次启动用 examples 种子初始化发布版 v1；重启后对象状态与审计保留。

后端保持 Python 标准库零必填依赖（sqlite3/http.server，不引入 FastAPI）：
这是对架构选型的有意偏离——克隆一条命令启动优先，zen-engine 仍可选。
"""

import contextlib
import copy
import csv
import difflib
import hashlib
import io
import json
import os
import threading
from datetime import date
from pathlib import Path

from . import ask as ask_engine, csv_import, derived as derived_props, function_runtime, object_sets, rules as rule_engine, traversal
from .db import Database, now_iso
from .validation import validate_definitions, validate_link_type

EXAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "supply-chain"


class ActionRejected(Exception):
    """动作被规则/参数拒绝（HTTP 422）；payload 直接回给前端说明原因。"""

    def __init__(self, message, detail=None):
        super().__init__(message)
        self.detail = detail or {}


class NotFoundError(Exception):
    """引用的定义不存在（HTTP 404）。"""


class ValidationError(Exception):
    """定义校验失败（HTTP 422），errors 是给人看的错误清单。"""

    def __init__(self, message, errors=None):
        super().__init__(message)
        self.errors = errors or [message]


def _load(name):
    with open(EXAMPLE_DIR / name, encoding="utf-8") as fh:
        return json.load(fh)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Store:
    """Store() 无参 = 内存库（测试/演示，不污染仓库）；
    Store(path) = 文件库持久化（serve 时用，见 __main__ --db）。"""

    def __init__(self, db_path=None):
        self._lock = threading.RLock()  # ThreadingHTTPServer 下保护全部读写
        # 演示场景日期：种子数据的时间点（非实时），界面明示，免得看的人
        # 拿今天的日期去对样例里的承诺交期/延期天数。
        self.scenario_date = _load("seed.json").get("scenario_date")
        self.db = Database(db_path)
        self.db_path = self.db.path
        self.db_kind = self.db.kind
        if not self.db.is_initialized():
            self.db.seed(_load("ontology.json"), _load("rules.json")["rules"],
                         _load("seed.json"))
        self._reload()

    def close(self):
        with self._lock:
            self.db.close()

    def _reload(self):
        """从 DB 重读发布版定义/草稿/对象/审计到内存缓存（写操作同步落库）。"""
        self.ontology, self.rules = self.db.load_published()
        self._draft_ontology, self._draft_rules = self.db.load_draft()
        self.objects = self.db.load_objects()
        for ot in self.ontology["object_types"]:
            self.objects.setdefault(ot["id"], [])
        self.allocations = self.db.load_allocations()
        self.audit = self.db.load_audit()
        self.edits = self.db.load_edits()

    @property
    def published_version_id(self):
        return self.db.published_version_id()

    def reset(self):
        """全重置（演示可重复）：定义回 v1 样例、清历史版本，
        对象/allocations/审计/edits 回种子。"""
        with self._lock:
            self.db.reset(_load("ontology.json"),
                          _load("rules.json")["rules"], _load("seed.json"))
            self._reload()
            return {"ok": True, "published_version_id": self.published_version_id,
                    "message": "已全重置：定义回 v1 样例并清空历史版本，"
                               "对象/allocations/审计/edits 回种子数据"}

    # ---------------------------------------------------------- 定义查询（已发布版）
    def object_type(self, type_id):
        for ot in self.ontology["object_types"]:
            if ot["id"] == type_id:
                return ot
        return None

    def rule(self, rule_id):
        for r in self.rules:
            if r["id"] == rule_id:
                return r
        return None

    def graph(self):
        """配置面图谱：对象节点 + 链接边 + 映射层表节点与 join 边（已发布版）。"""
        with self._lock:
            tables, joins = {}, []
            for ot in self.ontology["object_types"]:
                backing = ot.get("backing") or {}
                for t in backing.get("tables", []):
                    tables.setdefault(t, {"id": t, "kind": "table",
                                          "object_type": ot["id"]})
                for j in backing.get("joins", []):
                    joins.append({**j, "object_type": ot["id"]})
            return {
                "object_types": copy.deepcopy(self.ontology["object_types"]),
                "link_types": copy.deepcopy(self.ontology["link_types"]),
                "action_types": copy.deepcopy(self.ontology["action_types"]),
                "derived_properties": derived_props.definitions_for(
                    self.ontology),
                "tables": sorted(tables.values(), key=lambda x: x["id"]),
                "table_joins": joins,
                "rule_engine": rule_engine.ENGINE,
                "published_version_id": self.published_version_id,
            }

    # ---------------------------------------------------------- 对象查询
    def list_objects(self, type_id, q=None):
        """对象列表；q 为模糊搜索：任一字段值包含 q（不分大小写）即命中。"""
        with self._lock:
            objs = list(self.objects.get(type_id, []))
            if q:
                needle = str(q).lower()
                objs = [o for o in objs if any(
                    needle in str(v).lower() for v in o.values() if v is not None)]
            return copy.deepcopy(objs)

    def get_object(self, type_id, pk_value):
        ot = self.object_type(type_id)
        if ot is None:
            return None
        for obj in self.objects.get(type_id, []):
            if str(obj.get(ot["primary_key"])) == str(pk_value):
                return obj
        return None

    def _find(self, type_id, field, value):
        return [o for o in self.objects.get(type_id, []) if o.get(field) == value]

    def _derived_inputs(self, definition, target):
        """按声明 inputs 解析关联对象：match 等值匹配，one 取首个。"""
        inputs = {}
        for spec in definition.get("inputs") or []:
            if not isinstance(spec, dict) or not spec.get("alias"):
                continue
            match = spec.get("match") or {}
            rows = [o for o in self.objects.get(spec.get("object_type"), [])
                    if all(o.get(input_field) == target.get(target_field)
                           for target_field, input_field in match.items())]
            if (spec.get("object_type") == "inventory"
                    and "po_no" in target):
                # 样例③多仓后收窄（声明驱动路径）：采购单派生只算
                # receiving_warehouse 收货/主仓那条库存，不跨仓汇总、
                # 不靠种子顺序，保 PO-001 齐套率 0.24/风险分基线。
                # 未声明收货仓（老数据）回退 inventory_id 最小的主
                # 记录；已声明但该仓无记录则尊重声明（空），不回退。
                if target.get("receiving_warehouse"):
                    rows = [o for o in rows if o.get("warehouse")
                            == target["receiving_warehouse"]]
                elif rows:
                    rows = sorted(rows, key=lambda o: o.get(
                        "inventory_id") or "")[:1]
            inputs[spec["alias"]] = (rows[0] if rows else None) \
                if spec.get("cardinality") == "one" else rows
        return inputs

    def _derived_for_object(self, type_id, obj):
        """按已发布 derived_properties 声明运行时求值（阶段 1）。

        返回 {派生属性id: 值, breakdown_key: 拆解}，与旧写死口径的
        delay_risk_score/risk_factors/kit_rate/kit_breakdown 兼容。
        声明非法（未注册 function_ref/参数越界）时该项报 error 明示，
        不让整个工作台/详情崩掉；发布校验本应先拦下这类声明。
        """
        result = {}
        for definition in derived_props.definitions_for(
                self.ontology, type_id):
            try:
                value, breakdown = derived_props.evaluate(
                    definition, obj, self._derived_inputs(definition, obj))
            except ValueError as exc:
                result[definition["id"]] = None
                result[f"{definition['id']}_error"] = str(exc)
                continue
            result[definition["id"]] = value
            breakdown_key = definition.get("breakdown_key")
            if breakdown_key:
                result[breakdown_key] = breakdown
        return result

    def _derived_for_po(self, po):
        return self._derived_for_object("purchase_order", po)

    def _join_tables(self):
        """中间表数据：现有 allocations 对应 erp_demand_allocation。

        泛化方向（docs/generic-link-traversal.md §3）：任意中间表以
        {表名: [行...]} 供给遍历；种子/持久化泛化前先映射这一张。
        """
        return {"erp_demand_allocation": self.allocations}

    def traverse(self, type_id, pk_value, **kwargs):
        """通用链接遍历入口（阶段 1）：按已发布定义 links 遍历关联。

        kwargs 见 traversal.traverse（depth/limit/direction/link_ids/
        row_filter/column_filter）。起点不存在抛 traversal.TraversalError。
        """
        with self._lock:
            return traversal.traverse(
                self.ontology, self.objects, self._join_tables(),
                type_id, pk_value, **kwargs)

    def object_detail(self, type_id, pk_value):
        """对象详情 + 沿链接能看到的关联对象（用户面“看关系”）。

        linked 由深度 1 通用遍历生成（键为链接 api 名）；采购订单的
        inventory 是经物料的二跳快捷关联，保留为兼容键，前端改走
        depth=2 遍历后移除（见 docs/generic-link-traversal.md §6）。
        """
        with self._lock:
            obj = self.get_object(type_id, pk_value)
            if obj is None:
                return None
            tree = self.traverse(type_id, pk_value, depth=1)
            linked = {}
            for api, group in tree["links"].items():
                linked[api] = [item["object"] for item in group["items"]
                               if not item.get("ref")]
            if type_id == "purchase_order":
                linked["inventory"] = copy.deepcopy(self._find(
                    "inventory", "material_code", obj.get("material_code")))
            detail = {"object_type": type_id, "object": copy.deepcopy(obj),
                      "linked": linked}
            derived = self._derived_for_object(type_id, obj)
            if derived:
                detail["derived"] = derived
            return detail

    def ask(self, question):
        """智能问数（用户面）：规则解析自然语言 -> 对象查询 -> 带出处回答。"""
        with self._lock:
            return ask_engine.AskEngine(
                self.ontology, self.objects,
                allocations=self.allocations).ask(question)

    def global_search(self, q, limit=50):
        """全局搜索（用户面）：跨全部对象类型按任一标量字段模糊匹配。

        结果按类型分组，组内排序：主键/标题精确命中 > 前缀命中 >
        包含命中；matched_fields 说明命中在哪个字段，界面据此展示
        命中原因，点击跳对象浏览器详情。limit 为总条数上限（1~200）。
        """
        with self._lock:
            needle = str(q or "").strip().lower()
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                limit = 50
            limit = max(1, min(limit, 200))
            if not needle:
                return {"q": q or "", "total": 0, "groups": []}
            groups, total = [], 0
            for ot in self.ontology["object_types"]:
                pk_field = ot.get("primary_key")
                title_field = ot.get("title_key") or pk_field
                prop_names = {p["id"]: p.get("display_name") or p["id"]
                              for p in ot.get("properties", [])}
                hits = []
                for obj in self.objects.get(ot["id"], []):
                    matched = [
                        {"field": k,
                         "display_name": prop_names.get(k, k),
                         "value": v}
                        for k, v in obj.items()
                        if v is not None and not isinstance(v, (dict, list))
                        and needle in str(v).lower()]
                    if not matched:
                        continue
                    pk, title = obj.get(pk_field), obj.get(title_field)
                    rank = 2
                    for candidate in (pk, title):
                        text = str(candidate or "").lower()
                        if text == needle:
                            rank = min(rank, 0)
                        elif text.startswith(needle):
                            rank = min(rank, 1)
                    hits.append((rank, str(pk), {
                        "id": pk, "title": title if title is not None else pk,
                        "matched_fields": matched,
                        "object": copy.deepcopy(obj)}))
                if not hits:
                    continue
                hits.sort(key=lambda h: (h[0], h[1]))
                results = [h[2] for h in hits]
                total += len(results)
                groups.append({"object_type": ot["id"],
                               "display_name": ot.get("display_name") or ot["id"],
                               "count": len(results), "results": results})
            # 总量截断：按分组顺序保留，count/total 仍报真实命中数
            remaining = limit
            for group in groups:
                group["results"] = group["results"][:remaining]
                remaining -= len(group["results"])
            return {"q": q, "total": total,
                    "returned": sum(len(g["results"]) for g in groups),
                    "groups": [g for g in groups if g["results"]]}

    # ---------------------------------------------------------- 对象集（阶段 1）
    # 定义按已发布本体校验（类型/属性必须存在），保存的是定义不是命中
    # 快照：dynamic 每次求值按当前数据持续命中，static 按主键列表解析、
    # 缺失主键明示。设计与 DSL 见 docs/object-sets.md。
    MAX_BATCH_TARGETS = 100

    def _normalize_object_set(self, definition):
        try:
            return object_sets.normalize_definition(self.ontology, definition)
        except object_sets.ObjectSetError as exc:
            raise ValidationError(str(exc), exc.errors) from exc

    def list_object_sets(self):
        with self._lock:
            return self.db.list_object_sets()

    def get_object_set(self, set_id):
        with self._lock:
            return self.db.get_object_set(set_id)

    def create_object_set(self, definition, actor="demo-user"):
        with self._lock:
            normalized = self._normalize_object_set(definition)
            if self.db.get_object_set(normalized["id"]) is not None:
                raise ValidationError(
                    f"对象集 id 重复：{normalized['id']}"
                    "（改定义请用更新，不要重复创建）")
            saved = self.db.insert_object_set(normalized, actor)
            evaluation = self._evaluate_object_set(saved)
            evaluation["object_set"] = saved
            return {"ok": True, "object_set": saved,
                    "evaluation": evaluation}

    def update_object_set(self, set_id, definition):
        with self._lock:
            if self.db.get_object_set(set_id) is None:
                raise NotFoundError(f"对象集不存在：{set_id}")
            normalized = self._normalize_object_set(
                {**(definition or {}), "id": set_id})
            saved = self.db.update_object_set(normalized)
            evaluation = self._evaluate_object_set(saved)
            evaluation["object_set"] = saved
            return {"ok": True, "object_set": saved,
                    "evaluation": evaluation}

    def delete_object_set(self, set_id):
        with self._lock:
            if not self.db.delete_object_set(set_id):
                raise NotFoundError(f"对象集不存在：{set_id}")
            return {"ok": True, "deleted": set_id}

    def _evaluate_object_set(self, definition, limit=None):
        try:
            return object_sets.evaluate(
                self.ontology, self.objects, definition, limit=limit)
        except object_sets.ObjectSetError as exc:
            raise ValidationError(str(exc), exc.errors) from exc

    def preview_object_set(self, definition, limit=None):
        """不保存先求值：配置面编辑过滤时看命中，再决定存不存。"""
        with self._lock:
            return self._evaluate_object_set(
                self._normalize_object_set(definition), limit=limit)

    def evaluate_object_set(self, set_id, limit=None):
        with self._lock:
            saved = self.db.get_object_set(set_id)
            if saved is None:
                raise NotFoundError(f"对象集不存在：{set_id}")
            result = self._evaluate_object_set(saved, limit=limit)
            result["object_set"] = saved  # 带回保存元信息（作者/时间）
            return result

    def _batch_targets(self, set_id, action_id):
        """批量处置前置校验：集合与动作都存在、动作 target_type 与
        集合 object_type 一致、目标数不超上限。返回 (求值结果, 动作)。"""
        evaluation = self.evaluate_object_set(set_id)
        action = self.action_type(action_id)
        if action is None:
            raise ActionRejected(f"动作不存在：{action_id}")
        if action.get("target_type") != evaluation["object_type"]:
            raise ActionRejected(
                f"动作 {action_id} 的 target_type 是 "
                f"{action.get('target_type')}，与对象集 {set_id} 的 "
                f"object_type {evaluation['object_type']} 不一致，拒绝批量处置")
        if evaluation["count"] > self.MAX_BATCH_TARGETS:
            raise ActionRejected(
                f"对象集 {set_id} 命中 {evaluation['count']} 个对象，"
                f"超过单次批量上限 {self.MAX_BATCH_TARGETS}，"
                "请收窄过滤条件后分批处置")
        return evaluation, action

    def preview_batch_action(self, set_id, action_id, params=None,
                             actor="demo-user"):
        """批量处置预检（不改数据、不写审计）：逐目标按 apply_action
        的同一条守卫链真查——参数校验、submission_criteria 规则、
        累计上限、在副本上试算 edit_ops 后查状态机转换——报谁能
        处置、谁会被哪道守卫拒绝及原因，口径与执行逐条 outcome
        一致，不让用户执行了才知道。执行时仍逐个真查（数据可能
        在预检后变化），结果以 apply 的逐条 outcome 为准。"""
        with self._lock:
            params = params or {}
            evaluation, action = self._batch_targets(set_id, action_id)
            type_def = self.object_type(evaluation["object_type"])
            rows = []
            for target_id in evaluation["object_ids"]:
                target = self.get_object(evaluation["object_type"], target_id)
                row = {"target_id": target_id, "eligible": True,
                       "reason": "", "rule_id": None}
                try:
                    if type_def is not None and type_def.get("readonly"):
                        raise ActionRejected(
                            f"动作 {action_id} 的目标类型 "
                            f"{evaluation['object_type']}"
                            f"（{type_def.get('display_name', evaluation['object_type'])}）"
                            "是只读对象，不能执行动作，拒绝。")
                    params_ctx = self._validate_params(action, params)
                    self._derive_params_ctx(action, target, params,
                                            params_ctx)
                    self._check_submission_criteria(action, target, params_ctx)
                    self._check_cumulative_limit(
                        action, target_id, target, params, params_ctx, actor)
                    # edit_ops 只在副本上试算，状态机按试算后的状态查，
                    # 与 apply_action 的 before/after 口径完全一致
                    trial = copy.deepcopy(target)
                    if action.get("function_ref"):
                        definition = self._function_for_action(action)
                        self._run_function_edits(
                            definition, action,
                            evaluation["object_type"], trial, params_ctx,
                            actor)
                    else:
                        self._apply_edit_ops(action, trial, params_ctx)
                        self._check_state_machine(
                            type_def, evaluation["object_type"], target,
                            trial)
                except ActionRejected as exc:
                    row.update({"eligible": False, "reason": str(exc),
                                "rule_id": exc.detail.get("rule_id")})
                rows.append(row)
            for target_id in evaluation["missing_ids"]:
                rows.append({"target_id": target_id, "eligible": False,
                             "reason": "对象不存在（static 对象集主键已失效）",
                             "rule_id": None})
            return {"ok": True, "dry_run": True, "object_set_id": set_id,
                    "action": action_id, "count": evaluation["count"],
                    "eligible": sum(1 for r in rows if r["eligible"]),
                    "targets": rows}

    def apply_batch_action(self, set_id, action_id, params=None,
                           actor="demo-user", dry_run=False):
        """对对象集逐个执行动作（批量处置）：每个目标走完整单动作
        链路（规则真查、edit_ops、edits+审计、幂等），单个被拒不
        中断整批，结果逐条报 applied/rejected，部分成功明示不掩盖。
        params 带 idempotency_key 时按目标派生子键，整批可安全重试。"""
        with self._lock:
            if dry_run:
                return self.preview_batch_action(set_id, action_id, params,
                                                 actor=actor)
            params = params or {}
            evaluation, _action = self._batch_targets(set_id, action_id)
            results = []
            for target_id in evaluation["object_ids"]:
                target_params = dict(params)
                if target_params.get("idempotency_key"):
                    target_params["idempotency_key"] = (
                        f"{target_params['idempotency_key']}:{target_id}")
                try:
                    outcome = self.apply_action(
                        action_id, target_id, target_params, actor)
                    results.append({"target_id": target_id,
                                    "outcome": "applied",
                                    "message": outcome["message"],
                                    "audit_seq": outcome["audit"]["seq"]})
                except ActionRejected as exc:
                    results.append({"target_id": target_id,
                                    "outcome": "rejected",
                                    "message": str(exc),
                                    "rule_id": exc.detail.get("rule_id")})
            for target_id in evaluation["missing_ids"]:
                results.append({"target_id": target_id,
                                "outcome": "rejected",
                                "message": "对象不存在"
                                           "（static 对象集主键已失效）",
                                "rule_id": None})
            applied = sum(1 for r in results if r["outcome"] == "applied")
            return {"ok": True, "dry_run": False, "object_set_id": set_id,
                    "action": action_id, "count": evaluation["count"],
                    "applied": applied,
                    "rejected": len(results) - applied,
                    "results": results}

    # ---------------------------------------------- 规则试跑（草稿优先，标注来源）
    def rule_view(self, rule):
        view = copy.deepcopy(rule)
        view["projection_zh"] = (rule_engine.chinese_projection(rule)
                                 if rule.get("expression") else "")
        view["prose_check"] = rule_engine.prose_projection_check(rule)
        view["engine"] = rule_engine.ENGINE
        return view

    def try_rule(self, rule_id, context, draft_rule=None):
        """试跑优先跑草稿（Miller P0：试跑/投影与草稿错位）。

        draft_rule 为界面当前未保存表单；未传时用服务端已保存草稿。
        草稿与已发布版一致时标注 published；不一致标注 draft，并附
        已发布版同上下文结果对照，界面醒目提示跑的是哪一版。
        """
        with self._lock:
            published = self.rule(rule_id)
            saved_draft = next((r for r in self._draft_rules
                                if r["id"] == rule_id), None)
            candidate = draft_rule or saved_draft or published
            if candidate is None:
                raise ActionRejected(f"规则不存在：{rule_id}")
            keys = ("expression", "prose_zh", "bindings")
            is_draft = published is None or any(
                candidate.get(k) != published.get(k) for k in keys)
            result = rule_engine.evaluate(candidate["expression"], context)
            published_result = None
            if is_draft and published is not None:
                try:
                    published_result = bool(rule_engine.evaluate(
                        published["expression"], context))
                except rule_engine.ExpressionError:
                    published_result = None
            source = "draft" if is_draft else "published"
            return {"rule_id": rule_id, "expression": candidate["expression"],
                    "projection_zh": rule_engine.chinese_projection(candidate),
                    "prose_check": rule_engine.prose_projection_check(candidate),
                    "source": source,
                    "source_label": ("草稿版（未发布）" if is_draft
                                     else "已发布版"),
                    "published_result": published_result,
                    "differs_from_published": (
                        published_result is not None
                        and published_result != bool(result)),
                    "context": context, "result": bool(result),
                    "engine": rule_engine.ENGINE}

    # ---------------------------------------------------------- 工作台
    def workbench(self):
        """用户面工作台：延期订单队列 + 升级/缺料标记 + 派生函数（已发布版规则）。"""
        with self._lock:
            shortage_rule = self.rule("inventory_below_safety")
            escalation_rule = self.rule("escalation_required")
            rows = []
            for po in self.objects.get("purchase_order", []):
                if (po.get("delay_days") or 0) <= 0:
                    continue
                supplier = self._find("supplier", "supplier_code",
                                      po["supplier_code"])
                material = self._find("material", "material_code",
                                      po["material_code"])
                inv = self._find("inventory", "material_code", po["material_code"])
                # 规则被删并发布后标记降级为 False，不让工作台崩（配置可演进）
                shortage = bool(shortage_rule) and any(
                    rule_engine.evaluate(shortage_rule["expression"],
                                         {"inventory": i}) for i in inv)
                escalation = bool(escalation_rule) and bool(supplier) and bool(
                    rule_engine.evaluate(escalation_rule["expression"],
                                         {"order": po, "supplier": supplier[0]}))
                so_nos = [a["so_no"] for a in self.allocations
                          if a["po_no"] == po["po_no"]]
                rows.append({
                    "po": copy.deepcopy(po),
                    "supplier": copy.deepcopy(supplier[0]) if supplier else None,
                    "material": copy.deepcopy(material[0]) if material else None,
                    "inventory": copy.deepcopy(inv),
                    "shortage_risk": shortage,
                    "escalation_required": escalation,
                    "customer_orders": copy.deepcopy([
                        o for o in self.objects.get("customer_order", [])
                        if o["so_no"] in so_nos]),
                    "receipts": copy.deepcopy(
                        self._find("receipt", "po_no", po["po_no"])),
                    "derived": self._derived_for_po(po),
                })
            rows.sort(key=lambda r: -r["po"]["delay_days"])
            return {"delayed_orders": rows, "rule_engine": rule_engine.ENGINE,
                    "published_version_id": self.published_version_id}

    # -------------------------------------------------- 样例④ 货在哪
    _CARGO_LIFECYCLE = ["booked", "picked_up", "loaded", "land_transit",
                        "on_vessel", "arrived_port", "customs",
                        "delivering", "delivered", "settled"]

    def cargo_tracking(self, query=None):
        """用户面「货在哪」聚合（样例④种子版）：按箱单号查当前位置/
        运输方式/ETA/全生命周期时间线；外部事件命中 + ETA 预警规则
        生成待决策队列（人不决策不自动改路径）。"""
        with self._lock:
            rule = self.rule("cargo_eta_warning")
            ports = {o["port_code"]: o
                     for o in self.objects.get("port", [])}
            carriers = {o["carrier_code"]: o
                        for o in self.objects.get("carrier", [])}
            containers = {o["container_no"]: o for o in
                          self.objects.get("shipping_container", [])}
            events = self.objects.get("tracking_event", [])
            external = [e for e in self.objects.get("external_event", [])
                        if e.get("active")]
            shipments, queue = [], []
            for cargo in self.objects.get("cargo_shipment", []):
                if query and query.lower() not in \
                        cargo["shipment_no"].lower() and query.lower() \
                        not in cargo.get("container_no", "").lower():
                    continue
                timeline_events = sorted(
                    (e for e in events
                     if e.get("shipment_no") == cargo["shipment_no"]),
                    key=lambda e: e.get("occurred_at") or "")
                # 同一节点可有多条轨迹事件（如航行中多次 AIS 位置
                # 报告）：按 occurred_at 排序后后写覆盖，取最新一条，
                # 使当前节点地名与 cargo.current_location 同口径。
                by_node = {e["event_type"]: e for e in timeline_events}
                current_idx = self._CARGO_LIFECYCLE.index(
                    cargo["status"]) if cargo.get("status") in \
                    self._CARGO_LIFECYCLE else -1
                timeline = []
                for idx, node in enumerate(self._CARGO_LIFECYCLE):
                    event = by_node.get(node)
                    state = ("current" if idx == current_idx else
                             "done" if event or idx < current_idx
                             else "pending")
                    timeline.append({
                        "node": node, "state": state,
                        "location": event.get("location") if event else None,
                        "occurred_at": event.get("occurred_at")
                        if event else None,
                        "planned_at": event.get("planned_at")
                        if event else None,
                        "source": event.get("source") if event else None})
                hits = [copy.deepcopy(e) for e in external
                        if e.get("port_code") in
                        (cargo.get("destination_port"),
                         cargo.get("origin_port"))]
                warning = bool(rule) and bool(rule_engine.evaluate(
                    rule["expression"], {"cargo": cargo}))
                entry = {
                    "cargo": copy.deepcopy(cargo),
                    "container": copy.deepcopy(
                        containers.get(cargo.get("container_no"))),
                    "carrier": copy.deepcopy(
                        carriers.get(cargo.get("carrier_code"))),
                    "destination": copy.deepcopy(
                        ports.get(cargo.get("destination_port"))),
                    "timeline": timeline,
                    "external_events": hits,
                    "eta_warning": warning,
                    "warning_rule": ({"id": rule["id"],
                                      "prose_zh": rule.get("prose_zh")}
                                     if rule else None),
                }
                shipments.append(entry)
                if (warning or hits) and \
                        cargo.get("decision_status") == "pending":
                    queue.append({
                        "shipment_no": cargo["shipment_no"],
                        "status": cargo.get("status"),
                        "eta": cargo.get("eta"),
                        "eta_delay_days": cargo.get("eta_delay_days"),
                        "rule_id": rule["id"] if rule else None,
                        "rule_prose_zh": rule.get("prose_zh") if rule
                        else None,
                        "external_events": hits,
                        "suggested_decisions": ["rerouted",
                                                "customer_notified",
                                                "escalated"]})
            return {"shipments": shipments, "decision_queue": queue,
                    "published_version_id": self.published_version_id}

    # -------------------------------------------------- 样例② 设备维护
    _PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2}

    def equipment_maintenance(self, query=None):
        """用户面「设备维护」聚合（样例②种子版）：故障队列按优先级/
        要求完成日排序，每行带设备、所需备件与规则判定（备件是否
        足量、可否派工/完工）；派工/完工走动作引擎回写审计，
        备件不足由 submission_criteria 规则真查拒绝。"""
        with self._lock:
            equipment = {o["equipment_code"]: o
                         for o in self.objects.get("equipment", [])}
            spares = {o["spare_part_code"]: o
                      for o in self.objects.get("spare_part", [])}
            spare_rule = self.rule("spare_part_available_for_dispatch")
            rows = []
            for wo in self.objects.get("maintenance_work_order", []):
                eq = equipment.get(wo.get("equipment_code"))
                spare = spares.get(wo.get("spare_part_code"))
                if query:
                    haystack = " ".join(str(v) for v in (
                        wo.get("work_order_no"), wo.get("equipment_code"),
                        (eq or {}).get("name"), wo.get("fault_description"),
                        wo.get("assignee")) if v)
                    if query.lower() not in haystack.lower():
                        continue
                spare_ok = bool(spare) and bool(spare_rule) and bool(
                    rule_engine.evaluate(
                        spare_rule["expression"],
                        {"spare_part": spare, "work_order": wo}))
                rows.append({
                    "work_order": copy.deepcopy(wo),
                    "equipment": copy.deepcopy(eq),
                    "spare_part": copy.deepcopy(spare),
                    "spare_available": spare_ok,
                    "dispatchable": spare_ok and wo.get("status") in
                    ("reported", "assigned"),
                    "completable": wo.get("status") in
                    ("assigned", "in_progress"),
                    "spare_rule": ({"id": spare_rule["id"],
                                    "prose_zh": spare_rule.get("prose_zh")}
                                   if spare_rule else None),
                })
            rows.sort(key=lambda r: (
                self._PRIORITY_RANK.get(r["work_order"].get("priority"), 9),
                r["work_order"].get("due_date") or "",
                r["work_order"].get("work_order_no") or ""))
            queue = [r for r in rows if r["work_order"].get("status") in
                     ("reported", "assigned", "in_progress")]
            return {
                "queue": queue,
                "work_orders": rows,
                "summary": {
                    "open": len(queue),
                    "reported": sum(1 for r in queue
                                    if r["work_order"]["status"] == "reported"),
                    "blocked_by_spare": sum(
                        1 for r in queue
                        if r["work_order"]["status"] == "reported"
                        and not r["spare_available"]),
                    "completed": sum(
                        1 for r in rows
                        if r["work_order"].get("status") == "completed"),
                },
                "published_version_id": self.published_version_id,
            }
    # -------------------------------------------------- CSV 数据导入
    def _csv_object_type(self, type_id):
        ot = self.object_type(type_id)
        if ot is None:
            raise NotFoundError(f"对象类型不存在：{type_id}")
        if ot.get("readonly"):
            raise ValidationError(
                f"对象类型 {type_id}（{ot.get('display_name', type_id)}）"
                "是只读对象，不能导入")
        return ot

    def preview_csv_import(self, type_id, csv_text, mapping=None):
        """CSV 导入预览：映射 + 逐行校验，不写库（配置面先看清）。"""
        with self._lock:
            ot = self._csv_object_type(type_id)
            try:
                return csv_import.parse_csv(csv_text, ot, mapping)
            except csv_import.CsvImportError as exc:
                raise ValidationError(str(exc)) from exc

    def import_csv(self, type_id, csv_text, mapping=None, mode="upsert",
                   actor="demo-user"):
        """CSV 导入落库：只导入有效行，错误行逐条回报；写一条审计。

        mode=upsert 按主键合并更新（只覆盖 CSV 给出的字段）；
        mode=create_only 遇已存在主键转错误行跳过。全部行都无效时
        不写对象、审计记 rejected 并抛 ValidationError 带错误清单。
        """
        with self._lock:
            if mode not in ("upsert", "create_only"):
                raise ValidationError(f"导入模式不合法：{mode}"
                                      "（upsert / create_only）")
            ot = self._csv_object_type(type_id)
            preview = self.preview_csv_import(type_id, csv_text, mapping)
            pk_field = ot["primary_key"]
            existing = {str(o.get(pk_field)): o
                        for o in self.objects.get(type_id, [])}
            imported, updated, errors = [], [], []
            skipped_existing = 0
            to_write = []
            for row in preview["rows"]:
                if row["errors"]:
                    errors.append({"row_number": row["row_number"],
                                   "errors": row["errors"]})
                    continue
                obj = row["object"]
                pk_value = str(obj[pk_field])
                if pk_value in existing:
                    if mode == "create_only":
                        skipped_existing += 1
                        errors.append({
                            "row_number": row["row_number"],
                            "errors": [f"主键 {obj[pk_field]} 已存在"
                                       "（create_only 不覆盖）"]})
                        continue
                    merged = {**copy.deepcopy(existing[pk_value]), **obj}
                    to_write.append((pk_value, merged))
                    updated.append(obj[pk_field])
                else:
                    to_write.append((pk_value, copy.deepcopy(obj)))
                    imported.append(obj[pk_field])
            message = (f"CSV 导入 {type_id}：新增 {len(imported)}、"
                       f"更新 {len(updated)}、错误行 {len(errors)}"
                       f"（模式 {mode}）")
            if not to_write and not skipped_existing:
                self._write_audit("csv_import", type_id, actor, "rejected",
                                  {}, message=message + "，无有效行未落库")
                raise ValidationError(
                    message + "，无有效行未落库",
                    [f"第 {e['row_number']} 行：" + "；".join(e["errors"])
                     for e in errors] or ["没有可导入的行"])
            at = now_iso()
            definition_version = self.published_version_id
            with self.db.conn:
                for pk_value, obj in to_write:
                    self.db.upsert_object(type_id, pk_value, obj)
                seq = self.db.insert_audit(
                    at, actor, "csv_import", type_id, "applied",
                    {"imported": imported, "updated": updated,
                     "error_rows": [e["row_number"] for e in errors]},
                    None, message, definition_version=definition_version)
            # 事务提交后换入内存（与动作引擎同口径）
            objs = self.objects.setdefault(type_id, [])
            by_pk = {str(o.get(pk_field)): i for i, o in enumerate(objs)}
            for pk_value, obj in to_write:
                if pk_value in by_pk:
                    objs[by_pk[pk_value]] = obj
                else:
                    by_pk[pk_value] = len(objs)
                    objs.append(obj)
            self.audit.append({
                "seq": seq, "at": at, "actor": actor, "action": "csv_import",
                "target": type_id, "outcome": "applied",
                "changes": {"imported": imported, "updated": updated,
                            "error_rows": [e["row_number"] for e in errors]},
                "rule_ref": None, "message": message,
                "definition_version": definition_version})
            return {"ok": True, "object_type": type_id, "mode": mode,
                    "imported": imported, "updated": updated,
                    "errors": errors, "summary": preview["summary"],
                    "audit_seq": seq, "message": message}
    # ---------------------------------------------- 样例③ 库存调拨多仓平衡
    def inventory_balance(self, query=None):
        """用户面「库存调拨」聚合（样例③种子版）：各物料在各仓的
        可用/安全库存/缺口/富余 + 调拨建议（缺口仓 <- 富余仓，
        建议量 = min(缺口, 富余)，不把调出仓调到安全库存以下）。
        每物料每仓至多一条库存记录，汇总不重复计数。"""
        with self._lock:
            warehouses = {o["warehouse_code"]: o
                          for o in self.objects.get("warehouse", [])}
            materials = {o["material_code"]: o
                         for o in self.objects.get("material", [])}
            shortage_rule = self.rule("inventory_below_safety")
            by_material = {}
            for inv in self.objects.get("inventory", []):
                available = inv.get("available_qty") or 0
                safety = inv.get("safety_stock") or 0
                row = {
                    "inventory_id": inv.get("inventory_id"),
                    "material_code": inv.get("material_code"),
                    "warehouse": inv.get("warehouse"),
                    "warehouse_name": (warehouses.get(
                        inv.get("warehouse")) or {}).get("name"),
                    "available_qty": available,
                    "safety_stock": safety,
                    "gap": max(safety - available, 0),
                    "surplus": max(available - safety, 0),
                    "shortage": bool(shortage_rule) and bool(
                        rule_engine.evaluate(
                            shortage_rule["expression"],
                            {"inventory": inv})),
                }
                by_material.setdefault(inv.get("material_code"),
                                       []).append(row)
            material_rows, suggestions = [], []
            for code in sorted(by_material):
                material = materials.get(code) or {"material_code": code}
                if query and query.lower() not in code.lower() and \
                        query.lower() not in str(
                            material.get("name", "")).lower():
                    continue
                rows = sorted(by_material[code],
                              key=lambda r: r["warehouse"] or "")
                material_rows.append({
                    "material": copy.deepcopy(material),
                    "rows": rows,
                    "total_available": sum(r["available_qty"] for r in rows),
                    "total_safety_stock": sum(r["safety_stock"]
                                              for r in rows),
                    "total_gap": sum(r["gap"] for r in rows),
                    "total_surplus": sum(r["surplus"] for r in rows),
                })
                # 顺序分配：同一份富余不能重复建议给多个缺口仓，
                # 分配过的富余与已覆盖的缺口都扣减后再生成下一条。
                remaining_surplus = {r["warehouse"]: r["surplus"]
                                     for r in rows if r["surplus"] > 0}
                for dest in sorted((r for r in rows if r["gap"] > 0),
                                   key=lambda r: -r["gap"]):
                    remaining_gap = dest["gap"]
                    for src in sorted(
                            (r for r in rows
                             if remaining_surplus.get(r["warehouse"], 0) > 0),
                            key=lambda r: -remaining_surplus[r["warehouse"]]):
                        if remaining_gap <= 0:
                            break
                        qty = min(remaining_gap,
                                  remaining_surplus[src["warehouse"]])
                        if qty <= 0:
                            continue
                        suggestions.append({
                            "material_code": code,
                            "from_warehouse": src["warehouse"],
                            "to_warehouse": dest["warehouse"],
                            "suggested_qty": qty,
                            "dest_gap": dest["gap"],
                            "source_surplus": src["surplus"],
                            "source_available": src["available_qty"],
                        })
                        remaining_gap -= qty
                        remaining_surplus[src["warehouse"]] -= qty
            return {
                "materials": material_rows,
                "suggestions": suggestions,
                "warehouses": copy.deepcopy(
                    self.objects.get("warehouse", [])),
                "transfers": copy.deepcopy(
                    self.objects.get("transfer_order", [])),
                "published_version_id": self.published_version_id,
            }

    def _inventory_record(self, material_code, warehouse):
        """按物料+仓库找唯一库存记录；缺记录/重复都明确报错，
        不静默新建、不任选一条。"""
        found = [o for o in self.objects.get("inventory", [])
                 if o.get("material_code") == material_code
                 and o.get("warehouse") == warehouse]
        if not found:
            raise ActionRejected(
                f"库存记录不存在：物料 {material_code} 在仓库 {warehouse} "
                "没有库存记录，拒绝调拨（不静默新建）")
        if len(found) > 1:
            raise ActionRejected(
                f"库存记录重复：物料 {material_code} 在仓库 {warehouse} "
                f"有 {len(found)} 条记录，口径不唯一，拒绝调拨")
        return found[0]

    @staticmethod
    def _check_transfer_qty(qty):
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise ActionRejected(
                f"调拨数量必须是正整数：{qty!r}")

    def create_transfer_draft(self, material_code, from_warehouse,
                              to_warehouse, qty, reason="",
                              actor="demo-user", idempotency_key=None):
        """发起调拨：只建 draft 调拨单（不动库存），执行走动作引擎
        execute_transfer 规则门禁。建单前校验仓库/库存记录真实存在。"""
        with self._lock:
            self._check_transfer_qty(qty)
            if idempotency_key is not None:
                if not isinstance(idempotency_key, str) \
                        or not idempotency_key.strip():
                    raise ActionRejected("idempotency_key 须为非空字符串。")
                for old in self.objects.get("transfer_order", []):
                    if old.get("idempotency_key") == idempotency_key:
                        if (old.get("material_code") == material_code
                                and old.get("from_warehouse")
                                == from_warehouse
                                and old.get("to_warehouse") == to_warehouse
                                and old.get("qty") == qty):
                            return {"ok": True,
                                    "object": copy.deepcopy(old),
                                    "idempotent_replay": True,
                                    "message": f"{old['transfer_no']} "
                                               "已存在（幂等重放）"}
                        raise ActionRejected(
                            f"幂等键冲突：{idempotency_key} 已用于不同的"
                            "调拨参数，拒绝建单（请换新键）")
            if from_warehouse == to_warehouse:
                raise ActionRejected("调出仓与调入仓不能是同一个仓库")
            for code in (from_warehouse, to_warehouse):
                wh = self.get_object("warehouse", code)
                if wh is None:
                    raise ActionRejected(f"仓库不存在：{code}")
                if wh.get("status") != "active":
                    raise ActionRejected(f"仓库未启用：{code}")
            self._inventory_record(material_code, from_warehouse)
            self._inventory_record(material_code, to_warehouse)
            existing = {o.get("transfer_no")
                        for o in self.objects.get("transfer_order", [])}
            n = len(existing) + 1
            while f"TRF-2026-{n:03d}" in existing:
                n += 1
            order = {
                "transfer_no": f"TRF-2026-{n:03d}",
                "material_code": material_code,
                "from_warehouse": from_warehouse,
                "to_warehouse": to_warehouse,
                "qty": qty, "status": "draft",
                "reason": reason or "",
                "source_available": None, "dest_gap": None,
                "idempotency_key": idempotency_key,
            }
            changes = {"status": {"from": None, "to": "draft"},
                       "qty": {"from": None, "to": qty}}
            message = (f"{order['transfer_no']} 已创建调拨草稿："
                       f"{material_code} {from_warehouse} -> "
                       f"{to_warehouse} x{qty}")
            at = now_iso()
            definition_version = self.published_version_id
            with self.db.conn:  # 对象 + 审计同事务
                self.db.upsert_object("transfer_order",
                                      order["transfer_no"], order)
                seq = self.db.insert_audit(
                    at, actor, "create_transfer_draft",
                    order["transfer_no"], "applied", changes, None, message,
                    definition_version=definition_version)
            self.objects.setdefault("transfer_order", []).append(order)
            audit = {"seq": seq, "at": at, "actor": actor,
                     "action": "create_transfer_draft",
                     "target": order["transfer_no"], "outcome": "applied",
                     "changes": changes, "rule_ref": None,
                     "message": message,
                     "definition_version": definition_version}
            self.audit.append(audit)
            return {"ok": True, "object": copy.deepcopy(order),
                    "audit": audit, "message": message}

    def _transfer_execution_context(self, target):
        """execute_transfer 规则上下文：source_available / dest_gap
        由服务端按当前库存现算注入，绝不接受前端传值。"""
        self._check_transfer_qty(target.get("qty"))
        source = self._inventory_record(target.get("material_code"),
                                        target.get("from_warehouse"))
        dest = self._inventory_record(target.get("material_code"),
                                      target.get("to_warehouse"))
        ctx = dict(target)
        ctx["source_available"] = source.get("available_qty") or 0
        ctx["dest_gap"] = max((dest.get("safety_stock") or 0)
                              - (dest.get("available_qty") or 0), 0)
        return ctx, source, dest

    # ---------------------------------------------------------- 草稿/版本（配置面）
    def draft_dirty(self):
        return (_canonical(self._draft_ontology) != _canonical(self.ontology)
                or _canonical(self._draft_rules) != _canonical(self.rules))

    def versions_view(self):
        with self._lock:
            return {"published_version_id": self.published_version_id,
                    "versions": self.db.list_versions(),
                    "draft_dirty": self.draft_dirty()}

    def draft_view(self):
        with self._lock:
            return {"ontology": copy.deepcopy(self._draft_ontology),
                    "rules": [self.rule_view(r) for r in self._draft_rules],
                    "published_version_id": self.published_version_id,
                    "draft_dirty": self.draft_dirty()}

    # ---------------------------------------------------------- 发布前差异
    @classmethod
    def _field_changes(cls, before, after, path="", out=None):
        """递归字段级 diff：dict 逐键、带 id 的 dict 数组按 id 对齐
        （如 properties[qty].display_name），其余整体比较。"""
        out = [] if out is None else out
        if len(out) >= 100:
            return out
        if isinstance(before, dict) and isinstance(after, dict):
            for key in sorted(set(before) | set(after)):
                cls._field_changes(before.get(key), after.get(key),
                                   f"{path}.{key}" if path else key, out)
        elif (isinstance(before, list) and isinstance(after, list)
              and all(isinstance(x, dict) and "id" in x
                      for x in before + after)):
            before_by_id = {x["id"]: x for x in before}
            after_by_id = {x["id"]: x for x in after}
            for item_id in sorted(set(before_by_id) | set(after_by_id),
                                  key=str):
                cls._field_changes(before_by_id.get(item_id),
                                   after_by_id.get(item_id),
                                   f"{path}[{item_id}]", out)
        elif _canonical(before) != _canonical(after):
            out.append({"path": path, "before": copy.deepcopy(before),
                        "after": copy.deepcopy(after)})
        return out

    @classmethod
    def _section_diff(cls, before_items, after_items):
        before_by_id = {x["id"]: x for x in before_items or []}
        after_by_id = {x["id"]: x for x in after_items or []}
        added = [{"id": i, "display_name": after_by_id[i].get("display_name") or i}
                 for i in sorted(set(after_by_id) - set(before_by_id))]
        removed = [{"id": i,
                    "display_name": before_by_id[i].get("display_name") or i}
                   for i in sorted(set(before_by_id) - set(after_by_id))]
        changed = []
        for item_id in sorted(set(before_by_id) & set(after_by_id)):
            changes = cls._field_changes(before_by_id[item_id],
                                         after_by_id[item_id])
            if changes:
                changed.append({
                    "id": item_id,
                    "display_name": (after_by_id[item_id].get("display_name")
                                     or before_by_id[item_id].get("display_name")
                                     or item_id),
                    "changes": changes})
        return {"added": added, "removed": removed, "changed": changed}

    @classmethod
    def _breaking_changes(cls, before_ontology, after_ontology,
                          before_rules=(), after_rules=()):
        """发布前破坏性变更标记（阶段 3 分支评审治理）。

        口径：只认既有消费者/引用/数据语义被静默失效、或守卫被
        拿掉的变更——对象/链接/动作/规则被删、端点与契约变更、
        提交条件与累计上限守卫移除等。业务调参不认：规则
        expression 收紧、动作 edit 公式调整、display 改名、新增
        optional 参数/提交条件等照常发布，避免确认门成狼来了。
        无破坏性变更时稳定返回空列表；条目按 section、id、kind、
        path 确定排序，不做去重合并，评审人看全貌。"""
        before_ontology = before_ontology or {}
        after_ontology = after_ontology or {}
        out = []

        def by_id(items):
            return {x["id"]: x for x in items or []
                    if isinstance(x, dict) and x.get("id")}

        def add(kind, section, item_id, display_name, path, before, after,
                reason, object_type=None, prop=None):
            out.append({
                "kind": kind, "section": section, "id": item_id,
                "object_type": object_type,
                "display_name": display_name or item_id,
                "property": prop, "path": path,
                "before": copy.deepcopy(before),
                "after": copy.deepcopy(after), "reason": reason})

        # ---- 对象类型 ----
        before_types = by_id(before_ontology.get("object_types"))
        after_types = by_id(after_ontology.get("object_types"))
        for type_id in sorted(before_types):
            before = before_types[type_id]
            display_name = before.get("display_name") or type_id
            after = after_types.get(type_id)
            if after is None:
                add("object_type_removed", "object_types", type_id,
                    display_name, f"object_types[{type_id}]", type_id, None,
                    f"对象类型 {display_name}（{type_id}）被删除，"
                    "既有对象与引用将失效，需专门评审",
                    object_type=type_id)
                continue
            display_name = after.get("display_name") or display_name
            if before.get("primary_key") != after.get("primary_key"):
                add("primary_key_changed", "object_types", type_id,
                    display_name,
                    f"object_types[{type_id}].primary_key",
                    before.get("primary_key"), after.get("primary_key"),
                    f"对象类型 {display_name}（{type_id}）主键由 "
                    f"{before.get('primary_key')} 改为 "
                    f"{after.get('primary_key')}，属 breaking "
                    "change，需专门评审",
                    object_type=type_id, prop=after.get("primary_key"))
            before_props = by_id(before.get("properties"))
            after_props = by_id(after.get("properties"))
            for prop_id in sorted(before_props):
                before_prop = before_props[prop_id]
                prop_name = before_prop.get("display_name") or prop_id
                after_prop = after_props.get(prop_id)
                if after_prop is None:
                    add("property_removed", "object_types", type_id,
                        display_name,
                        f"object_types[{type_id}].properties[{prop_id}]",
                        before_prop.get("type"), None,
                        f"对象类型 {display_name}（{type_id}）属性 "
                        f"{prop_name}（{prop_id}）被删除，"
                        "既有数据与引用将失效，需专门评审",
                        object_type=type_id, prop=prop_id)
                elif before_prop.get("type") != after_prop.get("type"):
                    add("property_type_changed", "object_types", type_id,
                        display_name,
                        f"object_types[{type_id}]"
                        f".properties[{prop_id}].type",
                        before_prop.get("type"), after_prop.get("type"),
                        f"对象类型 {display_name}（{type_id}）属性 "
                        f"{prop_name}（{prop_id}）类型由 "
                        f"{before_prop.get('type')} 改为 "
                        f"{after_prop.get('type')}，既有数据可能"
                        "不兼容，需专门评审",
                        object_type=type_id, prop=prop_id)

        # ---- 链接 ----
        before_links = by_id(before_ontology.get("link_types"))
        after_links = by_id(after_ontology.get("link_types"))
        backing_keys = ("kind", "from_property", "to_property",
                        "table", "from_column", "to_column")
        for link_id in sorted(before_links):
            before = before_links[link_id]
            after = after_links.get(link_id)
            if after is None:
                add("link_type_removed", "link_types", link_id, link_id,
                    f"link_types[{link_id}]", link_id, None,
                    f"链接 {link_id} 被删除，按它遍历/查询的消费者"
                    "将失效，需专门评审")
                continue
            for side in ("from", "to"):
                b_side = before.get(side) or {}
                a_side = after.get(side) or {}
                if b_side.get("type") != a_side.get("type"):
                    add("link_endpoint_changed", "link_types", link_id,
                        link_id, f"link_types[{link_id}].{side}.type",
                        b_side.get("type"), a_side.get("type"),
                        f"链接 {link_id} 的 {side} 端对象类型由 "
                        f"{b_side.get('type')} 改为 {a_side.get('type')}，"
                        "链接语义全变，需专门评审")
                if b_side.get("api") != a_side.get("api"):
                    add("link_api_changed", "link_types", link_id, link_id,
                        f"link_types[{link_id}].{side}.api",
                        b_side.get("api"), a_side.get("api"),
                        f"链接 {link_id} 的 {side} 端 api 名由 "
                        f"{b_side.get('api')} 改为 {a_side.get('api')}，"
                        "按旧名调用的消费者将失效，需专门评审")
            if before.get("cardinality") != after.get("cardinality"):
                add("link_cardinality_changed", "link_types", link_id,
                    link_id, f"link_types[{link_id}].cardinality",
                    before.get("cardinality"), after.get("cardinality"),
                    f"链接 {link_id} 基数由 {before.get('cardinality')} "
                    f"改为 {after.get('cardinality')}，遍历结果形状"
                    "将变，需专门评审")
            b_backing = {k: (before.get("backing") or {}).get(k)
                         for k in backing_keys}
            a_backing = {k: (after.get("backing") or {}).get(k)
                         for k in backing_keys}
            if b_backing != a_backing:
                add("link_backing_changed", "link_types", link_id, link_id,
                    f"link_types[{link_id}].backing",
                    b_backing, a_backing,
                    f"链接 {link_id} 连接键（backing 语义键）变更，"
                    "遍历将按新键解析、结果可能全变，需专门评审")

        # ---- 动作 ----
        before_actions = by_id(before_ontology.get("action_types"))
        after_actions = by_id(after_ontology.get("action_types"))
        for action_id in sorted(before_actions):
            before = before_actions[action_id]
            display_name = before.get("display_name") or action_id
            after = after_actions.get(action_id)
            if after is None:
                add("action_type_removed", "action_types", action_id,
                    display_name, f"action_types[{action_id}]",
                    action_id, None,
                    f"动作 {display_name}（{action_id}）被删除，"
                    "调用方将失效，需专门评审")
                continue
            display_name = after.get("display_name") or display_name
            if before.get("target_type") != after.get("target_type"):
                add("action_target_changed", "action_types", action_id,
                    display_name,
                    f"action_types[{action_id}].target_type",
                    before.get("target_type"), after.get("target_type"),
                    f"动作 {display_name}（{action_id}）目标类型由 "
                    f"{before.get('target_type')} 改为 "
                    f"{after.get('target_type')}，需专门评审")
            before_params = by_id(before.get("parameters"))
            after_params = by_id(after.get("parameters"))
            for param_id in sorted(before_params):
                b_param = before_params[param_id]
                a_param = after_params.get(param_id)
                path = (f"action_types[{action_id}]"
                        f".parameters[{param_id}]")
                if a_param is None:
                    add("action_parameter_removed", "action_types",
                        action_id, display_name, path,
                        b_param.get("type"), None,
                        f"动作 {display_name}（{action_id}）参数 "
                        f"{param_id} 被删除，传该参数的调用方契约"
                        "被改，需专门评审", prop=param_id)
                    continue
                if b_param.get("type") != a_param.get("type"):
                    add("action_parameter_type_changed", "action_types",
                        action_id, display_name, f"{path}.type",
                        b_param.get("type"), a_param.get("type"),
                        f"动作 {display_name}（{action_id}）参数 "
                        f"{param_id} 类型由 {b_param.get('type')} 改为 "
                        f"{a_param.get('type')}，需专门评审",
                        prop=param_id)
                if not b_param.get("required") and a_param.get("required"):
                    add("action_parameter_required_tightened",
                        "action_types", action_id, display_name,
                        f"{path}.required", False, True,
                        f"动作 {display_name}（{action_id}）参数 "
                        f"{param_id} 由可选变为必填，旧调用方请求"
                        "将被拒，需专门评审", prop=param_id)
            for param_id in sorted(set(after_params) - set(before_params)):
                if after_params[param_id].get("required"):
                    add("action_parameter_required_tightened",
                        "action_types", action_id, display_name,
                        f"action_types[{action_id}]"
                        f".parameters[{param_id}].required",
                        None, True,
                        f"动作 {display_name}（{action_id}）新增必填"
                        f"参数 {param_id}，旧调用方请求将被拒，"
                        "需专门评审", prop=param_id)
            removed_criteria = sorted(
                set(before.get("submission_criteria") or [])
                - set(after.get("submission_criteria") or []))
            for ref in removed_criteria:
                add("action_submission_criteria_removed", "action_types",
                    action_id, display_name,
                    f"action_types[{action_id}].submission_criteria",
                    ref, None,
                    f"动作 {display_name}（{action_id}）提交条件 "
                    f"{ref} 被拿掉，守卫静默消失，需专门评审")
            b_targets = sorted({op.get("property")
                                for op in before.get("edit_ops") or []
                                if isinstance(op, dict)
                                and op.get("property")})
            a_targets = sorted({op.get("property")
                                for op in after.get("edit_ops") or []
                                if isinstance(op, dict)
                                and op.get("property")})
            if b_targets != a_targets:
                add("action_edit_targets_changed", "action_types",
                    action_id, display_name,
                    f"action_types[{action_id}].edit_ops",
                    b_targets, a_targets,
                    f"动作 {display_name}（{action_id}）写入属性集合"
                    f"由 {b_targets} 改为 {a_targets}，动作契约"
                    "变更，需专门评审")
            b_limit = before.get("cumulative_limit")
            a_limit = after.get("cumulative_limit")
            if isinstance(b_limit, dict) and (
                    not isinstance(a_limit, dict)
                    or b_limit.get("property") != a_limit.get("property")
                    or b_limit.get("approval_param")
                    != a_limit.get("approval_param")):
                add("action_cumulative_limit_removed", "action_types",
                    action_id, display_name,
                    f"action_types[{action_id}].cumulative_limit",
                    {k: b_limit.get(k)
                     for k in ("property", "approval_param")},
                    ({k: a_limit.get(k)
                      for k in ("property", "approval_param")}
                     if isinstance(a_limit, dict) else None),
                    f"动作 {display_name}（{action_id}）累计上限守卫"
                    "被拿掉或换对象，需专门评审")

        # ---- 规则 ----
        before_rule_map = by_id(before_rules)
        after_rule_map = by_id(after_rules)
        for rule_id in sorted(before_rule_map):
            before = before_rule_map[rule_id]
            display_name = before.get("display_name") or rule_id
            after = after_rule_map.get(rule_id)
            if after is None:
                add("rule_removed", "rules", rule_id, display_name,
                    f"rules[{rule_id}]", rule_id, None,
                    f"规则 {display_name}（{rule_id}）被删除，"
                    "守卫/判定将消失，需专门评审")
                continue
            display_name = after.get("display_name") or display_name
            if before.get("kind", "validation") != after.get(
                    "kind", "validation"):
                add("rule_kind_changed", "rules", rule_id, display_name,
                    f"rules[{rule_id}].kind",
                    before.get("kind", "validation"),
                    after.get("kind", "validation"),
                    f"规则 {display_name}（{rule_id}）kind 由 "
                    f"{before.get('kind', 'validation')} 改为 "
                    f"{after.get('kind', 'validation')}，消费方式"
                    "将变，需专门评审")
            b_output = {k: (before.get("output") or {}).get(k)
                        for k in ("writes", "hit_policy")}
            a_output = {k: (after.get("output") or {}).get(k)
                        for k in ("writes", "hit_policy")}
            if b_output != a_output:
                add("rule_output_changed", "rules", rule_id, display_name,
                    f"rules[{rule_id}].output", b_output, a_output,
                    f"规则 {display_name}（{rule_id}）output "
                    "（writes/hit_policy）变更，下游按旧口径读"
                    "将错，需专门评审")
            def bindings_by_alias(rule):
                return {b["alias"]: b
                        for b in rule.get("bindings") or []
                        if isinstance(b, dict) and b.get("alias")}
            before_bindings = bindings_by_alias(before)
            after_bindings = bindings_by_alias(after)
            for alias in sorted(before_bindings):
                b_bind = before_bindings[alias]
                a_bind = after_bindings.get(alias)
                b_ref = (b_bind.get("object_type"),
                         b_bind.get("property"))
                a_ref = ((a_bind.get("object_type"),
                          a_bind.get("property"))
                         if a_bind else None)
                if a_ref != b_ref:
                    add("rule_binding_changed", "rules", rule_id,
                        display_name,
                        f"rules[{rule_id}].bindings[{alias}]",
                        list(b_ref),
                        list(a_ref) if a_ref else None,
                        f"规则 {display_name}（{rule_id}）绑定 "
                        f"{alias} 被删或改绑，表达式含义将变，"
                        "需专门评审", prop=alias)

        # ---- 派生属性（两边都走 definitions_for 展开：
        # 缺键 = 兼容默认声明，显式空数组 = 真没有）----
        before_derived = by_id(
            derived_props.definitions_for(before_ontology))
        after_derived = by_id(
            derived_props.definitions_for(after_ontology))
        for derived_id in sorted(before_derived):
            before = before_derived[derived_id]
            display_name = before.get("display_name") or derived_id
            after = after_derived.get(derived_id)
            if after is None:
                add("derived_property_removed", "derived_properties",
                    derived_id, display_name,
                    f"derived_properties[{derived_id}]",
                    derived_id, None,
                    f"派生属性 {display_name}（{derived_id}）被删除，"
                    "按它读数的消费者将失效，需专门评审",
                    object_type=before.get("object_type"))
                continue
            display_name = after.get("display_name") or display_name
            if before.get("function_ref") != after.get("function_ref"):
                add("derived_function_changed", "derived_properties",
                    derived_id, display_name,
                    f"derived_properties[{derived_id}].function_ref",
                    before.get("function_ref"), after.get("function_ref"),
                    f"派生属性 {display_name}（{derived_id}）公式函数"
                    f"由 {before.get('function_ref')} 改为 "
                    f"{after.get('function_ref')}，同名指标含义全变，"
                    "需专门评审",
                    object_type=after.get("object_type"))
            if before.get("object_type") != after.get("object_type"):
                add("derived_object_type_changed", "derived_properties",
                    derived_id, display_name,
                    f"derived_properties[{derived_id}].object_type",
                    before.get("object_type"), after.get("object_type"),
                    f"派生属性 {display_name}（{derived_id}）所属类型"
                    f"由 {before.get('object_type')} 改为 "
                    f"{after.get('object_type')}，原类型消费者将"
                    "读不到，需专门评审",
                    object_type=after.get("object_type"))
            b_type = {k: before.get(k) for k in ("type", "unit")}
            a_type = {k: after.get(k) for k in ("type", "unit")}
            if b_type != a_type:
                add("derived_type_changed", "derived_properties",
                    derived_id, display_name,
                    f"derived_properties[{derived_id}].type",
                    b_type, a_type,
                    f"派生属性 {display_name}（{derived_id}）类型/单位"
                    f"由 {b_type} 改为 {a_type}，消费者按旧量纲读"
                    "将错，需专门评审",
                    object_type=after.get("object_type"))
            if before.get("breakdown_key") != after.get("breakdown_key"):
                add("derived_breakdown_key_changed", "derived_properties",
                    derived_id, display_name,
                    f"derived_properties[{derived_id}].breakdown_key",
                    before.get("breakdown_key"),
                    after.get("breakdown_key"),
                    f"派生属性 {display_name}（{derived_id}）明细键"
                    f"由 {before.get('breakdown_key')} 改为 "
                    f"{after.get('breakdown_key')}，读明细的消费者"
                    "将失效，需专门评审",
                    object_type=after.get("object_type"))
            def inputs_by_alias(item):
                return {i["alias"]: i for i in item.get("inputs") or []
                        if isinstance(i, dict) and i.get("alias")}
            before_inputs = inputs_by_alias(before)
            after_inputs = inputs_by_alias(after)
            for alias in sorted(before_inputs):
                b_input = before_inputs[alias]
                a_input = after_inputs.get(alias)
                b_ref = {k: b_input.get(k) for k in
                         ("object_type", "cardinality", "match")}
                a_ref = ({k: a_input.get(k) for k in
                          ("object_type", "cardinality", "match")}
                         if a_input else None)
                if a_ref != b_ref:
                    add("derived_input_changed", "derived_properties",
                        derived_id, display_name,
                        f"derived_properties[{derived_id}]"
                        f".inputs[{alias}]",
                        b_ref, a_ref,
                        f"派生属性 {display_name}（{derived_id}）输入 "
                        f"{alias} 被删或改绑，求值将按空/新输入走"
                        "中性口径、分数静默变味，需专门评审",
                        object_type=after.get("object_type"),
                        prop=alias)

        out.sort(key=lambda b: (b["section"], b["id"], b["kind"],
                                b["path"]))
        return out

    def draft_diff(self):
        """草稿 vs 已发布差异（发布前展示）：对象/链接/动作/规则四类
        的新增、删除与字段级变更，发布弹窗据此让配置者确认再发布。
        breaking_changes 单列破坏性变更（无则空列表），只标记不拦截。"""
        with self._lock:
            sections = {
                "object_types": self._section_diff(
                    self.ontology.get("object_types"),
                    self._draft_ontology.get("object_types")),
                "link_types": self._section_diff(
                    self.ontology.get("link_types"),
                    self._draft_ontology.get("link_types")),
                "action_types": self._section_diff(
                    self.ontology.get("action_types"),
                    self._draft_ontology.get("action_types")),
                "derived_properties": self._section_diff(
                    derived_props.definitions_for(self.ontology),
                    derived_props.definitions_for(self._draft_ontology)),
                "rules": self._section_diff(self.rules, self._draft_rules),
            }
            meta = self._field_changes(
                {k: self.ontology.get(k) for k in ("name", "version", "note")},
                {k: self._draft_ontology.get(k)
                 for k in ("name", "version", "note")})
            summary = {
                kind: sum(len(s[kind]) for s in sections.values())
                for kind in ("added", "removed", "changed")}
            summary["total"] = sum(summary.values()) + (1 if meta else 0)
            function_changes = self._function_changes()
            if function_changes:
                summary["function_changes"] = len(function_changes)
            return {"published_version_id": self.published_version_id,
                    "draft_dirty": self.draft_dirty(), "summary": summary,
                    "sections": sections, "meta_changes": meta,
                    "function_changes": function_changes,
                    "breaking_changes": self._breaking_changes(
                        self.ontology, self._draft_ontology,
                        self.rules, self._draft_rules)}

    def _save_draft(self):
        self.db.save_draft(self._draft_ontology, self._draft_rules)

    @contextlib.contextmanager
    def _draft_guard(self):
        """草稿编辑事务边界（P0-4）：块内改内存草稿并 _save_draft；
        任一步抛错恢复编辑前快照，内存与库不分叉。"""
        snapshot = (copy.deepcopy(self._draft_ontology),
                    copy.deepcopy(self._draft_rules))
        try:
            yield
        except Exception:
            self._draft_ontology, self._draft_rules = snapshot
            raise

    @staticmethod
    def _normalize_object_type(ot):
        """补齐最小字段：前端新建对象类型时可只给 id/display_name/primary_key，
        图谱与发布校验不因缺 backing/properties 而崩。"""
        if not isinstance(ot, dict) or not ot.get("id"):
            raise ValidationError("object_type 必须包含 id")
        ot = copy.deepcopy(ot)
        ot.setdefault("display_name", ot["id"])
        ot.setdefault("primary_key", "id")
        ot.setdefault("title_key", ot["primary_key"])
        ot.setdefault("aliases", [])
        ot.setdefault("description", "")
        ot.setdefault("properties", [])
        ot.setdefault("readonly", False)
        if not isinstance(ot.get("properties"), list):
            raise ValidationError("object_type.properties 必须是数组")
        backing = ot.setdefault("backing", {})
        if not isinstance(backing, dict):
            raise ValidationError("object_type.backing 必须是对象")
        backing.setdefault("tables", [])
        backing.setdefault("joins", [])
        backing.setdefault("conflict_policy", "user_edits_win")
        return ot

    @staticmethod
    def _normalize_link_type(link):
        if not isinstance(link, dict) or not link.get("id"):
            raise ValidationError("link_type 必须包含 id")
        for side in ("from", "to"):
            spec = link.get(side)
            if not isinstance(spec, dict) or not spec.get("type"):
                raise ValidationError(f"link_type.{side}.type 不能为空")
        if "backing" in link and not isinstance(link["backing"], dict):
            raise ValidationError("link_type.backing 必须是对象")
        link = copy.deepcopy(link)
        link.setdefault("cardinality", "many_to_one")
        link.setdefault("backing", {"kind": "foreign_key"})
        for side in ("from", "to"):
            link[side].setdefault("api", link[side]["type"])
            link[side].setdefault("display", link[side]["type"])
        return link

    @staticmethod
    def _normalize_rule(rule):
        if not isinstance(rule, dict) or not rule.get("id"):
            raise ValidationError("rule 必须包含 id")
        rule = copy.deepcopy(rule)
        rule.setdefault("display_name", rule["id"])
        rule.setdefault("prose_zh", "")
        rule.setdefault("expression", "")
        rule.setdefault("bindings", [])
        if not isinstance(rule["bindings"], list):
            raise ValidationError("rule.bindings 必须是数组")
        rule.setdefault("kind", "validation")
        rule.setdefault("status", "draft")
        return rule

    def add_draft_object_type(self, object_type):
        with self._lock, self._draft_guard():
            ot = self._normalize_object_type(object_type)
            if any(o["id"] == ot["id"] for o in self._draft_ontology["object_types"]):
                raise ValidationError(f"对象类型 id 重复：{ot['id']}")
            self._draft_ontology["object_types"].append(ot)
            self._save_draft()
            return {"ok": True, "object_type": copy.deepcopy(ot),
                    "draft_dirty": self.draft_dirty()}

    def update_draft_object_type(self, type_id, object_type):
        with self._lock, self._draft_guard():
            ots = self._draft_ontology["object_types"]
            idx = next((i for i, o in enumerate(ots) if o["id"] == type_id), None)
            if idx is None:
                raise NotFoundError(f"草稿中对象类型不存在：{type_id}")
            ot = self._normalize_object_type({**(object_type or {}), "id": type_id})
            ots[idx] = ot
            self._save_draft()
            return {"ok": True, "object_type": copy.deepcopy(ot),
                    "draft_dirty": self.draft_dirty()}

    def delete_draft_object_type(self, type_id):
        with self._lock, self._draft_guard():
            ots = self._draft_ontology["object_types"]
            if not any(o["id"] == type_id for o in ots):
                raise NotFoundError(f"草稿中对象类型不存在：{type_id}")
            # 不级联删链接：有链接引用就拒绝，逼配置者先处理关系（防误伤）
            refs = [l["id"] for l in self._draft_ontology["link_types"]
                    if l["from"]["type"] == type_id or l["to"]["type"] == type_id]
            if refs:
                raise ValidationError(
                    f"对象类型 {type_id} 仍被链接引用，不能删除：{', '.join(refs)}"
                    "（请先删除这些链接）")
            self._draft_ontology["object_types"] = [
                o for o in ots if o["id"] != type_id]
            self._save_draft()
            return {"ok": True, "deleted": type_id,
                    "draft_dirty": self.draft_dirty()}

    def add_draft_link_type(self, link_type):
        with self._lock, self._draft_guard():
            link = self._normalize_link_type(link_type)
            if any(l["id"] == link["id"] for l in self._draft_ontology["link_types"]):
                raise ValidationError(f"链接类型 id 重复：{link['id']}")
            # 校验提前到保存草稿（Miller P0）：连接键问题当场拒绝并给
            # 补救提示，不拖到发布才报错。
            errors = validate_link_type(
                link, self._draft_ontology.get("object_types"),
                self._draft_ontology.get("link_types"))
            if errors:
                raise ValidationError(
                    "链接未保存：" + "；".join(errors)
                    + "。补救：在新建链接弹窗补齐连接键字段"
                      "（foreign_key 选两端连接键属性，join_table 填"
                      "中间表与两端列）后重试。")
            self._draft_ontology["link_types"].append(link)
            self._save_draft()
            return {"ok": True, "link_type": copy.deepcopy(link),
                    "draft_dirty": self.draft_dirty()}

    def delete_draft_link_type(self, link_id):
        with self._lock, self._draft_guard():
            links = self._draft_ontology["link_types"]
            if not any(l["id"] == link_id for l in links):
                raise NotFoundError(f"草稿中链接类型不存在：{link_id}")
            self._draft_ontology["link_types"] = [
                l for l in links if l["id"] != link_id]
            self._save_draft()
            return {"ok": True, "deleted": link_id,
                    "draft_dirty": self.draft_dirty()}

    def add_draft_rule(self, rule):
        with self._lock, self._draft_guard():
            rule = self._normalize_rule(rule)
            if any(r["id"] == rule["id"] for r in self._draft_rules):
                raise ValidationError(f"规则 id 重复：{rule['id']}")
            self._draft_rules.append(rule)
            self._save_draft()
            return {"ok": True, "rule": self.rule_view(rule),
                    "draft_dirty": self.draft_dirty()}

    def update_draft_rule(self, rule_id, rule):
        with self._lock, self._draft_guard():
            idx = next((i for i, r in enumerate(self._draft_rules)
                        if r["id"] == rule_id), None)
            if idx is None:
                raise NotFoundError(f"草稿中规则不存在：{rule_id}")
            rule = self._normalize_rule({**(rule or {}), "id": rule_id})
            self._draft_rules[idx] = rule
            self._save_draft()
            return {"ok": True, "rule": self.rule_view(rule),
                    "draft_dirty": self.draft_dirty()}

    def delete_draft_rule(self, rule_id):
        with self._lock, self._draft_guard():
            if not any(r["id"] == rule_id for r in self._draft_rules):
                raise NotFoundError(f"草稿中规则不存在：{rule_id}")
            self._draft_rules = [r for r in self._draft_rules if r["id"] != rule_id]
            self._save_draft()
            return {"ok": True, "deleted": rule_id,
                    "draft_dirty": self.draft_dirty()}

    def update_draft_action_type(self, action_id, action_type):
        """只改草稿里的动作定义（展示/target_type/参数/提交条件/edit_ops）。

        发布后运行时按定义执行（见 apply_action）：改 target_type 就按
        新类型找目标，submission_criteria 引用的规则逐条真查，edit_ops
        声明式编辑按定义落地；发布校验会拦截引用不存在、edit_ops 属性
        不属于目标类型等不一致（见 validate_draft）。
        """
        with self._lock, self._draft_guard():
            actions = self._draft_ontology["action_types"]
            idx = next((i for i, a in enumerate(actions) if a["id"] == action_id),
                       None)
            if idx is None:
                raise NotFoundError(f"草稿中动作类型不存在：{action_id}")
            if not isinstance(action_type, dict):
                raise ValidationError("action_type 必须是对象")
            updated = {**copy.deepcopy(actions[idx]),
                       **copy.deepcopy(action_type), "id": action_id}
            actions[idx] = updated
            self._save_draft()
            return {"ok": True, "action_type": copy.deepcopy(updated),
                    "draft_dirty": self.draft_dirty()}

    @staticmethod
    def _normalize_derived_property(item):
        if not isinstance(item, dict) or not item.get("id"):
            raise ValidationError("derived_property 必须包含 id")
        if not item.get("object_type"):
            raise ValidationError("derived_property 必须包含 object_type")
        if not item.get("function_ref"):
            raise ValidationError("derived_property 必须包含 function_ref")
        item = copy.deepcopy(item)
        item.setdefault("display_name", item["id"])
        item.setdefault("description", "")
        item.setdefault("type", "number")
        item.setdefault("parameters", {})
        item.setdefault("inputs", [])
        item.setdefault("breakdown_key", f"{item['id']}_breakdown")
        if not isinstance(item["parameters"], dict):
            raise ValidationError("derived_property.parameters 必须是对象")
        if not isinstance(item["inputs"], list):
            raise ValidationError("derived_property.inputs 必须是数组")
        return item

    def _draft_derived_properties(self):
        """草稿派生声明清单；旧草稿缺键时先落兼容默认再编辑，
        避免改一条丢掉另一条。"""
        if self._draft_ontology.get("derived_properties") is None:
            self._draft_ontology["derived_properties"] = \
                derived_props.definitions_for(self._draft_ontology)
        return self._draft_ontology["derived_properties"]

    def add_draft_derived_property(self, item):
        with self._lock, self._draft_guard():
            item = self._normalize_derived_property(item)
            items = self._draft_derived_properties()
            if any(d["id"] == item["id"] for d in items):
                raise ValidationError(f"派生属性 id 重复：{item['id']}")
            items.append(item)
            self._save_draft()
            return {"ok": True, "derived_property": copy.deepcopy(item),
                    "draft_dirty": self.draft_dirty()}

    def update_draft_derived_property(self, item_id, item):
        with self._lock, self._draft_guard():
            items = self._draft_derived_properties()
            idx = next((i for i, d in enumerate(items)
                        if d["id"] == item_id), None)
            if idx is None:
                raise NotFoundError(f"草稿中派生属性不存在：{item_id}")
            merged = {**copy.deepcopy(items[idx]),
                      **copy.deepcopy(item or {}), "id": item_id}
            items[idx] = self._normalize_derived_property(merged)
            self._save_draft()
            return {"ok": True,
                    "derived_property": copy.deepcopy(items[idx]),
                    "draft_dirty": self.draft_dirty()}

    def delete_draft_derived_property(self, item_id):
        with self._lock, self._draft_guard():
            items = self._draft_derived_properties()
            if not any(d["id"] == item_id for d in items):
                raise NotFoundError(f"草稿中派生属性不存在：{item_id}")
            self._draft_ontology["derived_properties"] = [
                d for d in items if d["id"] != item_id]
            self._save_draft()
            return {"ok": True, "deleted": item_id,
                    "draft_dirty": self.draft_dirty()}

    # -------------------------------------------------- 沙箱函数草稿
    @staticmethod
    def _normalize_function(item):
        if not isinstance(item, dict) or not item.get("id"):
            raise ValidationError("function 必须包含 id")
        if not item.get("source"):
            raise ValidationError("function 必须包含 source")
        item = copy.deepcopy(item)
        item.setdefault("display_name", item["id"])
        item.setdefault("runtime", "python-subprocess")
        item.setdefault("entrypoint", "main")
        item.setdefault("inputs", [])
        item.setdefault("edit_targets", [])
        item.setdefault("limits", {})
        item["source_sha256"] = function_runtime.source_hash(item["source"])
        return item

    def _draft_functions(self):
        if self._draft_ontology.get("functions") is None:
            self._draft_ontology["functions"] = []
        return self._draft_ontology["functions"]

    def add_draft_function(self, item):
        with self._lock, self._draft_guard():
            item = self._normalize_function(item)
            items = self._draft_functions()
            if any(d["id"] == item["id"] for d in items):
                raise ValidationError(f"函数 id 重复：{item['id']}")
            items.append(item)
            self._save_draft()
            return {"ok": True, "function": copy.deepcopy(item),
                    "draft_dirty": self.draft_dirty()}

    def update_draft_function(self, item_id, item):
        with self._lock, self._draft_guard():
            items = self._draft_functions()
            idx = next((i for i, d in enumerate(items)
                        if d["id"] == item_id), None)
            if idx is None:
                raise NotFoundError(f"草稿中函数不存在：{item_id}")
            merged = {**copy.deepcopy(items[idx]),
                      **copy.deepcopy(item or {}), "id": item_id}
            items[idx] = self._normalize_function(merged)
            self._save_draft()
            return {"ok": True, "function": copy.deepcopy(items[idx]),
                    "draft_dirty": self.draft_dirty()}

    def delete_draft_function(self, item_id):
        with self._lock, self._draft_guard():
            items = self._draft_functions()
            if not any(d["id"] == item_id for d in items):
                raise NotFoundError(f"草稿中函数不存在：{item_id}")
            self._draft_ontology["functions"] = [
                d for d in items if d["id"] != item_id]
            self._save_draft()
            return {"ok": True, "deleted": item_id,
                    "draft_dirty": self.draft_dirty()}

    def function_definition(self, function_id, ontology=None):
        for item in (ontology or self.ontology).get("functions") or []:
            if isinstance(item, dict) and item.get("id") == function_id:
                return copy.deepcopy(item)
        return None

    def _function_changes(self):
        """草稿 vs 已发布函数变更（含源码 diff 与 hash，发布强制展示）。"""
        before = {f["id"]: f for f in self.ontology.get("functions") or []
                  if isinstance(f, dict) and f.get("id")}
        after = {f["id"]: f
                 for f in self._draft_ontology.get("functions") or []
                 if isinstance(f, dict) and f.get("id")}
        changes = []
        for function_id in sorted(set(before) | set(after)):
            old, new = before.get(function_id), after.get(function_id)
            old_source = (old or {}).get("source") or ""
            new_source = (new or {}).get("source") or ""
            if old is not None and new is not None \
                    and _canonical(old) == _canonical(new):
                continue
            diff = list(difflib.unified_diff(
                old_source.splitlines(), new_source.splitlines(),
                fromfile=f"{function_id}（已发布）",
                tofile=f"{function_id}（草稿）", lineterm=""))[:200]
            changes.append({
                "id": function_id,
                "change": "added" if old is None else
                          "removed" if new is None else "changed",
                "source_sha256_before": function_runtime.source_hash(
                    old_source) if old else None,
                "source_sha256_after": function_runtime.source_hash(
                    new_source) if new else None,
                "source_diff": diff,
            })
        return changes

    # ---------------------------------------------------------- 发布/回滚
    def validate_draft(self):
        """发布前校验，返回错误清单（空 = 可发布）。草稿期允许暂时不一致，
        发布这一关把住结构模式、语义对齐与规则自带样例
        （见 ontology_os/validation.py），并校验动作 edit_ops 结构合法
        且属性属于目标类型（P0-2）。"""
        errors = validate_definitions(self._draft_ontology,
                                      self._draft_rules)
        for action in self._draft_ontology.get("action_types", []):
            type_def = next(
                (o for o in self._draft_ontology.get("object_types", [])
                 if o.get("id") == action.get("target_type")), None)
            errors.extend(self._edit_ops_errors(action, type_def))
        return errors

    def publish(self, note="", actor=None, function_diff_ack=False,
                function_confirm_by=None, acknowledge_breaking=False):
        """发布草稿为新版本。含破坏性变更时须显式确认
        （acknowledge_breaking=True，只认布尔 true），未确认拒绝
        发布（422）、版本不动、草稿保持 dirty；非破坏性发布
        不受影响。确认清单随返回值给出，并记入版本 note 留痕。"""
        with self._lock:
            errors = self.validate_draft()
            if errors:
                raise ValidationError("发布校验失败，未发布", errors)
            breaking = self._breaking_changes(
                self.ontology, self._draft_ontology,
                self.rules, self._draft_rules)
            if breaking and acknowledge_breaking is not True:
                raise ValidationError(
                    "存在破坏性变更，需显式确认后发布，未发布",
                    [b["reason"] for b in breaking] + [
                        "确认已走专门评审后，发布请求带 "
                        "acknowledge_breaking=true 重试"])
            function_changes = self._function_changes()
            if function_changes:
                # 函数发布加严：必须先看过源码 diff+hash 并确认
                # （GET /api/definitions/diff 的 function_changes）。
                if not function_diff_ack:
                    raise ValidationError(
                        "本次发布含函数变更，须先查看源码 diff 与 hash "
                        "并确认（function_diff_ack=true）",
                        [f"函数 {c['id']} {c['change']} "
                         f"sha256 {c['source_sha256_before']} -> "
                         f"{c['source_sha256_after']}"
                         for c in function_changes])
                # 双人确认开关（默认关，企业部署打开）：确认人须不同于发布人
                if os.environ.get(
                        "ONTOLOGY_OS_FUNCTION_PUBLISH_CONFIRM") == "1":
                    if not function_confirm_by or \
                            function_confirm_by == actor:
                        raise ValidationError(
                            "函数发布双人确认已开启：须由发布人之外的人"
                            "确认（function_confirm_by）")
            stored_note = note or ""
            if breaking:
                ack = "；".join(f"{b['kind']}:{b['path']}"
                                for b in breaking)
                stored_note = (
                    f"{stored_note}［已确认破坏性变更 {len(breaking)} 条："
                    f"{ack}］" if stored_note else
                    f"［已确认破坏性变更 {len(breaking)} 条：{ack}］")
            version_id = self.db.publish(self._draft_ontology, self._draft_rules,
                                         stored_note)
            self._reload()
            version = next(v for v in self.db.list_versions()
                           if v["id"] == version_id)
            return {"ok": True, "published_version_id": version_id,
                    "version": version, "draft_dirty": False,
                    "breaking_changes": breaking,
                    "message": f"已发布定义 v{version_id}"
                               + (f"（{note}）" if note else "")}

    def rollback(self, version_id):
        with self._lock:
            try:
                version_id = int(version_id)
            except (TypeError, ValueError):
                raise ValidationError(f"version_id 必须是整数：{version_id!r}")
            version = self.db.rollback(version_id)
            if version is None:
                raise NotFoundError(f"定义版本不存在：v{version_id}")
            self._reload()
            return {"ok": True, "published_version_id": version_id,
                    "version": {"id": version["id"],
                                "created_at": version["created_at"],
                                "note": version["note"]},
                    "draft_dirty": False,
                    "message": f"已回滚到定义 v{version_id}"
                               "（数据 edits/审计不回滚）"}

    # ---------------------------------------------------------- 动作引擎
    # 定义驱动（P0-2）：动作定义（已发布版）声明 target_type / parameters /
    # submission_criteria / edit_ops，运行时按定义执行，不再硬编码三动作：
    #   target_type 决定去哪类对象里按主键找目标（只读类型明确拦截）；
    #   submission_criteria 逐条按规则 bindings 动态组装上下文真查，
    #     任一为假/规则缺失/无法求值都拒绝（fail-closed）并写审计；
    #   edit_ops 是声明式编辑集（set + value/value_from_param/value_expr，
    #     可带 when 条件与 min/max 钳制），value_expr 走受限规则求值器。
    # edits 字段保留为人类可读说明；旧版本定义没有 edit_ops 时，仅对内置
    # 三动作使用与种子定义等价的兼容默认（_LEGACY_EDIT_OPS），未知动作
    # 缺 edit_ops 直接拒绝，绝不静默套用采购订单逻辑。
    _LEGACY_EDIT_OPS = {
        "expedite_po": [
            {"op": "set", "property": "expedite_count",
             "value_expr": "target.expedite_count + 1"},
            {"op": "set", "property": "status", "value": "expediting",
             "when": {"property": "status",
                      "not_in": ["escalated", "rescheduled"]}},
        ],
        "reschedule_po": [
            {"op": "set", "property": "promise_date",
             "value_from_param": "new_date"},
            {"op": "set", "property": "status", "value": "rescheduled"},
            {"op": "set", "property": "delay_days",
             "value_expr": "target.delay_days - params.reschedule_days",
             "min": 0},
        ],
        "escalate_po": [
            {"op": "set", "property": "status", "value": "escalated"},
        ],
    }

    def action_type(self, action_id):
        for a in self.ontology.get("action_types", []):
            if a["id"] == action_id:
                return a
        return None

    def _write_audit(self, action_id, target_id, actor, outcome, changes,
                     rule_ref=None, message=""):
        # 绑定写入当时的已发布定义版本；发布/回滚后新审计自动绑新版，
        # 历史记录不回填。拒绝/鉴权拒绝同样留痕当时版本。
        at = now_iso()
        definition_version = self.published_version_id
        with self.db.conn:  # 审计单独落库；成功动作的 edits+对象在同一事务里
            seq = self.db.insert_audit(at, actor, action_id, target_id, outcome,
                                       changes, rule_ref, message,
                                       definition_version=definition_version)
        entry = {"seq": seq, "at": at, "actor": actor, "action": action_id,
                 "target": target_id, "outcome": outcome, "changes": changes,
                 "rule_ref": rule_ref, "message": message,
                 "definition_version": definition_version}
        self.audit.append(entry)
        return entry

    def record_denied(self, actor, action_id, target_id, message):
        """鉴权拒绝留痕（outcome=denied，与业务 rejected 分开）。"""
        with self._lock:
            return self._write_audit(action_id, target_id,
                                     actor or "anonymous",
                                     "denied", {}, message=message)

    def audit_csv(self, action=None, outcome=None):
        """审计导出 CSV（用户面）：可按动作/结果筛选，与界面筛选同口径。
        带 UTF-8 BOM，Excel 打开中文不乱码；changes 展开为
        「字段: 旧值 -> 新值」便于直接看。"""
        with self._lock:
            rows = [a for a in self.audit
                    if (not action or a["action"] == action)
                    and (not outcome or a["outcome"] == outcome)]
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["seq", "at", "actor", "action", "target",
                             "outcome", "definition_version", "changes",
                             "rule_ref", "message"])
            for a in rows:
                changes = "；".join(
                    f"{k}: {v.get('from')} -> {v.get('to')}"
                    if isinstance(v, dict) else f"{k}: {v}"
                    for k, v in (a.get("changes") or {}).items())
                # 旧记录无版本（迁移前写入）导出为空，不臆造版本号
                definition_version = a.get("definition_version")
                writer.writerow([a["seq"], a["at"], a["actor"], a["action"],
                                 a["target"], a["outcome"],
                                 "" if definition_version is None
                                 else definition_version,
                                 changes,
                                 a.get("rule_ref") or "",
                                 a.get("message") or ""])
            return "\ufeff" + buf.getvalue()

    def _commit_action(self, action_id, target_type, target, actor, changes,
                       rule_ref, message, idempotency=None,
                       result_template=None, extra_objects=None):
        """成功动作三件套同事务落库：对象变更 + edits + audit。
        extra_objects=[(type, obj, changes)] 为同事务联动对象
        （如调拨的调出/调入仓库存）：任一失败全部回滚，审计 changes
        合并三者前后变化。"""
        at = now_iso()
        definition_version = self.published_version_id
        pk_field = self.object_type(target_type)["primary_key"]
        target_id = target[pk_field]
        extra_objects = extra_objects or []
        merged = dict(changes)
        for _etype, _eobj, echanges in extra_objects:
            merged.update(echanges)
        changes = merged
        with self.db.conn:
            self.db.upsert_object(target_type, target_id, target)
            for etype, eobj, _echanges in extra_objects:
                epk = self.object_type(etype)["primary_key"]
                self.db.upsert_object(etype, eobj[epk], eobj)
            edit_id = self.db.insert_edit(at, action_id, target_id, actor,
                                          changes, rule_ref)
            seq = self.db.insert_audit(at, actor, action_id, target_id,
                                       "applied", changes, rule_ref, message,
                                       definition_version=definition_version)
            if idempotency:
                # 幂等记录与动作同事务：提交失败不留键，可安全重试（P0-5）
                stored = {**(result_template or {}),
                          "object": copy.deepcopy(target),
                          "audit": {"seq": seq, "at": at, "actor": actor,
                                    "action": action_id,
                                    "target": target_id,
                                    "outcome": "applied",
                                    "changes": changes,
                                    "rule_ref": rule_ref,
                                    "message": message,
                                    "definition_version": definition_version},
                          "message": message}
                self.db.insert_idempotency(idempotency[0], idempotency[1],
                                           stored)
        # 事务已提交：此时才把动作副本换入内存（P0-4，失败时内存保持旧值）
        objs = self.objects.get(target_type, [])
        for i, old in enumerate(objs):
            if str(old.get(pk_field)) == str(target_id):
                objs[i] = target
                break
        for etype, eobj, _echanges in extra_objects:
            epk = self.object_type(etype)["primary_key"]
            eobjs = self.objects.setdefault(etype, [])
            for i, old in enumerate(eobjs):
                if str(old.get(epk)) == str(eobj[epk]):
                    eobjs[i] = eobj
                    break
            else:
                eobjs.append(eobj)
        self.edits.append({"id": edit_id, "at": at, "action": action_id,
                           "target": target_id, "actor": actor,
                           "changes": changes, "rule_ref": rule_ref})
        entry = {"seq": seq, "at": at, "actor": actor, "action": action_id,
                 "target": target_id, "outcome": "applied", "changes": changes,
                 "rule_ref": rule_ref, "message": message,
                 "definition_version": definition_version}
        self.audit.append(entry)
        return entry

    # -------------------------------------------------- edit_ops 校验/执行
    @staticmethod
    def _edit_ops_errors(action, target_type_def):
        """edit_ops 结构校验，返回错误清单（发布校验与运行时共用）。"""
        ops = action.get("edit_ops")
        if action.get("function_ref"):
            if ops:
                return [f"动作 {action.get('id')} function_ref 与 "
                        "edit_ops 只能二选一（第一版不叠加）"]
            return []  # 函数产 edit 集，运行时整批校验
        if ops is None:
            if action.get("id") in Store._LEGACY_EDIT_OPS:
                return []  # 旧版本定义：运行时用兼容默认
            return [f"动作 {action.get('id')} 缺少声明式 edit_ops，"
                    "运行时无法按定义执行"]
        if not isinstance(ops, list) or not ops:
            return [f"动作 {action.get('id')} 的 edit_ops 必须是非空列表"]
        props = {p["id"] for p in (target_type_def or {}).get("properties", [])}
        errors = []
        for i, op in enumerate(ops):
            where = f"动作 {action.get('id')} edit_ops[{i}]"
            if not isinstance(op, dict) or op.get("op") != "set":
                errors.append(f"{where} 只支持 op=set")
                continue
            prop = op.get("property")
            if not prop:
                errors.append(f"{where} 缺少 property")
            elif props and prop not in props:
                errors.append(
                    f"{where} 的 property {prop} 不属于目标类型 "
                    f"{action.get('target_type')} 的属性")
            sources = [k for k in ("value", "value_from_param", "value_expr")
                       if k in op]
            if len(sources) != 1:
                errors.append(f"{where} 必须且只能给 value / "
                              "value_from_param / value_expr 之一")
            if "value_expr" in op:
                diag = rule_engine.validate(op["value_expr"])
                if not diag["ok"]:
                    errors.append(f"{where} value_expr 不合法："
                                  + "；".join(diag["errors"]))
            when = op.get("when")
            if when is not None:
                if not isinstance(when, dict) or not when.get("property"):
                    errors.append(f"{where} when 必须含 property")
                elif sum(k in when for k in
                         ("in", "not_in", "equals", "not_equals")) != 1:
                    errors.append(f"{where} when 必须且只能给 in / not_in / "
                                  "equals / not_equals 之一")
            for bound in ("min", "max"):
                if bound in op and not isinstance(op[bound], (int, float)):
                    errors.append(f"{where} {bound} 必须是数字")
        return errors

    def _edit_ops_for(self, action):
        ops = action.get("edit_ops")
        if ops is None:
            ops = self._LEGACY_EDIT_OPS.get(action["id"])
            if ops is None:
                raise ActionRejected(
                    f"动作 {action['id']} 的已发布定义缺少声明式 edit_ops，"
                    "拒绝执行（请补齐 edit_ops 后重新发布）")
        errors = self._edit_ops_errors(
            action, self.object_type(action.get("target_type")))
        if errors:
            raise ActionRejected("动作定义 edit_ops 不合法，拒绝执行："
                                 + "；".join(errors))
        return ops

    # -------------------------------------------------- 参数/上下文组装
    @staticmethod
    def _validate_params(action, params):
        """按定义校验参数（必填/类型），返回含推导值的 params 上下文。

        推导：给了 new_date 且目标有 promise_date 时算 reschedule_days
        （改期规则 order.reschedule_days 的来源）；其余参数原样透传。
        """
        ctx = dict(params)
        for spec in action.get("parameters", []):
            pid, ptype = spec.get("id"), spec.get("type", "string")
            value = params.get(pid)
            if value is None or value == "":
                if spec.get("required"):
                    raise ActionRejected(
                        f"动作「{action.get('display_name', action['id'])}」"
                        f"必须提供参数 {pid}（{ptype}）。")
                continue
            if ptype == "date":
                try:
                    date.fromisoformat(str(value))
                except ValueError as exc:
                    raise ActionRejected(
                        f"参数 {pid} 日期格式应为 YYYY-MM-DD：{exc}") from exc
            elif ptype == "integer" and not isinstance(value, int):
                raise ActionRejected(f"参数 {pid} 必须是整数：{value!r}")
            elif ptype == "number" and not isinstance(value, (int, float)):
                raise ActionRejected(f"参数 {pid} 必须是数字：{value!r}")
            elif ptype == "boolean" and not isinstance(value, bool):
                raise ActionRejected(f"参数 {pid} 必须是布尔值：{value!r}")
        return ctx

    def _linked_object(self, target, object_type):
        """为规则绑定找关联对象（最小版）：同名字段值相等即视为关联，
        命中字段最多者胜、并列取首个；找不到返回 None（求值时 fail-closed）。
        例：采购订单.supplier_code == 供应商.supplier_code。"""
        best, best_score = None, 0
        for cand in self.objects.get(object_type, []):
            score = sum(1 for k, v in target.items()
                        if v is not None and cand.get(k) == v)
            if score > best_score:
                best, best_score = cand, score
        return best

    def _rule_context(self, action, target, params_ctx, rule):
        """按规则 bindings 动态组装求值上下文：别名根 -> 对象。

        绑定 object_type == 动作 target_type 的别名指向目标对象（附推导
        字段 reschedule_days）；其他类型按同名字段关联查找。另固定提供
        target / <target_type> / params 三个根，供 edit_ops value_expr 用。
        """
        target_ctx = dict(target)
        if "reschedule_days" in params_ctx:
            target_ctx["reschedule_days"] = params_ctx["reschedule_days"]
        context = {"target": target_ctx,
                   action["target_type"]: target_ctx,
                   "params": params_ctx}
        if "_transfer" in params_ctx:
            # 样例③：transfer.* 含服务端现算的 source_available/dest_gap
            context["transfer"] = dict(params_ctx["_transfer"])
        for binding in (rule or {}).get("bindings", []):
            alias = binding.get("alias", "")
            root = alias.split(".")[0] if alias else ""
            if not root or root in context:
                continue
            otype = binding.get("object_type")
            if otype == action["target_type"]:
                context[root] = target_ctx
            elif otype:
                linked = self._linked_object(target, otype)
                if linked is not None:
                    context[root] = dict(linked)
        return context

    def _derive_params_ctx(self, action, target, params, params_ctx):
        """动作参数推导（服务端现算，覆盖前端同名字段）：
        改期 reschedule_days；调拨 source_available/dest_gap。"""
        if params.get("new_date") and target.get("promise_date"):
            try:
                params_ctx["reschedule_days"] = (
                    date.fromisoformat(str(params["new_date"]))
                    - date.fromisoformat(str(target["promise_date"]))
                ).days
            except ValueError:
                pass  # 日期格式已在参数校验拦截；目标日期异常则不推导
        if action["id"] == "execute_transfer":
            ctx, _src, _dst = self._transfer_execution_context(target)
            params_ctx["_transfer"] = ctx
            params_ctx["source_available"] = ctx["source_available"]
            params_ctx["dest_gap"] = ctx["dest_gap"]
        return params_ctx

    def _check_submission_criteria(self, action, target, params_ctx):
        """逐条真查 submission_criteria：全部为真才放行。

        规则缺失、表达式无法求值（缺字段/缺关联对象）、结果为假，
        一律拒绝并带 rule_id/prose/投影/上下文详情（fail-closed，
        不静默放行）。返回 [{rule_id, ok}] 供结果与审计引用。
        """
        results = []
        for criteria in action.get("submission_criteria", []):
            ref = str(criteria)
            rule_id = ref[len("rule:"):] if ref.startswith("rule:") else ref
            rule = self.rule(rule_id)
            if rule is None:
                raise ActionRejected(
                    f"动作「{action.get('display_name', action['id'])}」的"
                    f"提交条件引用的规则 {rule_id} 不在已发布定义中，"
                    "拒绝执行（请在配置面恢复规则并发布）。",
                    detail={"rule_id": rule_id})
            context = self._rule_context(action, target, params_ctx, rule)
            try:
                allowed = bool(rule_engine.evaluate(rule["expression"], context))
            except rule_engine.ExpressionError as exc:
                raise ActionRejected(
                    f"提交条件规则 {rule_id} 无法求值，拒绝执行：{exc}",
                    detail={"rule_id": rule_id, "prose_zh": rule.get("prose_zh"),
                            "expression": rule["expression"],
                            "projection_zh": rule_engine.chinese_projection(rule),
                            "context": context}) from exc
            results.append({"rule_id": rule_id, "ok": allowed})
            if not allowed:
                extra = ""
                if "reschedule_days" in params_ctx:
                    extra = (f"（本次改期 {params_ctx['reschedule_days']} 天，"
                             f"订单状态 {target.get('status')}）")
                raise ActionRejected(
                    f"动作被提交条件规则拒绝：{rule.get('prose_zh', rule_id)}"
                    + extra,
                    detail={"rule_id": rule_id, "prose_zh": rule.get("prose_zh"),
                            "expression": rule["expression"],
                            "projection_zh": rule_engine.chinese_projection(rule),
                            "context": context})
        return results

    @staticmethod
    def _when_matches(when, obj):
        if not when:
            return True
        value = obj.get(when["property"])
        if "in" in when:
            return value in when["in"]
        if "not_in" in when:
            return value not in when["not_in"]
        if "equals" in when:
            return value == when["equals"]
        return value != when["not_equals"]

    def _apply_edit_ops(self, action, target, params_ctx):
        """在副本上顺序执行 edit_ops，成功后才写回目标（拒绝不留半成品）。
        返回字段级 changes {property: {from, to}}（含 when 未命中时
        from==to 的触及字段，与旧三动作审计形状一致）。"""
        ops = self._edit_ops_for(action)
        context = self._rule_context(action, target, params_ctx, None)
        working = dict(target)
        before = {}
        for op in ops:
            prop = op["property"]
            before.setdefault(prop, target.get(prop))
            if not self._when_matches(op.get("when"), working):
                continue
            if "value" in op:
                value = copy.deepcopy(op["value"])
            elif "value_from_param" in op:
                pname = op["value_from_param"]
                if pname not in params_ctx:
                    raise ActionRejected(
                        f"edit_ops 引用的参数 {pname} 未提供，拒绝执行")
                value = params_ctx[pname]
            else:
                context["target"] = dict(working)
                context[action["target_type"]] = context["target"]
                try:
                    value = rule_engine.evaluate(op["value_expr"], context)
                except rule_engine.ExpressionError as exc:
                    raise ActionRejected(
                        f"edit_ops value_expr 无法求值，拒绝执行：{exc}"
                    ) from exc
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if "min" in op:
                    value = max(op["min"], value)
                if "max" in op:
                    value = min(op["max"], value)
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
            working[prop] = value
        changes = {k: {"from": before[k], "to": working.get(k)}
                   for k in before}
        target.update(working)
        return changes

    # -------------------------------------------------- P0-5 守卫
    # 旧版本定义没有 cumulative_limit / state_machine 时的兼容默认
    # （与种子定义等价），新定义以声明为准。
    _LEGACY_CUMULATIVE = {"reschedule_po": {
        "property": "promise_date", "max_days": 7,
        "approval_param": "approval_by"}}
    _LEGACY_STATE_MACHINE = {"purchase_order": {
        "property": "status",
        "transitions": {
            "open": ["expediting", "rescheduled", "escalated"],
            "expediting": ["expediting", "rescheduled", "escalated"],
            "rescheduled": ["rescheduled", "escalated"],
            "escalated": ["escalated", "rescheduled"],
            "frozen": [],
        }}}

    @staticmethod
    def _idempotency_fingerprint(action_id, target_id, actor, params):
        payload = {"action": action_id, "target": str(target_id),
                   "actor": actor,
                   "params": {k: v for k, v in params.items()
                              if k != "idempotency_key"}}
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _check_cumulative_limit(self, action, target_id, target,
                                params, params_ctx, actor):
        """改期累计上限（P0-5）：以首次改期前的原始日期为基准累计，
        多次小改期不能绕过单次上限；超限须审批人（异于操作者）放行。
        返回审计备注（无累计配置或未超限时为空串）。"""
        config = action.get("cumulative_limit") or \
            self._LEGACY_CUMULATIVE.get(action["id"])
        if not config or "reschedule_days" not in params_ctx:
            return ""
        prop = config.get("property", "promise_date")
        max_days = config.get("max_days", 7)
        original = target.get(prop)
        for edit in self.edits:  # edits 按时间序，首条改期的 from 即原始值
            if (edit["action"] == action["id"]
                    and str(edit["target"]) == str(target_id)
                    and prop in (edit.get("changes") or {})):
                original = edit["changes"][prop].get("from", original)
                break
        try:
            cumulative = (date.fromisoformat(str(params["new_date"]))
                          - date.fromisoformat(str(original))).days
        except (KeyError, ValueError):
            return ""
        params_ctx["cumulative_reschedule_days"] = cumulative
        if cumulative <= max_days:
            return ""
        approval = params.get(config.get("approval_param", "approval_by"))
        if not approval or str(approval) == str(actor):
            raise ActionRejected(
                f"改期累计已达 {cumulative} 天（原始交期 {original} 起算），"
                f"超过累计上限 {max_days} 天，多次小改期不能绕过单次上限；"
                "须采购经理审批：请提供 approval_by（审批人，须异于操作者）"
                "后重试。")
        return f"累计改期 {cumulative} 天超上限 {max_days} 天，经 {approval} 审批放行"

    def _check_state_machine(self, type_def, target_type, before, after):
        """状态机校验（P0-5）：非法状态转换在提交前拒绝。"""
        config = (type_def or {}).get("state_machine") or \
            self._LEGACY_STATE_MACHINE.get(target_type)
        if not config:
            return
        prop = config.get("property", "status")
        transitions = config.get("transitions") or {}
        current, nxt = before.get(prop), after.get(prop)
        if current not in transitions:
            raise ActionRejected(
                f"对象当前{prop}={current!r} 不在状态机定义内，拒绝执行"
                "（请先修正数据或状态机定义）。")
        if nxt != current and nxt not in transitions[current]:
            raise ActionRejected(
                f"非法状态转换：{current} → {nxt} 不在状态机允许的转换内"
                f"（{current} 只能转到 {transitions[current] or '无（终态）'}），"
                "拒绝执行。")

    # -------------------------------------------------- 沙箱函数执行
    @staticmethod
    def _validate_edit_value(prop_def, value, where):
        prop_type = prop_def.get("type", "string")
        if value is None:
            return
        if prop_type == "boolean" and not isinstance(value, bool):
            raise ActionRejected(f"{where} 须为 boolean：{value!r}")
        if prop_type == "integer" and (
                isinstance(value, bool) or not isinstance(value, int)):
            raise ActionRejected(f"{where} 须为 integer：{value!r}")
        if prop_type == "number" and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))):
            raise ActionRejected(f"{where} 须为 number：{value!r}")
        if prop_type in ("string", "date", "datetime", "enum") \
                and not isinstance(value, str):
            raise ActionRejected(f"{where} 须为 string：{value!r}")
        if prop_type == "enum" and prop_def.get("enum_values") \
                and value not in prop_def["enum_values"]:
            raise ActionRejected(
                f"{where} 不在枚举内：{value!r}"
                f"（允许 {prop_def['enum_values']}）")
        if prop_type == "date":
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ActionRejected(
                    f"{where} 须为 YYYY-MM-DD 日期：{value!r}") from None

    def _run_function_edits(self, definition, action, target_type,
                            target, params_ctx, actor):
        """跑沙箱函数并整批校验 edit 集，返回 (target_changes,
        extra_objects, meta, result)。任一 edit 不合法整批拒绝。"""
        ctx = {
            "target": copy.deepcopy(target),
            "target_type": target_type,
            "inputs": self._derived_inputs(definition, target),
            "params": {k: v for k, v in params_ctx.items()
                       if isinstance(v, (str, int, float, bool, type(None)))},
            "as_of": self.scenario_date,
            "definition_version": self.published_version_id,
        }
        try:
            result, meta = function_runtime.run_function(
                definition, ctx, actor=actor)
        except function_runtime.FunctionError as exc:
            raise ActionRejected(str(exc),
                                 detail={"function_id": definition.get("id"),
                                         "kind": exc.kind}) from exc
        edits = result.get("edits")
        if not isinstance(edits, list):
            raise ActionRejected("函数必须返回 edits 数组",
                                 detail={"function_id": definition.get("id")})
        if len(edits) > function_runtime.MAX_EDITS:
            raise ActionRejected(
                f"函数 edit 集超过上限 {function_runtime.MAX_EDITS} 条"
                f"（{len(edits)}），整批拒绝")
        whitelist = {}
        for spec in definition.get("edit_targets") or []:
            if isinstance(spec, dict):
                whitelist[spec.get("object_type")] = \
                    set(spec.get("properties") or [])
        grouped = {}
        for i, edit in enumerate(edits):
            where = f"函数 edit[{i}]"
            if not isinstance(edit, dict):
                raise ActionRejected(f"{where} 必须是对象")
            edit_type = edit.get("object_type") or target_type
            object_id = edit.get("object_id")
            prop = edit.get("property")
            if object_id is None or not prop or "value" not in edit:
                raise ActionRejected(
                    f"{where} 须含 object_id/property/value")
            if edit_type != target_type and edit_type not in whitelist:
                raise ActionRejected(
                    f"{where} 类型 {edit_type} 不在目标/声明联动类型内，"
                    "整批拒绝")
            if edit_type not in whitelist:
                raise ActionRejected(
                    f"{where} 类型 {edit_type} 未在 edit_targets 声明，"
                    "整批拒绝")
            if prop not in whitelist[edit_type]:
                raise ActionRejected(
                    f"{where} 属性 {prop} 不在 {edit_type} 白名单内，"
                    "整批拒绝")
            type_def = self.object_type(edit_type)
            if type_def is None or type_def.get("readonly"):
                raise ActionRejected(
                    f"{where} 类型 {edit_type} 不存在或只读，整批拒绝")
            prop_def = next((p for p in type_def.get("properties") or []
                             if p.get("id") == prop), None)
            if prop_def is None:
                raise ActionRejected(
                    f"{where} 属性 {prop} 不属于 {edit_type}，整批拒绝")
            self._validate_edit_value(prop_def, edit["value"],
                                      f"{where} {edit_type}.{prop}")
            grouped.setdefault((edit_type, str(object_id)), []).append(
                (prop, edit["value"]))
        target_changes = {}
        extra_objects = []
        target_pk = str(target.get(
            (self.object_type(target_type) or {}).get("primary_key")))
        for (edit_type, object_id), prop_edits in grouped.items():
            type_def = self.object_type(edit_type)
            found = self.get_object(edit_type, object_id)
            if found is None:
                raise ActionRejected(
                    f"函数 edit 目标不存在：{edit_type}/{object_id}，"
                    "整批拒绝")
            after = copy.deepcopy(found)
            changes = {}
            for prop, value in prop_edits:
                changes[prop] = {"from": copy.deepcopy(found.get(prop)),
                                 "to": copy.deepcopy(value)}
                after[prop] = copy.deepcopy(value)
            self._check_state_machine(type_def, edit_type, found, after)
            if edit_type == target_type and object_id == target_pk:
                target.clear()
                target.update(after)
                target_changes = changes
            else:
                extra_objects.append((edit_type, after, {
                    f"{edit_type}[{object_id}].{prop}": change
                    for prop, change in changes.items()}))
        meta = {**meta, "edit_count": len(edits)}
        return target_changes, extra_objects, meta, result

    def _function_for_action(self, action):
        definition = self.function_definition(action.get("function_ref"))
        if definition is None:
            raise ActionRejected(
                f"动作 {action['id']} 引用的函数未发布："
                f"{action.get('function_ref')}，拒绝执行")
        return definition

    def try_function(self, definition, target_type, target_id,
                     params=None, actor="demo-user"):
        """试跑函数（草稿或已发布声明）：只回提议，不落库、不写审计。"""
        with self._lock:
            definition = self._normalize_function(definition)
            type_def = self.object_type(target_type)
            if type_def is None:
                raise NotFoundError(f"对象类型不存在：{target_type}")
            found = self.get_object(target_type, target_id)
            if found is None:
                raise NotFoundError(f"对象不存在：{target_type}/{target_id}")
            target = copy.deepcopy(found)
            action = {"id": f"try:{definition['id']}",
                      "target_type": target_type, "parameters": []}
            changes, extra, meta, result = self._run_function_edits(
                definition, action, target_type, target, params or {},
                actor)
            edits = [{"object_type": target_type, "object_id": target_id,
                      "property": prop, "from": c["from"], "to": c["to"]}
                     for prop, c in changes.items()]
            for edit_type, _after, extra_changes in extra:
                for key, c in extra_changes.items():
                    edits.append({"object_type": edit_type,
                                  "property": key.rsplit(".", 1)[-1],
                                  "from": c["from"], "to": c["to"]})
            return {"ok": True, "dry_run": True, "edits": edits,
                    "message": str(result.get("message") or "")[:500],
                    "breakdown": result.get("breakdown"),
                    "function": meta}

    def propose_action(self, action_id, target_id, params=None,
                       actor="demo-user"):
        """动作提议（dry-run）：走完整守卫链但不落库、不写审计。"""
        with self._lock:
            action = self.action_type(action_id)
            if action is None:
                raise NotFoundError(f"动作不存在：{action_id}")
            target_type = action.get("target_type")
            type_def = self.object_type(target_type)
            if type_def is None or type_def.get("readonly"):
                raise ActionRejected(
                    f"动作 {action_id} 目标类型不可写：{target_type}")
            found = self.get_object(target_type, target_id)
            if found is None:
                raise NotFoundError(f"对象不存在：{target_type}/{target_id}")
            target = copy.deepcopy(found)
            params_ctx = self._validate_params(action, params or {})
            self._derive_params_ctx(action, target, params or {}, params_ctx)
            criteria = self._check_submission_criteria(
                action, target, params_ctx)
            self._check_cumulative_limit(action, target_id, target,
                                         params or {}, params_ctx, actor)
            function_meta = None
            if action.get("function_ref"):
                definition = self._function_for_action(action)
                changes, extra, function_meta, result = \
                    self._run_function_edits(
                        definition, action, target_type, target,
                        params_ctx, actor)
                message = str(result.get("message") or "")[:500]
            else:
                changes = self._apply_edit_ops(action, target, params_ctx)
                extra, message = [], ""
                self._check_state_machine(type_def, target_type, found,
                                          target)
            edits = [{"object_type": target_type, "object_id": target_id,
                      "property": prop, "from": c["from"], "to": c["to"]}
                     for prop, c in changes.items()]
            for edit_type, _after, extra_changes in extra:
                for key, c in extra_changes.items():
                    edits.append({"object_type": edit_type,
                                  "property": key.rsplit(".", 1)[-1],
                                  "from": c["from"], "to": c["to"]})
            return {"ok": True, "dry_run": True, "action": action_id,
                    "target_type": target_type, "edits": edits,
                    "submission_criteria": criteria, "message": message,
                    "function": function_meta}

    def apply_action(self, action_id, target_id, params=None, actor="demo-user"):
        """唯一写入口，按已发布动作定义执行：
        查定义 -> 按 target_type 找目标（只读拦截）-> 参数校验 ->
        submission_criteria 逐条真查 -> edit_ops 声明式编辑 ->
        edits+审计。拒绝也写审计（outcome=rejected、不写 edits）。"""
        with self._lock:
            params = params or {}
            idem_key = params.get("idempotency_key")
            idem = None
            extra_objects = []
            transfer_summary = None
            function_meta = None
            function_message = ""
            try:
                if idem_key is not None:
                    if not isinstance(idem_key, str) or not idem_key.strip():
                        raise ActionRejected(
                            "idempotency_key 须为非空字符串。")
                    fingerprint = self._idempotency_fingerprint(
                        action_id, target_id, actor, params)
                    existing = self.db.get_idempotency(idem_key)
                    if existing is not None:
                        if existing["fingerprint"] != fingerprint:
                            raise ActionRejected(
                                f"幂等键冲突：{idem_key} 已用于不同的"
                                "动作/目标/参数，拒绝执行（请换新键）。")
                        return {**existing["result"],
                                "idempotent_replay": True}
                    idem = (idem_key, fingerprint)
                action = self.action_type(action_id)
                if action is None:
                    raise ActionRejected(f"动作不存在：{action_id}")
                target_type = action.get("target_type")
                type_def = self.object_type(target_type)
                if type_def is None:
                    raise ActionRejected(
                        f"动作 {action_id} 的 target_type 不存在："
                        f"{target_type}，拒绝执行（请修正定义并重新发布）")
                if type_def.get("readonly"):
                    raise ActionRejected(
                        f"动作 {action_id} 的目标类型 {target_type}"
                        f"（{type_def.get('display_name', target_type)}）"
                        "是只读对象，不能执行动作，拒绝。")
                found = self.get_object(target_type, target_id)
                if found is None:
                    raise ActionRejected(
                        f"{type_def.get('display_name', target_type)}不存在："
                        f"{target_id}（动作 {action_id} 的 target_type="
                        f"{target_type}，请确认目标 id 属于该类型）")
                # 在副本上计算，事务提交成功后才换入内存（P0-4）
                target = copy.deepcopy(found)
                params_ctx = self._validate_params(action, params)
                # 服务端推导（reschedule_days / 调拨现算快照），
                # 覆盖前端同名字段，防伪造 source_available/dest_gap
                self._derive_params_ctx(action, target, params, params_ctx)
                criteria = self._check_submission_criteria(
                    action, target, params_ctx)
                approval_note = self._check_cumulative_limit(
                    action, target_id, target, params, params_ctx, actor)
                if action.get("function_ref"):
                    if action.get("edit_ops"):
                        raise ActionRejected(
                            f"动作 {action_id} function_ref 与 edit_ops "
                            "只能二选一，拒绝执行")
                    definition = self._function_for_action(action)
                    changes, function_extra, function_meta, fn_result = \
                        self._run_function_edits(
                            definition, action, target_type, target,
                            params_ctx, actor)
                    extra_objects.extend(function_extra)
                    function_message = str(
                        fn_result.get("message") or "")[:500]
                else:
                    changes = self._apply_edit_ops(action, target,
                                                   params_ctx)
                    self._check_state_machine(type_def, target_type, found,
                                              target)
                if action_id == "execute_transfer":
                    # 落库前在同一把锁内按当前库存再校验一遍：
                    # 现算值与规则校验时不一致说明库存已变，拒绝重来
                    ctx, source, dest = \
                        self._transfer_execution_context(found)
                    if (ctx["source_available"]
                            != params_ctx["source_available"]
                            or ctx["dest_gap"] != params_ctx["dest_gap"]):
                        raise ActionRejected(
                            "调拨校验后库存已变化，请刷新后重新执行")
                    qty = found["qty"]
                    new_source = {**source,
                                  "available_qty":
                                  source["available_qty"] - qty}
                    new_dest = {**dest,
                                "available_qty":
                                dest["available_qty"] + qty}
                    extra_objects = [
                        ("inventory", new_source,
                         {f"source_inventory[{source['inventory_id']}]"
                          ".available_qty":
                          {"from": source["available_qty"],
                           "to": new_source["available_qty"]}}),
                        ("inventory", new_dest,
                         {f"dest_inventory[{dest['inventory_id']}]"
                          ".available_qty":
                          {"from": dest["available_qty"],
                           "to": new_dest["available_qty"]}}),
                    ]
                    transfer_summary = {
                        "transfer_no": found["transfer_no"],
                        "material_code": found["material_code"],
                        "from_warehouse": found["from_warehouse"],
                        "to_warehouse": found["to_warehouse"],
                        "qty": qty,
                        "source_available_before":
                        source["available_qty"],
                        "source_available_after":
                        new_source["available_qty"],
                        "dest_available_before": dest["available_qty"],
                        "dest_available_after": new_dest["available_qty"],
                        "dest_gap_before": ctx["dest_gap"],
                    }
            except ActionRejected as exc:
                self._write_audit(action_id, target_id, actor, "rejected", {},
                                  rule_ref=exc.detail.get("rule_id"),
                                  message=str(exc))
                raise
            except Exception as exc:
                wrapped = ActionRejected(f"动作执行失败：{exc}")
                try:
                    self._write_audit(action_id, target_id, actor,
                                      "rejected", {}, message=str(wrapped))
                except Exception:
                    pass
                raise wrapped from exc
            rule_ref = criteria[0]["rule_id"] if criteria else None
            result = {"ok": True, "action": action_id,
                      "target_type": target_type,
                      "submission_criteria": criteria}
            # 升级标注（判定规则，非门禁）：escalation_required 命中与否
            # 只标注不拦截，人工可主动升级；若配置者把它加进
            # submission_criteria，则按门禁真查（见 _check_submission_criteria）。
            if action_id == "escalate_po":
                rule = self.rule("escalation_required")
                required = False
                if rule is not None:
                    ctx = self._rule_context(action, target, params_ctx, rule)
                    try:
                        required = bool(rule_engine.evaluate(
                            rule["expression"], ctx))
                    except rule_engine.ExpressionError:
                        required = False
                result["escalation_required_by_rule"] = required
                if rule_ref is None and rule is not None:
                    rule_ref = rule["id"]
            if transfer_summary:
                result["transfer"] = transfer_summary
            if function_meta:
                result["function"] = function_meta
            display = action.get("display_name", action_id)
            message = f"{target_id} 已执行{display}"
            if function_meta:
                message += (
                    f"（函数 {function_meta['function_id']} "
                    f"sha256:{function_meta['source_sha256'][:12]} "
                    f"input:{function_meta['input_sha256'][:12]} "
                    f"{function_meta['duration_ms']}ms "
                    f"edits:{function_meta['edit_count']}）")
                if function_message:
                    message += f"：{function_message}"
            if transfer_summary:
                message += (
                    f"：{transfer_summary['material_code']} "
                    f"{transfer_summary['from_warehouse']}"
                    f"({transfer_summary['source_available_before']}"
                    f"->{transfer_summary['source_available_after']})"
                    f" -> {transfer_summary['to_warehouse']}"
                    f"({transfer_summary['dest_available_before']}"
                    f"->{transfer_summary['dest_available_after']})"
                    f" x{transfer_summary['qty']}")
            if criteria:
                message += "（提交条件 " + "、".join(
                    c["rule_id"] for c in criteria) + " 通过）"
            if approval_note:
                message += f"（{approval_note}）"
            try:
                audit = self._commit_action(
                    action_id, target_type, target, actor, changes,
                    rule_ref, message, idempotency=idem,
                    result_template=dict(result),
                    extra_objects=extra_objects)
            except Exception as exc:
                # 提交失败：事务已回滚、内存未换入（P0-4）；包装成可读拒绝
                wrapped = ActionRejected(f"动作执行失败：{exc}")
                try:
                    self._write_audit(action_id, target_id, actor,
                                      "rejected", {}, message=str(wrapped))
                except Exception:
                    pass  # 审计本身落库失败时不掩盖原错误
                raise wrapped from exc
            result.update({"object": copy.deepcopy(target), "audit": audit,
                           "message": message})
            return result

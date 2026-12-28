"""运行态存储与动作引擎（MVP：SQLite 持久化 + 定义草稿/发布/回滚）。

一条业务线从头到尾（对照 examples/supply-chain/ 三个 JSON 读）：
  seed.json 种子数据（虚构的供应商/物料/采购订单…）
    -> ontology.json 本体定义（对象/属性/链接 + 对象↔表/字段映射）
    -> rules.json 规则三联体（语文原文 + 表达式 + 字段绑定）
    -> 本模块动作引擎：催交/改期/升级，改期先过规则、超限拒绝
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

import copy
import json
import threading
from datetime import date
from pathlib import Path

from . import functions, rules as rule_engine
from .db import Database, now_iso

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
            self.db.wipe()
            self.db.seed(_load("ontology.json"), _load("rules.json")["rules"],
                         _load("seed.json"))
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

    def _derived_for_po(self, po):
        """派生函数结果（functions.py）：风险分+拆解、齐套率+拆解。"""
        supplier = self._find("supplier", "supplier_code", po.get("supplier_code"))
        inventory = self._find("inventory", "material_code", po.get("material_code"))
        receipts = self._find("receipt", "po_no", po.get("po_no"))
        risk = functions.delay_risk_score(
            po, supplier[0] if supplier else None, inventory, receipts)
        kit = functions.kit_rate(po, inventory, receipts)
        return {"delay_risk_score": risk["score"], "risk_factors": risk["factors"],
                "kit_rate": kit["rate"], "kit_breakdown": kit["breakdown"]}

    def object_detail(self, type_id, pk_value):
        """对象详情 + 沿链接能看到的关联对象（用户面“看关系”）。"""
        with self._lock:
            obj = self.get_object(type_id, pk_value)
            if obj is None:
                return None
            linked = {}
            if type_id == "purchase_order":
                linked["supplier"] = self._find("supplier", "supplier_code",
                                                obj["supplier_code"])
                linked["material"] = self._find("material", "material_code",
                                                obj["material_code"])
                linked["receipts"] = self._find("receipt", "po_no", obj["po_no"])
                linked["inventory"] = self._find("inventory", "material_code",
                                                 obj["material_code"])
                so_nos = [a["so_no"] for a in self.allocations
                          if a["po_no"] == obj["po_no"]]
                linked["customer_orders"] = [
                    o for o in self.objects.get("customer_order", [])
                    if o["so_no"] in so_nos]
            elif type_id == "supplier":
                linked["purchase_orders"] = self._find(
                    "purchase_order", "supplier_code", obj["supplier_code"])
            elif type_id == "material":
                linked["inventory"] = self._find("inventory", "material_code",
                                                 obj["material_code"])
                linked["purchase_orders"] = self._find(
                    "purchase_order", "material_code", obj["material_code"])
            detail = {"object_type": type_id, "object": copy.deepcopy(obj),
                      "linked": copy.deepcopy(linked)}
            if type_id == "purchase_order":
                detail["derived"] = self._derived_for_po(obj)
            return detail

    # ---------------------------------------------------------- 规则试跑（已发布版）
    def rule_view(self, rule):
        view = copy.deepcopy(rule)
        view["projection_zh"] = (rule_engine.chinese_projection(rule)
                                 if rule.get("expression") else "")
        view["engine"] = rule_engine.ENGINE
        return view

    def try_rule(self, rule_id, context):
        with self._lock:
            rule = self.rule(rule_id)
            if rule is None:
                raise ActionRejected(f"规则不存在：{rule_id}")
            result = rule_engine.evaluate(rule["expression"], context)
            return {"rule_id": rule_id, "expression": rule["expression"],
                    "projection_zh": rule_engine.chinese_projection(rule),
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

    def _save_draft(self):
        self.db.save_draft(self._draft_ontology, self._draft_rules)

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
        backing = ot.setdefault("backing", {})
        backing.setdefault("tables", [])
        backing.setdefault("joins", [])
        backing.setdefault("conflict_policy", "user_edits_win")
        return ot

    @staticmethod
    def _normalize_link_type(link):
        if not isinstance(link, dict) or not link.get("id"):
            raise ValidationError("link_type 必须包含 id")
        for side in ("from", "to"):
            if not (link.get(side) or {}).get("type"):
                raise ValidationError(f"link_type.{side}.type 不能为空")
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
        rule.setdefault("kind", "validation")
        rule.setdefault("status", "draft")
        return rule

    def add_draft_object_type(self, object_type):
        with self._lock:
            ot = self._normalize_object_type(object_type)
            if any(o["id"] == ot["id"] for o in self._draft_ontology["object_types"]):
                raise ValidationError(f"对象类型 id 重复：{ot['id']}")
            self._draft_ontology["object_types"].append(ot)
            self._save_draft()
            return {"ok": True, "object_type": copy.deepcopy(ot),
                    "draft_dirty": self.draft_dirty()}

    def update_draft_object_type(self, type_id, object_type):
        with self._lock:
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
        with self._lock:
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
        with self._lock:
            link = self._normalize_link_type(link_type)
            if any(l["id"] == link["id"] for l in self._draft_ontology["link_types"]):
                raise ValidationError(f"链接类型 id 重复：{link['id']}")
            self._draft_ontology["link_types"].append(link)
            self._save_draft()
            return {"ok": True, "link_type": copy.deepcopy(link),
                    "draft_dirty": self.draft_dirty()}

    def delete_draft_link_type(self, link_id):
        with self._lock:
            links = self._draft_ontology["link_types"]
            if not any(l["id"] == link_id for l in links):
                raise NotFoundError(f"草稿中链接类型不存在：{link_id}")
            self._draft_ontology["link_types"] = [
                l for l in links if l["id"] != link_id]
            self._save_draft()
            return {"ok": True, "deleted": link_id,
                    "draft_dirty": self.draft_dirty()}

    def add_draft_rule(self, rule):
        with self._lock:
            rule = self._normalize_rule(rule)
            if any(r["id"] == rule["id"] for r in self._draft_rules):
                raise ValidationError(f"规则 id 重复：{rule['id']}")
            self._draft_rules.append(rule)
            self._save_draft()
            return {"ok": True, "rule": self.rule_view(rule),
                    "draft_dirty": self.draft_dirty()}

    def update_draft_rule(self, rule_id, rule):
        with self._lock:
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
        with self._lock:
            if not any(r["id"] == rule_id for r in self._draft_rules):
                raise NotFoundError(f"草稿中规则不存在：{rule_id}")
            self._draft_rules = [r for r in self._draft_rules if r["id"] != rule_id]
            self._save_draft()
            return {"ok": True, "deleted": rule_id,
                    "draft_dirty": self.draft_dirty()}

    def update_draft_action_type(self, action_id, action_type):
        """只改草稿里的动作定义（展示/参数/提交条件引用）。

        注意：执行逻辑仍是内置三动作（催交/改期/升级，见 apply_action），
        改定义不会生成新执行逻辑；submission_criteria 引用的规则在发布时
        校验存在，改期动作实际执行的仍是 reschedule_within_7d 规则。
        """
        with self._lock:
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

    # ---------------------------------------------------------- 发布/回滚
    def validate_draft(self):
        """发布前校验，返回错误清单（空 = 可发布）。草稿期允许暂时不一致，
        发布这一关把住：链接两端类型存在、规则表达式合法、id 唯一、
        动作提交条件引用的规则与目标类型存在。"""
        errors = []
        ontology, rules = self._draft_ontology, self._draft_rules
        type_ids = [o.get("id") for o in ontology.get("object_types", [])]
        for tid in sorted({t for t in type_ids if type_ids.count(t) > 1}):
            errors.append(f"对象类型 id 重复：{tid}")
        if any(not t for t in type_ids):
            errors.append("存在缺少 id 的对象类型")
        type_set = set(type_ids)
        link_ids = [l.get("id") for l in ontology.get("link_types", [])]
        for lid in sorted({l for l in link_ids if link_ids.count(l) > 1}):
            errors.append(f"链接类型 id 重复：{lid}")
        for link in ontology.get("link_types", []):
            for side in ("from", "to"):
                ref = (link.get(side) or {}).get("type")
                if ref not in type_set:
                    errors.append(
                        f"链接 {link.get('id')} 的 {side} 端引用了不存在的"
                        f"对象类型：{ref}")
        rule_ids = [r.get("id") for r in rules]
        for rid in sorted({r for r in rule_ids if rule_ids.count(r) > 1}):
            errors.append(f"规则 id 重复：{rid}")
        for rule in rules:
            diag = rule_engine.validate(rule.get("expression", ""))
            if not diag["ok"]:
                errors.append(f"规则 {rule.get('id')} 表达式不合法："
                              + "；".join(diag["errors"]))
        rule_set = set(rule_ids)
        for action in ontology.get("action_types", []):
            if action.get("target_type") not in type_set:
                errors.append(f"动作 {action.get('id')} 的目标类型不存在："
                              f"{action.get('target_type')}")
            for criteria in action.get("submission_criteria", []):
                ref = str(criteria)
                ref_id = ref[len("rule:"):] if ref.startswith("rule:") else ref
                if ref_id not in rule_set:
                    errors.append(f"动作 {action.get('id')} 的提交条件引用了"
                                  f"不存在的规则：{criteria}")
        return errors

    def publish(self, note=""):
        with self._lock:
            errors = self.validate_draft()
            if errors:
                raise ValidationError("发布校验失败，未发布", errors)
            version_id = self.db.publish(self._draft_ontology, self._draft_rules,
                                         note or "")
            self._reload()
            version = next(v for v in self.db.list_versions()
                           if v["id"] == version_id)
            return {"ok": True, "published_version_id": version_id,
                    "version": version, "draft_dirty": False,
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
    def _write_audit(self, action_id, target_id, actor, outcome, changes,
                     rule_ref=None, message=""):
        at = now_iso()
        with self.db.conn:  # 审计单独落库；成功动作的 edits+对象在同一事务里
            seq = self.db.insert_audit(at, actor, action_id, target_id, outcome,
                                       changes, rule_ref, message)
        entry = {"seq": seq, "at": at, "actor": actor, "action": action_id,
                 "target": target_id, "outcome": outcome, "changes": changes,
                 "rule_ref": rule_ref, "message": message}
        self.audit.append(entry)
        return entry

    def _commit_action(self, action_id, po, actor, changes, rule_ref, message):
        """成功动作三件套同事务落库：对象变更 + edits + audit。"""
        at = now_iso()
        pk_field = self.object_type("purchase_order")["primary_key"]
        with self.db.conn:
            self.db.upsert_object("purchase_order", po[pk_field], po)
            edit_id = self.db.insert_edit(at, action_id, po["po_no"], actor,
                                          changes, rule_ref)
            seq = self.db.insert_audit(at, actor, action_id, po["po_no"],
                                       "applied", changes, rule_ref, message)
        self.edits.append({"id": edit_id, "at": at, "action": action_id,
                           "target": po["po_no"], "actor": actor,
                           "changes": changes, "rule_ref": rule_ref})
        entry = {"seq": seq, "at": at, "actor": actor, "action": action_id,
                 "target": po["po_no"], "outcome": "applied", "changes": changes,
                 "rule_ref": rule_ref, "message": message}
        self.audit.append(entry)
        return entry

    def apply_action(self, action_id, target_id, params=None, actor="demo-user"):
        """唯一写入口：参数校验 -> 规则（提交条件）-> 改状态 -> edits+审计。

        拒绝也写审计（outcome=rejected、不写 edits），让用户面能看到
        “为什么没改成”。执行逻辑是内置三动作；动作定义（草稿可改展示/
        参数/提交条件引用）不生成执行逻辑。
        """
        with self._lock:
            params = params or {}
            po = self.get_object("purchase_order", target_id)
            if po is None:
                raise ActionRejected(f"采购订单不存在：{target_id}")
            handler = {"expedite_po": self._expedite,
                       "reschedule_po": self._reschedule,
                       "escalate_po": self._escalate}.get(action_id)
            if handler is None:
                raise ActionRejected(f"动作不存在：{action_id}")
            try:
                return handler(po, params, actor)
            except ActionRejected as exc:
                self._write_audit(action_id, target_id, actor, "rejected", {},
                                  rule_ref=exc.detail.get("rule_id"),
                                  message=str(exc))
                raise

    def _expedite(self, po, params, actor):
        if po["status"] == "frozen":
            raise ActionRejected("已冻结订单不能催交，请先解冻（MVP 无解冻动作）。")
        before = {"status": po["status"], "expedite_count": po["expedite_count"]}
        po["expedite_count"] += 1
        if po["status"] not in ("escalated", "rescheduled"):
            po["status"] = "expediting"
        changes = {k: {"from": before[k], "to": po[k]} for k in before}
        audit = self._commit_action(
            "expedite_po", po, actor, changes, None,
            params.get("note") or "已催交供应商（MVP 模拟通知）")
        return {"ok": True, "action": "expedite_po", "object": copy.deepcopy(po),
                "audit": audit,
                "message": f"{po['po_no']} 已催交（第 {po['expedite_count']} 次）"}

    def _reschedule(self, po, params, actor):
        new_date_raw = params.get("new_date")
        if not new_date_raw:
            raise ActionRejected("改期必须提供 new_date（YYYY-MM-DD）。")
        try:
            new_date = date.fromisoformat(new_date_raw)
            current = date.fromisoformat(po["promise_date"])
        except ValueError as exc:
            raise ActionRejected(f"日期格式应为 YYYY-MM-DD：{exc}") from exc
        reschedule_days = (new_date - current).days
        rule = self.rule("reschedule_within_7d")
        if rule is None:
            raise ActionRejected("改期规则 reschedule_within_7d 不在已发布定义中，"
                                 "拒绝改期（请在配置面恢复规则并发布）。")
        context = {"order": {"reschedule_days": reschedule_days,
                             "status": po["status"]}}
        allowed = bool(rule_engine.evaluate(rule["expression"], context))
        if not allowed:
            raise ActionRejected(
                f"改期被规则拒绝：{rule['prose_zh']}"
                f"（本次改期 {reschedule_days} 天，订单状态 {po['status']}）",
                detail={"rule_id": rule["id"], "prose_zh": rule["prose_zh"],
                        "expression": rule["expression"],
                        "projection_zh": rule_engine.chinese_projection(rule),
                        "context": context})
        before = {"promise_date": po["promise_date"], "status": po["status"],
                  "delay_days": po["delay_days"]}
        po["promise_date"] = new_date.isoformat()
        po["status"] = "rescheduled"
        po["delay_days"] = max(0, po["delay_days"] - reschedule_days)
        changes = {k: {"from": before[k], "to": po[k]} for k in before}
        audit = self._commit_action(
            "reschedule_po", po, actor, changes, rule["id"],
            f"改期 {reschedule_days} 天，规则校验通过（MVP 模拟 webhook 回写 ERP）")
        return {"ok": True, "action": "reschedule_po",
                "object": copy.deepcopy(po), "audit": audit,
                "message": f"{po['po_no']} 已改期到 {po['promise_date']}"
                           f"（+{reschedule_days} 天，规则 {rule['id']} 通过）"}

    def _escalate(self, po, params, actor):
        supplier = self._find("supplier", "supplier_code", po["supplier_code"])
        rule = self.rule("escalation_required")
        required = bool(rule) and bool(supplier) and bool(rule_engine.evaluate(
            rule["expression"], {"order": po, "supplier": supplier[0]}))
        before = po["status"]
        po["status"] = "escalated"
        changes = {"status": {"from": before, "to": "escalated"}}
        audit = self._commit_action(
            "escalate_po", po, actor, changes, rule["id"] if rule else None,
            ((f"规则判定须升级：{rule['prose_zh']}" if required
              else "规则未强制升级，人工主动升级") + "（MVP 模拟通知采购经理）"))
        return {"ok": True, "action": "escalate_po", "object": copy.deepcopy(po),
                "audit": audit, "escalation_required_by_rule": required,
                "message": f"{po['po_no']} 已升级"
                           + ("（规则判定须升级）" if required
                              else "（人工主动升级）")}

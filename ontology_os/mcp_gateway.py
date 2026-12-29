"""MCP 出口工具层（最小版）：受控工具面，不接真实 MCP 传输。

设计见 docs/mcp-gateway.md。核心边界：
- 只见本体（对象/属性/链接/规则/动作），不见裸表：响应剥掉 backing/物理列。
- 只读工具可查对象、试跑规则；写类工具只能产动作提议，永不直接改数据。
  提议经审批后仍走 Store.apply_action 唯一写入口（本模块不执行动作）。
- token 按实体子集 scoped：工具级、对象/行级、列级三层过滤，默认拒绝。
- 未授权/跨角色/越 scope 调用被拒绝并记审计（denied 与业务 rejected 分开）。

零必填依赖：只用标准库 + 本仓 Store/rules/derived。
"""

import copy
import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import date

from . import derived as derived_props, rules as rule_engine

READ_TOOLS = ("describe_ontology", "query_objects", "get_object",
              "list_rules", "try_rule", "call_function")
MAX_LIMIT = 100
DEFAULT_LIMIT = 20


class GatewayDenied(Exception):
    """越权/未授权（审计 outcome=denied）。"""


class GatewayRejected(Exception):
    """业务拒绝：参数/提交条件不通过（审计 outcome=rejected）。"""

    def __init__(self, message, detail=None):
        super().__init__(message)
        self.detail = detail or {}


@dataclass
class Token:
    """scoped token 声明。object_types: {type_id: {read, properties, row_filter}}。

    properties 为 "*" 或属性 id 列表；row_filter 为 {属性: [允许值...]}。
    actions: {action_id: "propose"}（最小版写类只到提议，apply 不开放）。
    """

    subject: str
    client: str = "unknown-agent"
    tools: tuple = READ_TOOLS
    object_types: dict = field(default_factory=dict)
    actions: dict = field(default_factory=dict)
    rules: tuple = ()          # 可见规则 id；空 = 无可见规则（默认拒绝），全量须显式声明（"*"）
    role: str = "viewer"       # viewer / operator / approver / admin
    expires_at: float = None   # epoch 秒；None = 不过期（仅本地演示）

    def expired(self, now=None):
        return self.expires_at is not None and (now or time.time()) >= self.expires_at


def _digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class McpGateway:
    """工具层入口：call(token_value, tool_name, args) -> dict。

    tokens: {token 字符串: Token}。生产形态应存哈希并可吊销，见方案文档 §4；
    最小版内存注入，接口形态不变。
    """

    def __init__(self, store, tokens):
        self.store = store
        # 服务端只存 token 哈希（不透明 token 先行版，不等 OIDC）
        self.tokens = {hashlib.sha256(k.encode()).hexdigest(): v
                       for k, v in tokens.items()}
        self.audit = []        # 网关审计（读/写/拒绝/越权）；持久化为后续步
        self.proposals = {}    # proposal_id -> 提议记录（不落业务数据）
        self._idempotency = {}  # (actor, tool, key) -> (params_digest, proposal_id)

    # ---------------------------------------------------------- 认证与审计
    def _authenticate(self, token_value):
        digest = hashlib.sha256((token_value or "").encode()).hexdigest()
        token = self.tokens.get(digest)
        if token is None:
            raise GatewayDenied("未授权：token 无效")
        if token.expired():
            raise GatewayDenied("未授权：token 已过期")
        return token

    def _write_audit(self, token, tool, outcome, target=None, args=None,
                     message="", rule_ref=None, proposal_id=None,
                     result_summary=None):
        entry = {
            "seq": len(self.audit) + 1,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "actor": token.subject if token else None,
            "client": token.client if token else None,
            "tool": tool,
            "target": target,
            "params_digest": _digest(args or {}),
            "outcome": outcome,  # ok / rejected / denied / error
            "rule_ref": rule_ref,
            "proposal_id": proposal_id,
            # 与业务审计口径统一：definition_version 为写入时已发布定义版本
            "definition_version": self.store.published_version_id,
            "message": message,
            # 读审计只记摘要（范围/行数），不记内容全文；denied 只记 digest 防刷
            "result_summary": result_summary,
        }
        self.audit.append(entry)
        return entry

    # ---------------------------------------------------------- 权限过滤
    def _type_scope(self, token, type_id):
        scope = token.object_types.get(type_id)
        if not scope or not scope.get("read"):
            raise GatewayDenied(f"无权访问对象类型：{type_id}")
        return scope

    @staticmethod
    def _row_visible(scope, obj):
        for prop, allowed in (scope.get("row_filter") or {}).items():
            if obj.get(prop) not in allowed:
                return False
        return True

    @staticmethod
    def _project(scope, obj):
        props = scope.get("properties", "*")
        if props == "*":
            return copy.deepcopy(obj)
        return {k: copy.deepcopy(obj[k]) for k in props if k in obj}

    def _visible_objects(self, token, type_id):
        scope = self._type_scope(token, type_id)
        return scope, [o for o in self.store.objects.get(type_id, [])
                       if self._row_visible(scope, o)]

    # ---------------------------------------------------------- 工具面
    def list_tools(self, token_value):
        """tools/list：只返回 token 有权的工具，写工具按动作逐个生成。"""
        token = self._authenticate(token_value)
        tools = [t for t in READ_TOOLS if t in token.tools]
        tools += [f"action_{aid}" for aid in sorted(token.actions)
                  if f"action_{aid}" in token.tools or "propose_action" in token.tools]
        return tools

    def call(self, token_value, tool, args=None):
        args = args or {}
        token = None
        try:
            token = self._authenticate(token_value)
            if tool.startswith("action_"):
                if tool not in token.tools and "propose_action" not in token.tools:
                    raise GatewayDenied(f"无权调用工具：{tool}")
                result = self._propose_action(token, tool[len("action_"):], args)
            else:
                if tool not in token.tools:
                    raise GatewayDenied(f"无权调用工具：{tool}")
                handler = {
                    "describe_ontology": self._describe_ontology,
                    "query_objects": self._query_objects,
                    "get_object": self._get_object,
                    "list_rules": self._list_rules,
                    "try_rule": self._try_rule,
                    "call_function": self._call_function,
                }.get(tool)
                if handler is None:
                    raise GatewayRejected(f"工具不存在：{tool}")
                result = handler(token, args)
        except GatewayDenied as exc:
            self._write_audit(token, tool, "denied", args=args, message=str(exc))
            raise
        except GatewayRejected as exc:
            self._write_audit(token, tool, "rejected", args=args,
                              message=str(exc),
                              rule_ref=exc.detail.get("rule_id"))
            raise
        except Exception as exc:  # 未知异常也记 error 审计再抛，不静默
            self._write_audit(token, tool, "error", args=args, message=str(exc))
            raise
        summary = None
        if isinstance(result, dict) and "objects" in result:
            summary = {"object_type": result.get("object_type"),
                       "returned": len(result["objects"]),
                       "total": result.get("total")}
        self._write_audit(token, tool, "ok", args=args,
                          target=result.get("target") if isinstance(result, dict) else None,
                          proposal_id=result.get("proposal_id") if isinstance(result, dict) else None,
                          result_summary=summary)
        return result

    # ---------------------------------------------------------- 只读工具
    def _describe_ontology(self, token, args):
        """本体描述（脱敏）：无 backing、无物理列、无 join 键。"""
        graph = self.store.graph()
        types = []
        for ot in graph["object_types"]:
            scope = token.object_types.get(ot["id"])
            if not scope or not scope.get("read"):
                continue
            allowed = scope.get("properties", "*")
            types.append({
                "id": ot["id"], "display_name": ot["display_name"],
                "primary_key": ot["primary_key"], "readonly": ot.get("readonly", False),
                "properties": [{"id": p["id"], "display_name": p["display_name"],
                                "type": p["type"],
                                **({"dictionary": p["dictionary"]}
                                   if "dictionary" in p else {})}
                               for p in ot["properties"]
                               if allowed == "*" or p["id"] in allowed],
            })
        visible = {t["id"] for t in types}
        links = [{"id": l["id"], "cardinality": l["cardinality"],
                  "from": {"type": l["from"]["type"], "display": l["from"]["display"]},
                  "to": {"type": l["to"]["type"], "display": l["to"]["display"]}}
                 for l in graph["link_types"]
                 if l["from"]["type"] in visible and l["to"]["type"] in visible]
        actions = [{"id": a["id"], "display_name": a["display_name"],
                    "target_type": a["target_type"], "parameters": a["parameters"],
                    "submission_criteria": a.get("submission_criteria", []),
                    "mode": token.actions.get(a["id"])}
                   for a in graph["action_types"] if a["id"] in token.actions]
        return {"object_types": types, "link_types": links, "action_types": actions,
                "published_version_id": graph["published_version_id"]}

    def _query_objects(self, token, args):
        type_id = args.get("object_type")
        if not type_id:
            raise GatewayRejected("query_objects 必须提供 object_type")
        if self.store.object_type(type_id) is None:
            raise GatewayRejected(f"对象类型不存在：{type_id}")
        scope, objs = self._visible_objects(token, type_id)
        filters = args.get("filters") or {}
        allowed_props = scope.get("properties", "*")
        for prop, value in filters.items():
            if allowed_props != "*" and prop not in allowed_props:
                raise GatewayDenied(f"无权按属性过滤：{prop}")
            objs = [o for o in objs if o.get(prop) == value]
        try:
            limit = int(args.get("limit") or DEFAULT_LIMIT)
        except (TypeError, ValueError):
            raise GatewayRejected("limit 必须是正整数")
        if limit <= 0:
            raise GatewayRejected("limit 必须为正整数")
        limit = min(limit, MAX_LIMIT)
        page = objs[:limit]
        return {"object_type": type_id, "total": len(objs),
                "objects": [self._project(scope, o) for o in page],
                "published_version_id": self.store.published_version_id}

    def _get_object(self, token, args):
        type_id, pk = args.get("object_type"), args.get("id")
        if not type_id or pk is None:
            raise GatewayRejected("get_object 必须提供 object_type 与 id")
        scope, objs = self._visible_objects(token, type_id)
        ot = self.store.object_type(type_id)
        obj = next((o for o in objs if str(o.get(ot["primary_key"])) == str(pk)), None)
        if obj is None:
            # 范围外与不存在同等对待，不泄露存在性
            raise GatewayRejected(f"对象不存在：{type_id}/{pk}")
        result = {"object_type": type_id, "object": self._project(scope, obj),
                  "target": str(pk)}
        detail = self.store.object_detail(type_id, pk) or {}
        # 关联对象同样过行/列过滤：row_filter 贯穿所有入口，无权类型整段省略
        linked_types = {"supplier": "supplier", "material": "material",
                        "receipts": "receipt", "inventory": "inventory",
                        "customer_orders": "customer_order",
                        "purchase_orders": "purchase_order"}
        linked = {}
        for key, objs in (detail.get("linked") or {}).items():
            ltype = linked_types.get(key)
            lscope = token.object_types.get(ltype) if ltype else None
            if not lscope or not lscope.get("read"):
                continue
            kept = [self._project(lscope, o) for o in objs
                    if self._row_visible(lscope, o)]
            if kept:
                linked[key] = kept
        if linked:
            result["linked"] = linked
        if "derived" in detail:
            # derived 与 call_function 同口径：列级受限时只给分值，不给明细
            if scope.get("properties", "*") == "*":
                result["derived"] = detail["derived"]
            else:
                d = detail["derived"]
                result["derived"] = {
                    item["id"]: d.get(item["id"])
                    for item in derived_props.definitions_for(
                        self.store.ontology, type_id)}
        return result

    def _visible_rules(self, token):
        if token.rules == ("*",):  # 全量须显式声明
            return list(self.store.rules)
        return [r for r in self.store.rules if r["id"] in token.rules]

    def _list_rules(self, token, args):
        rules = []
        for rule in self._visible_rules(token):
            view = self.store.rule_view(rule)
            view["bindings"] = [{k: v for k, v in b.items() if k != "physical"}
                                for b in view.get("bindings", [])]
            rules.append(view)
        return {"rules": rules, "engine": rule_engine.ENGINE}

    def _try_rule(self, token, args):
        rule_id = args.get("rule_id")
        rule = next((r for r in self._visible_rules(token) if r["id"] == rule_id), None)
        if rule is None:
            raise GatewayDenied(f"无权试跑规则：{rule_id}")
        context = args.get("context") or {}
        if not isinstance(context, dict) or len(json.dumps(context)) > 4096:
            raise GatewayRejected("context 必须是对象且不超过 4KB")

        def _check(value, depth):
            # 限深度、只允许标量叶子；context 是纯数据，不能借它触发对象读取
            if depth > 3:
                raise GatewayRejected("context 嵌套过深（上限 3 层）")
            if isinstance(value, dict):
                for v in value.values():
                    _check(v, depth + 1)
            elif not isinstance(value, (str, int, float, bool)) and value is not None:
                raise GatewayRejected("context 只允许标量叶子")
        _check(context, 0)
        result = self.store.try_rule(rule_id, context)
        result["target"] = rule_id
        return result

    def _call_function(self, token, args):
        # function_id 即已发布派生属性声明 id（阶段 1 声明化）；
        # 未声明的函数不开放，不接受任意表达式。
        function_id = args.get("function_id")
        object_type = args.get("object_type") or "purchase_order"
        definition = next(
            (d for d in derived_props.definitions_for(
                self.store.ontology, object_type)
             if d.get("id") == function_id), None)
        if definition is None:
            raise GatewayRejected(f"函数不存在或未开放：{function_id}")
        detail = self._get_object(token, {"object_type": object_type,
                                          "id": args.get("id")})
        derived = detail.get("derived") or {}
        # breakdown 可能涉及无权属性：列级受限时省略，不能绕过列级权限
        scope = token.object_types.get(object_type) or {}
        breakdown_ok = scope.get("properties", "*") == "*"
        breakdown_key = definition.get("breakdown_key")
        return {"function_id": function_id,
                "value": derived.get(function_id),
                "breakdown": (derived.get(breakdown_key)
                              if breakdown_ok and breakdown_key else None),
                "target": detail["target"]}

    # ---------------------------------------------------------- 写工具：只产提议
    def _propose_action(self, token, action_id, args):
        """动作提议：校验权限/参数/提交条件，生成提议记录，不改任何业务数据。

        审批通过后由审批人经 Store.apply_action 执行（唯一写入口不变），
        执行时提交条件重新校验，不信任提议时试跑结果。
        """
        if token.actions.get(action_id) != "propose":
            raise GatewayDenied(f"无权提议动作：{action_id}")
        if args.get("mode") == "apply":
            raise GatewayRejected("写类工具只能提议（mode=propose），不能直接执行；"
                                  "审批通过后经唯一写入口执行")
        if not args.get("idempotency_key"):
            raise GatewayRejected("idempotency_key 必填")
        action = next((a for a in self.store.ontology["action_types"]
                       if a["id"] == action_id), None)
        if action is None:
            raise GatewayRejected(f"动作不存在：{action_id}")
        target_id = args.get("target_id")
        params = args.get("params") or {}
        declared = {p["id"]: p for p in action.get("parameters", [])}
        unknown = set(params) - set(declared)
        if unknown:
            raise GatewayRejected(f"未知参数：{', '.join(sorted(unknown))}")
        for pid, spec in declared.items():
            if spec.get("required") and params.get(pid) is None:
                raise GatewayRejected(f"缺少必填参数：{pid}")
        # 目标必须在行级可见范围内，否则按不存在处理
        scope, objs = self._visible_objects(token, action["target_type"])
        ot = self.store.object_type(action["target_type"])
        target = next((o for o in objs
                       if str(o.get(ot["primary_key"])) == str(target_id)), None)
        if target is None:
            raise GatewayRejected(f"目标对象不存在：{target_id}")
        self._check_submission(action_id, target, params)
        # idempotency_key 按 actor+tool+key 作用域；同 key 不同参数冲突拒绝
        idem_key = args.get("idempotency_key")
        params_digest = _digest({"target_id": target_id, "params": params})
        if idem_key:
            slot = (token.subject, f"action_{action_id}", idem_key)
            seen = self._idempotency.get(slot)
            if seen is not None:
                if seen[0] != params_digest:
                    raise GatewayRejected(
                        "idempotency_key 已用于不同参数，冲突拒绝")
                return {"ok": True, "proposal_id": seen[1], "status": "proposed",
                        "action_id": action_id, "target": str(target_id),
                        "idempotent_replay": True,
                        "message": "同 key 同参数，返回首次提议，未重复生成。"}
        proposal_id = uuid.uuid4().hex[:12]
        # changes 预览按列级权限过滤，与提议人可见范围一致
        preview_fields = {"reschedule_po": ["promise_date", "status", "delay_days"],
                          "expedite_po": ["status", "expedite_count"],
                          "escalate_po": ["status"]}.get(action_id, [])
        snapshot = self._project(scope, target)
        proposed = {}
        if action_id == "reschedule_po":
            proposed = {"promise_date": params.get("new_date"), "status": "rescheduled"}
        elif action_id == "expedite_po":
            proposed = {"status": "expediting",
                        "expedite_count": (target.get("expedite_count") or 0) + 1}
        elif action_id == "escalate_po":
            proposed = {"status": "escalated"}
        changes_preview = {k: {"current": snapshot[k], "proposed": proposed.get(k)}
                           for k in preview_fields if k in snapshot}
        proposal = {
            "proposal_id": proposal_id, "status": "proposed",
            "action_id": action_id, "target_type": action["target_type"],
            "target_id": target_id, "params": copy.deepcopy(params),
            "proposed_by": token.subject, "client": token.client,
            "target_snapshot": snapshot,
            "changes_preview": changes_preview,
            "published_version_id": self.store.published_version_id,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "expires_at": time.time() + 24 * 3600,  # 提议过期 24h（评审定版）
        }
        self.proposals[proposal_id] = proposal
        if idem_key:
            self._idempotency[slot] = (params_digest, proposal_id)
        return {"ok": True, "proposal_id": proposal_id, "status": "proposed",
                "action_id": action_id, "target": str(target_id),
                "changes_preview": changes_preview,
                "message": "提议已生成，未改动任何数据；审批通过后经唯一写入口执行。"}

    def approve_proposal(self, proposal_id, token_value):
        """最小审批接口（用户面页面后置）：带 token 校验 approver 角色，
        禁止自提自批，审批结果记网关审计；执行仍走唯一写入口，
        提交条件由 Store.apply_action 重新校验，不信任提议时试跑。
        """
        token = None
        try:
            token = self._authenticate(token_value)
            if token.role not in ("approver", "admin"):
                raise GatewayDenied("无权审批：需要 approver 角色")
            return self._approve(token, proposal_id)
        except GatewayDenied as exc:
            self._write_audit(token, "approve_proposal", "denied",
                              target=proposal_id, proposal_id=proposal_id,
                              message=str(exc))
            raise
        except GatewayRejected as exc:
            self._write_audit(token, "approve_proposal", "rejected",
                              target=proposal_id, proposal_id=proposal_id,
                              message=str(exc),
                              rule_ref=exc.detail.get("rule_id"))
            raise

    def _approve(self, token, proposal_id):
        approver = token.subject
        proposal = self.proposals.get(proposal_id)
        if proposal is None:
            raise GatewayRejected(f"提议不存在：{proposal_id}")
        if proposal["proposed_by"] == approver:
            raise GatewayDenied("禁止自提自批")
        if proposal["status"] != "proposed":
            raise GatewayRejected(f"提议状态不可审批：{proposal['status']}")
        if time.time() >= proposal["expires_at"]:
            proposal["status"] = "expired"
            raise GatewayRejected("提议已过期（24h），请重新提议")
        from .store import ActionRejected
        try:
            result = self.store.apply_action(
                proposal["action_id"], proposal["target_id"],
                copy.deepcopy(proposal["params"]), actor=approver)
        except ActionRejected as exc:
            proposal["status"] = "rejected"
            raise GatewayRejected(str(exc),
                                  {"rule_id": exc.detail.get("rule_id")}) from exc
        proposal["status"] = "approved"
        proposal["approved_by"] = approver
        self._write_audit(token, "approve_proposal", "ok", target=proposal_id,
                          proposal_id=proposal_id,
                          message=f"审批通过并执行：{proposal['action_id']}")
        return {"ok": True, "proposal_id": proposal_id, "status": "approved",
                "result": result}

    def _check_submission(self, action_id, target, params):
        """提议时试跑提交条件（与引擎同一规则；执行时仍会重校验）。"""
        if action_id == "reschedule_po":
            try:
                new_date = date.fromisoformat(params["new_date"])
                current = date.fromisoformat(target["promise_date"])
            except (KeyError, ValueError) as exc:
                raise GatewayRejected(f"new_date 应为 YYYY-MM-DD：{exc}") from exc
            rule = self.store.rule("reschedule_within_7d")
            if rule is None:
                raise GatewayRejected("改期规则不在已发布定义中，拒绝提议",
                                      {"rule_id": "reschedule_within_7d"})
            context = {"order": {"reschedule_days": (new_date - current).days,
                                 "status": target["status"]}}
            if not rule_engine.evaluate(rule["expression"], context):
                raise GatewayRejected(
                    f"提议被规则拒绝：{rule['prose_zh']}",
                    {"rule_id": rule["id"], "prose_zh": rule["prose_zh"],
                     "projection_zh": rule_engine.chinese_projection(rule),
                     "context": context})
        elif action_id == "expedite_po" and target.get("status") == "frozen":
            raise GatewayRejected("已冻结订单不能催交，请先解冻（MVP 无解冻动作）。")

"""HTTP 服务（Python 标准库 http.server，零必填依赖）。

设计取舍：架构选型里 API 层原拟 FastAPI，MVP 有意偏离为标准库实现，
克隆后一条命令即可启动（无 pip install）；zen-engine 仍为可选依赖。
路由与 JSON 契约与框架无关，将来换 FastAPI 时接口不变。

API 一览（前端与 tests 都走这组接口）：
  GET  /                              Web 界面（静态页，配置面+用户面）
  GET  /api/health                    健康检查 + 规则引擎 + 已发布版本 + DB 类型
  GET  /api/ontology                  已发布本体图谱（对象/链接/动作/表/join）
  GET  /api/objects?type=&q=          对象列表（q 任一字段模糊搜索）
  GET  /api/objects/<type>/<id>       对象详情 + 关联对象（PO 附 derived）
  GET  /api/search?q=&limit=          全局搜索：跨对象类型分组命中+命中字段
  POST /api/traverse                  {type,id,depth,limit,direction,format}
                                      通用链接遍历（tree/flat，见 docs/）
  GET  /api/rules                     已发布规则三联体列表（含中文投影）
  POST /api/rules/<id>/try            {context} 规则试跑
  POST /api/rules/validate            {expression} 残缺表达式诊断
  POST /api/rules/evaluate            {expression, contexts[]} 草稿表达式批量求值（样例同步）
  GET  /api/decision-tables/demo      决策表演示表 + 中文投影 + warning
  POST /api/decision-tables/try       {context, hit_policy} 演示表试跑（read）
  POST /api/decision-tables/evaluate  {table, context} 任意表试跑（config）
  POST /api/ask                       {question} 智能问数：规则解析+带出处回答
  GET  /api/workbench                 延期订单队列（标记 + derived 派生函数）
  GET  /api/equipment-maintenance     设备维护故障队列（样例②种子版）
  GET  /api/cargo-tracking?q=         样例④货在哪聚合 + 待决策队列
  GET  /api/inventory-balance?q=      样例③各仓库存/缺口/富余 + 调拨建议
  POST /api/inventory-balance/transfers {material_code,from_warehouse,
                                      to_warehouse,qty,reason} 建调拨草稿
  POST /api/actions/<id>              {target_id, params, actor} 执行动作
  GET  /api/object-sets               对象集定义列表（保存的定义，非命中快照）
  POST /api/object-sets               {object_set} 保存对象集（id 重复 422）
  POST /api/object-sets/preview       {object_set, limit} 不保存先求值看命中
  GET  /api/object-sets/<id>          对象集定义 + 当前求值结果
  PUT  /api/object-sets/<id>          {object_set} 更新定义
  DELETE /api/object-sets/<id>        删除定义（不影响对象数据）
  POST /api/object-sets/<id>/evaluate {limit} 按当前数据求值
  POST /api/object-sets/<id>/batch-action {action_id, params, dry_run}
                                      批量处置：dry_run 预检规则/状态机，执行逐条报结果
  GET  /api/audit                     审计日志
  GET  /api/audit.csv?action=&outcome= 审计导出 CSV（可按动作/结果筛选）
  POST /api/reset                     全重置（定义回 v1、数据回种子）
  -- 配置面：草稿编辑不影响运行时，发布后生效（§4.3）--
  GET  /api/definitions/versions      {published_version_id, versions, draft_dirty}
  GET  /api/definitions/diff          草稿 vs 已发布差异（发布前展示）
  GET  /api/draft                     {ontology, rules} 草稿定义
  POST /api/draft/object-types        {object_type} 新增（id 重复 422）
  PUT  /api/draft/object-types/<id>   {object_type} 更新（不存在 404）
  DELETE /api/draft/object-types/<id> 有链接引用则 422 拒绝
  POST /api/draft/link-types          {link_type} 新增
  DELETE /api/draft/link-types/<id>
  POST /api/draft/rules               {rule} 新增
  PUT  /api/draft/rules/<id>          {rule} 更新
  DELETE /api/draft/rules/<id>
  PUT  /api/draft/action-types/<id>   {action_type} 只改定义，执行逻辑仍内置
  POST /api/draft/derived-properties  {derived_property} 新增派生属性声明
  PUT  /api/draft/derived-properties/<id> {derived_property} 改声明/参数
  DELETE /api/draft/derived-properties/<id> 删声明（发布后运行时不再求值）
  POST /api/draft/functions           {function} 新增沙箱函数声明
  PUT  /api/draft/functions/<id>      {function} 改函数声明/源码
  DELETE /api/draft/functions/<id>    删函数（发布后动作引用会校验拦截）
  POST /api/draft/functions/try       {function,target_type,target_id,params} 试跑只回提议
  POST /api/actions/<id>/propose      {target_id,params} 动作 dry-run 提议不落库
  POST /api/definitions/publish       {note,acknowledge_breaking,function_diff_ack,function_confirm_by} 发布；
                                      含破坏性变更须 acknowledge_breaking=true 显式确认（失败 422 带清单）
  POST /api/csv-import/preview        {object_type, csv_text, mapping} 映射预览+逐行校验
  POST /api/csv-import                {object_type, csv_text, mapping, mode} 导入有效行
  POST /api/definitions/rollback      {version_id} 指针切回历史版本
"""

import copy
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import decision_tables, function_runtime, rules as rule_engine, traversal
from .auth import (AuthDenied, demo_identity, is_loopback,
                   registry_from_env, resolve_startup_auth)
from .store import ActionRejected, NotFoundError, Store, ValidationError

STATIC_DIR = Path(__file__).resolve().parent / "static"
STORE = Store()  # 导入时内存库；serve(db_path=...) 时换成文件库
AUTH = registry_from_env()  # 统一 token 注册表（与 MCP 网关同口径）
DEMO_MODE = not AUTH  # 无令牌配置：仅回环演示身份，serve() 非回环拒绝启动


def required_permission(method, path):
    """路由 -> 权限（None = 公开：静态页与最小健康检查）。"""
    if path in ("/", "/index.html") or path.startswith("/static/"):
        return None
    if path == "/api/health":
        return None
    if path in ("/api/audit", "/api/audit.csv"):
        return "audit"
    if path == "/api/definitions/diff":
        return "config"  # 含未发布草稿定义，与草稿读同口径
    if path == "/api/reset":
        return "reset"
    if path in ("/api/definitions/publish", "/api/definitions/rollback"):
        return "publish"
    if path.startswith("/api/csv-import"):
        return "config"  # 导入是配置面写操作，预览含待导入数据同口径
    if path.startswith("/api/draft") or path in (
            "/api/rules/evaluate", "/api/decision-tables/evaluate"):
        return "config"  # 草稿/任意表达式求值要 config；viewer 只读已发布与演示表
    if path.startswith("/api/actions/"):
        return "action"
    if path == "/api/inventory-balance/transfers":
        return "action"  # 建调拨草稿是写操作，与执行动作同口径
    if path.startswith("/api/object-sets"):
        # 求值/预览只读走 read；批量处置是真写走 action；
        # 保存/更新/删除定义走 config（与草稿编辑同口径）。
        if path.endswith("/batch-action"):
            return "action"
        if method in ("POST", "PUT", "DELETE") and not path.endswith(
                ("/preview", "/evaluate")):
            return "config"
        return "read"
    if path.startswith("/api/"):
        return "read"
    return None


def _unwrap(body, key):
    """接受 {object_type: {...}} 包装，也接受裸对象（前端两种写法都兼容）。"""
    if isinstance(body, dict) and isinstance(body.get(key), dict):
        return body[key]
    return body


def _check_try_context(context):
    """决策表试跑 context 限制，与 /api/rules/evaluate 同口径。"""
    if not isinstance(context, dict):
        raise ActionRejected("context 必须是对象")
    if len(json.dumps(context)) > 4096:
        raise ActionRejected("context 不超过 4KB")

    def _check(value, depth):
        if depth > 3:
            raise ActionRejected("context 嵌套过深（上限 3 层）")
        if isinstance(value, dict):
            for v in value.values():
                _check(v, depth + 1)
        elif not isinstance(value, (str, int, float, bool)) and value is not None:
            raise ActionRejected("context 只允许标量叶子")

    _check(context, 0)
    return context


def _check_table_limits(table):
    """任意表试跑的体积上限，防超大表拖垮服务（行/列/单元格/总字节）。"""
    if not isinstance(table, dict):
        raise ActionRejected("table 必须是对象")
    if len(json.dumps(table, ensure_ascii=False)) > 65536:
        raise ActionRejected("table 不超过 64KB")
    rows = table.get("rows") or []
    cond_cols = table.get("condition_columns") or []
    act_cols = table.get("action_columns") or []
    if not isinstance(rows, list) or len(rows) > 100:
        raise ActionRejected("rows 必须是数组且不超过 100 行")
    if not isinstance(cond_cols, list) or len(cond_cols) > 20:
        raise ActionRejected("condition_columns 必须是数组且不超过 20 列")
    if not isinstance(act_cols, list) or len(act_cols) > 20:
        raise ActionRejected("action_columns 必须是数组且不超过 20 列")
    for row in rows:
        if not isinstance(row, dict):
            raise ActionRejected("rows 每行必须是对象")
        for cell in (row.get("conditions") or []) + (row.get("actions") or []):
            if isinstance(cell, str) and len(cell) > 1000:
                raise ActionRejected("单元格不超过 1000 字符")
    return table


def _evaluate_decision_table(table, context):
    _check_table_limits(table)
    _check_try_context(context)
    try:
        return decision_tables.evaluate_table(table, context)
    except decision_tables.DecisionTableError as exc:
        raise ActionRejected(str(exc)) from exc


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 保持终端干净
        pass

    # ------------------------------------------------------------ helpers
    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _download(self, text, filename, content_type):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition",
                         f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ActionRejected("请求体不是合法 JSON")

    def _static(self, name):
        path = (STATIC_DIR / name).resolve()
        if STATIC_DIR.resolve() not in path.parents and path != STATIC_DIR.resolve():
            return self._json({"error": "not found"}, 404)
        if not path.is_file():
            return self._json({"error": "not found"}, 404)
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         (mimetypes.guess_type(path.name)[0] or "text/plain")
                         + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _identity(self, permission):
        """鉴权：actor 只从身份上下文取，永不信任请求体自报。"""
        if permission is None:
            return None
        if DEMO_MODE:
            # 纵深防御：演示身份再校验来源是回环，Handler 被挂到非回环也不生效
            client = self.client_address[0] if self.client_address else ""
            if not is_loopback(client):
                raise AuthDenied("演示身份仅限回环访问", status=403)
            return demo_identity()
        header = self.headers.get("Authorization") or ""
        token = header[7:] if header.lower().startswith("bearer ") else \
            (self.headers.get("X-Ontology-Token") or "")
        return AUTH.require(token, permission)

    def _dispatch(self, handler, method="GET"):
        """统一错误映射 + 鉴权：未授权 401/403 记 denied 审计。"""
        path = urlparse(self.path).path
        permission = required_permission(method, path)
        try:
            self.identity = self._identity(permission)
        except AuthDenied as exc:
            actor = exc.identity.subject if exc.identity else None
            STORE.record_denied(actor, f"{method} {path}", path, str(exc))
            return self._json({"ok": False, "error": str(exc)}, exc.status)
        try:
            return handler()
        except ActionRejected as exc:
            return self._json({"ok": False, "error": str(exc), **exc.detail}, 422)
        except ValidationError as exc:
            return self._json({"ok": False, "error": str(exc),
                               "errors": exc.errors}, 422)
        except NotFoundError as exc:
            return self._json({"ok": False, "error": str(exc)}, 404)
        except rule_engine.ExpressionError as exc:
            return self._json({"ok": False, "error": str(exc)}, 422)
        except traversal.TraversalError as exc:
            status = 404 if "对象不存在" in str(exc) else 422
            return self._json({"ok": False, "error": str(exc)}, status)
        except Exception as exc:  # 兜底：给 JSON 错误而不是断连接
            return self._json({"error": str(exc)}, 500)

    # ------------------------------------------------------------ routes
    def do_GET(self):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)

        def route():
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(unquote(path[len("/static/"):]))
            if path == "/api/health":
                return self._json({
                    "ok": True, "rule_engine": rule_engine.ENGINE,
                    "ontology": STORE.ontology["name"],
                    "published_version_id": STORE.published_version_id,
                    "scenario_date": STORE.scenario_date,
                    "db": STORE.db_kind, "db_kind": STORE.db_kind,
                    "function_sandbox": function_runtime.sandbox_strength(),
                    "auth": "demo-loopback" if DEMO_MODE else "token"})
            if path == "/api/ontology":
                return self._json(STORE.graph())
            if path == "/api/objects":
                type_id = (query.get("type") or ["purchase_order"])[0]
                q = (query.get("q") or [None])[0]
                if STORE.object_type(type_id) is None:
                    return self._json({"error": f"对象类型不存在：{type_id}"}, 404)
                return self._json({"type": type_id, "q": q,
                                   "objects": STORE.list_objects(type_id, q)})
            if path.startswith("/api/objects/"):
                _, _, _, type_id, pk = path.split("/", 4)
                detail = STORE.object_detail(type_id, unquote(pk))
                if detail is None:
                    return self._json({"error": "对象不存在"}, 404)
                return self._json(detail)
            if path == "/api/search":
                return self._json(STORE.global_search(
                    (query.get("q") or [""])[0],
                    limit=(query.get("limit") or [50])[0]))
            if path == "/api/rules":
                return self._json({"rules": [STORE.rule_view(r) for r in STORE.rules],
                                   "engine": rule_engine.ENGINE})
            if path == "/api/decision-tables/demo":
                table = copy.deepcopy(decision_tables.DEMO_TABLE)
                diag = decision_tables.validate_table(table)
                return self._json({
                    "table": table,
                    "context": copy.deepcopy(decision_tables.DEMO_CONTEXT),
                    "projection_zh": decision_tables.table_projection_zh(table),
                    "warnings": diag["warnings"]})
            if path == "/api/workbench":
                return self._json(STORE.workbench())
            if path == "/api/equipment-maintenance":
                return self._json(STORE.equipment_maintenance(
                    (query.get("q") or [None])[0]))
            if path == "/api/cargo-tracking":
                return self._json(STORE.cargo_tracking(
                    (query.get("q") or [None])[0]))
            if path == "/api/inventory-balance":
                return self._json(STORE.inventory_balance(
                    (query.get("q") or [None])[0]))
            if path == "/api/object-sets":
                return self._json({"object_sets": STORE.list_object_sets()})
            if path.startswith("/api/object-sets/"):
                set_id = unquote(path.split("/")[3])
                return self._json(STORE.evaluate_object_set(set_id))
            if path == "/api/audit":
                return self._json({"audit": STORE.audit})
            if path == "/api/audit.csv":
                return self._download(
                    STORE.audit_csv(
                        action=(query.get("action") or [None])[0],
                        outcome=(query.get("outcome") or [None])[0]),
                    "ontology-os-audit.csv", "text/csv; charset=utf-8")
            if path == "/api/definitions/versions":
                return self._json(STORE.versions_view())
            if path == "/api/definitions/diff":
                return self._json(STORE.draft_diff())
            if path == "/api/draft":
                return self._json(STORE.draft_view())
            return self._json({"error": f"not found: {path}"}, 404)

        return self._dispatch(route, "GET")

    def do_POST(self):
        path = urlparse(self.path).path

        def route():
            body = self._body()
            if path == "/api/reset":
                return self._json(STORE.reset())
            if path == "/api/ask":
                question = body.get("question", "")
                if not isinstance(question, str) or len(question) > 500:
                    raise ActionRejected("question 必须是字符串且不超过 500 字符")
                return self._json(STORE.ask(question))
            if path == "/api/traverse":
                tree = STORE.traverse(
                    body.get("type", ""), body.get("id", ""),
                    depth=body.get("depth", 1), limit=body.get("limit", 50),
                    direction=body.get("direction", "both"))
                if body.get("format") == "flat":
                    return self._json({"rows": traversal.flatten(tree),
                                       "diagnostics": tree["diagnostics"],
                                       "truncated": tree["truncated"]})
                return self._json(tree)
            if path == "/api/rules/validate":
                return self._json(rule_engine.validate(body.get("expression", "")))
            if path == "/api/rules/evaluate":
                # 草稿表达式批量求值：供界面「按当前表达式同步样例期望」，
                # 不读已发布规则、不改任何数据；表达式仍走受限求值器。
                expression = body.get("expression", "")
                if not isinstance(expression, str) or len(expression) > 2000:
                    raise ActionRejected("expression 必须是字符串且不超过 2000 字符")
                contexts = body.get("contexts") or []
                if not isinstance(contexts, list) or len(contexts) > 50:
                    raise ActionRejected("contexts 必须是数组且不超过 50 条")

                def _check_ctx(value, depth):
                    # 与 try_rule 同口径：限深度、只允许标量叶子
                    if depth > 3:
                        raise ActionRejected("context 嵌套过深（上限 3 层）")
                    if isinstance(value, dict):
                        for v in value.values():
                            _check_ctx(v, depth + 1)
                    elif not isinstance(value, (str, int, float, bool)) \
                            and value is not None:
                        raise ActionRejected("context 只允许标量叶子")

                results = []
                for ctx in contexts:
                    if not isinstance(ctx, dict):
                        raise ActionRejected("每条 context 必须是对象")
                    if len(json.dumps(ctx)) > 4096:
                        raise ActionRejected("每条 context 不超过 4KB")
                    _check_ctx(ctx, 0)
                    results.append(bool(rule_engine.evaluate(expression, ctx)))
                return self._json({"results": results,
                                   "engine": rule_engine.ENGINE})
            if path == "/api/decision-tables/try":
                # 演示表试跑（read）：表是内置样例，只接受 context 与命中策略覆盖
                hit_policy = body.get("hit_policy")
                if hit_policy is not None and hit_policy not in ("first", "collect"):
                    raise ActionRejected(
                        f"hit_policy 只支持 first/collect，收到 {hit_policy!r}")
                table = copy.deepcopy(decision_tables.DEMO_TABLE)
                if hit_policy is not None:
                    table["hit_policy"] = hit_policy
                context = body.get("context")
                if context is None:
                    context = copy.deepcopy(decision_tables.DEMO_CONTEXT)
                return self._json(_evaluate_decision_table(table, context))
            if path == "/api/decision-tables/evaluate":
                # 任意表试跑（config，见 required_permission）：表内含表达式，
                # 与草稿表达式求值同口径，不给 viewer。
                return self._json(_evaluate_decision_table(
                    body.get("table"), body.get("context") or {}))
            if path.startswith("/api/rules/") and path.endswith("/try"):
                rule_id = unquote(path.split("/")[3])
                draft_rule = body.get("draft_rule")
                if draft_rule is not None:
                    # 带未保存草稿试跑 = 读未发布定义，与 evaluate 同口径要 config
                    if not self.identity.can("config"):
                        raise ActionRejected(
                            "带草稿试跑需要 config 权限（viewer 只能试跑已发布版）")
                    if (not isinstance(draft_rule, dict)
                            or not isinstance(draft_rule.get("expression"), str)
                            or len(draft_rule["expression"]) > 2000):
                        raise ActionRejected(
                            "draft_rule.expression 必须是字符串且不超过 2000 字符")
                    draft_rule = {
                        "expression": draft_rule["expression"],
                        "prose_zh": str(draft_rule.get("prose_zh") or "")[:4000],
                        "bindings": [b for b in draft_rule.get("bindings") or []
                                     if isinstance(b, dict)
                                     and b.get("alias") and b.get("label_zh")][:50],
                    }
                return self._json(STORE.try_rule(
                    rule_id, body.get("context") or {}, draft_rule=draft_rule))
            if path == "/api/inventory-balance/transfers":
                return self._json(STORE.create_transfer_draft(
                    body.get("material_code"), body.get("from_warehouse"),
                    body.get("to_warehouse"), body.get("qty"),
                    body.get("reason") or "", self.identity.subject,
                    idempotency_key=body.get("idempotency_key")))
            if path.startswith("/api/actions/"):
                parts = path.split("/")
                action_id = unquote(parts[3])
                # actor 以身份为准，请求体自报 actor 一律忽略（防伪造）
                if len(parts) == 5 and parts[4] == "propose":
                    return self._json(STORE.propose_action(
                        action_id, body.get("target_id", ""),
                        body.get("params") or {}, self.identity.subject))
                result = STORE.apply_action(action_id, body.get("target_id", ""),
                                            body.get("params") or {},
                                            self.identity.subject)
                return self._json(result)
            if path == "/api/object-sets":
                return self._json(STORE.create_object_set(
                    _unwrap(body, "object_set"), self.identity.subject))
            if path == "/api/object-sets/preview":
                return self._json(STORE.preview_object_set(
                    _unwrap(body, "object_set"), limit=body.get("limit")))
            if path.startswith("/api/object-sets/"):
                parts = path.split("/")  # ['', 'api', 'object-sets', id, verb]
                if len(parts) == 5:
                    set_id = unquote(parts[3])
                    if parts[4] == "evaluate":
                        return self._json(STORE.evaluate_object_set(
                            set_id, limit=body.get("limit")))
                    if parts[4] == "batch-action":
                        # actor 以身份为准，与单动作同口径
                        return self._json(STORE.apply_batch_action(
                            set_id, body.get("action_id", ""),
                            body.get("params") or {},
                            self.identity.subject,
                            dry_run=bool(body.get("dry_run"))))
            if path == "/api/draft/object-types":
                return self._json(STORE.add_draft_object_type(
                    _unwrap(body, "object_type")))
            if path == "/api/draft/link-types":
                return self._json(STORE.add_draft_link_type(
                    _unwrap(body, "link_type")))
            if path == "/api/draft/rules":
                return self._json(STORE.add_draft_rule(_unwrap(body, "rule")))
            if path == "/api/draft/derived-properties":
                return self._json(STORE.add_draft_derived_property(
                    _unwrap(body, "derived_property")))
            if path == "/api/draft/functions/try":
                return self._json(STORE.try_function(
                    _unwrap(body, "function"),
                    body.get("target_type", ""), body.get("target_id", ""),
                    body.get("params") or {}, self.identity.subject))
            if path == "/api/draft/functions":
                return self._json(STORE.add_draft_function(
                    _unwrap(body, "function")))
            if path == "/api/csv-import/preview":
                return self._json(STORE.preview_csv_import(
                    body.get("object_type", ""), body.get("csv_text", ""),
                    body.get("mapping")))
            if path == "/api/csv-import":
                return self._json(STORE.import_csv(
                    body.get("object_type", ""), body.get("csv_text", ""),
                    body.get("mapping"), mode=body.get("mode") or "upsert",
                    actor=self.identity.subject))
            if path == "/api/definitions/publish":
                return self._json(STORE.publish(
                    body.get("note") or "", actor=self.identity.subject,
                    function_diff_ack=bool(body.get("function_diff_ack")),
                    function_confirm_by=body.get("function_confirm_by"),
                    acknowledge_breaking=body.get("acknowledge_breaking")))
            if path == "/api/definitions/rollback":
                return self._json(STORE.rollback(body.get("version_id")))
            return self._json({"error": f"not found: {path}"}, 404)

        return self._dispatch(route, "POST")

    def do_PUT(self):
        path = urlparse(self.path).path

        def route():
            body = self._body()
            parts = path.split("/")  # ['', 'api', 'draft', <kind>, <id>]
            if len(parts) == 4 and parts[2] == "object-sets":
                return self._json(STORE.update_object_set(
                    unquote(parts[3]), _unwrap(body, "object_set")))
            if len(parts) == 5 and parts[2] == "draft":
                kind, item_id = parts[3], unquote(parts[4])
                if kind == "object-types":
                    return self._json(STORE.update_draft_object_type(
                        item_id, _unwrap(body, "object_type")))
                if kind == "rules":
                    return self._json(STORE.update_draft_rule(
                        item_id, _unwrap(body, "rule")))
                if kind == "action-types":
                    return self._json(STORE.update_draft_action_type(
                        item_id, _unwrap(body, "action_type")))
                if kind == "derived-properties":
                    return self._json(STORE.update_draft_derived_property(
                        item_id, _unwrap(body, "derived_property")))
                if kind == "functions":
                    return self._json(STORE.update_draft_function(
                        item_id, _unwrap(body, "function")))
            return self._json({"error": f"not found: {path}"}, 404)

        return self._dispatch(route, "PUT")

    def do_DELETE(self):
        path = urlparse(self.path).path

        def route():
            parts = path.split("/")  # ['', 'api', 'draft', <kind>, <id>]
            if len(parts) == 4 and parts[2] == "object-sets":
                return self._json(STORE.delete_object_set(unquote(parts[3])))
            if len(parts) == 5 and parts[2] == "draft":
                kind, item_id = parts[3], unquote(parts[4])
                if kind == "object-types":
                    return self._json(STORE.delete_draft_object_type(item_id))
                if kind == "link-types":
                    return self._json(STORE.delete_draft_link_type(item_id))
                if kind == "rules":
                    return self._json(STORE.delete_draft_rule(item_id))
                if kind == "derived-properties":
                    return self._json(STORE.delete_draft_derived_property(
                        item_id))
                if kind == "functions":
                    return self._json(STORE.delete_draft_function(item_id))
            return self._json({"error": f"not found: {path}"}, 404)

        return self._dispatch(route, "DELETE")


def serve(host="127.0.0.1", port=8765, db_path=None):
    global STORE, AUTH, DEMO_MODE
    AUTH, DEMO_MODE = resolve_startup_auth(host, AUTH)
    if db_path is not None:
        STORE.close()
        STORE = Store(db_path)
    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        # 演示现场最常见的启动卡点：端口已被占用。给人话提示，别抛 traceback。
        raise SystemExit(
            f"启动失败：{host}:{port} 无法监听（{exc.strerror or exc}）。"
            f"多半是端口已被占用（已有实例在跑？），"
            f"换个端口再试：python3 -m ontology_os serve --port {port + 1}"
        ) from exc
    print(f"ontology-os MVP 已启动：http://{host}:{port}/"
          f"（规则引擎：{rule_engine.ENGINE}，已发布定义 "
          f"v{STORE.published_version_id}，DB：{STORE.db_kind}，"
          + ("鉴权：回环演示身份（无令牌配置）" if DEMO_MODE else "鉴权：token")
          + "，Ctrl+C 停止）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()

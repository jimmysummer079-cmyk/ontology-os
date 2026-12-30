"""SDK 生成（ROADMAP 阶段 3 最小版）：按已发布本体定义生成
OpenAPI 描述 + Python / TypeScript 类型桩与轻量客户端。

一条命令重跑：
    python3 -m ontology_os generate-sdk [--db PATH] [--out DIR]
默认从文件库的已发布定义生成到 ./sdk/（openapi.json +
ontology_client.py + ontology_client.ts）。定义发布新版本后重跑
即可跟上，生成是确定性的（同定义同产物，可进版本库 diff 审查）。

覆盖面（最小版）：对象查询（列表/详情）与动作调用。OpenAPI 描述
的是服务端真实路由（/api/objects、/api/objects/{type}/{id}、
/api/actions/{action_id}），对象类型与动作参数以 components
schemas 逐个声明；Python 客户端给每个对象类型一个 TypedDict、
每个动作一个带类型签名的便捷方法，底层只用标准库 urllib；
TypeScript 客户端给每个对象类型一个 interface、每个动作一个
参数 interface 与 camelCase 便捷方法，底层用全局 fetch。
"""

import json
import keyword
import re
from pathlib import Path

# 本体属性/参数类型 -> (JSON Schema, Python 注解)
_TYPE_MAP = {
    "string": ({"type": "string"}, "str"),
    "integer": ({"type": "integer"}, "int"),
    "number": ({"type": "number"}, "float"),
    "boolean": ({"type": "boolean"}, "bool"),
    "date": ({"type": "string", "format": "date"}, "str"),
    "datetime": ({"type": "string", "format": "date-time"}, "str"),
    "enum": ({"type": "string"}, "str"),
}


def _class_name(type_id):
    return "".join(part.capitalize() for part in
                   re.split(r"[^0-9a-zA-Z]+", type_id) if part) or "Object"


def _is_identifier(name):
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name or "")) \
        and not keyword.iskeyword(name)


def _safe_text(value):
    """清洗拼进生成 Python 注释/docstring 的自由文本。

    定义是 config 角色可改的，display_name 等字段若带换行/三引号/
    反斜杠可逃逸出注释与 docstring 注入可执行代码（生成客户端由
    开发/集成方运行，这条链不能留）。统一压成单行并去掉引号与
    反斜杠；标识符走 _is_identifier、字面量走 repr，不经这里。
    """
    text = str(value if value is not None else "")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = text.replace("\\", "").replace('"""', "").replace("'''", "")
    text = text.replace('"', "'")
    return re.sub(r"\s+", " ", text).strip()


def _property_schema(prop):
    schema = dict(_TYPE_MAP.get(prop.get("type", "string"),
                                 _TYPE_MAP["string"])[0])
    if prop.get("display_name"):
        schema["title"] = prop["display_name"]
    dictionary = prop.get("dictionary") or {}
    if prop.get("type") == "enum" and dictionary:
        schema["enum"] = sorted(dictionary)
        schema["description"] = "；".join(
            f"{code}={dictionary[code]}" for code in sorted(dictionary))
    return schema


def _object_schema(object_type):
    properties = {p["id"]: _property_schema(p)
                  for p in object_type.get("properties") or []}
    schema = {
        "type": "object",
        "title": object_type.get("display_name") or object_type["id"],
        "properties": properties,
        # 对象行可能带定义外字段（如派生快照），不假装封闭
        "additionalProperties": True,
    }
    pk = object_type.get("primary_key")
    if pk in properties:
        schema["required"] = [pk]
    return schema


def _action_request_schema(action):
    params = {}
    required = []
    for spec in action.get("parameters") or []:
        params[spec["id"]] = _property_schema(
            {"id": spec["id"], "type": spec.get("type", "string")})
        if spec.get("required"):
            required.append(spec["id"])
    params_schema = {"type": "object", "properties": params,
                     "additionalProperties": True}
    if required:
        params_schema["required"] = required
    return {
        "type": "object",
        "title": f"{action.get('display_name') or action['id']}请求",
        "properties": {
            "target_id": {"type": "string",
                          "title": f"目标对象主键（{action.get('target_type')}）"},
            "params": params_schema,
        },
        "required": ["target_id"],
        "additionalProperties": False,
    }


def generate_openapi(ontology, published_version_id=None):
    """已发布本体定义 -> OpenAPI 3.0 描述（真实路由 + 类型化 schema）。"""
    object_types = ontology.get("object_types") or []
    actions = ontology.get("action_types") or []
    schemas = {}
    for ot in object_types:
        schemas[_class_name(ot["id"])] = _object_schema(ot)
    for action in actions:
        schemas[f"{_class_name(action['id'])}Request"] = \
            _action_request_schema(action)
    object_refs = [{"$ref": f"#/components/schemas/{_class_name(ot['id'])}"}
                   for ot in object_types]
    action_refs = [
        {"$ref": f"#/components/schemas/{_class_name(a['id'])}Request"}
        for a in actions]
    error = {"description": "错误（error 字段说明原因）",
             "content": {"application/json": {"schema": {
                 "type": "object",
                 "properties": {"error": {"type": "string"}},
                 "additionalProperties": True}}}}
    version = str(published_version_id
                  if published_version_id is not None
                  else ontology.get("version", "1"))
    return {
        "openapi": "3.0.3",
        "info": {
            "title": f"Ontology OS API（{ontology.get('name', 'ontology')}）",
            "version": version,
            "description": "按已发布本体定义生成：对象查询与动作调用。"
                           "定义发布新版本后重跑 generate-sdk 跟上。",
        },
        "paths": {
            "/api/objects": {"get": {
                "operationId": "listObjects",
                "summary": "对象列表（q 任一字段模糊搜索）",
                "parameters": [
                    {"name": "type", "in": "query", "required": True,
                     "schema": {"type": "string",
                                "enum": [ot["id"] for ot in object_types]}},
                    {"name": "q", "in": "query", "required": False,
                     "schema": {"type": "string"}},
                ],
                "responses": {"200": {
                    "description": "对象列表",
                    "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "q": {"type": "string", "nullable": True},
                            "objects": {"type": "array",
                                        "items": {"oneOf": object_refs}},
                        },
                        "required": ["type", "objects"],
                    }}}}, "404": error},
            }},
            "/api/objects/{type}/{id}": {"get": {
                "operationId": "getObject",
                "summary": "对象详情 + 关联对象（+ 派生属性）",
                "parameters": [
                    {"name": "type", "in": "path", "required": True,
                     "schema": {"type": "string",
                                "enum": [ot["id"] for ot in object_types]}},
                    {"name": "id", "in": "path", "required": True,
                     "schema": {"type": "string"}},
                ],
                "responses": {"200": {
                    "description": "对象详情",
                    "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "object_type": {"type": "string"},
                            "object": {"oneOf": object_refs},
                            "linked": {"type": "object",
                                       "additionalProperties": True},
                            "derived": {"type": "object",
                                        "additionalProperties": True},
                        },
                        "required": ["object_type", "object"],
                    }}}}, "404": error},
            }},
            "/api/actions/{action_id}": {"post": {
                "operationId": "applyAction",
                "summary": "执行动作（规则/状态机守卫，拒绝带原因并写审计）",
                "parameters": [
                    {"name": "action_id", "in": "path", "required": True,
                     "schema": {"type": "string",
                                "enum": [a["id"] for a in actions]}},
                ],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {
                        "schema": {"oneOf": action_refs}}},
                },
                "responses": {"200": {
                    "description": "动作结果（含更新后对象与审计）",
                    "content": {"application/json": {"schema": {
                        "type": "object", "additionalProperties": True}}}},
                    "422": error},
            }},
        },
        "components": {"schemas": schemas},
    }


def _py_annotation(prop, owner_class):
    dictionary = prop.get("dictionary") or {}
    if prop.get("type") == "enum" and dictionary:
        return f"{owner_class}{_class_name(prop['id'])}"
    return _TYPE_MAP.get(prop.get("type", "string"),
                         _TYPE_MAP["string"])[1]


def _typed_dict_lines(object_type):
    cls = _class_name(object_type["id"])
    props = object_type.get("properties") or []
    pk = object_type.get("primary_key")
    lines = []
    for prop in props:
        dictionary = prop.get("dictionary") or {}
        if prop.get("type") == "enum" and dictionary:
            values = ", ".join(repr(code) for code in sorted(dictionary))
            lines.append(f"{cls}{_class_name(prop['id'])} = "
                         f"Literal[{values}]")
    if lines:
        lines.append("")
    title = _safe_text(object_type.get("display_name")
                       or object_type["id"])
    if not all(_is_identifier(p["id"]) for p in props):
        fields = ", ".join(
            f"{p['id']!r}: {_py_annotation(p, cls)}" for p in props)
        lines.append(f"{cls} = TypedDict({cls!r}, {{{fields}}}, "
                     f"total=False)  # {title}")
        return lines
    required = [p for p in props if p["id"] == pk]
    optional = [p for p in props if p["id"] != pk]
    if required:
        lines.append(f"class _{cls}Required(TypedDict):")
        for prop in required:
            lines.append(f"    {prop['id']}: "
                         f"{_py_annotation(prop, cls)}"
                         f"  # {_safe_text(prop.get('display_name', ''))}"
                         "（主键）")
        lines.append("")
        lines.append(f"class {cls}(_{cls}Required, total=False):")
    else:
        lines.append(f"class {cls}(TypedDict, total=False):")
    lines.append(f'    """{title}（{_safe_text(object_type["id"])}）"""')
    if optional:
        for prop in optional:
            comment = _safe_text(prop.get("display_name", ""))
            if prop.get("type") in ("date", "datetime"):
                comment += "（ISO 字符串）"
            lines.append(f"    {prop['id']}: "
                         f"{_py_annotation(prop, cls)}  # {comment}")
    else:
        lines.append("    pass")
    return lines


_CLIENT_RUNTIME = '''

class OntologyApiError(Exception):
    """服务端返回非 2xx：status + 解析后的 payload（含 error 原因）。"""

    def __init__(self, status, payload):
        super().__init__(f"Ontology OS API {status}: {payload}")
        self.status = status
        self.payload = payload


class OntologyClient:
    """轻量客户端（标准库 urllib）：对象查询与动作调用。

    token 走 Authorization: Bearer（与服务端统一 token 注册表同
    口径）；本机回环演示模式可不传。
    """

    def __init__(self, base_url="http://127.0.0.1:8765", token=None,
                 timeout=30):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _request(self, method, path, body=None):
        data = (json.dumps(body, ensure_ascii=False).encode("utf-8")
                if body is not None else None)
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {self.token}"}
                        if self.token else {})})
        try:
            with urllib.request.urlopen(request,
                                        timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"error": raw}
            raise OntologyApiError(exc.code, payload) from exc

    def list_objects(self, object_type, q=None):
        query = {"type": object_type}
        if q:
            query["q"] = q
        result = self._request(
            "GET", "/api/objects?" + urllib.parse.urlencode(query))
        return result["objects"]

    def get_object_detail(self, object_type, object_id):
        path = "/api/objects/{}/{}".format(
            urllib.parse.quote(str(object_type), safe=""),
            urllib.parse.quote(str(object_id), safe=""))
        return self._request("GET", path)

    def get_object(self, object_type, object_id):
        return self.get_object_detail(object_type, object_id)["object"]

    def apply_action(self, action_id, target_id, params=None):
        path = "/api/actions/" + urllib.parse.quote(str(action_id),
                                                     safe="")
        return self._request("POST", path, {
            "target_id": target_id, "params": params or {}})
'''


def _client_method_lines(ontology):
    lines = []
    for ot in ontology.get("object_types") or []:
        if not _is_identifier(ot["id"]):
            continue
        cls = _class_name(ot["id"])
        title = _safe_text(ot.get("display_name") or ot["id"])
        lines += [
            "",
            f"    def list_{ot['id']}(self, q=None) -> list[{cls}]:",
            f'        """{title}列表（q 任一字段模糊搜索）。"""',
            f'        return self.list_objects({ot["id"]!r}, q=q)',
            "",
            f"    def get_{ot['id']}(self, object_id) -> {cls}:",
            f'        """{title}详情对象（按主键 '
            f'{_safe_text(ot.get("primary_key"))}）。"""',
            f'        return self.get_object({ot["id"]!r}, object_id)',
        ]
    for action in ontology.get("action_types") or []:
        if not _is_identifier(action["id"]):
            continue
        specs = action.get("parameters") or []
        required = [s for s in specs if s.get("required")
                    and _is_identifier(s["id"])]
        optional = [s for s in specs if not s.get("required")
                    and _is_identifier(s["id"])]
        signature = ["self", "target_id: str"]
        for spec in required:
            annotation = _TYPE_MAP.get(spec.get("type", "string"),
                                       _TYPE_MAP["string"])[1]
            signature.append(f"{spec['id']}: {annotation}")
        if optional:
            signature.append("*")
            for spec in optional:
                annotation = _TYPE_MAP.get(spec.get("type", "string"),
                                           _TYPE_MAP["string"])[1]
                signature.append(f"{spec['id']}: {annotation} | None = None")
        title = _safe_text(action.get("display_name") or action["id"])
        lines += [
            "",
            f"    def {action['id']}({', '.join(signature)}) -> dict:",
            f'        """{title}（目标类型 '
            f'{_safe_text(action.get("target_type"))}）。"""',
            "        params = {}",
        ]
        for spec in required:
            lines.append(f"        params[{spec['id']!r}] = {spec['id']}")
        for spec in optional:
            lines.append(f"        if {spec['id']} is not None:")
            lines.append(f"            params[{spec['id']!r}] = {spec['id']}")
        lines.append(f"        return self.apply_action("
                     f"{action['id']!r}, target_id, params)")
    return lines


def generate_python_client(ontology, published_version_id=None):
    """已发布本体定义 -> Python 类型桩/轻量客户端源码。"""
    version = (published_version_id if published_version_id is not None
               else ontology.get("version", "1"))
    lines = [
        '"""Ontology OS Python SDK（生成物，勿手改）。',
        "",
        f"按已发布本体定义生成（{_safe_text(ontology.get('name', 'ontology'))}，"
        f"发布版本 {_safe_text(version)}）。",
        "定义发布新版本后重跑：python3 -m ontology_os generate-sdk",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "import json",
        "import urllib.error",
        "import urllib.parse",
        "import urllib.request",
        "from typing import Literal, TypedDict",
        "",
        f"ONTOLOGY_NAME = {ontology.get('name', 'ontology')!r}",
        f"PUBLISHED_VERSION_ID = {version!r}",
        "",
    ]
    for ot in ontology.get("object_types") or []:
        lines += _typed_dict_lines(ot)
        lines.append("")
    lines.append(_CLIENT_RUNTIME.strip("\n"))
    lines += _client_method_lines(ontology)
    lines.append("")
    return "\n".join(lines)


# --- TypeScript SDK（阶段 3 最小版，TS 次之项） ---

_TS_TYPE_MAP = {
    "string": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "date": "string",       # ISO 字符串，不假装 Date 对象
    "datetime": "string",   # ISO 字符串
    "enum": "string",
}

_TS_RESERVED = {
    "break", "case", "catch", "class", "const", "continue", "debugger",
    "default", "delete", "do", "else", "enum", "export", "extends",
    "false", "finally", "for", "function", "if", "import", "in",
    "instanceof", "new", "null", "return", "super", "switch", "this",
    "throw", "true", "try", "typeof", "var", "void", "while", "with",
    "yield", "let", "static", "implements", "interface", "package",
    "private", "protected", "public", "type", "namespace", "declare",
    "abstract", "async", "await", "of", "readonly", "keyof", "infer",
    "is", "any", "unknown", "never", "string", "number", "boolean",
    "object", "symbol", "bigint", "undefined",
}

# 生成物里已占用的顶层名与 OntologyClient 方法名，定义转换后撞上
# 时跳过后者并注释标注（不自动改名，产物保持可预测）。
_TS_RESERVED_NAMES = {
    "OntologyClient", "OntologyApiError", "OntologyClientOptions",
    "OntologyObjectDetail", "ONTOLOGY_NAME", "PUBLISHED_VERSION_ID",
}
_TS_RESERVED_METHODS = {
    "constructor", "listObjects", "getObject", "getObjectDetail",
    "applyAction", "request",
}


def _ts_safe_text(value):
    """清洗拼进生成 TS 注释的自由文本：压单行并去掉注释定界符，
    尤其 ``*/`` 不能让 display_name 逃逸出块注释注入代码。"""
    text = _safe_text(value)
    return text.replace("/*", "/ *").replace("*/", "* /") \
        .replace("`", "'")


def _is_ts_identifier(name):
    return bool(re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name or "")) \
        and name not in _TS_RESERVED


def _camel_name(type_id):
    """snake_case / kebab-case id -> camelCase；转不出合法标识符
    返回 None（调用方跳过该便捷方法，通用入口仍可用）。"""
    parts = [p for p in re.split(r"[^0-9a-zA-Z]+", type_id or "") if p]
    if not parts:
        return None
    name = parts[0][:1].lower() + parts[0][1:] + "".join(
        p[:1].upper() + p[1:] for p in parts[1:])
    return name if _is_ts_identifier(name) else None


def _ts_annotation(prop):
    dictionary = prop.get("dictionary") or {}
    if prop.get("type") == "enum" and dictionary:
        return " | ".join(json.dumps(code, ensure_ascii=False)
                           for code in sorted(dictionary))
    return _TS_TYPE_MAP.get(prop.get("type", "string"), "string")


def _ts_property_lines(specs, required_ids):
    lines = []
    for spec in specs:
        key = spec["id"] if _is_ts_identifier(spec["id"]) \
            else json.dumps(spec["id"], ensure_ascii=False)
        optional = "" if spec["id"] in required_ids else "?"
        comment = _ts_safe_text(spec.get("display_name", ""))
        if spec.get("type") in ("date", "datetime"):
            comment = (comment + "（ISO 字符串）").strip()
        suffix = f"  // {comment}" if comment else ""
        lines.append(f"  {key}{optional}: {_ts_annotation(spec)};{suffix}")
    # 对象行/参数可能带定义外字段，不假装封闭（同 OpenAPI 口径）
    lines.append("  [key: string]: unknown;")
    return lines


_TS_CLIENT_HEAD = '''
export interface OntologyClientOptions {
  baseUrl?: string;
  token?: string;
  fetchFn?: typeof fetch;
}

export class OntologyApiError extends Error {
  readonly status: number;
  readonly payload: unknown;

  constructor(status: number, payload: unknown) {
    super(`Ontology OS API ${status}: ${JSON.stringify(payload)}`);
    this.name = "OntologyApiError";
    this.status = status;
    this.payload = payload;
  }
}

export interface OntologyObjectDetail {
  object_type: string;
  object: Record<string, unknown>;
  linked?: Record<string, unknown>;
  derived?: Record<string, unknown>;
  [key: string]: unknown;
}

/** 轻量客户端（全局 fetch，浏览器/Node 18+）：对象查询与动作调用。
 * token 走 Authorization: Bearer（与服务端统一 token 注册表同
 * 口径）；本机回环演示模式可不传。 */
export class OntologyClient {
  private readonly baseUrl: string;
  private readonly token: string | undefined;
  private readonly fetchFn: typeof fetch;

  constructor(options: OntologyClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? "http://127.0.0.1:8765")
      .replace(/\\/+$/, "");
    this.token = options.token;
    this.fetchFn = options.fetchFn ?? fetch;
  }

  private async request<T>(
    method: string,
    path: string,
    body?: unknown,
  ): Promise<T> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (this.token) {
      headers.Authorization = `Bearer ${this.token}`;
    }
    const response = await this.fetchFn(`${this.baseUrl}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    let payload: unknown = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = { error: text };
      }
    }
    if (!response.ok) {
      throw new OntologyApiError(response.status, payload);
    }
    return payload as T;
  }

  async listObjects<T = Record<string, unknown>>(
    objectType: string,
    q?: string,
  ): Promise<T[]> {
    const params = new URLSearchParams({ type: objectType });
    if (q) {
      params.set("q", q);
    }
    const result = await this.request<{ objects: T[] }>(
      "GET",
      `/api/objects?${params.toString()}`,
    );
    return result.objects;
  }

  async getObjectDetail(
    objectType: string,
    objectId: string,
  ): Promise<OntologyObjectDetail> {
    return this.request<OntologyObjectDetail>(
      "GET",
      `/api/objects/${encodeURIComponent(objectType)}/` +
        `${encodeURIComponent(objectId)}`,
    );
  }

  async getObject<T = Record<string, unknown>>(
    objectType: string,
    objectId: string,
  ): Promise<T> {
    const detail = await this.getObjectDetail(objectType, objectId);
    return detail.object as T;
  }

  async applyAction<T = Record<string, unknown>>(
    actionId: string,
    targetId: string,
    params: Record<string, unknown> = {},
  ): Promise<T> {
    return this.request<T>(
      "POST",
      `/api/actions/${encodeURIComponent(actionId)}`,
      { target_id: targetId, params },
    );
  }
'''


def generate_typescript_client(ontology, published_version_id=None):
    """已发布本体定义 -> TypeScript 类型桩/轻量客户端源码。

    interface 名（对象/动作参数）或 camelCase 方法名转换后重名时，
    确定性地跳过后者并在生成物注释标注，通用入口保留；不自动
    改名，避免产物不可预测。
    """
    version = (published_version_id if published_version_id is not None
               else ontology.get("version", "1"))
    lines = [
        "/** Ontology OS TypeScript SDK（生成物，勿手改）。",
        f" * 按已发布本体定义生成（{_ts_safe_text(ontology.get('name', 'ontology'))}，"
        f"发布版本 {_ts_safe_text(version)}）。",
        " * 定义发布新版本后重跑：python3 -m ontology_os generate-sdk",
        " */",
        "",
        "export const ONTOLOGY_NAME = "
        f"{json.dumps(ontology.get('name', 'ontology'), ensure_ascii=False)};",
        f"export const PUBLISHED_VERSION_ID = "
        f"{json.dumps(version, ensure_ascii=False)};",
        "",
    ]
    used_names = set(_TS_RESERVED_NAMES)
    object_ifaces = {}   # object_type id -> interface 名（跳过则不在内）
    for ot in ontology.get("object_types") or []:
        cls = _class_name(ot["id"])
        title = _ts_safe_text(ot.get("display_name") or ot["id"])
        if not _is_ts_identifier(cls) or cls in used_names:
            lines.append(
                f"// 跳过 interface {_ts_safe_text(cls)}"
                f"（{_ts_safe_text(ot['id'])}）：名称不合法或与已生成"
                "声明重名，通用入口 listObjects/getObject 仍可用。")
            lines.append("")
            continue
        used_names.add(cls)
        object_ifaces[ot["id"]] = cls
        lines.append(f"/** {title}（{_ts_safe_text(ot['id'])}） */")
        lines.append(f"export interface {cls} {{")
        lines += _ts_property_lines(
            ot.get("properties") or [], {ot.get("primary_key")})
        lines.append("}")
        lines.append("")
    action_params = {}   # action id -> 参数 interface 名
    for action in ontology.get("action_types") or []:
        cls = f"{_class_name(action['id'])}Params"
        title = _ts_safe_text(action.get("display_name") or action["id"])
        if not _is_ts_identifier(cls) or cls in used_names:
            lines.append(
                f"// 跳过 interface {_ts_safe_text(cls)}"
                f"（{_ts_safe_text(action['id'])}）：名称不合法或与已生成"
                "声明重名，通用入口 applyAction 仍可用。")
            lines.append("")
            continue
        used_names.add(cls)
        action_params[action["id"]] = cls
        specs = action.get("parameters") or []
        lines.append(f"/** {title}参数（{_ts_safe_text(action['id'])}） */")
        lines.append(f"export interface {cls} {{")
        lines += _ts_property_lines(
            specs, {s["id"] for s in specs if s.get("required")})
        lines.append("}")
        lines.append("")
    lines.append(_TS_CLIENT_HEAD.strip("\n"))
    used_methods = set(_TS_RESERVED_METHODS)
    for ot in ontology.get("object_types") or []:
        cls = object_ifaces.get(ot["id"])
        if cls is None:
            continue
        title = _ts_safe_text(ot.get("display_name") or ot["id"])
        for verb, ret, call in (
                ("list", f"Promise<{cls}[]>",
                 f"return this.listObjects<{cls}>"
                 f"({json.dumps(ot['id'], ensure_ascii=False)}, q);"),
                ("get", f"Promise<{cls}>",
                 f"return this.getObject<{cls}>"
                 f"({json.dumps(ot['id'], ensure_ascii=False)}, objectId);")):
            method = f"{verb}{cls}"
            if not _is_ts_identifier(method) or method in used_methods:
                lines.append(
                    f"  // 跳过便捷方法 {_ts_safe_text(method)}"
                    f"（{_ts_safe_text(ot['id'])}）：与已生成方法重名，"
                    "通用入口仍可用。")
                continue
            used_methods.add(method)
            arg = "q?: string" if verb == "list" else "objectId: string"
            lines += [
                "",
                f"  /** {title}{'列表' if verb == 'list' else '详情对象'} */",
                f"  async {method}({arg}): {ret} {{",
                f"    {call}",
                "  }",
            ]
    for action in ontology.get("action_types") or []:
        params_cls = action_params.get(action["id"])
        if params_cls is None:
            continue
        method = _camel_name(action["id"])
        title = _ts_safe_text(action.get("display_name") or action["id"])
        if method is None or method in used_methods:
            lines.append(
                f"  // 跳过便捷方法 {_ts_safe_text(method or action['id'])}"
                f"（{_ts_safe_text(action['id'])}）：名称不合法或与已生成"
                "方法重名，通用入口 applyAction 仍可用。")
            continue
        used_methods.add(method)
        specs = action.get("parameters") or []
        params_arg = f"params: {params_cls}" if any(
            s.get("required") for s in specs) else f"params: {params_cls} = {{}}"
        lines += [
            "",
            f"  /** {title}（目标类型 "
            f"{_ts_safe_text(action.get('target_type'))}） */",
            f"  async {method}(targetId: string, {params_arg})"
            ": Promise<Record<string, unknown>> {",
            "    return this.applyAction("
            f"{json.dumps(action['id'], ensure_ascii=False)}, targetId, "
            "params as Record<string, unknown>);",
            "  }",
        ]
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def generate_sdk(ontology, out_dir, published_version_id=None):
    """生成 openapi.json + ontology_client.py/.ts 到 out_dir，
    返回摘要。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    openapi = generate_openapi(ontology, published_version_id)
    client_source = generate_python_client(ontology,
                                           published_version_id)
    ts_source = generate_typescript_client(ontology,
                                           published_version_id)
    (out / "openapi.json").write_text(
        json.dumps(openapi, ensure_ascii=False, indent=2,
                   sort_keys=False) + "\n", encoding="utf-8")
    (out / "ontology_client.py").write_text(client_source,
                                            encoding="utf-8")
    (out / "ontology_client.ts").write_text(ts_source,
                                            encoding="utf-8")
    return {
        "out_dir": str(out),
        "files": ["openapi.json", "ontology_client.py",
                  "ontology_client.ts"],
        "object_types": [ot["id"]
                         for ot in ontology.get("object_types") or []],
        "actions": [a["id"] for a in ontology.get("action_types") or []],
        "published_version_id": published_version_id,
    }

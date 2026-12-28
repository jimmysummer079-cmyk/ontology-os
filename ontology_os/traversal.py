"""通用链接遍历（阶段 1）：按本体定义 link_types 遍历任意对象关联。

设计见 docs/generic-link-traversal.md。要点：
  - 双向：from 侧用 from.api、to 侧用 to.api 作为关联键；
  - 链接键解析：backing.from_property/to_property 显式声明优先，
    否则按「哪一侧带对方主键同名属性」推导外键侧，中间表用
    from_column/to_column 匹配两端主键；歧义（两侧都带、自链接无声明）
    跳过并在 diagnostics 说明，不猜；
  - 深度默认 1、上限 3；每链接 limit + 总节点上限，截断有标记；
  - 已访问节点输出 ref 占位防环；
  - row_filter/column_filter 可注入（与 MCP 网关 row_filter 同口径），
    被过滤对象不出现、不计数、不展开。
纯函数：不读库、不改输入。Store 在锁内取快照后调用。
"""

import copy

MAX_DEPTH = 3
MAX_LIMIT = 500
MAX_NODES = 1000


class TraversalError(ValueError):
    """起点类型/对象不存在等调用方错误（HTTP 状态由调用方映射）。"""


def _object_type(ontology, type_id):
    for ot in ontology.get("object_types", []):
        if ot.get("id") == type_id:
            return ot
    return None


def _pk_field(ontology, type_id):
    ot = _object_type(ontology, type_id)
    return (ot.get("primary_key") or "id") if ot else None


def _properties(ontology, type_id):
    ot = _object_type(ontology, type_id)
    if not ot:
        return set()
    return {p.get("id") for p in ot.get("properties", [])}


def resolve_link_keys(ontology, link):
    """解析链接的连接方式，返回 dict 或 None（不可遍历，reason 说明）。

    mode:
      from_fk    from 对象 from_property 值 = to 对象 to_property 值
      to_fk      to 对象 to_property 值 = from 对象 from_property 值
                 （与 from_fk 对称，区别在外键落在哪一侧对象上，
                  影响索引方向；匹配语义相同：两端属性等值连接）
      join_table 中间表 from_column/to_column 分别匹配两端主键
    实际上 from_fk/to_fk 都是等值连接，统一用 (from_property, to_property)
    表达即可；mode 只用于诊断与发布校验提示。
    """
    backing = link.get("backing") or {}
    from_type = (link.get("from") or {}).get("type")
    to_type = (link.get("to") or {}).get("type")
    if _object_type(ontology, from_type) is None or \
            _object_type(ontology, to_type) is None:
        return {"mode": None, "reason": "链接端点类型不存在"}
    if backing.get("kind") == "join_table":
        if not backing.get("from_column") or not backing.get("to_column"):
            return {"mode": None, "reason": "中间表链接缺 from_column/to_column"}
        return {"mode": "join_table",
                "from_property": backing["from_column"],
                "to_property": backing["to_column"],
                "table": backing.get("table")}
    if backing.get("from_property") and backing.get("to_property"):
        return {"mode": "explicit",
                "from_property": backing["from_property"],
                "to_property": backing["to_property"]}
    from_pk = _pk_field(ontology, from_type)
    to_pk = _pk_field(ontology, to_type)
    from_has = to_pk in _properties(ontology, from_type)
    to_has = from_pk in _properties(ontology, to_type)
    if from_type == to_type:
        return {"mode": None,
                "reason": "自链接须显式声明 from_property/to_property"}
    if from_has and to_has:
        return {"mode": None,
                "reason": "两侧都带对方主键同名属性，须显式声明连接键"}
    if from_has:
        return {"mode": "from_fk", "from_property": to_pk,
                "to_property": to_pk}
    if to_has:
        return {"mode": "to_fk", "from_property": from_pk,
                "to_property": from_pk}
    return {"mode": None,
            "reason": "两侧都没有对方主键同名属性，无法推导连接键"}


class _Index:
    """按需建索引：主键索引 + (类型, 属性) 值索引。"""

    def __init__(self, ontology, objects):
        self.ontology = ontology
        self.objects = objects
        self._by_pk = {}
        self._by_value = {}

    def by_pk(self, type_id):
        if type_id not in self._by_pk:
            pk = _pk_field(self.ontology, type_id)
            self._by_pk[type_id] = {
                str(o.get(pk)): o for o in self.objects.get(type_id, [])}
        return self._by_pk[type_id]

    def get(self, type_id, pk_value):
        return self.by_pk(type_id).get(str(pk_value))

    def by_value(self, type_id, prop):
        key = (type_id, prop)
        if key not in self._by_value:
            index = {}
            for obj in self.objects.get(type_id, []):
                if obj.get(prop) is not None:
                    index.setdefault(str(obj[prop]), []).append(obj)
            self._by_value[key] = index
        return self._by_value[key]


def traverse(ontology, objects, join_tables, type_id, pk_value, *,
             depth=1, limit=50, direction="both", link_ids=None,
             row_filter=None, column_filter=None):
    """从 (type_id, pk_value) 出发遍历关联，返回树形结果 dict。

    结果根节点：{object_type, id, object, depth, links, diagnostics,
                 depth_capped, node_count, truncated}
    起点不存在（或被 row_filter 过滤）抛 TraversalError。
    """
    if direction not in ("both", "outgoing", "incoming"):
        raise TraversalError(f"direction 不合法：{direction}")
    depth_capped = depth > MAX_DEPTH
    depth = max(0, min(int(depth), MAX_DEPTH))
    limit = max(1, min(int(limit), MAX_LIMIT))
    index = _Index(ontology, objects)
    start = index.get(type_id, pk_value)
    if start is None or (row_filter and not row_filter(type_id, start)):
        raise TraversalError(f"对象不存在：{type_id}/{pk_value}")

    diagnostics = []
    links_by_type = {}
    for link in ontology.get("link_types", []):
        if link_ids is not None and link.get("id") not in link_ids:
            continue
        if direction in ("both", "outgoing"):
            links_by_type.setdefault(link["from"]["type"], []).append(
                (link, "outgoing"))
        if direction in ("both", "incoming"):
            links_by_type.setdefault(link["to"]["type"], []).append(
                (link, "incoming"))

    visited = set()
    state = {"nodes": 0, "truncated": False}

    def view(tid, obj):
        out = copy.deepcopy(obj)
        return column_filter(tid, out) if column_filter else out

    def neighbours(tid, obj, link, side):
        """返回 (目标类型, api 名, [目标对象])；不可遍历返回 None。"""
        resolved = resolve_link_keys(ontology, link)
        if resolved["mode"] is None:
            entry = {"link_id": link.get("id"), "reason": resolved["reason"]}
            if entry not in diagnostics:
                diagnostics.append(entry)
            return None
        from_type, to_type = link["from"]["type"], link["to"]["type"]
        if side == "outgoing":
            target_type = to_type
            api = link["from"].get("api") or to_type
            my_value = obj.get(resolved["from_property"])
            target_prop = resolved["to_property"]
        else:
            target_type = from_type
            api = link["to"].get("api") or from_type
            my_value = obj.get(resolved["to_property"])
            target_prop = resolved["from_property"]
        if resolved["mode"] == "join_table":
            my_pk = str(obj.get(_pk_field(ontology, tid)))
            rows = (join_tables or {}).get(resolved["table"], [])
            if side == "outgoing":
                wanted = [r[resolved["to_property"]] for r in rows
                          if str(r.get(resolved["from_property"])) == my_pk
                          and r.get(resolved["to_property"]) is not None]
            else:
                wanted = [r[resolved["from_property"]] for r in rows
                          if str(r.get(resolved["to_property"])) == my_pk
                          and r.get(resolved["from_property"]) is not None]
            targets = [index.get(target_type, w) for w in wanted]
            return target_type, api, [t for t in targets if t is not None]
        if my_value is None:
            return target_type, api, []
        hits = index.by_value(target_type, target_prop).get(
            str(my_value), [])
        return target_type, api, list(hits)

    def walk(tid, obj, level):
        pk = _pk_field(ontology, tid)
        node = {"object_type": tid, "id": obj.get(pk),
                "object": view(tid, obj), "depth": level, "links": {}}
        visited.add((tid, str(obj.get(pk))))
        state["nodes"] += 1
        if level >= depth:
            return node
        for link, side in links_by_type.get(tid, []):
            found = neighbours(tid, obj, link, side)
            if found is None:
                continue
            target_type, api, targets = found
            if row_filter:
                targets = [t for t in targets
                           if row_filter(target_type, t)]
            items = []
            for target in targets[:limit]:
                if state["nodes"] >= MAX_NODES:
                    state["truncated"] = True
                    break
                tpk = _pk_field(ontology, target_type)
                if (target_type, str(target.get(tpk))) in visited:
                    items.append({"object_type": target_type,
                                  "id": target.get(tpk), "ref": True})
                else:
                    items.append(walk(target_type, target, level + 1))
            key = api if api not in node["links"] else f"{api}#{link.get('id')}"
            node["links"][key] = {
                "link_id": link.get("id"), "direction": side,
                "target_type": target_type, "total": len(targets),
                "truncated": len(targets) > len(items), "items": items}
        return node

    root = walk(type_id, start, 0)
    root["diagnostics"] = diagnostics
    root["depth_capped"] = depth_capped
    root["node_count"] = state["nodes"]
    root["truncated"] = state["truncated"]
    return root


def flatten(tree):
    """树 -> 平表行：{path, depth, link_id, direction, object_type, id, object}。"""
    rows = []

    def rec(node, path, link_id=None, direction=None):
        rows.append({"path": path, "depth": node.get("depth", 0),
                     "link_id": link_id, "direction": direction,
                     "object_type": node["object_type"], "id": node["id"],
                     "object": node.get("object")})
        for api, group in (node.get("links") or {}).items():
            child_path = f"{path}/{api}" if path else api
            for item in group["items"]:
                if item.get("ref"):
                    rows.append({"path": child_path,
                                 "depth": node.get("depth", 0) + 1,
                                 "link_id": group["link_id"],
                                 "direction": group["direction"],
                                 "object_type": item["object_type"],
                                 "id": item["id"], "object": None,
                                 "ref": True})
                else:
                    rec(item, child_path, group["link_id"],
                        group["direction"])

    rec(tree, "")
    return rows

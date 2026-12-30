# 函数运行时（沙箱 P1 使用说明）

设计与固有限制见 [function-runtime-sandbox.md](function-runtime-sandbox.md)。
P1 口径：限额墙钟/CPU 2s、内存 256MB、并发 4（声明只能调小，调大走
服务端环境变量 `ONTOLOGY_OS_FUNCTION_*_MAX`）；动作 `function_ref` 与
`edit_ops` 二选一；edit 集只允许目标对象 + 声明联动类型、上限 100 条；
函数发布强制展示源码 diff 与 hash，双人确认开关
`ONTOLOGY_OS_FUNCTION_PUBLISH_CONFIRM=1`（默认关）。

## 声明

定义顶层 `functions` 数组（草稿 CRUD：`/api/draft/functions`）：

```json
{
  "id": "escalate_with_note",
  "display_name": "升级并标注",
  "runtime": "python-subprocess",
  "entrypoint": "main",
  "target_type": "purchase_order",
  "source": "def main(ctx):\n    return {'edits': [{'object_type': 'purchase_order', 'object_id': ctx['target']['po_no'], 'property': 'status', 'value': 'escalated'}], 'message': '已升级'}",
  "inputs": [],
  "edit_targets": [{"object_type": "purchase_order",
                    "properties": ["status"]}],
  "limits": {"timeout_seconds": 2, "memory_mb": 256}
}
```

动作声明 `"function_ref": "escalate_with_note"`（与 `edit_ops` 二选一）。

## 函数接口

`main(ctx)`，ctx 含 `target`（目标快照）、`inputs`（按声明 inputs
解析的关联对象）、`params`、`as_of`、`definition_version`。
返回 `{"edits": [{object_type, object_id, property, value}], "message",
"breakdown"}`。edit 集是提议：父进程整批校验白名单/类型/枚举/存在性/
状态机，任一不合法整批拒绝；落库走动作引擎原守卫链同事务审计。
函数不能直接写库、读文件、联网或起子进程；只能 import 纯计算白名单
（math/statistics/decimal/fractions/datetime/calendar/collections/
itertools/functools/re/json）。

## 接口

- `POST /api/draft/functions/try`（config）：试跑草稿函数，只回提议。
- `POST /api/actions/<id>/propose`（action）：动作 dry-run，走完整
  守卫链不落库不写审计。
- 发布：`GET /api/definitions/diff` 的 `function_changes` 含源码 diff
  与前后 sha256；含函数变更的发布须带 `function_diff_ack: true`，
  双人确认开启时另带异于发布人的 `function_confirm_by`。
- `GET /api/health` 的 `function_sandbox` 报告实际隔离强度。

## 部署

Docker 镜像已改非 root（uid 10001）；已有 root 所有的 `/data` 卷升级
时先 `chown -R 10001:10001`。强隔离（只读 FS/seccomp/网络命名空间）
仍是部署层 P2/P3，落地前函数作者信任等级等同发布角色。

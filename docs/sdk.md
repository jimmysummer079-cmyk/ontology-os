# SDK 生成（阶段 3 最小版）

按**已发布**本体定义生成 OpenAPI 描述 + Python / TypeScript
类型桩与轻量客户端，覆盖对象查询与动作调用。生成是确定性的：
同定义同产物，可进版本库 diff 审查；定义发布新版本后重跑一条
命令跟上。

## 一条命令重跑

```bash
python3 -m ontology_os generate-sdk            # 默认文件库定义 -> ./sdk/
python3 -m ontology_os generate-sdk --db :memory: --out sdk   # 种子定义
```

生成物：

| 文件 | 内容 |
|---|---|
| `sdk/openapi.json` | OpenAPI 3.0.3：真实路由 `/api/objects`、`/api/objects/{type}/{id}`、`/api/actions/{action_id}`；每个对象类型一个 component schema（属性类型/枚举/主键 required），每个动作一个 `<Action>Request` schema（target_id + 类型化 params、必填参数 required） |
| `sdk/ontology_client.py` | Python 客户端（标准库 urllib，零依赖）：每个对象类型一个 `TypedDict`（枚举属性为 `Literal` 别名、主键必填其余可选），每个动作一个带类型签名的便捷方法 |
| `sdk/ontology_client.ts` | TypeScript 客户端（全局 fetch，浏览器/Node 18+，零依赖）：每个对象类型一个 `interface`（枚举属性为字面量联合、主键必填其余可选），每个动作一个参数 `interface` 与 camelCase 便捷方法 |

仓库内 `sdk/` 是按种子已发布定义（发布版本 1）生成的产物；
测试断言它与重新生成逐字节一致，定义变更后忘了重跑会被测试拦下。

## 使用

```python
import sys
sys.path.insert(0, "sdk")
from ontology_client import OntologyClient, OntologyApiError

client = OntologyClient("http://127.0.0.1:8765")  # token=... 可选
orders = client.list_purchase_order()              # list[PurchaseOrder]
supplier = client.get_supplier("SUP-001")          # Supplier
client.expedite_po("PO-2026-001", note="加急")     # 动作便捷方法
client.reschedule_po("PO-2026-001", "2026-12-28")  # 必填参数位置传
try:
    client.escalate_po("PO-2026-003")              # 冻结单
except OntologyApiError as exc:
    print(exc.status, exc.payload)  # 422 + 状态机拒绝原因
```

通用入口也在：`list_objects(type, q)`、`get_object(type, id)`、
`get_object_detail(type, id)`（含 linked/derived）、
`apply_action(action_id, target_id, params)`。
token 走 `Authorization: Bearer`，与服务端统一 token 注册表同口径；
本机回环演示模式可不传。

TypeScript 版同口径，方法名用 camelCase，动作参数传对象：

```ts
import { OntologyClient, OntologyApiError } from "./ontology_client";

const client = new OntologyClient({ baseUrl: "http://127.0.0.1:8765" });
const orders = await client.listPurchaseOrder();   // PurchaseOrder[]
const supplier = await client.getSupplier("SUP-001");
await client.expeditePo("PO-2026-001", { note: "加急" });
await client.reschedulePo("PO-2026-001", { new_date: "2026-12-28" });
try {
  await client.escalatePo("PO-2026-003");          // 冻结单
} catch (exc) {
  if (exc instanceof OntologyApiError) {
    console.log(exc.status, exc.payload);          // 422 + 拒绝原因
  }
}
```

通用入口：`listObjects(type, q)`、`getObject(type, id)`、
`getObjectDetail(type, id)`、`applyAction(actionId, targetId, params)`。
路径段走 `encodeURIComponent`，`baseUrl` 尾斜杠自动归一化；
非 2xx 抛 `OntologyApiError`（带 `status` 与 `payload`，payload
非 JSON 时包成 `{ error: 原文 }`，无内容响应 payload 为 `null`）。

## 边界（最小版）

- 只覆盖对象查询与动作调用；对象集、规则试跑、配置面草稿/发布、
  CSV 导入等不在 SDK 面内（仍走 HTTP API）。
- 日期/时间属性在 JSON 里是 ISO 字符串，类型桩标 `str`/`string`
  不假装 `date`/`Date` 对象；对象行可能带定义外字段，schema
  不封闭（`additionalProperties: true`，TS interface 带索引签名）。
- interface 名或 camelCase 方法名转换后重名时，确定性跳过后者
  并在生成物注释标注（不自动改名），通用入口仍可用。

# 派生属性声明化（阶段 1）

延期风险分、齐套率等派生指标不再是运行时写死的函数调用，而是本体
定义 `derived_properties` 里的声明：配置面可看可改，发布后运行时
按已发布声明求值。

## 声明形态

```json
{
  "id": "delay_risk_score",
  "display_name": "延期风险分",
  "description": "0-100，越高越危险……",
  "object_type": "purchase_order",
  "type": "number",
  "unit": "分",
  "function_ref": "delay_risk_score",
  "parameters": {"delay_weight": 40, "delay_cap_days": 14, "...": "..."},
  "inputs": [
    {"alias": "supplier", "object_type": "supplier",
     "cardinality": "one", "match": {"supplier_code": "supplier_code"}},
    {"alias": "inventory", "object_type": "inventory",
     "cardinality": "many", "match": {"material_code": "material_code"}}
  ],
  "breakdown_key": "risk_factors"
}
```

- `function_ref` 只能引用内置注册函数（`delay_risk_score` / `kit_rate`，
  见 `ontology_os/derived.py` 的 `PARAMETER_SPECS`），不接受任意代码
  或表达式——与规则受限求值器同一信任边界。
- `parameters` 是可调权重/口径：风险分的四项权重、封顶天数、等级分、
  无库存中性分；齐套率是否计入可用库存/已到货。未知参数、类型错误、
  超范围在发布校验时清单式拒绝。
- `inputs` 声明求值要读的关联对象：`match` 是
  `{目标对象字段: 关联对象字段}` 等值匹配，`cardinality=one` 取首个、
  `many` 取全部。发布校验查两端字段都是真实属性。
- `breakdown_key` 是拆解在 `derived` 结果里的键
  （`risk_factors` / `kit_breakdown`，与旧口径兼容）。

## 运行时

- 工作台、对象详情、MCP `call_function` 都按已发布声明求值；
  草稿改动发布后才生效，回滚随定义版本一起回滚。
- 结果形状不变：`derived = {delay_risk_score, risk_factors, kit_rate,
  kit_breakdown}`。删掉某条声明并发布后，该指标不再出现。
- 旧已发布定义没有 `derived_properties` 键时用与种子等价的兼容默认；
  显式空数组表示无派生属性。
- 声明非法（未注册 `function_ref`、参数越界）本应在发布校验被拦下；
  若旧数据里混入，运行时该项值为 `null` 并附 `<id>_error` 明示，
  不让工作台/详情整体崩掉。

## 配置面与 API

配置面「派生属性」页签列出全部声明，可改显示名、说明、目标类型、
`function_ref`、参数与 inputs，保存进草稿；发布弹窗的差异里有
「派生属性」一节。

| 接口 | 说明 |
|---|---|
| `POST /api/draft/derived-properties` | 新增声明（id 重复 422） |
| `PUT /api/draft/derived-properties/<id>` | 改声明/参数（不存在 404） |
| `DELETE /api/draft/derived-properties/<id>` | 删声明 |

均为 config 权限（与草稿编辑同口径）。`GET /api/ontology` 与
`GET /api/draft` 的 ontology 里带 `derived_properties`。

## 阶段 1 边界

只做声明化与参数化：不做任意表达式派生、不做跨对象聚合 DSL、
不做物化缓存（物化规划器另见 `docs/materialization-planner.md`）。
新增内置函数时在 `derived.PARAMETER_SPECS` 注册参数规格，并在
`derived.evaluate` 里接线，声明与校验自动跟上。

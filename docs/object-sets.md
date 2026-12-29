# 对象集（阶段 1）方案 + 最小版

状态：最小版已落地（沙悟净，2026-12-28），语义以本文为准，评审修改随
PR/patch 进行。目标：按「类型 + 过滤条件」圈一组对象，保存后可复用，
工作台队列与批量处置基于对象集（ROADMAP 阶段 1 第 4 项）。

## 1. 两种形态

| 形态 | 定义 | 成员语义 | 典型用途 |
|---|---|---|---|
| `dynamic` | `object_type` + `filter` 查询 DSL | 每次求值按当前数据持续命中，状态变了成员随之增减 | 延期队列、高危清单、预警队列 |
| `static` | `object_type` + `object_ids` 主键列表 | 成员固定、按声明顺序；对象已删时求值以 `missing_ids` 明示，不静默丢弃 | 人工圈定的处置名单、复盘样本 |

保存的是**定义**，不是命中快照：`object_sets` 表只存定义 JSON +
作者/时间。dynamic 因此不需要失效/刷新机制——求值即最新；
static 的失效也只在求值时暴露（`missing_ids`），不在保存时拦截，
因为对象可能稍后才同步进来。

定义按**已发布**本体校验：`object_type` 必须存在，过滤里的
`property` 必须是该类型的属性（或主键）。草稿里新建的类型要先发布，
对象集才能引用——与运行时只读已发布版的口径一致。类型被删并发布后，
已保存对象集求值会报定义不合法（422），不返回空集冒充「没命中」。

## 2. 过滤 DSL

声明式 JSON，不用表达式字符串：与规则三联体的表达式求值分开，
配置面将来可做表单编辑，也不需要为对象集再开一个求值器。

```json
{
  "id": "delayed_open_po",
  "display_name": "延期未冻结采购订单",
  "object_type": "purchase_order",
  "kind": "dynamic",
  "filter": {"all": [
    {"property": "delay_days", "op": "gt", "value": 0},
    {"property": "status", "op": "ne", "value": "frozen"}
  ]}
}
```

- 分组：`{"all": [...]}` / `{"any": [...]}` / `{"not": 条件}`，可嵌套
  （上限 5 层、总条件 50 条）；裸列表等价于 `all`；空过滤 = 该类型全部。
- 叶子：`{property, op, value}`，`op` ∈
  `eq ne gt gte lt lte in not_in contains exists not_exists between`。
  `in/not_in` 的 value 是列表，`between` 是 `[下限, 上限]`（含端点），
  `contains` 是不分大小写的子串，`exists/not_exists` 不需要 value。
- 比较语义：字段缺失/`None` 时只有 `ne`（value 非空）与 `not_exists`
  命中；类型不可比（如字符串与数字比大小）一律不命中、不抛错——
  数据形状漂移时集合变小是可观察的，崩溃不是。
- `id` 须为小写蛇形标识（`^[a-z][a-z0-9_]{0,63}$`），与规则/动作 id
  同口径；`kind` 缺省时有 `object_ids` 推断 static，否则 dynamic。

## 3. 入口与输出

- 模块函数：`object_sets.normalize_definition(ontology, definition)` /
  `object_sets.evaluate(ontology, objects, definition, limit=None)`。
  纯函数，不读库、不改输入；定义不合法抛 `ObjectSetError` 带错误清单。
- Store 入口：`create_object_set / update_object_set / delete_object_set /
  list_object_sets / get_object_set / preview_object_set（不保存先求值）/
  evaluate_object_set`，以及批量处置的 `preview_batch_action /
  apply_batch_action`（§4）。保存/更新返回定义 + 当场求值结果，
  配置者立刻能看到圈中了谁。
- API：
  - `GET /api/object-sets` 定义列表；`POST /api/object-sets` 保存
    （`{object_set}`，id 重复 422）；`PUT/DELETE /api/object-sets/<id>`
    更新/删除定义（删除不影响对象数据）。
  - `POST /api/object-sets/preview` 不保存先求值；
    `GET /api/object-sets/<id>` 与 `POST /api/object-sets/<id>/evaluate`
    返回定义 + 当前求值。
  - `POST /api/object-sets/<id>/batch-action`
    `{action_id, params, dry_run}` 批量处置（§4）。
- CLI（可运行入口）：

  ```bash
  python3 -m ontology_os object-set --db :memory: \
    --definition '{"id":"delayed_po","object_type":"purchase_order",
      "filter":{"all":[{"property":"delay_days","op":"gt","value":0}]}}'
  # 加 --save 保存定义复用；--id delayed_po 求值已保存对象集；
  # --limit N 只截断对象明细
  ```

- 求值输出：`{object_set, object_type, kind, count, object_ids, objects,
  missing_ids, truncated}`。`limit` 只截断 `objects` 明细，
  `count/object_ids` 始终全量——批量处置前能确切知道将作用于多少对象。
  dynamic 按主键序返回（Store 载入顺序），static 按声明顺序。

## 4. 与规则和动作的衔接（批量处置）

对象集本身只圈对象，不处置。处置走既有动作引擎，不新开写路径：

- **预检** `preview_batch_action(set_id, action_id, params, actor)`
  （API `dry_run: true`）：逐目标按单动作同一条守卫链真查——参数
  校验、`submission_criteria` 规则（按 bindings 组装上下文）、累计
  上限、副本上试算 `edit_ops` 后查状态机转换——报每个目标
  `eligible / reason / rule_id`，拒绝原因与执行逐条 outcome 同口径
  （如冻结单批量升级，预检即报「非法状态转换：frozen → escalated」）。
  不改数据、不写审计。幂等键冲突等执行期状态仍以执行结果为准，
  数据在预检后变化时执行仍逐个真查。
- **执行** `apply_batch_action(set_id, action_id, params, actor)`：
  逐目标调用 `apply_action` 走完整链路（规则真查、edit_ops、
  edits+审计、幂等）。单个被拒不中断整批，结果逐条报
  `applied/rejected + message + rule_id`，部分成功明示不掩盖；
  static 的失效主键也逐条报 rejected。`params` 带 `idempotency_key`
  时按目标派生子键（`<key>:<target_id>`），整批可安全重试不重复执行。
- **护栏**：动作 `target_type` 必须与对象集 `object_type` 一致，
  否则整批拒绝；单次批量上限 100 个目标，超限要求收窄过滤分批，
  不做静默截断处置。
- 权限：求值/预览走 `read`，保存/更新/删除定义走 `config`，
  批量处置走 `action`（与单动作同口径，actor 只取身份主体）。
  行级过滤与 MCP 工具（对象集作为 query 入参）留待阶段 2/3 权限设计
  一起接，接口形状已预留（求值是纯函数，可注入 row_filter 同遍历口径）。

## 5. 用户面界面

用户面「对象集」页签（`frontend/src/components/ObjectSets.jsx`，
构建产物随仓库分发，克隆即跑）：

- 左侧对象集列表（dynamic/static 徽标 + 对象类型），点选看当前命中；
  「新建对象集」预置「延期采购订单」示例（delay_days > 0），
  条件行可增删（属性/运算符/值，in/between 逗号分隔），
  static 形态填主键列表。
- 「预览命中」不保存先求值看命中表；「保存对象集」落库后出现在列表，
  已保存定义可编辑（扁平条件）/删除，嵌套过滤定义界面明示改用 API/CLI。
- 选中后批量处置区：动作下拉只列 target_type 匹配的动作，参数按
  动作定义渲染（改期出日期框）；「批量预检」逐条报可处置/会被哪道
  守卫（规则/累计上限/状态机）拒绝及原因；「批量执行」确认后逐条执行，结果横幅明示全部成功/
  部分成功/全部被拒，逐条结果表带原因与规则 id，执行后命中自动刷新。
- 命中行「详情」跳对象浏览器。

## 6. 不做（后续阶段）

- 工作台队列改走对象集定义（现工作台仍是延期订单硬编码队列；
  对象集有自己的用户面页签，工作台切换另行排期）。
- 跨类型对象集、链接遍历派生集合（search around 存为集）、集合运算
  （并/交/差）、聚合指标。DSL 只圈单类型属性条件。
- 对象集版本化/草稿发布：定义保存即生效（它不改变运行时语义，
  只是查询），与本体定义草稿/发布分开；需要评审流时再并入发布中心。

## 7. 测试要点

`tests/test_object_sets.py`（16 条）：

- dynamic：类型+过滤、嵌套 all/any/not、between/contains/exists、
  空过滤=全类型、limit 只截明细、成员随数据变化（改期清零后退出集合）。
- static：声明顺序、去重、失效主键进 `missing_ids`。
- 校验：坏 id/未知类型/未知属性/未知 op/in 非列表/static 空列表
  全部 422 带清单。
- 保存复用：CRUD、id 重复拒绝、文件库重开后定义仍在、reset 清空。
- 批量：预检报规则/累计上限/状态机拒绝且不写审计、预检与执行口径
  一致、执行部分成功逐条报、dry_run、
  类型不一致整批拒绝、幂等键派生防重复执行。
- 入口：路由权限映射、CLI 子命令可运行并输出求值 JSON。
- 界面（tests/test_object_sets_ui.py）：组件含列表/新建/预览/预检/
  批量执行入口且真调 API、App 挂用户面页签、构建产物含界面文案
  且 index 引用资产齐全（防只改源码忘重建 static）。

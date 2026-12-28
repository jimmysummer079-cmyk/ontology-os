# P0-2 定义与运行时对齐：方案与最小版

> 工单来源：蟹道人代码走查 P0-2。问题一句话：动作定义可编辑可发布，但运行时
> 仍硬编码三动作、只认采购订单，提交条件除改期外不执行，界面文案与实际不符。
> 本文档记录最小版的设计、范围、失败模式与验证方式；对应 ROADMAP 阶段 1
> 「声明式动作 edits + 提交条件动态绑定」。

## 1. 现状梳理（改前）

| 方面 | 改前行为 | 问题 |
|---|---|---|
| 动作执行 | `store.apply_action` 按 action_id 分发到 `_expedite/_reschedule/_escalate` 三个硬编码 handler | 改定义不改变执行逻辑 |
| 目标对象 | 固定 `get_object("purchase_order", target_id)`，报错写死「采购订单不存在」 | 改 `target_type` 无效，还会静默按采购订单处理 |
| 提交条件 | 只有改期真查 `reschedule_within_7d`（写死规则 id）；催交/升级的 `submission_criteria` 引用从不执行 | 配置者勾选规则发布后以为生效，实际不门禁 |
| 守卫 | 催交冻结拦截写死在 handler 里 | 制度不在定义里，配置面看不见 |
| edits | 定义里是人类可读字符串，运行时不读 | 「声明式 edits」名不副实 |
| 界面文案 | 「先过提交条件…再改状态」 | 与实际（除改期外不过）不符 |

## 2. 设计

运行时只认**已发布版**动作定义，一条流水线（`Store.apply_action`）：

```
查动作定义 -> 按 target_type 找目标（只读类型明确拦截）
  -> 按 parameters 定义校验参数（必填/类型）+ 推导 reschedule_days
  -> submission_criteria 逐条真查（全部为真才放行）
  -> edit_ops 声明式编辑（副本上执行，成功才写回）
  -> 对象 + edits + audit 同事务落库；拒绝写 audit（rejected）不写 edits
```

### 2.1 声明式 edit_ops

动作定义新增 `edit_ops`（机执行），原 `edits` 字符串保留为人类可读说明，
两者并存以兼容旧版本定义与已分发的前端构建产物。每条 op：

```json
{"op": "set", "property": "expedite_count",
 "value_expr": "target.expedite_count + 1"}
{"op": "set", "property": "status", "value": "expediting",
 "when": {"property": "status", "not_in": ["escalated", "rescheduled"]}}
{"op": "set", "property": "promise_date", "value_from_param": "new_date"}
{"op": "set", "property": "delay_days",
 "value_expr": "target.delay_days - params.reschedule_days", "min": 0}
```

- 值来源三选一：`value`（常量）/ `value_from_param`（动作参数）/
  `value_expr`（受限规则求值器表达式，根为 `target` / `<target_type>` /
  `params`，与规则表达式同一套白名单，绝不 eval 任意代码）。
- `when` 条件：`in` / `not_in` / `equals` / `not_equals`，按执行到该条时
  的当前值判断（顺序执行，后条能看到前条结果）。
- `min`/`max` 数值钳制（如延期天数不为负）。
- 发布校验（`validate_draft`）与运行时共用 `_edit_ops_errors`：
  op 结构、值来源唯一、`value_expr` 合法、`property` 必须属于
  `target_type` 的属性——只改 target_type 不改 edit_ops 会在发布时被拦。
- 兼容：旧版本定义没有 `edit_ops` 时，仅内置三动作使用与种子定义等价的
  兼容默认（`_LEGACY_EDIT_OPS`）；未知动作缺 `edit_ops` 直接拒绝，
  不静默套用采购订单逻辑。

### 2.2 submission_criteria 动态绑定

- 逐条解析 `rule:<id>`（或裸 id），规则必须在已发布定义中，缺失即拒绝。
- 上下文按规则 `bindings` 动态组装（`_rule_context`）：绑定
  `object_type == target_type` 的别名根指向目标对象（附推导字段
  `reschedule_days`，使既有改期规则 `order.reschedule_days` 不变）；
  其他类型按同名字段值相等关联查找（如
  `purchase_order.supplier_code == supplier.supplier_code`，命中字段
  最多者胜）。另固定提供 `target` / `<target_type>` / `params` 根。
- **fail-closed**：规则为假、规则缺失、表达式无法求值（缺字段/缺关联
  对象）一律拒绝，详情带 `rule_id/prose_zh/expression/projection_zh/
  context`，审计 `outcome=rejected` 且 `rule_ref` 指向该规则。
- 成功结果带 `submission_criteria: [{rule_id, ok}]`，审计 `rule_ref`
  取第一条提交条件（与改前改期审计形状一致）。
- 催交的冻结守卫从硬编码改为种子规则 `expedite_not_frozen`
  （`order.status != 'frozen'`），挂在催交的 `submission_criteria` 上，
  配置面可见、可改。
- 升级默认仍无门禁：`escalation_required` 是判定规则，只标注
  `escalation_required_by_rule`，人工可主动升级；配置者把它加进
  `submission_criteria` 后即按门禁真查（有测试覆盖）。

### 2.3 target_type 按定义走

- 目标按定义 `target_type` 的主键查找；找不到时报错写明目标类型与
  `target_type=<type>`，提示确认 id 属于该类型，不静默按采购订单处理。
- `target_type` 为只读对象类型（如客户订单）时明确拒绝。
- `_commit_action` 按目标类型落库（对象/edits/audit），不再写死
  `purchase_order`/`po_no`。

### 2.4 界面文案

`frontend/src/components/Actions.jsx`：顶部说明改为与实际一致的流水线
描述（按 target_type 找目标、提交条件逐条真查不过就拒绝、无提交条件
不做规则门禁）；`edits` 标注为人类可读说明，新增 `edit_ops` JSON
编辑器（保存时校验 JSON 数组）；提交条件空态文案同步修正。
注：`ontology_os/static/` 是已分发构建产物，需 `make build-frontend`
（Node ≥ 18）重新构建后界面才更新；旧构建产物与新定义兼容
（`edits` 仍是字符串，保存动作定义时会原样带回 `edit_ops`）。

## 3. 最小版范围与非目标

做：三动作定义驱动、任意已发布动作的 criteria/edit_ops/target_type
按定义执行、发布校验拦截不一致、文案对齐、补测。

不做（后续阶段）：新增动作类型的配置入口（当前只能改既有动作定义，
但引擎已通用）；关联对象按链接定义通用遍历（现为同名字段关联的
最小实现，多候选时取命中字段最多者，歧义场景需链接遍历阶段解决）；
副作用 side_effects 真执行（仍模拟、只写审计）；决策表；对象集批量动作。

## 4. 失败模式

| 失败 | 行为 |
|---|---|
| 提交条件为假 | 拒绝 + 审计 rejected，状态不变，详情含规则原文/投影/上下文 |
| 提交条件规则缺失/无法求值 | fail-closed 拒绝，不静默放行 |
| edit_ops 结构不合法/属性不属于目标类型 | 发布校验拦截；运行时再查一遍并拒绝 |
| edit_ops value_expr 无法求值 | 拒绝；编辑在副本上执行，不留半成品状态 |
| target_type 不存在/只读/目标 id 不属于该类型 | 明确报错（含 target_type），不按采购订单兜底 |
| 参数缺失/类型不符/日期格式错 | 按参数定义拒绝并说明 |
| 旧版本定义无 edit_ops | 内置三动作走兼容默认；未知动作拒绝 |

## 5. 验证方式

`make test`（零依赖标准库 unittest）：基线 27 个 + 新增
`tests/test_runtime_alignment.py` 8 个，全部走草稿→发布→运行时真实路径：

- 给催交加新规则（催交次数 < 1）后：已催交单按规则拒绝
  （状态不变、审计 rejected、rule_ref 正确），未催交单放行且
  两条提交条件都真查；
- 绑定供应商等级的规则：上下文动态关联供应商，B 级拒绝、A 级放行；
- 把 `escalation_required` 配成升级提交条件后：不满足拒绝、满足放行；
- 改 target_type 到供应商并同步 edit_ops：按定义改供应商等级；
  再用采购订单号执行被明确拦截（报错含 target_type=supplier）；
- 只改 target_type 不改 edit_ops：发布校验拦截；
- target_type 改只读客户订单：明确拒绝；
- 只改 edit_ops（催交增量 +1→+2）不改代码即生效；
- 现有三动作回归：冻结催交被规则拒绝、正常催交、改期超限拒绝/
  合法改期扣减延期、人工主动升级、未知动作/目标报错。

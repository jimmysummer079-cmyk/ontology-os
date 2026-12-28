# 决策表（阶段 1）

决策表是规则三联体的表形态：整表对应一条三联体规则——
语文原文 `prose_zh` 写业务意图，条件列即字段绑定（与三联体 `bindings`
同形态：`alias` / `label_zh`），每行条件拼成的表达式是机执行形态，
中文投影复用 `rules.chinese_projection` 逐行生成，审核者读到的就是执行的。

## 语义

- **命中策略 `hit_policy`**：`first` 首行命中即停；`collect` 收集全部命中行。
  ROADMAP 提到的 UNIQUE/PRIORITY 预留，最小版先 first/collect。
- **条件列 `condition_columns`**：每列绑定一个字段别名；单元格是一元测试
  片段（如 `> 3`、`== 'A'`、`in ['A', 'B']`），空单元格表示任意。
  单元格拼成完整表达式后复用现有规则求值器（`ontology_os.rules`），
  不新造表达式语言；单元格也可直接写完整表达式。
- **动作列 `action_columns`**：输出字段名与中文标签；单元格为常量，
  或 `{"expression": "..."}` 时在上下文中求值。
- **行 `rows`**：每行带 `id` 与可选 `prose_zh`（该行意图的语文原文）。

定义形态见 `ontology_os/decision_tables.py` 的 `DEMO_TABLE`
（供应商交付延期处置分级，与供应链样例同域）。

## 校验（`validate_table`）

- 结构：命中策略枚举、条件/动作列非空、每行条件与动作数与列数对齐、
  行 id 与动作列名唯一。
- 表达式：每行拼成的表达式与动作表达式用规则校验器校验，
  诊断带行定位（如残缺单元格 `<=`）。
- 重叠：`first` 策略下后行被前行全空条件或相同条件覆盖时，
  报不可达行 warning。
- 空洞：无全空兜底行时报 warning；试跑无命中返回空结果，不抛异常。
- 类型：最小版记录常量类型，后续与绑定属性类型对齐校验。

## 试跑与中文投影

```python
from ontology_os.decision_tables import evaluate_table, DEMO_TABLE, DEMO_CONTEXT
evaluate_table(DEMO_TABLE, DEMO_CONTEXT)
# {"hit_policy": "first", "hit_rows": ["r1"],
#  "results": [{"action": "escalate"}], "projection_zh": [...], "warnings": []}
```

演示入口：`python3 -m ontology_os.decision_tables`；
界面入口：服务启动后打开 `/static/decision-tables.html`
（样例表试跑页，改延期天数/供应商等级/命中策略即时看命中行）。

## 后端接口

试跑页走后端接口判定，页面本身不做本地判定：

| 接口 | 权限 | 说明 |
|---|---|---|
| `GET /api/decision-tables/demo` | read | 演示表定义 + 默认 context + 逐行中文投影 + warning |
| `POST /api/decision-tables/try` `{context, hit_policy}` | read | 演示表试跑；`hit_policy` 只接受 `first`/`collect`，非法值 422 |
| `POST /api/decision-tables/evaluate` `{table, context}` | config | 任意表试跑；表内含表达式，与草稿表达式求值同口径，viewer 被拒 |

响应含 `hit_policy`、`hit_rows`、`results`、`hits`（每行
`row_id`/`prose_zh`/`projection_zh`/`result`/`explanation_zh`）、
总 `explanation_zh`（无命中时明说落在规则空洞）、逐行
`projection_zh` 与 `warnings`（不可达行、规则空洞）。
`evaluate` 对表本身有体积上限：不超过 100 行、条件/动作各不超过
20 列、单元格不超过 1000 字符、整表不超过 64KB；`context` 与
`/api/rules/evaluate` 同口径（不超过 4KB、嵌套不超过 3 层、标量叶子）。

## 未含（后续阶段）

配置面可编辑决策表并随草稿发布/回滚、UNIQUE/PRIORITY 命中策略、
条件列类型与绑定属性对齐、决策表作为 submission_criteria 引用。

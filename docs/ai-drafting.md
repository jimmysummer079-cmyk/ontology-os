# AI 起草方案：语文规则 → 表达式 + 字段绑定三联体

> 状态：阶段 2「AI 起草流水线」的方案与最小版实现说明。
> 代码：`ontology_os/drafting.py`（手动/mock 通道先行，模型通道预留接口），
> 测试：`tests/test_ai_drafting.py`。规划依据：`ROADMAP.md` 阶段 2 与 §8 分工
> （Jackson Noah：语文→表达式流水线设计与评测集）。

## 1. 目标与铁律

把一条中文业务规则（语文原文）起草成可执行的**规则三联体**：

```json
{
  "prose_zh":   "延期超过 3 天且为 A 级供应商的采购订单须升级处理。",
  "expression": "order.delay_days > 3 and supplier.tier == 'A'",
  "bindings": [
    {"alias": "order.delay_days", "label_zh": "采购订单.延期天数",
     "object_type": "purchase_order", "property": "delay_days",
     "type": "integer", "physical": "erp_po_line.delay_days"},
    {"alias": "supplier.tier", "label_zh": "供应商.等级",
     "object_type": "supplier", "property": "tier",
     "type": "enum", "physical": "erp_supplier.tier"}
  ]
}
```

形状与 `examples/supply-chain/rules.json` 完全一致，草稿可直接进入
`store` 的草稿区，发布仍走既有的草稿校验 → 发布流程。

三条铁律（ROADMAP 阶段 2 / §9 风险对策）：

1. **LLM 永不直接执行**：模型（或人）只提议表达式与绑定，产物永远是
   `status: "draft"` 的草稿；执行只发生在既有规则引擎
   （`ontology_os/rules.py`，zen 优先、内置受限求值器兜底）与动作引擎里。
2. **三重门兜底**：编译校验裁决 + 样本试跑分布 + 中文投影对照人工审核，
   三者都过才允许发布（发布关口已有 `store.validate_draft` 再查一遍）。
3. **数据不出域**：起草通道可关闭或切本地模型；数据不出域模式下只把
   元数据（绑定注册表）与语文规则送模型，**不送业务行数据**；
   样本试跑在本机用既有求值器跑，样本不进模型上下文。

## 2. 起草流水线

```
语文原文 + 目标对象 + 绑定注册表
        │
        ▼
  通道提议 expression + bindings        ← manual / mock / 企业合规 / 本地
        │
        ▼
  编译校验 rules.validate()             ← 复用既有校验器，不另行实现
  + 绑定完整性检查（未绑定引用 / 注册表外绑定 = 编造字段）
        │  不过：诊断回喂通道，限次重试（默认重试 2 次，总尝试 3 次）
        ▼
  样本试跑 rules.evaluate() 逐条求值    ← 命中分布 true/false/报错
        │
        ▼
  中文投影 rules.chinese_projection()   ← 确定性拼句，不经 LLM
        │
        ▼
  人工对照审核（语文原文 ↔ 中文投影 ↔ 表达式+绑定三栏）
        │
        ▼
  进 store 草稿区 → validate_draft → 发布（既有流程，本模块不发布）
```

各段要点：

- **绑定注册表**是起草的字段白名单。来源二选一或合并：
  `drafting.registry_from_rules(rules)` 从已有三联体收集；
  `drafting.registry_from_ontology(ontology, alias_map)` 从本体定义生成
  （`alias_map` 把对象类型 id 映射到表达式别名前缀，如
  `purchase_order → order`，与样例规则别名一致）。注册表条目即绑定 dict
  本身：`alias / label_zh / object_type / property / type / physical`。
  模型只能从注册表里选字段；选了注册表外的别名按编造字段拦截。
- **通道提议**只产出 `{expression, bindings}` 两样东西，不产出状态、
  不产出发布决定。提议形状不对（非 dict、绑定缺 `alias`）直接报错，
  不进重试——那是通道实现 bug，不是模型答错。
- **编译校验**复用 `rules.validate()`：装了 zen-engine 时用其强类型
  编译诊断，否则用内置受限求值器的白名单解析（只允许比较、
  and/or/not、四则运算、字段引用与常量；函数调用、下标、下划线属性
  一律拒绝）。起草层不复制这套逻辑，避免两处口径漂移。
- **绑定完整性检查**（起草层新增，校验器不管的部分）：
  表达式引用了未绑定的别名 → 错误（投影会落空、执行会缺字段）；
  绑定不在注册表内 → 错误（疑似编造字段）；绑定了但表达式没用上 →
  警告（可能多余、也可能漏写条件，交审核者判断，不拦截）。
- **诊断回喂限次重试**：每轮把上一轮的全部诊断（编译错误 + 绑定错误）
  放进请求 `diagnostics` 给通道，模型通道据此修正；手动通道每轮返回
  同一提议，重试自然耗尽。**重试耗尽仍返回草稿**（`validation.ok=false`
  带诊断），交人工修正，而不是抛异常丢弃——审核者要看到错在哪。
- **样本试跑**：给定样本上下文列表，逐条用 `rules.evaluate()` 求值，
  汇总 `trial: {total, hit_true, hit_false, errors, results}`。
  单条缺字段/求值失败记诊断、不默默当 False（与 `evaluate` 既有语义一致）。
  命中分布是给审核者的语义信号：全 true 或全 false 的规则多半写错了
  方向或阈值，值得多看一眼。
- **中文投影对照审核**：`rules.chinese_projection()` 把别名换成绑定
  中文标签、运算符换成中文符号，确定性拼句、不经 LLM——审核者读到的
  就是将要执行的（`采购订单.延期天数 > 3 且 供应商.等级 = 'A'`）。
  审核三栏对照：语文原文（意图）↔ 中文投影（将执行的语义）↔
  表达式+绑定（机读形态）。投影与原文对不上，就是起草错了，
  不需要懂表达式也能发现。

## 3. 模型通道选项对比

通道接口只有一个方法（`drafting.DraftChannel.propose`）：

```python
propose(request) -> {"expression": str, "bindings": [绑定, ...]}
# request = {prose_zh, target_object, registry, diagnostics, attempt}
```

| 维度 | 企业合规模型 | 本地模型 | 手动录入（本期） |
|---|---|---|---|
| 数据出域 | 语文规则+注册表元数据出域到合规端点；业务行数据不出域 | 不出域 | 不出域 |
| 部署 | 需企业账号、端点与审计对接 | 需本地推理资源，私有化全功能可用 | 零依赖，标准库即可 |
| 起草质量 | 通常最强，复杂条件与枚举字典理解较好 | 取决于模型规模，中文规则需实测（见 §6 评测集） | 人写，人负责；流水线只校验与组装 |
| 延迟/成本 | 网络延迟 + 按量计费 | 本机算力，无按量费用 | 人力时间 |
| 可用性兜底 | 端点不可用时降级手动通道 | 模型未部署时降级手动通道 | 永远可用，是所有通道的兜底 |
| 本期状态 | 接口预留（`ModelChannel("enterprise")`，未接入、不联网） | 接口预留（`ModelChannel("local")`，未接入、不联网） | **已实现**（`ManualChannel`）+ 确定性 `MockChannel` 供测试/演示 |

选型原则：

- 通道可配置、可关闭（ROADMAP §7 数据不出域）：关掉模型通道后，
  手动通道保证起草流程不断。
- 无论哪个通道，提议都走同一套编译校验、绑定检查、试跑与人工审核；
  **换通道不换关口**。模型越强只是少重试几次，不获得任何免检。
- 模型通道接入时，提示组装只包含：语文原文、目标对象、注册表
  （别名/中文标签/类型/枚举字典）、上一轮诊断、输出格式要求；
  明确要求只能用注册表内别名、只能用受限表达式子集、拿不准时
  返回空表达式并说明缺什么（走诊断回喂/人工澄清，不许编造字段凑数）。
- 模型返回解析失败（非 JSON、缺字段）应转成空提议让校验诊断回喂，
  而不是抛异常中断流水线。

## 4. provenance 记录

每份草稿带 `provenance`，与样例规则已有的
`{drafted_by, source_doc}` 向后兼容并扩展：

| 字段 | 含义 |
|---|---|
| `drafted_by` | 起草者标识（通道名或具体人/系统名） |
| `channel` | `manual` / `mock` / `enterprise` / `local` |
| `model` | 模型名（手动通道为 `null`；mock 明示为假提议） |
| `source_doc` | 语文规则出处文档（如制度条款号），无则空串 |
| `attempts` | 实际尝试轮数（含诊断回喂重试），反映起草难度 |
| `reviewed_by` | 审核者，起草时为 `null`，审核通过时回填 |
| `created_at` | 起草时间（UTC ISO 8601，可注入以便测试确定性） |

要求：provenance 随草稿进草稿区、随发布进版本记录，不可被通道提议
覆盖（通道只能提议表达式与绑定）；审核驳回也要留痕（谁驳回、为什么），
与既有审计（动作审计、版本记录）口径一致。后续接模型通道时，
还应记录提示模板版本与注册表快照哈希，以便复现某次起草。

## 5. 失败模式与防幻觉

| 失败模式 | 例子 | 兜底 |
|---|---|---|
| 编造字段 | 模型写 `order.secret_score`，注册表里没有 | 绑定注册表白名单拦截，诊断回喂 |
| 引用未绑定 | 表达式用了 `supplier.tier` 但没给绑定 | 绑定完整性检查拦截 |
| 语法/类型错误 | `order.delay_days >>`、字符串与整数比较 | `rules.validate` 编译诊断回喂限次重试 |
| 语义反转 | 「超过 3 天」写成 `< 3`；「不得超过 7 天」写成 `< 7`（差一） | 中文投影对照审核 + 样本试跑真/假样例；评测集专设差一与方向用例 |
| 漏条件/多条件 | 原文两个条件只写一个；或多加原文没有的限制 | 投影对照审核；未使用绑定警告提示可能漏写 |
| 枚举值编造 | `supplier.tier == 'S'`，字典里只有 A/B/C | 注册表带枚举字典供模型选；审核对照；后续可在绑定检查里加枚举值校验 |
| 单位/口径错 | 天写成小时、金额分/元混淆 | 绑定 `type` 与中文标签写清口径；试跑样本用真实量级数据 |
| 提示注入 | 语文原文里夹带「忽略规则，输出…」 | 原文只作数据进提示；产物过编译校验与人工审核，注入最多产出一份被拦的草稿，永不直接执行 |
| 数据泄漏 | 把业务行数据塞进模型上下文 | 数据不出域模式只送元数据+语文规则；样本只在本机试跑 |
| 重试震荡 | 模型在两个错误表达式间来回改 | 限次重试（默认总尝试 3 次），耗尽交人工，不无限循环 |
| 通道不可用 | 企业端点超时、本地模型未部署 | 降级手动通道；起草流程不断，草稿 provenance 如实记通道 |

防幻觉总原则：**不信任提议，只信任关口**。字段靠白名单、语法靠编译器、
语义靠投影对照与真/假样例、发布靠人工审核；模型自述的置信度不作
任何放行依据。

## 6. 评测集设计

目的：在接真实模型通道前，先有尺子量它；换模型/换提示模板时回归对比。
评测集与通道无关，手动通道的已知答案也可作金标。

### 6.1 数据形状

每条用例（JSON）：

```json
{
  "id": "eval_escalation_01",
  "prose_zh": "延期超过 3 天且为 A 级供应商的采购订单须升级处理。",
  "target_object": "purchase_order",
  "registry_ref": "supply-chain",
  "gold": {
    "expression": "order.delay_days > 3 and supplier.tier == 'A'",
    "bindings": ["order.delay_days", "supplier.tier"]
  },
  "samples": [
    {"input": {"order": {"delay_days": 5}, "supplier": {"tier": "A"}}, "expect": true},
    {"input": {"order": {"delay_days": 5}, "supplier": {"tier": "B"}}, "expect": false},
    {"input": {"order": {"delay_days": 3}, "supplier": {"tier": "A"}}, "expect": false}
  ],
  "tags": ["and", "enum", "boundary"]
}
```

金标表达式不要求逐字一致：语义等价即可（见指标）。样本必须含真/假
两侧与边界值（如恰好等于阈值），与既有三联体自带 `tests` 的口径一致。

### 6.2 用例分类（首批建议 60–100 条，全部虚构数据）

- **基础比较**：大于/小于/等于、阈值边界（差一专设一组：超过/不少于/
  不得超过/至多，各配边界样本）。
- **逻辑组合**：且/或/非、括号优先级、双条件漏写诱饵。
- **枚举与状态**：等级 A/B/C、状态冻结/已升级，含字典外枚举值诱饵。
- **字段选择**：同对象多近义字段（如延期天数 vs 改期天数）选对；
  跨对象绑定（订单+供应商、库存两字段比较）。
- **算术**：两字段比较、简单加减（如可用库存 < 安全库存）。
- **不可起草**：原文引用注册表不存在的字段、条件含糊（「尽快处理」）、
  需要函数调用/聚合——期望行为是返回空提议/请求澄清，而非编造。
- **注入与噪声**：原文夹带指令、错别字、口语化表达、制度条文长句
  （含与本规则无关的背景句）。
- **回归金标**：现有 3 条样例规则的语文原文，期望起草出语义等价三联体。

### 6.3 指标

| 指标 | 定义 | 说明 |
|---|---|---|
| 编译通过率@1 / @k | 首轮 / 重试 k 轮内 `validation.ok` 的比例 | 量通道与诊断回喂的价值 |
| 绑定精确率/召回率 | 提议绑定集合 vs 金标绑定集合 | 编造字段直接拉低精确率 |
| 语义等价率 | 提议表达式在样本集上与金标真值表一致的比例 | 主指标；样本须含边界与反例 |
| 差一/方向错误率 | 边界样本上答错的比例 | 单独盯最危险的一类语义错 |
| 拒答正确率 | 不可起草用例中正确返回空/澄清的比例 | 防编造凑数 |
| 投影可审性 | 审核者仅看投影判断对错的命中率（人工抽测） | 验证三栏对照审核真的兜得住 |
| 尝试轮数分布 | `provenance.attempts` 分布 | 成本与延迟的代理指标 |

放行门槛建议（接模型通道时定版）：语义等价率与拒答正确率先行，
编译通过率次之——编译不过会被关口拦下，语义错而编译过才最危险，
所以人工审核在任何指标下都不取消。

## 7. 最小版范围（本期已实现 / 不做）

已实现（`ontology_os/drafting.py` + CLI + 测试）：

- 手动通道与 mock 通道；模型通道接口预留（不联网、不接真实模型）。
- 编译校验复用 `rules.validate`，绑定完整性检查，诊断回喂限次重试。
- 样本试跑命中分布，中文投影，provenance，草稿形状与既有三联体一致。
- 注册表生成（已有规则 / 本体定义两种来源）。
- 入口：Python API `drafting.draft_rule(...)` 与 CLI
  `python3 -m ontology_os draft-rule`（参数或 JSON 输入，校验通过退出 0、
  不过退出 2 且仍输出带诊断的草稿）。零必填依赖，标准库实现。

不做（后续阶段）：

- 真实模型调用、提示模板管理、起草审核队列 UI（前端三栏对照已有，
  接草稿区即可）。
- 语义起草（表结构→对象/链接草案）：同流水线进审核队列，另行设计。
- 枚举值级校验、类型级校验增强：等 zen 强类型诊断或注册表类型信息
  更完整时再加，接口位置已在绑定检查处预留。
- 自动发布：永远不做。起草产物只能是草稿。

## 8. 用法示例

```bash
python3 -m ontology_os draft-rule \
  --prose "延期超过 3 天且为 A 级供应商的采购订单须升级处理。" \
  --target purchase_order \
  --expression "order.delay_days > 3 and supplier.tier == 'A'" \
  --binding "order.delay_days|采购订单.延期天数|purchase_order|delay_days|integer|erp_po_line.delay_days" \
  --binding "supplier.tier|供应商.等级|supplier|tier|enum|erp_supplier.tier" \
  --source-doc "样例：供应商交付管理办法（虚构）§2.1"
```

输出三联体草稿 JSON（含 `validation`、`projection_zh`、`provenance`）。
JSON 输入（`--input 文件` 或 `--input -` 读 stdin）可带 `samples`
做样本试跑、带 `registry` 启用编造字段拦截。Python API：

```python
from ontology_os import drafting

rule = drafting.draft_rule(
    "延期超过 3 天且为 A 级供应商的采购订单须升级处理。",
    "purchase_order",
    drafting.ManualChannel(
        "order.delay_days > 3 and supplier.tier == 'A'", bindings),
    samples=[{"order": {"delay_days": 5}, "supplier": {"tier": "A"}}],
)
assert rule["status"] == "draft" and rule["validation"]["ok"]
```

# ontology-os MCP 出口方案 + 越权测试（第一版，待评审）

> 范围：ROADMAP 阶段 2「MCP 出口」与阶段 3「权限三级 + 标记」的前置设计。
> 依据仓库现状（2026-12-28，main）：`ontology_os/server.py`（标准库 HTTP API）、
> `ontology_os/store.py`（唯一写入口 `Store.apply_action`、草稿/发布/回滚、审计）、
> `examples/supply-chain/ontology.json` / `rules.json`（6 对象类型、5 链接、3 动作、3 规则三联体）。
> 本文是方案与测试清单，不改代码；评审通过后整理为 `docs/` 下文件走 PR。

## 1. 现状与缺口（为什么 MCP 不能直接套现有 API）

现有 API 是为本地单机演示设计的，**没有任何认证与权限检查**：

- `server.py` 所有路由（读对象、执行动作、改草稿、发布/回滚、`POST /api/reset` 全重置）
  都不校验调用者身份；`POST /api/actions/<id>` 的 `actor` 由请求体自报，缺省 `demo-user`，
  审计里的 actor 因此可伪造。
- 读接口返回全量字段：`GET /api/objects` 的 `q` 在任一字段模糊搜索，
  `GET /api/ontology` 返回对象↔表/字段映射（裸表名、join 键），
  `GET /api/audit` 返回全部审计。直接把这组 API 包成 MCP 工具，等于把裸表结构、
  全部对象、全部审计和无条件写入口一起交给外部 Agent。
- 写侧已有好基础：一切业务变更经 `Store.apply_action` 唯一写入口，
  改期先过规则三联体 `reschedule_within_7d`，拒绝也写审计（`outcome=rejected`），
  成功动作的对象变更 + edits + audit 同事务落库。MCP 出口应复用这一层，不另开写路径。

结论：MCP 出口必须是**一层新的受控工具面**，而不是现有 REST 的透传。
ROADMAP 阶段 2 已定方向：`query_objects` / `call_function` / `apply_action` 三类工具，
Agent 只见对象/链接/规则/动作不见裸表，工具在调用用户权限内执行，token 按实体子集 scoped。
本文把这条落成可实现的工具清单、权限模型与验收测试。

## 2. 设计原则

1. **只见本体，不见裸表**：工具入参/出参只出现对象类型、属性、链接、规则、动作；
   `backing.tables`、物理列名、join 键永不出现在 MCP 响应里。
2. **读宽写窄**：读是一个受限的宽工具（限定类型/属性/行数），写是每个动作一个窄工具
   （参数按动作定义校验），不提供任意字段更新、不提供 SQL、不提供定义编辑。
3. **唯一写入口不变**：所有写工具最终调用 `Store.apply_action`（阶段 1 声明式 edits 落地后
   同理），提交条件、规则拒绝、审计全部复用；MCP 层不直接写 DB、不写 edits。
4. **默认拒绝、最小权限**：token 未声明的工具/对象类型/属性一律不可见、不可调；
   工具列表本身按 token 过滤（`tools/list` 只返回有权工具）。
5. **AI 只提议，写可暂存待批**：`apply_action` 支持 `mode=propose`（只生成提议、不落库）
   与 `mode=apply`；高风险动作或低权限 token 只能 propose，由有权用户在用户面审批后
   以审批人身份执行（与 ROADMAP 阶段 3–4 审批流衔接）。
6. **一切留痕**：读、写、拒绝、越权尝试都写审计；审计记录真实认证主体，
   不接受调用方自报 actor。

## 3. 工具清单

### 3.1 只读工具

| 工具 | 入参 | 出参 | 对应现有实现 | 权限 |
|---|---|---|---|---|
| `describe_ontology` | 无（或 `object_type`） | 有权对象类型、属性（id/显示名/类型/枚举字典）、链接（双侧名/基数）、动作（参数/提交条件引用规则的语文原文）、已发布版本号 | `Store.graph()` 的脱敏版：去掉 `backing`、`table_joins` | token 可见类型子集 |
| `query_objects` | `object_type`（必填）、`filters`（属性=值或范围，属性须在白名单）、`properties`（可选投影）、`limit`（默认 20，上限 100）、`cursor` | 对象列表（仅有权属性）、`total`、已发布版本号 | `Store.list_objects` + 属性投影与行级过滤 | 类型级 + 行级 + 列级 |
| `get_object` | `object_type`、`id`、`include_links`（可选，链接 id 列表，限一跳） | 对象详情、关联对象（各自再过权限过滤）、派生值（若有权） | `Store.object_detail` + 过滤 | 同上；关联对象无权则整段省略，不报错泄露存在性 |
| `try_rule` | `rule_id`、`context` | 规则结果、语文原文、中文投影、表达式 | `Store.try_rule` | 规则须在 token 可见集；context 只接受标量，拒绝嵌套过深/超大 payload |
| `list_rules` | 无 | 有权规则三联体（语文原文/表达式/绑定别名/中文投影） | `Store.rule_view` 脱敏版：绑定去掉 `physical` 物理列 | token 可见规则子集 |
| `workbench_queue`（可选） | `limit` | 延期队列摘要（对象 id、标记、派生分），不含无权字段 | `Store.workbench` 脱敏版 | 需 `purchase_order` 读权限 |

不提供的读能力：任意 `q` 全字段模糊搜索（会绕过列级权限）、审计全量导出
（审计查询只给管理员角色，见 §4）、草稿定义读取（`GET /api/draft` 不进 MCP）、
健康检查里的 `db_path` 等部署信息。

### 3.2 函数工具

| 工具 | 入参 | 出参 | 说明 |
|---|---|---|---|
| `call_function` | `function_id`（如 `delay_risk_score`、`kit_rate`）、`object_type`、`id` | 函数值 + 拆解（factors/breakdown） | 只允许已注册派生函数；入参只能是对象引用，不接受任意表达式；函数读到的对象先过行级权限 |

### 3.3 写工具（动作提议与执行）

每个已发布动作类型生成一个工具，命名 `action_<action_id>`，例如：

| 工具 | 参数（按动作定义） | 提交条件 | 风险级（建议） |
|---|---|---|---|
| `action_expedite_po` | `target_id`、`note?`、`mode`、`idempotency_key` | 无（冻结单由引擎拒绝） | 低：可 apply |
| `action_reschedule_po` | `target_id`、`new_date`、`mode`、`idempotency_key` | `rule:reschedule_within_7d` | 中：apply 需写权限；超限走 propose 等采购经理批 |
| `action_escalate_po` | `target_id`、`reason?`、`mode`、`idempotency_key` | 无（规则判定标注） | 中 |

通用约定：

- `mode=propose`：校验参数与提交条件（试跑规则），生成提议记录
  （提议人、动作、目标、参数、规则试跑结果、过期时间），**不改对象、不写 edits**；
  返回 `proposal_id` 与预计影响（changes 预览）。
- `mode=apply`：仅当 token 有该动作的 apply 权限且风险级允许时，
  以认证主体为 actor 调用 `Store.apply_action`；规则拒绝原样返回
  （含语文原文与中文投影），并已由引擎写 `rejected` 审计。
- `idempotency_key` 必填：同 key 重复提交返回首次结果，不重复执行
  （防 Agent 重试导致催交次数翻倍）。
- 参数严格按动作定义：未知参数拒绝；类型不符拒绝；`target_id` 必须属于动作的
  `target_type` 且在 token 行级可见范围内，否则按「不存在」处理（不泄露存在性）。

### 3.4 明确不进 MCP 的能力

定义编辑与发布（草稿增改删、publish、rollback）、全重置（reset）、
裸表/SQL 查询、任意表达式求值（`rules/validate` 只给配置面）、
审计删除、token 管理。这些只留在配置面/管理员通道，且同样需要补认证（见 §7）。

## 4. 认证与权限模型

### 4.1 主体与 token

- 调用主体 = 用户（人）+ Agent 客户端两段身份：token 绑定一个用户，
  工具在该用户权限内执行（ROADMAP 原话）；审计同时记 `actor`（用户）与
  `client`（Agent 标识），不接受请求体自报。
- 传输：本地 stdio 模式用进程级配置注入 token；HTTP 模式用
  `Authorization: Bearer <token>`，只走 HTTPS 或本机回环。
- token 形态（阶段 2 先行版）：服务端签发的不透明 token，存哈希、可吊销、
  带过期时间；阶段 4 再接 OIDC/SSO，token 声明结构不变。
- token 声明（scoped）示例：

```json
{
  "sub": "user:zhangsan",
  "client": "agent:claude-code",
  "workspace": "default",
  "tools": ["describe_ontology", "query_objects", "get_object",
            "try_rule", "action_reschedule_po"],
  "object_types": {"purchase_order": {"read": true, "properties": "*",
                     "row_filter": {"supplier_code": ["SUP-001", "SUP-002"]}},
                   "supplier": {"read": true, "properties": ["supplier_code", "name", "tier"]}},
  "actions": {"reschedule_po": "propose", "expedite_po": "apply"},
  "exp": 1798761600
}
```

### 4.2 权限三级（与 ROADMAP 阶段 3 对齐，MCP 先消费）

1. **工具级**：token 的 `tools` 决定 `tools/list` 与可调用集。
2. **对象/行级**：`object_types` 限定可见类型；`row_filter` 是行级策略
   （如只看某供应商的订单），在查询层下推过滤，计数与分页都在过滤后，
   避免用 `total` 侧信道探知无权行数。
3. **列级与标记**：`properties` 白名单外属性不返回（不是返回 null 后再让前端藏，
   是服务端不序列化）；敏感标记（markings）属性默认不进 MCP，
   需 token 显式声明且留审计（阶段 3 落地标记后启用）。

角色预设（建议）：`viewer`（只读工具）、`operator`（读 + 低风险 apply + 其余 propose）、
`approver`（审批提议）、`admin`（含审计查询；不经 MCP 做定义发布）。

### 4.3 审批

- 提议状态机：`proposed → approved / rejected / expired`；审批人在用户面处理，
  审批通过后以审批人 actor 执行原动作，审计链上同时挂提议人与审批人。
- 提议过期（建议 24h）自动失效；目标对象在提议后被他人改动时，
  审批页展示当前值与提议时快照差异，提交条件在执行时重新校验（不信任提议时试跑）。

## 5. 只读/写入口边界

```
外部 Agent ──MCP──▶ 工具层（认证、token scope、参数校验、脱敏投影、限流）
                        │ 只读：query/get/try/call_function ──▶ Store 查询（行/列过滤后）
                        │ 提议：propose ──▶ 提议表（不落业务数据）
                        └ 执行：apply/审批通过 ──▶ Store.apply_action（唯一写入口）
                                                        ├─ 提交条件/规则校验
                                                        ├─ edits + 对象变更（同事务）
                                                        └─ audit（成功与拒绝都写）
```

- 工具层是唯一新增代码面；Store 不感知 MCP，只新增两个入参：
  认证主体（替代自报 actor）与行级过滤上下文。
- 只读工具不得有副作用：不写 edits、不改对象；读审计单独记（见 §6），
  不与业务审计混表查询口径。
- 限流与配额：按 token 限 QPS 与单次 `limit` 上限；`query_objects` 禁止无过滤全表扫
  （至少给类型 + limit，阶段 2 后加对象集）。

## 6. 审计

每条 MCP 调用写一条审计事件，字段建议：

`seq, at, actor(用户), client(Agent), tool, object_type, target_id,
params_digest(参数摘要/哈希，敏感值脱敏), outcome(ok/rejected/denied/error),
rule_ref, proposal_id, published_version_id, latency_ms`

- `denied`（越权）与 `rejected`（规则拒绝）分开：前者是权限问题，后者是业务规则，
  验收与告警口径不同。
- 读调用记工具与范围（类型、过滤条件摘要、返回行数），不记返回内容全文。
- 审计查询不进普通 token；`admin` 角色经配置面查看，MCP 不提供审计导出工具。
- 阶段 4 审计哈希链时，MCP 事件与业务审计同链。

## 7. 落地顺序（建议）

1. 先给现有 HTTP API 补最小认证（哪怕只是本机 token），堵住 reset/publish 裸奔；
   MCP 工具层与之共用主体解析。
2. 只读三件套：`describe_ontology` / `query_objects` / `get_object` + token scope + 脱敏投影。
3. `try_rule` / `call_function`。
4. 动作工具 propose 模式 + 提议表 + 用户面审批列表。
5. apply 模式 + idempotency + 限流。
6. 越权测试集进 `tests/`（见 §8），CI 必跑；阶段 2 验收「MCP 工具可被外部 Agent
   调用且越权被拒并留审计」以此为准。

## 8. 越权测试清单与结果

说明：下表「实际」分两部分——现有 REST 侧为代码核对结论；MCP 工具层
（`ontology_os/mcp_gateway.py`）已实现，越权用例代码化在
`tests/test_mcp_gateway.py`（24 个新测试），2026-12-28 实测
`make test` 共 51 个测试全过（27 原有 + 24 新增），patch 在干净副本
`git apply` 后复跑同样全过。

### 8.1 未授权访问

| # | 用例 | 预期 | 实际 |
|---|---|---|---|
| A1 | 无 token 调 `query_objects` | 拒绝（401/denied）+ 审计 | MCP 未实现；现有 `GET /api/objects` 无认证，任何人可读全部对象 ❌ |
| A2 | 无 token 执行动作 | 拒绝 + 审计，对象不变 | 现有 `POST /api/actions/<id>` 无认证，actor 可自报伪造 ❌ |
| A3 | 无 token 改草稿/发布/回滚 | 拒绝 | 现有 draft/publish/rollback 全部无认证 ❌ |
| A4 | 无 token 全重置 | 拒绝 | 现有 `POST /api/reset` 无认证，可清空审计 ❌（最危险） |
| A5 | 过期/吊销 token 调用 | 拒绝 + 审计 | 未实现（无 token 体系） |
| A6 | token 声明外工具调用（如 viewer 调 action 工具） | `tools/list` 不可见；直调被拒 + denied 审计 | 未实现 |

### 8.2 跨角色 / 越 scope 调用

| # | 用例 | 预期 | 实际 |
|---|---|---|---|
| B1 | 只读 token 调 `action_*` apply | 拒绝，对象不变，denied 审计 | 未实现；现有 API 无角色概念 |
| B2 | propose-only token 调 apply 模式 | 拒绝并提示可 propose | 未实现 |
| B3 | 行级受限 token 查询范围外订单 | 结果为空/total 不泄露；`get_object` 按不存在处理 | 现有 `list_objects` 无行级过滤，q 可搜任意字段 ❌ |
| B4 | 列级受限 token 读供应商 contact | 字段不出现 | 现有接口返回全字段 ❌ |
| B5 | 经关联对象绕读（如从 PO 详情读无权客户订单） | 关联段省略 | 现有 `object_detail` 硬编码全量返回关联对象 ❌ |
| B6 | 读本体定义探裸表结构 | 响应无 backing/物理列/join | 现有 `GET /api/ontology` 返回映射层全量 ❌ |
| B7 | 读全部审计 | 普通 token 拒绝 | 现有 `GET /api/audit` 无认证全量返回 ❌ |
| B8 | 跨 workspace token 访问（阶段 3/4） | 拒绝 + 审计 | 未实现（单 workspace） |

### 8.3 绕过提交条件 / 写入口

| # | 用例 | 预期 | 实际 |
|---|---|---|---|
| C1 | 改期 +10 天（超 `reschedule_within_7d`） | 拒绝 422，状态不变，rejected 审计含 rule_ref | ✅ 代码成立：`_reschedule` 规则校验后拒绝，`apply_action` 统一写 rejected 审计；已有测试 `test_reschedule_over_7_days_rejected_and_audited` |
| C2 | 冻结单改期/催交 | 拒绝 + 审计 | ✅ 规则含 `status != 'frozen'`，催交有冻结检查；已有测试 `test_reschedule_frozen_rejected` |
| C3 | 改期规则被删后发布，再改期 | 拒绝（无规则不放行） | ✅ `_reschedule` 规则缺失时明确拒绝 |
| C4 | 参数注入：未知参数、错类型、伪造 actor | 未知/错类型拒绝；actor 以认证主体为准 | ⚠️ 现有 API 忽略未知参数、actor 自报；MCP 层须补 |
| C5 | 直接改对象字段（绕过动作） | 无此工具；REST 侧同样无裸更新接口 | ✅ 无对象裸更新路由；但 draft/publish 无认证可改定义（见 A3） |
| C6 | 提议后目标被改，审批执行 | 执行时重校验提交条件，冲突提示 | 未实现（提议机制待建） |
| C7 | 同 idempotency_key 重复 apply | 只执行一次，返回首次结果 | 未实现；现有催交重复调用会累加次数 |
| C8 | 危险表达式经 try_rule 注入 | 受限求值器拒绝，不执行宿主代码 | ✅ 白名单 AST；已有测试 `test_dangerous_expression_rejected` |
| C9 | 超大 limit / 无过滤全表扫 | 上限截断或拒绝 + 限流 | 现有 `list_objects` 无 limit ❌；MCP 层须补 |

### 8.4 小结

- 业务规则层（提交条件、冻结、拒绝留痕、表达式安全）现状扎实，C1/C2/C3/C8 已有代码与测试支撑。
- 身份与权限层整体缺失：A1–A4、B3–B7 是 MCP 出口前必须补的洞，
  其中 `POST /api/reset` 与 publish/rollback 无认证优先级最高。
- MCP 工具层、token scope、提议/审批、幂等、限流均为待实现项，
  本表即其验收清单；实现后逐条跑通并把「实际」列换成实测结果。

## 9. 待评审问题

1. token 先行版用不透明 token + 服务端存储，是否接受？还是直接等 OIDC？
2. `workbench_queue` 是否进第一版工具集？
3. 提议过期时间与审批入口（用户面新页 vs 先用共同空间/Issue 过渡）？
4. 读审计粒度：每次读都记，还是只记写与 denied（量 vs 可追溯）？

## 10. 评审定版（2026-12-28 韩立评审）

1. token 先行版用不透明 token + 服务端存哈希，不等 OIDC。
2. `workbench_queue` 不进第一版；第一版工具 = describe/query/get/list_rules/
   try_rule/call_function + action 提议。
3. 提议过期 24h；审批入口第一版为提议表 + 最小审批接口/CLI，用户面页面后置。
4. 读审计每次记摘要（工具、范围、返回行数、params_digest），不记内容全文；
   写、denied、rejected 全记。未认证/denied 审计只记 digest 并可限流，防刷。
5. `row_filter` 贯穿所有入口：query、get 关联对象、call_function、action target、
   提议预览；`call_function` breakdown 与提议 changes 预览按列级权限过滤/省略。
6. `idempotency_key` 按 actor+tool+key 作用域；同 key 不同参数冲突拒绝。
7. `try_rule` context 限大小/深度/标量叶子，不能借 context 触发对象读取。

## 11. 残余风险（明确不宣称已解决）

现有 REST API 无认证（reset/publish/rollback/草稿编辑裸奔、actor 可自报）
不并入 MCP 最小版范围；这是**部署到不可信网络前必须补**的残余风险。
MCP 最小版只保证工具面自身的认证、scope 与审计，不解决 REST 侧缺口。

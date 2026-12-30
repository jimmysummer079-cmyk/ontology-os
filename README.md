# ontology-os（占位名）· 开源企业本体系统 MVP

Palantir 式**语义 + 动能**双半本体的可运行实现：对象/属性/链接/映射（语义）+
规则三联体/动作/审计（动能），配置面与用户面是同一套定义驱动的两面。
内置供应链样例「供应商交付延期处置」，克隆下来一条命令就能打开、点、改、发布、看结果。

> 状态：**完整 MVP 集成版（演示构建）**（2026-12-28）。在 v0.2.0 基线上集成：
> REST 鉴权与 MCP 网关、定义驱动动作引擎、发布校验、事务一致性、通用链接
> 遍历、AI 起草（手动/mock 通道）、物化规划器最小版、对象集（后端 + 界面）、
> 决策表最小版（试跑页）、样例④「货在哪」种子版、全局搜索、审计导出 CSV、
> 发布前差异、智能问数最小版（规则解析、带口径与出处）、派生属性声明化
> （定义声明、配置面可看可改）、样例②设备维护故障工单种子版、CSV 数据导入（配置面映射预览/逐行校验/只导有效行）、样例③库存调拨多仓平衡种子版（三仓库存缺口/富余、顺序分配建议、调拨草稿→规则门禁执行、同事务回写审计、幂等防双击）、内嵌 5 分钟走查引导（首次访问自动弹出，工作台处置→对象浏览器→货在哪→问数→审计五步，逐步切页签提示、可跳过可重开），
> **294 个测试全过**（2026-12-29 实测）。项目名、协议为占位
> 默认（ontology-os / Apache-2.0），待项目所有者拍板。样例数据全部虚构。
> 未含：企业连接器。对象集见 `docs/object-sets.md`，决策表见
> `docs/decision-tables.md`，货在哪走查见 `docs/cargo-tracking-walkthrough.md`，
> 派生属性见 `docs/derived-properties.md`，设备维护走查见
> `docs/equipment-maintenance-walkthrough.md`，库存调拨走查见
> `docs/inventory-transfer-walkthrough.md`，SDK 生成（`generate-sdk` 按已发布定义生成 OpenAPI + Python/TypeScript 客户端）见 `docs/sdk.md`，路线图见 `ROADMAP.md`。

## 一条命令启动

```bash
git clone https://github.com/jimmysummer079-cmyk/ontology-os.git
cd ontology-os
python3 -m ontology_os serve        # 或 make demo
```

克隆时若报证书校验失败，先看下方「常见问题：克隆证书校验失败」，
优先补 CA 链，不要关证书校验。

浏览器打开 **http://127.0.0.1:8765/**（`--port` 可改端口）。页面顶部明示
**演示场景日期 2026-12-28**：样例数据停在这个时间点（承诺交期、延期天数都按
它读），不是实时数据。零必填依赖：只需
Python ≥ 3.10 标准库，前端构建产物已随仓库分发（`ontology_os/static/`），
不需要 Node。后端用标准库 `http.server` 托管 API 与 React 前端
（对架构选型 FastAPI 的有意偏离：克隆即跑优先，接口不变）。

**持久化**：状态存 SQLite，默认 `./data/ontology.db`（`--db` 或环境变量
`ONTOLOGY_OS_DB` 可改，`--db :memory:` 切内存）。重启后对象状态、edits、审计、
定义版本全部保留。页面右上角「重置种子数据」全重置（定义回样例 v1、清版本与审计），
演示可重复走查。

可选：装上 zen-engine 后自动改用 GoRules ZEN 做规则引擎（页面顶部显示当前引擎）：

```bash
pip install "zen-engine==2.1.8"     # 或 pip install -e ".[zen]"
python3 -m ontology_os serve
```

没装则用内置受限安全求值器（白名单 AST，绝不 `eval` 任意代码）。样例规则只用
两引擎共同子集（基线版 27 个测试双引擎各跑一遍均全过，2026-12-26 实测；
当前 294 个集成测试以内置求值器实测为准，zen 集成版待双引擎复测）。

## 鉴权（默认演示模式）

无令牌配置时仅回环地址可用明示演示身份本地运行（health 显示
`auth: demo-loopback`），非回环无令牌拒绝启动。配置
`ONTOLOGY_OS_TOKENS`/`ONTOLOGY_OS_TOKEN` 后按 token 校验
read/action/config/publish/reset/audit 权限，actor 只取身份主体、
请求体自报忽略，401/403 记 denied 审计。详见 `docs/rest-auth.md`；
MCP 网关（只读工具 + 动作提议 + 审批，写不直改数据）见
`docs/mcp-gateway.md`。

## 两面与联动

- **配置面**：本体图谱（React Flow 画布，节点拖拽、拖端口连线新建链接、双击新增
  对象类型、点节点编辑属性与表/字段映射、映射层开关叠加物理表与 join、规则/动作
  节点挂靠）、规则三联体编辑（语文原文 / 中文投影 / 表达式+字段绑定三栏对照、试跑、
  表达式校验）、动作定义编辑、决策表试跑页（first/collect 命中策略，见
  `docs/decision-tables.md`）。所有编辑只改**草稿**。
- **发布/回滚**：顶部「发布」把草稿校验（链接两端、规则表达式、id 唯一、动作引用）
  后快照为不可变版本、切换版本指针热生效，用户面立刻按新定义运行；「版本历史」
  可回滚到任一历史版本（数据 edits 与审计不回滚，靠补偿动作，符合架构 §4.3）。
- **用户面**：延期工作台（KPI、风险队列、延期风险分/齐套率派生函数拆解、催交/
  改期/升级处置，规则拒绝时展示语文原文与中文投影）、货在哪（箱单位置/ETA/
  时间线/待决策队列）、对象浏览器（类型切换、搜索、详情含关联对象）、对象集
  （保存/预览命中/批量预检与执行，逐条报结果）、审计日志（筛选 + 导出 CSV，
  每条绑定写入当时的已发布定义版本 `definition_version`，旧记录为空）、
  顶栏全局搜索（跨对象类型分组命中、点击跳详情）；发布弹窗先展示草稿 vs
  已发布差异（新增/删除/字段级变更）再确认。

## 走查：配置面 → 发布 → 用户面（约 5 分钟）

### 1. 配置面 · 本体图谱（建模 + 数据映射）
- 打开首页默认在「配置面 · 本体图谱」：17 个对象节点（供应链 6 个：采购订单/
  供应商/物料/库存/到货单 + 客户订单只读，另有样例④货物、样例②设备维护与
  样例③库存调拨的对象类型排在下方），连线是链接类型（带基数）。首屏默认只
  显示对象与链接，规则/动作折叠成对象节点上的计数标记（如「规则 ×2 · 动作 ×3
  ▸ 展开」），点标记按对象展开，工具栏也可勾选展开全部。
- **点「采购订单」节点** → 右侧看属性与对象↔表/字段映射（如 `delay_days` ←
  `erp_po_line.delay_days`）、backing 表与表↔表 join 键
  （`erp_po_header.po_no = erp_po_line.po_no`）；可直接改显示名/属性/映射保存到草稿。
- **勾选「显示映射层」** → 物理表节点与 join 关系叠加同一画布。
- 试着拖一个节点端口到另一节点新建链接，或双击空白新增对象类型；顶部出现
  「草稿有未发布变更」。先别发布，用户面此时仍按已发布版运行——这正是草稿隔离。

### 2. 配置面 · 规则三联体（规则配置）
- 切到「规则三联体」：12 条规则（供应链 4 条 + 货在哪 1 条 + 设备维护 3 条 + 库存调拨 4 条）
  三栏对照——① 语文原文 ② 中文投影（确定性拼句，
  读到的就是执行的）③ 表达式 + 字段绑定（别名→对象.属性→物理列）。
- 把 `reschedule_within_7d` 表达式改成 `order.reschedule_days <= 3 and ...`
  保存草稿，点顶部「发布」→ 新版本生效。再去工作台改期 +5 天，预期被新规则拒绝；
  到「版本历史」回滚 v1，+5 天恢复可执行。发布校验失败（如表达式写残）会返回
  错误清单且不切换版本。
- **改表达式必须同步自带样例**：发布门禁会逐条求值规则自带真/假样例，
  期望不符拒绝发布（如上例样例 #1 是改期 5 天期望真，改成 `<= 3` 后实际为假）。
  每条规则至少保留真、假样例各一条。同步步骤：在规则编辑器「自带样例」区改样例输入/期望，或点
  「按当前表达式同步期望」一键把期望更新为新表达式实际结果（确认翻转的期望
  正是新规则意图）→ 保存草稿 → 再点「发布」。
- 每条规则可改试跑上下文 JSON 点「试跑」；表达式校验框预填残缺表达式
  `order.reschedule_days <=`，预期得到语法诊断而不是崩溃。

### 3. 用户面 · 延期工作台（解决问题）
- 切到「用户面 · 延期工作台」：延期队列 3 张单，带延期风险分与齐套率。
  `PO-2026-001`（A 级供应商、延期 5 天）带红色「规则判定：须升级」与黄色
  「缺料风险」标记，影响客户订单 `SO-9001`；未延期的 `PO-2026-004` 不在队列。
- **点选 PO-2026-001** → 处置面板：新交期改成承诺交期 +10 天（2026-12-31）
  执行改期 → 预期被规则拒绝（红色说明含语文原文与中文投影），状态不变。
  改回 +5 天（2026-12-26）执行 → 成功：状态「已改期」、延期归零、队列刷新。
  **重启服务再打开，状态仍在**（SQLite 持久化）。
- 催交/升级即时更新；冻结单 `PO-2026-003` 改期/催交应被拒。
- 「对象浏览器」搜索 `PO-2026-001` 看详情与关联对象；「审计日志」每次动作一条
  记录（成功/被拒绝都留痕，含变更前后值与依据规则）。

### 4. 代码走查（顺着业务逻辑读）
`examples/supply-chain/seed.json`（种子）→ `ontology.json`（对象/映射）→
`rules.json`（三联体）→ `ontology_os/db.py`（SQLite 与版本）→
`ontology_os/store.py`（草稿/发布/动作引擎/审计）→ `ontology_os/functions.py`
（延期风险分/齐套率）→ `ontology_os/rules.py`（表达式求值/校验/中文投影）→
`ontology_os/server.py`（API）→ `frontend/src/`（React 两面 UI）。
更细的逐步预期见 `examples/supply-chain/walkthrough.md`。

## API 一览

| 接口 | 说明 |
|---|---|
| `GET /api/health` | 健康检查 + 规则引擎 + 已发布版本 + DB 类型 |
| `GET /api/ontology` | 已发布本体图谱（对象/链接/动作/表/join） |
| `GET /api/objects?type=&q=` | 对象列表（q 任一字段模糊搜索） |
| `GET /api/objects/<type>/<id>` | 对象详情 + 关联对象 + derived |
| `GET /api/search?q=&limit=` | 全局搜索：跨对象类型分组命中 + 命中字段（顶栏入口） |
| `GET /api/rules` | 已发布规则三联体（含中文投影） |
| `POST /api/rules/<id>/try` `{context}` | 规则试跑 |
| `POST /api/rules/validate` `{expression}` | 表达式校验/诊断 |
| `POST /api/rules/evaluate` `{expression, contexts}` | 草稿表达式批量求值（规则样例同步，config 权限） |
| `GET /api/decision-tables/demo` | 决策表演示表 + 中文投影 + warning |
| `POST /api/decision-tables/try` `{context, hit_policy}` | 演示表试跑（first/collect，带中文命中解释） |
| `POST /api/decision-tables/evaluate` `{table, context}` | 任意决策表试跑（config 权限，表有行列上限） |
| `POST /api/ask` `{question}` | 智能问数：规则解析自然语言问题，带口径与出处回答，解析不了明确说不懂 |
| `GET /api/workbench` | 延期队列（标记 + 风险分/齐套率） |
| `GET /api/equipment-maintenance` | 样例②设备维护故障队列（种子版） |
| `GET /api/cargo-tracking?q=` | 样例④货在哪聚合 + 待决策队列 |
| `GET /api/inventory-balance?q=` | 样例③各仓库存/缺口/富余 + 调拨建议（见 docs/inventory-transfer-walkthrough.md） |
| `POST /api/inventory-balance/transfers` | 建调拨草稿（执行走 `POST /api/actions/execute_transfer` 规则门禁） |
| `POST /api/actions/<id>` `{target_id, params, actor}` | 执行催交/改期/升级（拒绝 422 + 规则说明） |
| `POST /api/traverse` `{type,id,depth,...}` | 通用链接遍历（按链接定义） |
| `GET/POST /api/object-sets`、`GET/PUT/DELETE /api/object-sets/<id>` | 对象集定义保存/复用（dynamic 过滤 DSL / static 主键列表） |
| `POST /api/object-sets/preview`、`POST /api/object-sets/<id>/evaluate` | 对象集求值（预览不保存 / 已保存按当前数据） |
| `POST /api/object-sets/<id>/batch-action` `{action_id, params, dry_run}` | 对象集批量处置（dry_run 预检规则，执行逐条报结果） |
| `GET /api/audit` | 审计日志（需 audit 权限；演示模式回环可用；每条带 `definition_version`，旧记录为 null） |
| `GET /api/audit.csv?action=&outcome=` | 审计导出 CSV（可按动作/结果筛选，含 `definition_version` 列，旧记录为空；界面「导出 CSV」按钮） |
| `GET /api/draft` | 草稿定义（ontology + rules） |
| `POST/PUT/DELETE /api/draft/object-types[/<id>]` | 草稿对象类型增改删（有链接引用拒绝删） |
| `POST/DELETE /api/draft/link-types[/<id>]` | 草稿链接增删 |
| `POST/PUT/DELETE /api/draft/rules[/<id>]` | 草稿规则增改删 |
| `PUT /api/draft/action-types/<id>` | 草稿动作定义编辑 |
| `POST/PUT/DELETE /api/draft/derived-properties[/<id>]` | 草稿派生属性声明增改删（发布后运行时按声明求值） |
| `POST /api/csv-import/preview` `{object_type, csv_text, mapping}` | CSV 导入映射预览 + 逐行校验（config 权限） |
| `POST /api/csv-import` `{object_type, csv_text, mapping, mode}` | CSV 导入有效行（config 权限，只导校验通过的行） |
| `GET /api/definitions/versions` | 版本列表 + 已发布指针 + 草稿脏标记 |
| `GET /api/definitions/diff` | 草稿 vs 已发布差异（发布弹窗展示新增/删除/字段级变更，`breaking_changes` 单列破坏性变更，无则空列表） |
| `POST /api/definitions/publish` `{note, acknowledge_breaking}` | 校验并发布草稿为新版本；含破坏性变更（改主键/删属性等，见 diff 的 `breaking_changes`）须带 `acknowledge_breaking: true` 显式确认，否则 422 |
| `POST /api/definitions/rollback` `{version_id}` | 版本指针切回历史版本 |
| `POST /api/reset` | 全重置回种子（定义 v1 + 清审计） |

## 目录说明

```
ontology-os/
  README.md / ROADMAP.md / CONTRIBUTING.md / LICENSE (Apache-2.0)
  Makefile / pyproject.toml / Dockerfile
  docs/             # 设计与走查：rest-auth、mcp-gateway、object-sets、
                    # decision-tables、cargo-tracking-walkthrough、
                    # generic-link-traversal、ai-drafting、
                    # materialization-planner、p0-2-runtime-alignment、deploy
  ontology_os/
    __main__.py     # python3 -m ontology_os serve [--db 路径]
    server.py       # 标准库 HTTP 服务 + API 路由（托管前端构建产物）
    store.py        # 草稿/发布/回滚 + 动作引擎 + 审计（唯一写入口）
    db.py           # SQLite：元模型版本/对象/edits/审计
    auth.py         # REST/MCP 统一 token 注册表与权限
    functions.py    # 派生函数：延期风险分、齐套率（带拆解）
    rules.py        # 规则表达式求值/校验/中文投影（zen 优先，内置受限求值器兜底）
    validation.py   # 发布校验：结构/语义/规则自带样例门禁
    traversal.py    # 通用链接遍历（方向/深度/环处理/截断标记）
    object_sets.py  # 对象集定义与过滤 DSL 求值
    decision_tables.py # 决策表最小版（first/collect、校验、试跑）
    drafting.py     # AI 起草手动/mock 通道（draft-rule CLI）
    materialization.py # 物化规划器最小版（推荐清单）
    mcp_gateway.py  # MCP 出口最小版（只读工具 + 动作提议/审批）
    static/         # React 前端构建产物 + 决策表试跑页（随仓库分发，克隆即跑）
  frontend/         # React + Vite + React Flow 源码（make build-frontend 重建）
  examples/supply-chain/
    ontology.json   # 样例本体：供应链对象 + 样例④货物对象，属性/链接/映射/join 键
    rules.json      # 规则三联体（语文原文+表达式+字段绑定+自带真/假样例）
    seed.json       # 种子数据（虚构，含延期/冻结/未延期与货物实例）
    walkthrough.md  # 逐步走查与预期结果
  tests/            # unittest 294 个用例（零依赖）
```

定义文件用 JSON 而非 YAML：Python 标准库可直接解析、零依赖启动；字段命名与架构
设计 §5 元模型一致，后续可无损转 YAML。

## 测试

```bash
make test        # 或 python3 -m unittest discover -s tests -v
```

覆盖：基线三联体/动作/持久化/发布回滚/HTTP 全流程，外加 REST 鉴权与 MCP
越权、定义驱动动作、发布校验（绑定/样例/edit_ops）、事务一致性（提交失败
内存与库不分叉）、通用链接遍历、AI 起草、物化规划器、规则样例同步、
链接连接键、改期防绕过/状态机/幂等、对象集与界面、决策表、货在哪、
全局搜索/审计导出/发布差异、智能问数、派生属性声明化、设备维护样例、
CSV 数据导入、库存调拨样例、内嵌走查引导。
2026-12-29 实测：**294 tests OK**；服务冒烟（首页/health demo-loopback）通过。

## 与完整愿景的差距（诚实标注）

| 能力 | MVP 现状 | 后续阶段 |
|---|---|---|
| 前端 | React + Vite + React Flow 图谱编辑（拖拽/连线/编辑/发布）、对象集/货在哪/问数/设备维护页签、派生属性配置页签、决策表试跑页 | 决策表配置面编辑 |
| 后端 | 标准库 http.server + SQLite 持久化、版本发布/回滚 | FastAPI/PG（接口不变时再换） |
| 规则引擎 | zen-engine 可选嵌入；无 zen 时受限求值器；决策表最小版（first/collect） | ZEN 正式依赖 + UNIQUE/PRIORITY + 表达式→SQL 下推 |
| 动作执行 | 按已发布定义执行：target_type 找目标、submission_criteria 逐条真查、edit_ops 声明式编辑（P0-2，见 docs/p0-2-runtime-alignment.md）；对象集批量预检/执行界面已落地 | 函数运行时 |
| 对象详情 | 通用链接遍历（方向/深度/环处理，`POST /api/traverse`，见 docs/generic-link-traversal.md） | 分页与列级过滤深化 |
| AI 起草 | 手动/mock 通道最小版（`draft-rule` CLI，复用校验器与中文投影、provenance，见 docs/ai-drafting.md） | 真实 LLM 通道 + 审核队列 |
| 物化规划器 | 最小版（对象粒度推荐、扇出规避、不可再聚合标记，见 docs/materialization-planner.md） | 增量水位刷新 + DuckDB/DWS 落地 |
| 企业连接器 | **未做**（映射只声明、种子模拟；通知/webhook 只写审计） | 图库/DWS/ERP webhook 实测（第三阶段） |
| 鉴权/MCP | REST token 鉴权（角色/权限分离、denied 审计）+ MCP 网关最小版（只读/提议/审批） | OIDC/SSO、行列级权限、标记 |
| 治理/其他 | 单草稿+发布/回滚，无分支评审；决策表最小版（试跑页，未进草稿发布）；对象集后端+界面、智能问数最小版、派生属性声明化已落地 | 分支评审、决策表进草稿发布、多租户 |

MVP 证明的是闭环本身：**同一套定义**驱动配置面图谱/三联体与用户面工作台/动作/
审计，配置改完发布即生效，规则真的约束动作，状态重启不丢。接真实数据走连接器
配置，不改业务代码（连接器本身待建）。

## 常见问题：克隆证书校验失败

克隆时报 `server certificate verification failed. CAfile: none CRLfile: none`
（或 `SSL certificate problem: unable to get local issuer certificate`），
通常是本机 git 没找到 CA 证书包，或代理环境用了自签 CA。**优先补 CA 链，
不要关证书校验**（不要用 `http.sslVerify=false` 绕过，那会失去对仓库
来源的校验）。

先看环境里有没有现成的 CA 包路径：

```bash
echo "$SSL_CERT_FILE"          # 有值且文件存在时，直接指给 git：
git -c http.sslCAInfo="$SSL_CERT_FILE" clone https://github.com/jimmysummer079-cmyk/ontology-os.git
```

`$SSL_CERT_FILE` 为空时，用系统 CA 包（路径按发行版选存在的那个）：

```bash
ls /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt
GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates.crt git clone https://github.com/jimmysummer079-cmyk/ontology-os.git
```

沙箱/代理环境里 CA 包可能在环境自带路径（如
`/run/hatch/egress-tls/ca-bundle.pem` 存在时填它）。走代理时再确认
`https_proxy`/`HTTPS_PROXY` 已设置，且 `http.sslCAInfo` 指向的是
代理签发证书对应的 CA 包；仍失败就把报错原文和
`git config --get http.sslCAInfo`、`echo "$SSL_CERT_FILE"` 的结果一起报出来，
不要改用跳过校验的克隆方式。

## License

Apache-2.0，见 `LICENSE`（标准全文）。

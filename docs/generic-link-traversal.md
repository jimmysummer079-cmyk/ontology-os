# 通用链接遍历（阶段 1）设计稿

状态：最小版已落地（蟹道人，2026-12-28），语义以本文为准，评审修改随 PR 进行。目标：对象详情的关联对象按本体定义 link_types 通用遍历，不再写死供应链关系；新发布的对象类型与链接自动可用。

## 1. 入口与输出

- 模块函数：`traversal.traverse(ontology, objects, join_tables, type_id, pk, *, depth=1, limit=50, direction="both", link_ids=None, row_filter=None, column_filter=None)`
  - `ontology`：已发布本体定义；`objects`：{type_id: [对象...]}；`join_tables`：{表名: [行...]}（中间表数据，见 §3）。
  - 纯函数，不读库、不改输入；Store 负责在锁内取快照并调用。
- Store 入口：`Store.traverse(type_id, pk, **kw)`；`object_detail` 的 linked 改由深度 1 遍历生成（兼容见 §6）。
- API：`POST /api/traverse`，体 `{type, id, depth, limit, direction, format}`，`format` 为 `tree`（默认）或 `flat`。
- 树输出节点：`{object_type, id, object, depth, links: {<api名>: {link_id, direction, target_type, total, truncated, items: [子节点...]}}}`。
  已访问节点再次出现时输出 `{object_type, id, ref: true}`，不再展开（防环、防爆炸）。
- 平表输出行：`{path, depth, link_id, direction, object_type, id, object}`，path 为 api 名链，如 `material/inventory`。

## 2. 方向与基数

- 链接 from 侧对象看到的关联键是 `from.api`，to 侧看到的是 `to.api`（与现有定义语义一致：po_supplier 的 from 是采购订单、api=supplier；to 是供应商、api=purchase_orders）。
- direction：`outgoing` 只走当前对象在 from 侧的链接，`incoming` 只走在 to 侧的，`both`（默认）都走。
- 基数（cardinality）只作声明与校验参考，遍历不按基数截断：实际命中多少返回多少（受 limit 约束）。one_to_one 命中多条时照实返回并在结果里不做特殊处理，数据质量问题由发布校验/数据校验暴露，不在遍历里掩盖。

## 3. 链接键解析（核心）

现有定义只声明 backing（外键列/中间表），没声明对象属性层面的连接键。解析顺序：

1. 显式声明优先：backing 可新增 `from_property` / `to_property`（对象属性名），有则直接用。
2. 外键推导：from 类型对象带 to 类型主键同名属性（如采购订单.supplier_code = 供应商主键）→ 本侧外键；否则 to 类型对象带 from 类型主键同名属性（如到货单.po_no = 采购订单主键）→ 对方外键。
3. 中间表：backing.kind=join_table 时，用 backing.from_column/to_column 与两端主键匹配中间表行。中间表数据由 Store 提供：现有 allocations 对应 erp_demand_allocation（po_no/so_no），泛化为 join_tables 映射，种子与持久化后续再泛化到任意中间表。
4. 歧义拒绝：两侧都带对方主键同名属性、或自链接（from.type == to.type）且无显式声明时，该链接不可遍历，结果里以 diagnostics 说明并跳过，不猜。发布校验应把此类链接列为错误，逼配置者补 from_property/to_property。

推导只看定义（属性清单），不看数据行，避免空数据时行为漂移。

## 4. 深度、环、分页与截断

- depth 默认 1，上限 3；超限请求按上限截断并在结果标注 `depth_capped: true`，不报错。
- 环：全局已访问集合 (object_type, 主键值)，重复节点输出 ref 占位。注意这意味着同一对象经两条路径到达时只展开第一次——树形展示可接受；平表模式保留每条路径行，但不重复展开其子树。
- limit：每条链接每节点最多返回条数，默认 50、上限 500；结果带 total（过滤后总数）与 truncated 标记。另设总节点上限 1000，触顶后剩余链接只报 total 与 truncated。
- 分页：最小版只做 limit+truncated，不做游标；需要续查时以目标对象为新起点。游标分页列入后续（与对象集一起设计）。

## 5. 权限与列级过滤衔接

- `row_filter(object_type, obj) -> bool`：与 MCP 网关 row_filter 同口径。被过滤的对象不出现在结果、不计入 total、不继续展开（避免经关联计数泄漏存在性）。
- `column_filter(object_type, obj) -> dict`：输出前对对象副本做列级裁剪（如无权列返回 null 或剔除，口径与阶段 3 权限设计一致）。
- 当前后端尚无鉴权（走查 P0-1），默认谓词全放行；鉴权落地后由服务端按身份注入，调用方不能经 API 参数自带过滤器冒充权限。
- 遍历本身只读，不写审计；经 MCP/Agent 调用时由网关层记审计（工具名、起点、深度、命中数）。

## 6. 样例兼容（不回归）

- 采购订单详情 linked 保持现有键：supplier、material、receipts、customer_orders 由深度 1 通用遍历生成；inventory 是经物料的二跳快捷关联，保留为显式兼容键并在代码注释标明，后续前端改走 depth=2 后移除。
- 供应商详情 purchase_orders、物料详情 inventory+purchase_orders 由通用遍历自然生成。
- 到货单/库存/客户订单此前无关联，现可遍历到采购订单/物料——是补齐不是回归。
- derived（风险分/齐套率）与工作台不变。

## 7. 性能边界

- 每次遍历按涉及类型建主键索引与外键索引，复杂度约 O(涉及对象数 + 命中数)；最小版不做跨请求缓存，对象量级（万级以内）足够。索引缓存与失效（动作/发布后）列入后续。
- 深度与总量上限即性能护栏；大图遍历（多跳全图）不在最小版范围，归对象集与物化规划器。

## 8. 测试要点

- 双向遍历：采购订单→供应商/物料/到货单/客户订单，供应商→采购订单，物料→库存。
- 中间表：采购订单↔客户订单经 allocations 双向命中。
- 多跳与环：深度 2 采购订单→物料→库存；构造自链接/环数据断言 ref 占位不死循环。
- 截断：limit 小于命中数时 truncated=true 且 total 正确。
- 过滤：row_filter 隐藏对象且不展开其子树；column_filter 裁剪列。
- 歧义链接：两侧同名主键属性且无显式声明时跳过并报 diagnostics。
- 兼容：object_detail 现有 linked 键与 derived 不变（现有测试全过）。

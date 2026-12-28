# 样例走查：供应商交付延期处置（逐步预期）

启动：仓库根目录 `python3 -m ontology_os serve`，打开 http://127.0.0.1:8765/ 。
种子数据全部虚构；主线订单 `PO-2026-001`：A 级供应商「华强精密（虚构）」、
主控芯片 X1、订购 1000、承诺交期 2026-12-21、延期 5 天、已到货 200、
可用库存 40（安全库存 200）、影响客户订单 SO-9001。

## 配置面

1. **本体图谱**：看到 6 个对象节点与链接连线。点「采购订单」→ 右侧属性表含
   `delay_days ← erp_po_line.delay_days` 等映射；映射层下钻显示 backing 表
   `erp_po_header`/`erp_po_line` 与 join 键 `erp_po_header.po_no = erp_po_line.po_no`。
2. 勾选「显示映射层」→ 黄色物理表节点出现，join 关系标在连线上；点
   `erp_po_header` 表节点 → 显示支撑对象与 join 关系。
3. **规则三联体**：3 条规则三栏对照。`escalation_required` 的中文投影应为
   「采购订单.延期天数 > 3 且 供应商.等级 = 'A'」。
4. 试跑 `escalation_required`（默认上下文 delay_days=5、tier=A）→ `True`；
   改 delay_days=2 → `False`。
5. 表达式校验框预填 `order.reschedule_days <=` → 点校验得到语法诊断，ok=false。
6. **草稿→发布→回滚**（MVP 新增）：图谱上拖节点、拖端口连线新建链接、双击新增
   对象类型，编辑都进草稿，顶部显示「草稿有未发布变更」，用户面不受影响；
   把 `reschedule_within_7d` 改成 `<= 3` 保存草稿并「发布」→ 工作台改期 +5 天
   被新规则拒绝；「版本历史」回滚 v1 → +5 天恢复可执行。发布前把表达式写残
   再发布 → 返回错误清单、版本不切换。

## 用户面

6. **延期工作台**：队列 3 张（PO-2026-003 延期 9 天、PO-2026-001 延期 5 天、
   PO-2026-002 延期 2 天）；PO-2026-001 带「须升级」「缺料风险」标记与
   SO-9001 影响说明；PO-2026-004 未延期不在队列。
7. 点选 PO-2026-001，新交期填 2026-12-31（+10 天）执行改期 → 被拒：
   说明含「改期不得超过 7 天」原文与投影，订单状态不变，审计多一条 rejected。
8. 新交期改回 2026-12-26（+5 天）执行改期 → 成功：状态「已改期」、延期 0 天、
   该单离开延期队列（或延期显示归零后刷新消失），审计多一条 applied，
   变更含 promise_date 2026-12-21 → 2026-12-26。
9. 点「重置种子数据」复位；对 PO-2026-001 点「催交」→ 催交次数 1、状态「催交中」；
   点「升级」→ 状态「已升级」且标注规则判定须升级。
10. **审计日志**：每步一条，含操作者（演示身份 demo-loopback，请求体自报 actor 会被忽略）、动作、对象、结果、变更、依据规则。
11. 冻结单 PO-2026-003：改期（哪怕 +3 天）与催交均被拒并说明。
12. **持久化**（MVP 新增）：工作台每行带延期风险分与齐套率（派生函数，点开看拆解）；
    执行任一动作后重启服务（Ctrl+C 再 `python3 -m ontology_os serve`）→ 对象状态、
    审计、定义版本全部保留（SQLite `./data/ontology.db`）。「对象浏览器」可按类型
    浏览、搜索对象并看关联对象。

## 命令行等价验证（可选）

```bash
curl -s localhost:8765/api/workbench
curl -s -X POST localhost:8765/api/actions/reschedule_po \
  -H 'Content-Type: application/json' \
  -d '{"target_id":"PO-2026-001","params":{"new_date":"2026-12-31"}}'   # 422 被拒
curl -s -X POST localhost:8765/api/actions/reschedule_po \
  -H 'Content-Type: application/json' \
  -d '{"target_id":"PO-2026-001","params":{"new_date":"2026-12-26"}}'   # 200 成功
curl -s localhost:8765/api/audit
```

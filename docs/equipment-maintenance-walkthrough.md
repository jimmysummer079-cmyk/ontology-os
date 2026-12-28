# 样例② 设备维护故障工单（种子版走查）

虚构种子数据，照样例①（供应链延期）/④（货在哪）的模式并入同一套
本体：对象、链接、规则、动作、审计共用一套定义驱动运行时。

## 对象与链接

| 对象 | 主键 | 说明 |
|---|---|---|
| `equipment` 设备 | `equipment_code` | 产线设备，状态机 running/fault/maintenance/stopped |
| `maintenance_work_order` 维修工单 | `work_order_no` | 状态机 reported→assigned→in_progress→completed（cancelled 为终态） |
| `spare_part` 备件 | `spare_part_code` | 可用库存/安全库存/仓库 |

链接：工单→设备（`equipment_code`）、工单→所需备件
（`spare_part_code`），均显式声明连接键，对象浏览器可沿链接遍历。

## 规则与动作

- `spare_part_available_for_dispatch`：备件可用库存 ≥ 工单所需数量
  才可派工，备件不足拒绝并留审计（制度原文随拒绝说明返回）。
- `work_order_assignable`：只有已报修/已派工（改派）可派工。
- `work_order_completable`：只有已派工/维修中可完工，未派工不能
  直接完工。
- 动作 `assign_work_order`（派工，参数 assignee 必填）与
  `complete_work_order`（完工，参数 completion_note）走动作引擎
  唯一写入口，成功/拒绝都写审计。

种子版边界：完工不自动扣减备件库存（跨对象编辑待连接器阶段），
派工只校验可用量；通知为模拟，仅写审计。

## 演示路径（用户面「设备维护」页签）

1. 故障队列 3 张未完工单，KPI 显示备件不足卡住 1 张。
2. `WO-2026-001`（数控加工中心主轴异响，紧急，轴承需 2 可用 6）：
   填维修人点「派工」→ 成功，状态已派工，审计留痕。
3. `WO-2026-002`（焊接机器人伺服报警，伺服驱动器可用 0）：
   点「派工」→ 被备件规则拒绝，说明含制度原文，拒绝留审计。
4. `WO-2026-003`（包装机皮带，已派工李师傅）：点「完工」→
   状态已完工，离开故障队列。
5. `WO-2026-004` 已完工，只在全部工单表里。

接口：`GET /api/equipment-maintenance?q=` 返回
`{queue, work_orders, summary}`，每行带设备、备件与
`spare_available/dispatchable/completable` 判定。

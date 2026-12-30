/** Ontology OS TypeScript SDK（生成物，勿手改）。
 * 按已发布本体定义生成（supply-chain-demo，发布版本 1）。
 * 定义发布新版本后重跑：python3 -m ontology_os generate-sdk
 */

export const ONTOLOGY_NAME = "supply-chain-demo";
export const PUBLISHED_VERSION_ID = 1;

/** 采购订单（purchase_order） */
export interface PurchaseOrder {
  po_no: string;  // 采购订单号
  supplier_code?: string;  // 供应商编码
  material_code?: string;  // 物料编码
  qty?: number;  // 订购数量
  promise_date?: string;  // 承诺交期（ISO 字符串）
  delay_days?: number;  // 延期天数
  status?: "escalated" | "expediting" | "frozen" | "open" | "rescheduled";  // 状态
  expedite_count?: number;  // 催交次数
  receiving_warehouse?: string;  // 收货/主仓
  [key: string]: unknown;
}

/** 供应商（supplier） */
export interface Supplier {
  supplier_code: string;  // 供应商编码
  name?: string;  // 供应商名称
  tier?: "A" | "B" | "C";  // 供应商等级
  contact?: string;  // 联系人
  [key: string]: unknown;
}

/** 物料（material） */
export interface Material {
  material_code: string;  // 物料编码
  name?: string;  // 物料名称
  unit?: string;  // 单位
  [key: string]: unknown;
}

/** 库存（inventory） */
export interface Inventory {
  inventory_id: string;  // 库存记录号
  material_code?: string;  // 物料编码
  warehouse?: string;  // 仓库
  available_qty?: number;  // 可用库存
  safety_stock?: number;  // 安全库存
  [key: string]: unknown;
}

/** 到货单（receipt） */
export interface Receipt {
  receipt_no: string;  // 到货单号
  po_no?: string;  // 采购订单号
  received_qty?: number;  // 已到数量
  received_date?: string;  // 到货日期（ISO 字符串）
  [key: string]: unknown;
}

/** 客户订单（customer_order） */
export interface CustomerOrder {
  so_no: string;  // 客户订单号
  customer_name?: string;  // 客户
  material_code?: string;  // 物料编码
  due_date?: string;  // 客户交期（ISO 字符串）
  [key: string]: unknown;
}

/** 货物/箱单（cargo_shipment） */
export interface CargoShipment {
  shipment_no: string;  // 箱单号
  container_no?: string;  // 集装箱号
  carrier_code?: string;  // 承运商编码
  origin_port?: string;  // 起运港
  destination_port?: string;  // 目的港
  status?: "arrived_port" | "booked" | "customs" | "delivered" | "delivering" | "land_transit" | "loaded" | "on_vessel" | "picked_up" | "settled";  // 状态
  transport_mode?: "land" | "sea" | "warehouse";  // 运输方式
  current_location?: string;  // 当前位置
  eta?: string;  // 预计到达 ETA（ISO 字符串）
  planned_arrival?: string;  // 计划到达（ISO 字符串）
  required_date?: string;  // 客户需求日（ISO 字符串）
  eta_delay_days?: number;  // ETA 偏差天数
  decision_status?: "customer_notified" | "escalated" | "none" | "pending" | "rerouted";  // 决策状态
  [key: string]: unknown;
}

/** 集装箱（shipping_container） */
export interface ShippingContainer {
  container_no: string;  // 集装箱号
  size?: string;  // 箱型
  status?: string;  // 状态
  [key: string]: unknown;
}

/** 承运商（carrier） */
export interface Carrier {
  carrier_code: string;  // 承运商编码
  name?: string;  // 承运商名称
  contact?: string;  // 联系人
  [key: string]: unknown;
}

/** 港口/场站（port） */
export interface Port {
  port_code: string;  // 港口编码
  name?: string;  // 港口名称
  city?: string;  // 城市
  congestion_level?: "high" | "low" | "medium";  // 拥堵等级
  [key: string]: unknown;
}

/** 轨迹事件（tracking_event） */
export interface TrackingEvent {
  event_id: string;  // 事件编号
  shipment_no?: string;  // 箱单号
  event_type?: string;  // 节点
  location?: string;  // 地点
  occurred_at?: string;  // 实际时间
  planned_at?: string;  // 计划时间
  source?: string;  // 数据来源
  [key: string]: unknown;
}

/** 外部事件（external_event） */
export interface ExternalEvent {
  event_id: string;  // 事件编号
  event_type?: "port_congestion" | "weather";  // 事件类型
  port_code?: string;  // 影响港口
  severity?: "high" | "low" | "medium";  // 严重程度
  description?: string;  // 说明
  delay_days?: number;  // 预计延误天数
  active?: boolean;  // 生效中
  [key: string]: unknown;
}

/** 设备（equipment） */
export interface Equipment {
  equipment_code: string;  // 设备编码
  name?: string;  // 设备名称
  location?: string;  // 位置/产线
  status?: "fault" | "maintenance" | "running" | "stopped";  // 状态
  criticality?: "A" | "B" | "C";  // 关键等级
  [key: string]: unknown;
}

/** 维修工单（maintenance_work_order） */
export interface MaintenanceWorkOrder {
  work_order_no: string;  // 工单号
  equipment_code?: string;  // 设备编码
  spare_part_code?: string;  // 所需备件编码
  fault_description?: string;  // 故障描述
  priority?: "high" | "normal" | "urgent";  // 优先级
  status?: "assigned" | "cancelled" | "completed" | "in_progress" | "reported";  // 状态
  assignee?: string;  // 维修人
  required_qty?: number;  // 所需备件数量
  reported_at?: string;  // 报修时间
  due_date?: string;  // 要求完成日（ISO 字符串）
  completion_note?: string;  // 完工说明
  [key: string]: unknown;
}

/** 备件（spare_part） */
export interface SparePart {
  spare_part_code: string;  // 备件编码
  name?: string;  // 备件名称
  available_qty?: number;  // 可用库存
  safety_stock?: number;  // 安全库存
  unit?: string;  // 单位
  warehouse?: string;  // 仓库
  [key: string]: unknown;
}

/** 仓库（warehouse） */
export interface Warehouse {
  warehouse_code: string;  // 仓库编码
  name?: string;  // 仓库名称
  city?: string;  // 城市
  status?: "active" | "disabled";  // 状态
  [key: string]: unknown;
}

/** 调拨单（transfer_order） */
export interface TransferOrder {
  transfer_no: string;  // 调拨单号
  material_code?: string;  // 物料编码
  from_warehouse?: string;  // 调出仓
  to_warehouse?: string;  // 调入仓
  qty?: number;  // 调拨数量
  status?: "cancelled" | "completed" | "draft";  // 状态
  reason?: string;  // 调拨原因
  source_available?: number;  // 执行时调出仓可用（服务端现算快照）
  dest_gap?: number;  // 执行时调入仓缺口（服务端现算快照）
  idempotency_key?: string;  // 幂等键（防重复提交）
  [key: string]: unknown;
}

/** 催交参数（expedite_po） */
export interface ExpeditePoParams {
  note?: string;
  [key: string]: unknown;
}

/** 改期参数（reschedule_po） */
export interface ReschedulePoParams {
  new_date: string;  // （ISO 字符串）
  approval_by?: string;
  [key: string]: unknown;
}

/** 升级参数（escalate_po） */
export interface EscalatePoParams {
  reason?: string;
  [key: string]: unknown;
}

/** 货物异常决策参数（cargo_decision） */
export interface CargoDecisionParams {
  decision: string;
  note?: string;
  [key: string]: unknown;
}

/** 派工参数（assign_work_order） */
export interface AssignWorkOrderParams {
  assignee: string;
  note?: string;
  [key: string]: unknown;
}

/** 完工参数（complete_work_order） */
export interface CompleteWorkOrderParams {
  completion_note?: string;
  [key: string]: unknown;
}

/** 执行调拨参数（execute_transfer） */
export interface ExecuteTransferParams {
  note?: string;
  [key: string]: unknown;
}

/** 取消调拨参数（cancel_transfer） */
export interface CancelTransferParams {
  note?: string;
  [key: string]: unknown;
}

export interface OntologyClientOptions {
  baseUrl?: string;
  token?: string;
  fetchFn?: typeof fetch;
}

export class OntologyApiError extends Error {
  readonly status: number;
  readonly payload: unknown;

  constructor(status: number, payload: unknown) {
    super(`Ontology OS API ${status}: ${JSON.stringify(payload)}`);
    this.name = "OntologyApiError";
    this.status = status;
    this.payload = payload;
  }
}

export interface OntologyObjectDetail {
  object_type: string;
  object: Record<string, unknown>;
  linked?: Record<string, unknown>;
  derived?: Record<string, unknown>;
  [key: string]: unknown;
}

/** 轻量客户端（全局 fetch，浏览器/Node 18+）：对象查询与动作调用。
 * token 走 Authorization: Bearer（与服务端统一 token 注册表同
 * 口径）；本机回环演示模式可不传。 */
export class OntologyClient {
  private readonly baseUrl: string;
  private readonly token: string | undefined;
  private readonly fetchFn: typeof fetch;

  constructor(options: OntologyClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? "http://127.0.0.1:8765")
      .replace(/\/+$/, "");
    this.token = options.token;
    this.fetchFn = options.fetchFn ?? fetch;
  }

  private async request<T>(
    method: string,
    path: string,
    body?: unknown,
  ): Promise<T> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (this.token) {
      headers.Authorization = `Bearer ${this.token}`;
    }
    const response = await this.fetchFn(`${this.baseUrl}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    let payload: unknown = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = { error: text };
      }
    }
    if (!response.ok) {
      throw new OntologyApiError(response.status, payload);
    }
    return payload as T;
  }

  async listObjects<T = Record<string, unknown>>(
    objectType: string,
    q?: string,
  ): Promise<T[]> {
    const params = new URLSearchParams({ type: objectType });
    if (q) {
      params.set("q", q);
    }
    const result = await this.request<{ objects: T[] }>(
      "GET",
      `/api/objects?${params.toString()}`,
    );
    return result.objects;
  }

  async getObjectDetail(
    objectType: string,
    objectId: string,
  ): Promise<OntologyObjectDetail> {
    return this.request<OntologyObjectDetail>(
      "GET",
      `/api/objects/${encodeURIComponent(objectType)}/` +
        `${encodeURIComponent(objectId)}`,
    );
  }

  async getObject<T = Record<string, unknown>>(
    objectType: string,
    objectId: string,
  ): Promise<T> {
    const detail = await this.getObjectDetail(objectType, objectId);
    return detail.object as T;
  }

  async applyAction<T = Record<string, unknown>>(
    actionId: string,
    targetId: string,
    params: Record<string, unknown> = {},
  ): Promise<T> {
    return this.request<T>(
      "POST",
      `/api/actions/${encodeURIComponent(actionId)}`,
      { target_id: targetId, params },
    );
  }

  /** 采购订单列表 */
  async listPurchaseOrder(q?: string): Promise<PurchaseOrder[]> {
    return this.listObjects<PurchaseOrder>("purchase_order", q);
  }

  /** 采购订单详情对象 */
  async getPurchaseOrder(objectId: string): Promise<PurchaseOrder> {
    return this.getObject<PurchaseOrder>("purchase_order", objectId);
  }

  /** 供应商列表 */
  async listSupplier(q?: string): Promise<Supplier[]> {
    return this.listObjects<Supplier>("supplier", q);
  }

  /** 供应商详情对象 */
  async getSupplier(objectId: string): Promise<Supplier> {
    return this.getObject<Supplier>("supplier", objectId);
  }

  /** 物料列表 */
  async listMaterial(q?: string): Promise<Material[]> {
    return this.listObjects<Material>("material", q);
  }

  /** 物料详情对象 */
  async getMaterial(objectId: string): Promise<Material> {
    return this.getObject<Material>("material", objectId);
  }

  /** 库存列表 */
  async listInventory(q?: string): Promise<Inventory[]> {
    return this.listObjects<Inventory>("inventory", q);
  }

  /** 库存详情对象 */
  async getInventory(objectId: string): Promise<Inventory> {
    return this.getObject<Inventory>("inventory", objectId);
  }

  /** 到货单列表 */
  async listReceipt(q?: string): Promise<Receipt[]> {
    return this.listObjects<Receipt>("receipt", q);
  }

  /** 到货单详情对象 */
  async getReceipt(objectId: string): Promise<Receipt> {
    return this.getObject<Receipt>("receipt", objectId);
  }

  /** 客户订单列表 */
  async listCustomerOrder(q?: string): Promise<CustomerOrder[]> {
    return this.listObjects<CustomerOrder>("customer_order", q);
  }

  /** 客户订单详情对象 */
  async getCustomerOrder(objectId: string): Promise<CustomerOrder> {
    return this.getObject<CustomerOrder>("customer_order", objectId);
  }

  /** 货物/箱单列表 */
  async listCargoShipment(q?: string): Promise<CargoShipment[]> {
    return this.listObjects<CargoShipment>("cargo_shipment", q);
  }

  /** 货物/箱单详情对象 */
  async getCargoShipment(objectId: string): Promise<CargoShipment> {
    return this.getObject<CargoShipment>("cargo_shipment", objectId);
  }

  /** 集装箱列表 */
  async listShippingContainer(q?: string): Promise<ShippingContainer[]> {
    return this.listObjects<ShippingContainer>("shipping_container", q);
  }

  /** 集装箱详情对象 */
  async getShippingContainer(objectId: string): Promise<ShippingContainer> {
    return this.getObject<ShippingContainer>("shipping_container", objectId);
  }

  /** 承运商列表 */
  async listCarrier(q?: string): Promise<Carrier[]> {
    return this.listObjects<Carrier>("carrier", q);
  }

  /** 承运商详情对象 */
  async getCarrier(objectId: string): Promise<Carrier> {
    return this.getObject<Carrier>("carrier", objectId);
  }

  /** 港口/场站列表 */
  async listPort(q?: string): Promise<Port[]> {
    return this.listObjects<Port>("port", q);
  }

  /** 港口/场站详情对象 */
  async getPort(objectId: string): Promise<Port> {
    return this.getObject<Port>("port", objectId);
  }

  /** 轨迹事件列表 */
  async listTrackingEvent(q?: string): Promise<TrackingEvent[]> {
    return this.listObjects<TrackingEvent>("tracking_event", q);
  }

  /** 轨迹事件详情对象 */
  async getTrackingEvent(objectId: string): Promise<TrackingEvent> {
    return this.getObject<TrackingEvent>("tracking_event", objectId);
  }

  /** 外部事件列表 */
  async listExternalEvent(q?: string): Promise<ExternalEvent[]> {
    return this.listObjects<ExternalEvent>("external_event", q);
  }

  /** 外部事件详情对象 */
  async getExternalEvent(objectId: string): Promise<ExternalEvent> {
    return this.getObject<ExternalEvent>("external_event", objectId);
  }

  /** 设备列表 */
  async listEquipment(q?: string): Promise<Equipment[]> {
    return this.listObjects<Equipment>("equipment", q);
  }

  /** 设备详情对象 */
  async getEquipment(objectId: string): Promise<Equipment> {
    return this.getObject<Equipment>("equipment", objectId);
  }

  /** 维修工单列表 */
  async listMaintenanceWorkOrder(q?: string): Promise<MaintenanceWorkOrder[]> {
    return this.listObjects<MaintenanceWorkOrder>("maintenance_work_order", q);
  }

  /** 维修工单详情对象 */
  async getMaintenanceWorkOrder(objectId: string): Promise<MaintenanceWorkOrder> {
    return this.getObject<MaintenanceWorkOrder>("maintenance_work_order", objectId);
  }

  /** 备件列表 */
  async listSparePart(q?: string): Promise<SparePart[]> {
    return this.listObjects<SparePart>("spare_part", q);
  }

  /** 备件详情对象 */
  async getSparePart(objectId: string): Promise<SparePart> {
    return this.getObject<SparePart>("spare_part", objectId);
  }

  /** 仓库列表 */
  async listWarehouse(q?: string): Promise<Warehouse[]> {
    return this.listObjects<Warehouse>("warehouse", q);
  }

  /** 仓库详情对象 */
  async getWarehouse(objectId: string): Promise<Warehouse> {
    return this.getObject<Warehouse>("warehouse", objectId);
  }

  /** 调拨单列表 */
  async listTransferOrder(q?: string): Promise<TransferOrder[]> {
    return this.listObjects<TransferOrder>("transfer_order", q);
  }

  /** 调拨单详情对象 */
  async getTransferOrder(objectId: string): Promise<TransferOrder> {
    return this.getObject<TransferOrder>("transfer_order", objectId);
  }

  /** 催交（目标类型 purchase_order） */
  async expeditePo(targetId: string, params: ExpeditePoParams = {}): Promise<Record<string, unknown>> {
    return this.applyAction("expedite_po", targetId, params as Record<string, unknown>);
  }

  /** 改期（目标类型 purchase_order） */
  async reschedulePo(targetId: string, params: ReschedulePoParams): Promise<Record<string, unknown>> {
    return this.applyAction("reschedule_po", targetId, params as Record<string, unknown>);
  }

  /** 升级（目标类型 purchase_order） */
  async escalatePo(targetId: string, params: EscalatePoParams = {}): Promise<Record<string, unknown>> {
    return this.applyAction("escalate_po", targetId, params as Record<string, unknown>);
  }

  /** 货物异常决策（目标类型 cargo_shipment） */
  async cargoDecision(targetId: string, params: CargoDecisionParams): Promise<Record<string, unknown>> {
    return this.applyAction("cargo_decision", targetId, params as Record<string, unknown>);
  }

  /** 派工（目标类型 maintenance_work_order） */
  async assignWorkOrder(targetId: string, params: AssignWorkOrderParams): Promise<Record<string, unknown>> {
    return this.applyAction("assign_work_order", targetId, params as Record<string, unknown>);
  }

  /** 完工（目标类型 maintenance_work_order） */
  async completeWorkOrder(targetId: string, params: CompleteWorkOrderParams = {}): Promise<Record<string, unknown>> {
    return this.applyAction("complete_work_order", targetId, params as Record<string, unknown>);
  }

  /** 执行调拨（目标类型 transfer_order） */
  async executeTransfer(targetId: string, params: ExecuteTransferParams = {}): Promise<Record<string, unknown>> {
    return this.applyAction("execute_transfer", targetId, params as Record<string, unknown>);
  }

  /** 取消调拨（目标类型 transfer_order） */
  async cancelTransfer(targetId: string, params: CancelTransferParams = {}): Promise<Record<string, unknown>> {
    return this.applyAction("cancel_transfer", targetId, params as Record<string, unknown>);
  }
}

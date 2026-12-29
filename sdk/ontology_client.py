"""Ontology OS Python SDK（生成物，勿手改）。

按已发布本体定义生成（supply-chain-demo，发布版本 1）。
定义发布新版本后重跑：python3 -m ontology_os generate-sdk
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Literal, TypedDict

ONTOLOGY_NAME = 'supply-chain-demo'
PUBLISHED_VERSION_ID = 1

PurchaseOrderStatus = Literal['escalated', 'expediting', 'frozen', 'open', 'rescheduled']

class _PurchaseOrderRequired(TypedDict):
    po_no: str  # 采购订单号（主键）

class PurchaseOrder(_PurchaseOrderRequired, total=False):
    """采购订单（purchase_order）"""
    supplier_code: str  # 供应商编码
    material_code: str  # 物料编码
    qty: int  # 订购数量
    promise_date: str  # 承诺交期（ISO 字符串）
    delay_days: int  # 延期天数
    status: PurchaseOrderStatus  # 状态
    expedite_count: int  # 催交次数
    receiving_warehouse: str  # 收货/主仓

SupplierTier = Literal['A', 'B', 'C']

class _SupplierRequired(TypedDict):
    supplier_code: str  # 供应商编码（主键）

class Supplier(_SupplierRequired, total=False):
    """供应商（supplier）"""
    name: str  # 供应商名称
    tier: SupplierTier  # 供应商等级
    contact: str  # 联系人

class _MaterialRequired(TypedDict):
    material_code: str  # 物料编码（主键）

class Material(_MaterialRequired, total=False):
    """物料（material）"""
    name: str  # 物料名称
    unit: str  # 单位

class _InventoryRequired(TypedDict):
    inventory_id: str  # 库存记录号（主键）

class Inventory(_InventoryRequired, total=False):
    """库存（inventory）"""
    material_code: str  # 物料编码
    warehouse: str  # 仓库
    available_qty: int  # 可用库存
    safety_stock: int  # 安全库存

class _ReceiptRequired(TypedDict):
    receipt_no: str  # 到货单号（主键）

class Receipt(_ReceiptRequired, total=False):
    """到货单（receipt）"""
    po_no: str  # 采购订单号
    received_qty: int  # 已到数量
    received_date: str  # 到货日期（ISO 字符串）

class _CustomerOrderRequired(TypedDict):
    so_no: str  # 客户订单号（主键）

class CustomerOrder(_CustomerOrderRequired, total=False):
    """客户订单（customer_order）"""
    customer_name: str  # 客户
    material_code: str  # 物料编码
    due_date: str  # 客户交期（ISO 字符串）

CargoShipmentStatus = Literal['arrived_port', 'booked', 'customs', 'delivered', 'delivering', 'land_transit', 'loaded', 'on_vessel', 'picked_up', 'settled']
CargoShipmentTransportMode = Literal['land', 'sea', 'warehouse']
CargoShipmentDecisionStatus = Literal['customer_notified', 'escalated', 'none', 'pending', 'rerouted']

class _CargoShipmentRequired(TypedDict):
    shipment_no: str  # 箱单号（主键）

class CargoShipment(_CargoShipmentRequired, total=False):
    """货物/箱单（cargo_shipment）"""
    container_no: str  # 集装箱号
    carrier_code: str  # 承运商编码
    origin_port: str  # 起运港
    destination_port: str  # 目的港
    status: CargoShipmentStatus  # 状态
    transport_mode: CargoShipmentTransportMode  # 运输方式
    current_location: str  # 当前位置
    eta: str  # 预计到达 ETA（ISO 字符串）
    planned_arrival: str  # 计划到达（ISO 字符串）
    required_date: str  # 客户需求日（ISO 字符串）
    eta_delay_days: int  # ETA 偏差天数
    decision_status: CargoShipmentDecisionStatus  # 决策状态

class _ShippingContainerRequired(TypedDict):
    container_no: str  # 集装箱号（主键）

class ShippingContainer(_ShippingContainerRequired, total=False):
    """集装箱（shipping_container）"""
    size: str  # 箱型
    status: str  # 状态

class _CarrierRequired(TypedDict):
    carrier_code: str  # 承运商编码（主键）

class Carrier(_CarrierRequired, total=False):
    """承运商（carrier）"""
    name: str  # 承运商名称
    contact: str  # 联系人

PortCongestionLevel = Literal['high', 'low', 'medium']

class _PortRequired(TypedDict):
    port_code: str  # 港口编码（主键）

class Port(_PortRequired, total=False):
    """港口/场站（port）"""
    name: str  # 港口名称
    city: str  # 城市
    congestion_level: PortCongestionLevel  # 拥堵等级

class _TrackingEventRequired(TypedDict):
    event_id: str  # 事件编号（主键）

class TrackingEvent(_TrackingEventRequired, total=False):
    """轨迹事件（tracking_event）"""
    shipment_no: str  # 箱单号
    event_type: str  # 节点
    location: str  # 地点
    occurred_at: str  # 实际时间
    planned_at: str  # 计划时间
    source: str  # 数据来源

ExternalEventEventType = Literal['port_congestion', 'weather']
ExternalEventSeverity = Literal['high', 'low', 'medium']

class _ExternalEventRequired(TypedDict):
    event_id: str  # 事件编号（主键）

class ExternalEvent(_ExternalEventRequired, total=False):
    """外部事件（external_event）"""
    event_type: ExternalEventEventType  # 事件类型
    port_code: str  # 影响港口
    severity: ExternalEventSeverity  # 严重程度
    description: str  # 说明
    delay_days: int  # 预计延误天数
    active: bool  # 生效中

EquipmentStatus = Literal['fault', 'maintenance', 'running', 'stopped']
EquipmentCriticality = Literal['A', 'B', 'C']

class _EquipmentRequired(TypedDict):
    equipment_code: str  # 设备编码（主键）

class Equipment(_EquipmentRequired, total=False):
    """设备（equipment）"""
    name: str  # 设备名称
    location: str  # 位置/产线
    status: EquipmentStatus  # 状态
    criticality: EquipmentCriticality  # 关键等级

MaintenanceWorkOrderPriority = Literal['high', 'normal', 'urgent']
MaintenanceWorkOrderStatus = Literal['assigned', 'cancelled', 'completed', 'in_progress', 'reported']

class _MaintenanceWorkOrderRequired(TypedDict):
    work_order_no: str  # 工单号（主键）

class MaintenanceWorkOrder(_MaintenanceWorkOrderRequired, total=False):
    """维修工单（maintenance_work_order）"""
    equipment_code: str  # 设备编码
    spare_part_code: str  # 所需备件编码
    fault_description: str  # 故障描述
    priority: MaintenanceWorkOrderPriority  # 优先级
    status: MaintenanceWorkOrderStatus  # 状态
    assignee: str  # 维修人
    required_qty: int  # 所需备件数量
    reported_at: str  # 报修时间
    due_date: str  # 要求完成日（ISO 字符串）
    completion_note: str  # 完工说明

class _SparePartRequired(TypedDict):
    spare_part_code: str  # 备件编码（主键）

class SparePart(_SparePartRequired, total=False):
    """备件（spare_part）"""
    name: str  # 备件名称
    available_qty: int  # 可用库存
    safety_stock: int  # 安全库存
    unit: str  # 单位
    warehouse: str  # 仓库

WarehouseStatus = Literal['active', 'disabled']

class _WarehouseRequired(TypedDict):
    warehouse_code: str  # 仓库编码（主键）

class Warehouse(_WarehouseRequired, total=False):
    """仓库（warehouse）"""
    name: str  # 仓库名称
    city: str  # 城市
    status: WarehouseStatus  # 状态

TransferOrderStatus = Literal['cancelled', 'completed', 'draft']

class _TransferOrderRequired(TypedDict):
    transfer_no: str  # 调拨单号（主键）

class TransferOrder(_TransferOrderRequired, total=False):
    """调拨单（transfer_order）"""
    material_code: str  # 物料编码
    from_warehouse: str  # 调出仓
    to_warehouse: str  # 调入仓
    qty: int  # 调拨数量
    status: TransferOrderStatus  # 状态
    reason: str  # 调拨原因
    source_available: int  # 执行时调出仓可用（服务端现算快照）
    dest_gap: int  # 执行时调入仓缺口（服务端现算快照）
    idempotency_key: str  # 幂等键（防重复提交）

class OntologyApiError(Exception):
    """服务端返回非 2xx：status + 解析后的 payload（含 error 原因）。"""

    def __init__(self, status, payload):
        super().__init__(f"Ontology OS API {status}: {payload}")
        self.status = status
        self.payload = payload


class OntologyClient:
    """轻量客户端（标准库 urllib）：对象查询与动作调用。

    token 走 Authorization: Bearer（与服务端统一 token 注册表同
    口径）；本机回环演示模式可不传。
    """

    def __init__(self, base_url="http://127.0.0.1:8765", token=None,
                 timeout=30):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _request(self, method, path, body=None):
        data = (json.dumps(body, ensure_ascii=False).encode("utf-8")
                if body is not None else None)
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {self.token}"}
                        if self.token else {})})
        try:
            with urllib.request.urlopen(request,
                                        timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"error": raw}
            raise OntologyApiError(exc.code, payload) from exc

    def list_objects(self, object_type, q=None):
        query = {"type": object_type}
        if q:
            query["q"] = q
        result = self._request(
            "GET", "/api/objects?" + urllib.parse.urlencode(query))
        return result["objects"]

    def get_object_detail(self, object_type, object_id):
        path = "/api/objects/{}/{}".format(
            urllib.parse.quote(str(object_type), safe=""),
            urllib.parse.quote(str(object_id), safe=""))
        return self._request("GET", path)

    def get_object(self, object_type, object_id):
        return self.get_object_detail(object_type, object_id)["object"]

    def apply_action(self, action_id, target_id, params=None):
        path = "/api/actions/" + urllib.parse.quote(str(action_id),
                                                     safe="")
        return self._request("POST", path, {
            "target_id": target_id, "params": params or {}})

    def list_purchase_order(self, q=None) -> list[PurchaseOrder]:
        """采购订单列表（q 任一字段模糊搜索）。"""
        return self.list_objects('purchase_order', q=q)

    def get_purchase_order(self, object_id) -> PurchaseOrder:
        """采购订单详情对象（按主键 po_no）。"""
        return self.get_object('purchase_order', object_id)

    def list_supplier(self, q=None) -> list[Supplier]:
        """供应商列表（q 任一字段模糊搜索）。"""
        return self.list_objects('supplier', q=q)

    def get_supplier(self, object_id) -> Supplier:
        """供应商详情对象（按主键 supplier_code）。"""
        return self.get_object('supplier', object_id)

    def list_material(self, q=None) -> list[Material]:
        """物料列表（q 任一字段模糊搜索）。"""
        return self.list_objects('material', q=q)

    def get_material(self, object_id) -> Material:
        """物料详情对象（按主键 material_code）。"""
        return self.get_object('material', object_id)

    def list_inventory(self, q=None) -> list[Inventory]:
        """库存列表（q 任一字段模糊搜索）。"""
        return self.list_objects('inventory', q=q)

    def get_inventory(self, object_id) -> Inventory:
        """库存详情对象（按主键 inventory_id）。"""
        return self.get_object('inventory', object_id)

    def list_receipt(self, q=None) -> list[Receipt]:
        """到货单列表（q 任一字段模糊搜索）。"""
        return self.list_objects('receipt', q=q)

    def get_receipt(self, object_id) -> Receipt:
        """到货单详情对象（按主键 receipt_no）。"""
        return self.get_object('receipt', object_id)

    def list_customer_order(self, q=None) -> list[CustomerOrder]:
        """客户订单列表（q 任一字段模糊搜索）。"""
        return self.list_objects('customer_order', q=q)

    def get_customer_order(self, object_id) -> CustomerOrder:
        """客户订单详情对象（按主键 so_no）。"""
        return self.get_object('customer_order', object_id)

    def list_cargo_shipment(self, q=None) -> list[CargoShipment]:
        """货物/箱单列表（q 任一字段模糊搜索）。"""
        return self.list_objects('cargo_shipment', q=q)

    def get_cargo_shipment(self, object_id) -> CargoShipment:
        """货物/箱单详情对象（按主键 shipment_no）。"""
        return self.get_object('cargo_shipment', object_id)

    def list_shipping_container(self, q=None) -> list[ShippingContainer]:
        """集装箱列表（q 任一字段模糊搜索）。"""
        return self.list_objects('shipping_container', q=q)

    def get_shipping_container(self, object_id) -> ShippingContainer:
        """集装箱详情对象（按主键 container_no）。"""
        return self.get_object('shipping_container', object_id)

    def list_carrier(self, q=None) -> list[Carrier]:
        """承运商列表（q 任一字段模糊搜索）。"""
        return self.list_objects('carrier', q=q)

    def get_carrier(self, object_id) -> Carrier:
        """承运商详情对象（按主键 carrier_code）。"""
        return self.get_object('carrier', object_id)

    def list_port(self, q=None) -> list[Port]:
        """港口/场站列表（q 任一字段模糊搜索）。"""
        return self.list_objects('port', q=q)

    def get_port(self, object_id) -> Port:
        """港口/场站详情对象（按主键 port_code）。"""
        return self.get_object('port', object_id)

    def list_tracking_event(self, q=None) -> list[TrackingEvent]:
        """轨迹事件列表（q 任一字段模糊搜索）。"""
        return self.list_objects('tracking_event', q=q)

    def get_tracking_event(self, object_id) -> TrackingEvent:
        """轨迹事件详情对象（按主键 event_id）。"""
        return self.get_object('tracking_event', object_id)

    def list_external_event(self, q=None) -> list[ExternalEvent]:
        """外部事件列表（q 任一字段模糊搜索）。"""
        return self.list_objects('external_event', q=q)

    def get_external_event(self, object_id) -> ExternalEvent:
        """外部事件详情对象（按主键 event_id）。"""
        return self.get_object('external_event', object_id)

    def list_equipment(self, q=None) -> list[Equipment]:
        """设备列表（q 任一字段模糊搜索）。"""
        return self.list_objects('equipment', q=q)

    def get_equipment(self, object_id) -> Equipment:
        """设备详情对象（按主键 equipment_code）。"""
        return self.get_object('equipment', object_id)

    def list_maintenance_work_order(self, q=None) -> list[MaintenanceWorkOrder]:
        """维修工单列表（q 任一字段模糊搜索）。"""
        return self.list_objects('maintenance_work_order', q=q)

    def get_maintenance_work_order(self, object_id) -> MaintenanceWorkOrder:
        """维修工单详情对象（按主键 work_order_no）。"""
        return self.get_object('maintenance_work_order', object_id)

    def list_spare_part(self, q=None) -> list[SparePart]:
        """备件列表（q 任一字段模糊搜索）。"""
        return self.list_objects('spare_part', q=q)

    def get_spare_part(self, object_id) -> SparePart:
        """备件详情对象（按主键 spare_part_code）。"""
        return self.get_object('spare_part', object_id)

    def list_warehouse(self, q=None) -> list[Warehouse]:
        """仓库列表（q 任一字段模糊搜索）。"""
        return self.list_objects('warehouse', q=q)

    def get_warehouse(self, object_id) -> Warehouse:
        """仓库详情对象（按主键 warehouse_code）。"""
        return self.get_object('warehouse', object_id)

    def list_transfer_order(self, q=None) -> list[TransferOrder]:
        """调拨单列表（q 任一字段模糊搜索）。"""
        return self.list_objects('transfer_order', q=q)

    def get_transfer_order(self, object_id) -> TransferOrder:
        """调拨单详情对象（按主键 transfer_no）。"""
        return self.get_object('transfer_order', object_id)

    def expedite_po(self, target_id: str, *, note: str | None = None) -> dict:
        """催交（目标类型 purchase_order）。"""
        params = {}
        if note is not None:
            params['note'] = note
        return self.apply_action('expedite_po', target_id, params)

    def reschedule_po(self, target_id: str, new_date: str, *, approval_by: str | None = None) -> dict:
        """改期（目标类型 purchase_order）。"""
        params = {}
        params['new_date'] = new_date
        if approval_by is not None:
            params['approval_by'] = approval_by
        return self.apply_action('reschedule_po', target_id, params)

    def escalate_po(self, target_id: str, *, reason: str | None = None) -> dict:
        """升级（目标类型 purchase_order）。"""
        params = {}
        if reason is not None:
            params['reason'] = reason
        return self.apply_action('escalate_po', target_id, params)

    def cargo_decision(self, target_id: str, decision: str, *, note: str | None = None) -> dict:
        """货物异常决策（目标类型 cargo_shipment）。"""
        params = {}
        params['decision'] = decision
        if note is not None:
            params['note'] = note
        return self.apply_action('cargo_decision', target_id, params)

    def assign_work_order(self, target_id: str, assignee: str, *, note: str | None = None) -> dict:
        """派工（目标类型 maintenance_work_order）。"""
        params = {}
        params['assignee'] = assignee
        if note is not None:
            params['note'] = note
        return self.apply_action('assign_work_order', target_id, params)

    def complete_work_order(self, target_id: str, *, completion_note: str | None = None) -> dict:
        """完工（目标类型 maintenance_work_order）。"""
        params = {}
        if completion_note is not None:
            params['completion_note'] = completion_note
        return self.apply_action('complete_work_order', target_id, params)

    def execute_transfer(self, target_id: str, *, note: str | None = None) -> dict:
        """执行调拨（目标类型 transfer_order）。"""
        params = {}
        if note is not None:
            params['note'] = note
        return self.apply_action('execute_transfer', target_id, params)

    def cancel_transfer(self, target_id: str, *, note: str | None = None) -> dict:
        """取消调拨（目标类型 transfer_order）。"""
        params = {}
        if note is not None:
            params['note'] = note
        return self.apply_action('cancel_transfer', target_id, params)

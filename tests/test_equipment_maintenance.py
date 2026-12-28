"""样例②设备维护种子版测试：故障队列、派工/完工、备件规则拦截、审计。"""

import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import server  # noqa: E402
from ontology_os.store import ActionRejected, Store  # noqa: E402


class TestEquipmentMaintenance(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_seed_objects_and_queue(self):
        data = self.store.equipment_maintenance()
        self.assertEqual(data["summary"], {
            "open": 3, "reported": 2, "blocked_by_spare": 1,
            "completed": 1})
        queue = [r["work_order"]["work_order_no"] for r in data["queue"]]
        # 紧急 > 高 > 普通；已完工 WO-2026-004 不在故障队列
        self.assertEqual(queue,
                         ["WO-2026-001", "WO-2026-002", "WO-2026-003"])
        by_no = {r["work_order"]["work_order_no"]: r
                 for r in data["work_orders"]}
        self.assertTrue(by_no["WO-2026-001"]["dispatchable"])
        self.assertFalse(by_no["WO-2026-002"]["spare_available"])
        self.assertFalse(by_no["WO-2026-002"]["dispatchable"])
        self.assertTrue(by_no["WO-2026-003"]["completable"])
        self.assertEqual(by_no["WO-2026-001"]["equipment"]["name"],
                         "数控加工中心一号")
        self.assertEqual(by_no["WO-2026-002"]["spare_part"]["available_qty"],
                         0)

    def test_query_filters_queue(self):
        data = self.store.equipment_maintenance("伺服")
        self.assertEqual(
            [r["work_order"]["work_order_no"] for r in data["queue"]],
            ["WO-2026-002"])

    def test_assign_success_writes_audit(self):
        result = self.store.apply_action(
            "assign_work_order", "WO-2026-001",
            {"assignee": "张师傅"}, "dispatcher")
        self.assertTrue(result["ok"])
        self.assertEqual(result["object"]["status"], "assigned")
        self.assertEqual(result["object"]["assignee"], "张师傅")
        audit = self.store.audit[-1]
        self.assertEqual((audit["action"], audit["outcome"],
                          audit["actor"]),
                         ("assign_work_order", "applied", "dispatcher"))

    def test_assign_blocked_when_spare_insufficient(self):
        with self.assertRaises(ActionRejected) as ctx:
            self.store.apply_action(
                "assign_work_order", "WO-2026-002",
                {"assignee": "张师傅"}, "dispatcher")
        self.assertEqual(ctx.exception.detail["rule_id"],
                         "spare_part_available_for_dispatch")
        self.assertIn("备件", str(ctx.exception))
        # 拒绝留审计，工单状态不变
        audit = self.store.audit[-1]
        self.assertEqual((audit["outcome"], audit["rule_ref"]),
                         ("rejected", "spare_part_available_for_dispatch"))
        wo = self.store.get_object("maintenance_work_order", "WO-2026-002")
        self.assertEqual(wo["status"], "reported")

    def test_complete_flow_and_state_guards(self):
        result = self.store.apply_action(
            "complete_work_order", "WO-2026-003",
            {"completion_note": "皮带已更换"}, "li")
        self.assertEqual(result["object"]["status"], "completed")
        self.assertEqual(result["object"]["completion_note"], "皮带已更换")
        self.assertNotIn(
            "WO-2026-003",
            [r["work_order"]["work_order_no"]
             for r in self.store.equipment_maintenance()["queue"]])
        # 未派工不能直接完工；已完工不能再派工
        with self.assertRaises(ActionRejected):
            self.store.apply_action("complete_work_order", "WO-2026-001",
                                    {}, "li")
        with self.assertRaises(ActionRejected):
            self.store.apply_action(
                "assign_work_order", "WO-2026-004",
                {"assignee": "张师傅"}, "dispatcher")

    def test_object_detail_links_equipment_and_spare(self):
        detail = self.store.object_detail(
            "maintenance_work_order", "WO-2026-001")
        self.assertEqual(detail["linked"]["equipment"][0]["equipment_code"],
                         "EQ-CNC-01")
        self.assertEqual(
            detail["linked"]["spare_part"][0]["spare_part_code"],
            "SP-BEARING-6205")


class TestEquipmentHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_store = server.STORE
        server.STORE = Store()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        server.STORE = cls.old_store

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path,
                     body=json.dumps(body) if body is not None else None,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, data

    def test_queue_and_dispatch_routes(self):
        status, data = self.request("GET", "/api/equipment-maintenance")
        self.assertEqual(status, 200)
        self.assertEqual(data["summary"]["open"], 3)
        status, data = self.request(
            "POST", "/api/actions/assign_work_order",
            {"target_id": "WO-2026-002", "params": {"assignee": "张师傅"}})
        self.assertEqual(status, 422)
        self.assertEqual(data["rule_id"],
                         "spare_part_available_for_dispatch")
        status, data = self.request(
            "POST", "/api/actions/assign_work_order",
            {"target_id": "WO-2026-001", "params": {"assignee": "张师傅"}})
        self.assertEqual(status, 200)
        self.assertEqual(data["object"]["status"], "assigned")


if __name__ == "__main__":
    unittest.main()

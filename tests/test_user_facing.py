"""用户面三小件测试：全局搜索、审计导出 CSV、发布前差异。

种子：PO-2026-001/004 用 MAT-001，客户订单 SO-9001 用 MAT-001，
库存 INV-001/004/005 是 MAT-001 三仓，物料 MAT-001 主控芯片 X1，
调拨单 TRF-2026-001 也是 MAT-001。
"""

import csv
import http.client
import io
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.server import required_permission  # noqa: E402
from ontology_os.store import ActionRejected, Store, ValidationError  # noqa: E402


class TestGlobalSearch(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_cross_type_grouped_with_matched_fields(self):
        result = self.store.global_search("MAT-001")
        by_type = {g["object_type"]: g for g in result["groups"]}
        self.assertEqual(set(by_type), {"purchase_order", "material",
                                        "inventory", "customer_order",
                                        "transfer_order"})
        self.assertEqual(result["total"], 8)  # 样例③：库存三仓+调拨单
        po_ids = [r["id"] for r in by_type["purchase_order"]["results"]]
        self.assertEqual(po_ids, ["PO-2026-001", "PO-2026-004"])
        hit = by_type["purchase_order"]["results"][0]
        self.assertEqual(hit["matched_fields"][0]["field"], "material_code")
        self.assertEqual(hit["matched_fields"][0]["value"], "MAT-001")
        self.assertEqual(by_type["material"]["display_name"], "物料")

    def test_exact_pk_and_title_rank_first_case_insensitive(self):
        result = self.store.global_search("po-2026-001")
        first = result["groups"][0]["results"][0]
        self.assertEqual((result["groups"][0]["object_type"], first["id"]),
                         ("purchase_order", "PO-2026-001"))
        result = self.store.global_search("主控芯片")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["groups"][0]["results"][0]["title"],
                         "主控芯片 X1")

    def test_empty_and_limit(self):
        self.assertEqual(self.store.global_search("")["total"], 0)
        self.assertEqual(self.store.global_search("不存在的词")["groups"], [])
        limited = self.store.global_search("MAT-00", limit=2)
        self.assertGreater(limited["total"], 2)
        self.assertEqual(limited["returned"], 2)


class TestAuditCsv(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.apply_action("expedite_po", "PO-2026-001", {}, "alice")
        with self.assertRaises(ActionRejected):
            # PO-2026-003 已冻结，改期被规则拒绝 -> rejected 审计
            self.store.apply_action("reschedule_po", "PO-2026-003",
                                    {"new_promise_date": "2027-01-10"},
                                    "bob")
        self.store.record_denied("mallory", "GET /api/audit", "/api/audit",
                                 '无权限, "audit"')

    def _rows(self, text):
        self.assertTrue(text.startswith("\ufeff"))  # Excel 中文不乱码
        return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))

    def test_export_all_and_filters(self):
        rows = self._rows(self.store.audit_csv())
        self.assertEqual([r["outcome"] for r in rows],
                         ["applied", "rejected", "denied"])
        self.assertEqual(rows[0]["actor"], "alice")
        self.assertIn("expedite_count: 0 -> 1", rows[0]["changes"])
        self.assertEqual(rows[2]["message"], '无权限, "audit"')  # CSV 转义
        rejected = self._rows(self.store.audit_csv(outcome="rejected"))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["action"], "reschedule_po")
        by_action = self._rows(self.store.audit_csv(action="expedite_po"))
        self.assertEqual([r["target"] for r in by_action], ["PO-2026-001"])


class TestDraftDiff(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_no_diff_initially(self):
        diff = self.store.draft_diff()
        self.assertEqual(diff["summary"]["total"], 0)
        self.assertFalse(diff["draft_dirty"])

    def test_added_removed_changed_field_level(self):
        self.store.add_draft_object_type(
            {"id": "depot", "display_name": "场站",
             "primary_key": "depot_code"})
        self.store.delete_draft_link_type("po_receipts")
        rule = dict(self.store._draft_rules[0])
        rule["expression"] = "order.reschedule_days <= 5"
        self.store.update_draft_rule(rule["id"], rule)
        # 对象类型属性级变更：改 purchase_order 的 qty 显示名
        ot = json.loads(json.dumps(
            self.store._draft_ontology["object_types"][0]))
        for prop in ot["properties"]:
            if prop["id"] == "qty":
                prop["display_name"] = "采购数量"
        self.store.update_draft_object_type(ot["id"], ot)

        diff = self.store.draft_diff()
        self.assertEqual(diff["summary"],
                         {"added": 1, "removed": 1, "changed": 2, "total": 4})
        self.assertEqual(diff["sections"]["object_types"]["added"][0]["id"],
                         "depot")
        self.assertEqual(diff["sections"]["link_types"]["removed"][0]["id"],
                         "po_receipts")
        rule_change = diff["sections"]["rules"]["changed"][0]["changes"]
        self.assertEqual([c["path"] for c in rule_change], ["expression"])
        self.assertIn("<= 7", rule_change[0]["before"])
        self.assertIn("<= 5", rule_change[0]["after"])
        ot_changes = diff["sections"]["object_types"]["changed"][0]["changes"]
        self.assertIn("properties[qty].display_name",
                      [c["path"] for c in ot_changes])

    def test_diff_clears_after_publish(self):
        self.store.add_draft_object_type(
            {"id": "depot", "display_name": "场站",
             "primary_key": "depot_code"})
        self.assertEqual(self.store.draft_diff()["summary"]["total"], 1)
        self.store.publish("加仓库")
        self.assertEqual(self.store.draft_diff()["summary"]["total"], 0)

    def _draft_purchase_order(self):
        return json.loads(json.dumps(
            self.store._draft_ontology["object_types"][0]))

    def test_breaking_changes_empty_without_changes(self):
        # 无变更时稳定返回空列表，summary 形状不变
        diff = self.store.draft_diff()
        self.assertEqual(diff["breaking_changes"], [])
        self.assertEqual(set(diff["summary"]),
                         {"added", "removed", "changed", "total"})

    def test_breaking_primary_key_change_flagged(self):
        ot = self._draft_purchase_order()
        ot["primary_key"] = "supplier_code"
        self.store.update_draft_object_type(ot["id"], ot)
        breaking = self.store.draft_diff()["breaking_changes"]
        self.assertEqual(len(breaking), 1)
        self.assertEqual(breaking[0]["kind"], "primary_key_changed")
        self.assertEqual(breaking[0]["object_type"], "purchase_order")
        self.assertEqual((breaking[0]["before"], breaking[0]["after"]),
                         ("po_no", "supplier_code"))
        self.assertIn("需专门评审", breaking[0]["reason"])

    def test_breaking_display_name_change_not_flagged(self):
        ot = self._draft_purchase_order()
        ot["display_name"] = "采购单"
        for prop in ot["properties"]:
            if prop["id"] == "qty":
                prop["display_name"] = "采购数量"
        self.store.update_draft_object_type(ot["id"], ot)
        diff = self.store.draft_diff()
        self.assertEqual(diff["summary"]["total"], 1)
        self.assertEqual(diff["breaking_changes"], [])

    def test_breaking_property_removed_and_type_changed(self):
        ot = self._draft_purchase_order()
        ot["properties"] = [p for p in ot["properties"]
                            if p["id"] != "receiving_warehouse"]
        for prop in ot["properties"]:
            if prop["id"] == "qty":
                prop["type"] = "string"
        self.store.update_draft_object_type(ot["id"], ot)
        breaking = self.store.draft_diff()["breaking_changes"]
        by_kind = {b["kind"]: b for b in breaking}
        self.assertEqual(set(by_kind),
                         {"property_removed", "property_type_changed"})
        self.assertEqual(by_kind["property_removed"]["property"],
                         "receiving_warehouse")
        self.assertEqual(
            (by_kind["property_type_changed"]["before"],
             by_kind["property_type_changed"]["after"]),
            ("integer", "string"))

    def test_breaking_object_type_removed(self):
        for link_id in ("po_supplier", "po_material", "po_receipts",
                        "po_customer_order"):
            self.store.delete_draft_link_type(link_id)
        self.store.delete_draft_object_type("purchase_order")
        breaking = self.store.draft_diff()["breaking_changes"]
        self.assertEqual([b["kind"] for b in breaking],
                         ["object_type_removed"])
        self.assertEqual(breaking[0]["object_type"], "purchase_order")

    def test_breaking_marker_in_frontend_source(self):
        source = (Path(__file__).resolve().parent.parent
                  / "frontend" / "src" / "App.jsx").read_text(
                      encoding="utf-8")
        self.assertIn("breaking_changes", source)
        self.assertIn("破坏性变更，需专门评审", source)
        self.assertIn("acknowledge_breaking", source)
        self.assertIn("我已确认以上破坏性变更，并已走专门评审", source)

    def _remove_receiving_warehouse(self):
        ot = self._draft_purchase_order()
        ot["properties"] = [p for p in ot["properties"]
                            if p["id"] != "receiving_warehouse"]
        self.store.update_draft_object_type(ot["id"], ot)

    def test_publish_breaking_requires_explicit_ack(self):
        self._remove_receiving_warehouse()
        version_before = self.store.published_version_id
        with self.assertRaises(ValidationError) as ctx:
            self.store.publish("删收货仓属性")
        self.assertIn("acknowledge_breaking=true",
                      " ".join(ctx.exception.errors))
        # 字符串 "true" 不算确认，只认布尔 true
        with self.assertRaises(ValidationError):
            self.store.publish("删收货仓属性",
                               acknowledge_breaking="true")
        self.assertEqual(self.store.published_version_id, version_before)
        self.assertTrue(self.store.draft_dirty())
        result = self.store.publish("删收货仓属性",
                                     acknowledge_breaking=True)
        self.assertEqual([b["kind"] for b in result["breaking_changes"]],
                         ["property_removed"])
        self.assertIn("已确认破坏性变更 1 条",
                      result["version"]["note"])
        self.assertIn("property_removed", result["version"]["note"])
        self.assertFalse(self.store.draft_dirty())

    def test_publish_non_breaking_needs_no_ack(self):
        ot = self._draft_purchase_order()
        ot["display_name"] = "采购单"
        self.store.update_draft_object_type(ot["id"], ot)
        result = self.store.publish("改显示名")
        self.assertEqual(result["breaking_changes"], [])
        self.assertEqual(result["version"]["note"], "改显示名")


class TestHttpUserFacing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ontology_os import server
        cls.server_module = server
        cls._old_store = server.STORE
        server.STORE = Store()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.server_module.STORE.close()
        cls.server_module.STORE = cls._old_store

    def call(self, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path)
        resp = conn.getresponse()
        body = resp.read()
        headers = dict(resp.getheaders())
        conn.close()
        return resp.status, headers, body

    def test_search_audit_csv_diff_routes(self):
        status, _, body = self.call(
            "GET", f"/api/search?q={quote('主控芯片')}")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual((status, payload["total"]), (200, 1))

        self.server_module.STORE.apply_action(
            "expedite_po", "PO-2026-001", {}, "alice")
        status, headers, body = self.call(
            "GET", "/api/audit.csv?outcome=applied")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn("ontology-os-audit.csv",
                      headers["Content-Disposition"])
        self.assertIn("expedite_po", body.decode("utf-8"))

        status, _, body = self.call("GET", "/api/definitions/diff")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual((status, payload["summary"]["total"]), (200, 0))
        self.assertEqual(payload["breaking_changes"], [])

    def test_publish_breaking_ack_http(self):
        store = Store()
        ot = json.loads(json.dumps(
            store._draft_ontology["object_types"][0]))
        ot["properties"] = [q for q in ot["properties"]
                            if q["id"] != "receiving_warehouse"]
        store.update_draft_object_type(ot["id"], ot)
        old_store = self.server_module.STORE
        self.server_module.STORE = store
        try:
            def post(body):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", self.port, timeout=5)
                conn.request("POST", "/api/definitions/publish",
                             json.dumps(body),
                             {"Content-Type": "application/json"})
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode("utf-8"))
                conn.close()
                return resp.status, payload
            status, payload = post({"note": "删属性"})
            self.assertEqual(status, 422)
            self.assertIn("acknowledge_breaking=true",
                          json.dumps(payload, ensure_ascii=False))
            status, payload = post(
                {"note": "删属性", "acknowledge_breaking": "true"})
            self.assertEqual(status, 422)
            status, payload = post(
                {"note": "删属性", "acknowledge_breaking": True})
            self.assertEqual(status, 200)
            self.assertEqual(
                [b["kind"] for b in payload["breaking_changes"]],
                ["property_removed"])
        finally:
            self.server_module.STORE = old_store
            store.close()

    def test_permissions(self):
        self.assertEqual(required_permission("GET", "/api/search"), "read")
        self.assertEqual(required_permission("GET", "/api/audit.csv"),
                         "audit")
        self.assertEqual(
            required_permission("GET", "/api/definitions/diff"), "config")


if __name__ == "__main__":
    unittest.main()

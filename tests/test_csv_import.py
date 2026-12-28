"""CSV 数据导入测试：映射预览、逐行校验、错误行明示、落库与审计。"""

import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import server  # noqa: E402
from ontology_os.server import required_permission  # noqa: E402
from ontology_os.store import NotFoundError, Store, ValidationError  # noqa: E402

SUPPLIER_CSV = (
    "供应商编码,供应商名称,tier,contact\n"
    "SUP-009,新供应商,A,王五\n"
    "SUP-010,坏等级,X,赵六\n"
    ",无主键,B,钱七\n"
    "SUP-009,重复主键,B,孙八\n"
)


class TestCsvImport(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_preview_auto_mapping_and_error_rows(self):
        preview = self.store.preview_csv_import("supplier", SUPPLIER_CSV)
        self.assertEqual(preview["mapping"], {
            "供应商编码": "supplier_code", "供应商名称": "name",
            "tier": "tier", "contact": "contact"})
        self.assertEqual(preview["summary"],
                         {"total": 4, "valid": 1, "invalid": 3})
        errors = {r["row_number"]: r["errors"] for r in preview["rows"]
                  if r["errors"]}
        self.assertIn("不在枚举内", errors[3][0])
        self.assertIn("主键 supplier_code 为空", errors[4][0])
        self.assertIn("重复", errors[5][0])
        # 预览不写库
        self.assertIsNone(self.store.get_object("supplier", "SUP-009"))

    def test_import_valid_rows_and_audit(self):
        result = self.store.import_csv("supplier", SUPPLIER_CSV,
                                       actor="importer")
        self.assertEqual(result["imported"], ["SUP-009"])
        self.assertEqual([e["row_number"] for e in result["errors"]],
                         [3, 4, 5])
        obj = self.store.get_object("supplier", "SUP-009")
        self.assertEqual((obj["name"], obj["tier"]), ("新供应商", "A"))
        audit = self.store.audit[-1]
        self.assertEqual((audit["action"], audit["outcome"],
                          audit["actor"]),
                         ("csv_import", "applied", "importer"))
        self.assertEqual(audit["changes"]["error_rows"], [3, 4, 5])

    def test_upsert_merges_and_create_only_skips_existing(self):
        existing = self.store.list_objects("supplier")[0]
        pk = existing["supplier_code"]
        csv_text = f"supplier_code,name\n{pk},改名后的供应商\n"
        result = self.store.import_csv("supplier", csv_text,
                                       mode="create_only")
        self.assertEqual(result["imported"], [])
        self.assertIn("已存在", result["errors"][0]["errors"][0])
        result = self.store.import_csv("supplier", csv_text, mode="upsert")
        self.assertEqual(result["updated"], [pk])
        merged = self.store.get_object("supplier", pk)
        self.assertEqual(merged["name"], "改名后的供应商")
        self.assertEqual(merged["tier"], existing["tier"])  # 未给字段保留

    def test_type_coercion_and_custom_mapping(self):
        csv_text = ("单号,数量,延期,状态\n"
                    "PO-2026-101,500,3,open\n"
                    "PO-2026-102,不是数字,1,open\n")
        mapping = {"单号": "po_no", "数量": "qty", "延期": "delay_days",
                   "状态": "status"}
        preview = self.store.preview_csv_import(
            "purchase_order", csv_text, mapping)
        self.assertEqual(preview["summary"]["valid"], 1)
        self.assertEqual(preview["rows"][0]["object"]["qty"], 500)
        self.assertIn("不是合法的 integer",
                      preview["rows"][1]["errors"][0])

    def test_mapping_and_type_guards(self):
        with self.assertRaises(ValidationError):
            self.store.preview_csv_import(
                "supplier", "a,b\n1,2\n", {"a": "ghost_prop"})
        with self.assertRaises(ValidationError):
            self.store.preview_csv_import("supplier", "name\nx\n")
        with self.assertRaises(ValidationError):
            self.store.preview_csv_import("customer_order",
                                          "so_no\nSO-1\n")
        with self.assertRaises(NotFoundError):
            self.store.preview_csv_import("ghost_type", "a\n1\n")
        with self.assertRaises(ValidationError):
            self.store.import_csv("supplier", SUPPLIER_CSV, mode="replace")

    def test_all_invalid_rows_rejected_with_audit(self):
        with self.assertRaises(ValidationError) as ctx:
            self.store.import_csv("supplier", "supplier_code,tier\n,X\n")
        self.assertTrue(ctx.exception.errors)
        self.assertEqual(self.store.audit[-1]["outcome"], "rejected")


class TestCsvImportHttp(unittest.TestCase):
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

    def test_preview_and_import_routes(self):
        self.assertEqual(required_permission("POST", "/api/csv-import"),
                         "config")
        self.assertEqual(
            required_permission("POST", "/api/csv-import/preview"),
            "config")
        status, data = self.request(
            "POST", "/api/csv-import/preview",
            {"object_type": "supplier", "csv_text": SUPPLIER_CSV})
        self.assertEqual(status, 200)
        self.assertEqual(data["summary"]["valid"], 1)
        status, data = self.request(
            "POST", "/api/csv-import",
            {"object_type": "supplier", "csv_text": SUPPLIER_CSV})
        self.assertEqual(status, 200)
        self.assertEqual(data["imported"], ["SUP-009"])
        self.assertEqual(len(data["errors"]), 3)


if __name__ == "__main__":
    unittest.main()

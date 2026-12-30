"""派生属性声明化（阶段 1）测试：声明驱动求值、参数可改、发布校验。

基线口径（种子声明默认参数）：PO-2026-001 风险分 66.3、齐套率 0.24，
与声明化之前的写死函数结果一致。
"""

import copy
import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import derived as derived_props, server  # noqa: E402
from ontology_os.server import required_permission  # noqa: E402
from ontology_os.store import NotFoundError, Store, ValidationError  # noqa: E402
from ontology_os.validation import validate_definitions  # noqa: E402


class TestDerivedDeclarations(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_seed_declarations_drive_runtime_values(self):
        detail = self.store.object_detail("purchase_order", "PO-2026-001")
        self.assertEqual(detail["derived"]["delay_risk_score"], 66.3)
        self.assertEqual(detail["derived"]["kit_rate"], 0.24)
        self.assertIn("risk_factors", detail["derived"])
        self.assertIn("kit_breakdown", detail["derived"])
        declared = self.store.graph()["derived_properties"]
        self.assertEqual([d["id"] for d in declared],
                         ["delay_risk_score", "kit_rate"])
        draft = self.store.draft_view()["ontology"]["derived_properties"]
        self.assertEqual([d["id"] for d in draft],
                         ["delay_risk_score", "kit_rate"])

    def test_parameter_change_publishes_and_reevaluates(self):
        before = self.store.object_detail(
            "purchase_order", "PO-2026-001")["derived"]["delay_risk_score"]
        item = copy.deepcopy(derived_props.DEFAULT_DERIVED_PROPERTIES[0])
        item["parameters"]["delay_weight"] = 0  # 延期项归零
        self.store.update_draft_derived_property("delay_risk_score", item)
        # 草稿未发布：运行时仍按已发布声明
        self.assertEqual(
            self.store.object_detail("purchase_order", "PO-2026-001")
            ["derived"]["delay_risk_score"], before)
        diff = self.store.draft_diff()
        changed = diff["sections"]["derived_properties"]["changed"]
        self.assertEqual([c["id"] for c in changed], ["delay_risk_score"])
        self.store.publish("风险分延期权重归零")
        after = self.store.object_detail(
            "purchase_order", "PO-2026-001")["derived"]
        self.assertEqual(after["risk_factors"]["delay_days"]["points"], 0)
        self.assertEqual(after["risk_factors"]["delay_days"]["max_points"], 0)
        self.assertLess(after["delay_risk_score"], before)
        # 回滚随定义版本恢复旧权重
        self.store.rollback(1)
        self.assertEqual(
            self.store.object_detail("purchase_order", "PO-2026-001")
            ["derived"]["delay_risk_score"], before)

    def test_kit_rate_parameter_excludes_inventory(self):
        item = copy.deepcopy(derived_props.DEFAULT_DERIVED_PROPERTIES[1])
        item["parameters"]["include_inventory"] = False
        self.store.update_draft_derived_property("kit_rate", item)
        self.store.publish("齐套率只看已到货")
        derived = self.store.object_detail(
            "purchase_order", "PO-2026-001")["derived"]
        self.assertEqual(derived["kit_rate"], 0.2)  # 200/1000
        self.assertEqual(derived["kit_breakdown"]["available_qty"], 40)
        self.assertFalse(derived["kit_breakdown"]["include_inventory"])

    def test_delete_declaration_removes_metric_after_publish(self):
        self.store.delete_draft_derived_property("kit_rate")
        # 删派生属性属破坏性变更，显式确认后发布
        self.store.publish("下线齐套率", acknowledge_breaking=True)
        derived = self.store.object_detail(
            "purchase_order", "PO-2026-001")["derived"]
        self.assertNotIn("kit_rate", derived)
        self.assertIn("delay_risk_score", derived)

    def test_add_declaration_and_duplicate_rejected(self):
        item = copy.deepcopy(derived_props.DEFAULT_DERIVED_PROPERTIES[1])
        item["id"] = "receipt_only_rate"
        item["display_name"] = "到货覆盖率"
        item["parameters"]["include_inventory"] = False
        item["breakdown_key"] = "receipt_only_breakdown"
        self.store.add_draft_derived_property(item)
        with self.assertRaises(ValidationError):
            self.store.add_draft_derived_property(item)
        self.store.publish("新增到货覆盖率")
        derived = self.store.object_detail(
            "purchase_order", "PO-2026-001")["derived"]
        self.assertEqual(derived["receipt_only_rate"], 0.2)
        self.assertIn("receipt_only_breakdown", derived)

    def test_missing_declaration_key_uses_legacy_defaults(self):
        ontology = copy.deepcopy(self.store.ontology)
        ontology.pop("derived_properties")
        self.assertEqual(
            [d["id"] for d in derived_props.definitions_for(ontology)],
            ["delay_risk_score", "kit_rate"])
        ontology["derived_properties"] = []
        self.assertEqual(derived_props.definitions_for(ontology), [])

    def test_update_missing_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            self.store.update_draft_derived_property("ghost", {})
        with self.assertRaises(NotFoundError):
            self.store.delete_draft_derived_property("ghost")


class TestDerivedValidation(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        draft = self.store.draft_view()
        self.ontology = draft["ontology"]
        for rule in draft["rules"]:
            rule.pop("projection_zh", None)
            rule.pop("engine", None)
        self.rules = draft["rules"]

    def errors(self, mutate):
        ontology = copy.deepcopy(self.ontology)
        mutate(ontology["derived_properties"])
        return validate_definitions(ontology, copy.deepcopy(self.rules))

    def assert_rejected(self, needle, mutate):
        errors = self.errors(mutate)
        self.assertTrue(any(needle in e for e in errors),
                        f"{needle!r} not in {errors}")

    def test_seed_declarations_valid(self):
        self.assertEqual(self.errors(lambda items: None), [])

    def test_unknown_function_ref_rejected(self):
        self.assert_rejected(
            "function_ref 未注册",
            lambda items: items[0].update(function_ref="eval_anything"))

    def test_unknown_and_out_of_range_parameters_rejected(self):
        self.assert_rejected(
            "未知参数",
            lambda items: items[0]["parameters"].update(bogus=1))
        self.assert_rejected(
            "超出范围",
            lambda items: items[0]["parameters"].update(delay_weight=101))
        self.assert_rejected(
            "必须是布尔值",
            lambda items: items[1]["parameters"].update(
                include_inventory="yes"))

    def test_bad_inputs_rejected(self):
        self.assert_rejected(
            "match 目标字段不是",
            lambda items: items[0]["inputs"][0].update(
                match={"ghost_field": "supplier_code"}))
        self.assert_rejected(
            "object_type 不存在",
            lambda items: items[0].update(object_type="ghost_type"))
        self.assert_rejected(
            "不能占用属性 id",
            lambda items: items[0].update(id="delay_days"))


class TestDerivedHttp(unittest.TestCase):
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

    def test_draft_crud_routes_and_permission(self):
        self.assertEqual(
            required_permission("PUT", "/api/draft/derived-properties/x"),
            "config")
        item = copy.deepcopy(derived_props.DEFAULT_DERIVED_PROPERTIES[0])
        item["parameters"]["tier_a_points"] = 30
        status, data = self.request(
            "PUT", "/api/draft/derived-properties/delay_risk_score",
            {"derived_property": item})
        self.assertEqual(status, 200)
        self.assertTrue(data["draft_dirty"])
        status, data = self.request("POST", "/api/definitions/publish",
                                    {"note": "A 级分改 30"})
        self.assertEqual(status, 200)
        status, data = self.request(
            "GET", "/api/objects/purchase_order/PO-2026-001")
        self.assertEqual(status, 200)
        self.assertEqual(
            data["derived"]["risk_factors"]["supplier_tier"]["points"], 30)
        status, _ = self.request(
            "DELETE", "/api/draft/derived-properties/ghost")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()

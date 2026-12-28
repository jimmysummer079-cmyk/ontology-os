"""v0 测试（标准库 unittest，零依赖）：python3 -m unittest discover -s tests -v

覆盖：规则求值真/假（三联体自带 tests 逐条）、残缺表达式诊断、危险表达式拒绝、
改期超限/冻结被拒且写审计、合法动作改状态+审计、本体定义完整性、工作台标记。
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import rules as rule_engine  # noqa: E402
from ontology_os.store import ActionRejected, Store  # noqa: E402


class TestRules(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_triplet_self_tests_true_and_false(self):
        # 每条三联体自带 tests 含真/假样例，逐条断言（zen 与内置引擎都应一致）
        for rule in self.store.rules:
            expects = {t["expect"] for t in rule["tests"]}
            self.assertEqual(expects, {True, False}, rule["id"])
            for t in rule["tests"]:
                self.assertEqual(
                    bool(rule_engine.evaluate(rule["expression"], t["input"])),
                    t["expect"], f"{rule['id']} {t}")

    def test_broken_expression_diagnosis(self):
        for expr in ["order.reschedule_days <=", "", "order..delay_days > 3"]:
            diag = rule_engine.validate(expr)
            self.assertFalse(diag["ok"], expr)
            self.assertTrue(diag["errors"], expr)
            with self.assertRaises(rule_engine.ExpressionError):
                rule_engine.evaluate(expr, {"order": {"reschedule_days": 1}})

    def test_dangerous_expression_rejected(self):
        # 绝不 eval 任意代码：函数调用/下标在内置引擎被白名单拒绝；
        # zen 引擎本身也不执行宿主代码，未知函数应报错而非返回结果。
        with self.assertRaises(Exception):
            rule_engine.evaluate("__import__('os').system('id')", {})
        if rule_engine.ENGINE == "builtin-restricted":
            # 下标在内置引擎被白名单拒绝（zen 语法里下标是合法字段访问，不算危险）
            with self.assertRaises(Exception):
                rule_engine.evaluate("order['status'] == 'open'",
                                     {"order": {"status": "open"}})

    def test_chinese_projection(self):
        rule = self.store.rule("escalation_required")
        proj = rule_engine.chinese_projection(rule)
        self.assertIn("采购订单.延期天数", proj)
        self.assertIn("供应商.等级", proj)
        self.assertIn("且", proj)


class TestActions(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_reschedule_over_7_days_rejected_and_audited(self):
        po = self.store.get_object("purchase_order", "PO-2026-001")
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("reschedule_po", "PO-2026-001",
                                    {"new_date": "2026-12-31"})  # +10 天
        self.assertIn("不得超过 7 天", str(cm.exception))
        self.assertEqual(po["promise_date"], "2026-12-21")  # 状态未被改
        self.assertEqual(self.store.audit[-1]["outcome"], "rejected")
        self.assertEqual(self.store.audit[-1]["rule_ref"], "reschedule_within_7d")

    def test_reschedule_frozen_rejected(self):
        with self.assertRaises(ActionRejected):
            self.store.apply_action("reschedule_po", "PO-2026-003",
                                    {"new_date": "2026-12-20"})  # +3 天但已冻结

    def test_legal_reschedule_changes_state_and_audit(self):
        result = self.store.apply_action("reschedule_po", "PO-2026-001",
                                         {"new_date": "2026-12-26"})  # +5 天
        po = result["object"]
        self.assertEqual((po["promise_date"], po["status"], po["delay_days"]),
                         ("2026-12-26", "rescheduled", 0))
        audit = self.store.audit[-1]
        self.assertEqual(audit["outcome"], "applied")
        self.assertEqual(audit["changes"]["promise_date"],
                         {"from": "2026-12-21", "to": "2026-12-26"})

    def test_expedite_and_escalate(self):
        r = self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual((r["object"]["expedite_count"], r["object"]["status"]),
                         (1, "expediting"))
        r = self.store.apply_action("escalate_po", "PO-2026-001", {})
        self.assertTrue(r["escalation_required_by_rule"])  # 延期5天+A级
        self.assertEqual(r["object"]["status"], "escalated")
        self.assertEqual(len(self.store.audit), 2)

    def test_workbench_flags(self):
        rows = {r["po"]["po_no"]: r for r in self.store.workbench()["delayed_orders"]}
        self.assertNotIn("PO-2026-004", rows)              # 未延期不进队列
        self.assertTrue(rows["PO-2026-001"]["escalation_required"])
        self.assertTrue(rows["PO-2026-001"]["shortage_risk"])
        self.assertEqual(rows["PO-2026-001"]["customer_orders"][0]["so_no"], "SO-9001")
        self.assertFalse(rows["PO-2026-002"]["escalation_required"])  # B 级/延期2天


class TestOntologyIntegrity(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_five_objects_plus_readonly_customer_order(self):
        types = {o["id"]: o for o in self.store.ontology["object_types"]}
        for tid in ["purchase_order", "supplier", "material", "inventory", "receipt"]:
            self.assertIn(tid, types)
            self.assertFalse(types[tid]["readonly"])
        self.assertTrue(types["customer_order"]["readonly"])

    def test_every_property_mapped_and_links_valid(self):
        types = {o["id"] for o in self.store.ontology["object_types"]}
        for ot in self.store.ontology["object_types"]:
            self.assertTrue(ot["backing"]["tables"], ot["id"])
            for p in ot["properties"]:
                self.assertIn(p["source"]["table"], ot["backing"]["tables"],
                              f"{ot['id']}.{p['id']}")
                self.assertTrue(p["source"]["column"])
        for link in self.store.ontology["link_types"]:
            self.assertIn(link["from"]["type"], types)
            self.assertIn(link["to"]["type"], types)
        # 采购订单的表↔表 join 键必须声明
        po = self.store.object_type("purchase_order")
        self.assertIn("po_no", po["backing"]["joins"][0]["on"])

    def test_seed_references_resolve(self):
        for po in self.store.objects["purchase_order"]:
            self.assertIsNotNone(self.store.get_object("supplier", po["supplier_code"]))
            self.assertIsNotNone(self.store.get_object("material", po["material_code"]))
        detail = self.store.object_detail("purchase_order", "PO-2026-001")
        self.assertEqual(detail["linked"]["supplier"][0]["tier"], "A")
        self.assertEqual(detail["linked"]["customer_orders"][0]["so_no"], "SO-9001")


if __name__ == "__main__":
    unittest.main()

import copy
import unittest

from ontology_os.decision_tables import (
    DEMO_CONTEXT,
    DEMO_TABLE,
    DecisionTableError,
    evaluate_table,
    table_projection_zh,
    validate_table,
)


class DecisionTableTest(unittest.TestCase):
    def test_first_hit(self):
        out = evaluate_table(DEMO_TABLE, DEMO_CONTEXT)
        self.assertEqual(out["hit_rows"], ["r1"])
        self.assertEqual(out["results"], [{"action": "escalate"}])

    def test_fallback_row(self):
        ctx = {"order": {"delay_days": 2}, "supplier": {"tier": "B"}}
        out = evaluate_table(DEMO_TABLE, ctx)
        self.assertEqual(out["hit_rows"], ["r3"])
        self.assertEqual(out["results"], [{"action": "watch"}])

    def test_collect_policy(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["hit_policy"] = "collect"
        ctx = {"order": {"delay_days": 9}, "supplier": {"tier": "A"}}
        out = evaluate_table(table, ctx)
        self.assertEqual(out["hit_rows"], ["r1", "r2", "r3"])

    def test_no_hit_without_fallback(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"] = table["rows"][:2]
        ctx = {"order": {"delay_days": 1}, "supplier": {"tier": "B"}}
        out = evaluate_table(table, ctx)
        self.assertEqual(out["hit_rows"], [])
        self.assertTrue(any("空洞" in w for w in out["warnings"]))

    def test_broken_cell_diagnosed(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"][0]["conditions"][0] = "<="
        diag = validate_table(table)
        self.assertFalse(diag["ok"])
        self.assertTrue(any("r1" in e for e in diag["errors"]))

    def test_unreachable_row_warned(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"].insert(0, {"id": "r0", "conditions": ["", ""],
                                  "actions": ["watch"]})
        diag = validate_table(table)
        self.assertTrue(any("不可达" in w for w in diag["warnings"]))

    def test_projection_zh(self):
        lines = table_projection_zh(DEMO_TABLE)
        self.assertIn("采购订单.延期天数 > 3", lines[0])
        self.assertIn("供应商.等级 = 'A'", lines[0])

    def test_hits_carry_chinese_explanation(self):
        out = evaluate_table(DEMO_TABLE, DEMO_CONTEXT)
        self.assertEqual(len(out["hits"]), 1)
        hit = out["hits"][0]
        self.assertEqual(hit["row_id"], "r1")
        self.assertEqual(hit["result"], {"action": "escalate"})
        self.assertIn("命中行 r1", hit["explanation_zh"])
        self.assertIn("采购订单.延期天数 > 3", hit["projection_zh"])
        self.assertIn("first", out["explanation_zh"])

    def test_no_hit_explanation_names_the_hole(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"] = table["rows"][:2]
        ctx = {"order": {"delay_days": 1}, "supplier": {"tier": "B"}}
        out = evaluate_table(table, ctx)
        self.assertEqual(out["hits"], [])
        self.assertIn("空洞", out["explanation_zh"])

    def test_invalid_table_raises(self):
        with self.assertRaises(DecisionTableError):
            evaluate_table({"hit_policy": "first"}, {})


if __name__ == "__main__":
    unittest.main()

"""智能问数最小版：规则解析计数/求和/平均/分组/筛选/清单/不懂明说。"""

import unittest

from ontology_os.store import Store


class AskTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_count_with_delay_filter(self):
        r = self.store.ask("延期采购订单有多少？")
        self.assertTrue(r["understood"])
        self.assertEqual(r["value"], 3)
        self.assertEqual(r["provenance"]["source_ids"],
                         ["PO-2026-001", "PO-2026-002", "PO-2026-003"])
        self.assertIn("延期天数 > 0", r["provenance"]["caliber"])

    def test_group_by_supplier_resolves_name(self):
        r = self.store.ask("按供应商统计延期采购订单数量")
        self.assertTrue(r["understood"])
        self.assertEqual(len(r["rows"]), 3)
        self.assertTrue(any("华强精密" in row["group"]
                            for row in r["rows"]))
        self.assertTrue(all(row["value"] == 1 for row in r["rows"]))

    def test_sum_and_avg_and_max(self):
        self.assertEqual(
            self.store.ask("采购订单订购数量总和是多少？")["value"], 3800)
        self.assertEqual(
            self.store.ask("平均延期天数是多少？")["value"], 4.0)
        self.assertEqual(
            self.store.ask("最大延期天数是多少？")["value"], 9)

    def test_list_below_safety_stock(self):
        r = self.store.ask("哪些库存低于安全库存？")
        self.assertTrue(r["understood"])
        self.assertEqual([row["inventory_id"] for row in r["rows"]],
                         ["INV-001", "INV-006", "INV-007"])  # 样例③多仓种子

    def test_numeric_threshold_and_status_filter(self):
        self.assertEqual(
            self.store.ask("延期超过3天的采购订单有几单")["value"], 2)
        self.assertEqual(
            self.store.ask("冻结的采购订单订购数量总和")["value"], 2000)

    def test_cargo_and_tier_and_group_sum(self):
        self.assertEqual(self.store.ask("海运中的货物有几票？")["value"], 1)
        self.assertEqual(self.store.ask("A级供应商有几家？")["value"], 1)
        r = self.store.ask("按仓库统计可用库存总和")
        self.assertEqual({row["group"]: row["value"] for row in r["rows"]},
                         {"WH-DG": 2500, "WH-SZ": 1020, "WH-SH": 260})  # 样例③三仓

    def test_code_filter_and_longest_type_match(self):
        self.assertEqual(
            self.store.ask("SUP-001的采购订单数量")["value"], 1)
        r = self.store.ask("客户订单有多少")
        self.assertEqual(r["parsed"]["object_type"], "customer_order")
        self.assertEqual(r["value"], 2)

    def test_most_delayed_order_names_the_object(self):
        # 演示现场最自然的问法：不能误答成计数，要报出是哪张单
        r = self.store.ask("延期最严重的订单是哪张？")
        self.assertTrue(r["understood"])
        self.assertEqual(r["parsed"]["aggregation"], "max")
        self.assertEqual(r["value"], 9)
        self.assertIn("PO-2026-003", r["answer"])

    def test_unknown_says_so_with_examples(self):
        r = self.store.ask("今天天气怎么样")
        self.assertFalse(r["understood"])
        self.assertIn("没听懂", r["answer"])
        self.assertTrue(r["examples"])
        self.assertIsNone(r["value"])


if __name__ == "__main__":
    unittest.main()

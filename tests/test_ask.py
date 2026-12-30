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

    def test_compound_two_conditions_single_intent(self):
        # 双条件不能丢条件：等级经供应商关联、否定不能反着筛
        self.assertEqual(self.store.ask(
            "A级供应商延期超过3天的采购订单有几单？")["value"], 1)
        self.assertEqual(self.store.ask(
            "延期超过3天且未冻结的采购订单有几单？")["value"], 1)
        self.assertEqual(self.store.ask(
            "冻结且延期超过5天的采购订单有多少？")["value"], 1)
        self.assertEqual(self.store.ask(
            "海运中且ETA偏差超过3天的货物有几票？")["value"], 1)
        r = self.store.ask("未冻结的采购订单里延期最久的是哪张？")
        self.assertEqual(r["value"], 5)
        self.assertIn("PO-2026-001", r["answer"])

    def test_compound_negation_and_range(self):
        self.assertEqual(self.store.ask(
            "没有延期的采购订单有几单？")["value"], 1)
        self.assertEqual(self.store.ask(
            "延期天数在3到7天之间的采购订单有几单？")["value"], 1)

    def test_compound_tier_modifier_asks_order(self):
        r = self.store.ask("A级供应商延期最严重的订单是哪张？")
        self.assertTrue(r["understood"])
        self.assertEqual(r["parsed"]["object_type"], "purchase_order")
        self.assertEqual(r["value"], 5)
        self.assertIn("PO-2026-001", r["answer"])

    def test_compound_two_questions_both_answered(self):
        r = self.store.ask("延期采购订单有多少，最严重的是哪张？")
        self.assertTrue(r["understood"])
        self.assertIn("数量为 3", r["answer"])
        self.assertIn("PO-2026-003", r["answer"])
        self.assertEqual(len(r["parts"]), 2)
        r = self.store.ask("采购订单一共有多少，平均延期天数是多少？")
        self.assertIn("数量为 4", r["answer"])
        self.assertIn("平均为 4", r["answer"])
        r = self.store.ask("供应商有几家，采购订单有几单？")
        self.assertIn("供应商数量为 3", r["answer"])
        self.assertIn("采购订单数量为 4", r["answer"])
        r = self.store.ask("采购订单和客户订单各有多少？")
        self.assertIn("采购订单数量为 4", r["answer"])
        self.assertIn("客户订单数量为 2", r["answer"])

    def test_compound_list_with_count_and_group_top(self):
        r = self.store.ask("哪些库存低于安全库存，一共有多少？")
        self.assertTrue(r["understood"])
        self.assertEqual(r["parsed"]["aggregation"], "list")
        self.assertEqual(r["value"], 3)
        r = self.store.ask("按供应商统计延期采购订单数量，最多的是哪家？")
        self.assertTrue(r["understood"])
        self.assertIn("并列", r["answer"])  # 三家各 1 单，不能只报一家

    def test_compound_unparseable_refuses_honestly(self):
        for q in ("延期订单占比是多少？", "为什么采购订单延期？",
                  "平均和最大延期天数是多少？",
                  "延期采购订单有多少，明天会下雨吗？"):
            r = self.store.ask(q)
            self.assertFalse(r["understood"], q)
            self.assertIn("没听懂", r["answer"])
            self.assertIsNone(r["value"])
            self.assertTrue(r["examples"])

    def test_delay_impact_on_customer_orders_filters_first(self):
        # 条件在采购订单上、答案在客户订单上：先过滤再沿
        # allocations 关联，SO-9002（经 PO-2026-002，延期 2 天）
        # 不能误入「超过3天」的结果。
        r = self.store.ask("延期超过3天影响哪些客户订单")
        self.assertTrue(r["understood"])
        self.assertEqual(r["value"], 1)
        self.assertEqual(r["provenance"]["source_ids"], ["SO-9001"])
        self.assertNotIn("SO-9002", r["answer"].split("：", 1)[1]
                         .split("。")[0].replace("SO-9001", ""))
        self.assertIn("筛掉：SO-9002", r["provenance"]["caliber"])
        # 不同阈值
        self.assertEqual(self.store.ask(
            "延期超过5天影响哪些客户订单")["value"], 0)
        self.assertEqual(self.store.ask(
            "延期至少5天影响哪些客户订单")["value"], 1)
        self.assertEqual(self.store.ask(
            "延期影响哪些客户订单")["value"], 2)
        self.assertEqual(self.store.ask(
            "哪些客户订单受延期超过3天影响")["value"], 1)
        # 相邻问法：影响哪些采购订单仍按延期条件过滤
        r = self.store.ask("延期超过3天影响哪些采购订单")
        self.assertEqual(r["value"], 2)
        self.assertIn("PO-2026-001", r["answer"])
        self.assertIn("PO-2026-003", r["answer"])

    def test_unparsed_condition_refuses_instead_of_unfiltered_list(self):
        # 条件解析不到目标类型字段上时整句拒答，不端未过滤清单
        r = self.store.ask("哪些客户订单有延期风险")
        self.assertFalse(r["understood"])
        self.assertIn("没听懂", r["answer"])
        self.assertIsNone(r["value"])

    def test_unknown_says_so_with_examples(self):
        r = self.store.ask("今天天气怎么样")
        self.assertFalse(r["understood"])
        self.assertIn("没听懂", r["answer"])
        self.assertTrue(r["examples"])
        self.assertIsNone(r["value"])


if __name__ == "__main__":
    unittest.main()

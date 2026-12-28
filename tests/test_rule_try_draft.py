"""Miller P0 两条：试跑/投影草稿优先标注来源；语文与投影数字矛盾提示。"""
import unittest

from ontology_os.rules import prose_projection_check
from ontology_os.store import Store

CTX = {"order": {"delay_days": 3}, "supplier": {"tier": "A"}}


class TryDraftTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(db_path=":memory:")

    def test_published_when_no_draft_change(self):
        out = self.store.try_rule("escalation_required", CTX)
        self.assertEqual(out["source"], "published")
        self.assertEqual(out["source_label"], "已发布版")
        self.assertFalse(out["result"])  # 延期 3 天未超 3

    def test_unsaved_draft_rule_runs_draft_and_labels(self):
        draft = {"expression": "order.delay_days >= 3 and supplier.tier == 'A'",
                 "prose_zh": "延期超过 3 天且为 A 级供应商须升级。",
                 "bindings": []}
        out = self.store.try_rule("escalation_required", CTX, draft_rule=draft)
        self.assertEqual(out["source"], "draft")
        self.assertIn("草稿", out["source_label"])
        self.assertTrue(out["result"])
        self.assertFalse(out["published_result"])
        self.assertTrue(out["differs_from_published"])

    def test_saved_draft_preferred_over_published(self):
        draft = dict(next(r for r in self.store._draft_rules
                          if r["id"] == "escalation_required"))
        draft["expression"] = "order.delay_days >= 3 and supplier.tier == 'A'"
        self.store._draft_rules = [
            draft if r["id"] == draft["id"] else r
            for r in self.store._draft_rules]
        out = self.store.try_rule("escalation_required", CTX)
        self.assertEqual(out["source"], "draft")
        self.assertTrue(out["result"])

    def test_draft_new_rule_without_published(self):
        draft = {"expression": "order.delay_days > 1", "prose_zh": "延期超 1 天",
                 "bindings": []}
        out = self.store.try_rule("brand_new_rule", CTX, draft_rule=draft)
        self.assertEqual(out["source"], "draft")
        self.assertTrue(out["result"])
        self.assertIsNone(out["published_result"])


class ProseCheckTest(unittest.TestCase):
    def test_tightened_rule_flags_stale_prose(self):
        check = prose_projection_check({
            "prose_zh": "延期超过 3 天须升级",
            "expression": "order.delay_days > 2",
            "bindings": [{"alias": "order.delay_days", "label_zh": "延期天数"}]})
        self.assertTrue(check["mismatch"])
        self.assertEqual(check["missing_in_projection"], [3])
        self.assertIn("语文原文可能已过期", check["message"])

    def test_consistent_and_lower_bound_no_false_positive(self):
        check = prose_projection_check({
            "prose_zh": "改期不得超过七天",
            "expression": "order.reschedule_days <= 7 and order.reschedule_days >= 0",
            "bindings": [{"alias": "order.reschedule_days",
                          "label_zh": "改期天数"}]})
        self.assertFalse(check["mismatch"])

    def test_rule_view_carries_prose_check(self):
        store = Store(db_path=":memory:")
        for rule in store.rules:
            view = store.rule_view(rule)
            self.assertIn("prose_check", view)
            self.assertFalse(view["prose_check"]["mismatch"], rule["id"])


if __name__ == "__main__":
    unittest.main()

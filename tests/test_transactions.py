"""P0-4 事务一致性测试：提交失败内存与库不分叉，审计完整。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import ActionRejected, Store  # noqa: E402


class TestTransactionConsistency(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_commit_failure_keeps_memory_and_db(self):
        po_before = dict(self.store.get_object("purchase_order",
                                               "PO-2026-001"))
        with mock.patch.object(self.store.db, "insert_audit",
                               side_effect=RuntimeError("disk full")):
            with self.assertRaises(ActionRejected):
                self.store.apply_action("expedite_po", "PO-2026-001", {})
        po_after = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual(po_after["expedite_count"],
                         po_before["expedite_count"])
        self.assertEqual(po_after["status"], po_before["status"])
        self.assertEqual(self.store.edits, [])
        # 库里对象同样未变（事务回滚）
        rows = self.store.db.load_objects()["purchase_order"]
        stored = next(o for o in rows if o["po_no"] == "PO-2026-001")
        self.assertEqual(stored["expedite_count"],
                         po_before["expedite_count"])

    def test_draft_save_failure_restores_draft(self):
        before = [o["id"] for o in
                  self.store.draft_view()["ontology"]["object_types"]]
        with mock.patch.object(self.store.db, "save_draft",
                               side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                self.store.add_draft_object_type(
                    {"id": "depot", "display_name": "场站"})  # 样例③后 warehouse 已是种子对象
        after = [o["id"] for o in
                 self.store.draft_view()["ontology"]["object_types"]]
        self.assertEqual(before, after)
        self.assertFalse(self.store.versions_view()["draft_dirty"])

    def test_unknown_action_and_missing_po_audited(self):
        with self.assertRaises(ActionRejected):
            self.store.apply_action("nope_action", "PO-2026-001", {})
        with self.assertRaises(ActionRejected):
            self.store.apply_action("expedite_po", "PO-NOPE", {})
        self.assertEqual([a["outcome"] for a in self.store.audit],
                         ["rejected", "rejected"])
        self.assertEqual(self.store.edits, [])

    def test_rule_evaluation_error_wrapped_and_audited(self):
        rule = self.store.rule("reschedule_within_7d")
        original = rule["expression"]
        rule["expression"] = "order.reschedule_days / 0 <= 7"
        try:
            with self.assertRaises(ActionRejected) as cm:
                self.store.apply_action("reschedule_po", "PO-2026-001",
                                        {"new_date": "2026-12-26"})
        finally:
            rule["expression"] = original
        self.assertIn("动作执行失败", str(cm.exception))
        self.assertEqual(self.store.audit[-1]["outcome"], "rejected")
        po = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual(po["promise_date"], "2026-12-21")

    def test_reset_failure_keeps_old_state(self):
        self.store.apply_action("expedite_po", "PO-2026-001", {})
        with mock.patch.object(self.store.db, "_insert_version",
                               side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                self.store.reset()
        # 单事务回滚：旧对象/审计仍在，内存未被清
        po = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual(po["expedite_count"], 1)
        self.assertEqual(len(self.store.audit), 1)
        self.assertEqual(self.store.published_version_id, 1)


if __name__ == "__main__":
    unittest.main()

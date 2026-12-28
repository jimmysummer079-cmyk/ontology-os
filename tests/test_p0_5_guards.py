"""P0-5：改期累计上限/审批、状态机校验、动作幂等键。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import ActionRejected, Store  # noqa: E402


class TestCumulativeReschedule(unittest.TestCase):
    def setUp(self):
        self.store = Store()  # PO-2026-001 交期 2026-12-21

    def test_small_steps_cannot_bypass_cumulative_limit(self):
        self.store.apply_action("reschedule_po", "PO-2026-001",
                                {"new_date": "2026-12-26"})  # +5
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("reschedule_po", "PO-2026-001",
                                    {"new_date": "2026-12-31"})  # 再+5
        self.assertIn("累计", str(cm.exception))
        self.assertIn("approval_by", str(cm.exception))
        po = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual(po["promise_date"], "2026-12-26")  # 未被绕过
        self.assertEqual(self.store.audit[-1]["outcome"], "rejected")

    def test_cumulative_exactly_at_limit_ok(self):
        self.store.apply_action("reschedule_po", "PO-2026-001",
                                {"new_date": "2026-12-25"})  # +4
        result = self.store.apply_action("reschedule_po", "PO-2026-001",
                                         {"new_date": "2026-12-28"})  # 累计7
        self.assertTrue(result["ok"])

    def test_approval_by_other_person_allows_and_audits(self):
        self.store.apply_action("reschedule_po", "PO-2026-001",
                                {"new_date": "2026-12-26"})
        with self.assertRaises(ActionRejected):  # 自批不算审批
            self.store.apply_action(
                "reschedule_po", "PO-2026-001",
                {"new_date": "2026-12-31", "approval_by": "demo-user"})
        result = self.store.apply_action(
            "reschedule_po", "PO-2026-001",
            {"new_date": "2026-12-31", "approval_by": "manager-wang"})
        self.assertTrue(result["ok"])
        self.assertIn("manager-wang", result["audit"]["message"])


class TestStateMachine(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_frozen_is_terminal(self):
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("escalate_po", "PO-2026-003", {})
        self.assertIn("非法状态转换", str(cm.exception))
        po = self.store.get_object("purchase_order", "PO-2026-003")
        self.assertEqual(po["status"], "frozen")

    def test_legal_transitions_still_work(self):
        self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.store.apply_action("reschedule_po", "PO-2026-001",
                                {"new_date": "2026-12-24"})
        result = self.store.apply_action("escalate_po", "PO-2026-001", {})
        self.assertEqual(result["object"]["status"], "escalated")
        # 已升级再催交：状态保持 escalated（同态允许），次数照增
        result = self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual(result["object"]["status"], "escalated")
        self.assertEqual(result["object"]["expedite_count"], 2)

    def test_unknown_status_rejected(self):
        po = self.store.objects["purchase_order"][0]
        po["status"] = "shipped"  # 状态机外的值
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertIn("不在状态机定义内", str(cm.exception))


class TestIdempotency(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_same_key_same_params_replays_without_reexecuting(self):
        params = {"idempotency_key": "req-1"}
        first = self.store.apply_action("expedite_po", "PO-2026-001",
                                        params)
        second = self.store.apply_action("expedite_po", "PO-2026-001",
                                         dict(params))
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(second["audit"]["seq"], first["audit"]["seq"])
        po = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual(po["expedite_count"], 1)  # 只执行一次
        self.assertEqual(len(self.store.edits), 1)
        self.assertEqual(len(self.store.audit), 1)

    def test_same_key_different_params_conflicts(self):
        self.store.apply_action("expedite_po", "PO-2026-001",
                                {"idempotency_key": "req-2"})
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("expedite_po", "PO-2026-002",
                                    {"idempotency_key": "req-2"})
        self.assertIn("幂等键冲突", str(cm.exception))
        po = self.store.get_object("purchase_order", "PO-2026-002")
        self.assertEqual(po["expedite_count"], 1)  # 种子值，未被执行

    def test_idempotency_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "ontology.db")
            store = Store(path)
            store.apply_action("expedite_po", "PO-2026-001",
                               {"idempotency_key": "req-3"})
            store.db.close()
            reopened = Store(path)
            replay = reopened.apply_action(
                "expedite_po", "PO-2026-001",
                {"idempotency_key": "req-3"})
            self.assertTrue(replay["idempotent_replay"])
            po = reopened.get_object("purchase_order", "PO-2026-001")
            self.assertEqual(po["expedite_count"], 1)
            reopened.db.close()


if __name__ == "__main__":
    unittest.main()

"""样例④货在哪/箱单追踪种子版：查货、时间线、外部事件决策队列。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import ActionRejected, Store  # noqa: E402


class TestCargoTracking(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.result = self.store.cargo_tracking()

    def test_seed_shipments_cover_sea_land_warehouse(self):
        modes = {s["cargo"]["shipment_no"]: s["cargo"]["transport_mode"]
                 for s in self.result["shipments"]}
        self.assertEqual(modes, {"BL-2026-001": "sea",
                                 "BL-2026-002": "land",
                                 "BL-2026-003": "warehouse"})

    def test_query_by_shipment_no_with_timeline_and_eta(self):
        result = self.store.cargo_tracking("BL-2026-001")
        self.assertEqual(len(result["shipments"]), 1)
        entry = result["shipments"][0]
        self.assertEqual(entry["cargo"]["eta"], "2027-01-06")
        self.assertTrue(entry["eta_warning"])
        states = {n["node"]: n["state"] for n in entry["timeline"]}
        self.assertEqual(states["booked"], "done")
        self.assertEqual(states["on_vessel"], "current")
        self.assertEqual(states["delivered"], "pending")
        self.assertEqual(entry["carrier"]["carrier_code"], "CAR-SEA")
        self.assertEqual(entry["destination"]["port_code"], "NLRTM")

    def test_external_events_trigger_decision_queue(self):
        queue = {q["shipment_no"]: q
                 for q in self.result["decision_queue"]}
        self.assertEqual(set(queue), {"BL-2026-001", "BL-2026-003"})
        self.assertEqual(queue["BL-2026-001"]["rule_id"],
                         "cargo_eta_warning")
        self.assertEqual(
            queue["BL-2026-001"]["external_events"][0]["event_type"],
            "port_congestion")
        self.assertEqual(
            queue["BL-2026-003"]["external_events"][0]["event_type"],
            "weather")

    def test_human_decision_writes_back_and_audits(self):
        result = self.store.apply_action(
            "cargo_decision", "BL-2026-001",
            {"decision": "customer_notified", "note": "ETA 延误已告知客户"},
            actor="planner-li")
        self.assertEqual(result["object"]["decision_status"],
                         "customer_notified")
        self.assertEqual(result["audit"]["actor"], "planner-li")
        queue = self.store.cargo_tracking()["decision_queue"]
        self.assertNotIn("BL-2026-001",
                         [q["shipment_no"] for q in queue])

    def test_cargo_state_machine_rejects_illegal_jump(self):
        # 决策动作不改 status；直接验证状态机守卫口径
        cargo = dict(self.store.get_object("cargo_shipment", "BL-2026-001"))
        jumped = {**cargo, "status": "delivered"}
        with self.assertRaises(ActionRejected):
            self.store._check_state_machine(
                self.store.object_type("cargo_shipment"),
                "cargo_shipment", cargo, jumped)


if __name__ == "__main__":
    unittest.main()

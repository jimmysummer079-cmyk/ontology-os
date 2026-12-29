"""样例④货在哪/箱单追踪种子版：查货、时间线、外部事件决策队列。"""

import re
import sys
import unittest
from datetime import date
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

    def test_current_location_timeline_and_eta_consistent(self):
        # 防地名漂移：逐件核查当前位置、时间线当前节点地名、ETA
        # 三者口径自洽（Miller 复验曾发现 BL-2026-001 当前位置为
        # 印度洋航段、时间线当前节点仍停在东海航段）。
        scenario = date.fromisoformat(self.store.scenario_date)
        self.assertEqual(len(self.result["shipments"]), 3)
        for entry in self.result["shipments"]:
            cargo = entry["cargo"]
            with self.subTest(shipment_no=cargo["shipment_no"]):
                current = [n for n in entry["timeline"]
                           if n["state"] == "current"]
                self.assertEqual(len(current), 1)
                self.assertEqual(current[0]["node"], cargo["status"])
                # current_location 可带「（AIS/GPS 模拟）」来源后缀，
                # 去后缀后须与时间线当前节点（最新轨迹事件）地名一致
                location = re.sub(r"（[^）]*）$", "",
                                  cargo["current_location"])
                self.assertEqual(current[0]["location"], location)
                self.assertLessEqual(
                    current[0]["occurred_at"][:10],
                    self.store.scenario_date)
                eta = date.fromisoformat(cargo["eta"])
                planned = date.fromisoformat(cargo["planned_arrival"])
                self.assertEqual(cargo["eta_delay_days"],
                                 (eta - planned).days)
                self.assertGreaterEqual(eta, scenario)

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

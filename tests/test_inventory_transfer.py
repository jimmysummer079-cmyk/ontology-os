"""样例③库存调拨多仓平衡（种子版）：缺口/富余、建议、规则拦截、
同事务回写两仓库存 + 调拨单状态 + 审计。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import ActionRejected, Store  # noqa: E402


class TestInventoryTransfer(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.balance = self.store.inventory_balance()

    def _material(self, code):
        return next(m for m in self.balance["materials"]
                    if m["material"]["material_code"] == code)

    def test_seed_gap_surplus_and_totals_exact(self):
        mat1 = self._material("MAT-001")
        rows = {r["warehouse"]: r for r in mat1["rows"]}
        self.assertEqual(
            (rows["WH-SZ"]["available_qty"], rows["WH-SZ"]["gap"],
             rows["WH-SZ"]["surplus"]), (40, 160, 0))
        self.assertEqual(
            (rows["WH-DG"]["available_qty"], rows["WH-DG"]["gap"],
             rows["WH-DG"]["surplus"]), (900, 0, 600))
        self.assertEqual(
            (rows["WH-SH"]["available_qty"], rows["WH-SH"]["gap"],
             rows["WH-SH"]["surplus"]), (260, 0, 60))
        # INV-001~003 与新增多仓不重复计数：每物料每仓一条
        self.assertEqual(len(mat1["rows"]), 3)
        self.assertEqual(mat1["total_available"], 1200)
        self.assertEqual(mat1["total_safety_stock"], 700)
        self.assertEqual(mat1["total_gap"], 160)
        self.assertEqual(mat1["total_surplus"], 660)
        self.assertTrue(rows["WH-SZ"]["shortage"])

    def test_suggestion_qty_is_min_gap_surplus(self):
        sug = [s for s in self.balance["suggestions"]
               if s["material_code"] == "MAT-001"]
        self.assertEqual(sug[0]["from_warehouse"], "WH-DG")
        self.assertEqual(sug[0]["to_warehouse"], "WH-SZ")
        self.assertEqual(sug[0]["suggested_qty"], 160)

    def test_kit_rate_uses_receiving_warehouse_not_seed_order(self):
        # PO-001 收货仓写死 WH-SZ：打乱库存种子顺序齐套率不变
        self.store.objects["inventory"] = list(
            reversed(self.store.objects["inventory"]))
        row = next(r for r in self.store.workbench()["delayed_orders"]
                   if r["po"]["po_no"] == "PO-2026-001")
        self.assertEqual(row["po"]["receiving_warehouse"], "WH-SZ")
        self.assertEqual(row["derived"]["kit_rate"], 0.24)

    def test_kit_rate_fallback_without_receiving_warehouse(self):
        # 老数据无 receiving_warehouse：回退主库存记录 INV-001，
        # 不报错，齐套率仍 0.24
        po = self.store.get_object("purchase_order", "PO-2026-001")
        del po["receiving_warehouse"]
        row = next(r for r in self.store.workbench()["delayed_orders"]
                   if r["po"]["po_no"] == "PO-2026-001")
        self.assertEqual(row["derived"]["kit_rate"], 0.24)

    def test_kit_rate_declared_warehouse_without_record(self):
        # 已声明收货仓但该仓无 MAT-001 记录（WH-XX）：尊重声明，
        # 只算已到货 200/1000=0.2，不回退深圳仓
        po = self.store.get_object("purchase_order", "PO-2026-001")
        po["receiving_warehouse"] = "WH-XX"
        row = next(r for r in self.store.workbench()["delayed_orders"]
                   if r["po"]["po_no"] == "PO-2026-001")
        self.assertEqual(row["derived"]["kit_rate"], 0.2)

    def test_suggestions_do_not_double_allocate_surplus(self):
        # 多缺口仓：深圳缺口160 + 上海改成缺口100，东莞富余只剩100，
        # 顺序分配后建议总量不得超过100，同一份富余不重复建议
        self.store.get_object("inventory", "INV-005")["available_qty"] = 100
        self.store.get_object("inventory", "INV-004")["available_qty"] = 400
        sug = [x for x in self.store.inventory_balance()["suggestions"]
               if x["material_code"] == "MAT-001"]
        self.assertEqual(sum(x["suggested_qty"] for x in sug), 100)
        self.assertEqual(len(sug), 1)
        self.assertEqual(sug[0]["to_warehouse"], "WH-SZ")  # 缺口大者优先
        self.assertEqual(sug[0]["suggested_qty"], 100)

    def test_execute_seed_draft_writes_back_both_warehouses_and_audits(self):
        result = self.store.apply_action(
            "execute_transfer", "TRF-2026-001",
            # 前端伪造现算值必须被服务端覆盖
            {"source_available": 99999, "dest_gap": 99999},
            actor="planner-li")
        self.assertEqual(result["object"]["status"], "completed")
        self.assertEqual(result["object"]["source_available"], 900)
        self.assertEqual(result["object"]["dest_gap"], 160)
        self.assertEqual(
            self.store.get_object("inventory", "INV-004")["available_qty"],
            740)
        self.assertEqual(
            self.store.get_object("inventory", "INV-001")["available_qty"],
            200)
        changes = result["audit"]["changes"]
        self.assertEqual(
            changes["source_inventory[INV-004].available_qty"],
            {"from": 900, "to": 740})
        self.assertEqual(
            changes["dest_inventory[INV-001].available_qty"],
            {"from": 40, "to": 200})
        self.assertEqual(changes["status"],
                         {"from": "draft", "to": "completed"})
        self.assertEqual(result["audit"]["actor"], "planner-li")
        # 执行后缺口清零
        mat1 = next(m for m in self.store.inventory_balance()["materials"]
                    if m["material"]["material_code"] == "MAT-001")
        self.assertEqual(mat1["total_gap"], 0)

    def test_completed_transfer_cannot_execute_twice(self):
        self.store.apply_action("execute_transfer", "TRF-2026-001", {})
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("execute_transfer", "TRF-2026-001", {})
        self.assertEqual(cm.exception.detail.get("rule_id"),
                         "transfer_draft_only")
        # 库存没有被重复扣加
        self.assertEqual(
            self.store.get_object("inventory", "INV-004")["available_qty"],
            740)

    def test_rule_blocks_qty_over_dest_gap(self):
        draft = self.store.create_transfer_draft(
            "MAT-001", "WH-DG", "WH-SZ", 161)["object"]
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action(
                "execute_transfer", draft["transfer_no"], {})
        self.assertEqual(cm.exception.detail.get("rule_id"),
                         "transfer_within_gap")
        self.assertEqual(
            self.store.get_object("inventory", "INV-001")["available_qty"],
            40)

    def test_rule_blocks_qty_over_source_available(self):
        # 上海仓可用 260、深圳缺口 160：先把缺口放大场景换成
        # MAT-003 深圳缺口 420，东莞可用 1500 足够；改用上海调 MAT-001
        # 超可用但不超缺口无法构造，改走规则顺序：qty=300 同时超两者，
        # source 规则在 gap 之前先拦截
        draft = self.store.create_transfer_draft(
            "MAT-001", "WH-SH", "WH-SZ", 300)["object"]
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action(
                "execute_transfer", draft["transfer_no"], {})
        self.assertEqual(cm.exception.detail.get("rule_id"),
                         "transfer_source_sufficient")

    def test_create_draft_validates_qty_warehouse_and_records(self):
        for qty in (0, -1, 1.5, True, "160"):
            with self.assertRaises(ActionRejected):
                self.store.create_transfer_draft(
                    "MAT-001", "WH-DG", "WH-SZ", qty)
        with self.assertRaises(ActionRejected):  # 同仓
            self.store.create_transfer_draft(
                "MAT-001", "WH-SZ", "WH-SZ", 10)
        with self.assertRaises(ActionRejected):  # 仓库不存在
            self.store.create_transfer_draft(
                "MAT-001", "WH-XX", "WH-SZ", 10)
        with self.assertRaises(ActionRejected):  # 无库存记录不静默新建
            self.store.create_transfer_draft(
                "MAT-002", "WH-SH", "WH-DG", 10)

    def test_cancel_draft_keeps_inventory(self):
        result = self.store.apply_action(
            "cancel_transfer", "TRF-2026-001", {})
        self.assertEqual(result["object"]["status"], "cancelled")
        self.assertEqual(
            self.store.get_object("inventory", "INV-004")["available_qty"],
            900)
        with self.assertRaises(ActionRejected):
            self.store.apply_action(
                "execute_transfer", "TRF-2026-001", {})

    def test_idempotent_create_and_execute_no_double_deduction(self):
        first = self.store.create_transfer_draft(
            "MAT-001", "WH-DG", "WH-SZ", 100,
            idempotency_key="click-1")["object"]
        replay = self.store.create_transfer_draft(
            "MAT-001", "WH-DG", "WH-SZ", 100,
            idempotency_key="click-1")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["object"]["transfer_no"],
                         first["transfer_no"])
        with self.assertRaises(ActionRejected):  # 同键异参
            self.store.create_transfer_draft(
                "MAT-001", "WH-DG", "WH-SZ", 50,
                idempotency_key="click-1")
        self.store.apply_action(
            "execute_transfer", first["transfer_no"],
            {"idempotency_key": "click-1"})
        again = self.store.apply_action(
            "execute_transfer", first["transfer_no"],
            {"idempotency_key": "click-1"})
        self.assertTrue(again.get("idempotent_replay"))
        self.assertEqual(
            self.store.get_object("inventory", "INV-004")["available_qty"],
            800)  # 只扣一次

    def test_transfer_state_machine_rejects_illegal_jump(self):
        order = dict(self.store.get_object("transfer_order",
                                           "TRF-2026-001"))
        jumped = {**order, "status": "draft"}
        completed = {**order, "status": "completed"}
        with self.assertRaises(ActionRejected):
            self.store._check_state_machine(
                self.store.object_type("transfer_order"),
                "transfer_order", completed, jumped)


if __name__ == "__main__":
    unittest.main()

"""对象集测试（阶段 1）：dynamic/static 定义、保存复用、批量处置。

设计见 docs/object-sets.md。种子采购订单：
PO-2026-001 delay 5 open / PO-2026-002 delay 2 open /
PO-2026-003 delay 9 frozen / PO-2026-004 delay 0 open。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import object_sets  # noqa: E402
from ontology_os.server import required_permission  # noqa: E402
from ontology_os.store import (ActionRejected, NotFoundError, Store,  # noqa: E402
                               ValidationError)

DELAYED = {
    "id": "delayed_po",
    "display_name": "延期采购订单",
    "object_type": "purchase_order",
    "kind": "dynamic",
    "filter": {"all": [
        {"property": "delay_days", "op": "gt", "value": 0},
    ]},
}
DELAYED_OPEN = {
    "id": "delayed_open_po",
    "object_type": "purchase_order",
    "filter": {"all": [
        {"property": "delay_days", "op": "gt", "value": 0},
        {"property": "status", "op": "ne", "value": "frozen"},
    ]},
}


class TestDynamicEvaluation(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_type_plus_filter(self):
        result = self.store.preview_object_set(DELAYED)
        self.assertEqual(result["object_ids"],
                         ["PO-2026-001", "PO-2026-002", "PO-2026-003"])
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["missing_ids"], [])

    def test_nested_any_not_and_ops(self):
        definition = {
            "id": "urgent_po", "object_type": "purchase_order",
            "filter": {"any": [
                {"property": "delay_days", "op": "gte", "value": 5},
                {"all": [
                    {"property": "supplier_code", "op": "in",
                     "value": ["SUP-002"]},
                    {"not": {"property": "status", "op": "eq",
                             "value": "frozen"}},
                ]},
            ]},
        }
        result = self.store.preview_object_set(definition)
        self.assertEqual(result["object_ids"],
                         ["PO-2026-001", "PO-2026-002",
                          "PO-2026-003", "PO-2026-004"])

    def test_between_contains_exists(self):
        definition = {
            "id": "mid_delay", "object_type": "purchase_order",
            "filter": [
                {"property": "delay_days", "op": "between", "value": [1, 5]},
                {"property": "po_no", "op": "contains", "value": "po-2026"},
                {"property": "promise_date", "op": "exists"},
            ],
        }
        result = self.store.preview_object_set(definition)
        self.assertEqual(result["object_ids"],
                         ["PO-2026-001", "PO-2026-002"])

    def test_empty_filter_is_whole_type_and_limit_truncates_detail(self):
        result = self.store.preview_object_set(
            {"id": "all_po", "object_type": "purchase_order"}, limit=2)
        self.assertEqual(result["count"], 4)
        self.assertEqual(len(result["object_ids"]), 4)
        self.assertEqual(len(result["objects"]), 2)
        self.assertTrue(result["truncated"])

    def test_dynamic_membership_follows_data(self):
        self.store.create_object_set(DELAYED_OPEN)
        before = self.store.evaluate_object_set("delayed_open_po")
        self.assertEqual(before["object_ids"],
                         ["PO-2026-001", "PO-2026-002"])
        # 改期把 PO-2026-001 延期清零后，同一定义不再命中它（持续命中语义）
        self.store.apply_action("reschedule_po", "PO-2026-001",
                                {"new_date": "2026-12-26"}, "tester")
        after = self.store.evaluate_object_set("delayed_open_po")
        self.assertEqual(after["object_ids"], ["PO-2026-002"])


class TestStaticAndValidation(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_static_order_dedupe_and_missing(self):
        result = self.store.preview_object_set({
            "id": "watch_list", "object_type": "purchase_order",
            "kind": "static",
            "object_ids": ["PO-2026-003", "PO-2026-001",
                           "PO-2026-003", "PO-GONE"],
        })
        self.assertEqual(result["object_ids"],
                         ["PO-2026-003", "PO-2026-001"])
        self.assertEqual(result["missing_ids"], ["PO-GONE"])

    def test_invalid_definitions_rejected_with_errors(self):
        bad = [
            {"id": "Bad Id", "object_type": "purchase_order"},
            {"id": "x", "object_type": "nope_type"},
            {"id": "x", "object_type": "purchase_order",
             "filter": {"all": [{"property": "nope", "op": "eq",
                                 "value": 1}]}},
            {"id": "x", "object_type": "purchase_order",
             "filter": {"all": [{"property": "delay_days", "op": "like",
                                 "value": 1}]}},
            {"id": "x", "object_type": "purchase_order",
             "filter": {"all": [{"property": "status", "op": "in",
                                 "value": "open"}]}},
            {"id": "x", "object_type": "purchase_order",
             "kind": "static", "object_ids": []},
        ]
        for definition in bad:
            with self.assertRaises(ValidationError, msg=str(definition)):
                self.store.preview_object_set(definition)

    def test_pure_module_raises_object_set_error(self):
        with self.assertRaises(object_sets.ObjectSetError):
            object_sets.normalize_definition(
                self.store.ontology,
                {"id": "x", "object_type": "purchase_order",
                 "filter": {"all": [], "any": []}})


class TestSaveAndReuse(unittest.TestCase):
    def test_crud_and_duplicate(self):
        store = Store()
        created = store.create_object_set(DELAYED, actor="tester")
        self.assertEqual(created["object_set"]["created_by"], "tester")
        self.assertEqual(created["evaluation"]["count"], 3)
        with self.assertRaises(ValidationError):
            store.create_object_set(DELAYED)
        updated = store.update_object_set("delayed_po", DELAYED_OPEN)
        self.assertEqual(updated["evaluation"]["count"], 2)
        self.assertEqual([s["id"] for s in store.list_object_sets()],
                         ["delayed_po"])
        self.assertEqual(store.delete_object_set("delayed_po"),
                         {"ok": True, "deleted": "delayed_po"})
        with self.assertRaises(NotFoundError):
            store.evaluate_object_set("delayed_po")
        with self.assertRaises(NotFoundError):
            store.delete_object_set("delayed_po")

    def test_persistence_across_reopen_and_reset_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "ontology.db")
            store = Store(db_path)
            store.create_object_set(DELAYED)
            store.close()
            reopened = Store(db_path)
            self.assertEqual(
                reopened.evaluate_object_set("delayed_po")["count"], 3)
            reopened.reset()
            self.assertEqual(reopened.list_object_sets(), [])
            reopened.close()


class TestBatchAction(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.create_object_set(DELAYED)

    def test_preview_checks_rules_without_writing(self):
        audit_before = len(self.store.audit)
        preview = self.store.preview_batch_action(
            "delayed_po", "expedite_po")
        rows = {r["target_id"]: r for r in preview["targets"]}
        self.assertTrue(rows["PO-2026-001"]["eligible"])
        self.assertTrue(rows["PO-2026-002"]["eligible"])
        # 冻结单被 expedite_not_frozen 规则拒绝，预检就报出来
        self.assertFalse(rows["PO-2026-003"]["eligible"])
        self.assertEqual(rows["PO-2026-003"]["rule_id"],
                         "expedite_not_frozen")
        self.assertEqual(preview["eligible"], 2)
        self.assertEqual(len(self.store.audit), audit_before)
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")
            ["expedite_count"], 0)

    def test_preview_reports_state_machine_rejection(self):
        # 批量升级：escalate_po 无 submission_criteria，冻结单只能靠
        # 状态机拦——预检必须提前报出，不能执行了才知道（2 成功 1 拒绝）
        audit_before = len(self.store.audit)
        preview = self.store.preview_batch_action(
            "delayed_po", "escalate_po")
        rows = {r["target_id"]: r for r in preview["targets"]}
        self.assertEqual(preview["eligible"], 2)
        self.assertTrue(rows["PO-2026-001"]["eligible"])
        self.assertTrue(rows["PO-2026-002"]["eligible"])
        self.assertFalse(rows["PO-2026-003"]["eligible"])
        self.assertIn("非法状态转换：frozen → escalated",
                      rows["PO-2026-003"]["reason"])
        # 预检不改数据、不写审计
        self.assertEqual(len(self.store.audit), audit_before)
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")
            ["status"], "open")
        # 执行口径与预检一致：eligible 对应 applied，
        # 被拒原因与预检 reason 逐字相同
        result = self.store.apply_batch_action(
            "delayed_po", "escalate_po", actor="tester")
        self.assertEqual((result["applied"], result["rejected"]), (2, 1))
        for outcome in result["results"]:
            row = rows[outcome["target_id"]]
            self.assertEqual(row["eligible"],
                             outcome["outcome"] == "applied")
            if not row["eligible"]:
                self.assertEqual(row["reason"], outcome["message"])

    def test_preview_reports_cumulative_limit_rejection(self):
        # 累计上限同属执行守卫链：先改期 7 天落库，再预检 +1 天，
        # 单次规则放行但累计 8 天超限，预检须提前报；带异于操作者
        # 的审批人则预检放行，与执行口径一致
        self.store.create_object_set({
            "id": "one_po", "object_type": "purchase_order",
            "kind": "static", "object_ids": ["PO-2026-001"]})
        applied = self.store.apply_batch_action(
            "one_po", "reschedule_po", {"new_date": "2026-12-28"},
            actor="tester")
        self.assertEqual(applied["applied"], 1)
        preview = self.store.preview_batch_action(
            "one_po", "reschedule_po", {"new_date": "2026-12-29"},
            actor="tester")
        self.assertEqual(preview["eligible"], 0)
        self.assertIn("改期累计已达 8 天", preview["targets"][0]["reason"])
        approved = self.store.preview_batch_action(
            "one_po", "reschedule_po",
            {"new_date": "2026-12-29", "approval_by": "manager"},
            actor="tester")
        self.assertEqual(approved["eligible"], 1)
        self_approved = self.store.preview_batch_action(
            "one_po", "reschedule_po",
            {"new_date": "2026-12-29", "approval_by": "tester"},
            actor="tester")
        self.assertEqual(self_approved["eligible"], 0)

    def test_apply_partial_success_is_explicit(self):
        result = self.store.apply_batch_action(
            "delayed_po", "expedite_po", actor="tester")
        self.assertEqual((result["applied"], result["rejected"]), (2, 1))
        outcomes = {r["target_id"]: r["outcome"] for r in result["results"]}
        self.assertEqual(outcomes["PO-2026-003"], "rejected")
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")
            ["expedite_count"], 1)
        # 每条都留审计（applied x2 + rejected x1）
        self.assertEqual(len(self.store.audit), 3)

    def test_dry_run_and_type_mismatch(self):
        result = self.store.apply_batch_action(
            "delayed_po", "expedite_po", dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertEqual(len(self.store.audit), 0)
        self.store.create_object_set(
            {"id": "all_suppliers", "object_type": "supplier"})
        with self.assertRaises(ActionRejected):
            self.store.apply_batch_action("all_suppliers", "expedite_po")
        with self.assertRaises(ActionRejected):
            self.store.preview_batch_action("delayed_po", "nope_action")

    def test_batch_idempotency_key_derives_per_target(self):
        params = {"idempotency_key": "batch-1"}
        first = self.store.apply_batch_action(
            "delayed_po", "expedite_po", params, actor="tester")
        second = self.store.apply_batch_action(
            "delayed_po", "expedite_po", params, actor="tester")
        self.assertEqual(first["applied"], second["applied"])
        # 重放不重复执行：催交次数只 +1
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")
            ["expedite_count"], 1)


class TestHttpPermissionsAndCli(unittest.TestCase):
    def test_route_permissions(self):
        self.assertEqual(required_permission("GET", "/api/object-sets"),
                         "read")
        self.assertEqual(
            required_permission("POST", "/api/object-sets/preview"), "read")
        self.assertEqual(
            required_permission("POST", "/api/object-sets/x/evaluate"),
            "read")
        self.assertEqual(required_permission("POST", "/api/object-sets"),
                         "config")
        self.assertEqual(required_permission("PUT", "/api/object-sets/x"),
                         "config")
        self.assertEqual(required_permission("DELETE", "/api/object-sets/x"),
                         "config")
        self.assertEqual(
            required_permission("POST", "/api/object-sets/x/batch-action"),
            "action")

    def test_cli_preview_runnable_entry(self):
        repo = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [sys.executable, "-m", "ontology_os", "object-set",
             "--db", ":memory:", "--definition", json.dumps(DELAYED)],
            cwd=repo, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["count"], 3)
        self.assertIn("PO-2026-001", result["object_ids"])


if __name__ == "__main__":
    unittest.main()

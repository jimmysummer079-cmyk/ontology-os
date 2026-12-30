"""函数运行时沙箱 P1 测试（方案 §9 清单）。"""

import os
import threading
import unittest
from pathlib import Path
from unittest import mock

from ontology_os import function_runtime as fr
from ontology_os.store import ActionRejected, Store, ValidationError

ESCALATE_SOURCE = (
    "def main(ctx):\n"
    "    return {'edits': [{'object_type': 'purchase_order',\n"
    "                       'object_id': ctx['target']['po_no'],\n"
    "                       'property': 'status', 'value': 'escalated'}],\n"
    "            'message': '函数升级'}\n")


def make_function(source=ESCALATE_SOURCE, **overrides):
    item = {
        "id": "fn_escalate",
        "display_name": "函数升级",
        "target_type": "purchase_order",
        "source": source,
        "inputs": [],
        "edit_targets": [{"object_type": "purchase_order",
                          "properties": ["status", "expedite_count"]}],
        "limits": {},
    }
    item.update(overrides)
    return item


def run_source(source, limits=None, ctx=None):
    return fr.run_function(
        {"id": "f", "source": source, "entrypoint": "main",
         "limits": limits or {}}, ctx or {}, actor="tester")


class SandboxRuntimeTest(unittest.TestCase):
    def test_legal_function_and_fresh_process_no_state(self):
        source = ("counter = [0]\n"
                  "def main(ctx):\n"
                  "    counter[0] += 1\n"
                  "    import math\n"
                  "    return {'value': counter[0] + math.floor(1.5)}\n")
        self.assertEqual(run_source(source)[0]["value"], 2)
        self.assertEqual(run_source(source)[0]["value"], 2)

    def test_timeout_kills_function(self):
        source = ("def main(ctx):\n    x = 0\n"
                  "    while x >= 0:\n        x += 1\n"
                  "    return {'value': x}\n")
        with self.assertRaises(fr.FunctionError) as caught:
            run_source(source, {"timeout_seconds": 1})
        self.assertEqual(caught.exception.kind, "timeout")

    def test_memory_limit(self):
        source = ("def main(ctx):\n"
                  "    x = bytearray(400 * 1024 * 1024)\n"
                  "    return {'value': len(x)}\n")
        with self.assertRaises(fr.FunctionError):
            run_source(source)

    def test_output_flood_capped(self):
        source = "def main(ctx):\n    return {'value': 'x' * 2000000}\n"
        with self.assertRaises(fr.FunctionError) as caught:
            run_source(source)
        self.assertEqual(caught.exception.kind, "output_too_large")

    def test_file_network_subprocess_and_env_blocked(self):
        cases = [
            "def main(ctx):\n    return {'value': open('/etc/passwd').read()}\n",
            "import socket\ndef main(ctx):\n    return {'value': 1}\n",
            "import subprocess\ndef main(ctx):\n    return {'value': 1}\n",
            "import os\ndef main(ctx):\n    return {'value': os.environ}\n",
            "def main(ctx):\n    return {'value': ().__class__}\n",
        ]
        for source in cases:
            with self.subTest(source=source.splitlines()[0]):
                with self.assertRaises(fr.FunctionError):
                    run_source(source)

    def test_limits_only_shrink(self):
        # 无服务端配置：声明再大也只能落到默认值，config 调不到天花板
        limits = fr.normalize_limits({"timeout_seconds": 99,
                                      "memory_mb": 9999})
        self.assertEqual(limits, {"timeout_seconds": 2, "memory_mb": 256})
        # 声明调小生效
        self.assertEqual(
            fr.normalize_limits({"timeout_seconds": 1, "memory_mb": 128}),
            {"timeout_seconds": 1, "memory_mb": 128})
        # 服务端环境变量才能抬高 cap（天花板 10/512），也能收紧
        with mock.patch.dict(os.environ, {
                "ONTOLOGY_OS_FUNCTION_TIMEOUT_SECONDS_MAX": "5",
                "ONTOLOGY_OS_FUNCTION_MEMORY_MB_MAX": "9999"}):
            self.assertEqual(
                fr.normalize_limits({"timeout_seconds": 99,
                                     "memory_mb": 9999}),
                {"timeout_seconds": 5, "memory_mb": 512})
        with mock.patch.dict(os.environ, {
                "ONTOLOGY_OS_FUNCTION_TIMEOUT_SECONDS_MAX": "1"}):
            self.assertEqual(
                fr.normalize_limits({"timeout_seconds": 2}),
                {"timeout_seconds": 1, "memory_mb": 256})
        with self.assertRaises(fr.FunctionError):
            fr.normalize_limits({"timeout_seconds": -1})

    def test_concurrency_cap_queue_timeout(self):
        semaphore = fr._get_semaphore()
        acquired = []
        try:
            while semaphore.acquire(blocking=False):
                acquired.append(True)
            with mock.patch.object(fr, "_QUEUE_TIMEOUT_SECONDS", 0.2):
                with self.assertRaises(fr.FunctionError) as caught:
                    run_source("def main(ctx):\n    return {'value': 1}\n")
            self.assertEqual(caught.exception.kind, "concurrency")
        finally:
            for _ in acquired:
                semaphore.release()

    def test_sandbox_strength_reported(self):
        strength = fr.sandbox_strength()
        self.assertEqual(strength["runtime"], "python-subprocess")
        self.assertTrue(strength["audit_hook"])


class FunctionStoreTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def publish_function_action(self, source=ESCALATE_SOURCE,
                                action_id="escalate_po", **fn_overrides):
        self.store.add_draft_function(make_function(source, **fn_overrides))
        self.store.update_draft_action_type(
            action_id, {"function_ref": "fn_escalate", "edit_ops": None})
        # edit_ops 改为 function_ref 属写入集合变更，显式确认破坏性变更
        return self.store.publish("函数版", actor="alice",
                                  function_diff_ack=True,
                                  acknowledge_breaking=True)

    def test_publish_requires_diff_ack_and_shows_hash(self):
        self.store.add_draft_function(make_function())
        diff = self.store.draft_diff()
        self.assertEqual(len(diff["function_changes"]), 1)
        change = diff["function_changes"][0]
        self.assertEqual(change["change"], "added")
        self.assertEqual(change["source_sha256_after"],
                         fr.source_hash(ESCALATE_SOURCE))
        self.assertTrue(change["source_diff"])
        with self.assertRaises(ValidationError):
            self.store.publish("未确认", actor="alice")
        self.store.publish("已确认", actor="alice", function_diff_ack=True)

    def test_dual_confirm_switch_default_off_and_on(self):
        self.store.add_draft_function(make_function())
        with mock.patch.dict(
                os.environ,
                {"ONTOLOGY_OS_FUNCTION_PUBLISH_CONFIRM": "1"}):
            with self.assertRaises(ValidationError):
                self.store.publish("x", actor="alice",
                                   function_diff_ack=True)
            with self.assertRaises(ValidationError):
                self.store.publish("x", actor="alice",
                                   function_diff_ack=True,
                                   function_confirm_by="alice")
            self.store.publish("x", actor="alice", function_diff_ack=True,
                               function_confirm_by="bob")

    def test_function_action_commits_and_audits_hash(self):
        self.publish_function_action()
        result = self.store.apply_action("escalate_po", "PO-2026-001",
                                         {}, "alice")
        self.assertEqual(result["object"]["status"], "escalated")
        self.assertEqual(result["function"]["function_id"], "fn_escalate")
        self.assertIn(fr.source_hash(ESCALATE_SOURCE)[:12],
                      result["audit"]["message"])

    def test_propose_and_try_do_not_write(self):
        self.publish_function_action()
        audit_before = len(self.store.audit)
        proposal = self.store.propose_action("escalate_po", "PO-2026-001",
                                             {}, "alice")
        self.assertTrue(proposal["dry_run"])
        self.assertEqual(proposal["edits"][0]["to"], "escalated")
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")
            ["status"], "open")
        self.assertEqual(len(self.store.audit), audit_before)
        tried = self.store.try_function(
            make_function(), "purchase_order", "PO-2026-001", {}, "alice")
        self.assertTrue(tried["dry_run"])

    def test_whitelist_violation_rejects_whole_batch(self):
        source = (
            "def main(ctx):\n"
            "    return {'edits': [\n"
            "        {'object_type': 'purchase_order',\n"
            "         'object_id': ctx['target']['po_no'],\n"
            "         'property': 'status', 'value': 'escalated'},\n"
            "        {'object_type': 'purchase_order',\n"
            "         'object_id': ctx['target']['po_no'],\n"
            "         'property': 'qty', 'value': 1}]}\n")
        self.publish_function_action(source)
        with self.assertRaises(ActionRejected):
            self.store.apply_action("escalate_po", "PO-2026-001", {},
                                    "alice")
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")
            ["status"], "open")

    def test_type_and_enum_validation(self):
        for value in ("'not-a-status'", "'text'"):
            store = Store()
            source = (
                "def main(ctx):\n"
                "    return {'edits': [{'object_type': 'purchase_order',\n"
                "        'object_id': ctx['target']['po_no'],\n"
                f"        'property': 'status', 'value': {value}}}]}}"
                "\n")
            store.add_draft_function(make_function(source))
            store.update_draft_action_type(
                "escalate_po",
                {"function_ref": "fn_escalate", "edit_ops": None})
            store.publish("x", actor="alice", function_diff_ack=True,
                          acknowledge_breaking=True)
            with self.assertRaises(ActionRejected):
                store.apply_action("escalate_po", "PO-2026-001", {}, "alice")

    def test_state_machine_still_enforced(self):
        self.publish_function_action()
        frozen = next(o for o in self.store.objects["purchase_order"]
                      if o["status"] == "frozen")
        with self.assertRaises(ActionRejected) as caught:
            self.store.apply_action("escalate_po", frozen["po_no"], {},
                                    "alice")
        self.assertIn("非法状态转换", str(caught.exception))

    def test_submission_criteria_runs_before_function(self):
        self.publish_function_action(action_id="expedite_po")
        frozen = next(o for o in self.store.objects["purchase_order"]
                      if o["status"] == "frozen")
        with self.assertRaises(ActionRejected) as caught:
            self.store.apply_action("expedite_po", frozen["po_no"], {},
                                    "alice")
        self.assertEqual(caught.exception.detail.get("rule_id"),
                         "expedite_not_frozen")

    def test_edit_count_cap(self):
        source = (
            "def main(ctx):\n"
            "    return {'edits': [{'object_type': 'purchase_order',\n"
            "        'object_id': ctx['target']['po_no'],\n"
            "        'property': 'expedite_count', 'value': i}\n"
            "        for i in range(101)]}\n")
        self.publish_function_action(source)
        with self.assertRaises(ActionRejected) as caught:
            self.store.apply_action("escalate_po", "PO-2026-001", {},
                                    "alice")
        self.assertIn("上限", str(caught.exception))

    def test_cross_object_linked_edit_commits(self):
        inventory = self.store.objects["inventory"][0]
        source = (
            "def main(ctx):\n"
            "    return {'edits': [\n"
            "        {'object_type': 'purchase_order',\n"
            "         'object_id': ctx['target']['po_no'],\n"
            "         'property': 'status', 'value': 'escalated'},\n"
            "        {'object_type': 'inventory',\n"
            f"         'object_id': {inventory['inventory_id']!r},\n"
            "         'property': 'available_qty', 'value': 7}]}\n")
        self.publish_function_action(
            source,
            edit_targets=[
                {"object_type": "purchase_order",
                 "properties": ["status"]},
                {"object_type": "inventory",
                 "properties": ["available_qty"]}])
        self.store.apply_action("escalate_po", "PO-2026-001", {}, "alice")
        updated = self.store.get_object("inventory",
                                        inventory["inventory_id"])
        self.assertEqual(updated["available_qty"], 7)

    def test_validation_xor_and_bad_source_block_publish(self):
        self.store.add_draft_function(make_function(
            "import os\ndef main(ctx):\n    return {'edits': []}\n"))
        errors = self.store.validate_draft()
        self.assertTrue(any("禁止导入" in e for e in errors))
        store = Store()
        store.add_draft_function(make_function())
        store.update_draft_action_type(
            "escalate_po", {"function_ref": "fn_escalate"})
        errors = store.validate_draft()
        self.assertTrue(any("二选一" in e for e in errors))

    def test_rollback_disables_function(self):
        published = self.publish_function_action()
        self.store.rollback(1)
        self.assertIsNone(self.store.function_definition("fn_escalate"))
        result = self.store.apply_action("escalate_po", "PO-2026-001",
                                         {}, "alice")
        self.assertNotIn("function", result)
        self.assertEqual(published["published_version_id"], 2)

    def test_dockerfile_non_root(self):
        dockerfile = (Path(__file__).resolve().parent.parent
                      / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER ontology", dockerfile)


if __name__ == "__main__":
    unittest.main()

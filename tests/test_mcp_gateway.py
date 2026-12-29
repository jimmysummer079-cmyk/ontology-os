"""MCP 出口越权测试（代码化）：未授权访问、跨角色调用、绕过提交条件。

每条用例对应 docs/mcp-gateway.md §8 清单编号，断言预期与实际一致：
越权被拒（GatewayDenied）且记 denied 审计；业务拒绝（GatewayRejected）
记 rejected 审计；提议不改数据。
"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.mcp_gateway import (  # noqa: E402
    GatewayDenied, GatewayRejected, McpGateway, Token)
from ontology_os.store import Store  # noqa: E402

ALL_TYPES = {t: {"read": True, "properties": "*"} for t in
             ["purchase_order", "supplier", "material", "inventory",
              "receipt", "customer_order"]}


def make_gateway():
    store = Store()
    tokens = {
        "viewer-token": Token(subject="user:viewer", object_types=ALL_TYPES,
                              rules=("*",)),
        "operator-token": Token(
            subject="user:operator",
            tools=("describe_ontology", "query_objects", "get_object",
                   "list_rules", "try_rule", "call_function", "propose_action"),
            object_types=ALL_TYPES,
            actions={"reschedule_po": "propose", "expedite_po": "propose",
                     "escalate_po": "propose"}, rules=("*",), role="operator"),
        "approver-token": Token(subject="user:approver", object_types=ALL_TYPES,
                                rules=("*",), role="approver"),
        "scoped-token": Token(
            subject="user:scoped",
            object_types={
                "purchase_order": {"read": True, "properties": "*",
                                   "row_filter": {"supplier_code": ["SUP-001"]}},
                "supplier": {"read": True,
                             "properties": ["supplier_code", "name", "tier"]},
            }),
        "expired-token": Token(subject="user:expired", object_types=ALL_TYPES,
                               expires_at=time.time() - 1),
    }
    return store, McpGateway(store, tokens)


class TestUnauthorized(unittest.TestCase):
    def setUp(self):
        self.store, self.gw = make_gateway()

    def test_a1_no_token_query_denied_and_audited(self):
        with self.assertRaises(GatewayDenied):
            self.gw.call(None, "query_objects", {"object_type": "purchase_order"})
        with self.assertRaises(GatewayDenied):
            self.gw.call("wrong-token", "query_objects",
                         {"object_type": "purchase_order"})
        self.assertEqual([a["outcome"] for a in self.gw.audit],
                         ["denied", "denied"])

    def test_a5_expired_token_denied(self):
        with self.assertRaises(GatewayDenied):
            self.gw.call("expired-token", "query_objects",
                         {"object_type": "purchase_order"})
        self.assertEqual(self.gw.audit[-1]["outcome"], "denied")

    def test_a6_tool_not_in_scope_denied_and_hidden(self):
        self.assertNotIn("action_reschedule_po", self.gw.list_tools("viewer-token"))
        with self.assertRaises(GatewayDenied):
            self.gw.call("viewer-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001",
                          "params": {"new_date": "2026-12-26"}})


class TestCrossRoleAndScope(unittest.TestCase):
    def setUp(self):
        self.store, self.gw = make_gateway()

    def test_b1_viewer_cannot_propose(self):
        before = self.store.get_object("purchase_order", "PO-2026-001")["promise_date"]
        with self.assertRaises(GatewayDenied):
            self.gw.call("viewer-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001",
                          "params": {"new_date": "2026-12-26"}})
        self.assertEqual(
            self.store.get_object("purchase_order", "PO-2026-001")["promise_date"],
            before)
        self.assertEqual(self.gw.audit[-1]["outcome"], "denied")

    def test_b3_row_filter_hides_out_of_scope(self):
        result = self.gw.call("scoped-token", "query_objects",
                              {"object_type": "purchase_order"})
        self.assertTrue(all(o["supplier_code"] == "SUP-001"
                            for o in result["objects"]))
        self.assertEqual(result["total"], len(result["objects"]))
        # 范围外对象按不存在处理，不泄露存在性
        outsider = next(o for o in self.store.objects["purchase_order"]
                        if o["supplier_code"] != "SUP-001")
        with self.assertRaises(GatewayRejected):
            self.gw.call("scoped-token", "get_object",
                         {"object_type": "purchase_order", "id": outsider["po_no"]})

    def test_b4_column_filter_drops_contact(self):
        result = self.gw.call("scoped-token", "query_objects",
                              {"object_type": "supplier"})
        for obj in result["objects"]:
            self.assertNotIn("contact", obj)
        with self.assertRaises(GatewayDenied):
            self.gw.call("scoped-token", "query_objects",
                         {"object_type": "supplier",
                          "filters": {"contact": "someone"}})

    def test_b6_describe_ontology_has_no_backing(self):
        result = self.gw.call("viewer-token", "describe_ontology", {})
        text = str(result)
        self.assertNotIn("backing", text)
        self.assertNotIn("erp_po_header", text)
        self.assertNotIn("table_joins", text)

    def test_read_tools_work_for_viewer(self):
        result = self.gw.call("viewer-token", "query_objects",
                              {"object_type": "purchase_order", "limit": 2})
        self.assertEqual(len(result["objects"]), 2)
        tried = self.gw.call("viewer-token", "try_rule",
                             {"rule_id": "reschedule_within_7d",
                              "context": {"order": {"reschedule_days": 5,
                                                    "status": "open"}}})
        self.assertTrue(tried["result"])


class TestSubmissionBypass(unittest.TestCase):
    def setUp(self):
        self.store, self.gw = make_gateway()

    def test_c1_reschedule_over_7_days_proposal_rejected(self):
        with self.assertRaises(GatewayRejected) as cm:
            self.gw.call("operator-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001", "idempotency_key": "t-c1",
                          "params": {"new_date": "2026-12-31"}})  # +10 天
        self.assertIn("不得超过 7 天", str(cm.exception))
        self.assertEqual(self.gw.audit[-1]["outcome"], "rejected")
        self.assertEqual(self.gw.audit[-1]["rule_ref"], "reschedule_within_7d")
        self.assertEqual(self.gw.proposals, {})

    def test_c2_frozen_order_proposals_rejected(self):
        with self.assertRaises(GatewayRejected):
            self.gw.call("operator-token", "action_reschedule_po",
                         {"target_id": "PO-2026-003", "idempotency_key": "t-c2a",
                          "params": {"new_date": "2026-12-20"}})
        with self.assertRaises(GatewayRejected):
            self.gw.call("operator-token", "action_expedite_po",
                         {"target_id": "PO-2026-003", "idempotency_key": "t-c2b",
                          "params": {}})

    def test_legal_proposal_does_not_mutate_data(self):
        po_before = dict(self.store.get_object("purchase_order", "PO-2026-001"))
        audit_before = len(self.store.audit)
        result = self.gw.call("operator-token", "action_reschedule_po",
                              {"target_id": "PO-2026-001", "idempotency_key": "t-legal",
                               "params": {"new_date": "2026-12-26"}})  # +5 天
        self.assertEqual(result["status"], "proposed")
        self.assertIn(result["proposal_id"], self.gw.proposals)
        self.assertEqual(self.store.get_object("purchase_order", "PO-2026-001"),
                         po_before)
        self.assertEqual(len(self.store.audit), audit_before)  # 业务审计未被写

    def test_c4_unknown_param_rejected(self):
        with self.assertRaises(GatewayRejected):
            self.gw.call("operator-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001", "idempotency_key": "t-c4",
                          "params": {"new_date": "2026-12-26",
                                     "status": "rescheduled"}})

    def test_idempotency_same_key_same_params_replays(self):
        args = {"target_id": "PO-2026-001",
                "params": {"new_date": "2026-12-26"},
                "idempotency_key": "k-1"}
        first = self.gw.call("operator-token", "action_reschedule_po", args)
        second = self.gw.call("operator-token", "action_reschedule_po", args)
        self.assertEqual(first["proposal_id"], second["proposal_id"])
        self.assertEqual(len(self.gw.proposals), 1)

    def test_idempotency_same_key_different_params_conflicts(self):
        self.gw.call("operator-token", "action_reschedule_po",
                     {"target_id": "PO-2026-001",
                      "params": {"new_date": "2026-12-26"},
                      "idempotency_key": "k-2"})
        with self.assertRaises(GatewayRejected):
            self.gw.call("operator-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001",
                          "params": {"new_date": "2026-12-25"},
                          "idempotency_key": "k-2"})

    def test_try_rule_context_depth_and_scalar_only(self):
        with self.assertRaises(GatewayRejected):
            self.gw.call("viewer-token", "try_rule",
                         {"rule_id": "reschedule_within_7d",
                          "context": {"a": {"b": {"c": {"d": 1}}}}})
        with self.assertRaises(GatewayRejected):
            self.gw.call("viewer-token", "try_rule",
                         {"rule_id": "reschedule_within_7d",
                          "context": {"order": {"reschedule_days": [5]}}})

    def test_approve_proposal_executes_via_unique_write_entry(self):
        result = self.gw.call("operator-token", "action_reschedule_po",
                              {"target_id": "PO-2026-001", "idempotency_key": "t-appr",
                               "params": {"new_date": "2026-12-26"}})
        approved = self.gw.approve_proposal(result["proposal_id"], "approver-token")
        self.assertEqual(approved["status"], "approved")
        po = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual(po["promise_date"], "2026-12-26")
        self.assertEqual(self.store.audit[-1]["actor"], "user:approver")


    def test_review_derived_filtered_for_column_restricted(self):
        result = self.gw.call("scoped-token", "get_object",
                              {"object_type": "purchase_order", "id": "PO-2026-001"})
        # scoped 的 purchase_order 是全列；换列级受限 token 验证 derived 明细省略
        self.gw.tokens.clear()
        store, gw = make_gateway()
        from ontology_os.mcp_gateway import Token as _T
        import hashlib as _h
        tok = _T(subject="user:col", rules=("*",), object_types={
            "purchase_order": {"read": True, "properties": ["po_no", "status"]}})
        gw.tokens[_h.sha256(b"col-token").hexdigest()] = tok
        result = gw.call("col-token", "get_object",
                         {"object_type": "purchase_order", "id": "PO-2026-001"})
        self.assertNotIn("risk_factors", result["derived"])
        self.assertNotIn("kit_breakdown", result["derived"])

    def test_review_approve_requires_role_and_no_self_approve(self):
        result = self.gw.call("operator-token", "action_reschedule_po",
                              {"target_id": "PO-2026-001", "idempotency_key": "t-self",
                               "params": {"new_date": "2026-12-26"}})
        with self.assertRaises(GatewayDenied):  # operator 无 approver 角色
            self.gw.approve_proposal(result["proposal_id"], "operator-token")
        with self.assertRaises(GatewayDenied):  # 未认证
            self.gw.approve_proposal(result["proposal_id"], "nope")
        self.assertEqual(self.gw.audit[-1]["outcome"], "denied")

    def test_review_describe_filters_read_false_and_columns(self):
        result = self.gw.call("scoped-token", "describe_ontology", {})
        ids = {t["id"] for t in result["object_types"]}
        self.assertEqual(ids, {"purchase_order", "supplier"})
        supplier = next(t for t in result["object_types"] if t["id"] == "supplier")
        self.assertNotIn("contact", {p["id"] for p in supplier["properties"]})

    def test_review_rules_default_deny(self):
        result = self.gw.call("scoped-token", "list_rules", {})
        self.assertEqual(result["rules"], [])
        with self.assertRaises(GatewayDenied):
            self.gw.call("scoped-token", "try_rule",
                         {"rule_id": "reschedule_within_7d", "context": {}})

    def test_review_apply_mode_rejected_and_idempotency_required(self):
        with self.assertRaises(GatewayRejected):
            self.gw.call("operator-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001", "mode": "apply",
                          "idempotency_key": "t-apply",
                          "params": {"new_date": "2026-12-26"}})
        with self.assertRaises(GatewayRejected):
            self.gw.call("operator-token", "action_reschedule_po",
                         {"target_id": "PO-2026-001",
                          "params": {"new_date": "2026-12-26"}})

    def test_review_bad_limit_rejected_and_audited(self):
        with self.assertRaises(GatewayRejected):
            self.gw.call("viewer-token", "query_objects",
                         {"object_type": "purchase_order", "limit": "abc"})
        self.assertEqual(self.gw.audit[-1]["outcome"], "rejected")

    def test_review_changes_preview_current_to_proposed(self):
        result = self.gw.call("operator-token", "action_reschedule_po",
                              {"target_id": "PO-2026-001", "idempotency_key": "t-prev",
                               "params": {"new_date": "2026-12-26"}})
        preview = result["changes_preview"]["promise_date"]
        self.assertEqual(preview, {"current": "2026-12-21",
                                   "proposed": "2026-12-26"})

    def test_c9_limit_capped(self):
        result = self.gw.call("viewer-token", "query_objects",
                              {"object_type": "purchase_order", "limit": 10000})
        self.assertLessEqual(len(result["objects"]), 100)


class TestAuditDefinitionVersion(unittest.TestCase):
    """网关内存审计与业务审计口径统一：definition_version。"""

    def setUp(self):
        self.store, self.gw = make_gateway()

    def test_audit_entry_uses_definition_version(self):
        self.gw.call("viewer-token", "query_objects",
                     {"object_type": "purchase_order"})
        entry = self.gw.audit[-1]
        self.assertEqual(entry["definition_version"],
                         self.store.published_version_id)
        self.assertNotIn("published_version_id", entry)

    def test_denied_audit_also_binds_definition_version(self):
        with self.assertRaises(GatewayDenied):
            self.gw.call(None, "query_objects",
                         {"object_type": "purchase_order"})
        entry = self.gw.audit[-1]
        self.assertEqual(entry["outcome"], "denied")
        self.assertEqual(entry["definition_version"],
                         self.store.published_version_id)

    def test_audit_binds_version_at_write_time(self):
        self.gw.call("viewer-token", "query_objects",
                     {"object_type": "purchase_order"})
        first = self.gw.audit[-1]["definition_version"]
        published = self.store.publish("审计版本绑定测试")
        self.gw.call("viewer-token", "query_objects",
                     {"object_type": "purchase_order"})
        self.assertEqual(self.gw.audit[-1]["definition_version"],
                         published["published_version_id"])
        self.assertEqual(self.gw.audit[0]["definition_version"], first)
        self.assertNotEqual(first, published["published_version_id"])


if __name__ == "__main__":
    unittest.main()

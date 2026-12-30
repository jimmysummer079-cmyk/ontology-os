"""P0-2 定义与运行时对齐测试：声明式 edit_ops + submission_criteria
动态绑定 + target_type 按定义走。全部走草稿->发布->运行时真实路径。"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import ActionRejected, Store, ValidationError  # noqa: E402


def draft_action(store, action_id):
    return next(a for a in store.draft_view()["ontology"]["action_types"]
                if a["id"] == action_id)


def publish_action(store, action_id, **patch):
    action = {**draft_action(store, action_id), **patch}
    store.update_draft_action_type(action_id, action)
    # target_type 变更属破坏性变更，测试里显式确认后发布
    return store.publish(f"P0-2 test {action_id}",
                         acknowledge_breaking=True)


class TestSubmissionCriteriaDynamic(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_expedite_new_rule_rejects_and_allows(self):
        # 给催交加一条新规则：催交次数 < 1 才可催交，发布后真查
        self.store.add_draft_rule({
            "id": "expedite_once_only", "display_name": "每单只催交一次",
            "prose_zh": "采购订单催交次数达到 1 次后不得再催交。",
            "expression": "order.expedite_count < 1",
            "bindings": [{"alias": "order.expedite_count",
                          "label_zh": "采购订单.催交次数",
                          "object_type": "purchase_order",
                          "property": "expedite_count", "type": "integer"}],
            "kind": "validation", "status": "published",
            "tests": [{"input": {"order": {"expedite_count": 0}}, "expect": True},
                      {"input": {"order": {"expedite_count": 1}}, "expect": False}]})
        action = draft_action(self.store, "expedite_po")
        publish_action(self.store, "expedite_po",
                       submission_criteria=action["submission_criteria"]
                       + ["rule:expedite_once_only"])
        # PO-2026-002 已催交 1 次 -> 按新规则拒绝，状态不变、审计 rejected
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("expedite_po", "PO-2026-002", {})
        self.assertEqual(cm.exception.detail["rule_id"], "expedite_once_only")
        po2 = self.store.get_object("purchase_order", "PO-2026-002")
        self.assertEqual(po2["expedite_count"], 1)
        self.assertEqual(self.store.audit[-1]["outcome"], "rejected")
        self.assertEqual(self.store.audit[-1]["rule_ref"], "expedite_once_only")
        # PO-2026-001 未催交过 -> 放行，两条提交条件都真查通过
        result = self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual(result["object"]["expedite_count"], 1)
        self.assertEqual(result["object"]["status"], "expediting")
        self.assertEqual([c["rule_id"] for c in result["submission_criteria"]],
                         ["expedite_not_frozen", "expedite_once_only"])
        self.assertTrue(all(c["ok"] for c in result["submission_criteria"]))

    def test_criteria_linked_binding_resolved_dynamically(self):
        # 规则绑定供应商等级：上下文按 bindings 动态关联供应商对象
        self.store.add_draft_rule({
            "id": "expedite_tier_a_only", "display_name": "仅 A 级可催交",
            "prose_zh": "只有 A 级供应商的采购订单可催交。",
            "expression": "supplier.tier == 'A'",
            "bindings": [{"alias": "supplier.tier", "label_zh": "供应商.等级",
                          "object_type": "supplier", "property": "tier",
                          "type": "enum"}],
            "kind": "validation", "status": "published",
            "tests": [{"input": {"supplier": {"tier": "A"}}, "expect": True},
                      {"input": {"supplier": {"tier": "B"}}, "expect": False}]})
        action = draft_action(self.store, "expedite_po")
        publish_action(self.store, "expedite_po",
                       submission_criteria=action["submission_criteria"]
                       + ["rule:expedite_tier_a_only"])
        with self.assertRaises(ActionRejected):  # PO-002 是 B 级供应商
            self.store.apply_action("expedite_po", "PO-2026-002", {})
        result = self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual(result["object"]["expedite_count"], 1)

    def test_escalate_criteria_gate_when_configured(self):
        # 默认升级无门禁（人工可主动升级）；把判定规则配成提交条件后真拒绝
        publish_action(self.store, "escalate_po",
                       submission_criteria=["rule:escalation_required"])
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("escalate_po", "PO-2026-002", {})
        self.assertEqual(cm.exception.detail["rule_id"], "escalation_required")
        result = self.store.apply_action("escalate_po", "PO-2026-001", {})
        self.assertEqual(result["object"]["status"], "escalated")
        self.assertTrue(result["escalation_required_by_rule"])


class TestTargetTypeAlignment(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_target_type_change_follows_definition(self):
        # 把催交改成作用于供应商、edit_ops 改供应商等级，发布后按定义走
        publish_action(
            self.store, "expedite_po", target_type="supplier",
            submission_criteria=[],
            edit_ops=[{"op": "set", "property": "tier", "value": "A"}])
        result = self.store.apply_action("expedite_po", "SUP-002", {})
        self.assertEqual(result["target_type"], "supplier")
        self.assertEqual(result["object"]["tier"], "A")
        self.assertEqual(
            self.store.get_object("supplier", "SUP-002")["tier"], "A")
        # 再拿采购订单号来执行：明确拦截并说明 target_type，不静默按 PO 处理
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertIn("target_type=supplier", str(cm.exception))
        po = self.store.get_object("purchase_order", "PO-2026-001")
        self.assertEqual((po["expedite_count"], po["status"]), (0, "open"))

    def test_publish_rejects_edit_ops_property_not_on_target(self):
        # 只改 target_type 不改 edit_ops：属性不属于新目标类型，发布拦截
        action = draft_action(self.store, "expedite_po")
        self.store.update_draft_action_type(
            "expedite_po", {**action, "target_type": "supplier"})
        with self.assertRaises(ValidationError) as cm:
            self.store.publish("bad target_type")
        self.assertTrue(any("expedite_count" in e for e in cm.exception.errors))

    def test_readonly_target_type_rejected_clearly(self):
        publish_action(
            self.store, "expedite_po", target_type="customer_order",
            submission_criteria=[],
            edit_ops=[{"op": "set", "property": "customer_name",
                       "value": "改名"}])
        with self.assertRaises(ActionRejected) as cm:
            self.store.apply_action("expedite_po", "SO-9001", {})
        self.assertIn("只读", str(cm.exception))
        so = self.store.get_object("customer_order", "SO-9001")
        self.assertNotEqual(so["customer_name"], "改名")


class TestDeclarativeEditsAndRegression(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_edit_ops_change_takes_effect_without_code_change(self):
        # 把催交增量从 +1 改成 +2（只改定义），发布后按新定义执行
        action = draft_action(self.store, "expedite_po")
        ops = copy.deepcopy(action["edit_ops"])
        ops[0]["value_expr"] = "target.expedite_count + 2"
        publish_action(self.store, "expedite_po", edit_ops=ops)
        result = self.store.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual(result["object"]["expedite_count"], 2)

    def test_three_actions_no_regression(self):
        s = self.store
        # 催交：冻结单被提交条件拒绝（原硬编码守卫，现为规则）
        with self.assertRaises(ActionRejected) as cm:
            s.apply_action("expedite_po", "PO-2026-003", {})
        self.assertEqual(cm.exception.detail["rule_id"], "expedite_not_frozen")
        # 催交：正常放行，状态->催交中
        r = s.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual((r["object"]["expedite_count"], r["object"]["status"]),
                         (1, "expediting"))
        # 改期：超 7 天拒绝、合法改期扣减延期天数
        with self.assertRaises(ActionRejected):
            s.apply_action("reschedule_po", "PO-2026-001",
                           {"new_date": "2026-12-31"})
        r = s.apply_action("reschedule_po", "PO-2026-001",
                           {"new_date": "2026-12-26"})
        self.assertEqual((r["object"]["promise_date"], r["object"]["status"],
                          r["object"]["delay_days"]),
                         ("2026-12-26", "rescheduled", 0))
        # 升级：人工主动升级仍可（默认无门禁），标注规则判定
        r = s.apply_action("escalate_po", "PO-2026-002", {})
        self.assertEqual(r["object"]["status"], "escalated")
        self.assertFalse(r["escalation_required_by_rule"])
        # 未知动作/目标明确报错
        with self.assertRaises(ActionRejected):
            s.apply_action("no_such_action", "PO-2026-001", {})
        with self.assertRaises(ActionRejected) as cm:
            s.apply_action("expedite_po", "PO-9999", {})
        self.assertIn("target_type=purchase_order", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

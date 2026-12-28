"""P0-3 发布校验测试：坏定义在发布时被清单式拒绝，不切换版本。"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import Store, ValidationError  # noqa: E402
from ontology_os.validation import validate_definitions  # noqa: E402


class TestPublishValidation(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        draft = self.store.draft_view()
        self.ontology = draft["ontology"]
        for rule in draft["rules"]:
            rule.pop("projection_zh", None)
            rule.pop("engine", None)
        self.rules = draft["rules"]

    def errors(self, ontology=None, rules=None):
        return validate_definitions(
            copy.deepcopy(ontology or self.ontology),
            copy.deepcopy(rules or self.rules))

    def assert_rejected(self, needle, ontology=None, rules=None):
        errors = self.errors(ontology, rules)
        self.assertTrue(any(needle in e for e in errors),
                        f"{needle!r} not in {errors}")

    def test_sample_definitions_are_valid(self):
        self.assertEqual(self.errors(), [])

    def test_binding_property_missing(self):
        rules = copy.deepcopy(self.rules)
        rules[0]["bindings"][1]["property"] = "no_such_prop"
        self.assert_rejected("属性不存在", rules=rules)

    def test_expression_unbound_field(self):
        rules = copy.deepcopy(self.rules)
        rules[1]["expression"] = "order.delay_days > 3 and order.qty > 10"
        self.assert_rejected("未绑定的字段", rules=rules)

    def test_unused_binding(self):
        rules = copy.deepcopy(self.rules)
        rules[1]["bindings"].append({
            "alias": "order.qty", "label_zh": "采购订单.数量",
            "object_type": "purchase_order", "property": "qty",
            "physical": "erp_po_line.qty", "type": "integer"})
        self.assert_rejected("绑定未被表达式使用", rules=rules)

    def test_rule_self_test_mismatch(self):
        rules = copy.deepcopy(self.rules)
        rules[0]["tests"][0]["expect"] = False
        self.assert_rejected("自带样例", rules=rules)

    def test_property_shape_and_pk(self):
        ontology = copy.deepcopy(self.ontology)
        ontology["object_types"][0]["properties"] = "not-a-list"
        self.assert_rejected("properties 必须是数组", ontology=ontology)
        ontology = copy.deepcopy(self.ontology)
        ontology["object_types"][0]["primary_key"] = "ghost_pk"
        self.assert_rejected("primary_key 不在属性内", ontology=ontology)
        ontology = copy.deepcopy(self.ontology)
        ontology["object_types"][0]["properties"].append(
            dict(ontology["object_types"][0]["properties"][0]))
        self.assert_rejected("属性 id 重复", ontology=ontology)

    def test_link_key_ambiguity_and_api_collision(self):
        ontology = copy.deepcopy(self.ontology)
        ontology["link_types"].append({
            "id": "po_self", "cardinality": "many_to_one",
            "from": {"type": "purchase_order", "api": "parent",
                     "display": "父订单"},
            "to": {"type": "purchase_order", "api": "children",
                   "display": "子订单"},
            "backing": {"kind": "foreign_key"}})
        self.assert_rejected("自链接", ontology=ontology)
        ontology = copy.deepcopy(self.ontology)
        ontology["link_types"].append({
            "id": "po_supplier_again", "cardinality": "many_to_one",
            "from": {"type": "purchase_order", "api": "supplier",
                     "display": "供应商"},
            "to": {"type": "supplier", "api": "orders2",
                   "display": "采购订单"},
            "backing": {"kind": "foreign_key"}})
        self.assert_rejected("api 名冲突", ontology=ontology)

    def test_action_param_shape(self):
        ontology = copy.deepcopy(self.ontology)
        ontology["action_types"][0]["parameters"].append(
            {"id": "note", "type": "blob", "required": False})
        errors = self.errors(ontology=ontology)
        self.assertTrue(any("参数 id 重复" in e for e in errors), errors)
        self.assertTrue(any("type 不合法" in e for e in errors), errors)

    def test_publish_rejected_keeps_version(self):
        rule = copy.deepcopy(self.rules[0])
        rule["bindings"][1]["property"] = "no_such_prop"
        self.store.update_draft_rule(rule["id"], rule)
        with self.assertRaises(ValidationError) as cm:
            self.store.publish()
        self.assertTrue(any("属性不存在" in e for e in cm.exception.errors))
        self.assertEqual(self.store.published_version_id, 1)


if __name__ == "__main__":
    unittest.main()

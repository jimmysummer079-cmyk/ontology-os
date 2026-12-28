"""通用链接遍历测试（阶段 1）：双向/中间表/多跳/环/截断/过滤/歧义/兼容。

设计见 docs/generic-link-traversal.md。
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import traversal  # noqa: E402
from ontology_os.store import Store  # noqa: E402


def ids(group):
    return [item["id"] for item in group["items"]]


class TestSampleTraversal(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_po_depth1_all_link_kinds(self):
        tree = self.store.traverse("purchase_order", "PO-2026-001", depth=1)
        links = tree["links"]
        # 本侧外键（po_supplier / po_material）
        self.assertEqual(ids(links["supplier"]), ["SUP-001"])
        self.assertEqual(ids(links["material"]), ["MAT-001"])
        # 对方外键（po_receipts）
        self.assertEqual(ids(links["receipts"]), ["RCV-001"])
        # 中间表（po_customer_order 经 allocations）
        self.assertEqual(ids(links["customer_orders"]), ["SO-9001"])
        self.assertEqual(tree["diagnostics"], [])

    def test_reverse_direction(self):
        tree = self.store.traverse("supplier", "SUP-001", depth=1)
        self.assertIn("PO-2026-001", ids(tree["links"]["purchase_orders"]))
        tree = self.store.traverse("customer_order", "SO-9001", depth=1)
        self.assertEqual(ids(tree["links"]["purchase_orders"]),
                         ["PO-2026-001"])
        tree = self.store.traverse("receipt", "RCV-001", depth=1)
        self.assertEqual(ids(tree["links"]["purchase_order"]),
                         ["PO-2026-001"])

    def test_depth2_and_cycle_ref(self):
        tree = self.store.traverse("purchase_order", "PO-2026-001", depth=2)
        material = tree["links"]["material"]["items"][0]
        self.assertIn("INV-001", ids(material["links"]["inventory"]))
        # 供应商 -> 采购订单里回到起点 PO-2026-001 应是 ref 占位，不死循环
        supplier = tree["links"]["supplier"]["items"][0]
        back = supplier["links"]["purchase_orders"]["items"]
        refs = [i for i in back if i.get("ref")]
        self.assertEqual([r["id"] for r in refs], ["PO-2026-001"])

    def test_direction_filter(self):
        tree = self.store.traverse("purchase_order", "PO-2026-001",
                                   depth=1, direction="incoming")
        self.assertEqual(tree["links"], {})
        tree = self.store.traverse("supplier", "SUP-001", depth=1,
                                   direction="incoming")
        self.assertIn("purchase_orders", tree["links"])

    def test_limit_truncation(self):
        tree = self.store.traverse("material", "MAT-001", depth=1, limit=1)
        group = tree["links"]["purchase_orders"]
        self.assertGreater(group["total"], 1)
        self.assertEqual(len(group["items"]), 1)
        self.assertTrue(group["truncated"])

    def test_row_and_column_filter(self):
        tree = self.store.traverse(
            "purchase_order", "PO-2026-001", depth=1,
            row_filter=lambda t, o: t != "supplier",
            column_filter=lambda t, o: {k: v for k, v in o.items()
                                        if k != "contact"})
        self.assertEqual(tree["links"]["supplier"]["total"], 0)
        material = tree["links"]["material"]["items"][0]["object"]
        self.assertNotIn("contact", material)

    def test_missing_start_raises(self):
        with self.assertRaises(traversal.TraversalError):
            self.store.traverse("purchase_order", "PO-NOPE")
        with self.assertRaises(traversal.TraversalError):
            self.store.traverse("nope_type", "X")

    def test_flatten(self):
        tree = self.store.traverse("purchase_order", "PO-2026-001", depth=2)
        rows = traversal.flatten(tree)
        paths = {r["path"] for r in rows}
        self.assertIn("material/inventory", paths)
        self.assertIn("supplier", paths)

    def test_object_detail_compat(self):
        detail = self.store.object_detail("purchase_order", "PO-2026-001")
        self.assertEqual(detail["linked"]["supplier"][0]["tier"], "A")
        self.assertEqual(
            detail["linked"]["customer_orders"][0]["so_no"], "SO-9001")
        self.assertTrue(detail["linked"]["inventory"])  # 兼容键保留
        self.assertIn("delay_risk_score", detail["derived"])
        supplier = self.store.object_detail("supplier", "SUP-001")
        self.assertTrue(supplier["linked"]["purchase_orders"])


class TestAmbiguousAndSelfLink(unittest.TestCase):
    ONTOLOGY = {
        "object_types": [
            {"id": "node", "primary_key": "node_id",
             "properties": [{"id": "node_id"}, {"id": "parent_id"}]},
            {"id": "a", "primary_key": "a_id",
             "properties": [{"id": "a_id"}, {"id": "b_id"}]},
            {"id": "b", "primary_key": "b_id",
             "properties": [{"id": "b_id"}, {"id": "a_id"}]},
        ],
        "link_types": [
            {"id": "node_parent", "cardinality": "many_to_one",
             "from": {"type": "node", "api": "parent", "display": "父"},
             "to": {"type": "node", "api": "children", "display": "子"},
             "backing": {"kind": "foreign_key"}},
            {"id": "a_b", "cardinality": "many_to_one",
             "from": {"type": "a", "api": "b", "display": "B"},
             "to": {"type": "b", "api": "a_list", "display": "A"},
             "backing": {"kind": "foreign_key"}},
        ],
    }
    OBJECTS = {
        "node": [{"node_id": "N1", "parent_id": None},
                 {"node_id": "N2", "parent_id": "N1"}],
        "a": [{"a_id": "A1", "b_id": "B1"}],
        "b": [{"b_id": "B1", "a_id": "A1"}],
    }

    def test_ambiguous_and_self_link_skipped_with_diagnostics(self):
        tree = traversal.traverse(self.ONTOLOGY, self.OBJECTS, {},
                                  "node", "N2", depth=1)
        self.assertEqual(tree["links"], {})
        self.assertTrue(tree["diagnostics"])
        tree = traversal.traverse(self.ONTOLOGY, self.OBJECTS, {},
                                  "a", "A1", depth=1)
        self.assertEqual(tree["links"], {})
        self.assertTrue(tree["diagnostics"])

    def test_explicit_keys_make_self_link_traversable(self):
        ontology = {
            "object_types": self.ONTOLOGY["object_types"][:1],
            "link_types": [{
                "id": "node_parent", "cardinality": "many_to_one",
                "from": {"type": "node", "api": "parent", "display": "父"},
                "to": {"type": "node", "api": "children", "display": "子"},
                "backing": {"kind": "foreign_key",
                            "from_property": "parent_id",
                            "to_property": "node_id"}}],
        }
        tree = traversal.traverse(ontology, self.OBJECTS, {},
                                  "node", "N2", depth=1)
        self.assertEqual(ids(tree["links"]["parent"]), ["N1"])
        tree = traversal.traverse(ontology, self.OBJECTS, {},
                                  "node", "N1", depth=1)
        self.assertEqual(ids(tree["links"]["children"]), ["N2"])


if __name__ == "__main__":
    unittest.main()

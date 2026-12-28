"""物化规划器最小版测试（docs/materialization-planner.md §10.1 思路）。

用与供应链样例同构的最小本体做夹具：PO 一对多到货单、多对多客户订单、
物料一对多库存、PO 多对一供应商。
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from ontology_os.materialization import main, recommend_materializations

ONTOLOGY = {
    "object_types": [
        {"id": "purchase_order", "primary_key": "po_no", "properties": [
            {"id": "po_no", "type": "string"},
            {"id": "qty", "type": "integer"},
            {"id": "promise_date", "type": "date"},
        ]},
        {"id": "supplier", "primary_key": "supplier_code", "properties": [
            {"id": "supplier_code", "type": "string"},
        ]},
        {"id": "material", "primary_key": "material_code", "properties": [
            {"id": "material_code", "type": "string"},
        ]},
        {"id": "inventory", "primary_key": "inventory_id", "properties": [
            {"id": "inventory_id", "type": "string"},
            {"id": "available_qty", "type": "integer"},
            {"id": "safety_stock", "type": "integer"},
        ]},
        {"id": "receipt", "primary_key": "receipt_no", "properties": [
            {"id": "receipt_no", "type": "string"},
            {"id": "received_qty", "type": "integer"},
            {"id": "received_date", "type": "date"},
        ]},
        {"id": "customer_order", "primary_key": "so_no", "properties": [
            {"id": "so_no", "type": "string"},
        ]},
    ],
    "link_types": [
        {"id": "po_receipts", "cardinality": "one_to_many",
         "from": {"type": "purchase_order"}, "to": {"type": "receipt"}},
        {"id": "material_inventory", "cardinality": "one_to_many",
         "from": {"type": "material"}, "to": {"type": "inventory"}},
        {"id": "po_supplier", "cardinality": "many_to_one",
         "from": {"type": "purchase_order"}, "to": {"type": "supplier"}},
        {"id": "po_customer_order", "cardinality": "many_to_many",
         "from": {"type": "purchase_order"}, "to": {"type": "customer_order"}},
        {"id": "po_detail", "cardinality": "one_to_one",
         "from": {"type": "purchase_order"}, "to": {"type": "material"}},
    ],
}

STATS = [
    {"link_id": "po_receipts", "queries_per_day": 500, "fanout": 3.2,
     "scan_rows": 120000, "materialized_rows": 40000},
    {"link_id": "material_inventory", "queries_per_day": 800, "fanout": 2.5},
    {"link_id": "po_customer_order", "queries_per_day": 300, "fanout": 1.8},
    {"link_id": "po_supplier", "queries_per_day": 10, "fanout": 1.1},
    {"link_id": "po_detail", "queries_per_day": 9999, "fanout": 1.0},
]


class RecommendTest(unittest.TestCase):
    def test_seed_like_recommendations_and_order(self):
        recs = recommend_materializations(ONTOLOGY, STATS)
        ids = [r["link_id"] for r in recs]
        # material_inventory: 800*2.5=2000；po_receipts: 500*3.2*12/4=4800
        self.assertEqual(ids[0], "po_receipts")
        self.assertIn("material_inventory", ids)
        self.assertIn("po_customer_order", ids)

    def test_below_threshold_filtered(self):
        recs = recommend_materializations(ONTOLOGY, STATS)
        self.assertNotIn("po_supplier", [r["link_id"] for r in recs])

    def test_one_to_one_never_recommended(self):
        recs = recommend_materializations(ONTOLOGY, STATS, threshold=0)
        self.assertNotIn("po_detail", [r["link_id"] for r in recs])

    def test_grain_is_parent_object(self):
        recs = {r["link_id"]: r for r in recommend_materializations(ONTOLOGY, STATS)}
        self.assertEqual(recs["po_receipts"]["grain"],
                         {"object_type": "purchase_order", "key": "po_no"})
        self.assertEqual(recs["material_inventory"]["grain"],
                         {"object_type": "material", "key": "material_code"})

    def test_measures_are_semi_finished_only(self):
        recs = {r["link_id"]: r for r in recommend_materializations(ONTOLOGY, STATS)}
        aggs = {m["agg"] for m in recs["po_receipts"]["measures"]}
        self.assertEqual(aggs, {"count", "sum", "max"})
        measure_ids = {m["id"] for m in recs["po_receipts"]["measures"]}
        self.assertIn("received_qty_sum", measure_ids)
        self.assertIn("last_received_date", measure_ids)
        # 终值类指标永不出现
        for rec in recs.values():
            for m in rec["measures"]:
                self.assertNotIn(m["agg"], {"avg", "rate", "score"})

    def test_many_to_many_only_count_distinct(self):
        recs = {r["link_id"]: r for r in recommend_materializations(ONTOLOGY, STATS)}
        measures = recs["po_customer_order"]["measures"]
        self.assertEqual(len(measures), 1)
        self.assertEqual(measures[0]["agg"], "count_distinct")
        self.assertEqual(measures[0]["property"], "customer_order.so_no")

    def test_reaggregatable_marking(self):
        recs = {r["link_id"]: r for r in recommend_materializations(ONTOLOGY, STATS)}
        # count_distinct 不可再聚合（评审注：min_ratio 同理）
        self.assertFalse(recs["po_customer_order"]["measures"][0]["reaggregatable"])
        # sum/count/max 可再向上聚合
        for m in recs["po_receipts"]["measures"]:
            self.assertTrue(m["reaggregatable"])

    def test_reason_and_score_present(self):
        for rec in recommend_materializations(ONTOLOGY, STATS):
            self.assertGreater(rec["score"], 0)
            self.assertIn("扇出", rec["reason"])

    def test_unknown_link_raises(self):
        with self.assertRaises(ValueError):
            recommend_materializations(
                ONTOLOGY, [{"link_id": "nope", "queries_per_day": 1, "fanout": 1}])


class CliTest(unittest.TestCase):
    def test_cli_outputs_json_recommendations(self):
        with tempfile.TemporaryDirectory() as tmp:
            onto_path = os.path.join(tmp, "ontology.json")
            stats_path = os.path.join(tmp, "stats.json")
            with open(onto_path, "w", encoding="utf-8") as f:
                json.dump(ONTOLOGY, f)
            with open(stats_path, "w", encoding="utf-8") as f:
                json.dump(STATS, f)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["--ontology", onto_path, "--stats", stats_path])
            self.assertEqual(rc, 0)
            recs = json.loads(out.getvalue())
            self.assertEqual(recs[0]["link_id"], "po_receipts")


if __name__ == "__main__":
    unittest.main()

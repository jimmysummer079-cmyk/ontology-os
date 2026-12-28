"""MVP 后端测试：SQLite 持久化、定义草稿/发布/回滚、配置编辑、派生函数、HTTP 路由。

标准库 unittest，零依赖：python3 -m unittest discover -s tests -v
"""

import copy
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import functions  # noqa: E402
from ontology_os.store import (ActionRejected, NotFoundError, Store,  # noqa: E402
                               ValidationError)


def tighten_reschedule_rule(store, days=3):
    """把草稿里的改期规则收紧到 <=days 天（其余字段保持样例原样）。"""
    rule = copy.deepcopy(next(r for r in store.draft_view()["rules"]
                              if r["id"] == "reschedule_within_7d"))
    rule.pop("projection_zh", None)
    rule.pop("engine", None)
    rule["expression"] = (f"order.reschedule_days <= {days} and "
                          "order.reschedule_days >= 0 and "
                          "order.status != 'frozen'")
    rule["prose_zh"] = f"采购订单改期不得超过 {days} 天，超过须采购经理批准；已冻结订单不得改期。"
    # 发布校验会跑规则自带样例：收紧表达式时同步更新样例期望
    rule["tests"] = [
        {"expect": True,
         "input": {"order": {"reschedule_days": days, "status": "open"}}},
        {"expect": False,
         "input": {"order": {"reschedule_days": days + 2, "status": "open"}}},
        {"expect": False,
         "input": {"order": {"reschedule_days": 1, "status": "frozen"}}},
    ]
    store.update_draft_rule("reschedule_within_7d", rule)


class TestPersistence(unittest.TestCase):
    def test_restart_keeps_state_audit_and_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "nested" / "ontology.db")  # 目录自动创建
            store = Store(db)
            self.assertEqual(store.db_kind, "file")
            self.assertEqual(store.published_version_id, 1)
            store.apply_action("reschedule_po", "PO-2026-001",
                               {"new_date": "2026-12-26"})  # +5 天
            with self.assertRaises(ActionRejected):
                store.apply_action("reschedule_po", "PO-2026-002",
                                   {"new_date": "2027-01-03"})  # +10 天被拒
            store.close()

            reopened = Store(db)  # 同路径新 Store = 重启
            po = reopened.get_object("purchase_order", "PO-2026-001")
            self.assertEqual((po["promise_date"], po["status"]),
                             ("2026-12-26", "rescheduled"))
            self.assertEqual([a["outcome"] for a in reopened.audit],
                             ["applied", "rejected"])
            # 成功写 edits、拒绝不写 edits
            self.assertEqual(len(reopened.edits), 1)
            self.assertEqual(reopened.edits[0]["action"], "reschedule_po")
            self.assertEqual(reopened.published_version_id, 1)
            reopened.close()

    def test_memory_store_is_isolated(self):
        a, b = Store(), Store()
        a.apply_action("expedite_po", "PO-2026-001", {})
        self.assertEqual(b.get_object("purchase_order", "PO-2026-001")
                         ["expedite_count"], 0)
        self.assertEqual(a.db_kind, "memory")


class TestDraftPublishRollback(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_draft_edit_does_not_affect_runtime(self):
        tighten_reschedule_rule(self.store, days=3)
        self.assertTrue(self.store.versions_view()["draft_dirty"])
        # 运行时仍是已发布版（<=7 天）：+5 天照常成功
        result = self.store.apply_action("reschedule_po", "PO-2026-001",
                                         {"new_date": "2026-12-26"})
        self.assertTrue(result["ok"])
        self.assertIn("<= 7", self.store.rule("reschedule_within_7d")["expression"])

    def test_publish_takes_effect_then_rollback_restores(self):
        tighten_reschedule_rule(self.store, days=3)
        published = self.store.publish(note="改期收紧到 3 天")
        self.assertEqual(published["published_version_id"], 2)
        self.assertFalse(self.store.versions_view()["draft_dirty"])
        with self.assertRaises(ActionRejected):  # +5 天现在被拒
            self.store.apply_action("reschedule_po", "PO-2026-001",
                                    {"new_date": "2026-12-26"})
        rolled = self.store.rollback(1)
        self.assertEqual(rolled["published_version_id"], 1)
        result = self.store.apply_action("reschedule_po", "PO-2026-001",
                                         {"new_date": "2026-12-26"})  # 恢复 <=7
        self.assertTrue(result["ok"])
        # 回滚不回滚数据/审计：拒绝与成功都留痕
        self.assertEqual([a["outcome"] for a in self.store.audit],
                         ["rejected", "applied"])
        versions = self.store.versions_view()["versions"]
        self.assertEqual([v["id"] for v in versions], [1, 2])

    def test_publish_validation_failure_keeps_published(self):
        # 链接引用不存在的类型：保存草稿时即拒绝（Miller P0 校验提前）
        with self.assertRaises(ValidationError) as cm:
            self.store.add_draft_link_type({
                "id": "po_ghost", "cardinality": "many_to_one",
                "from": {"type": "purchase_order", "api": "ghost",
                         "display": "幽灵"},
                "to": {"type": "ghost_type", "api": "pos",
                       "display": "采购订单"}})
        self.assertIn("ghost_type", str(cm.exception))
        # 规则表达式残缺：发布应拒绝且不切换指针
        self.store.add_draft_rule({"id": "broken_rule",
                                   "expression": "order.delay_days >"})
        with self.assertRaises(ValidationError) as cm:
            self.store.publish()
        self.assertTrue(any("broken_rule" in e for e in cm.exception.errors))
        self.assertEqual(self.store.published_version_id, 1)

    def test_publish_rejects_action_criteria_with_missing_rule(self):
        self.store.delete_draft_rule("reschedule_within_7d")
        with self.assertRaises(ValidationError) as cm:
            self.store.publish()
        self.assertTrue(any("reschedule_within_7d" in e
                            for e in cm.exception.errors))

    def test_new_object_type_and_link_appear_in_graph_after_publish(self):
        self.store.add_draft_object_type({
            "id": "warehouse", "display_name": "仓库", "primary_key": "warehouse_code",
            "properties": [{"id": "warehouse_code", "display_name": "仓库编码",
                            "type": "string",
                            "source": {"table": "wms_warehouse",
                                       "column": "warehouse_code"}}],
            "backing": {"tables": ["wms_warehouse"], "joins": []}})
        self.store.add_draft_link_type({
            "id": "inventory_warehouse", "cardinality": "many_to_one",
            "from": {"type": "inventory", "api": "warehouse", "display": "仓库"},
            "to": {"type": "warehouse", "api": "inventory", "display": "库存"},
            # 两侧无对方主键同名属性，显式声明连接键（发布校验要求）
            "backing": {"kind": "foreign_key",
                        "from_property": "warehouse",
                        "to_property": "warehouse_code"}})
        # 发布前运行时图谱没有新类型
        self.assertNotIn("warehouse",
                         {o["id"] for o in self.store.graph()["object_types"]})
        self.store.publish(note="新增仓库对象")
        graph = self.store.graph()
        self.assertIn("warehouse", {o["id"] for o in graph["object_types"]})
        self.assertIn("inventory_warehouse",
                      {l["id"] for l in graph["link_types"]})
        self.assertIn("wms_warehouse", {t["id"] for t in graph["tables"]})
        self.assertEqual(self.store.list_objects("warehouse"), [])

    def test_draft_crud_errors(self):
        with self.assertRaises(ValidationError):  # id 重复
            self.store.add_draft_object_type({"id": "supplier"})
        with self.assertRaises(NotFoundError):  # 更新不存在
            self.store.update_draft_object_type("nope", {"id": "nope"})
        with self.assertRaises(ValidationError) as cm:  # 有链接引用拒绝删除
            self.store.delete_draft_object_type("supplier")
        self.assertIn("po_supplier", str(cm.exception))
        with self.assertRaises(NotFoundError):
            self.store.delete_draft_link_type("nope")
        with self.assertRaises(NotFoundError):
            self.store.rollback(99)
        # 先删链接再删类型可成功；动作定义可改展示字段
        self.store.delete_draft_link_type("po_supplier")
        self.store.delete_draft_object_type("supplier")
        updated = self.store.update_draft_action_type(
            "expedite_po", {"display_name": "催交（加急）"})
        self.assertEqual(updated["action_type"]["display_name"], "催交（加急）")

    def test_reset_is_full_reset(self):
        tighten_reschedule_rule(self.store, days=3)
        self.store.publish()
        self.store.apply_action("expedite_po", "PO-2026-001", {})
        result = self.store.reset()
        self.assertIn("全重置", result["message"])
        self.assertEqual(self.store.published_version_id, 1)
        self.assertEqual(len(self.store.versions_view()["versions"]), 1)
        self.assertFalse(self.store.versions_view()["draft_dirty"])
        self.assertEqual(self.store.audit, [])
        self.assertEqual(self.store.get_object("purchase_order", "PO-2026-001")
                         ["expedite_count"], 0)


class TestSearchAndDerived(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_objects_q_search_any_field(self):
        hits = self.store.list_objects("purchase_order", q="mat-001")
        self.assertEqual({o["po_no"] for o in hits},
                         {"PO-2026-001", "PO-2026-004"})
        hits = self.store.list_objects("supplier", q="华强")
        self.assertEqual([o["supplier_code"] for o in hits], ["SUP-001"])
        self.assertEqual(self.store.list_objects("supplier", q="不存在"), [])

    def test_workbench_and_detail_carry_derived(self):
        row = next(r for r in self.store.workbench()["delayed_orders"]
                   if r["po"]["po_no"] == "PO-2026-001")
        derived = row["derived"]
        self.assertTrue(0 <= derived["delay_risk_score"] <= 100)
        self.assertTrue(0 <= derived["kit_rate"] <= 1)
        self.assertIn("delay_days", derived["risk_factors"])
        detail = self.store.object_detail("purchase_order", "PO-2026-001")
        self.assertEqual(detail["derived"]["delay_risk_score"],
                         derived["delay_risk_score"])
        # PO-001: 可用 40 + 已到 200 / 订购 1000 = 0.24
        self.assertEqual(derived["kit_rate"], 0.24)


class TestFunctions(unittest.TestCase):
    PO = {"po_no": "PO-X", "qty": 1000, "delay_days": 5}
    INV_LOW = [{"available_qty": 40, "safety_stock": 200}]
    INV_HIGH = [{"available_qty": 900, "safety_stock": 300}]

    def score(self, po=None, tier="A", inv=None, receipts=None):
        return functions.delay_risk_score(
            po or dict(self.PO), {"tier": tier},
            self.INV_LOW if inv is None else inv,
            receipts if receipts is not None else [{"received_qty": 200}])

    def test_score_range_and_factors(self):
        result = self.score()
        self.assertTrue(0 <= result["score"] <= 100)
        total = sum(f["points"] for f in result["factors"].values())
        self.assertAlmostEqual(result["score"], total, delta=0.2)
        worst = self.score(po={"qty": 100, "delay_days": 99}, tier="A",
                           inv=[{"available_qty": 0, "safety_stock": 10}],
                           receipts=[])
        self.assertEqual(worst["score"], 100)
        best = self.score(po={"qty": 100, "delay_days": 0}, tier="C",
                          inv=self.INV_HIGH, receipts=[{"received_qty": 100}])
        self.assertEqual(best["score"], 5)  # 只剩 C 级等级分

    def test_score_monotonic(self):
        base = self.score()["score"]
        self.assertGreater(self.score(po={**self.PO, "delay_days": 10})["score"],
                           base)  # 延期越久分越高
        self.assertGreater(base, self.score(tier="C")["score"])  # A 级 > C 级
        self.assertGreater(base, self.score(inv=self.INV_HIGH)["score"])
        self.assertGreater(base, self.score(
            receipts=[{"received_qty": 900}])["score"])  # 到货越多分越低

    def test_kit_rate_range_and_monotonic(self):
        low = functions.kit_rate(self.PO, self.INV_LOW, [{"received_qty": 200}])
        self.assertEqual(low["rate"], 0.24)
        self.assertEqual(low["breakdown"]["shortage_qty"], 760)
        full = functions.kit_rate(self.PO, self.INV_HIGH, [{"received_qty": 500}])
        self.assertEqual(full["rate"], 1.0)  # 封顶 1
        self.assertEqual(functions.kit_rate({"qty": 0}, [], [])["rate"], 1.0)
        more_inv = functions.kit_rate(self.PO, self.INV_HIGH, [])
        self.assertGreater(more_inv["rate"], low["rate"])


class TestHttpApi(unittest.TestCase):
    """新路由的 HTTP 冒烟：health/versions/draft CRUD/publish/rollback/q 搜索。"""

    @classmethod
    def setUpClass(cls):
        from ontology_os import server
        cls.server_module = server
        cls._old_store = server.STORE
        server.STORE = Store()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.server_module.STORE.close()
        cls.server_module.STORE = cls._old_store

    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path,
                     body=json.dumps(body) if body is not None else None,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, payload

    def test_http_flow(self):
        status, health = self.call("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual((health["published_version_id"], health["db"]), (1, "memory"))

        status, versions = self.call("GET", "/api/definitions/versions")
        self.assertEqual((status, versions["draft_dirty"]), (200, False))

        status, draft = self.call("GET", "/api/draft")
        self.assertEqual(status, 200)
        self.assertIn("projection_zh", draft["rules"][0])

        # 草稿新增对象类型 -> 重复 422 -> 发布 -> 图谱出现 -> 回滚消失
        status, _ = self.call("POST", "/api/draft/object-types", {"object_type": {
            "id": "warehouse", "display_name": "仓库",
            "primary_key": "warehouse_code"}})
        self.assertEqual(status, 200)
        status, _ = self.call("POST", "/api/draft/object-types",
                              {"object_type": {"id": "warehouse"}})
        self.assertEqual(status, 422)
        status, _ = self.call("PUT", "/api/draft/object-types/nope",
                              {"object_type": {"id": "nope"}})
        self.assertEqual(status, 404)
        status, _ = self.call("DELETE", "/api/draft/object-types/supplier")
        self.assertEqual(status, 422)  # 有链接引用
        status, published = self.call("POST", "/api/definitions/publish",
                                      {"note": "加仓库"})
        self.assertEqual((status, published["published_version_id"]), (200, 2))
        _, graph = self.call("GET", "/api/ontology")
        self.assertIn("warehouse", {o["id"] for o in graph["object_types"]})
        status, _ = self.call("POST", "/api/definitions/rollback",
                              {"version_id": 1})
        self.assertEqual(status, 200)
        _, graph = self.call("GET", "/api/ontology")
        self.assertNotIn("warehouse", {o["id"] for o in graph["object_types"]})

        # q 搜索 + 改期兼容行为（+10 天 422、+5 天成功）
        # q=华强（URL 编码）
        _, found = self.call("GET", "/api/objects?type=supplier&q=%E5%8D%8E%E5%BC%BA")
        self.assertEqual(len(found["objects"]), 1)
        status, rejected = self.call("POST", "/api/actions/reschedule_po", {
            "target_id": "PO-2026-001", "params": {"new_date": "2026-12-31"}})
        self.assertEqual(status, 422)
        self.assertEqual(rejected["rule_id"], "reschedule_within_7d")
        status, applied = self.call("POST", "/api/actions/reschedule_po", {
            "target_id": "PO-2026-001", "params": {"new_date": "2026-12-26"}})
        self.assertEqual(status, 200)
        self.assertTrue(applied["ok"])

        status, reset = self.call("POST", "/api/reset", {})
        self.assertEqual(status, 200)
        self.assertIn("全重置", reset["message"])


if __name__ == "__main__":
    unittest.main()

"""决策表后端接口测试：demo/try 走 read、evaluate 走 config，
first/collect、中文命中解释、不可达/空洞 warning、体积上限，
以及试跑页改走接口（两份 HTML 同步、无本地写死判定）。"""

import copy
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import server  # noqa: E402
from ontology_os.auth import TokenRegistry  # noqa: E402
from ontology_os.decision_tables import DEMO_TABLE  # noqa: E402
from ontology_os.store import Store  # noqa: E402

TOKENS = {
    "viewer-tok": {"subject": "user:viewer", "role": "viewer"},
    "editor-tok": {"subject": "user:editor", "role": "editor"},
}
ROOT = Path(__file__).resolve().parent.parent


class DecisionTableApiCase(unittest.TestCase):
    def setUp(self):
        self._old = (server.STORE, server.AUTH, server.DEMO_MODE)
        server.STORE = Store()
        server.AUTH = TokenRegistry(TOKENS)
        server.DEMO_MODE = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server.STORE, server.AUTH, server.DEMO_MODE = self._old

    def req(self, method, path, body=None, token=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})})
        try:
            with urllib.request.urlopen(request) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


class TestDemoAndTry(DecisionTableApiCase):
    def test_demo_readable_by_viewer(self):
        status, data = self.req(
            "GET", "/api/decision-tables/demo", token="viewer-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["table"]["id"], "delay_escalation_table")
        self.assertIn("采购订单.延期天数 > 3", data["projection_zh"][0])
        self.assertEqual(data["warnings"], [])

    def test_try_first_with_chinese_explanation(self):
        status, data = self.req(
            "POST", "/api/decision-tables/try",
            {"context": {"order": {"delay_days": 5},
                         "supplier": {"tier": "A"}}},
            token="viewer-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["hit_rows"], ["r1"])
        self.assertEqual(data["results"], [{"action": "escalate"}])
        self.assertIn("命中行 r1", data["explanation_zh"])
        self.assertIn("供应商.等级 = 'A'", data["hits"][0]["projection_zh"])

    def test_try_collect_collects_all_hits(self):
        status, data = self.req(
            "POST", "/api/decision-tables/try",
            {"hit_policy": "collect",
             "context": {"order": {"delay_days": 9},
                         "supplier": {"tier": "A"}}},
            token="viewer-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["hit_rows"], ["r1", "r2", "r3"])
        self.assertEqual(len(data["hits"]), 3)

    def test_try_invalid_hit_policy_422(self):
        status, data = self.req(
            "POST", "/api/decision-tables/try",
            {"hit_policy": "unique",
             "context": {"order": {"delay_days": 5},
                         "supplier": {"tier": "A"}}},
            token="viewer-tok")
        self.assertEqual(status, 422)
        self.assertIn("hit_policy", data["error"])

    def test_try_requires_token(self):
        status, _ = self.req("POST", "/api/decision-tables/try", {})
        self.assertEqual(status, 401)


class TestEvaluate(DecisionTableApiCase):
    def test_viewer_denied_editor_allowed(self):
        body = {"table": DEMO_TABLE,
                "context": {"order": {"delay_days": 5},
                            "supplier": {"tier": "A"}}}
        status, _ = self.req(
            "POST", "/api/decision-tables/evaluate", body, token="viewer-tok")
        self.assertEqual(status, 403)
        status, data = self.req(
            "POST", "/api/decision-tables/evaluate", body, token="editor-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["hit_rows"], ["r1"])

    def test_hole_warning_and_no_hit(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"] = table["rows"][:2]  # 去掉兜底行 -> 空洞
        status, data = self.req(
            "POST", "/api/decision-tables/evaluate",
            {"table": table,
             "context": {"order": {"delay_days": 1},
                         "supplier": {"tier": "B"}}},
            token="editor-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["hit_rows"], [])
        self.assertTrue(any("空洞" in w for w in data["warnings"]))
        self.assertIn("空洞", data["explanation_zh"])

    def test_unreachable_row_warning(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"].insert(0, {"id": "r0", "conditions": ["", ""],
                                 "actions": ["watch"]})
        status, data = self.req(
            "POST", "/api/decision-tables/evaluate",
            {"table": table,
             "context": {"order": {"delay_days": 5},
                         "supplier": {"tier": "A"}}},
            token="editor-tok")
        self.assertEqual(status, 200)
        self.assertTrue(any("不可达" in w for w in data["warnings"]))

    def test_invalid_table_422(self):
        status, _ = self.req(
            "POST", "/api/decision-tables/evaluate",
            {"table": {"hit_policy": "first"}, "context": {}},
            token="editor-tok")
        self.assertEqual(status, 422)

    def test_oversize_table_422(self):
        table = copy.deepcopy(DEMO_TABLE)
        table["rows"] = [
            {"id": f"r{i}", "conditions": ["", ""], "actions": ["watch"]}
            for i in range(101)]
        status, data = self.req(
            "POST", "/api/decision-tables/evaluate",
            {"table": table, "context": {}}, token="editor-tok")
        self.assertEqual(status, 422)
        self.assertIn("100", data["error"])

    def test_context_limits_422(self):
        status, _ = self.req(
            "POST", "/api/decision-tables/evaluate",
            {"table": DEMO_TABLE,
             "context": {"order": {"delay_days": [5]}}},
            token="editor-tok")
        self.assertEqual(status, 422)


class TestTryPageUsesBackend(unittest.TestCase):
    def test_both_copies_in_sync_and_call_api(self):
        public = (ROOT / "frontend/public/decision-tables.html").read_text(
            encoding="utf-8")
        static = (ROOT / "ontology_os/static/decision-tables.html").read_text(
            encoding="utf-8")
        self.assertEqual(public, static)
        self.assertIn("/api/decision-tables/demo", public)
        self.assertIn("/api/decision-tables/try", public)
        # 不再有自包含的本地判定逻辑
        self.assertNotIn("d>3", public)
        self.assertNotIn("d > 3", public)


if __name__ == "__main__":
    unittest.main()

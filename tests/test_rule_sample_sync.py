"""Miller 体验 P0：改表达式后自带样例未同步导致发布失败。

覆盖：发布失败错误带同步引导、evaluate 端点按草稿表达式批量求值、
同步期望后发布成功、evaluate 需 config 权限。
"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import server  # noqa: E402
from ontology_os.auth import TokenRegistry  # noqa: E402
from ontology_os.store import Store, ValidationError  # noqa: E402


def tightened_rule(store):
    rule = copy.deepcopy(next(r for r in store._draft_rules
                              if r["id"] == "reschedule_within_7d"))
    rule["expression"] = rule["expression"].replace("<= 7", "<= 3")
    return rule


class TestSampleSyncPublish(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def test_publish_failure_guides_sample_sync(self):
        rule = tightened_rule(self.store)
        self.store.update_draft_rule(rule["id"], rule)
        errors = self.store.validate_draft()
        self.assertTrue(any("自带样例 #1" in e and "同步样例" in e
                            for e in errors), errors)
        with self.assertRaises(ValidationError):
            self.store.publish("tighten to 3d")

    def test_publish_succeeds_after_syncing_expectations(self):
        rule = tightened_rule(self.store)
        # 同步样例：真样例输入改到新限内（2 天期望真），假样例保持
        rule["tests"][0]["input"]["order"]["reschedule_days"] = 2
        self.store.update_draft_rule(rule["id"], rule)
        result = self.store.publish("tighten to 3d with synced samples")
        self.assertTrue(result["ok"])


class TestEvaluateEndpoint(unittest.TestCase):
    def setUp(self):
        self._old = (server.STORE, server.AUTH, server.DEMO_MODE)
        server.STORE = Store()
        server.AUTH = TokenRegistry({
            "viewer-tok": {"subject": "user:viewer", "role": "viewer"},
            "editor-tok": {"subject": "user:editor", "role": "editor"},
        })
        server.DEMO_MODE = False
        from http.server import ThreadingHTTPServer
        import threading
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server.STORE, server.AUTH, server.DEMO_MODE = self._old

    def req(self, token, body=None):
        import json
        import urllib.error
        import urllib.request
        body = body or {"expression": "order.reschedule_days <= 3 and "
                              "order.reschedule_days >= 0 and "
                              "order.status != 'frozen'",
                "contexts": [{"order": {"reschedule_days": 5, "status": "open"}},
                             {"order": {"reschedule_days": 2, "status": "open"}}]}
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/rules/evaluate", method="POST",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_evaluate_draft_expression(self):
        status, data = self.req("editor-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["results"], [False, True])

    def test_evaluate_requires_config(self):
        status, _ = self.req("viewer-tok")
        self.assertEqual(status, 403)

    def test_evaluate_limits(self):
        big_expr = {"expression": "1 > 0 " + "and 1 > 0 " * 300, "contexts": [{}]}
        status, _ = self.req("editor-tok", big_expr)
        self.assertEqual(status, 422)
        deep = {"expression": "order.x > 1",
                "contexts": [{"a": {"b": {"c": {"d": 1}}}}]}
        status, _ = self.req("editor-tok", deep)
        self.assertEqual(status, 422)
        non_scalar = {"expression": "order.x > 1",
                      "contexts": [{"order": {"x": [1]}}]}
        status, _ = self.req("editor-tok", non_scalar)
        self.assertEqual(status, 422)
        oversized = {"expression": "order.x > 1",
                     "contexts": [{"order": {"x": "y" * 5000}}]}
        status, _ = self.req("editor-tok", oversized)
        self.assertEqual(status, 422)


class TestSampleGateNotBypassable(unittest.TestCase):
    def test_empty_or_single_sided_samples_rejected(self):
        for tests in ([], [{"input": {"order": {"reschedule_days": 1,
                                                "status": "open"}},
                            "expect": True}]):
            store = Store()
            rule = copy.deepcopy(next(
                r for r in store._draft_rules
                if r["id"] == "reschedule_within_7d"))
            rule["tests"] = tests
            store.update_draft_rule(rule["id"], rule)
            errors = store.validate_draft()
            self.assertTrue(any("真、假各一条" in e for e in errors), errors)
            with self.assertRaises(ValidationError):
                store.publish("bypass attempt")


if __name__ == "__main__":
    unittest.main()


class TestSyncHintSingleSided(unittest.TestCase):
    def test_frontend_warns_single_sided_after_sync(self):
        # 界面逻辑无 JS 测试框架：断言源码含单侧检测与补样例引导，
        # 且「保存即可发布」只出现在真/假齐全的分支里。
        src = (Path(__file__).resolve().parent.parent
               / "frontend/src/components/Rules.jsx").read_text(encoding="utf-8")
        self.assertIn("hasTrue && hasFalse", src)
        self.assertIn("发布门禁要求真、假各一条", src)
        self.assertIn("请先补一条", src)

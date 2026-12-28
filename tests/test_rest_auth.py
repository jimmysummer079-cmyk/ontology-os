"""P0-1 鉴权测试：未授权/越权被拒留审计、actor 以身份为准、
health 不回 db_path、非回环无令牌拒绝启动、回环演示模式可跑。"""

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
from ontology_os.auth import (  # noqa: E402
    TokenRegistry, registry_from_env, resolve_startup_auth)
from ontology_os.store import Store  # noqa: E402

TOKENS = {
    "viewer-tok": {"subject": "user:viewer", "role": "viewer"},
    "operator-tok": {"subject": "user:operator", "role": "operator"},
    "editor-tok": {"subject": "user:editor", "role": "editor"},
    "admin-tok": {"subject": "user:admin", "role": "admin"},
}


class RestAuthCase(unittest.TestCase):
    def setUp(self):
        self._old = (server.STORE, server.AUTH, server.DEMO_MODE)
        server.STORE = Store()
        server.AUTH = TokenRegistry(TOKENS)
        server.DEMO_MODE = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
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


class TestUnauthorized(RestAuthCase):
    def test_no_token_write_endpoints_denied_and_audited(self):
        for method, path, body in [
                ("POST", "/api/actions/expedite_po", {"target_id": "PO-2026-001"}),
                ("POST", "/api/definitions/publish", {}),
                ("POST", "/api/definitions/rollback", {"version_id": 1}),
                ("POST", "/api/reset", {}),
                ("GET", "/api/objects", None),
                ("GET", "/api/audit", None)]:
            status, _ = self.req(method, path, body)
            self.assertEqual(status, 401, path)
        denied = [a for a in server.STORE.audit if a["outcome"] == "denied"]
        self.assertEqual(len(denied), 6)
        self.assertTrue(all(a["actor"] == "anonymous" for a in denied))

    def test_wrong_token_denied(self):
        status, _ = self.req("GET", "/api/objects", token="nope")
        self.assertEqual(status, 401)

    def test_health_public_without_db_path(self):
        status, data = self.req("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertNotIn("db_path", data)
        self.assertEqual(data["auth"], "token")


class TestRoleSeparation(RestAuthCase):
    def test_viewer_read_only(self):
        status, _ = self.req("GET", "/api/objects", token="viewer-tok")
        self.assertEqual(status, 200)
        status, _ = self.req("POST", "/api/actions/expedite_po",
                             {"target_id": "PO-2026-001"}, token="viewer-tok")
        self.assertEqual(status, 403)
        self.assertEqual(server.STORE.audit[-1]["outcome"], "denied")

    def test_operator_action_but_not_publish_or_reset(self):
        status, _ = self.req("POST", "/api/actions/expedite_po",
                             {"target_id": "PO-2026-001"}, token="operator-tok")
        self.assertEqual(status, 200)
        for path in ("/api/definitions/publish", "/api/reset"):
            status, _ = self.req("POST", path, {}, token="operator-tok")
            self.assertEqual(status, 403, path)

    def test_editor_config_but_not_publish(self):
        status, _ = self.req("POST", "/api/draft/rules",
                             {"rule": {"id": "r1", "expression": "1 > 0"}},
                             token="editor-tok")
        self.assertEqual(status, 200)
        status, _ = self.req("POST", "/api/definitions/publish", {},
                             token="editor-tok")
        self.assertEqual(status, 403)

    def test_admin_publish_reset_audit(self):
        status, _ = self.req("POST", "/api/definitions/publish", {},
                             token="admin-tok")
        self.assertEqual(status, 200)
        status, data = self.req("GET", "/api/audit", token="admin-tok")
        self.assertEqual(status, 200)
        status, _ = self.req("POST", "/api/reset", {}, token="admin-tok")
        self.assertEqual(status, 200)


class TestActorTrust(RestAuthCase):
    def test_forged_actor_ignored(self):
        status, data = self.req(
            "POST", "/api/actions/expedite_po",
            {"target_id": "PO-2026-001", "actor": "user:ceo"},
            token="operator-tok")
        self.assertEqual(status, 200)
        self.assertEqual(data["audit"]["actor"], "user:operator")
        self.assertEqual(server.STORE.audit[-1]["actor"], "user:operator")


class TestReviewFixes(RestAuthCase):
    def test_403_audit_records_real_subject(self):
        status, _ = self.req("POST", "/api/definitions/publish", {},
                             token="operator-tok")
        self.assertEqual(status, 403)
        self.assertEqual(server.STORE.audit[-1]["actor"], "user:operator")
        self.assertEqual(server.STORE.audit[-1]["outcome"], "denied")

    def test_draft_read_requires_config(self):
        status, _ = self.req("GET", "/api/draft", token="viewer-tok")
        self.assertEqual(status, 403)
        status, _ = self.req("GET", "/api/draft", token="editor-tok")
        self.assertEqual(status, 200)

    def test_demo_identity_rejected_from_non_loopback(self):
        server.DEMO_MODE = True
        handler = object.__new__(server.Handler)
        handler.client_address = ("203.0.113.9", 12345)
        handler.headers = {}
        from ontology_os.auth import AuthDenied
        with self.assertRaises(AuthDenied):
            handler._identity("read")
        handler.client_address = ("127.0.0.1", 12345)
        self.assertEqual(handler._identity("read").role, "admin")


class TestStartupGuard(unittest.TestCase):
    def test_non_loopback_without_tokens_refused(self):
        with self.assertRaises(SystemExit):
            resolve_startup_auth("0.0.0.0", TokenRegistry())

    def test_loopback_without_tokens_demo_mode(self):
        registry, demo = resolve_startup_auth("127.0.0.1", TokenRegistry())
        self.assertTrue(demo)

    def test_non_loopback_with_tokens_ok(self):
        registry, demo = resolve_startup_auth(
            "0.0.0.0", TokenRegistry(TOKENS))
        self.assertFalse(demo)

    def test_env_registry(self):
        registry = registry_from_env(
            {"ONTOLOGY_OS_TOKENS": json.dumps(TOKENS)})
        self.assertEqual(registry.authenticate("admin-tok").role, "admin")
        single = registry_from_env({"ONTOLOGY_OS_TOKEN": "solo"})
        self.assertEqual(single.authenticate("solo").role, "admin")


if __name__ == "__main__":
    unittest.main()

"""图谱首屏折叠 + 演示场景日期明示。

图谱默认只显示对象与链接，规则/动作折叠成计数标记点击展开
（前端源码断言 + 构建产物由 build-frontend 同步）；
场景日期从种子定义，经 /api/health 暴露，界面顶部明示。
"""

import json
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import server  # noqa: E402
from ontology_os.store import Store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class TestGraphFoldDefaults(unittest.TestCase):
    def test_rules_actions_folded_by_default_with_badge(self):
        graph = (ROOT / "frontend/src/components/Graph.jsx").read_text(
            encoding="utf-8")
        self.assertIn("useState(false)", graph)
        self.assertIn("expandedAttach", graph)
        self.assertIn("attach-badge", graph)
        self.assertIn("规则 ×", graph)
        self.assertIn("动作 ×", graph)
        # 工具栏保留全部展开入口，规则/动作不被藏没
        self.assertIn("展开全部规则节点", graph)
        self.assertIn("展开全部动作节点", graph)


class TestScenarioDate(unittest.TestCase):
    def test_store_reads_scenario_date_from_seed(self):
        store = Store()
        self.assertEqual(store.scenario_date, "2026-12-28")
        store.close()

    def test_health_exposes_scenario_date_and_ui_shows_it(self):
        old = (server.STORE, server.AUTH, server.DEMO_MODE)
        server.STORE = Store()
        server.DEMO_MODE = True
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/health") as resp:
                data = json.loads(resp.read())
            self.assertEqual(data["scenario_date"], "2026-12-28")
        finally:
            httpd.shutdown()
            httpd.server_close()
            server.STORE, server.AUTH, server.DEMO_MODE = old
        app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
        self.assertIn("演示场景日期", app)
        self.assertIn("scenario_date", app)


if __name__ == "__main__":
    unittest.main()

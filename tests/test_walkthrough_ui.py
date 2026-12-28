"""内嵌走查引导界面测试：五步顺序、跳过/重开、构建产物。

走查是 React 组件（frontend/src/components/Walkthrough.jsx），构建产物
随仓库分发在 ontology_os/static/。这里断言：五步依次覆盖工作台处置
→ 对象浏览器 → 货在哪 → 问数 → 审计且切到对应页签，逐步提示含
上一步/下一步/完成，跳过与完成写入 localStorage 不再自动弹出，
App 顶部有「5分钟走查」重开入口，构建产物里真的有这些文案。
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parent.parent
COMPONENT = REPO / "frontend" / "src" / "components" / "Walkthrough.jsx"
APP = REPO / "frontend" / "src" / "App.jsx"
STYLES = REPO / "frontend" / "src" / "styles.css"
STATIC = REPO / "ontology_os" / "static"

# 工单顺序：(步骤标题, 对应页签 id)
STEPS = [("工作台处置", "work"), ("对象浏览器", "objects"),
         ("货在哪", "cargo"), ("问数", "ask"), ("审计日志", "audit")]
UI_LABELS = ["5分钟走查", "跳过走查", "上一步", "下一步", "完成走查"]


class TestWalkthroughSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = COMPONENT.read_text(encoding="utf-8")

    def test_five_steps_in_order_with_tabs(self):
        positions = []
        for title, tab in STEPS:
            self.assertIn(f"title: '{title}'", self.source)
            self.assertIn(f"tab: '{tab}'", self.source)
            positions.append(self.source.index(f"title: '{title}'"))
        self.assertEqual(positions, sorted(positions),
                         "五步顺序应为工作台处置→对象浏览器→货在哪→问数→审计")
        # 每步切到对应页签，并给逐步提示（正文 + 试一试）
        self.assertIn("onGo(WALKTHROUGH_STEPS[next].tab)", self.source)
        self.assertEqual(self.source.count("tryIt:"), len(STEPS))

    def test_skip_finish_and_reopen(self):
        for label in UI_LABELS:
            self.assertIn(label, self.source)
        # 跳过/完成都记忆，首次无记录才自动打开
        self.assertIn("ontology-os.walkthrough.v1", self.source)
        self.assertIn("close('skipped')", self.source)
        self.assertIn("close('done')", self.source)
        self.assertIn("if (!readSaved()) start()", self.source)
        # Esc 可跳过；openSignal 递增可重开
        self.assertIn("'Escape'", self.source)
        self.assertIn("openSignal > 0", self.source)

    def test_app_mounts_walkthrough_with_reopen_button(self):
        source = APP.read_text(encoding="utf-8")
        self.assertIn("import Walkthrough", source)
        self.assertIn("<Walkthrough onGo={setTab}", source)
        self.assertIn("5分钟走查", source)
        self.assertIn("setWalkthroughSignal", source)

    def test_styles_present(self):
        styles = STYLES.read_text(encoding="utf-8")
        for cls in (".walkthrough {", ".walkthrough-progress",
                    ".walkthrough-dot.active"):
            self.assertIn(cls, styles)


class TestBuiltStaticBundle(unittest.TestCase):
    def test_index_assets_exist_and_bundle_has_walkthrough(self):
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        assets = re.findall(r"/static/(assets/[^\"']+)", index)
        self.assertTrue(assets, "index.html 应引用构建资产")
        bundle = ""
        for asset in assets:
            path = STATIC / asset
            self.assertTrue(path.is_file(), f"构建资产缺失：{asset}")
            if asset.endswith(".js"):
                bundle += path.read_text(encoding="utf-8")
        for label in UI_LABELS + [title for title, _ in STEPS]:
            self.assertIn(label, bundle,
                          f"构建产物缺走查文案「{label}」，需 make build-frontend")
        self.assertIn("ontology-os.walkthrough.v1", bundle)


if __name__ == "__main__":
    unittest.main()

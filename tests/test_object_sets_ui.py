"""对象集用户面界面测试：源码组件、构建产物与服务端托管。

界面是 React 组件（frontend/src/components/ObjectSets.jsx），构建产物
随仓库分发在 ontology_os/static/，演示克隆即跑不依赖 Node。
这里断言三件事：组件含列表/新建/预览/预检/批量执行入口、App 已挂
「对象集」页签、构建产物里真的有这些文案且 index 引用的资产存在。
后端 API 行为本身在 tests/test_object_sets.py 覆盖。
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parent.parent
COMPONENT = REPO / "frontend" / "src" / "components" / "ObjectSets.jsx"
APP = REPO / "frontend" / "src" / "App.jsx"
STATIC = REPO / "ontology_os" / "static"

UI_LABELS = ["对象集", "新建对象集", "预览命中", "批量预检", "批量执行",
             "部分成功", "保存对象集"]


class TestObjectSetsUiSource(unittest.TestCase):
    def test_component_has_all_entry_points(self):
        source = COMPONENT.read_text(encoding="utf-8")
        for label in UI_LABELS:
            self.assertIn(label, source)
        # 界面必须真的调后端 API，不是静态展示页
        for endpoint in ("/api/object-sets", "/api/object-sets/preview",
                         "/batch-action"):
            self.assertIn(endpoint, source)
        self.assertIn("dry_run: true", source)   # 预检
        self.assertIn("dry_run: false", source)  # 执行

    def test_app_mounts_object_sets_tab(self):
        source = APP.read_text(encoding="utf-8")
        self.assertIn("ObjectSets", source)
        self.assertIn("label: '对象集'", source)
        self.assertIn("group: '用户面'", source)


class TestBuiltStaticBundle(unittest.TestCase):
    def test_index_assets_exist_and_bundle_has_ui(self):
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        assets = re.findall(r"/static/(assets/[^\"']+)", index)
        self.assertTrue(assets, "index.html 应引用构建资产")
        bundle = ""
        for asset in assets:
            path = STATIC / asset
            self.assertTrue(path.is_file(), f"构建资产缺失：{asset}")
            if asset.endswith(".js"):
                bundle += path.read_text(encoding="utf-8")
        for label in UI_LABELS:
            self.assertIn(label, bundle,
                          f"构建产物缺界面文案「{label}」，需 make build-frontend")


if __name__ == "__main__":
    unittest.main()

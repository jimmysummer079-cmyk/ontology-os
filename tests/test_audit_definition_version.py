"""审计记录绑定定义版本测试。

每条审计（成功/被规则拒绝/鉴权拒绝/CSV 导入/调拨草稿）都绑定写入
当时的已发布定义版本 definition_version；发布/回滚后新审计绑新版，
历史记录不回填。迁移前的旧记录版本为 None，界面显示「—」、CSV
导出为空。前端源码含「定义版本」列（静态产物待 make build-frontend
重建后同步，见 Audit.jsx）。
"""

import csv
import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os.store import ActionRejected, Store  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def csv_rows(text):
    return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))


class TestAuditBindsPublishedVersion(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.assertEqual(self.store.published_version_id, 1)

    def test_applied_rejected_and_denied_bind_current_version(self):
        result = self.store.apply_action("expedite_po", "PO-2026-001", {},
                                         "alice")
        self.assertEqual(result["audit"]["definition_version"], 1)
        with self.assertRaises(ActionRejected):
            # PO-2026-003 已冻结，改期被规则拒绝
            self.store.apply_action("reschedule_po", "PO-2026-003",
                                    {"new_promise_date": "2027-01-10"},
                                    "bob")
        self.store.record_denied("mallory", "GET /api/audit", "/api/audit",
                                 "无权限")
        self.assertEqual(
            [(a["outcome"], a["definition_version"])
             for a in self.store.audit],
            [("applied", 1), ("rejected", 1), ("denied", 1)])

    def test_publish_and_rollback_rebind_new_audit_only(self):
        self.store.apply_action("expedite_po", "PO-2026-001", {}, "alice")
        published = self.store.publish("审计版本绑定测试发布")
        self.assertEqual(published["published_version_id"], 2)
        self.store.apply_action("expedite_po", "PO-2026-001", {}, "alice")
        self.store.rollback(1)
        self.store.apply_action("expedite_po", "PO-2026-001", {}, "alice")
        # 历史记录保持写入当时版本，不回填、不篡改
        self.assertEqual([a["definition_version"]
                          for a in self.store.audit], [1, 2, 1])

    def test_csv_import_and_transfer_draft_bind_version(self):
        self.store.import_csv(
            "supplier",
            "供应商编码,供应商名称,tier,contact\nSUP-009,新供应商,A,王五\n",
            actor="importer")
        draft = self.store.create_transfer_draft("MAT-001", "WH-DG",
                                                 "WH-SZ", 10)
        self.assertEqual(draft["audit"]["definition_version"], 1)
        self.assertEqual(
            [(a["action"], a["definition_version"])
             for a in self.store.audit],
            [("csv_import", 1), ("create_transfer_draft", 1)])

    def test_audit_csv_has_definition_version_column(self):
        self.store.apply_action("expedite_po", "PO-2026-001", {}, "alice")
        self.store.publish("审计版本绑定测试发布")
        with self.assertRaises(ActionRejected):
            self.store.apply_action("reschedule_po", "PO-2026-003",
                                    {"new_promise_date": "2027-01-10"},
                                    "bob")
        rows = csv_rows(self.store.audit_csv())
        self.assertEqual([r["definition_version"] for r in rows],
                         ["1", "2"])


class TestLegacyAuditMigration(unittest.TestCase):
    def test_old_db_without_column_migrates_and_legacy_row_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "ontology.db")
            # 造一个迁移前的旧库：audit 表没有 definition_version 列，
            # 且已有一条历史审计
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE audit ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, "
                "actor TEXT NOT NULL, action TEXT NOT NULL, "
                "target TEXT NOT NULL, outcome TEXT NOT NULL, "
                "changes_json TEXT NOT NULL, rule_ref TEXT, "
                "message TEXT NOT NULL DEFAULT '')")
            conn.execute(
                "INSERT INTO audit(at, actor, action, target, outcome, "
                "changes_json, rule_ref, message) VALUES"
                "('2026-12-01T00:00:00+00:00', 'legacy', 'expedite_po', "
                "'PO-2026-001', 'applied', '{}', NULL, '迁移前旧记录')")
            conn.commit()
            conn.close()

            store = Store(db)  # 打开即迁移补列并灌种子 v1
            try:
                columns = {row[1] for row in store.db.conn.execute(
                    "PRAGMA table_info(audit)")}
                self.assertIn("definition_version", columns)
                legacy = store.audit[0]
                self.assertEqual(legacy["actor"], "legacy")
                # 旧记录版本未知：API 数据为 None（界面显示「—」）
                self.assertIsNone(legacy["definition_version"])
                store.apply_action("expedite_po", "PO-2026-001", {},
                                   "alice")
                rows = csv_rows(store.audit_csv())
                # CSV：旧记录该列为空，新记录为当时版本，不臆造
                self.assertEqual([r["definition_version"] for r in rows],
                                 ["", "1"])
            finally:
                store.close()

    def test_version_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "ontology.db")
            store = Store(db)
            store.publish("审计版本绑定测试发布")
            store.apply_action("expedite_po", "PO-2026-001", {}, "alice")
            store.close()
            reopened = Store(db)
            try:
                self.assertEqual(reopened.audit[-1]["definition_version"],
                                 2)
            finally:
                reopened.close()


class TestAuditUiSource(unittest.TestCase):
    def test_audit_component_shows_definition_version(self):
        source = (REPO / "frontend" / "src" / "components"
                  / "Audit.jsx").read_text(encoding="utf-8")
        self.assertIn("定义版本", source)
        self.assertIn("definition_version", source)
        # 旧记录无版本时显示占位符而非空白/undefined
        self.assertIn("'—'", source)


if __name__ == "__main__":
    unittest.main()

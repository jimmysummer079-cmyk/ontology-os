"""SQLite 持久化层（MVP，架构设计 §8：元模型注册表起步用 SQLite）。

设计取舍（有意偏离架构选型，克隆一条命令启动优先）：
  - 后端只用 Python 标准库（sqlite3 + http.server），不引入 FastAPI 等必填
    依赖；zen-engine 仍为可选规则引擎。企业版再按 §8 把连接串切 PG，
    本模块的表结构与 Store 接口保持不变。
  - 定义版本是不可变快照（definition_versions 一行一版，ontology/rules
    各存一份 JSON）；发布/回滚只是切 meta 里的 published_version_id 指针
    （§4.3），不改历史行。
  - 草稿单独存 meta 两行（draft_ontology_json / draft_rules_json），不进
    definition_versions：草稿是可变工作副本、不是版本，这样版本表里
    每一行都可回滚，语义干净。配置编辑只改草稿，运行时只读已发布版。
  - 对象实例按 (type_id, pk) 存 JSON 文档；edits 是动作的字段级变更叠加
    记录，audit 是全量留痕（含被规则拒绝的动作，拒绝不写 edits）。
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS definition_versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,
    note          TEXT NOT NULL DEFAULT '',
    ontology_json TEXT NOT NULL,
    rules_json    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS objects (
    type_id   TEXT NOT NULL,
    pk        TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (type_id, pk)
);
CREATE TABLE IF NOT EXISTS allocations (
    po_no TEXT NOT NULL,
    so_no TEXT NOT NULL,
    PRIMARY KEY (po_no, so_no)
);
CREATE TABLE IF NOT EXISTS edits (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    action       TEXT NOT NULL,
    target       TEXT NOT NULL,
    actor        TEXT NOT NULL,
    changes_json TEXT NOT NULL,
    rule_ref     TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    seq                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                 TEXT NOT NULL,
    actor              TEXT NOT NULL,
    action             TEXT NOT NULL,
    target             TEXT NOT NULL,
    outcome            TEXT NOT NULL,
    changes_json       TEXT NOT NULL,
    rule_ref           TEXT,
    message            TEXT NOT NULL DEFAULT '',
    definition_version INTEGER
);
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key          TEXT PRIMARY KEY,
    fingerprint  TEXT NOT NULL,
    result_json  TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS object_sets (
    id              TEXT PRIMARY KEY,
    definition_json TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL DEFAULT ''
);
"""

TABLES = ("meta", "definition_versions", "objects", "allocations",
          "edits", "audit", "idempotency_keys", "object_sets")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Database:
    """单连接 SQLite 封装。线程安全由 Store 的锁保证（check_same_thread=False
    只是允许 ThreadingHTTPServer 的工作线程共用这一条连接）。"""

    def __init__(self, path=None):
        # path 为 None / ":memory:" -> 内存库（测试与 Store() 无参构造）；
        # 否则文件库，父目录自动创建（serve 默认 ./data/ontology.db）。
        self.is_memory = path is None or str(path) == ":memory:"
        self.path = ":memory:" if self.is_memory else str(Path(path).expanduser())
        if not self.is_memory:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if not self.is_memory:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._migrate_audit_definition_version()
        self.conn.commit()

    def _migrate_audit_definition_version(self):
        """旧库 audit 表没有 definition_version 列时补上（可空）。

        审计记录绑定写入当时的已发布定义版本；迁移前的历史记录无从
        追溯当时版本，保持 NULL（界面/CSV 显示为空），不回填、不篡改。
        """
        columns = {row["name"] for row in
                   self.conn.execute("PRAGMA table_info(audit)")}
        if "definition_version" not in columns:
            self.conn.execute(
                "ALTER TABLE audit ADD COLUMN definition_version INTEGER")

    @property
    def kind(self):
        return "memory" if self.is_memory else "file"

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------ meta
    def meta_get(self, key, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key, value):
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ------------------------------------------------------------ 种子/重置
    def is_initialized(self):
        return self.meta_get("published_version_id") is not None

    def seed(self, ontology, rules, seed_data, note="样例定义 v1（examples/supply-chain）"):
        """首次启动灌种子：发布版 v1 + 草稿副本 + 对象/allocations。"""
        with self.conn:
            return self._seed_locked(ontology, rules, seed_data, note)

    def _seed_locked(self, ontology, rules, seed_data, note):
        version_id = self._insert_version(ontology, rules, note)
        self._set_published_and_draft(version_id, ontology, rules)
        for type_id, objs in seed_data["objects"].items():
            ot = next((o for o in ontology["object_types"] if o["id"] == type_id), None)
            pk_field = ot["primary_key"] if ot else "id"
            for obj in objs:
                self.conn.execute(
                    "INSERT OR REPLACE INTO objects(type_id, pk, data_json) "
                    "VALUES(?, ?, ?)",
                    (type_id, str(obj[pk_field]), _dump(obj)))
        for alloc in seed_data.get("allocations", []):
            self.conn.execute(
                "INSERT OR IGNORE INTO allocations(po_no, so_no) VALUES(?, ?)",
                (alloc["po_no"], alloc["so_no"]))
        return version_id

    def reset(self, ontology, rules, seed_data):
        """全重置单事务：清表 + 重新 seed，任一步失败整体回滚，
        不留空库中间态（P0-4）。"""
        with self.conn:
            for table in TABLES:
                self.conn.execute(f"DELETE FROM {table}")
            self.conn.execute(
                "DELETE FROM sqlite_sequence WHERE name IN "
                "('definition_versions', 'edits', 'audit')")
            return self._seed_locked(
                ontology, rules, seed_data,
                "样例定义 v1（examples/supply-chain）")


    # ------------------------------------------------------------ 幂等键
    def get_idempotency(self, key):
        row = self.conn.execute(
            "SELECT fingerprint, result_json FROM idempotency_keys "
            "WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        return {"fingerprint": row["fingerprint"],
                "result": json.loads(row["result_json"])}

    def insert_idempotency(self, key, fingerprint, result):
        self.conn.execute(
            "INSERT INTO idempotency_keys(key, fingerprint, result_json, "
            "created_at) VALUES(?, ?, ?, ?)",
            (key, fingerprint, _dump(result), now_iso()))

    # ------------------------------------------------------------ 定义版本
    def _insert_version(self, ontology, rules, note):
        cur = self.conn.execute(
            "INSERT INTO definition_versions(created_at, note, ontology_json, rules_json) "
            "VALUES(?, ?, ?, ?)",
            (now_iso(), note or "", _dump(ontology), _dump(rules)))
        return cur.lastrowid

    def _set_published_and_draft(self, version_id, ontology, rules):
        self.meta_set("published_version_id", str(version_id))
        self.meta_set("draft_ontology_json", _dump(ontology))
        self.meta_set("draft_rules_json", _dump(rules))

    def published_version_id(self):
        raw = self.meta_get("published_version_id")
        return int(raw) if raw is not None else None

    def list_versions(self):
        rows = self.conn.execute(
            "SELECT id, created_at, note FROM definition_versions ORDER BY id").fetchall()
        return [{"id": r["id"], "created_at": r["created_at"], "note": r["note"]}
                for r in rows]

    def get_version(self, version_id):
        row = self.conn.execute(
            "SELECT * FROM definition_versions WHERE id=?", (version_id,)).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "created_at": row["created_at"], "note": row["note"],
                "ontology": json.loads(row["ontology_json"]),
                "rules": json.loads(row["rules_json"])}

    def load_published(self):
        version = self.get_version(self.published_version_id())
        return version["ontology"], version["rules"]

    def load_draft(self):
        return (json.loads(self.meta_get("draft_ontology_json")),
                json.loads(self.meta_get("draft_rules_json")))

    def save_draft(self, ontology, rules):
        with self.conn:
            self.meta_set("draft_ontology_json", _dump(ontology))
            self.meta_set("draft_rules_json", _dump(rules))

    def publish(self, ontology, rules, note):
        """草稿快照为新版本 + 切发布指针 + 草稿重置为新版副本（一个事务）。"""
        with self.conn:
            version_id = self._insert_version(ontology, rules, note)
            self._set_published_and_draft(version_id, ontology, rules)
        return version_id

    def rollback(self, version_id):
        """发布指针切回历史版本 + 草稿重置为该版本副本；edits/审计不动（§4.3）。"""
        version = self.get_version(version_id)
        if version is None:
            return None
        with self.conn:
            self._set_published_and_draft(version_id, version["ontology"], version["rules"])
        return version

    # ------------------------------------------------------------ 对象/分配
    def load_objects(self):
        objects = {}
        for row in self.conn.execute(
                "SELECT type_id, data_json FROM objects ORDER BY type_id, pk"):
            objects.setdefault(row["type_id"], []).append(json.loads(row["data_json"]))
        return objects

    def upsert_object(self, type_id, pk, obj):
        self.conn.execute(
            "INSERT INTO objects(type_id, pk, data_json) VALUES(?, ?, ?) "
            "ON CONFLICT(type_id, pk) DO UPDATE SET data_json=excluded.data_json",
            (type_id, str(pk), _dump(obj)))

    def load_allocations(self):
        return [{"po_no": r["po_no"], "so_no": r["so_no"]} for r in self.conn.execute(
            "SELECT po_no, so_no FROM allocations ORDER BY po_no, so_no")]

    # ------------------------------------------------------------ edits/审计
    def insert_edit(self, at, action, target, actor, changes, rule_ref):
        cur = self.conn.execute(
            "INSERT INTO edits(at, action, target, actor, changes_json, rule_ref) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (at, action, target, actor, _dump(changes), rule_ref))
        return cur.lastrowid

    def load_edits(self):
        return [{"id": r["id"], "at": r["at"], "action": r["action"],
                 "target": r["target"], "actor": r["actor"],
                 "changes": json.loads(r["changes_json"]), "rule_ref": r["rule_ref"]}
                for r in self.conn.execute("SELECT * FROM edits ORDER BY id")]

    def insert_audit(self, at, actor, action, target, outcome, changes, rule_ref,
                     message, definition_version=None):
        cur = self.conn.execute(
            "INSERT INTO audit(at, actor, action, target, outcome, changes_json, "
            "rule_ref, message, definition_version) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (at, actor, action, target, outcome, _dump(changes), rule_ref,
             message, definition_version))
        return cur.lastrowid

    def load_audit(self):
        return [{"seq": r["seq"], "at": r["at"], "actor": r["actor"],
                 "action": r["action"], "target": r["target"], "outcome": r["outcome"],
                 "changes": json.loads(r["changes_json"]), "rule_ref": r["rule_ref"],
                 "message": r["message"],
                 "definition_version": r["definition_version"]}
                for r in self.conn.execute("SELECT * FROM audit ORDER BY seq")]

    # ------------------------------------------------------------ 对象集
    # 保存的是定义（dynamic 过滤 / static 主键列表），不是命中快照：
    # 求值永远按当前对象数据走，见 ontology_os/object_sets.py。
    @staticmethod
    def _object_set_row(row):
        definition = json.loads(row["definition_json"])
        definition.update({"created_at": row["created_at"],
                           "updated_at": row["updated_at"],
                           "created_by": row["created_by"]})
        return definition

    def list_object_sets(self):
        return [self._object_set_row(r) for r in self.conn.execute(
            "SELECT * FROM object_sets ORDER BY id")]

    def get_object_set(self, set_id):
        row = self.conn.execute(
            "SELECT * FROM object_sets WHERE id=?", (set_id,)).fetchone()
        return self._object_set_row(row) if row else None

    def insert_object_set(self, definition, actor):
        at = now_iso()
        with self.conn:
            self.conn.execute(
                "INSERT INTO object_sets(id, definition_json, created_at, "
                "updated_at, created_by) VALUES(?, ?, ?, ?, ?)",
                (definition["id"], _dump(definition), at, at, actor or ""))
        return self.get_object_set(definition["id"])

    def update_object_set(self, definition):
        with self.conn:
            cur = self.conn.execute(
                "UPDATE object_sets SET definition_json=?, updated_at=? "
                "WHERE id=?",
                (_dump(definition), now_iso(), definition["id"]))
        return self.get_object_set(definition["id"]) if cur.rowcount else None

    def delete_object_set(self, set_id):
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM object_sets WHERE id=?", (set_id,))
        return cur.rowcount > 0

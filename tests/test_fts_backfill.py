"""Startup repair of the derived index, using only synthetic legacy databases."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from contextlib import closing
import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore


ACCOUNT = "a" * 64
SUBJECT = "b" * 64
NOW = 1_800_000_000_000
SCOPE = {"accountScope": ACCOUNT, "chatKey": "wechat:group:123"}


class FtsBackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "legacy.sqlite3"
        # This old fact schema has neither FTS nor the later vector_blob column.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE memories(
                id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
                subject_id TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL,
                content TEXT NOT NULL, norm_content TEXT NOT NULL, slot TEXT,
                value_norm TEXT NOT NULL, importance REAL NOT NULL, confidence REAL NOT NULL,
                observed_at INTEGER NOT NULL, created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                supersedes TEXT, generation INTEGER NOT NULL, model TEXT,
                dimension INTEGER, vector TEXT)""")
            db.execute("""CREATE TABLE sources(account TEXT NOT NULL, chat TEXT NOT NULL,
                source_id TEXT NOT NULL, subject_id TEXT NOT NULL, kind TEXT NOT NULL,
                norm_content TEXT NOT NULL, memory_id TEXT NOT NULL REFERENCES memories(id),
                PRIMARY KEY(account,chat,source_id,subject_id,kind,norm_content))""")
            for rowid, mid, account, active, content in (
                (41, "legacy-current", ACCOUNT, 1, "用户喜欢 alpine climbing"),
                (97, "legacy-history", ACCOUNT, 0, "用户以前喜欢 mountain climbing"),
                (123, "legacy-foreign", "c" * 64, 1, "其他用户喜欢 alpine climbing"),
            ):
                db.execute("""INSERT INTO memories(rowid,id,account,chat,subject_id,subject,kind,
                    content,norm_content,value_norm,importance,confidence,
                    observed_at,created_at,updated_at,active,generation)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (rowid, mid, account, SCOPE["chatKey"], SUBJECT, "用户", "fact",
                     content, content.casefold(), content.casefold(), .7, .9,
                     NOW, NOW, NOW, active, 0))
                db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?)",
                           (account, SCOPE["chatKey"], "source-" + mid, SUBJECT,
                            "fact", content.casefold(), mid))

    def open_store(self):
        store = MemoryStore(self.path, now=lambda: NOW)
        self.addCleanup(store.close)
        return store

    def index_rows(self, store):
        return [tuple(row) for row in store._db.execute(
            "SELECT rowid,content FROM memory_fts ORDER BY rowid")]

    def test_pre_fts_facts_are_backfilled_with_their_original_rowids(self):
        store = self.open_store()
        self.assertTrue(store._has_fts)
        expected = [tuple(row) for row in store._db.execute(
            "SELECT rowid,content FROM memories ORDER BY rowid")]
        self.assertEqual(self.index_rows(store), expected)
        self.assertEqual(store._db.execute("SELECT count(*) FROM source_records").fetchone()[0], 0)
        self.assertEqual([row[0] for row in store._db.execute(
            "SELECT rowid FROM memory_fts WHERE memory_fts MATCH '\"mountain climbing\"'")], [97])
        result = store.recall({**SCOPE, "subjectIds": [SUBJECT], "query": "alpine climbing"})
        self.assertEqual([row["id"] for row in result["items"]], ["legacy-current"])
        store.close()
        reopened = self.open_store()
        self.assertEqual(self.index_rows(reopened), expected)

    def test_partial_index_is_repaired_idempotently_after_each_startup(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(content, tokenize='trigram')")
            db.execute("INSERT INTO memory_fts(rowid,content) SELECT rowid,content FROM memories WHERE rowid=41")
        store = self.open_store()
        expected = self.index_rows(store)
        self.assertEqual([row[0] for row in expected], [41, 97, 123])
        store._db.execute("DELETE FROM memory_fts WHERE rowid=97")
        store._db.commit()
        store.close()
        reopened = self.open_store()
        self.assertEqual(self.index_rows(reopened), expected)
        reopened.close()
        self.assertEqual(self.index_rows(self.open_store()), expected)

    def test_unavailable_fts_retains_lexical_fallback(self):
        class NoFtsConnection(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                if sql.startswith("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts"):
                    raise sqlite3.OperationalError("no such module: fts5")
                return super().execute(sql, *args, **kwargs)

        module = importlib.import_module("core.memory.MemoryStore")
        connect = sqlite3.connect
        with patch.object(module.sqlite3, "connect", side_effect=lambda *a, **kw:
                          connect(*a, factory=NoFtsConnection, **kw)):
            store = self.open_store()
        self.assertFalse(store._has_fts)
        result = store.recall({**SCOPE, "subjectIds": [SUBJECT], "query": "alpine climbing"})
        self.assertEqual([row["id"] for row in result["items"]], ["legacy-current"])


if __name__ == "__main__":
    unittest.main()

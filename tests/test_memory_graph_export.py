"""The live graph reads synthetic temp files and never refreshes/writes state."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.memory.GrowthMemory import migrate
from core.memory.MemoryGraphExport import MemoryGraphUnavailable, export_memory_graph
from core.memory.MemoryStore import MemoryStore

A, S, CHAT = "a" * 64, "b" * 64, "wechat:private:123"
NOW = 1761609600000


class MemoryGraphExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="memory-graph-")
        self.path = Path(self.tmp.name) / "memory.sqlite3"
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.scope = {"accountScope": A, "chatKey": CHAT, "expectedGeneration": 0}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def enable_growth(self):
        # The explicit growth migrator supports in-memory synthetic targets.
        # Copy only that empty synthetic schema into this test's temp database.
        seed = MemoryStore(":memory:", now=lambda: NOW)
        try:
            migrate(seed, synthetic=True)
            seed._db.backup(self.store._db)
        finally:
            seed.close()

    def remember(self, n, *, role="user", kind="preference", content="用户偏好简洁回复",
                 text="我平时喜欢简洁回复。", slot="reply_style", emotion=None, chat=CHAT):
        source_id = f"{n:064x}"
        item = {"subjectId": S, "subject": "Synthetic member", "kind": kind,
                "content": content, "claimText": text, "slot": slot,
                "importance": .7, "confidence": .9, "sourceIds": [source_id]}
        if emotion is not None:
            item["emotion"] = {"label": "sad", "valence": -.7, "arousal": .6,
                               "dominance": .3, "intensity": .8, "confidence": .9,
                               "evidenceText": "我很难过。", "sourceId": source_id}
        result = self.store.remember({**self.scope, "chatKey": chat, "requestId": str(n),
                                     "items": [item], "sourceRecords": [
                                         {"subjectId": S, "sourceId": source_id, "text": text,
                                          "role": role, "observedAt": NOW}]})
        self.assertEqual(result["stored"], 1)
        return result["memoryIds"][0], source_id

    def test_exports_facts_both_source_roles_growth_heads_and_derived_channels(self):
        self.enable_growth()
        preference, user_source = self.remember(1)
        event, assistant_source = self.remember(2, role="assistant", kind="event",
                                               content="Synthetic assistant event", text="Synthetic assistant event.", slot=None)
        affect, _ = self.remember(3, kind="event", content="用户记录情绪", text="我很难过。", slot=None, emotion=True)
        data = json.loads(json.dumps(export_memory_graph(self.path)))
        self.assertEqual((data["format"], data["version"], data["readOnly"]), ("memory-graph-live", 1, True))
        self.assertNotIn("snapshot", data)
        facts = {f["id"]: f for f in data["facts"]}
        self.assertEqual(set(facts), {preference, event, affect})
        self.assertEqual(facts[preference]["content"], "用户偏好简洁回复")
        self.assertTrue(facts[preference]["hasEvidence"])
        self.assertEqual(facts[preference]["topicKey"], "field:reply_style")
        sources = {s["sourceId"]: s for s in data["sources"]}
        self.assertEqual(sources[user_source]["role"], "user")
        self.assertEqual(sources[assistant_source]["role"], "assistant")
        self.assertEqual(sources[assistant_source]["memoryIds"], [event])
        self.assertTrue(data["availability"]["growth"])
        self.assertTrue(data["growth"])
        self.assertTrue(any(preference in row["memoryIds"] and row["state"] in {"adopted", "context_supported"}
                            for row in data["growth"]))
        channels = {row["channel"]: row for row in data["channels"]}
        self.assertEqual(set(channels["fact"]["memoryIds"]), set(facts))
        self.assertIn(preference, channels["gist"]["memoryIds"])
        self.assertEqual(channels["affect"]["memoryIds"], [affect])
        self.assertTrue(all(c["derived"] and c["mode"] == "derived_membership" for c in channels.values()))
        self.assertFalse(data["availability"]["channelActivity"])
        self.assertIn("runtime activity", data["channelExplanation"])

    def test_reads_new_wal_commits_without_instantiating_or_writing_store(self):
        self.enable_growth()
        self.remember(1)
        before = list(self.store._db.iterdump())
        before_files = {p.name: p.read_bytes() for p in self.path.parent.iterdir() if p.is_file()}
        with patch.object(MemoryStore, "__init__", side_effect=AssertionError("read path constructed a store")):
            first = export_memory_graph(self.path)
            export_memory_graph(self.path)
        self.assertEqual(before, list(self.store._db.iterdump()))
        self.assertEqual(before_files, {p.name: p.read_bytes() for p in self.path.parent.iterdir() if p.is_file()})
        self.remember(2, kind="event", content="A new stored event", text="A new stored event.", slot=None)
        second = export_memory_graph(self.path)
        self.assertEqual(len(first["facts"]), 1)
        self.assertEqual(len(second["facts"]), 2)
        self.assertNotIn("snapshot", first)
        self.assertNotIn("snapshot", second)

    def test_closed_store_exports_without_creating_sqlite_sidecars(self):
        memory_id, _ = self.remember(1)
        self.store.close()
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        self.assertEqual(set(before), {self.path.name})
        with patch("core.memory.MemoryGraphExport.sqlite3.connect", wraps=sqlite3.connect) as opened:
            for _ in range(2):
                data = export_memory_graph(self.path)
                self.assertEqual([f["id"] for f in data["facts"]], [memory_id])
                self.assertNotIn("snapshot", data)
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.path.parent.iterdir()})
        self.assertEqual([call.args[0] for call in opened.call_args_list],
                         [self.path.as_uri() + "?mode=ro&immutable=1"] * 2)

    def test_read_only_open_failure_exports_labelled_offline_snapshot(self):
        checkpointed, _ = self.remember(1)
        self.store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.remember(2, kind="event", content="Only in WAL", text="Only in WAL.", slot=None)
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir() if p.is_file()}
        connect = sqlite3.connect

        def fail_read_only(database, **kwargs):
            if "immutable=1" not in database:
                raise sqlite3.OperationalError("unable to open database file")
            return connect(database, **kwargs)

        with patch("core.memory.MemoryGraphExport.sqlite3.connect", side_effect=fail_read_only) as opened:
            data = export_memory_graph(self.path)
        self.assertEqual([call.args[0] for call in opened.call_args_list],
                         [self.path.as_uri() + "?mode=ro", self.path.as_uri() + "?mode=ro&immutable=1"])
        self.assertEqual(data["snapshot"], {"offline": True, "reason": "read_only_open_or_query_failed"})
        self.assertEqual([f["id"] for f in data["facts"]], [checkpointed])
        self.assertTrue(data["readOnly"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.path.parent.iterdir() if p.is_file()})

    def test_first_query_failure_closes_read_only_connection_before_fallback(self):
        memory_id, _ = self.remember(1)
        self.store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connect = sqlite3.connect
        failed = []

        class FailedQueryConnection(sqlite3.Connection):
            closed = False

            def execute(self, sql, *args, **kwargs):
                if sql.startswith("SELECT name FROM sqlite_master"):
                    raise sqlite3.OperationalError("attempt to write a readonly database")
                return super().execute(sql, *args, **kwargs)

            def close(self):
                self.closed = True
                return super().close()

        def fail_first_query(database, **kwargs):
            if "immutable=1" in database:
                self.assertTrue(failed[0].closed)
                return connect(database, **kwargs)
            db = connect(database, factory=FailedQueryConnection, **kwargs)
            failed.append(db)
            return db

        with patch("core.memory.MemoryGraphExport.sqlite3.connect", side_effect=fail_first_query) as opened:
            data = export_memory_graph(self.path)
        self.assertEqual(opened.call_count, 2)
        self.assertTrue(failed[0].closed)
        self.assertTrue(data["snapshot"]["offline"])
        self.assertEqual([f["id"] for f in data["facts"]], [memory_id])

    def test_missing_shm_in_read_only_wal_directory_uses_offline_snapshot(self):
        checkpointed, _ = self.remember(1)
        self.store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.remember(2, kind="event", content="Only in WAL", text="Only in WAL.", slot=None)
        # Work on a copy: never unlink an open writer's shared-memory file.
        directory = Path(self.tmp.name) / "read-only-wal"
        directory.mkdir()
        target = directory / self.path.name
        for suffix in ("", "-wal", "-shm"):
            shutil.copyfile(str(self.path) + suffix, str(target) + suffix)
        Path(str(target) + "-shm").unlink()
        before = {p.name: p.read_bytes() for p in directory.iterdir()}
        permissions = directory.stat().st_mode
        try:
            directory.chmod(0o555)
            probe = directory / "permission-probe"
            try:
                probe.touch()
            except PermissionError:
                pass
            else:
                probe.unlink()
                self.skipTest("directory chmod is ineffective (for example, running as root)")
            data = export_memory_graph(target)
            self.assertTrue(data["snapshot"]["offline"])
            self.assertEqual([f["id"] for f in data["facts"]], [checkpointed])
            self.assertEqual(before, {p.name: p.read_bytes() for p in directory.iterdir()})
            self.assertFalse(Path(str(target) + "-shm").exists())
        finally:
            directory.chmod(permissions)

    def test_later_export_error_does_not_retry_immutable(self):
        with patch("core.memory.MemoryGraphExport.sqlite3.connect", wraps=sqlite3.connect) as opened:
            with patch("core.memory.MemoryGraphExport._export_snapshot",
                       side_effect=sqlite3.OperationalError("later query failed")):
                with self.assertRaises(MemoryGraphUnavailable):
                    export_memory_graph(self.path)
        self.assertEqual(opened.call_count, 1)
        self.assertNotIn("immutable", opened.call_args.args[0])

    def test_missing_canonical_schema_does_not_retry_immutable(self):
        target = Path(self.tmp.name) / "empty.sqlite3"
        sqlite3.connect(target).close()
        with patch("core.memory.MemoryGraphExport.sqlite3.connect", wraps=sqlite3.connect) as opened:
            with self.assertRaisesRegex(MemoryGraphUnavailable, "memory_schema_unavailable"):
                export_memory_graph(target)
        self.assertEqual(opened.call_count, 1)

    def test_missing_optional_growth_and_legacy_role_do_not_migrate(self):
        self.remember(1)
        self.store._db.execute("ALTER TABLE source_records DROP COLUMN role")
        self.store._db.commit()
        before = list(self.store._db.iterdump())
        data = export_memory_graph(self.path)
        self.assertFalse(data["availability"]["growth"])
        self.assertEqual(data["growth"], [])
        self.assertEqual(data["sources"][0]["role"], "unknown")
        self.assertEqual(before, list(self.store._db.iterdump()))

    def test_missing_database_is_not_created_and_incompatible_database_is_not_migrated(self):
        missing = Path(self.tmp.name) / "missing" / "memory.sqlite3"
        with self.assertRaises(MemoryGraphUnavailable):
            export_memory_graph(missing)
        self.assertFalse(missing.parent.exists())
        incompatible = Path(self.tmp.name) / "not-sqlite.db"
        incompatible.write_text("synthetic incompatible database", encoding='utf-8')
        with self.assertRaises(MemoryGraphUnavailable):
            export_memory_graph(incompatible)
        self.assertEqual(incompatible.read_text(encoding='utf-8'), "synthetic incompatible database")

    def test_source_identity_is_scoped_and_revoked_records_do_not_reappear(self):
        one, source_id = self.remember(1)
        two, _ = self.remember(1, role="assistant", kind="event", content="Another chat event",
                               text="Another chat event.", slot=None, chat="wechat:private:456")
        data = export_memory_graph(self.path)
        self.assertEqual({(s["chatKey"], s["role"], tuple(s["memoryIds"])) for s in data["sources"]},
                         {(CHAT, "user", (one,)), ("wechat:private:456", "assistant", (two,))})
        self.store.revoke_source({**self.scope, "subjectId": S, "sourceId": source_id})
        data = export_memory_graph(self.path)
        self.assertEqual([f["id"] for f in data["facts"]], [two])
        self.assertEqual(len(data["sources"]), 1)
        self.assertEqual(data["sources"][0]["chatKey"], "wechat:private:456")

    def test_export_uses_latest_stored_growth_version_without_refresh(self):
        self.enable_growth()
        self.remember(1)
        heads = export_memory_graph(self.path)["growth"]
        self.assertTrue(heads)
        row = self.store._db.execute("SELECT * FROM growth_versions WHERE claim_id=?", (heads[0]["id"],)).fetchone()
        values = dict(row)
        values.update(version=row["version"] + 1, state="disputed", score=0)
        self.store._db.execute("INSERT INTO growth_versions VALUES (" + ",".join("?" for _ in row) + ")", tuple(values.values()))
        self.store._db.commit()
        before = list(self.store._db.iterdump())
        latest = next(g for g in export_memory_graph(self.path)["growth"] if g["id"] == row["claim_id"])
        self.assertEqual((latest["version"], latest["state"]), (row["version"] + 1, "disputed"))
        self.assertEqual(before, list(self.store._db.iterdump()))

    def test_unbacked_legacy_fact_preserves_missing_evidence_without_inventing_source(self):
        result = self.store.remember({**self.scope, "requestId": "legacy", "items": [
            {"subjectId": S, "subject": "Synthetic", "kind": "event", "content": "Legacy event",
             "sourceIds": ["legacy-source-id"]}]})
        data = export_memory_graph(self.path)
        self.assertEqual(data["facts"][0]["id"], result["memoryIds"][0])
        self.assertFalse(data["facts"][0]["hasEvidence"])
        self.assertEqual(data["facts"][0]["sourceIds"], ["legacy-source-id"])
        self.assertEqual(data["sources"], [])

    def test_malformed_cross_scope_links_cannot_export_source_text_or_growth_fact_links(self):
        self.enable_growth()
        one, _ = self.remember(1)
        two, _ = self.remember(2, kind="event", content="Another chat event", text="Another chat event.",
                               slot=None, chat="wechat:private:456")
        rogue = "f" * 64
        # The FK protects memory IDs; the exporter also checks the link's scope.
        self.store._db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?)", ("c" * 64, CHAT, rogue, S, "event", "rogue", one))
        self.store._db.execute("INSERT INTO source_records(account,chat,subject_id,source_id,text,observed_at,created_at) VALUES(?,?,?,?,?,?,?)",
                               ("c" * 64, CHAT, S, rogue, "ROGUE SOURCE SENTINEL", NOW, NOW))
        event = self.store._db.execute("SELECT event_id FROM growth_events WHERE chat=? LIMIT 1", (CHAT,)).fetchone()[0]
        self.store._db.execute("INSERT INTO growth_refs(event_id,memory_id,source_id) VALUES(?,?,?)", (event, two, rogue))
        self.store._db.commit()
        data = export_memory_graph(self.path)
        self.assertNotIn("ROGUE SOURCE SENTINEL", json.dumps(data))
        self.assertTrue(data["growth"])
        self.assertTrue(all(two not in row["memoryIds"] for row in data["growth"] if row["chatKey"] == CHAT))


if __name__ == "__main__":
    unittest.main()

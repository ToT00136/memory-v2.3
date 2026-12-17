"""health() must report real PRAGMA user_version; synthetic DBs only."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.memory.MemoryStore import MemoryStore, SCHEMA_VERSION


def _disk_user_version(db):
    con = sqlite3.connect(str(db))
    try:
        return int(con.execute("PRAGMA user_version").fetchone()[0])
    finally:
        con.close()


def _set_disk_user_version(db, value):
    con = sqlite3.connect(str(db))
    try:
        con.execute(f"PRAGMA user_version={int(value)}")
        con.commit()
    finally:
        con.close()


class HealthSchemaVersionTests(unittest.TestCase):
    def test_new_store_sets_user_version_and_health_matches(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            store = MemoryStore(str(db))
            try:
                health = store.health()
                self.assertEqual(health["schemaVersion"], SCHEMA_VERSION)
                self.assertEqual(health["schemaVersionExpected"], SCHEMA_VERSION)
                self.assertFalse(health["schemaVersionMismatch"])
                self.assertNotIn("tableRows", health)
                self.assertIn("emptyFeatureTables", health)
                self.assertIn("featureTableStatus", health)
                for group in ("perspectives", "reflection", "emotion"):
                    self.assertTrue(health["featureTableStatus"][group]["empty"])
                self.assertNotIn("memory_inertia_events", health["featureTableStatus"]["inertia"]["missing"])
                self.assertIn("tableRows", store.health(diagnostics=True))
            finally:
                store.close()
            self.assertEqual(_disk_user_version(db), SCHEMA_VERSION)

    def test_health_flags_mismatch_when_user_version_diverges(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            store = MemoryStore(str(db))
            try:
                store._db.execute("PRAGMA user_version=0")
                store._db.commit()
                health = store.health()
                self.assertEqual(health["schemaVersion"], 0)
                self.assertTrue(health["schemaVersionMismatch"])
            finally:
                store.close()

    def test_newer_schema_is_never_downgraded(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            MemoryStore(str(db)).close()
            newer = SCHEMA_VERSION + 1
            _set_disk_user_version(db, newer)
            store = MemoryStore(str(db))
            try:
                health = store.health()
                self.assertEqual(health["schemaVersion"], newer)
                self.assertTrue(health["schemaVersionMismatch"])
                self.assertEqual(health["schemaState"], "newer")
            finally:
                store.close()
            self.assertEqual(_disk_user_version(db), newer)

    def test_legacy_zero_is_reported_then_upgraded_after_migration(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            MemoryStore(str(db)).close()
            _set_disk_user_version(db, 0)
            store = MemoryStore(str(db))
            try:
                health = store.health()
                self.assertEqual(health["schemaVersionAtOpen"], 0)
                self.assertEqual(health["schemaState"], "legacy-upgraded")
                self.assertEqual(health["schemaVersion"], SCHEMA_VERSION)
            finally:
                store.close()
            self.assertEqual(_disk_user_version(db), SCHEMA_VERSION)
            store = MemoryStore(str(db))
            try:
                self.assertEqual(store.health()["schemaState"], "current")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
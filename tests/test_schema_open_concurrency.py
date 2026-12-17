"""Schema migration/open regressions; disposable SQLite files, no services."""

import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.utf8_io import popen_utf8
from core.memory.MemoryStore import MemoryStore

SCOPE = {'accountScope': 'a' * 64, 'chatKey': 'wechat:private:123'}


class CountingEmbedder:
    name = 'synthetic'
    dimension = 2

    def __init__(self, before_encode=None):
        self.calls = 0
        self.before_encode = before_encode

    def encode(self, texts):
        self.calls += 1
        if self.before_encode:
            self.before_encode()
        return [[1., 0.] for _ in texts]


WRITER = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('BEGIN IMMEDIATE')
print('locked', flush=True)
sys.stdin.readline()
db.commit()
db.close()
"""


class SchemaOpenConcurrencyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'synthetic.sqlite3'
        self.store = MemoryStore(self.path, now=lambda: 1800000000000)
        self.addCleanup(self.store.close)

    def writer(self):
        child = popen_utf8([sys.executable, '-c', WRITER, str(self.path)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        def cleanup():
            if child.poll() is None:
                child.stdin.write('\n')
                child.stdin.flush()
            child.communicate(timeout=10)
        self.addCleanup(cleanup)
        self.assertEqual(child.stdout.readline().strip(), 'locked')
        return child

    def downgrade_index(self):
        self.store._db.execute('DROP INDEX memories_active_fact')
        self.store._db.execute('CREATE UNIQUE INDEX memories_active_fact ON memories(account,chat,subject_id,kind,norm_content) WHERE active=1')
        self.store._db.commit()

    def downgrade_shared_source_schema(self):
        self.store.remember(self.remember_body())
        db = self.store._db
        for column in ('subject', 'slot', 'content'):
            db.execute('ALTER TABLE memory_source_support DROP COLUMN ' + column)
        db.execute('DROP TABLE perspective_memory_tombstones')
        db.execute('CREATE TRIGGER revoke_source_record_after_source_delete AFTER DELETE ON sources '
                   'BEGIN DELETE FROM source_records WHERE source_id=OLD.source_id; END')
        db.commit()
        return dict(db.execute('SELECT * FROM memory_source_support').fetchone())

    def release_after_retry(self, child):
        release = threading.Timer(.25, lambda: (child.stdin.write('\n'), child.stdin.flush()))
        release.start()
        self.addCleanup(release.join)

    def remember_body(self):
        return {**SCOPE, 'requestId': 'synthetic-write', 'expectedGeneration': 0,
            'sourceRecords': [{'subjectId': 'b' * 64, 'sourceId': 'c' * 64,
                'text': 'synthetic mountain walk', 'role': 'user', 'observedAt': 1800000000000}],
            'items': [{'subjectId': 'b' * 64, 'subject': 'synthetic', 'kind': 'event',
                'content': 'synthetic mountain walk', 'sourceIds': ['c' * 64]}]}

    def test_current_schema_is_read_only_even_while_peer_has_write_lock(self):
        self.writer()
        db = self.store._db
        version = db.execute('PRAGMA schema_version').fetchone()[0]
        statements = []
        db.set_trace_callback(statements.append)
        try:
            self.store._init_perspective_schema()
            self.store._init_perspective_schema()
        finally:
            db.set_trace_callback(None)
        self.assertEqual(db.execute('PRAGMA schema_version').fetchone()[0], version)
        self.assertFalse(db.in_transaction)
        self.assertFalse(any(sql.lstrip().upper().startswith(('CREATE', 'DROP', 'ALTER', 'BEGIN', 'SAVEPOINT'))
                             for sql in statements), statements)

    def test_shared_source_migration_preserves_support_and_then_is_read_only(self):
        original = self.downgrade_shared_source_schema()
        db = self.store._db
        self.store._init_perspective_schema()
        support = dict(db.execute('SELECT * FROM memory_source_support').fetchone())
        self.assertEqual(support, {**original, 'subject': None, 'slot': None, 'content': None})
        self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                        "AND name='perspective_memory_tombstones'").fetchone())
        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' "
                                    "AND name='revoke_source_record_after_source_delete'").fetchone())
        version = db.execute('PRAGMA schema_version').fetchone()[0]
        self.writer()
        statements = []
        db.set_trace_callback(statements.append)
        try:
            self.store._init_perspective_schema()
        finally:
            db.set_trace_callback(None)
        self.assertEqual(db.execute('PRAGMA schema_version').fetchone()[0], version)
        self.assertFalse(db.in_transaction)
        self.assertFalse(any(sql.lstrip().upper().startswith(('CREATE', 'DROP', 'ALTER', 'BEGIN', 'SAVEPOINT'))
                             for sql in statements), statements)

    def test_failed_shared_source_migration_rolls_back_all_schema_changes(self):
        original = self.downgrade_shared_source_schema()
        db = self.store._db
        version = db.execute('PRAGMA schema_version').fetchone()[0]
        # Refuse a later step after the trigger removal and tombstone creation.
        db.set_authorizer(lambda action, *args: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_ALTER_TABLE else sqlite3.SQLITE_OK)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                self.store._init_perspective_schema()
        finally:
            db.set_authorizer(None)
        self.assertEqual(db.execute('PRAGMA schema_version').fetchone()[0], version)
        self.assertEqual(dict(db.execute('SELECT * FROM memory_source_support').fetchone()), original)
        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                    "AND name='perspective_memory_tombstones'").fetchone())
        self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' "
                                       "AND name='revoke_source_record_after_source_delete'").fetchone())
        self.assertFalse(db.in_transaction)
        self.store._init_perspective_schema()
        self.assertEqual(dict(db.execute('SELECT * FROM memory_source_support').fetchone()),
                         {**original, 'subject': None, 'slot': None, 'content': None})

    def test_plain_reopens_preserve_schema_version(self):
        version = self.store._db.execute('PRAGMA schema_version').fetchone()[0]
        for _ in range(3):
            peer = MemoryStore(self.path)
            try:
                self.assertEqual(peer._db.execute('PRAGMA schema_version').fetchone()[0], version)
            finally:
                peer.close()

    def test_plain_current_store_opens_while_peer_holds_writer_lock(self):
        self.store.remember(self.remember_body())
        self.writer()
        peer = MemoryStore(self.path, now=lambda: 1800000000000)
        try:
            self.assertEqual(peer._db.execute('SELECT count(*) FROM memories').fetchone()[0], 1)
            self.assertTrue(peer._has_fts)
            self.assertFalse(peer._db.in_transaction)
        finally:
            peer.close()

    def test_migration_waits_for_writer_then_uses_immediate_transaction(self):
        self.downgrade_index()
        child = self.writer()
        self.release_after_retry(child)
        statements = []
        self.store._db.set_trace_callback(statements.append)
        try:
            self.store._init_perspective_schema()
        finally:
            self.store._db.set_trace_callback(None)
        sql = self.store._db.execute("SELECT sql FROM sqlite_master WHERE name='memories_active_fact'").fetchone()[0]
        self.assertIn('perspective', sql)
        first_ddl = next(i for i, statement in enumerate(statements) if statement.startswith('DROP INDEX'))
        self.assertIn('BEGIN IMMEDIATE', statements[:first_ddl])
        self.assertFalse(self.store._db.in_transaction)
        self.assertEqual(self.store._db.execute('PRAGMA busy_timeout').fetchone()[0], 15000)

    def test_busy_retry_is_bounded_and_restores_timeout(self):
        self.writer()
        db = self.store._db
        db.execute('PRAGMA busy_timeout=812')
        started = time.monotonic()
        with self.assertRaisesRegex(sqlite3.OperationalError, 'schema migration busy: timed out'):
            self.store._begin_schema_migration(timeout=.15)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(db.execute('PRAGMA busy_timeout').fetchone()[0], 812)
        self.assertFalse(db.in_transaction)

    def test_migration_rejects_caller_transaction_without_rolling_it_back(self):
        self.downgrade_index()
        db = self.store._db
        db.execute("INSERT INTO scopes(account,chat) VALUES('synthetic','synthetic')")
        with self.assertRaisesRegex(sqlite3.OperationalError, 'idle store transaction'):
            self.store._init_perspective_schema()
        self.assertTrue(db.in_transaction)
        self.assertEqual(db.execute("SELECT count(*) FROM scopes WHERE account='synthetic'").fetchone()[0], 1)
        db.rollback()

    def test_remember_retries_each_writer_admission_without_reencoding_or_replaying(self):
        for phase in ('preflight', 'commit'):
            with self.subTest(phase=phase):
                if phase == 'preflight':
                    self.release_after_retry(self.writer())
                def contend():
                    if phase == 'commit':
                        self.release_after_retry(self.writer())
                embedder = CountingEmbedder(contend)
                self.store.embedder = embedder
                body = self.remember_body()
                body['requestId'] += '-' + phase
                statements = []
                self.store._db.set_trace_callback(statements.append)
                try:
                    response = self.store.remember(body)
                finally:
                    self.store._db.set_trace_callback(None)
                self.assertTrue(response['ok'])
                self.assertEqual(len(response['memoryIds']), 1)
                self.assertGreater(statements.count('BEGIN IMMEDIATE'), 2)
                self.assertEqual(self.store.remember(body), response)
                self.assertEqual(embedder.calls, 1)
                self.assertFalse(self.store._db.in_transaction)
                self.assertEqual(self.store._db.execute('PRAGMA busy_timeout').fetchone()[0], 15000)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM requests').fetchone()[0], 2)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0], 1)

    def test_write_admission_timeout_is_bounded_without_starting_transaction(self):
        self.writer()
        db = self.store._db
        started = time.monotonic()
        with self.assertRaisesRegex(sqlite3.OperationalError, 'memory write busy: timed out'):
            self.store._begin_immediate_with_retry(timeout=.15)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(db.execute('PRAGMA busy_timeout').fetchone()[0], 15000)
        self.assertFalse(db.in_transaction)

    def test_nonbusy_write_admission_errors_propagate_without_retry(self):
        db = self.store._db
        db.execute('PRAGMA query_only=ON')
        statements = []
        db.set_trace_callback(statements.append)
        try:
            with self.assertRaisesRegex(sqlite3.OperationalError, 'readonly'):
                self.store._begin_immediate_with_retry(timeout=.15)
        finally:
            db.set_trace_callback(None)
            db.execute('PRAGMA query_only=OFF')
        self.assertEqual(statements.count('BEGIN IMMEDIATE'), 1)
        self.assertEqual(db.execute('PRAGMA busy_timeout').fetchone()[0], 15000)
        self.assertFalse(db.in_transaction)


if __name__ == '__main__':
    unittest.main()

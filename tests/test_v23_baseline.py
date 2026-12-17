"""Synthetic migration invariants; no network, accounts, or model assets."""
import pathlib
import sqlite3
from contextlib import closing
import tempfile
import unittest

from core.memory.MemoryStore import MemoryStore


class MigrationBaselineTests(unittest.TestCase):
    def test_consistent_backup_preserves_revocation_and_generation(self):
        test_data = pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data'
        test_data.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=test_data) as tmp:
            store = MemoryStore(str(pathlib.Path(tmp) / 'source.sqlite3'))
            scope = {'accountScope': 'a' * 64, 'chatKey': 'wechat:private:90001'}
            subject, source = 'b' * 64, 'c' * 64
            try:
                saved = store.remember({**scope, 'requestId': 'synthetic-baseline', 'expectedGeneration': 0,
                    'items': [{'subjectId': subject, 'subject': '合成项目', 'kind': 'fact',
                               'content': '合成项目采用本地检索', 'sourceIds': [source]}]})
                revoked = store.revoke_source({**scope, 'subjectId': subject, 'sourceId': source,
                                              'expectedGeneration': saved['generation']})
                with closing(sqlite3.connect(str(pathlib.Path(tmp) / 'backup.sqlite3'))) as dest:
                    store._db.backup(dest)
                restored = MemoryStore(str(pathlib.Path(tmp) / 'backup.sqlite3'))
                try:
                    status = restored.source_status({**scope, 'subjectId': subject, 'sourceIds': [source]})
                    self.assertEqual(status['generation'], revoked['generation'])
                    self.assertEqual(status['revokedSourceIds'], [source])
                    self.assertEqual(restored.recall({**scope, 'query': '合成项目'})['items'], [])
                finally:
                    restored.close()
            finally:
                store.close()

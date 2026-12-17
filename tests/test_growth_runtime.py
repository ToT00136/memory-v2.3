"""The local validation reader must share Store metadata without migrating it."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from core.memory.MemoryStore import MemoryStore

ROOT = Path(__file__).resolve().parents[1]
A, S, CHAT = 'a' * 64, 'b' * 64, 'wechat:private:123'


class GrowthRuntimeTests(unittest.TestCase):
    def test_existing_reader_validates_unicode_history_without_optional_backends(self):
        parent = ROOT / 'runtime/test-data'
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'state/weflow').mkdir(parents=True)
            (root / 'state/memory-token.txt').write_text('synthetic-token', encoding='utf-8')
            (root / 'state/weflow/active-account.json').write_text(json.dumps({'id': A}), encoding='utf-8')
            cfg = {'memory': {'enabled': True, 'growth': {'enabled': True}},
                   'wechat': {'whitelist': {'private': ['123']}}}
            (root / 'config/wechatagent.json').write_text(json.dumps(cfg), encoding='utf-8')
            db = root / 'state/memory/memory.sqlite3'
            store = MemoryStore(db)
            try:
                request = {'accountScope': A, 'chatKey': CHAT, 'expectedGeneration': 0}
                def save(n, content, **extra):
                    return store.remember({**request, 'requestId': str(n), 'items': [{
                        'subjectId': S, 'subject': '用户', 'kind': 'preference', 'slot': 'reply_style',
                        'content': content, 'sourceIds': [str(n) * 64], **extra}],
                        'sourceRecords': [{'subjectId': S, 'sourceId': str(n) * 64,
                                           'text': content, 'observedAt': store.now()}]})
                first = save(1, '用户偏好简洁回复')
                save(2, '用户偏好详细回复', supersedes=first['memoryIds'][0])
                schema = [tuple(row) for row in store._db.execute('SELECT sql FROM sqlite_master ORDER BY name')]
            finally:
                store.close()
            body = {**request, 'subjectIds': [S], 'memoryIds': first['memoryIds'],
                    'includeSuperseded': True, 'query': '以前的回复习惯'}
            payload = json.dumps(body, ensure_ascii=False)
            signature = hmac.new(b'synthetic-token', ('growth/producer/v1\0' + payload).encode(), hashlib.sha256).hexdigest()
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'core/memory/GrowthRuntime.py'),
                                     '--database', str(db), '--action', 'facts_validate'],
                                    input=json.dumps({'payload': payload, 'authentication': signature}, ensure_ascii=False),
                                    encoding='utf-8', capture_output=True,
                                    env={**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'ascii'})
            self.assertEqual(result.returncode, 0, result.stderr)
            checked = json.loads(result.stdout)
            self.assertTrue(checked['ok'])
            self.assertFalse(checked['stale'])
            self.assertEqual(checked['items'][0]['status'], 'superseded')
            self.assertEqual(checked['items'][0]['content'], '用户偏好简洁回复')
            # Opening the lightweight reader does not initialize optional schema.
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(schema, list(connection.execute('SELECT sql FROM sqlite_master ORDER BY name')))

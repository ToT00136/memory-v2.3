"""Read-only viewer HTTP boundary tests; all stores live in a temp directory.

Requests exercise the real handler through an in-memory socket substitute. No
listening socket, HTTP client, credentials, or running service is needed.
"""
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.memory.MemoryStore import MemoryStore
from core.memory.GrowthMemory import migrate
from services.MemoryGraphService import (Handler, MemoryGraphApplication,
                                        resolve_db_path)


HOST = '127.0.0.1:5033'
ACCOUNT = 'a' * 64
SUBJECT = 'b' * 64
CHAT = 'wechat:private:123'
NOW = 1793664000000


class InMemorySocket:
    def __init__(self, request):
        self.request = io.BytesIO(request)
        self.output = bytearray()

    def makefile(self, mode, *args):
        return self.request

    def sendall(self, data):
        self.output.extend(data)


class MemoryGraphServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='memory-graph-service-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / 'memory.sqlite3'
        self.store = MemoryStore(self.db, now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.app = MemoryGraphApplication(self.db)

    def put(self, number, role='user'):
        source = f'{number:064x}'
        content = ('I study the Rust language.' if number == 1
                   else f'Conversation event number {number}.')
        result = self.store.remember({
            'accountScope': ACCOUNT, 'chatKey': CHAT,
            'requestId': f'viewer-fixture-{number}', 'expectedGeneration': 0,
            'items': [{'subjectId': SUBJECT, 'subject': 'Temp member',
                       'kind': 'fact' if role == 'user' else 'event',
                       'content': content, 'sourceIds': [source]}],
            'sourceRecords': [{'subjectId': SUBJECT, 'sourceId': source,
                               'text': content, 'role': role,
                               'observedAt': NOW}],
        })
        self.assertEqual(result['stored'], 1, result)
        return result['memoryIds'][0]

    def request(self, method='GET', target='/memory/graph', **headers):
        return self.app.response(method, target, {'Host': HOST, **headers}, HOST)

    def store_snapshot(self):
        return (tuple(self.store._db.iterdump()), self.db.read_bytes(),
                self.db.stat().st_mtime_ns, self.store._db.total_changes)

    def test_get_preserves_roles_and_reads_next_committed_store_state(self):
        first = self.put(1)
        assistant = self.put(2, 'assistant')
        before = self.store_snapshot()
        with mock.patch('core.memory.MemoryStore.MemoryStore',
                        side_effect=AssertionError('viewer initialized a store')):
            for _ in range(2):
                status, headers, raw = self.request()
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-store')
                payload = json.loads(raw)
                self.assertEqual(payload['format'], 'memory-graph-live')
                self.assertIs(payload['readOnly'], True)
                self.assertEqual({f['id'] for f in payload['facts']}, {first, assistant})
                self.assertEqual({s['role'] for s in payload['sources']},
                                 {'user', 'assistant'})
                self.assertTrue(payload['channels'])
                self.assertFalse(payload['availability']['channelActivity'])
                self.assertEqual(headers['Content-Length'], str(len(raw)))
        self.assertEqual(self.store_snapshot(), before)
        newest = self.put(3)
        status, _, raw = self.request()
        self.assertEqual(status, 200)
        self.assertIn(newest, {f['id'] for f in json.loads(raw)['facts']})

    def test_handler_serves_live_json_without_a_network_socket(self):
        memory_id = self.put(1)
        sock = InMemorySocket(f'GET /memory/graph HTTP/1.1\r\nHost: {HOST}\r\n\r\n'.encode())
        Handler(sock, ('127.0.0.1', 12345),
                SimpleNamespace(server_port=5033, app=self.app))
        head, raw = bytes(sock.output).split(b'\r\n\r\n', 1)
        self.assertTrue(head.startswith(b'HTTP/1.0 200 '), head)
        self.assertIn(b'Cache-Control: no-store', head)
        self.assertEqual(json.loads(raw)['facts'][0]['id'], memory_id)

    def test_get_closed_store_creates_no_sqlite_sidecars(self):
        memory_id = self.put(1)
        self.store.close()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        self.assertEqual(set(before), {self.db.name})
        for _ in range(3):
            sock = InMemorySocket(f'GET /memory/graph HTTP/1.1\r\nHost: {HOST}\r\n\r\n'.encode())
            Handler(sock, ('127.0.0.1', 12345),
                    SimpleNamespace(server_port=5033, app=self.app))
            head, raw = bytes(sock.output).split(b'\r\n\r\n', 1)
            self.assertTrue(head.startswith(b'HTTP/1.0 200 '), head)
            payload = json.loads(raw)
            self.assertEqual([f['id'] for f in payload['facts']], [memory_id])
            self.assertNotIn('snapshot', payload)
            self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_endpoint_includes_stored_growth_and_all_derived_channels_without_writes(self):
        # Growth schema creation is deliberately restricted by production code;
        # prepare it in an explicit in-memory synthetic store, then copy into
        # this test's temporary database before any viewer request.
        seed = MemoryStore(':memory:', now=lambda: NOW)
        try:
            migrate(seed, synthetic=True)
            seed._db.backup(self.store._db)
        finally:
            seed.close()
        scope = {'accountScope': ACCOUNT, 'chatKey': CHAT,
                 'expectedGeneration': 0}
        preference = self.store.remember({
            **scope, 'requestId': 'growth-preference',
            'items': [{'subjectId': SUBJECT, 'subject': 'Temp member',
                       'kind': 'preference', 'slot': 'reply_style',
                       'content': '用户偏好简洁回复', 'claimText': '我平时喜欢简洁回复。',
                       'importance': .7, 'confidence': .9,
                       'sourceIds': ['1' * 64]}],
            'sourceRecords': [{'subjectId': SUBJECT, 'sourceId': '1' * 64,
                               'text': '我平时喜欢简洁回复。', 'role': 'user',
                               'observedAt': NOW}],
        })['memoryIds'][0]
        assistant = self.put(2, 'assistant')
        affect = self.store.remember({
            **scope, 'requestId': 'growth-affect',
            'items': [{'subjectId': SUBJECT, 'subject': 'Temp member',
                       'kind': 'event', 'content': '用户记录情绪',
                       'claimText': '我很难过。', 'sourceIds': ['3' * 64],
                       'emotion': {'label': 'sad', 'valence': -.7,
                                   'arousal': .6, 'dominance': .3,
                                   'intensity': .8, 'confidence': .9,
                                   'evidenceText': '我很难过。',
                                   'sourceId': '3' * 64}}],
            'sourceRecords': [{'subjectId': SUBJECT, 'sourceId': '3' * 64,
                               'text': '我很难过。', 'role': 'user',
                               'observedAt': NOW}],
        })['memoryIds'][0]
        stored_heads = {(r['claim_id'], r['version'], r['state'])
                        for r in self.store._db.execute(
                            'SELECT v.* FROM growth_versions v WHERE version='
                            '(SELECT MAX(n.version) FROM growth_versions n '
                            'WHERE n.claim_id=v.claim_id)')}
        self.assertTrue(stored_heads)
        before = self.store_snapshot()
        status, _, raw = self.request()
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual({(r['id'], r['version'], r['state'])
                          for r in payload['growth']}, stored_heads)
        self.assertTrue(payload['availability']['growth'])
        self.assertEqual({s['role'] for s in payload['sources']},
                         {'user', 'assistant'})
        channels = {r['channel']: r for r in payload['channels']}
        self.assertEqual(set(channels['fact']['memoryIds']),
                         {preference, assistant, affect})
        self.assertIn(preference, channels['gist']['memoryIds'])
        self.assertEqual(channels['affect']['memoryIds'], [affect])
        self.assertTrue(all(r['derived'] for r in channels.values()))
        self.assertFalse(payload['availability']['channelActivity'])
        self.assertEqual(self.store_snapshot(), before)

    def test_mutations_and_cross_origin_requests_never_export(self):
        with mock.patch('services.MemoryGraphService.export_memory_graph',
                        side_effect=AssertionError('unauthorized export')):
            for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'):
                with self.subTest(method=method):
                    status, headers, raw = self.request(method=method)
                    self.assertEqual(status, 405)
                    self.assertEqual(headers['Allow'], 'GET')
                    self.assertEqual(json.loads(raw)['error'], 'read_only')
            for headers in ({'Host': 'outside.example'},
                            {'Origin': 'https://outside.example'},
                            {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'}):
                with self.subTest(headers=headers):
                    status, _, raw = self.request(**headers)
                    self.assertEqual(status, 403)
                    self.assertEqual(json.loads(raw)['error'], 'local_origin_required')

    def test_only_viewer_assets_are_served(self):
        for target, content_type in (('/', 'text/html'), ('/app.js', 'text/javascript'),
                                     ('/data.js', 'text/javascript'),
                                     ('/graph-model.js', 'text/javascript'),
                                     ('/styles.css', 'text/css')):
            with self.subTest(target=target):
                status, headers, raw = self.request(target=target)
                self.assertEqual(status, 200)
                self.assertTrue(headers['Content-Type'].startswith(content_type))
                self.assertIn("connect-src 'self'", headers['Content-Security-Policy'])
                self.assertTrue(raw)
        for target in ('/memory.sqlite3', '/../../README.md', '/%2e%2e/README.md',
                       '/core/memory/MemoryStore.py'):
            self.assertEqual(self.request(target=target)[0], 404)
        self.assertEqual(self.request(target='http://outside.example/memory/graph')[0], 400)

    def test_missing_or_invalid_store_is_unavailable_without_initialization(self):
        missing = self.root / 'absent' / 'memory.sqlite3'
        corrupt = self.root / 'invalid.sqlite3'
        corrupt.write_bytes(b'not a SQLite database')
        for path in (missing, corrupt):
            with self.subTest(path=path):
                app = MemoryGraphApplication(path)
                status, _, raw = app.response('GET', '/memory/graph', {'Host': HOST}, HOST)
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(raw), {'ok': False, 'error': 'memory_unavailable'})
                self.assertNotIn(str(path).encode(), raw)
        self.assertFalse(missing.parent.exists())
        self.assertEqual(corrupt.read_bytes(), b'not a SQLite database')
        self.assertFalse(list(self.root.rglob('*token*')))

    def test_resolved_paths_match_memory_service_without_creating_files(self):
        root = self.root / 'runtime-root'
        state = self.root / 'custom-state'
        explicit = self.root / 'explicit.sqlite3'
        self.assertEqual(resolve_db_path(root=root), root / 'state/memory/memory.sqlite3')
        self.assertEqual(resolve_db_path(root=root, state_dir=state), state / 'memory.sqlite3')
        self.assertEqual(resolve_db_path(db_path=explicit), explicit)
        self.assertEqual(resolve_db_path(), ROOT / 'platform/state/memory/memory.sqlite3')
        with self.assertRaises(ValueError):
            resolve_db_path(state_dir=state, db_path=explicit)
        self.assertFalse(root.exists())
        self.assertFalse(state.exists())
        self.assertFalse(explicit.exists())


if __name__ == '__main__':
    unittest.main()

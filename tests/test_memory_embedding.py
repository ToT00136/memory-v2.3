"""Integration check against the pinned local CPU ONNX model on D: only."""
import pathlib
import sys
import tempfile
import time
import unittest
import json
import http.client
import importlib.util
import threading
from http.server import ThreadingHTTPServer

from core.assets import asset_path
BASE = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = BASE / 'platform' / 'scripts'
VENDOR = asset_path(BASE / 'runtime' / ('vendor313' if sys.version_info[:2] == (3, 13) else 'vendor'))
MODEL = asset_path(BASE / 'models' / 'bge-small-zh-v1.5')
sys.path[:0] = [str(VENDOR), str(SCRIPTS)]
from memory_embedding import OnnxEmbedder
from memory_store import MemoryStore
api_spec = importlib.util.spec_from_file_location('memory_api_integration', SCRIPTS / 'memory-api.py')
memory_api = importlib.util.module_from_spec(api_spec)
api_spec.loader.exec_module(memory_api)


class BgeCpuSemanticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.embedder = OnnxEmbedder(MODEL, VENDOR)

    def test_rust_vs_learning_programming_retrieves_and_unrelated_does_not(self):
        sample = ['正在学 Rust 编程', '学编程', '喜欢吃苹果']
        vecs = self.embedder.encode(sample)
        related = sum(a*b for a,b in zip(vecs[0], vecs[1]))
        unrelated = sum(a*b for a,b in zip(vecs[0], vecs[2]))
        self.assertGreater(related, 0.75)
        self.assertLess(unrelated, 0.60)

        with tempfile.TemporaryDirectory() as td:
            store = MemoryStore(str(pathlib.Path(td) / 'memory.sqlite3'), embedder=self.embedder)
            try:
                account, chat, subject = 'a' * 64, 'wechat:group:123', 'b' * 64
                stored = store.remember({'accountScope': account, 'chatKey': chat,
                    'requestId': 'semantic-integration-1', 'expectedGeneration': 0,
                    'items': [{'subjectId': subject, 'subject': '群成员甲', 'kind': 'fact',
                        'content': '正在学 Rust 编程', 'sourceIds': ['chat-message-77'],
                        'importance': .7, 'confidence': .95}]})
                self.assertTrue(stored['ok'])
                recalled = store.recall({'accountScope': account, 'chatKey': chat,
                    'query': '学编程', 'limit': 8, 'subjectIds': [subject]})
                self.assertEqual(recalled['items'][0]['content'], '正在学 Rust 编程')
                self.assertEqual(recalled['degraded'], False)
                unrelated = store.recall({'accountScope': account, 'chatKey': chat,
                    'query': '喜欢吃苹果', 'limit': 8, 'subjectIds': [subject]})
                self.assertEqual(unrelated['items'], [])
            finally:
                store.close()

    def test_cpu_batch_latency_sample(self):
        start = time.perf_counter()
        vectors = self.embedder.encode(['我在学习编程'] * 100)
        elapsed_ms = (time.perf_counter() - start) * 1000
        self.assertEqual(len(vectors), 100)
        self.assertGreater(self.embedder.dimension, 0)
        self.assertGreater(elapsed_ms, 0)

    def test_bridge_http_payload_with_real_cpu_embedding(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / 'config').mkdir()
            (root / 'state' / 'weflow').mkdir(parents=True)
            account, subject, chat = 'a' * 64, 'b' * 64, 'wechat:group:123'
            (root / 'state' / 'weflow' / 'active-account.json').write_text(
                json.dumps({'id': account, 'legacyId': ''}), encoding='utf-8')
            cfg = {'memory': {'enabled': True, 'halfLifeDays': 14, 'recallLimit': 8,
                    'chats': {}, 'embedding': {'backend': 'onnx', 'modelDir': str(MODEL),
                    'vendorDir': str(VENDOR)}}, 'wechat': {'whitelist': {'groups': ['123'], 'private': []}}}
            (root / 'config' / 'wechatagent.json').write_text(json.dumps(cfg), encoding='utf-8')
            app = memory_api.MemoryApplication(root)
            server = ThreadingHTTPServer(('127.0.0.1', 0), memory_api.Handler)
            server.app = app
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                def post(path, payload):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
                    conn.request('POST', path, json.dumps(payload).encode(), {
                        'Authorization': 'Bearer ' + app.token, 'Content-Type': 'application/json'})
                    res = conn.getresponse(); data = json.loads(res.read()); conn.close()
                    self.assertEqual(res.status, 200, data)
                    return data
                scope = {'accountScope': account, 'chatKey': chat}
                saved = post('/remember', {**scope, 'requestId': 'bridge-shaped-batch-1',
                    'expectedGeneration': 0, 'items': [{'subjectId': subject, 'subject': '群成员甲',
                    'kind': 'fact', 'content': '正在学习 Rust 编程', 'importance': .7,
                    'confidence': .95, 'sourceIds': ['message-77'], 'observedAt': 1792840000000}]})
                self.assertEqual(saved['stored'], 1)
                recalled = post('/recall', {**scope, 'query': '学编程', 'subjectIds': [subject], 'limit': 8})
                self.assertEqual(recalled['items'][0]['content'], '正在学习 Rust 编程')
                self.assertFalse(recalled['degraded'])
            finally:
                server.shutdown(); server.server_close()
                thread.join()
                app.close()


if __name__ == '__main__': unittest.main()

import http.client
import json
import pathlib
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

import sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'platform' / 'scripts'))
import importlib.util
spec = importlib.util.spec_from_file_location('memory_api', ROOT / 'platform' / 'scripts' / 'memory-api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class MemoryApiHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / 'config').mkdir()
        (self.root / 'state' / 'weflow').mkdir(parents=True)
        self.account = 'a' * 64
        self.chat = 'wechat:group:123'
        (self.root / 'state' / 'weflow' / 'active-account.json').write_text(
            json.dumps({'id': self.account, 'legacyId': ''}), encoding='utf-8')
        self.config = {'memory': {'enabled': True, 'halfLifeDays': 14, 'recallLimit': 8,
                                  'minCharsToExtract': 8, 'chats': {}},
                       'wechat': {'whitelist': {'groups': ['123'], 'private': []}}}
        self.config_path = self.root / 'config' / 'wechatagent.json'
        self.write_config()
        self.app = api.MemoryApplication(self.root)
        self.assertTrue((self.root / 'state' / 'memory-token.txt').is_file())
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), api.Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = ('127.0.0.1', self.server.server_port)

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()
        self.thread.join()
        self.app.close()
        self.tmp.cleanup()

    def write_config(self):
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')

    def request(self, path, body=None, token=None, method='POST'):
        conn = http.client.HTTPConnection(*self.url, timeout=4)
        headers = {'Authorization': 'Bearer ' + (token if token is not None else self.app.token)}
        raw = None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            raw = json.dumps(body).encode()
        conn.request(method, path, raw, headers)
        response = conn.getresponse(); data = json.loads(response.read())
        conn.close()
        return response.status, data

    def scope(self): return {'accountScope': self.account, 'chatKey': self.chat}

    def test_auth_scope_and_crud(self):
        status, payload = self.request('/v1/stats', self.scope(), token='wrong')
        self.assertEqual(status, 401)
        sid = 'b' * 64
        status, data = self.request('/v1/remember', {**self.scope(), 'requestId': 'r1', 'expectedGeneration': 0,
            'items': [{'subjectId': sid, 'subject': '成员甲', 'kind': 'fact', 'content': '正在学习 Rust 编程', 'sourceIds': ['m1']}]})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['stored'], 1)
        self.assertNotIn('result', data)
        status, recall = self.request('/recall', {**self.scope(), 'query': 'Rust', 'subjectIds': [sid], 'limit': 8})
        self.assertEqual(status, 200, recall)
        self.assertEqual(recall['items'][0]['content'], '正在学习 Rust 编程')
        self.assertIn('generation', recall)
        mid = data['memoryIds'][0]
        status, forgotten = self.request('/forget', {**self.scope(), 'memoryId': mid})
        self.assertEqual(status, 200, forgotten)
        self.assertEqual(forgotten['forgotten'], 1)

    def test_disabled_and_whitelist_fail_closed(self):
        self.config['memory']['enabled'] = False; self.write_config()
        self.assertEqual(self.request('/v1/stats', self.scope())[0], 403)
        self.config['memory']['enabled'] = True; self.config['wechat']['whitelist']['groups'] = []
        self.write_config()
        self.assertEqual(self.request('/v1/stats', self.scope())[0], 403)

    def test_account_scope_and_chat_selection(self):
        wrong = {**self.scope(), 'accountScope': 'c' * 64}
        self.assertEqual(self.request('/v1/stats', wrong)[0], 403)
        self.config['memory']['chats'] = {self.chat: False}; self.write_config()
        self.assertEqual(self.request('/v1/stats', self.scope())[0], 403)

    def test_health_identity(self):
        status, data = self.request('/health', method='GET')
        self.assertEqual(status, 200)
        self.assertEqual(data['project'], 'WeChatAgent')
        self.assertEqual(data['component'], 'memory')
        self.assertTrue(data['pid'] > 0)


if __name__ == '__main__': unittest.main()

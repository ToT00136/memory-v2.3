"""Frozen legacy wire behavior, exercised through the actual handler without TCP."""
import json
import pathlib
import tempfile
import unittest

from services.MemoryService import MemoryApplication
from tests.v23_helpers import request


class LegacyCompatibilityTests(unittest.TestCase):
    def setUp(self):
        test_data = pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data'
        test_data.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=test_data)
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        (root / 'config').mkdir()
        (root / 'state/weflow').mkdir(parents=True)
        self.scope = {'accountScope': 'a' * 64, 'chatKey': 'wechat:private:901'}
        (root / 'state/weflow/active-account.json').write_text(json.dumps({'id': self.scope['accountScope']}), encoding='utf-8')
        self.cfg = {'memory': {'enabled': True}, 'wechat': {'whitelist': {'private': ['901']}}}
        self.file = root / 'config/wechatagent.json'
        self.file.write_text(json.dumps(self.cfg), encoding='utf-8')
        self.app = MemoryApplication(root)
        self.addCleanup(self.app.close)

    def call(self, path, body=None, **kw):
        return request(self.app, path, {**self.scope, **(body or {})}, **kw)

    def test_aliases_share_receipts_stale_semantics_and_old_limits(self):
        body = {'requestId': 'compat', 'expectedGeneration': 0, 'items': [
            {'subjectId': 'b' * 64, 'subject': '合成主体', 'kind': 'fact',
             'content': '合成项目使用本地索引', 'sourceIds': ['c' * 64]}]}
        status, saved = self.call('/remember', body)
        self.assertEqual(status, 200, saved)
        self.assertEqual(self.call('/v1/remember', body), (status, saved))
        stale_status, stale = self.call('/v1/remember', {**body, 'requestId': 'stale',
                                                      'expectedGeneration': saved['generation'] + 1})
        self.assertEqual(stale_status, 200)
        self.assertTrue(stale['stale'])
        for prefix in ('', '/v1'):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.call(prefix + '/recall', {'query': '索引', 'limit': 13})[0], 400)
                self.assertEqual(self.call(prefix + '/remember', {**body, 'items': [
                    {**body['items'][0], 'content': '文' * 241}]})[0], 400)
                self.assertEqual(self.call(prefix + '/recall', {'query': '索引'}, token='bad')[0], 401)
        first = self.call('/recall', {'query': '索引'})
        second = self.call('/v1/recall', {'query': '索引'})
        self.assertEqual(first[0], second[0])
        self.assertEqual([r['id'] for r in first[1]['items']], [r['id'] for r in second[1]['items']])
        self.assertNotIn('apiVersion', first[1])
        status, forgotten = self.call('/v1/forget', {'memoryId': saved['memoryIds'][0]})
        self.assertEqual(status, 200, forgotten)
        self.assertEqual(forgotten['forgotten'], 1)

    def test_legacy_disable_and_whitelist_remain_authoritative(self):
        self.assertEqual(self.call('/recall', {'query': 'x', 'chatKey': 'wechat:private:902'})[0], 403)
        self.cfg['memory']['enabled'] = False
        self.file.write_text(json.dumps(self.cfg), encoding='utf-8')
        for prefix in ('', '/v1'):
            self.assertEqual(self.call(prefix + '/forget', {'subjectId': 'b' * 64})[0], 403)
            self.assertEqual(self.call(prefix + '/source-status', {
                'subjectId': 'b' * 64, 'sourceIds': ['c' * 64]})[0], 200)

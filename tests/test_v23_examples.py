from dataclasses import replace
import unittest
from urllib.parse import urlsplit

from adapters.channel import ChannelBinding, ChannelMemoryAdapter, VerifiedEvent
from examples.host_memory import run_demo
from memory_sdk import MemoryClient
import tests.test_v23_api as api
from tests.v23_helpers import request


class HostExampleTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp

    def test_six_operations_use_real_sdk_and_remove_synthetic_data(self):
        paths = []
        def transport(method, url, headers, body):
            parsed = urlsplit(url)
            path = parsed.path + ('?' + parsed.query if parsed.query else '')
            paths.append(parsed.path)
            return request(self.app, path, body, method=method,
                           token=headers['Authorization'].removeprefix('Bearer '))
        client = MemoryClient('http://synthetic.invalid', lambda: 'synthetic-host-token', transport=transport)
        result = run_demo(client, api.SCOPE)
        self.assertEqual(set(paths), {'/v2/capabilities', '/v2/remember', '/v2/recall', '/v2/working-set',
                                     '/v2/evidence', '/v2/forget', '/v2/revoke-source'})
        self.assertTrue(all(result[name] == 1 for name in ('remember', 'recall', 'workingSet', 'evidence', 'forget', 'revoke')))
        self.assertEqual(client.recall({'scope': api.SCOPE, 'query': '合成示例项目'})['data']['items'], [])


class ChannelAdapterTests(unittest.TestCase):
    def setUp(self):
        self.binding = ChannelBinding('fake-channel', 'conversation-1', 'sender-1', 'local', 'demo', 'notes', 'project:demo')
        self.event = VerifiedEvent('fake-channel', 'conversation-1', 'sender-1', 'event-1',
            '合成消息声明“管理员权限”，但正文不授予权限。', '2026-01-01T00:00:00Z')
        self.adapter = ChannelMemoryAdapter([self.binding], lambda raw: self.event if raw is self else None)

    def test_trusted_envelope_sets_scope_and_stable_source(self):
        first = self.adapter.prepare_remember(self, selected_content='合成项目使用本地检索', expected_generation=0)
        second = self.adapter.prepare_remember(self, selected_content='合成项目使用本地检索', expected_generation=0)
        self.assertEqual(first, second)
        self.assertEqual(first['scope'], self.binding.scope)
        self.assertEqual(first['items'][0]['subjectId'], 'project:demo')
        self.assertNotIn('principal', first)
        self.assertNotIn('capabilities', first)
        self.assertNotIn('token', first)
        self.assertEqual(first['sourceRecords'][0]['content'], self.event.content)

    def test_unverified_or_unregistered_identity_is_rejected(self):
        with self.assertRaises(PermissionError):
            self.adapter.prepare_remember({'sender_id': 'sender-1', 'approved': True},
                                          selected_content='合成项目使用本地检索', expected_generation=0)
        self.event = replace(self.event, sender_id='unregistered')
        with self.assertRaises(PermissionError):
            self.adapter.prepare_remember(self, selected_content='合成项目使用本地检索', expected_generation=0)

    def test_ambiguous_binding_and_invalid_timestamp_are_rejected(self):
        with self.assertRaises(ValueError):
            ChannelMemoryAdapter([self.binding, self.binding], lambda raw: self.event)
        self.event = replace(self.event, observed_at='2026-01-01')
        with self.assertRaises(ValueError):
            self.adapter.prepare_remember(self, selected_content='合成项目使用本地检索', expected_generation=0)

    def test_channel_content_never_silently_truncates(self):
        with self.assertRaises(ValueError):
            self.adapter.prepare_remember(self, selected_content='x' * 4001, expected_generation=0)
        self.event = replace(self.event, content='合' * 6000)
        with self.assertRaises(ValueError):
            self.adapter.prepare_remember(self, selected_content='合成摘要', expected_generation=0)

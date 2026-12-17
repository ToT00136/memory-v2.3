"""Real loopback HTTP/SDK contracts, with synthetic data and fake providers."""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from memory_sdk import MemoryClient, MemoryError
from services.MemoryService import Handler
from services.model_router import ModelRouter, Response
from services.model_router.__main__ import RouterHandler
from services.model_router.protocol import OPENAI, ANTHROPIC
import tests.test_v23_api as core_fixture
import tests.test_v23_ast_api as ast_fixture
import tests.test_v23_router as router_fixture


def serve(test, handler, **attributes):
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    server.daemon_threads = True
    for key, value in attributes.items():
        setattr(server, key, value)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def close():
        server.shutdown()
        server.server_close()
        thread.join(5)
        test.assertFalse(thread.is_alive())
    test.addCleanup(close)
    return server


class MemoryHTTPTests(unittest.TestCase):
    payload = core_fixture.V2ApiTests.payload

    def setUp(self):
        core_fixture.V2ApiTests.setUp(self)
        self.server = serve(self, Handler, app=self.app)
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)
        self.client = MemoryClient(self.url, lambda: 'synthetic-host-token')

    def test_sdk_six_operations_and_bearer_over_tcp(self):
        client, scope = self.client, core_fixture.SCOPE
        with self.assertRaises(MemoryError) as caught:
            MemoryClient(self.url, lambda: 'wrong').capabilities(scope)
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(client.capabilities(scope)['memoryGeneration'], 0)
        saved = client.remember({'scope': scope, **self.payload()})
        selected = {'scope': scope, 'subjectIds': ['project:demo'], 'expectedGeneration': saved['memoryGeneration']}
        self.assertTrue(client.recall({**selected, 'query': '本地检索'})['data']['items'])
        self.assertTrue(client.working_set({**selected, 'needKey': 'synthetic',
            'selectors': [{'subjectId': 'project:demo', 'kind': 'decision'}]})['data']['items'])
        self.assertTrue(client.evidence({**selected, 'memoryIds': saved['data']['memoryIds']})['data']['items'])
        deleted = client.forget({'scope': scope, 'expectedGeneration': saved['memoryGeneration'],
            'idempotencyKey': 'http-forget', 'selector': {'memoryIds': saved['data']['memoryIds']}})
        self.assertEqual(deleted['data']['forgottenCount'], 1)
        revoked = client.revoke({'scope': scope, 'expectedGeneration': deleted['memoryGeneration'],
            'idempotencyKey': 'http-revoke', 'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
        self.assertTrue(revoked['data']['safetyCommitted'])
        self.assertEqual(client.recall({'scope': scope, 'query': '本地检索'})['data']['items'], [])


class RouterHTTPTests(unittest.TestCase):
    def test_both_ingress_protocols_convert_with_fake_provider_and_sse(self):
        transport = router_fixture.FakeTransport([
            Response(200, body=router_fixture.reply(ANTHROPIC)),
            Response(200, body=router_fixture.reply(ANTHROPIC)),
            Response(200, chunks=router_fixture.anthropic_chunks())])
        secrets = router_fixture.FakeSecrets()
        router = ModelRouter(router_fixture.config(ANTHROPIC), transport=transport, secret_provider=secrets)
        self.addCleanup(router.close)
        server = serve(self, RouterHandler, router=router)
        for path, streaming in (('/v1/chat/completions', False), ('/v1/messages', False),
                                ('/v1/chat/completions', True)):
            with self.subTest(path=path, streaming=streaming):
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
                try:
                    body = router_fixture.request(stream=streaming)
                    connection.request('POST', path, json.dumps(body),
                        {**router_fixture.HEADERS, 'Content-Type': 'application/json'})
                    response = connection.getresponse()
                    data = response.read().decode('utf-8')
                    self.assertEqual(response.status, 200, data)
                    self.assertNotIn('synthetic-provider-secret', data)
                    if streaming:
                        self.assertEqual(response.getheader('Content-Type'), 'text/event-stream')
                        self.assertIn('[DONE]', data)
                        self.assertIn('tool_calls', data)
                    elif path.endswith('messages'):
                        self.assertEqual(json.loads(data)['content'][0]['text'], 'synthetic answer')
                    else:
                        self.assertEqual(json.loads(data)['choices'][0]['message']['content'], 'synthetic answer')
                finally:
                    connection.close()
        self.assertEqual(len(transport.calls), 3)
        self.assertTrue(all(call['headers']['x-api-key'] == 'synthetic-provider-secret' for call in transport.calls))


class ASTHTTPTests(unittest.TestCase):
    def setUp(self):
        ast_fixture.ASTApiTests.setUp(self)
        self.server = serve(self, Handler, app=self.app)
        self.client = MemoryClient('http://127.0.0.1:' + str(self.server.server_port), lambda: 'synthetic-host-token')

    def test_index_refs_impact_and_diff_over_tcp(self):
        client = self.client.ast
        common = {'scope': core_fixture.SCOPE, 'repoId': 'demo'}
        first = client.index({**common, 'idempotencyKey': 'tcp-index-1', 'expectedIndexGeneration': 0})
        self.assertEqual(first['previewVersion'], 'ast-2026-11')
        refs = client.query_refs({**common, 'qualifiedName': 'api.send', 'relations': ['calls']})
        self.assertEqual(len(refs['data']['edges']), 1)
        base = {'baseSnapshotId': first['snapshotId'], 'baseIndexGeneration': first['indexGeneration']}
        impact = client.impact({**common, **base, 'qualifiedName': 'api.send', 'proposedSignature': {
            'parameters': [{'name': 'value', 'kind': 'positional_or_keyword', 'required': True},
                           {'name': 'scope', 'kind': 'keyword_only', 'required': True}]}})
        self.assertTrue(impact['data']['confirmedAffected'])
        (self.repo / 'api.py').write_text('def send(value, *, scope):\n return value + 1\n', encoding='utf-8')
        second = client.index({**common, 'idempotencyKey': 'tcp-index-2', 'expectedIndexGeneration': 1})
        diff = client.snapshot_diff({**common, **base, 'targetSnapshotId': second['snapshotId'],
                                    'targetIndexGeneration': second['indexGeneration']})
        self.assertTrue(diff['data']['changes'])

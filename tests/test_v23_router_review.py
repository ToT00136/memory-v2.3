"""Independent protocol and live-disclosure regressions with fake providers."""
import copy
import unittest

from services.model_router import ModelRouter, Response
from services.model_router.protocol import OPENAI, ANTHROPIC
from services.model_router.streaming import sse
import tests.test_v23_router as fixture


class RouterReviewTests(unittest.TestCase):
    def make(self, cfg=None, replies=None):
        transport = fixture.FakeTransport(replies or [Response(200, body=fixture.reply())])
        secrets = fixture.FakeSecrets()
        router = ModelRouter(cfg or fixture.config(), transport=transport, secret_provider=secrets, sleeper=lambda _: None)
        self.addCleanup(router.close)
        return router, transport, secrets

    def test_disclosure_revocation_during_secret_lookup_blocks_forward(self):
        cfg = fixture.config()
        router, transport, secrets = self.make(cfg)
        def resolve(reference):
            updated = copy.deepcopy(cfg)
            updated['credentials'][0]['disclosureGrants'] = []
            router.configure(updated)
            return 'synthetic-secret'
        secrets.resolve = resolve
        response = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request())
        self.assertEqual(response.status, 403, response.body)
        self.assertEqual(transport.calls, [])

    def test_scope_revocation_during_secret_lookup_blocks_forward(self):
        cfg = fixture.config()
        router, transport, secrets = self.make(cfg)
        def resolve(reference):
            updated = copy.deepcopy(cfg)
            updated['credentials'][0]['scopes'] = []
            router.configure(updated)
            return 'synthetic-secret'
        secrets.resolve = resolve
        response = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request())
        self.assertEqual(response.status, 403, response.body)
        self.assertEqual(transport.calls, [])

    def test_failover_rechecks_changed_disclosure_domains(self):
        cfg = fixture.config(secondary=ANTHROPIC)
        router, transport, _ = self.make(cfg)
        def unavailable(_kwargs):
            updated = copy.deepcopy(cfg)
            updated['credentials'][0]['disclosureGrants'][0]['domains'] = ['first']
            router.configure(updated)
            return Response(503)
        transport.replies = [unavailable, Response(200, body=fixture.reply(ANTHROPIC))]
        response = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request())
        self.assertEqual(response.status, 403, response.body)
        self.assertEqual(len(transport.calls), 1)

    def test_duplicate_tool_ids_in_nonstream_response_are_rejected(self):
        for protocol in (OPENAI, ANTHROPIC):
            with self.subTest(protocol=protocol):
                response = fixture.reply(protocol)
                if protocol == OPENAI:
                    response['choices'][0]['message']['tool_calls'] = [
                        {'id': 'duplicate', 'type': 'function', 'function': {'name': name, 'arguments': '{}'}}
                        for name in ('alpha', 'beta')]
                    response['choices'][0]['finish_reason'] = 'tool_calls'
                else:
                    response['content'] = [{'type': 'tool_use', 'id': 'duplicate', 'name': name, 'input': {}}
                                           for name in ('alpha', 'beta')]
                    response['stop_reason'] = 'tool_use'
                router, _, _ = self.make(fixture.config(protocol), [Response(200, body=response)])
                result = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request())
                self.assertGreaterEqual(result.status, 400, result.body)

    def test_cross_protocol_tool_text_order_is_preserved_or_rejected(self):
        body = fixture.request(ANTHROPIC)
        body['messages'] = [
            {'role': 'user', 'content': 'synthetic request'},
            {'role': 'assistant', 'content': [
                {'type': 'text', 'text': 'before'},
                {'type': 'tool_use', 'id': 'call1', 'name': 'alpha', 'input': {}},
                {'type': 'text', 'text': 'after'}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'call1', 'content': 'result'}]}]
        router, transport, _ = self.make()
        result = router.dispatch('POST', '/v1/messages', fixture.HEADERS, body)
        self.assertGreaterEqual(result.status, 400, result.body)
        self.assertEqual(transport.calls, [])

    def test_cross_protocol_response_tool_text_order_is_not_silently_flattened(self):
        upstream = fixture.reply(ANTHROPIC)
        upstream['content'] = [{'type': 'text', 'text': 'before'},
            {'type': 'tool_use', 'id': 'call1', 'name': 'alpha', 'input': {}},
            {'type': 'text', 'text': 'after'}]
        upstream['stop_reason'] = 'tool_use'
        router, _, _ = self.make(fixture.config(ANTHROPIC), [Response(200, body=upstream)])
        result = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request())
        self.assertGreaterEqual(result.status, 400, result.body)

    def test_max_completion_tokens_is_preserved_or_explicitly_rejected(self):
        router, transport, _ = self.make()
        body = fixture.request()
        body.pop('max_tokens')
        body['max_completion_tokens'] = 128
        result = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, body)
        if result.status == 200:
            forwarded = transport.calls[0]['body']
            self.assertEqual(forwarded.get('max_completion_tokens'), 128)
            self.assertNotIn('max_tokens', forwarded)
        else:
            self.assertGreaterEqual(result.status, 400)
            self.assertEqual(transport.calls, [])

    def test_invalid_stream_after_generation_keeps_unknown_budget(self):
        chunks = [sse({'id': 'synthetic', 'choices': [{'index': 0,
            'delta': {'role': 'assistant'}, 'finish_reason': None}]}),
            sse({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'unsupported-reason'}]})]
        router, transport, _ = self.make(fixture.config(secondary=OPENAI),
            [Response(200, chunks=chunks), Response(200, chunks=fixture.openai_chunks())])
        result = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request(stream=True))
        self.assertEqual(result.status, 200)
        self.assertIn(b'upstream_protocol_error', b''.join(result.stream))
        self.assertEqual(len(transport.calls), 1)
        reservation = router.ledger.rows()[0]
        self.assertEqual(reservation['state'], 'outcome_unknown')
        self.assertIsNone(reservation['consumed'])

    def test_malformed_first_stream_event_does_not_release_reservation(self):
        router, transport, _ = self.make(fixture.config(secondary=OPENAI),
            [Response(200, chunks=[b'data: malformed-json\n\n']),
             Response(200, chunks=fixture.openai_chunks())])
        result = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request(stream=True))
        self.assertEqual(result.status, 502)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(router.ledger.rows()[0]['state'], 'outcome_unknown')

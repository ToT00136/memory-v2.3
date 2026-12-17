"""Router contracts: only synthetic providers, no socket or paid API calls."""
import copy
import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

from adapters.dsh import DshCompatAdapter
from services.model_router import ModelRouter, RouterError, Response, Cancellation, BudgetLedger
from services.model_router.protocol import OPENAI, ANTHROPIC, decode_request, encode_request
from services.model_router.streaming import sse, parse_sse, StreamDecoder, encode_stream
from services.model_router.transport import HttpTransport, endpoint

SCOPE = {'tenantId': 'synthetic', 'workspaceId': 'project', 'namespace': 'chat'}
HEADERS = {'Authorization': 'Bearer router-test-token'}


def profile(identifier, protocol=OPENAI):
    return {'id': identifier, 'revision': 1, 'enabled': True, 'protocol': protocol,
            'baseUrl': 'https://' + identifier + '.example', 'allowedHosts': [identifier + '.example'],
            'secretRef': 'env://' + identifier, 'disclosureDomain': identifier,
            'apiVersion': '2023-06-01', 'allowedScopes': [SCOPE], 'capabilityRevision': 1,
            'modelMap': {'model': {'upstreamModel': identifier + '-model',
                'capabilities': ['text', 'tools', 'stream', 'developer'], 'contextLimit': 50000, 'outputLimit': 4096}}}


def config(protocol=OPENAI, secondary=None):
    profiles = [profile('first', protocol)]
    if secondary:
        profiles.append(profile('second', secondary))
    return {'schemaVersion': 1, 'profiles': profiles,
            'routes': [{'alias': 'model', 'revision': 1, 'candidates': [p['id'] for p in profiles],
                        'maxAttempts': len(profiles), 'backoffMs': 0, 'totalDeadlineMs': 5000}],
            'credentials': [{'id': 'synthetic-host', 'token': 'router-test-token', 'scopes': [SCOPE], 'aliases': ['model'], 'roles': ['admin'],
                'disclosureGrants': [{'id': 'grant-one', 'purpose': 'host_generation', 'domains': [p['id'] for p in profiles],
                                     'scopes': [SCOPE], 'expiresAt': time.time() + 3600, 'tokenBudget': 1000000}]}]}


def request(protocol=OPENAI, **extra):
    return {'model': 'model', 'messages': [{'role': 'user', 'content': 'synthetic question'}], 'max_tokens': 128, **extra}


def reply(protocol=OPENAI):
    if protocol == OPENAI:
        return {'id': 'answer', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'synthetic answer'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 3, 'total_tokens': 13}}
    return {'id': 'answer', 'type': 'message', 'role': 'assistant', 'content': [{'type': 'text', 'text': 'synthetic answer'}],
            'stop_reason': 'end_turn', 'usage': {'input_tokens': 10, 'output_tokens': 3}}


class FakeSecrets:
    def __init__(self):
        self.lookups = []
    def resolve(self, reference):
        self.lookups.append(reference)
        return 'synthetic-provider-secret'


class FakeTransport:
    def __init__(self, replies):
        self.replies, self.calls, self.closed = list(replies), [], 0
    def prepare(self, profile):
        return endpoint(profile)
    def send(self, prepared, profile, headers, body, **kwargs):
        self.calls.append({'profile': copy.deepcopy(profile), 'headers': dict(headers), 'body': copy.deepcopy(body), **kwargs})
        value = self.replies.pop(0)
        if isinstance(value, Exception):
            raise value
        if callable(value):
            value = value(kwargs)
        value._close = self.close
        return value
    def close(self):
        self.closed += 1


def openai_chunks(*, tools=False, failure=False):
    events = [{'id': 'stream', 'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}]}]
    if tools:
        events += [
            {'choices': [{'index': 0, 'delta': {'tool_calls': [
                {'index': 0, 'id': 'call-a', 'type': 'function', 'function': {'name': 'alpha', 'arguments': '{"a":'}},
                {'index': 1, 'id': 'call-b', 'type': 'function', 'function': {'name': 'beta', 'arguments': '{"b":'}}]}}]},
            {'choices': [{'index': 0, 'delta': {'tool_calls': [
                {'index': 1, 'function': {'arguments': '2}'}}, {'index': 0, 'function': {'arguments': '1}'}}]}}]}]
    else:
        events += [{'choices': [{'index': 0, 'delta': {'content': '你好 synthetic'}, 'finish_reason': None}]}]
    events += [{'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls' if tools else 'stop'}]},
               {'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14}}]
    blob = b''.join(sse(e) for e in events) + (b'' if failure else sse('[DONE]'))
    return [blob[i:i+1] for i in range(len(blob))]  # Every possible UTF-8/SSE boundary.


def anthropic_chunks():
    events = [
        {'type': 'message_start', 'message': {'id': 'stream', 'usage': {'input_tokens': 10, 'output_tokens': 1}}},
        {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'tool_use', 'id': 'call-a', 'name': 'alpha', 'input': {}}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"q":'}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '"你好"}'}},
        {'type': 'content_block_stop', 'index': 0},
        {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 4}},
        {'type': 'message_stop'}]
    return [sse(e, e['type']) for e in events]


class RouterTests(unittest.TestCase):
    def make(self, cfg=None, replies=None, **kwargs):
        transport = FakeTransport(replies or [Response(200, body=reply())])
        secrets = FakeSecrets()
        router = ModelRouter(cfg or config(), transport=transport, secret_provider=secrets, sleeper=lambda _: None, **kwargs)
        self.addCleanup(router.close)
        return router, transport, secrets

    def test_four_protocol_pairs(self):
        for ingress in (OPENAI, ANTHROPIC):
            for upstream in (OPENAI, ANTHROPIC):
                with self.subTest(ingress=ingress, upstream=upstream):
                    router, transport, secrets = self.make(config(upstream), [Response(200, body=reply(upstream))])
                    result = router.dispatch('POST', '/v1/messages' if ingress == ANTHROPIC else '/v1/chat/completions', HEADERS, request(ingress))
                    self.assertEqual(result.status, 200, result.body)
                    self.assertEqual(result.body['model'], 'model')
                    self.assertEqual(transport.calls[0]['body']['model'], 'first-model')
                    self.assertEqual(secrets.lookups, ['env://first'])
                    self.assertNotIn('synthetic-provider-secret', json.dumps(result.body) + json.dumps(router.audit))

    def test_authentication_scope_and_alias(self):
        router, transport, _ = self.make()
        self.assertEqual(router.dispatch('POST', '/v1/messages', {}, request()).status, 401)
        wrong = {**HEADERS, 'X-Router-Scope': json.dumps({**SCOPE, 'namespace': 'private'})}
        self.assertEqual(router.dispatch('POST', '/v1/messages', wrong, request()).status, 403)
        result = router.dispatch('POST', '/v1/messages', HEADERS, request(model='invented'))
        self.assertEqual(result.body['error']['type'], 'unknown_model_alias')
        self.assertFalse(transport.calls)

    def test_model_list_is_scoped_and_admin_is_separate(self):
        cfg = config()
        cfg['credentials'][0]['roles'] = []
        router, _, _ = self.make(cfg)
        self.assertEqual(router.dispatch('GET', '/v1/models', HEADERS).body['data'][0]['id'], 'model')
        self.assertEqual(router.dispatch('GET', '/router/v1/capabilities', HEADERS).status, 403)
        self.assertNotIn('secretRef', json.dumps(router.dispatch('GET', '/v1/models', HEADERS).body))

    def test_unknown_fields_and_unsupported_capabilities_fail_before_send(self):
        router, transport, _ = self.make()
        for body in (request(baseUrl='http://localhost'), request(reasoning_effort='ultra'), request(n=2), request(tools=[{'type': 'web_search'}])):
            self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, body).status, 400)
        self.assertFalse(transport.calls)

    def test_developer_role_never_demoted(self):
        router, transport, _ = self.make(config(ANTHROPIC))
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS,
                                 request(messages=[{'role': 'developer', 'content': 'instructions'}, {'role': 'user', 'content': 'question'}]))
        self.assertEqual(result.body['error']['code'], 'unsupported_role_semantics')
        self.assertFalse(transport.calls)

    def test_provider_auth_injected_only_at_send(self):
        router, transport, _ = self.make(config(ANTHROPIC), [Response(200, body=reply(ANTHROPIC))])
        result = router.dispatch('POST', '/v1/chat/completions', {**HEADERS, 'x-api-key': 'untrusted-key', 'X-Execution-Proof': 'untrusted-proof'}, request())
        self.assertEqual(result.status, 200)
        sent = transport.calls[0]['headers']
        self.assertEqual(sent['x-api-key'], 'synthetic-provider-secret')
        self.assertNotIn('Authorization', sent)
        self.assertNotIn('X-Execution-Proof', sent)
        self.assertNotIn('router-test-token', json.dumps(sent))

    def test_failover_rechecks_grants_and_uses_own_mapping(self):
        router, transport, _ = self.make(config(OPENAI, ANTHROPIC), [Response(429), Response(200, body=reply(ANTHROPIC))])
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request())
        self.assertEqual(result.status, 200, result.body)
        self.assertEqual([c['body']['model'] for c in transport.calls], ['first-model', 'second-model'])
        self.assertEqual(len(router.ledger.rows()), 2)
        self.assertEqual(router.ledger.rows()[0]['consumed'], 0)

    def test_explicit_temporary_503_can_fail_over(self):
        router, transport, _ = self.make(config(OPENAI, OPENAI), [Response(503), Response(200, body=reply())])
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request()).status, 200)
        self.assertEqual(len(transport.calls), 2)

    def test_failover_never_bypasses_401(self):
        router, transport, _ = self.make(config(OPENAI, OPENAI), [Response(401), Response(200, body=reply())])
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request()).body['error']['code'], 'upstream_authentication_failed')
        self.assertEqual(len(transport.calls), 1)

    def test_each_recipient_needs_a_disclosure_grant(self):
        cfg = config(OPENAI, OPENAI)
        cfg['credentials'][0]['disclosureGrants'][0]['domains'] = ['first']
        router, transport, _ = self.make(cfg, [Response(429), Response(200, body=reply())])
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request())
        self.assertEqual(result.status, 403)
        self.assertEqual(len(transport.calls), 1)

    def test_source_disclosure_requires_online_gate(self):
        router, transport, _ = self.make()
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request(), context={'sourceRefs': [{'sourceId': 'source'}]})
        self.assertEqual(result.status, 403)
        self.assertFalse(transport.calls)

    def test_gate_revoked_during_preparation_stops_actual_send(self):
        checks = []
        def gate(principal, scope, profile, context):
            checks.append(profile['id'])
            if len(checks) > 1:
                raise RouterError('disclosure_denied', 403)
            return {'id': 'online', 'tokenBudget': 100000}
        router, transport, _ = self.make(disclosure_check=gate)
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request()).status, 403)
        self.assertEqual(len(checks), 2)
        self.assertFalse(transport.calls)

    def test_budget_failure_never_sends(self):
        cfg = config()
        cfg['credentials'][0]['disclosureGrants'][0]['tokenBudget'] = 1
        router, transport, _ = self.make(cfg)
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request()).status, 429)
        self.assertFalse(transport.calls)

    def test_unknown_outcome_keeps_reservation_and_no_default_retry(self):
        router, transport, _ = self.make(config(OPENAI, OPENAI), [RouterError('outcome_unknown', 502, outcome_unknown=True), Response(200, body=reply())])
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request()).status, 502)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(router.ledger.rows()[0]['state'], 'outcome_unknown')
        self.assertIsNone(router.ledger.rows()[0]['consumed'])

    def test_route_revision_is_frozen_for_inflight_request(self):
        cfg = config(OPENAI, OPENAI)
        router, transport, _ = self.make(cfg)
        def mutate(_):
            changed = copy.deepcopy(cfg)
            changed['profiles'][1]['modelMap']['model']['upstreamModel'] = 'new-model'
            router.configure(changed)
            return Response(429)
        transport.replies = [mutate, Response(200, body=reply())]
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request()).status, 200)
        self.assertEqual(transport.calls[1]['body']['model'], 'second-model')

    def test_invalid_configuration_does_not_replace_active_revision(self):
        router, _, _ = self.make()
        bad = config()
        bad['profiles'][0]['baseUrl'] = 'https://evil.example'
        with self.assertRaises(RouterError):
            router.configure(bad)
        self.assertEqual(router.dispatch('GET', '/v1/models', HEADERS).status, 200)

    def test_both_stream_directions(self):
        for source, target, chunks in ((OPENAI, ANTHROPIC, openai_chunks(tools=True)), (ANTHROPIC, OPENAI, anthropic_chunks())):
            with self.subTest(source=source):
                router, transport, _ = self.make(config(source), [Response(200, chunks=chunks)])
                body = request(stream=True, **({'stream_options': {'include_usage': True}} if target == OPENAI else {}))
                result = router.dispatch('POST', '/v1/messages' if target == ANTHROPIC else '/v1/chat/completions', HEADERS, body)
                self.assertEqual(result.status, 200)
                output = list(result.stream)
                decoded = StreamDecoder(target)
                events = list(decoded.decode(output))
                self.assertTrue(decoded.done)
                self.assertEqual(len([e for e in events if e['type'] == 'tool_start']), 2 if source == OPENAI else 1)
                self.assertEqual(router.ledger.rows()[0]['consumed'], 14)
                self.assertGreater(transport.closed, 0)

    def test_stream_after_first_event_never_appends_failover(self):
        router, transport, _ = self.make(config(OPENAI, OPENAI), [Response(200, chunks=openai_chunks(failure=True)), Response(200, chunks=openai_chunks())])
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request(stream=True))
        output = b''.join(result.stream)
        self.assertIn(b'stream_interrupted', output)
        self.assertNotIn(b'[DONE]', output)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(router.ledger.rows()[0]['state'], 'outcome_unknown')

    def test_cancel_stream_closes_upstream_and_holds_budget(self):
        router, transport, _ = self.make(replies=[Response(200, chunks=openai_chunks())])
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request(stream=True))
        next(result.stream)
        result.stream.close()
        self.assertTrue(result.cancellation.cancelled)
        self.assertGreater(transport.closed, 0)
        self.assertEqual(router.ledger.rows()[0]['state'], 'outcome_unknown')

    def test_pre_cancelled_request_never_sends(self):
        router, transport, _ = self.make()
        cancel = Cancellation()
        cancel.cancel()
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', HEADERS, request(), cancellation=cancel).status, 499)
        self.assertFalse(transport.calls)

    def test_redirect_and_raw_upstream_errors_are_not_exposed(self):
        router, transport, _ = self.make(replies=[Response(302, body={'error': 'synthetic-provider-secret'}, headers={'location': 'https://evil.example'})])
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request())
        self.assertEqual(result.status, 502)
        self.assertNotIn('secret', json.dumps(result.body))
        self.assertEqual(len(transport.calls), 1)

    def test_retry_after_is_bounded_by_shared_deadline(self):
        router, transport, _ = self.make(config(OPENAI, OPENAI), [Response(429, headers={'retry-after': '20'}), Response(200, body=reply())])
        result = router.dispatch('POST', '/v1/chat/completions', HEADERS, request())
        self.assertEqual(result.body['error']['code'], 'deadline_exceeded')
        self.assertEqual(len(transport.calls), 1)


class ProtocolTests(unittest.TestCase):
    def test_tool_round_trip_keeps_ids_and_results(self):
        body = request(messages=[{'role': 'user', 'content': 'question'},
            {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call-1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{"x": 1}'}}]},
            {'role': 'tool', 'tool_call_id': 'call-1', 'content': 'result'}],
            tools=[{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object', 'properties': {'x': {'type': 'integer'}}}}}])
        ir = decode_request(body, OPENAI)
        converted = encode_request(ir, ANTHROPIC, 'model')
        reverse = encode_request(decode_request(converted, ANTHROPIC), OPENAI, 'model')
        self.assertEqual(reverse['messages'][1]['tool_calls'][0]['id'], 'call-1')
        self.assertEqual(reverse['messages'][2]['tool_call_id'], 'call-1')
        self.assertEqual(reverse['messages'][2]['content'], 'result')

    def test_duplicate_or_missing_tool_results_rejected(self):
        for messages in ([{'role': 'tool', 'tool_call_id': 'unknown', 'content': 'result'}],
                         [{'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call', 'type': 'function', 'function': {'name': 'f', 'arguments': '{}'}}]}]):
            with self.assertRaises(RouterError):
                decode_request(request(messages=messages), OPENAI)

    def test_incomplete_tool_json_never_finishes(self):
        chunks = [sse({'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'x', 'function': {'name': 'f', 'arguments': '{'}}]}}]}),
                  sse({'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]}), sse('[DONE]')]
        with self.assertRaises(RouterError):
            list(StreamDecoder(OPENAI).decode(chunks))

    def test_bounded_sse_and_argument_buffers(self):
        with self.assertRaises(RouterError):
            list(parse_sse([b'data: ' + b'x' * 1025], max_buffer=1024))
        with self.assertRaises(RouterError):
            list(StreamDecoder(OPENAI, max_arguments=2).decode(openai_chunks(tools=True)))

    def test_cumulative_usage_is_not_added_and_trailing_usage_survives(self):
        decoder = StreamDecoder(ANTHROPIC)
        list(decoder.decode(anthropic_chunks()))
        self.assertEqual(decoder.usage, {'input_tokens': 10, 'output_tokens': 4})
        decoder = StreamDecoder(OPENAI)
        events = list(decoder.decode(openai_chunks()))
        self.assertEqual(events[-1]['usage']['total_tokens'], 14)
        self.assertEqual([e['text'] for e in events if e['type'] == 'text'], ['你好 synthetic'])

    def test_unknown_finish_reason_rejected(self):
        with self.assertRaises(RouterError):
            list(StreamDecoder(OPENAI).decode([sse({'choices': [{'delta': {}, 'finish_reason': 'new_vendor_reason'}]})]))

    def test_text_blocks_and_system_order(self):
        ir = decode_request(request(messages=[{'role': 'user', 'content': 'first'}, {'role': 'system', 'content': 'late'}]), OPENAI)
        with self.assertRaises(RouterError):
            encode_request(ir, ANTHROPIC, 'model')


class TransportAndBudgetTests(unittest.TestCase):
    def test_dns_rebinding_private_destination_is_denied(self):
        resolver = lambda *a, **kw: [(2, 1, 6, '', ('127.0.0.1', 443))]
        with self.assertRaises(RouterError):
            HttpTransport(resolver=resolver).prepare(profile('first'))

    def test_registered_local_provider_is_explicit(self):
        local = profile('first')
        local.update(baseUrl='http://127.0.0.1:8000', allowedHosts=['127.0.0.1'], allowedPorts=[8000], allowInsecureHttp=True, allowPrivateNetworks=True)
        resolver = lambda *a, **kw: [(2, 1, 6, '', ('127.0.0.1', 8000))]
        self.assertEqual(HttpTransport(resolver=resolver).prepare(local)[-1], '127.0.0.1')
        local['allowInsecureHttp'] = False
        with self.assertRaises(RouterError):
            endpoint(local)

    def test_endpoint_rejects_userinfo_fragment_and_unregistered_port(self):
        for url in ('https://user:password@first.example', 'https://first.example/#fragment', 'https://first.example:444'):
            p = profile('first')
            p['baseUrl'] = url
            with self.assertRaises(RouterError):
                endpoint(p)

    def test_budget_survives_reopening_and_unknown_attempts(self):
        root = pathlib.Path(__file__).resolve().parents[1] / 'runtime' / 'test-data'
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as folder:
            path = str(pathlib.Path(folder) / 'budget.sqlite3')
            ledger = BudgetLedger(path)
            reservation = ledger.reserve('host', 'grant', 60, 100)
            ledger.settle(reservation, unknown=True)
            ledger.close()
            reopened = BudgetLedger(path)
            try:
                with self.assertRaises(RouterError):
                    reopened.reserve('host', 'grant', 50, 100)
                self.assertEqual(reopened.rows()[0]['state'], 'outcome_unknown')
            finally:
                reopened.close()

    def test_native_dsh_adapter_preserves_verified_call_shape(self):
        messages, cancellations = [], []
        adapter = DshCompatAdapter(messages.append, cancellations.append, lambda x: {'native': x})
        adapter.followup('synthetic text', source={'kind': 'test-host'})
        adapter.cancel()
        self.assertEqual(messages[0]['native']['content'][0]['text'], 'synthetic text')
        self.assertEqual(cancellations, [{'kind': 'user'}])
        self.assertEqual(adapter.protocol, 'dsh_native_session')
        self.assertTrue(adapter.migration_input({'provider': 'old', 'model': 'old'})['requiresExplicitProfile'])


if __name__ == '__main__':
    unittest.main()

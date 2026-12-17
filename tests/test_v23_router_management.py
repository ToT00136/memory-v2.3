from contextlib import closing
import copy
from decimal import Decimal
import http.client
import json
from pathlib import Path
import tempfile
import unittest

from services.model_router import BudgetLedger, ModelRouter, Response, RouterError
from services.model_router.__main__ import RouterHandler
from services.model_router.pricing import dimensions, estimate, validate_price
import tests.test_v23_router as fixture
from tests.test_v23_http import serve


class ManagementTests(unittest.TestCase):
    make = fixture.RouterTests.make

    def test_profile_crud_revision_and_in_use_delete(self):
        router, transport, secrets = self.make()
        p = fixture.profile('new')
        self.assertEqual(router.dispatch('POST', '/router/v1/profiles', fixture.HEADERS, p).status, 201)
        self.assertEqual(router.dispatch('GET', '/router/v1/profiles/new', fixture.HEADERS).body, p)
        p['revision'] = 2
        self.assertEqual(router.dispatch('PUT', '/router/v1/profiles/new', fixture.HEADERS, p).status, 409)
        headers = {**fixture.HEADERS, 'If-Match': '1'}
        self.assertEqual(router.dispatch('PUT', '/router/v1/profiles/new', headers, p).status, 200)
        self.assertEqual(router.dispatch('DELETE', '/router/v1/profiles/new', {**headers, 'If-Match': '2'}).status, 200)
        self.assertEqual(router.dispatch('DELETE', '/router/v1/profiles/first', headers).status, 409)
        self.assertEqual(transport.calls, [])
        self.assertEqual(secrets.lookups, [])

    def test_profile_admin_and_scope_boundaries(self):
        cfg = fixture.config()
        cfg['credentials'][0]['roles'] = []
        router, _, _ = self.make(cfg)
        self.assertEqual(router.dispatch('GET', '/router/v1/profiles', fixture.HEADERS).status, 403)
        self.assertEqual(router.dispatch('GET', '/router/v1/usage', fixture.HEADERS).status, 200)
        cfg['credentials'][0]['roles'] = ['admin']
        router.configure(cfg)
        p = fixture.profile('new')
        p['allowedScopes'] = [{**fixture.SCOPE, 'namespace': 'other'}]
        self.assertEqual(router.dispatch('POST', '/router/v1/profiles', fixture.HEADERS, p).status, 403)
        p = fixture.profile('new'); p['apiKey'] = 'synthetic-inline-secret'
        self.assertEqual(router.dispatch('POST', '/router/v1/profiles', fixture.HEADERS, p).status, 400)

    def test_persistence_failure_does_not_change_live_revision(self):
        def fail(config): raise OSError('synthetic')
        router, _, _ = self.make(config_sink=fail)
        p = fixture.profile('new')
        self.assertEqual(router.dispatch('POST', '/router/v1/profiles', fixture.HEADERS, p).status, 503)
        self.assertEqual(router.dispatch('GET', '/router/v1/profiles/new', fixture.HEADERS).status, 404)

    def test_real_http_put_delete_and_persisted_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            from services.atomic_files import atomic_json
            path = Path(directory) / 'router.json'
            router, _, _ = self.make(config_sink=lambda c: atomic_json(path, c))
            server = serve(self, RouterHandler, router=router)
            try:
                def call(method, suffix='', body=None, revision=None):
                    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
                    try:
                        headers = {**fixture.HEADERS, **({'If-Match': str(revision)} if revision else {})}
                        connection.request(method, '/router/v1/profiles' + suffix, json.dumps(body) if body else None, headers)
                        response = connection.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        connection.close()
                profile = fixture.profile('new')
                self.assertEqual(call('POST', body=profile)[0], 201)
                profile['revision'] = 2
                self.assertEqual(call('PUT', '/new', profile, 1)[0], 200)
                self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['profiles'][-1]['revision'], 2)
                self.assertEqual(call('DELETE', '/new', revision=2)[0], 200)
                self.assertEqual(call('GET', '/new')[0], 404)
            finally:
                # Stop before the synthetic directory is removed by its context manager.
                server.shutdown()


class BillingTests(unittest.TestCase):
    make = fixture.RouterTests.make

    def test_tokens_and_optional_estimated_money_preserved_after_price_change(self):
        cfg = fixture.config()
        price = {'currency': 'USD', 'revision': 1, 'inputPerMillion': '1', 'outputPerMillion': '2'}
        cfg['profiles'][0]['modelMap']['model']['pricing'] = price
        router, _, _ = self.make(cfg)
        result = router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request())
        self.assertEqual(result.status, 200, result.body)
        cfg['profiles'][0]['modelMap']['model']['pricing']['inputPerMillion'] = '999'
        router.configure(cfg)
        stats = router.dispatch('GET', '/router/v1/usage', fixture.HEADERS).body
        self.assertEqual(stats['knownTokens'], 13)
        self.assertEqual(Decimal(stats['estimatedCost'][0]['amount']), Decimal('0.000016'))
        self.assertEqual(stats['items'][0]['estimatedCost']['priceRevision'], 1)

    def test_unpriced_and_unknown_usage_are_not_reported_as_free(self):
        reply = fixture.reply(); reply.pop('usage')
        router, _, _ = self.make(replies=[Response(200, body=reply)])
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request()).status, 200)
        stats = router.dispatch('GET', '/router/v1/usage', fixture.HEADERS).body
        self.assertEqual(stats['unknownAttempts'], 1)
        self.assertGreater(stats['reservedUnknownTokens'], 0)
        self.assertEqual(stats['estimatedCost'], [])
        self.assertEqual(stats['unpricedAttempts'], 1)

    def test_cache_dimensions_and_missing_cache_price(self):
        meter = dimensions({'input_tokens': 8, 'output_tokens': 2, 'cache_read_input_tokens': 5,
                            'cache_creation_input_tokens': 3}, 'anthropic_messages')
        price = {'currency': 'EUR', 'revision': 2, 'inputPerMillion': '1', 'outputPerMillion': '2'}
        self.assertIsNone(estimate(meter, price))
        price.update(cachedInputPerMillion='.1', cacheWritePerMillion='1.25')
        self.assertEqual(Decimal(estimate(meter, price)['amount']), Decimal('0.00001625'))
        for value in ('NaN', '-1', 'Infinity', True):
            with self.assertRaises(RouterError): validate_price({**price, 'inputPerMillion': value})

    def test_usage_survives_ledger_restart_and_scopes_do_not_mix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'ledger.sqlite3')
            ledger = BudgetLedger(path)
            reservation = ledger.reserve('host', 'grant', 100, 1000)
            ledger.tag(reservation, {'scope': fixture.SCOPE, 'profile': 'first', 'profileRevision': 1,
                'model': 'fake', 'protocol': 'openai_chat'})
            ledger.record_usage(reservation, {'prompt_tokens': 10, 'completion_tokens': 3})
            ledger.settle(reservation, consumed=13)
            ledger.close()
            ledger = BudgetLedger(path)
            try:
                self.assertEqual(ledger.statistics(fixture.SCOPE)['knownTokens'], 13)
                self.assertEqual(ledger.statistics({**fixture.SCOPE, 'namespace': 'other'})['attempts'], 0)
                self.assertEqual(ledger.statistics(fixture.SCOPE, principal='other')['attempts'], 0)
            finally:
                ledger.close()

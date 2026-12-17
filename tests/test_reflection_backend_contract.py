"""Offline adapter disclosure and durable-budget contract, with fake data only."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.memory.CognitiveSupport import canonical
from core.memory.ReflectionBackend import (ReflectionBackendError, ReflectionBackendRunner,
                                           UNCERTAINTY, initialize_schema)

A, S, SOURCE = 'a' * 64, 'b' * 64, 'c' * 64
SCOPE = {'accountScope': A, 'chatKey': 'wechat:private:991234', 'subjectId': S, 'perspective': 'self'}
MEMORIES = [{'memoryId': 'self:synthetic', 'content': 'synthetic mountain walk',
             'sourceIds': [SOURCE], 'sourceReferences': [{'sourceId': SOURCE, 'role': 'user',
                                                         'observedAt': 1800000000000}],
             'basis': 'd' * 64, 'privateField': 'must never be sent'}]


def config():
    return {'backend': 'model', 'vendor': 'synthetic-fake', 'purpose': 'review synthetic source use',
            'dataSent': {'scope': deepcopy(SCOPE), 'fields': ['memoryId', 'sourceIds', 'content']},
            'budget': {'maxCalls': 3, 'maxChars': 50000, 'maxTokens': 50000, 'maxCost': '0.30',
                       'maxInputChars': 10000, 'maxOutputChars': 200, 'maxOutputTokens': 100,
                       'maxCallCost': '0.10', 'currency': 'TEST'}}


class FakeBackend:
    def __init__(self, edit=None):
        self.calls, self.edit = [], edit

    def generate(self, request):
        self.calls.append(deepcopy(request))
        response = {'content': 'This may suggest reviewing the current source.',
                    'memoryIds': [m['memoryId'] for m in request['memories']],
                    'sourceIds': sorted({s for m in request['memories'] for s in m['sourceIds']}),
                    'uncertainty': UNCERTAINTY,
                    'usage': {'inputTokens': 10, 'outputTokens': 10, 'cost': '0.01'}}
        return self.edit(response, request) if self.edit else response


class ReflectionBackendContractTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket', side_effect=AssertionError('offline test opened socket'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        initialize_schema(self.db)

    def runner(self, settings=None, fake=None):
        return ReflectionBackendRunner(config() if settings is None else settings,
                                       fake if fake is not None else FakeBackend())

    def reserve(self, runner, request=None):
        request = runner.prepare(SCOPE, MEMORIES) if request is None else request
        runner.reserve(self.db, request)
        self.db.commit()
        return request

    def clear(self):
        self.db.execute('DELETE FROM reflection_backend_reservations')
        self.db.execute('DELETE FROM reflection_backend_usage')
        self.db.commit()

    def test_default_and_explicit_rules_ignore_injected_backend(self):
        fake = FakeBackend()
        for settings in (None, {}, {'backend': 'rules'}):
            runner = ReflectionBackendRunner(settings, fake)
            self.assertEqual(runner.mode, 'rules')
            with self.assertRaisesRegex(ReflectionBackendError, 'disabled'):
                runner.prepare(SCOPE, MEMORIES)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.db.execute('SELECT count(*) FROM reflection_backend_usage').fetchone()[0], 0)

    def test_each_disclosure_and_budget_field_is_required_before_call(self):
        fake = FakeBackend()
        for field in ('vendor', 'purpose', 'dataSent', 'budget'):
            with self.subTest(field=field):
                settings = config()
                del settings[field]
                with self.assertRaises(ReflectionBackendError):
                    self.runner(settings, fake)
        for group in ('dataSent', 'budget'):
            for field in config()[group]:
                with self.subTest(group=group, field=field):
                    settings = config()
                    del settings[group][field]
                    with self.assertRaises(ReflectionBackendError):
                        self.runner(settings, fake)
        self.assertEqual(fake.calls, [])

    def test_empty_unknown_fields_and_missing_adapter_fail_closed(self):
        for key, value in [('vendor', ''), ('purpose', ' '), ('dataSent', {}), ('budget', {}),
                           ('backend', 'import.some.vendor')]:
            with self.subTest(key=key):
                settings = config()
                settings[key] = value
                with self.assertRaises(ReflectionBackendError):
                    self.runner(settings)
        for fields in ([], ['content'], ['memoryId', 'sourceIds', 'originalText'],
                       ['memoryId', 'sourceIds', 'sourceIds']):
            with self.subTest(fields=fields):
                settings = config()
                settings['dataSent']['fields'] = fields
                with self.assertRaises(ReflectionBackendError):
                    self.runner(settings)
        with self.assertRaisesRegex(ReflectionBackendError, 'inject a generate adapter'):
            ReflectionBackendRunner(config())

    def test_invalid_limits_are_rejected_instead_of_coerced(self):
        for name in ('maxCalls', 'maxChars', 'maxTokens', 'maxInputChars', 'maxOutputChars', 'maxOutputTokens'):
            for value in (True, -1, 1.5, '2', float('inf'), float('nan')):
                with self.subTest(name=name, value=value):
                    settings = config()
                    settings['budget'][name] = value
                    with self.assertRaises(ReflectionBackendError):
                        self.runner(settings)
        for name in ('maxCost', 'maxCallCost'):
            for value in (True, -1, float('inf'), float('nan'), 'NaN', 'Infinity', 'bad'):
                with self.subTest(name=name, value=value):
                    settings = config()
                    settings['budget'][name] = value
                    with self.assertRaises(ReflectionBackendError):
                        self.runner(settings)
        for name, value in (('maxInputChars', 0), ('maxOutputChars', 0), ('maxOutputTokens', 0),
                            ('maxOutputChars', 801), ('maxCallCost', 1), ('currency', '')):
            with self.subTest(name=name, value=value):
                settings = config()
                settings['budget'][name] = value
                with self.assertRaises(ReflectionBackendError):
                    self.runner(settings)

    def test_only_declared_fields_and_exact_scope_are_sent(self):
        settings = config()
        runner = self.runner(settings)
        settings['dataSent']['fields'].append('privateField')
        settings['purpose'] = 'mutated after constructor'
        request = runner.prepare(SCOPE, MEMORIES)
        self.assertEqual(set(request), {'vendor', 'purpose', 'scope', 'memories', 'limits'})
        self.assertEqual(request['scope'], SCOPE)
        self.assertEqual(set(request['memories'][0]), {'memoryId', 'sourceIds', 'content'})
        self.assertNotIn('privateField', canonical(request))
        for field in SCOPE:
            with self.subTest(field=field):
                with self.assertRaisesRegex(ReflectionBackendError, 'scope mismatch'):
                    runner.prepare({**SCOPE, field: 'foreign'}, MEMORIES)
        self.assertEqual(runner.backend.calls, [])

    def test_full_envelope_character_and_utf8_token_accounting(self):
        memories = deepcopy(MEMORIES)
        memories[0]['content'] = '合成数据'
        runner = self.runner()
        request = runner.prepare(SCOPE, memories)
        encoded = canonical(request)
        self.assertEqual(request['limits']['maxInputTokens'], len(encoded.encode('utf-8')))
        self.assertGreater(request['limits']['maxInputTokens'], len(encoded))
        self.reserve(runner, request)
        row = self.db.execute('SELECT calls,chars,tokens,cost FROM reflection_backend_usage').fetchone()
        self.assertEqual(row, (1, len(encoded) + 200, len(encoded.encode('utf-8')) + 100, '0.10'))
        settings = config()
        settings['budget']['maxInputChars'] = 1
        with self.assertRaisesRegex(ReflectionBackendError, 'input character limit'):
            self.runner(settings).prepare(SCOPE, memories)

    def test_zero_total_caps_refuse_before_any_call_and_zero_cost_allows_only_free_responses(self):
        for key in ('maxCalls', 'maxChars', 'maxTokens'):
            with self.subTest(key=key):
                settings = config()
                settings['budget'][key] = 0
                runner = self.runner(settings)
                with self.assertRaisesRegex(ReflectionBackendError, key):
                    self.reserve(runner)
                self.db.rollback()
                self.assertEqual(runner.backend.calls, [])
        settings = config()
        settings['budget'].update(maxCost=0, maxCallCost=0)
        fake = FakeBackend(lambda response, request: {**response, 'usage': {**response['usage'], 'cost': '0'}})
        runner = self.runner(settings, fake)
        self.assertEqual(runner.invoke(self.reserve(runner))['uncertainty'], UNCERTAINTY)

    def test_each_cumulative_cap_stops_at_exact_boundary_without_refusal_side_effects(self):
        initial = self.runner()
        request = initial.prepare(SCOPE, MEMORIES)
        caps = {'maxCalls': 1, 'maxChars': len(canonical(request)) + 200,
                'maxTokens': request['limits']['maxInputTokens'] + 100, 'maxCost': '0.10'}
        for key, limit in caps.items():
            with self.subTest(key=key):
                self.clear()
                settings = config()
                settings['budget'][key] = limit
                runner = self.runner(settings)
                runner.invoke(self.reserve(runner))
                before = self.db.execute('SELECT * FROM reflection_backend_usage').fetchone()
                with self.assertRaisesRegex(ReflectionBackendError, key):
                    self.reserve(self.runner(settings))
                self.assertEqual(self.db.execute('SELECT * FROM reflection_backend_usage').fetchone(), before)

    def test_cost_reservations_never_round_down_at_decimal_precision_boundary(self):
        settings = config()
        settings['budget'].update(maxCost='0.20000000000000000000000000001',
                                  maxCallCost='0.10000000000000000000000000001')
        runner = self.runner(settings)
        self.reserve(runner)
        self.assertEqual(self.db.execute('SELECT cost FROM reflection_backend_usage').fetchone()[0],
                         '0.10000000000000000000000000001')
        with self.assertRaisesRegex(ReflectionBackendError, 'maxCost'):
            self.reserve(self.runner(settings))

    def test_usage_survives_restart_and_budget_edits_or_field_order_do_not_reset_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'budget.db'
            settings = config()
            settings['budget']['maxCalls'] = 1
            with closing(sqlite3.connect(path)) as db, db:
                initialize_schema(db)
                runner = self.runner(settings)
                request = runner.prepare(SCOPE, MEMORIES)
                runner.reserve(db, request)
                db.commit()
                runner.invoke(request)
            settings['budget']['maxChars'] += 1
            settings['dataSent']['fields'].reverse()
            with closing(sqlite3.connect(path)) as db, db:
                initialize_schema(db)
                fresh = self.runner(settings)
                self.assertEqual(fresh.config_digest, runner.config_digest)
                with self.assertRaisesRegex(ReflectionBackendError, 'maxCalls'):
                    fresh.reserve(db, fresh.prepare(SCOPE, MEMORIES))
                self.assertEqual(fresh.backend.calls, [])

    def test_call_requires_committed_one_use_reservation(self):
        runner = self.runner()
        request = runner.prepare(SCOPE, MEMORIES)
        with self.assertRaisesRegex(ReflectionBackendError, 'unused committed'):
            runner.invoke(request)
        runner.reserve(self.db, request)
        with self.assertRaisesRegex(ReflectionBackendError, 'committed budget'):
            runner.invoke(request)
        self.db.rollback()
        request = self.reserve(runner)
        self.assertEqual(runner.invoke(request)['uncertainty'], UNCERTAINTY)
        with self.assertRaisesRegex(ReflectionBackendError, 'unused committed'):
            runner.invoke(request)
        self.assertEqual(len(runner.backend.calls), 1)

    def test_changed_request_and_rolled_back_reservation_never_call(self):
        runner = self.runner()
        request = self.reserve(runner)
        request['purpose'] = 'undeclared purpose'
        with self.assertRaisesRegex(ReflectionBackendError, 'changed'):
            runner.invoke(request)
        self.assertEqual(runner.backend.calls, [])
        runner = self.runner()
        request = runner.prepare(SCOPE, MEMORIES)
        runner.reserve(self.db, request)
        self.db.rollback()
        with self.assertRaisesRegex(ReflectionBackendError, 'reservation unavailable'):
            runner.invoke(request)
        self.assertEqual(runner.backend.calls, [])

    def test_fake_cannot_mutate_the_snapshot_used_to_validate_its_citations(self):
        def edit(response, request):
            request['memories'][0]['sourceIds'] = ['forged-source']
            response['sourceIds'] = ['forged-source']
            return response
        runner = self.runner(fake=FakeBackend(edit))
        request = self.reserve(runner)
        with self.assertRaisesRegex(ReflectionBackendError, 'unsourced'):
            runner.invoke(request)
        self.assertEqual(request['memories'][0]['sourceIds'], [SOURCE])

    def test_unsourced_unlabelled_identity_and_action_payloads_are_rejected(self):
        changes = [lambda r: r.update(uncertainty='certain'), lambda r: r.pop('uncertainty'),
                   lambda r: r.update(memoryIds=['foreign-memory']), lambda r: r.update(sourceIds=[]),
                   lambda r: r.update(sourceIds=['forged-source']), lambda r: r.update(sourceIds=[SOURCE, SOURCE]),
                   lambda r: r.update(kind='fact'), lambda r: r.update(coreIdentity='replacement'),
                   lambda r: r.update(delete=['self:synthetic']), lambda r: r.update(content=''),
                   lambda r: r.update(content='x' * 201)]
        for i, change in enumerate(changes):
            with self.subTest(case=i):
                self.clear()
                def edit(response, request):
                    change(response)
                    return response
                runner = self.runner(fake=FakeBackend(edit))
                with self.assertRaises(ReflectionBackendError):
                    runner.invoke(self.reserve(runner))

    def test_required_usage_and_per_call_token_and_cost_caps(self):
        changes = [lambda r: r.pop('usage'), lambda r: r.update(usage={}),
                   lambda r: r['usage'].update(inputTokens=True),
                   lambda r: r['usage'].update(inputTokens=100000),
                   lambda r: r['usage'].update(outputTokens=101),
                   lambda r: r['usage'].update(outputTokens=0),
                   lambda r: r['usage'].update(cost='0.11'), lambda r: r['usage'].update(cost='NaN')]
        for i, change in enumerate(changes):
            with self.subTest(case=i):
                self.clear()
                def edit(response, request):
                    change(response)
                    return response
                runner = self.runner(fake=FakeBackend(edit))
                with self.assertRaises(ReflectionBackendError):
                    runner.invoke(self.reserve(runner))

    def test_provider_errors_are_sanitized_and_reservation_is_not_refunded(self):
        def fail(response, request):
            raise RuntimeError('synthetic provider detail must not escape')
        runner = self.runner(fake=FakeBackend(fail))
        request = self.reserve(runner)
        with self.assertRaisesRegex(ReflectionBackendError, '^reflection model backend failed; response rejected$'):
            runner.invoke(request)
        self.assertEqual(self.db.execute('SELECT calls,cost FROM reflection_backend_usage').fetchone(), (1, '0.10'))
        runner.stop(self.db)
        self.db.commit()
        fresh = self.runner()
        with self.assertRaisesRegex(ReflectionBackendError, 'stopped'):
            self.reserve(fresh)
        self.assertEqual(fresh.backend.calls, [])


if __name__ == '__main__':
    unittest.main()

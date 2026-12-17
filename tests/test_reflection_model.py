"""Optional backend lifecycle using synthetic evidence and fake adapters only."""
import copy
import json
import logging
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.ReflectionMemory import ReflectionMemory
from core.memory.ReflectionBackend import ReflectionBackendError
from services.MemoryService import Handler, MemoryApplication

A, S, SRC = 'a' * 64, 'b' * 64, 'c' * 64
C = 'wechat:private:991234'
SCOPE = {'accountScope': A, 'chatKey': C}
NOW = 1800000000000
UNCERTAIN = 'model_inference_unverified'


def configuration(**scope):
    return {'backend': 'model', 'vendor': 'synthetic-vendor', 'purpose': 'Review evidence use',
            'dataSent': {'scope': {**SCOPE, 'subjectId': S, 'perspective': 'self', **scope},
                         'fields': ['memoryId', 'sourceIds', 'content']},
            'budget': {'maxCalls': 8, 'maxChars': 100000, 'maxTokens': 100000,
                       'maxCost': '1.00', 'maxInputChars': 8000, 'maxOutputChars': 400,
                       'maxOutputTokens': 200, 'maxCallCost': '0.10', 'currency': 'USD'}}


class FakeBackend:
    def __init__(self, effect=None):
        self.calls = []
        self.effect = effect

    def generate(self, request):
        self.calls.append(copy.deepcopy(request))
        response = {'content': 'Possibly review the current evidence before answering.',
                    'memoryIds': [m['memoryId'] for m in request['memories']],
                    'sourceIds': sorted({s for m in request['memories'] for s in m['sourceIds']}),
                    'uncertainty': UNCERTAIN,
                    'usage': {'inputTokens': 80, 'outputTokens': 15, 'cost': '0.01'}}
        if self.effect:
            self.effect(request, response)
        return response


class ModelReflectionTests(unittest.TestCase):
    def setUp(self):
        offline = patch('socket.socket', side_effect=AssertionError('must remain offline'))
        offline.start()
        self.addCleanup(offline.stop)
        self.backend = FakeBackend()
        self.store = MemoryStore(':memory:', now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.api = ReflectionMemory(self.store)

    def seed(self, perspective='self'):
        content = 'synthetic mountain walk'
        return self.store.remember({**SCOPE, 'perspective': perspective, 'requestId': perspective,
            'expectedGeneration': self.generation(), 'items': [{'subjectId': S, 'subject': 'synthetic person',
                'kind': 'event', 'content': content, 'sourceIds': [SRC]}],
            'sourceRecords': [{'subjectId': S, 'sourceId': SRC, 'text': content,
                               'role': 'user', 'observedAt': NOW}]})['memoryIds'][0]

    def generation(self):
        return self.store.stats(SCOPE)['generation']

    def body(self, **extra):
        return {**SCOPE, 'subjectId': S, 'subjectIds': [S], 'expectedGeneration': self.generation(), **extra}

    def enable(self, config=None):
        self.store.reflection_config = copy.deepcopy(config if config is not None else configuration())
        self.store.reflection_backend = self.backend

    def count(self, table):
        return self.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0]

    def rpc(self, path, body):
        pipeline = MemoryPipeline(None)
        self.addCleanup(pipeline.close)
        app = SimpleNamespace(logger=logging.getLogger(__name__), pipeline=pipeline,
                              store_lease=lambda: nullcontext(self.store), _refresh_store=lambda: None,
                              policy=lambda *a, **kw: ({}, {'organization': {'enabled': False}}))
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(app=app)
        handler.path, handler.command = path, 'POST'
        handler.authorize = lambda: None
        handler.body = lambda: body
        sent = []
        handler.send_json = lambda status, result: sent.append((status, result))
        handler.dispatch_request()
        return sent[-1]

    def test_default_and_explicit_rules_never_call_injected_backend_or_accept_request_override(self):
        mid = self.seed()
        self.store.reflection_backend = self.backend
        for config in (None, {}, {'backend': 'rules'}):
            self.store.reflection_config = config
            result = self.api.generate(self.body(memoryIds=[mid], backend='model', reflection=configuration()))
            self.assertEqual(result['reflection']['provenance']['generator'], 'source-discipline-v1')
            self.assertNotIn('uncertainty', result['reflection'])
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.count('reflection_backend_usage'), 0)

    def test_all_required_disclosures_fail_closed_with_clear_dispatch_errors(self):
        mid = self.seed()
        for field in ('vendor', 'purpose', 'dataSent', 'budget'):
            with self.subTest(field=field):
                cfg = configuration()
                del cfg[field]
                self.enable(cfg)
                status, response = self.rpc('/reflection/generate', self.body(memoryIds=[mid]))
                self.assertEqual(status, 400, response)
                self.assertIn(field, response['error'])
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.count('memory_reflections'), 0)

    def test_model_config_without_an_injected_adapter_has_no_fallback_call(self):
        mid = self.seed()
        self.enable()
        self.store.reflection_backend = None
        with self.assertRaisesRegex(ReflectionBackendError, 'not installed'):
            self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(self.count('reflection_backend_usage'), 0)

    def test_fake_output_stays_sourced_uncertain_candidate_then_separate_guidance_in_each_view(self):
        for view in ('self', 'user', 'third-person', 'hypothetical'):
            with self.subTest(view=view):
                mid = self.seed(view)
                self.enable(configuration(perspective=view))
                request = self.body(perspective=view, memoryIds=[mid])
                row = self.api.generate(request)['reflection']
                self.assertEqual(row['status'], 'candidate')
                self.assertFalse(row['evidence'])
                self.assertEqual(row['uncertainty'], UNCERTAIN)
                self.assertEqual(row['provenance']['uncertainty'], UNCERTAIN)
                self.assertEqual(row['provenance']['sourceIds'], [SRC])
                self.assertEqual(self.api.select(request)['items'], [])
                self.api.admit({**request, 'reflectionId': row['id']})
                pipeline = MemoryPipeline(None)
                try:
                    result = pipeline.recall(self.store, {**SCOPE, 'perspective': view,
                        'subjectIds': [S], 'query': 'synthetic mountain walk'}, {})
                finally:
                    pipeline.close()
                self.assertEqual([x['id'] for x in result['items']], [mid])
                self.assertEqual([x['id'] for x in result['reflections']], [row['id']])
        self.assertEqual(len(self.backend.calls), 4)
        self.assertEqual(self.count('memories'), 4)
        self.assertEqual(self.count('source_records'), 1)

    def test_disclosure_allowlist_omits_source_text_and_rejects_scope_widening(self):
        mid = self.seed()
        cfg = configuration()
        cfg['dataSent']['fields'] = ['memoryId', 'sourceIds']
        self.enable(cfg)
        self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(set(self.backend.calls[0]['memories'][0]), {'memoryId', 'sourceIds'})
        self.assertNotIn('synthetic mountain walk', json.dumps(self.backend.calls[0]))
        self.store.reflection_config['dataSent']['scope']['subjectId'] = 'd' * 64
        with self.assertRaisesRegex(ReflectionBackendError, 'scope mismatch'):
            self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(len(self.backend.calls), 1)

    def test_wrong_view_or_stale_generation_is_refused_before_call(self):
        mid = self.seed()
        self.enable()
        stale = self.api.generate(self.body(memoryIds=[mid], expectedGeneration=99))
        self.assertTrue(stale['stale'])
        with self.assertRaisesRegex(ValueError, 'same-perspective'):
            self.api.generate(self.body(memoryIds=[mid], perspective='user'))
        self.assertEqual(self.backend.calls, [])

    def test_structured_identity_fact_and_delete_actions_cannot_change_store(self):
        mid = self.seed()
        baseline = {table: [tuple(r) for r in self.store._db.execute('SELECT * FROM ' + table)]
                    for table in ('memories', 'sources', 'source_records', 'scopes')}
        for action in ('coreIdentity', 'canonicalFacts', 'permanentlyDelete'):
            with self.subTest(action=action):
                cfg = configuration()
                cfg['purpose'] += ' ' + action  # independent synthetic budget contract
                self.enable(cfg)
                self.backend.effect = lambda req, out: out.update({action: [mid]})
                with self.assertRaisesRegex(ReflectionBackendError, 'response fields'):
                    self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(self.count('memory_reflections'), 0)
        for table, rows in baseline.items():
            self.assertEqual([tuple(r) for r in self.store._db.execute('SELECT * FROM ' + table)], rows)

    def test_generated_inference_and_sources_cannot_be_reingested_as_canonical_facts(self):
        mid = self.seed()
        self.enable()
        row = self.api.generate(self.body(memoryIds=[mid]))['reflection']
        for marker in ({'origin': 'model_reflection'}, {'uncertainty': UNCERTAIN}, {'reflectionId': row['id']}):
            with self.subTest(marker=marker):
                with self.assertRaisesRegex(ValueError, 'canonical facts'):
                    self.store.remember(self.body(requestId='inference', items=[{
                        'subjectId': S, 'subject': 'synthetic person', 'kind': 'fact',
                        'content': row['content'], 'sourceIds': [SRC], **marker}]))
                with self.assertRaisesRegex(ValueError, 'canonical source records'):
                    self.store.remember(self.body(requestId='inference-source', items=[], sourceRecords=[{
                        'subjectId': S, 'sourceId': 'd' * 64, 'text': row['content'],
                        'observedAt': NOW, **marker}]))
        self.assertEqual(self.count('memories'), 1)
        self.assertEqual(self.count('source_records'), 1)

    def test_labels_survive_explicit_correction_and_revocation_never_deletes_sources(self):
        mid = self.seed()
        self.enable()
        row = self.api.generate(self.body(memoryIds=[mid]))['reflection']
        self.api.admit(self.body(reflectionId=row['id']))
        replacement = self.api.correct(self.body(reflectionId=row['id'], content='Check evidence first.'))['reflection']
        self.assertEqual(replacement['uncertainty'], UNCERTAIN)
        self.assertEqual(replacement['provenance']['uncertainty'], UNCERTAIN)
        self.assertEqual(replacement['status'], 'candidate')
        self.api.admit(self.body(reflectionId=replacement['id']))
        self.api.revoke(self.body(reflectionId=replacement['id']))
        self.assertEqual(self.count('memories'), 1)
        self.assertEqual(self.count('source_records'), 1)
        self.assertEqual(self.count('memory_reflections'), 2)
        self.assertEqual(len(self.backend.calls), 1)

    def test_same_generation_source_change_during_call_discards_output_but_charges_attempt(self):
        mid = self.seed()
        self.enable()
        def alter(req, response):
            self.assertFalse(self.store._db.in_transaction)
            self.store._db.execute("UPDATE source_records SET role='assistant'")
            self.store._db.commit()
        self.backend.effect = alter
        with self.assertRaisesRegex(ValueError, 'dependencies changed'):
            self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(self.count('memory_reflections'), 0)
        self.assertEqual(self.store._db.execute('SELECT calls FROM reflection_backend_usage').fetchone()[0], 1)

    def test_model_attempt_does_not_hold_store_lock_during_adapter_execution(self):
        mid = self.seed()
        self.enable()
        observed = []
        def inspect(req, response):
            def read():
                observed.append(self.store.stats(SCOPE)['generation'])
            thread = threading.Thread(target=read)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive(), 'backend ran while holding store lock')
        self.backend.effect = inspect
        self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(observed, [0])

    def test_managed_identity_aba_during_call_discards_candidate_and_preserves_core(self):
        from tests.test_managed_binding_memory import Fixture
        from core.memory.IdentityConstitution import IdentityDenied
        fixture = Fixture()
        self.addCleanup(fixture.close)
        mid, _ = fixture.seed('synthetic mountain walk')
        body = fixture.body(subjectId=S, memoryIds=[mid], expectedGeneration=fixture.gen())
        a, c = fixture.s._scope(body)
        fixture.s.reflection_config = configuration(accountScope=a, chatKey=c)
        before = [tuple(r) for r in fixture.s._db.execute('SELECT * FROM identity_instances')]
        fixture.s.reflection_backend = self.backend
        def switch(req, response):
            fixture.p.switch('B')
            fixture.p.switch('A')
        self.backend.effect = switch
        with self.assertRaises(IdentityDenied):
            ReflectionMemory(fixture.s).generate(body)
        self.assertEqual(fixture.s._db.execute('SELECT count(*) FROM memory_reflections').fetchone()[0], 0)
        self.assertEqual([tuple(r) for r in fixture.s._db.execute('SELECT * FROM identity_instances')], before)

    def test_durable_call_cap_survives_new_runner_restart_and_changed_budget(self):
        mid = self.seed()
        cfg = configuration()
        cfg['budget']['maxCalls'] = 1
        self.enable(cfg)
        self.api.generate(self.body(memoryIds=[mid]))
        with self.assertRaisesRegex(ReflectionBackendError, 'maxCalls'):
            ReflectionMemory(self.store).generate(self.body(memoryIds=[mid]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.sqlite3'
            import sqlite3
            db = sqlite3.connect(path)
            self.store._db.backup(db)
            db.close()
            with self.subTest(restart=True):
                reopened = MemoryStore(path, now=lambda: NOW, reflection=cfg, reflection_backend=self.backend)
                try:
                    with self.assertRaisesRegex(ReflectionBackendError, 'maxCalls'):
                        ReflectionMemory(reopened).generate(self.body(memoryIds=[mid]))
                finally:
                    reopened.close()
        self.store.reflection_config['budget']['maxChars'] += 100
        with self.assertRaisesRegex(ReflectionBackendError, 'maxCalls'):
            self.api.generate(self.body(memoryIds=[mid]))
        self.assertEqual(len(self.backend.calls), 1)

    def test_concurrent_generations_cannot_overspend_call_cap(self):
        mid = self.seed()
        cfg = configuration()
        cfg['budget']['maxCalls'] = 1
        self.enable(cfg)
        entered, release = threading.Event(), threading.Event()
        results, errors = [], []
        def wait(req, response):
            entered.set()
            if not release.wait(3):
                raise AssertionError('fake backend was not released')
        self.backend.effect = wait
        body = self.body(memoryIds=[mid])
        def generate():
            try:
                results.append(self.api.generate(body))
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=generate)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaisesRegex(ReflectionBackendError, 'maxCalls'):
                ReflectionMemory(self.store).generate(body)
        finally:
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(len(self.backend.calls), 1)

    def test_stopped_contract_and_uncertain_candidate_survive_restart(self):
        mid = self.seed()
        self.enable()
        row = self.api.generate(self.body(memoryIds=[mid]))['reflection']
        self.api.admit(self.body(reflectionId=row['id']))
        self.backend.effect = lambda req, out: out.update(uncertainty='verified_fact')
        with self.assertRaises(ReflectionBackendError):
            self.api.generate(self.body(memoryIds=[mid]))
        with tempfile.TemporaryDirectory() as directory:
            import sqlite3
            path = Path(directory) / 'synthetic.sqlite3'
            db = sqlite3.connect(path)
            self.store._db.backup(db)
            db.close()
            reopened = MemoryStore(path, now=lambda: NOW, reflection=configuration(), reflection_backend=self.backend)
            try:
                api = ReflectionMemory(reopened)
                current = api.select(self.body(memoryIds=[mid]))['items']
                self.assertEqual([item['id'] for item in current], [row['id']])
                self.assertEqual(current[0]['uncertainty'], UNCERTAIN)
                with self.assertRaisesRegex(ReflectionBackendError, 'stopped'):
                    api.generate(self.body(memoryIds=[mid]))
            finally:
                reopened.close()
        self.assertEqual(len(self.backend.calls), 2)

    def test_invalid_or_over_budget_response_stops_later_calls_even_after_rollback(self):
        mid = self.seed()
        for case in ('source', 'uncertainty', 'chars', 'tokens', 'cost', 'sensitive', 'exception'):
            with self.subTest(case=case):
                cfg = configuration()
                cfg['purpose'] += ' ' + case
                self.enable(cfg)
                def invalid(req, out):
                    if case == 'source': out['sourceIds'] = ['e' * 64]
                    elif case == 'uncertainty': out['uncertainty'] = 'verified_fact'
                    elif case == 'chars': out['content'] = 'x' * 401
                    elif case == 'tokens': out['usage']['outputTokens'] = 201
                    elif case == 'cost': out['usage']['cost'] = '0.11'
                    elif case == 'sensitive': out['content'] = 'password=synthetic-secret-value'
                    else: raise RuntimeError('private provider details')
                self.backend.effect = invalid
                calls = len(self.backend.calls)
                with self.assertRaises(ReflectionBackendError) as error:
                    self.api.generate(self.body(memoryIds=[mid]))
                self.assertNotIn('private provider details', str(error.exception))
                self.assertFalse(self.store._db.in_transaction)
                with self.assertRaisesRegex(ReflectionBackendError, 'stopped'):
                    self.api.generate(self.body(memoryIds=[mid]))
                self.assertEqual(len(self.backend.calls), calls + 1)
        self.assertEqual(self.count('memory_reflections'), 0)

    def test_service_loads_only_host_config_and_injected_backend_without_opening_sockets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'config').mkdir()
            config_file = root / 'config' / 'wechatagent.json'
            cfg = configuration()
            config_file.write_text(json.dumps({'memory': {'reflection': cfg}}), encoding='utf-8')
            app = MemoryApplication(root, reflection_backend=self.backend)
            try:
                self.assertEqual(app.store.reflection_config, cfg)
                self.assertIs(app.store.reflection_backend, self.backend)
                cfg['purpose'] = 'A revised synthetic purpose'
                config_file.write_text(json.dumps({'memory': {'reflection': cfg}}), encoding='utf-8')
                app._refresh_store()
                self.assertEqual(app.store.reflection_config, cfg)
                self.assertEqual(self.backend.calls, [])
            finally:
                app.close()


if __name__ == '__main__':
    unittest.main()

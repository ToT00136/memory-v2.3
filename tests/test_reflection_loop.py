"""Offline lifecycle through the actual Store, Pipeline and socket-free Handler."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import json
import logging
import tempfile
import unittest
from contextlib import closing, nullcontext
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.MemoryStore import MemoryStore
from core.memory.ReflectionMemory import ReflectionMemory
from services.MemoryService import Handler

A, S, SOURCE = 'a' * 64, 'b' * 64, 'c' * 64
CHAT = 'wechat:private:991234'
SCOPE = {'accountScope': A, 'chatKey': CHAT}
NOW = 1800000000000
VIEWS = ('self', 'user', 'third-person', 'hypothetical')


class ReflectionLoopTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket', side_effect=AssertionError('offline test attempted a socket'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.store = MemoryStore(':memory:', now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.reflection = ReflectionMemory(self.store)
        self.app = SimpleNamespace(logger=logging.getLogger(__name__))
        self.pipeline = MemoryPipeline(self.app)
        self.addCleanup(self.pipeline.close)
        self.app.pipeline = self.pipeline
        self.app.store_lease = lambda: nullcontext(self.store)
        self.app._refresh_store = lambda: None
        self.app.policy = lambda *args, **kwargs: ({}, {'organization': {'enabled': False}})

    def seed(self, perspective='self', *, source=SOURCE, content='synthetic mountain walk', supersedes=None):
        item = {'subjectId': S, 'subject': 'synthetic person', 'kind': 'event', 'content': content,
                'importance': .8, 'confidence': .9, 'sourceIds': [source]}
        if supersedes:
            item['supersedes'] = supersedes
        result = self.store.remember({**SCOPE, 'perspective': perspective,
            'expectedGeneration': self.generation(), 'requestId': source + content,
            'items': [item], 'sourceRecords': [{'subjectId': S, 'sourceId': source,
                'text': content, 'observedAt': NOW, 'role': 'user'}]})
        return result['memoryIds'][0]

    def generation(self):
        return self.store.stats(SCOPE)['generation']

    def request(self, perspective='self', **extra):
        return {**SCOPE, 'perspective': perspective, 'subjectId': S,
                'expectedGeneration': self.generation(), **extra}

    def recall(self, perspective='self'):
        return self.pipeline.recall(self.store, {**SCOPE, 'perspective': perspective,
            'subjectIds': [S], 'query': 'synthetic mountain walk', 'limit': 8}, {})

    def generate(self, mid, perspective='self'):
        return self.reflection.generate(self.request(perspective, memoryIds=[mid]))['reflection']

    def admit(self, record, perspective='self'):
        return self.reflection.admit(self.request(perspective, reflectionId=record['id']))

    def check(self, record, perspective='self', **extra):
        return self.reflection.revalidate({**self.request(perspective,
            subjectIds=[S], reflectionIds=[record['id']]), **extra})

    def rpc(self, path, body):
        # Call the real dispatcher without constructing a server or reading config.
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(app=self.app)
        handler.path, handler.command = path, 'POST'
        handler.authorize = lambda: None
        handler.body = lambda: {**SCOPE, **body}
        sent = []
        handler.send_json = lambda status, result: sent.append((status, result))
        handler.dispatch_request()
        self.assertEqual(len(sent), 1)
        return sent[0]

    def test_full_generate_provenance_admit_recall_correct_revoke_loop(self):
        mid = self.seed()
        candidate = self.generate(mid)
        self.assertEqual(candidate['status'], 'candidate')
        self.assertEqual(candidate['provenance']['memoryIds'], [mid])
        self.assertEqual(candidate['provenance']['sourceIds'], [SOURCE])
        self.assertEqual(candidate['provenance']['dependencies'][0]['sourceReferences'][0]['role'], 'user')
        self.assertFalse(candidate['evidence'])
        self.assertEqual(self.recall()['reflections'], [])
        self.admit(candidate)
        recalled = self.recall()
        self.assertEqual([x['id'] for x in recalled['items']], [mid])
        self.assertEqual([x['id'] for x in recalled['reflections']], [candidate['id']])
        replacement = self.reflection.correct(self.request(reflectionId=candidate['id'],
            content='Check the author and the latest correction before recalling.'))['reflection']
        self.assertEqual(replacement['supersedes'], candidate['id'])
        self.assertNotEqual(candidate['id'], replacement['id'])
        self.assertEqual(self.check(candidate)['items'], [])
        self.assertEqual(self.recall()['reflections'], [])
        self.admit(replacement)
        self.assertEqual([x['id'] for x in self.recall()['reflections']], [replacement['id']])
        previous_generation = self.generation()
        revoked = self.reflection.revoke(self.request(reflectionId=replacement['id']))
        self.assertEqual(revoked['generation'], previous_generation + 1)
        self.assertEqual(self.check(replacement)['items'], [])
        self.assertEqual(self.recall()['reflections'], [])
        with self.assertRaises(ValueError):
            self.admit(replacement)
        self.assertEqual(self.reflection.revoke(self.request(reflectionId=replacement['id']))['generation'], revoked['generation'])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0], 1)
        statuses = [r[0] for r in self.store._db.execute("SELECT event FROM audit_events WHERE event LIKE 'reflection_%'")]
        for event in ('reflection_generated', 'reflection_admitted', 'reflection_corrected', 'reflection_revoked'):
            self.assertIn(event, statuses)

    def test_all_four_views_have_independent_fact_and_reflection_recall(self):
        mids, reflections = {}, {}
        for view in VIEWS:
            mids[view] = self.seed(view)
            reflections[view] = self.generate(mids[view], view)
            self.admit(reflections[view], view)
        self.assertEqual(len(set(mids.values())), 4)
        self.assertEqual(len({r['id'] for r in reflections.values()}), 4)
        for view in VIEWS:
            with self.subTest(view=view):
                result = self.recall(view)
                self.assertEqual([x['id'] for x in result['items']], [mids[view]])
                self.assertEqual([x['id'] for x in result['reflections']], [reflections[view]['id']])
                for other in VIEWS:
                    if other == view:
                        continue
                    self.assertEqual(self.check(reflections[other], view)['items'], [])
                    with self.assertRaises(ValueError):
                        self.generate(mids[other], view)

    def test_reflections_cannot_be_revalidated_as_facts_or_excerpts(self):
        record = self.generate(self.seed())
        self.admit(record)
        body = self.request(subjectIds=[S], memoryIds=[record['id']])
        self.assertEqual(self.store.revalidate(body)['items'], [])
        self.assertEqual(self.store.evidence(body)['items'], [])
        with self.assertRaises(ValueError):
            self.store.remember({**self.request(), 'requestId': 'reflection-as-fact',
                'items': [{'subjectId': S, 'subject': 'synthetic', 'kind': 'reflection',
                           'content': record['content'], 'sourceIds': [SOURCE]}]})
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)

    def test_source_addition_in_same_generation_invalidates_provenance(self):
        mid = self.seed()
        record = self.generate(mid)
        self.admit(record)
        self.seed(source='d' * 64)
        self.assertEqual(self.generation(), 0)
        self.assertEqual(self.check(record)['items'], [])
        self.assertEqual(self.recall()['reflections'], [])
        with self.assertRaises(ValueError):
            self.admit(record)

    def test_canonical_correction_forget_and_source_revocation_invalidate(self):
        for mutation in ('correction', 'forget', 'source'):
            with self.subTest(mutation=mutation):
                source = {'correction': 'e', 'forget': 'f', 'source': '1'}[mutation] * 64
                mid = self.seed(source=source, content='synthetic mountain walk ' + mutation)
                record = self.generate(mid)
                self.admit(record)
                if mutation == 'correction':
                    self.seed(source='2' * 64, content='synthetic corrected mountain walk', supersedes=mid)
                elif mutation == 'forget':
                    self.store.forget(self.request(memoryId=mid, subjectId=None))
                else:
                    self.store.revoke_source(self.request(sourceId=source))
                self.assertEqual(self.check(record)['items'], [])
                row = self.store._db.execute('SELECT status,content FROM memory_reflections WHERE id=?', (record['id'],)).fetchone()
                self.assertEqual(tuple(row), ('revoked', ''))

    def test_stale_foreign_and_invalid_admission_fail_without_partial_writes(self):
        mid = self.seed()
        count = lambda: self.store._db.execute('SELECT count(*) FROM memory_reflections').fetchone()[0]
        self.assertTrue(self.reflection.generate(self.request(memoryIds=[mid], expectedGeneration=8))['stale'])
        for extra in ({'subjectId': 'd' * 64}, {'chatKey': 'wechat:private:991235'},
                      {'accountScope': 'e' * 64}, {'memoryIds': [mid] * 9}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.reflection.generate({**self.request(memoryIds=[mid]), **extra})
        self.assertEqual(count(), 0)
        record = self.generate(mid)
        self.admit(record)
        for extra in ({'subjectIds': ['d' * 64]}, {'chatKey': 'wechat:private:991235'},
                      {'accountScope': 'e' * 64}, {'expectedGeneration': 12}):
            self.assertEqual(self.check(record, **extra)['items'], [])

    def test_real_dispatcher_lifecycle_all_views_without_sockets(self):
        for view in VIEWS:
            mid = self.seed(view)
            request = self.request(view, memoryIds=[mid])
            status, generated = self.rpc('/reflection/generate', request)
            self.assertEqual(status, 200, generated)
            rid = generated['reflection']['id']
            status, admitted = self.rpc('/reflection/admit', self.request(view, reflectionId=rid))
            self.assertEqual(status, 200, admitted)
            self.assertEqual(admitted['reflection']['status'], 'admitted')
            status, result = self.rpc('/recall', {'perspective': view, 'subjectIds': [S],
                                                'query': 'synthetic mountain walk'})
            self.assertEqual(status, 200, result)
            self.assertEqual([x['id'] for x in result['reflections']], [rid])
            status, checked = self.rpc('/reflection/revalidate', self.request(view, subjectIds=[S], reflectionIds=[rid]))
            self.assertEqual(status, 200, checked)
            self.assertEqual([x['id'] for x in checked['items']], [rid])
            status, corrected = self.rpc('/reflection/correct', self.request(view, reflectionId=rid, content='Use current evidence only.'))
            self.assertEqual(status, 200, corrected)
            status, revoked = self.rpc('/reflection/revoke', self.request(view, reflectionId=corrected['reflection']['id']))
            self.assertEqual(status, 200, revoked)
            self.assertTrue(revoked['revoked'])

    def test_reflections_and_terminal_revocation_survive_temp_store_reopen(self):
        # Backup only the synthetic in-memory fixture into a disposable database.
        mid = self.seed()
        record = self.generate(mid)
        self.admit(record)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.sqlite3'
            import sqlite3
            with closing(sqlite3.connect(path)) as target:
                self.store._db.backup(target)
            reopened = MemoryStore(path, now=lambda: NOW)
            try:
                response = ReflectionMemory(reopened).revalidate(self.request(
                    subjectIds=[S], reflectionIds=[record['id']]))
                self.assertEqual(response['items'][0]['provenance'], record['provenance'])
                ReflectionMemory(reopened).revoke(self.request(reflectionId=record['id']))
            finally:
                reopened.close()
            reopened = MemoryStore(path, now=lambda: NOW)
            try:
                response = ReflectionMemory(reopened).revalidate(self.request(
                    subjectIds=[S], reflectionIds=[record['id']], expectedGeneration=1))
                self.assertEqual(response['items'], [])
                with self.assertRaises(ValueError):
                    ReflectionMemory(reopened).admit(self.request(reflectionId=record['id'], expectedGeneration=1))
            finally:
                reopened.close()

    def test_role_change_and_pending_generation_change_block_admission(self):
        mid = self.seed()
        candidate = self.generate(mid)
        self.store._db.execute("UPDATE source_records SET role='assistant'")
        self.store._db.commit()
        with self.assertRaises(ValueError):
            self.admit(candidate)
        candidate = self.generate(mid)
        self.store.forget(self.request(subjectId='d' * 64))
        with self.assertRaises(ValueError):
            self.admit(candidate)

    def test_limits_report_truncation_and_caller_transactions_are_preserved(self):
        mid = self.seed()
        for _ in range(5):
            self.admit(self.generate(mid))
        selected = self.reflection.select(self.request(subjectIds=[S], memoryIds=[mid], limit=2))
        self.assertEqual(len(selected['items']), 2)
        self.assertTrue(selected['budgetExhausted'])
        body = self.request(memoryIds=[mid])
        self.store._db.execute('BEGIN')
        with self.assertRaises(ValueError):
            self.reflection.generate(body)
        self.assertTrue(self.store._db.in_transaction)
        self.store._db.rollback()

    def test_managed_identity_switch_and_aba_during_read_never_expose_old_reflection(self):
        from tests.test_managed_binding_memory import Fixture
        from core.memory.IdentityConstitution import IdentityDenied
        fixture = Fixture()
        self.addCleanup(fixture.close)
        mid, _ = fixture.seed('synthetic source-backed mountain walk')
        api = ReflectionMemory(fixture.s)
        body = fixture.body(subjectId=S, memoryIds=[mid], expectedGeneration=fixture.gen())
        record = api.generate(body)['reflection']
        api.admit({**body, 'reflectionId': record['id']})
        original = api._dependency
        for aba in (False, True):
            with self.subTest(aba=aba):
                fixture.p.switch('A')
                def switched(*args):
                    dependency = original(*args)
                    fixture.p.switch('B')
                    if aba:
                        fixture.p.switch('A')
                    return dependency
                with patch.object(api, '_dependency', side_effect=switched):
                    with self.assertRaises(IdentityDenied):
                        api.revalidate({**body, 'reflectionIds': [record['id']]})
                self.assertFalse(fixture.s._db.in_transaction)

    def test_managed_identity_switch_during_generation_or_admission_rolls_back(self):
        from tests.test_managed_binding_memory import Fixture
        from core.memory.IdentityConstitution import IdentityDenied
        fixture = Fixture()
        self.addCleanup(fixture.close)
        mid, _ = fixture.seed('synthetic source-backed mountain walk')
        api = ReflectionMemory(fixture.s)
        body = fixture.body(subjectId=S, memoryIds=[mid], expectedGeneration=fixture.gen())
        original = api._dependency
        def switched(*args):
            dependency = original(*args)
            fixture.p.switch('B')
            return dependency
        with patch.object(api, '_dependency', side_effect=switched):
            with self.assertRaises(IdentityDenied):
                api.generate(body)
        self.assertEqual(fixture.s._db.execute('SELECT count(*) FROM memory_reflections').fetchone()[0], 0)
        fixture.p.switch('A')
        record = api.generate(body)['reflection']
        with patch.object(api, '_dependency', side_effect=switched):
            with self.assertRaises(IdentityDenied):
                api.admit({**body, 'reflectionId': record['id']})
        self.assertEqual(fixture.s._db.execute('SELECT status FROM memory_reflections WHERE id=?', (record['id'],)).fetchone()[0], 'candidate')

    def test_adaptive_pipeline_consumes_only_separate_admitted_guidance(self):
        mid = self.seed()
        record = self.generate(mid)
        self.admit(record)
        result = self.pipeline.recall(self.store, {**SCOPE, 'subjectIds': [S],
            'query': 'synthetic mountain walk',
            'plan': {'action': 'recall', 'intent': 'explicit_recall', 'types': [],
                     'candidateLimit': 12, 'limit': 8, 'expandEvidence': True,
                     'evidenceLimit': 2, 'evidenceChars': 800}}, {'reranker': {'enabled': False}})
        self.assertEqual([x['id'] for x in result['items']], [mid])
        self.assertEqual([x['id'] for x in result['reflections']], [record['id']])
        self.assertEqual(result['evidence'][0]['memoryIds'], [mid])

    def test_dispatcher_writes_evidence_stats_and_forget_keep_views_independent(self):
        import time
        mids = {}
        for view in VIEWS:
            status, written = self.rpc('/remember', self.request(view,
                requestId='same-api-request', items=[{'subjectId': S, 'subject': 'synthetic',
                    'kind': 'event', 'content': 'synthetic mountain walk', 'sourceIds': [SOURCE]}],
                sourceRecords=[{'subjectId': S, 'sourceId': SOURCE, 'role': 'user',
                    'text': 'synthetic mountain walk', 'observedAt': int(time.time() * 1000) - 1000}]))
            self.assertEqual(status, 200, written)
            mids[view] = written['memoryIds'][0]
            self.assertEqual([x['perspective'] for x in written['facts']], [view])
        self.assertEqual(len(set(mids.values())), 4)
        for view in VIEWS:
            status, evidence = self.rpc('/evidence', self.request(view, subjectIds=[S], memoryIds=list(mids.values())))
            self.assertEqual(status, 200, evidence)
            self.assertEqual(evidence['items'][0]['memoryIds'], [mids[view]])
            status, stats = self.rpc('/stats', self.request(view))
            self.assertEqual(status, 200, stats)
            self.assertEqual(stats['active'], 1)
        status, forgotten = self.rpc('/forget', self.request('user', memoryId=mids['user'], subjectId=None))
        self.assertEqual(status, 200, forgotten)
        self.assertEqual(forgotten['memoryIds'], [mids['user']])
        for view in ('self', 'third-person', 'hypothetical'):
            status, evidence = self.rpc('/evidence', self.request(view, subjectIds=[S], memoryIds=list(mids.values())))
            self.assertEqual(status, 200, evidence)
            self.assertEqual(evidence['items'][0]['memoryIds'], [mids[view]])


if __name__ == '__main__':
    unittest.main()

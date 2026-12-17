"""Offline seams: real memory components, RAM SQLite, no host/model transport."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import unittest
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.WriteJournal import WriteJournal

A, S, SOURCE = 'a' * 64, 'b' * 64, 'c' * 64
C = 'wechat:private:600006'
SCOPE = {'accountScope': A, 'chatKey': C}


class CognitivePipelineSeams(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: 1800000000000,
            inertia={'enabled': True}, gestalt={'enabled': True})
        self.addCleanup(self.store._db.close)
        self.pipeline = MemoryPipeline(object())
        self.addCleanup(self.pipeline.close)

    def body(self, request='seed', source=SOURCE, content='synthetic mountain walk', **extra):
        return {**SCOPE, 'requestId': request, 'expectedGeneration': 0,
            'sourceRecords': [{'subjectId': S, 'sourceId': source, 'text': content,
                'observedAt': 1800000000000, 'truncated': False, 'role': 'user'}],
            'items': [{'subjectId': S, 'subject': 'fixture', 'kind': 'event',
                'content': content, 'sourceIds': [source], 'confidence': .8,
                'importance': .7}], **extra}

    def seed(self):
        self.store.remember(self.body())
        return self.store._db.execute('SELECT id FROM memories').fetchone()[0]

    def signal(self, mid, generation=0):
        return self.store.record_inertia({**SCOPE, 'expectedGeneration': generation,
            'eventId': 'synthetic-turn', 'contextKey': 'walk',
            'items': [{'memoryId': mid, 'subjectId': S, 'signal': 'recall'}]})

    def complete(self, mid):
        return self.store.gestalt_complete({**SCOPE, 'expectedGeneration': 0,
            'memoryId': mid})['gestalt']

    def test_receipt_replay_preserves_both_derivatives_without_encoding(self):
        mid = self.seed()
        self.assertEqual(self.signal(mid)['recorded'], 1)
        gestalt = self.complete(mid)
        before = self.store._db.execute('SELECT confidence FROM memories').fetchone()[0]
        with patch.object(self.store, '_encode', side_effect=AssertionError('replay encoded')):
            replay = self.store.remember(self.body())
        self.assertTrue(replay['ok'])
        self.assertEqual(self.signal(mid)['duplicates'], 1)
        self.assertEqual(self.complete(mid)['id'], gestalt['id'])
        result = self.pipeline._recall_impl(self.store,
            {**SCOPE, 'query': 'synthetic mountain walk', 'subjectIds': [S]}, {})
        self.assertEqual([x['id'] for x in result['items']], [mid])
        self.assertEqual(result['items'][0]['confidence'], before)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources').fetchone()[0], 1)
        self.assertNotIn(gestalt['id'], [x['id'] for x in result['items']])

    def test_forget_fences_journal_and_both_cognitive_routes(self):
        mid = self.seed()
        self.signal(mid); self.complete(mid)
        journal = WriteJournal(self.store)
        journal.enqueue({**SCOPE, 'requestId': 'pending', 'expectedGeneration': 0,
            'subjectIds': [S], 'sourceIds': [SOURCE], 'text': 'synthetic mountain walk',
            'observations': [{'subjectId': S, 'subject': 'fixture', 'sourceId': SOURCE,
                'text': 'synthetic mountain walk', 'sourceText': 'synthetic mountain walk',
                'at': 1800000000000}]})
        forgotten = self.store.forget({**SCOPE, 'memoryId': mid})
        self.assertEqual(forgotten['generation'], 1)
        self.assertEqual(self.signal(mid)['recorded'], 0)
        self.assertTrue(self.signal(mid)['rejected'])
        with self.assertRaises(ValueError): self.complete(mid)
        self.assertEqual(self.store.gestalt_list(SCOPE)['items'], [])
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(journal.claim({**SCOPE, 'workerId': 'offline'})['items'], [])
        with patch.object(self.store, '_encode', side_effect=AssertionError('stale encoded')):
            self.assertTrue(self.store.remember(self.body(request='late'))['stale'])

    def test_same_generation_source_addition_invalidates_both_bases(self):
        mid = self.seed()
        self.signal(mid); old = self.complete(mid)
        self.store.remember(self.body(request='second-source', source='d' * 64))
        self.assertEqual(self.store._generation(A, C), 0)
        self.assertEqual(self.store.inertia.load([mid]), {})
        new = self.complete(mid)
        self.assertNotEqual(old['id'], new['id'])
        self.assertFalse(new['reused'])
        self.assertEqual(self.signal(mid)['recorded'], 1)
        self.assertEqual(self.store.inertia.load([mid])[mid]['signals']['recalls'], 1)

    def test_forget_during_rerank_drops_fact_and_cognitive_dependencies(self):
        mid = self.seed()
        self.signal(mid); self.complete(mid)
        class Ranker:
            def rank(_, query, items, budget_ms):
                self.store.forget({**SCOPE, 'memoryId': mid})
                return {'status': 'reranked', 'items': [dict(x, rerankScore=.9) for x in items]}
        self.pipeline.configure = lambda cfg: None
        self.pipeline.reranker = Ranker()
        self.pipeline.reranker.dispose = lambda: None
        result = self.pipeline._recall_impl(self.store,
            {**SCOPE, 'query': 'synthetic mountain walk', 'subjectIds': [S]},
            {'reranker': {'enabled': True}})
        self.assertEqual(result['items'], [])
        self.assertTrue(result['staleAfterRecall'])
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(self.store.gestalt_list(SCOPE)['items'], [])

    def test_source_revocation_clears_derivatives_and_rejects_late_signals(self):
        mid = self.seed()
        self.signal(mid); self.complete(mid)
        result = self.store.revoke_source({**SCOPE, 'subjectId': S,
            'sourceId': SOURCE, 'expectedGeneration': 0})
        self.assertTrue(result['sourceRevoked'])
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(self.store.gestalt_list(SCOPE)['items'], [])
        self.assertEqual(self.signal(mid, result['generation'])['recorded'], 0)
        for table in ('memory_inertia', 'memory_gestalts', 'memory_gestalt_sources'):
            self.assertEqual(self.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)

    def test_donor_revocation_removes_seed_hypothesis_without_deleting_seed(self):
        seed = self.seed()
        donor_body = self.body(request='donor', source='d' * 64,
            content='synthetic mountain walk with companions')
        donor_body['items'][0]['slot'] = 'mountain_trip'
        self.store.remember(donor_body)
        donor = self.store._db.execute('SELECT id FROM memories WHERE id<>?', (seed,)).fetchone()[0]
        gestalt = self.complete(seed)
        self.assertEqual(len(gestalt['completions']), 1)
        completion = gestalt['completions'][0]
        self.assertEqual(completion['value'], 'mountain_trip')
        self.assertEqual(completion['sourceMemoryIds'], [donor])
        self.assertEqual(gestalt['status'], 'hypothesis')
        self.assertFalse(gestalt['evidence'])
        self.assertIsNone(self.store._db.execute('SELECT slot FROM memories WHERE id=?', (seed,)).fetchone()[0])
        self.store.revoke_source({**SCOPE, 'subjectId': S, 'sourceId': 'd' * 64,
            'expectedGeneration': 0})
        self.assertEqual(self.store.gestalt_list(SCOPE)['items'], [])
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?', (seed,)).fetchone()[0], 1)
        result = self.pipeline._recall_impl(self.store,
            {**SCOPE, 'query': 'synthetic mountain walk', 'subjectIds': [S]}, {})
        self.assertEqual([x['id'] for x in result['items']], [seed])

    def test_legacy_self_domain_cannot_admit_other_perspectives(self):
        mid = self.seed()
        for view in ('user', 'third-person', 'hypothetical'):
            with self.subTest(view=view):
                response = self.store.record_inertia({**SCOPE, 'expectedGeneration': 0,
                    'eventId': 'other-view', 'items': [{'memoryId': mid,
                        'subjectId': S, 'perspective': view, 'signal': 'recall'}]})
                self.assertEqual(response['recorded'], 0)
                self.assertEqual(len(response['rejected']), 1)
                with self.assertRaises(ValueError):
                    self.store.gestalt_complete({**SCOPE, 'expectedGeneration': 0,
                        'memoryId': mid, 'perspective': view})
        self.assertEqual(self.store.inertia.stats()['rows'], 0)
        self.assertEqual(self.store.gestalt_list(SCOPE)['items'], [])

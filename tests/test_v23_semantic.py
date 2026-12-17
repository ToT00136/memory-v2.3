"""Real local ONNX through v2 HTTP boundary; only generated, disposable scopes."""
import copy
from pathlib import Path
import sqlite3
import struct
import unittest
from unittest.mock import patch

from core.memory.StoreFactory import MemoryStoreFactory, create_embedder
from services.MemoryService import MemoryApplication
import tests.test_v23_api as api

ROOT = Path(__file__).resolve().parents[1]


class LocalV2SemanticTests(unittest.TestCase):
    call = api.V2ApiTests.call
    capabilities = api.V2ApiTests.capabilities

    def setUp(self):
        api.V2ApiTests.setUp(self)
        self.app.close()
        self.app = MemoryApplication(self.tmp.name, configuration=self.config, resource_dir=ROOT)
        self.addCleanup(self.app.close)

    def seed(self, subject='project:demo', perspective='self', generation=0, suffix=''):
        contents = [('fact', '我对花生过敏'), ('preference', '我不喜欢冗长的回复'), ('commitment', '周五前交论文初稿')]
        items, records = [], []
        for i, (kind, content) in enumerate(contents):
            ref = {'subjectId': subject, 'sourceId': 'synthetic-' + str(i) + suffix}
            items.append({'subjectId': subject, 'kind': kind, 'content': content, 'sourceRefs': [ref]})
            records.append({**ref, 'kind': 'synthetic', 'content': content, 'observedAt': '2026-01-01T00:00:00Z'})
        status, saved = self.call('remember', {'expectedGeneration': generation, 'idempotencyKey': 'seed' + suffix,
            'perspective': perspective, 'items': items, 'sourceRecords': records})
        self.assertEqual(status, 200, saved)
        return saved

    def test_main_api_uses_real_512d_model_and_semantic_not_substring_hits(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('network forbidden')):
            self.seed()
            caps = self.capabilities()[1]['data']
            self.assertEqual(caps['retrieval'], 'hybrid')
            self.assertEqual(caps['embedding']['backend'], 'onnx-cpu')
            self.assertEqual(caps['embedding']['dimension'], 512)
            runtime = next(iter(self.app.v2.runtimes.values()))
            self.assertIs(runtime.store.embedder, self.app.embedder)
            self.assertEqual(runtime.db.execute('SELECT COUNT(*) FROM memories WHERE dimension=512 AND vector_blob IS NOT NULL').fetchone()[0], 3)
            for query, expected in [('回复长度有什么要求', '我不喜欢冗长的回复'), ('什么时候交论文', '周五前交论文初稿')]:
                with self.subTest(query=query):
                    status, response = self.call('recall', {'query': query, 'subjectIds': ['project:demo']})
                    self.assertEqual(status, 200, response)
                    item = response['data']['items'][0]
                    self.assertEqual(item['content'], expected)
                    self.assertFalse(item['retrievalSignals']['lexicalHit'])
                    self.assertGreaterEqual(item['retrievalSignals']['semanticScore'], .55)
            self.assertEqual(self.call('recall', {'query': 'deadline'})[1]['data']['items'], [])

    def test_peanut_query_reports_actual_score_and_never_invents_a_threshold_pass(self):
        self.seed()
        runtime = next(iter(self.app.v2.runtimes.values()))
        query = '坚果类食物我有什么禁忌'
        vector = runtime.store._encode([query])[2][0]
        row = runtime.db.execute('SELECT dimension,vector_blob FROM memories WHERE kind=?', ('fact',)).fetchone()
        stored = struct.unpack('<' + 'f' * row['dimension'], row['vector_blob'])
        actual = sum(a*b for a,b in zip(vector, stored))
        result = self.call('recall', {'query': query})[1]['data']['items']
        self.assertEqual(any(i['content'] == '我对花生过敏' for i in result), actual >= .55)
        # An explicit lower configured threshold demonstrates the vector path;
        # it is not used as a new default or reported as a calibrated solution.
        self.config.value['memory']['embedding'] = {'semanticThreshold': .35}
        result = self.call('recall', {'query': query})[1]['data']['items']
        peanut = next(i for i in result if i['content'] == '我对花生过敏')
        self.assertAlmostEqual(peanut['retrievalSignals']['semanticScore'], actual, places=5)
        self.assertFalse(peanut['retrievalSignals']['lexicalHit'])

    def test_explicit_lexical_policy_and_bounded_old_vector_backfill(self):
        self.config.value['memory']['embedding'] = {'backend': 'lexical'}
        saved = self.seed()
        self.assertEqual(self.capabilities()[1]['data']['retrieval'], 'lexical')
        self.assertEqual(self.call('recall', {'query': '坚果类食物我有什么禁忌'})[1]['data']['items'], [])
        self.config.value['memory']['embedding'] = {'backend': 'onnx', 'reindexBatchSize': 1}
        status, response = self.call('recall', {'query': '什么时候交论文'})
        self.assertEqual(status, 200, response)
        runtime = next(iter(self.app.v2.runtimes.values()))
        self.assertEqual(response['data']['retrieval']['indexing']['status'], 'queued')
        self.assertTrue(runtime.indexer.wait_idle(10))
        self.assertIsNone(runtime.indexer.error)
        self.assertEqual(runtime.indexer.updated, 3)
        self.assertTrue(self.call('recall', {'query': '回复长度有什么要求'})[1]['data']['items'])
        runtime = next(iter(self.app.v2.runtimes.values()))
        self.assertEqual(runtime.db.execute('SELECT COUNT(*) FROM memories').fetchone()[0], 3)

    def test_dense_recall_still_enforces_subject_view_and_revocation(self):
        saved = self.seed(subject='project:other')
        self.assertEqual(self.call('recall', {'query': '坚果类食物我有什么禁忌', 'subjectIds': ['project:demo']})[1]['data']['items'], [])
        self.assertEqual(self.call('recall', {'query': '坚果类食物我有什么禁忌', 'perspective': 'user'})[1]['data']['items'], [])
        status, revoked = self.call('revoke-source', {'expectedGeneration': saved['memoryGeneration'],
            'idempotencyKey': 'remove-peanut', 'sourceRefs': [{'subjectId': 'project:other', 'sourceId': 'synthetic-0'}]})
        self.assertEqual(status, 200, revoked)
        self.assertEqual(self.call('recall', {'query': '坚果类食物我有什么禁忌'})[1]['data']['items'], [])

    def test_fact_projections_never_select_star_or_copy_vector_blobs(self):
        self.seed()
        runtime = next(iter(self.app.v2.runtimes.values()))
        queries = []; runtime.db.set_trace_callback(queries.append)
        try:
            self.assertTrue(self.call('recall', {'query': '什么时候交论文'})[1]['data']['items'])
        finally:
            runtime.db.set_trace_callback(None)
        self.assertFalse(any('SELECT * FROM memories' in q for q in queries))
        self.assertFalse(any('SELECT * FROM memories WHERE id=' in q for q in queries))

    def test_mixed_old_model_dimensions_do_not_break_dense_matrix(self):
        self.seed()
        runtime = next(iter(self.app.v2.runtimes.values()))
        with runtime.db:
            runtime.db.execute('UPDATE memories SET model=?,dimension=2,vector_blob=? WHERE kind=?',
                ('unrelated-old-model', struct.pack('<ff', 1, 0), 'preference'))
        self.call('recall', {'query': '回复长度有什么要求'})
        self.assertTrue(runtime.indexer.wait_idle(10))
        self.assertTrue(self.call('recall', {'query': '回复长度有什么要求'})[1]['data']['items'])


class FactoryBoundaryTests(unittest.TestCase):
    def test_auto_fallback_disabled_override_and_scope_deep_merge(self):
        from memory_service.configuration import scope_memory_policy
        policy = scope_memory_policy({'memory': {'embedding': {'backend': 'lexical', 'semanticThreshold': .7}}},
                                    {'memory': {'embedding': {'reindexBatchSize': 3}}})
        self.assertEqual(policy['embedding']['backend'], 'lexical')
        self.assertEqual(create_embedder(ROOT, policy)[1]['reason'], 'explicitly_disabled')
        self.assertEqual(create_embedder(ROOT / 'not-an-asset-directory', {})[1]['reason'], 'local_model_absent')
        self.assertFalse(create_embedder(ROOT, {'embedding': {'enabled': False}})[1]['available'])
        self.assertFalse(create_embedder(ROOT, {'embedding': False})[1]['available'])
        for invalid in (True, [], 0, 'onnx'):
            with self.assertRaises(ValueError): create_embedder(ROOT, {'embedding': invalid})

    def test_invalid_threshold_is_not_silently_changed_or_enabled(self):
        factory = MemoryStoreFactory(ROOT)
        for threshold in (-1, 2, True, float('nan')):
            with self.assertRaises(ValueError):
                factory.configure(None, {'embedding': {'semanticThreshold': threshold}})

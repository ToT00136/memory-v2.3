"""Owner policy over isolated copies of a synthetic store; no models or services."""
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.memory.MemoryStore import MemoryStore

A, S, C = 'a' * 64, 'b' * 64, 'wechat:private:600006'
SCOPE = {'accountScope': A, 'chatKey': C}
NOW, DAY = 1800000000000, 86400000
CONFIGS = ROOT / 'tests' / 'fixtures' / 'cognitive-owner-policy'
CANONICAL = ('memories', 'sources', 'source_records', 'memory_time',
             'memory_claims', 'memory_supersessions', 'episodes', 'episode_facts')


def rows(store):
    return {table: [tuple(row) for row in store._db.execute(
        'SELECT * FROM ' + table + ' ORDER BY rowid')] for table in CANONICAL}


class CognitiveOwnerPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cognitive-owner-policy-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.original = self.root / 'original' / 'memory.sqlite3'
        self.clock = NOW
        with self.open_store(self.original) as store:
            self.seed = self.remember(store, 'seed', 'synthetic mountain walk',
                                      observed=NOW - 28 * DAY)
            self.donor = self.remember(store, 'donor',
                'synthetic mountain walk 2026-10-24 with companions',
                slot='mountain_trip', observed=NOW - 14 * DAY)
            self.original_rows = rows(store)
        # Copy only a closed synthetic DB: never copy a live WAL or user store.
        self.original_digest = hashlib.sha256(self.original.read_bytes()).hexdigest()

    @contextmanager
    def open_store(self, path, config=None):
        memory = (config or {}).get('memory', {})
        store = MemoryStore(path, now=lambda: self.clock,
                            inertia=memory.get('inertia'),
                            gestalt=memory.get('gestalt'))
        try:
            yield store
        finally:
            store.close()

    @contextmanager
    def isolated(self, name, suffix=''):
        config_path = CONFIGS / (name + '.json')
        config_bytes = config_path.read_bytes()
        config = json.loads(config_bytes)
        state = self.root / (name + suffix)
        state.mkdir()
        copied = state / 'memory.sqlite3'
        shutil.copyfile(self.original, copied)
        try:
            with self.open_store(copied, config) as store:
                self.assertNotEqual(Path(store.db_path), self.original)
                self.assertEqual(rows(store), self.original_rows)
                yield store
        finally:
            self.assertEqual(config_path.read_bytes(), config_bytes)
            self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(),
                             self.original_digest, 'opt-in changed the original store')

    def remember(self, store, request, content, *, slot=None, observed=NOW,
                 supersedes=None, confidence=.63):
        source = hashlib.sha256(('owner-policy:' + request).encode()).hexdigest()
        item = {'subjectId': S, 'subject': 'fixture', 'kind': 'event',
                'content': content, 'claimText': content, 'slot': slot,
                'sourceIds': [source], 'confidence': confidence, 'importance': .6,
                'observedAt': observed}
        if supersedes is not None:
            item['supersedes'] = supersedes
        result = store.remember({**SCOPE, 'requestId': request,
            'expectedGeneration': store.stats(SCOPE)['generation'], 'items': [item],
            'sourceRecords': [{'subjectId': S, 'sourceId': source, 'text': content,
                'originalText': content, 'originalLength': len(content),
                'role': 'user', 'observedAt': observed, 'timeUnknown': False}]})
        self.assertTrue(result['ok'])
        self.assertEqual(len(result['memoryIds']), 1)
        return result['memoryIds'][0]

    def recall(self, store):
        return store.recall({**SCOPE, 'query': 'synthetic mountain walk',
                             'subjectIds': [S], 'limit': 12})['items']

    def complete(self, store):
        result = store.gestalt_complete({**SCOPE, 'memoryId': self.seed,
            'expectedGeneration': store.stats(SCOPE)['generation']})
        self.assertTrue(result['enabled'])
        return result['gestalt']

    def warm(self, store, memory_id):
        before = rows(store)
        generation = store.stats(SCOPE)['generation']
        # Cover every accepted internal signal, including negative assistant echoes.
        for index, signal in enumerate(('recall', 'restated', 'self_output') +
                                        ('recall',) * 36):
            recorded = store.inertia.record(A, C, S, memory_id, signal,
                context_key='context-' + str(index), event_id='turn-' + str(index),
                expected_generation=generation)
            self.assertTrue(recorded['recorded'])
            self.assertEqual(rows(store), before, signal + ' changed original rows')
        self.assertGreater(store.inertia.load([memory_id])[memory_id]['strength'], 0)
        return before

    def assert_speculative(self, item):
        self.assertEqual(item['status'], 'hypothesis')
        self.assertTrue(item['derived'])
        self.assertFalse(item['evidence'])
        self.assertTrue(item['completions'])
        for completion in item['completions']:
            self.assertEqual(completion['status'], 'hypothesis')
            self.assertTrue(completion['derived'])
            self.assertFalse(completion['evidence'])
            self.assertEqual(completion['sourceMemoryIds'], [self.donor])
        self.assertEqual({c['field']: c['value'] for c in item['completions']},
                         {'time': '2026-10-24', 'slot': 'mountain_trip'})

    def test_defaults_and_explicit_off_leave_both_features_disabled(self):
        for index, memory in enumerate(({}, {'inertia': {}, 'gestalt': {}},
                {'inertia': {'enabled': False}, 'gestalt': {'enabled': False}})):
            with self.subTest(memory=memory):
                copied = self.root / ('disabled-' + str(index)) / 'memory.sqlite3'
                copied.parent.mkdir()
                shutil.copyfile(self.original, copied)
                with self.open_store(copied, {'memory': memory}) as store:
                    self.assertIsNone(store.inertia)
                    self.assertIsNone(store.gestalt)
                    self.assertFalse(store.record_inertia(SCOPE)['enabled'])
                    self.assertFalse(store.gestalt_complete(SCOPE)['enabled'])
                    self.assertFalse(store.gestalt_list(SCOPE)['enabled'])
                    tables = {r[0] for r in store._db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")}
                    self.assertFalse({'memory_inertia', 'memory_gestalts',
                                      'memory_gestalt_sources'} & tables)
                    self.assertEqual(rows(store), self.original_rows)

    def test_configs_enable_each_feature_separately_and_both_in_isolated_copies(self):
        for name, inertia, gestalt in (('gestalt-only', False, True),
                ('inertia-only', True, False), ('joint', True, True)):
            with self.subTest(config=name), self.isolated(name) as store:
                self.assertEqual(store.inertia is not None, inertia)
                self.assertEqual(store.gestalt is not None, gestalt)
                if not gestalt:
                    self.assertFalse(store.gestalt_complete(SCOPE)['enabled'])
                if not inertia:
                    self.assertFalse(store.record_inertia(SCOPE)['enabled'])

    def test_gestalt_only_marks_each_completion_speculative_and_preserves_original_rows(self):
        with self.isolated('gestalt-only') as store:
            before = rows(store)
            item = self.complete(store)
            self.assert_speculative(item)
            self.assertEqual(rows(store), before)
            self.assertEqual(self.complete(store)['id'], item['id'])
            self.assertEqual(rows(store), before)
            self.assertNotIn(item['id'], [x['id'] for x in self.recall(store)])
            self.assertEqual(store._db.execute(
                'SELECT slot FROM memories WHERE id=?', (self.seed,)).fetchone()[0], None)

    def test_inertia_only_changes_decay_and_rank_never_fact_confidence(self):
        with self.isolated('inertia-only') as store:
            before = self.recall(store)
            self.assertEqual([x['id'] for x in before], [self.donor, self.seed])
            canonical = self.warm(store, self.seed)
            after = self.recall(store)
            self.assertEqual([x['id'] for x in after], [self.seed, self.donor])
            by_id = {x['id']: x for x in before}
            for item in after:
                previous = by_id[item['id']]
                if item['id'] == self.seed:
                    self.assertGreater(item['score'], previous['score'])
                else:
                    self.assertEqual(item['score'], previous['score'])
                derived = {'score', 'scoreDisplay', 'scoreBreakdown'}
                self.assertEqual({k: v for k, v in item.items() if k not in derived},
                                 {k: v for k, v in previous.items() if k not in derived})
                self.assertEqual(item['scoreBreakdown']['confidenceFactor'], previous['scoreBreakdown']['confidenceFactor'])
                self.assertAlmostEqual(item['scoreDisplay'], min(1., item['score']/item['scoreBreakdown']['normalizationCeiling']))
                self.assertEqual(item['confidence'], .63)
            self.assertEqual(rows(store), canonical)
            self.assertFalse(store.inertia.load([self.seed])[self.seed]['evidence'])

    def test_legacy_gestalt_completions_are_labelled_without_rewriting_original_rows(self):
        with self.isolated('gestalt-only') as store:
            item = self.complete(store)
            legacy = [{k: v for k, v in completion.items()
                       if k not in ('status', 'derived', 'evidence')}
                      for completion in item['completions']]
            store._db.execute('UPDATE memory_gestalts SET completions=? WHERE id=?',
                              (json.dumps(legacy), item['id']))
            store._db.commit()
            before = rows(store)
            reused = self.complete(store)
            self.assertEqual(reused['id'], item['id'])
            self.assertTrue(reused['reused'])
            self.assert_speculative(reused)
            listed = store.gestalt_list(SCOPE)['items']
            self.assertEqual(len(listed), 1)
            self.assert_speculative(listed[0])
            self.assertEqual(rows(store), before)

    def test_joint_features_preserve_facts_and_keep_completions_speculative(self):
        with self.isolated('joint') as store:
            before = rows(store)
            unboosted = {x['id']: x for x in self.recall(store)}
            item = self.complete(store)
            self.assert_speculative(item)
            self.warm(store, self.seed)
            self.warm(store, self.donor)
            again = self.complete(store)
            self.assertEqual(again['id'], item['id'])
            self.assert_speculative(again)
            for recalled in self.recall(store):
                self.assertEqual(recalled['confidence'], unboosted[recalled['id']]['confidence'])
                self.assertGreater(recalled['score'], unboosted[recalled['id']]['score'])
                self.assertNotEqual(recalled['id'], item['id'])
            self.assertEqual(rows(store), before)

    def test_high_inertia_never_blocks_explicit_correction_alone_or_jointly(self):
        for name in ('inertia-only', 'joint'):
            with self.subTest(config=name), self.isolated(name) as store:
                self.warm(store, self.seed)
                if store.gestalt is not None:
                    self.assert_speculative(self.complete(store))
                corrected = self.remember(store, 'correction',
                    'correction: synthetic mountain walk was cancelled',
                    supersedes=self.seed, confidence=.4)
                original = store._db.execute(
                    'SELECT active,confidence FROM memories WHERE id=?', (self.seed,)).fetchone()
                self.assertEqual(tuple(original), (0, .63))
                ids = [x['id'] for x in self.recall(store)]
                self.assertNotIn(self.seed, ids)
                self.assertIn(corrected, ids)
                self.assertEqual(store.inertia.load([self.seed]), {})
                self.assertFalse(store.inertia.public_admission(A, C, self.seed, S,
                    expected_generation=store.stats(SCOPE)['generation'])['allowed'])
                rejected = store.record_inertia({**SCOPE,
                    'expectedGeneration': store.stats(SCOPE)['generation'],
                    'eventId': 'late', 'items': [{'memoryId': self.seed,
                        'subjectId': S, 'signal': 'recall'}]})
                self.assertEqual(rejected['recorded'], 0)
                self.assertTrue(rejected['rejected'])
                if store.gestalt is not None:
                    self.assertEqual(store.gestalt_list(SCOPE)['items'], [])

    def test_high_inertia_never_blocks_source_revocation_alone_or_jointly(self):
        for name in ('inertia-only', 'joint'):
            with self.subTest(config=name), self.isolated(name) as store:
                # Revoking the boosted donor must also retire dependent completion.
                self.warm(store, self.donor)
                if store.gestalt is not None:
                    self.assert_speculative(self.complete(store))
                source = hashlib.sha256(b'owner-policy:donor').hexdigest()
                revoked = store.revoke_source({**SCOPE, 'subjectId': S,
                    'sourceId': source, 'expectedGeneration': 0})
                self.assertTrue(revoked['sourceRevoked'])
                self.assertIn(self.donor, revoked['memoryIds'])
                self.assertIsNone(store._db.execute(
                    'SELECT * FROM memories WHERE id=?', (self.donor,)).fetchone())
                self.assertEqual(store.inertia.load([self.donor]), {})
                self.assertEqual([x['id'] for x in self.recall(store)], [self.seed])
                self.assertFalse(store.inertia.public_admission(A, C, self.donor, S,
                    expected_generation=revoked['generation'])['allowed'])
                if store.gestalt is not None:
                    self.assertEqual(store.gestalt_list(SCOPE)['items'], [])


if __name__ == '__main__':
    unittest.main()

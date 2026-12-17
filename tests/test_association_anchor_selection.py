from __future__ import annotations

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from core.memory.AssociationRecall import MAX_EXTRA, MAX_FTS_ANCHORS, MAX_SCAN, MAX_SHORT_ANCHORS, _select_anchors, expand_associations
from core.memory.MemoryStore import MemoryStore
from helpers.association_candidates import CandidateReadRecorder

ACCOUNT = 'a' * 64
MEMBER = 'c' * 64
CHAT = 'wechat:private:99123401'


def _scope(chat=CHAT):
    return {'accountScope': ACCOUNT, 'chatKey': chat}


def _long_anchors(count):
    def letters(value):
        out = []
        for _ in range(4):
            out.append(chr(ord('a') + value % 26))
            value //= 26
        return ''.join(reversed(out))
    return ['q' + letters(index) for index in range(count)]


def _short_anchors(count):
    pairs = ('星河', '月光', '青山', '云海', '春风', '秋水', '云外', '日落', '星辰', '明月')
    return list(pairs[:count])


class AssociationAnchorSelectionTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / 'runtime' / 'test-data'
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.clock = 1_790_000_000_000
        self.serial = 0
        self.store = MemoryStore(Path(self.temp.name) / 'memory.db', now=lambda: self.clock)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def remember(self, text, topic, *, source=None, chat=CHAT):
        self.serial += 1
        source_id = f'{self.serial:064x}'
        cited_text = source if source is not None else text
        result = self.store.remember({
            **_scope(chat), 'requestId': f'anchor-selection-{self.serial}',
            'expectedGeneration': self.store.stats(_scope())['generation'],
            'items': [{
                'subjectId': MEMBER, 'subject': '测试成员', 'kind': 'event',
                'slot': 'project_event', 'content': text, 'importance': .8,
                'confidence': .95, 'sourceIds': [source_id], 'topicKey': topic,
                'claimText': text,
            }],
            'sourceRecords': [{'subjectId': MEMBER, 'sourceId': source_id,
                               'text': cited_text, 'observedAt': self.clock}],
        })
        self.assertTrue(result['ok'], result)
        return result['memoryIds'][0]

    def expand(self, seed_ids, query, *, chat=CHAT):
        return expand_associations(self.store, {
            **_scope(chat), 'subjectIds': [MEMBER], 'memoryIds': list(seed_ids),
            'expectedGeneration': self.store.stats(_scope(chat))['generation'],
            'query': query, 'originalQuery': query, 'queryBasis': 'literal_query',
        })

    def test_t1_shared_two_character_entity_survives_long_seed_only_anchors(self):
        long = _long_anchors(3)
        seed_topic = '星河 ' + ' '.join(long)
        seed = self.remember(seed_topic, seed_topic)
        candidate_topic = '星河 ' + _long_anchors(4)[-1]
        candidate = self.remember(candidate_topic, candidate_topic)
        query = f'{seed_topic} 后续进展如何？'

        with CandidateReadRecorder(self.store) as recorder:
            result = self.expand([seed], query)

        self.assertIn(candidate, recorder.ids)
        self.assertIn(candidate, {item['id'] for item in result['items']})
        link = next(row for row in result['links'] if row['memoryId'] == candidate)
        self.assertEqual(link['linkType'], 'shared_entity')
        self.assertEqual(link['anchor'], '星河')

    def test_t2_content_or_topic_hit_alone_does_not_create_cross_topic_links(self):
        seed_topic = '星河_SeedProjectAlpha'
        seed = self.remember(f'{seed_topic} 星河 SeedProjectAlpha', seed_topic)
        valid_topic = '星河_CandidateProjectBeta'
        valid = self.remember(f'{valid_topic} 星河', valid_topic)
        content_only_topic = '月光_ContentOnlyDecoy'
        content_only = self.remember(f'{content_only_topic} 星河', content_only_topic)
        topic_only_topic = '星河_TopicOnlyDecoy'
        topic_only_text = 'TopicOnlyDecoy contains SeedProjectAlpha but omits the shared name'
        topic_only = self.remember(
            topic_only_text, topic_only_topic,
            source=f'{topic_only_topic} {topic_only_text}',
        )
        query = '星河 SeedProjectAlpha 后续如何？'

        with CandidateReadRecorder(self.store) as recorder:
            result = self.expand([seed], query)

        # Both decoys are genuinely read by SQL through content anchors.
        self.assertIn(content_only, recorder.ids)
        self.assertIn(topic_only, recorder.ids)
        linked = {link['memoryId']: link for link in result['links']}
        self.assertIn(valid, linked)
        self.assertEqual(linked[valid]['linkType'], 'shared_entity')
        self.assertEqual(linked[valid]['anchor'], '星河')
        self.assertNotIn(content_only, linked)
        self.assertNotIn(topic_only, linked)

    def test_t3_global_selection_deduplicates_and_reserves_short_quota(self):
        raw = _long_anchors(10) + _short_anchors(10)
        selected = _select_anchors(raw)
        self.assertEqual(len(selected), 16)
        self.assertEqual(len(selected), len(set(selected)))
        selected_short = [token for token in selected if len(token) < 3]
        selected_long = [token for token in selected if len(token) >= 3]
        self.assertEqual(len(selected_short), MAX_SHORT_ANCHORS)
        self.assertEqual(len(selected_long), 10)
        self.assertEqual(set(selected_short), set(sorted(_short_anchors(10))[:MAX_SHORT_ANCHORS]))

        full = _select_anchors(_long_anchors(30) + _short_anchors(10))
        self.assertEqual(len(full), MAX_FTS_ANCHORS)
        self.assertEqual(len([token for token in full if len(token) < 3]),
                         MAX_SHORT_ANCHORS)

    def test_t4_candidate_query_and_read_budgets_are_reported_consistently(self):
        topic = '容量项目'
        seed = self.remember(f'{topic} 开始准备', topic)
        expected = {self.remember(f'{topic} 阶段{index}完成', topic)
                    for index in range(4)}

        with CandidateReadRecorder(self.store) as recorder:
            result = self.expand([seed], f'{topic} 进展')

        self.assertEqual(recorder.ids, expected)
        self.assertEqual(result['diagnostics']['budgetExhausted'], False)
        self.assertLessEqual(result['scanned'], MAX_SCAN)
        self.assertLessEqual(len(result['items']), MAX_EXTRA)
        self.assertEqual(len(result['items']), len({row['id'] for row in result['items']}))
        self.assertEqual(result['candidateQueryCount'], 1)
        self.assertEqual(result['queryCount'], 2 + len({seed, *(item['id'] for item in result['items'])}))

    def test_c1_anchor_limit_reports_truncation_without_losing_short_quota(self):
        long = _long_anchors(25)
        topic = ' '.join(long)
        seed = self.remember(topic, topic)
        self.remember(topic, topic + ' continuation')
        result = self.expand([seed], topic)
        diag = result['diagnostics']
        self.assertEqual(diag['anchorCount'], MAX_FTS_ANCHORS)
        self.assertEqual(diag['shortAnchorCount'], 0)
        self.assertTrue(diag['anchorTruncated'])
        self.assertTrue(diag['budgetExhausted'])
        self.assertIn('anchor_limit_reached', diag['reasons'])
        self.assertFalse(diag['anchorSelectionComplete'])

    def test_c2_short_anchor_quota_is_reported_at_exact_limit(self):
        short = _short_anchors(8)
        topic = 'AnchorRootToken_' + '_'.join(short)
        text = topic + ' seed fact'
        seed = self.remember(text, topic)
        self.remember(text + ' continuation', topic)
        result = self.expand([seed], text)
        diag = result['diagnostics']
        self.assertEqual(diag['shortAnchorCount'], MAX_SHORT_ANCHORS)
        self.assertEqual(diag['anchorCount'], MAX_SHORT_ANCHORS + 1)
        self.assertTrue(diag['anchorTruncated'])
        self.assertTrue(diag['budgetExhausted'])
        self.assertIn('short_anchor_limit_reached', diag['reasons'])
        self.assertFalse(diag['anchorSelectionComplete'])

    def test_c3_scan_limit_below_at_and_above_boundary(self):
        # MAX_SCAN counts seed plus SQL candidates.
        candidate_counts = (MAX_SCAN - 2, MAX_SCAN - 1, MAX_SCAN)
        for case, candidate_count in enumerate(candidate_counts):
            topic = f'容量项目Case{case}'
            chat = f'wechat:private:{99123500 + case:08d}'
            with self.subTest(candidate_count=candidate_count):
                seed = self.remember(f'{topic} seed', topic, chat=chat)
                for index in range(candidate_count):
                    self.remember(f'{topic} item{index}', topic, chat=chat)
                result = self.expand([seed], f'{topic} 进展', chat=chat)
                self.assertLessEqual(result['scanned'], MAX_SCAN)
                diag = result['diagnostics']
                if candidate_count < MAX_SCAN - 1:
                    self.assertFalse(diag['budgetExhausted'])
                    self.assertEqual(result['scanned'], MAX_SCAN - 1)
                else:
                    self.assertTrue(diag['budgetExhausted'])
                    self.assertEqual(result['scanned'], MAX_SCAN)

    def test_c4_unmarked_scan_means_candidate_rows_were_not_silently_truncated(self):
        topic = '星河项目'
        seed = self.remember(f'{topic} seed', topic)
        expected = {self.remember(f'{topic} candidate{index}', topic)
                    for index in range(7)}

        with CandidateReadRecorder(self.store) as recorder:
            result = self.expand([seed], f'{topic} 进展')

        diag = result['diagnostics']
        self.assertFalse(diag['budgetExhausted'])
        self.assertFalse(diag['anchorTruncated'])
        self.assertTrue(diag['anchorSelectionComplete'])
        self.assertEqual(recorder.ids, expected)
        self.assertGreater(len(recorder.ids), len(result['items']))


if __name__ == '__main__':
    unittest.main(verbosity=2)

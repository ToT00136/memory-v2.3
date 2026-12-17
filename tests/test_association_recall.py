import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.memory.AssociationRecall import MAX_SCAN, expand_associations
from core.memory.MemoryStore import MemoryStore

ACCOUNT = 'a' * 64
MEMBER = 'c' * 64
CHAT = 'wechat:private:99123401'


class AssociationRecallTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / 'runtime' / 'test-data'
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.now = 1_793_117_270_000
        self.store = MemoryStore(Path(self.temp.name) / 'memory.db', now=lambda: self.now)
        self.number = 1

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def scope(self):
        return {'accountScope': ACCOUNT, 'chatKey': CHAT, 'subjectIds': [MEMBER]}

    def add(self, content, topic='星河项目', *, event=None, emotion=None, observed=None):
        n = self.number
        self.number += 1
        source_id = f'{n:064x}'
        result = self.store.remember({
            **self.scope(), 'requestId': f'association-{n}',
            'expectedGeneration': self.store.stats(self.scope())['generation'],
            'items': [{'subjectId': MEMBER, 'subject': '成员', 'kind': 'event',
                       'slot': 'project_event', 'content': content, 'importance': .8,
                       'confidence': .95, 'sourceIds': [source_id], 'topicKey': topic,
                       'claimText': content}],
            'sourceRecords': [{'subjectId': MEMBER, 'sourceId': source_id,
                               'text': content, 'observedAt': observed or self.now}],
        })
        self.assertTrue(result['ok'])
        memory_id = result['memoryIds'][0]
        with self.store._lock:
            if event:
                self.store._db.execute(
                    'INSERT OR REPLACE INTO memory_time(memory_id,time_text,precision,event_start,event_end,event_status,observed_at) '
                    'VALUES(?,?,?,?,?,?,?)',
                    (memory_id, event, 'day', event, event, 'known', observed or self.now))
            if emotion:
                label, valence, arousal, dominance, intensity = emotion
                self.store._db.execute(
                    'INSERT INTO memory_emotions(memory_id,label,valence,arousal,dominance,intensity,confidence,evidence_text,source_id,observed_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (memory_id, label, valence, arousal, dominance, intensity, .95,
                     content, source_id, observed or self.now))
            self.store._db.commit()
        return memory_id

    def recall(self, seed, query, *, limit=2, **extra):
        return expand_associations(self.store, {
            **self.scope(), 'memoryIds': [seed],
            'expectedGeneration': self.store.stats(self.scope())['generation'],
            'query': extra.pop('resolved_query', query), 'originalQuery': extra.pop('originalQuery', query),
            'queryBasis': extra.pop('queryBasis', 'literal_query'), **extra,
        }, limit=limit)

    def test_direction_uses_event_dates_not_observation_dates(self):
        seed = self.add('星河项目首轮启动', event='2026-01-10', observed=1_793_117_270_000)
        before = self.add('星河项目准备阶段', event='2026-01-02', observed=1_793_117_280_000)
        after = self.add('星河项目完成验收', event='2026-02-04', observed=1_793_117_290_000)
        result = self.recall(seed, '星河项目后来发生了什么？')
        self.assertEqual([item['id'] for item in result['items']], [after])
        link = result['links'][0]
        self.assertEqual(link['relation'], 'after')
        self.assertEqual(link['timeBasis'], 'event')
        self.assertEqual(link['eventStart'], '2026-02-04')
        self.assertNotIn(before, {item['id'] for item in result['items']})

    def test_unknown_event_time_cannot_satisfy_direction(self):
        seed = self.add('星河项目启动', event=None)
        candidate = self.add('星河项目后续推进', event=None, observed=1_793_117_280_000)
        result = self.recall(seed, '星河项目后来进展如何？')
        self.assertIn(candidate, {x['id'] for x in result['items']})
        link = next(x for x in result['links'] if x['memoryId'] == candidate)
        self.assertEqual(link['timeBasis'], 'observed')
        self.assertEqual(link['relation'], 'nearby_observations')

    def test_generic_verb_is_not_cross_topic_entity_anchor(self):
        seed = self.add('A项目上线完成', topic='A项目')
        candidate = self.add('B项目上线完成', topic='B项目')
        result = self.recall(seed, '项目上线后怎么样？')
        self.assertNotIn(candidate, {x['id'] for x in result['items']})

    def test_query_and_both_fact_contents_must_support_cross_topic_anchor(self):
        seed = self.add('星河一期研发启动', topic='星河一期研发')
        candidate = self.add('星河一期上线完成', topic='星河一期上线')
        result = self.recall(seed, '星河一期后续如何？')
        self.assertIn(candidate, {x['id'] for x in result['items']})
        self.assertEqual(result['links'][0]['anchor'], '星河一期')
        self.assertEqual(result['links'][0]['gate']['kind'], 'shared_entity')

    def test_emotional_contrast_is_query_gated_and_ordered(self):
        sad = self.add('星河项目遇到挫折', event='2026-03-01',
                       emotion=('sad', -.8, .6, .2, .9))
        happy = self.add('星河项目顺利完成', event='2026-03-10',
                         emotion=('excited', .9, .9, .8, .9))
        calm = self.add('星河项目进入平稳维护', event='2026-03-12',
                        emotion=('calm', .2, .2, .5, .4))
        ordinary = self.recall(sad, '星河项目后来进展如何？')
        ordinary_edge = next(x for x in ordinary['links'] if x['memoryId'] == happy)
        self.assertNotIn('emotionalContrast', ordinary_edge['axes'])
        changed = self.recall(sad, '星河项目的心情从难过到兴奋后来如何变化？')
        edge = next(x for x in changed['links'] if x['memoryId'] == happy)
        self.assertGreater(edge['axes']['emotionalContrast']['score'], 0)
        self.assertEqual(edge['linkType'], 'emotional_contrast')
        self.assertEqual(next(x for x in changed['items'] if x['id'] == happy)['emotion']['sourceId'],
                         f'{2:064x}')
        self.assertNotIn(calm, {x['id'] for x in changed['items']})

    def test_large_candidate_pool_is_bounded_and_empty_on_budget_exhaustion(self):
        seed = self.add('星河项目主线', event='2026-01-01')
        for i in range(140):
            self.add(f'星河项目阶段记录{i}', event=f'2026-02-{(i % 27) + 1:02d}')
        result = self.recall(seed, '星河项目各阶段如何？')
        self.assertEqual(result['rowsRead'], MAX_SCAN)
        self.assertTrue(result['budgetExhausted'])
        self.assertEqual(result['items'], [])
        self.assertLessEqual(result['rowsRead'], MAX_SCAN)

    def test_literal_query_does_not_use_appended_resolved_context(self):
        seed = self.add('星河一期研发启动', topic='星河一期研发')
        candidate = self.add('星河一期上线完成', topic='星河一期上线')
        result = self.recall(seed, '项目后续如何？', resolved_query='星河一期项目后续如何？',
                             queryBasis='literal_query')
        self.assertNotIn(candidate, {item['id'] for item in result['items']})
        resolved = self.recall(seed, '项目后续如何？', resolved_query='星河一期项目后续如何？',
                               queryBasis='resolved_reference')
        self.assertIn(candidate, {item['id'] for item in resolved['items']})


if __name__ == '__main__':
    unittest.main(verbosity=2)

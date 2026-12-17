import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.memory.MemoryStore import MemoryStore
from core.memory.WormholeRecall import MAX_EXTRA, MAX_SCAN, expand_wormhole

ACCOUNT = 'a' * 64
OTHER_ACCOUNT = 'b' * 64
MEMBER_A = 'c' * 64
MEMBER_B = 'd' * 64
CHAT = 'wechat:private:99123401'
OTHER_CHAT = 'wechat:group:99123402'


class WormholeRecallTests(unittest.TestCase):
    def setUp(self):
        temp_parent = ROOT / 'runtime' / 'test-data'
        temp_parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temp_parent)
        self.clock = 1_790_000_000_000
        self.store = MemoryStore(Path(self.temp.name) / 'memory.db', now=lambda: self.clock)
        self.requests = 0

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def scope(self, account=ACCOUNT, chat=CHAT):
        return {'accountScope': account, 'chatKey': chat}

    def remember(self, number, content, topic, *, subject=MEMBER_A, account=ACCOUNT,
                 chat=CHAT, observed_at=None, source=None, slot='project_event',
                 kind='event', supersedes=None):
        source_id = f'{number:064x}'
        raw = source or content
        item = {'subjectId': subject, 'subject': '测试成员', 'kind': kind, 'slot': slot,
                'content': content, 'importance': .8, 'confidence': .95,
                'sourceIds': [source_id], 'topicKey': topic,
                'claimText': content if content in raw else raw}
        if supersedes:
            item['supersedes'] = supersedes
        request_id = f'remember-{number}-{chat}'
        result = self.store.remember({
            **self.scope(account, chat), 'requestId': request_id,
            'expectedGeneration': self.store.stats(self.scope(account, chat))['generation'],
            'items': [item],
            'sourceRecords': [{'subjectId': subject, 'sourceId': source_id, 'text': raw,
                               'observedAt': observed_at or self.clock}],
        })
        self.assertTrue(result['ok'])
        return result['memoryIds'][0], source_id

    def emotion(self, memory_id, source_id, *, label='calm', valence=.2,
                arousal=.2, dominance=.5, intensity=.3, confidence=.9):
        with self.store._lock:
            self.store._db.execute(
                'INSERT INTO memory_emotions(memory_id,label,valence,arousal,dominance,'
                'intensity,confidence,evidence_text,source_id,observed_at) '
                'VALUES(?,?,?,?,?,?,?,?,?,?)',
                (memory_id, label, valence, arousal, dominance, intensity,
                 confidence, 'explicitly sourced emotion', source_id, self.clock),
            )
            self.store._db.commit()

    def call(self, seeds, *, subject=MEMBER_A, account=ACCOUNT, chat=CHAT,
             query='星河项目后来进展如何？', generation=None, **extra):
        if generation is None:
            generation = self.store.stats(self.scope(account, chat))['generation']
        body = {**self.scope(account, chat), 'subjectIds': [subject],
                'memoryIds': list(seeds), 'expectedGeneration': generation, 'query': query,
                **extra}
        self.requests += 1
        return expand_wormhole(self.store, body)

    def test_cross_session_exact_topic_returns_original_fact_once(self):
        start, _ = self.remember(1, '星河项目在2026-10-20开始开发', '星河项目',
                                 source='记住，星河项目在2026-10-20开始开发。', observed_at=self.clock)
        self.clock += 4 * 86_400_000
        done, _ = self.remember(2, '星河项目在2026-10-24完成开发', '星河项目',
                                source='星河项目在2026-10-24完成开发。', observed_at=self.clock)
        result = self.call([start])
        self.assertFalse(result['stale'])
        self.assertLessEqual(len(result['items']), MAX_EXTRA)
        self.assertLessEqual(result['scanned'], MAX_SCAN)
        self.assertIn(done, {row['id'] for row in result['items']})
        linked = next(link for link in result['links'] if link['memoryId'] == done)
        self.assertEqual(linked['linkType'], 'shared_topic')
        self.assertEqual(linked['seedId'], start)
        self.assertEqual(linked['gate']['kind'], 'shared_topic')
        self.assertNotIn('topic', linked['axes'])
        self.assertIsNone(linked['score'])
        # Retrieval expands by ID. It never averages or rewrites fact text.
        self.assertEqual(next(row for row in result['items'] if row['id'] == done)['content'],
                         '星河项目在2026-10-24完成开发')

    def test_different_topics_need_an_explicit_shared_named_entity(self):
        seed, _ = self.remember(10, '星河一期研发启动', '星河一期研发',
                                source='记录：星河一期研发启动。')
        linked, _ = self.remember(11, '星河一期上线完成', '星河一期上线',
                                  source='星河一期上线完成。')
        unrelated, _ = self.remember(12, '月光计划完成', '月光计划',
                                     source='月光计划完成。')
        result = self.call([seed], query='星河一期后续怎么样？')
        by_id = {item['id']: item for item in result['items']}
        self.assertIn(linked, by_id)
        self.assertNotIn(unrelated, by_id)
        edge = next(link for link in result['links'] if link['memoryId'] == linked)
        self.assertEqual(edge['linkType'], 'shared_entity')
        self.assertEqual(edge['anchor'], '星河一期')

    def test_same_emotion_without_topic_entity_anchor_is_not_a_link(self):
        seed, seed_source = self.remember(20, '星河项目开始测试', '星河项目',
                                          source='星河项目开始测试。')
        other, other_source = self.remember(21, '月光计划进入测试', '月光计划',
                                            source='月光计划进入测试。')
        for memory_id, source_id in ((seed, seed_source), (other, other_source)):
            self.emotion(memory_id, source_id, label='excited', valence=.9, arousal=.9,
                         dominance=.8, intensity=.8)
        result = self.call([seed], query='星河项目后续情况')
        self.assertNotIn(other, {row['id'] for row in result['items']})
        self.assertNotIn(other, {link['memoryId'] for link in result['links']})

    def test_emotion_axis_is_absent_without_explicit_change_request(self):
        seed, seed_src = self.remember(30, '星河项目启动研发', '星河项目', source='星河项目启动研发。')
        close, close_src = self.remember(31, '星河项目研发延期', '星河项目', source='星河项目研发延期。')
        far, far_src = self.remember(32, '星河项目上线完成', '星河项目', source='星河项目上线完成。')
        unrelated, unrelated_src = self.remember(33, '月光计划启动研发', '月光计划', source='月光计划启动研发。')
        self.emotion(seed, seed_src, label='anxious', valence=-.7, arousal=.85, dominance=.2, intensity=.8)
        self.emotion(close, close_src, label='anxious', valence=-.65, arousal=.8, dominance=.25, intensity=.75)
        self.emotion(far, far_src, label='happy', valence=.9, arousal=.3, dominance=.8, intensity=.4)
        self.emotion(unrelated, unrelated_src, label='anxious', valence=-.7, arousal=.85, dominance=.2, intensity=.8)
        result = self.call([seed], limit=2, query='星河项目研发进度')
        links = {link['memoryId']: link for link in result['links']}
        self.assertIn(close, links)
        self.assertNotIn('emotionalContrast', links[close]['axes'])
        self.assertNotIn(unrelated, links)
        self.assertIn(far, links)

    def test_same_member_topic_in_another_chat_account_or_subject_never_leaks(self):
        seed, _ = self.remember(40, '星河项目开始', '星河项目')
        foreign_chat, _ = self.remember(41, '星河项目完成', '星河项目', chat=OTHER_CHAT)
        foreign_account, _ = self.remember(42, '星河项目取消', '星河项目', account=OTHER_ACCOUNT)
        foreign_subject, _ = self.remember(43, '星河项目暂停', '星河项目', subject=MEMBER_B)
        result = self.call([seed])
        ids = {row['id'] for row in result['items']}
        self.assertNotIn(foreign_chat, ids)
        self.assertNotIn(foreign_account, ids)
        self.assertNotIn(foreign_subject, ids)
        self.assertTrue(all(row['subjectId'] == MEMBER_A for row in result['items']))

    def test_stale_forgotten_superseded_and_archived_seeds_fail_closed_by_default(self):
        seed, _ = self.remember(50, '星河项目旧版启动', '星河项目', source='星河项目旧版启动。')
        current, _ = self.remember(51, '星河项目新版本启动', '星河项目', source='星河项目新版本启动。',
                                   supersedes=seed)
        continuation, _ = self.remember(52, '星河项目进入部署', '星河项目', source='星河项目进入部署。')
        stale_generation = self.call([current], generation=9)
        self.assertTrue(stale_generation['stale'])
        superseded = self.call([seed])
        self.assertEqual(superseded['items'], [])
        historical = self.call([seed], includeSuperseded=True)
        self.assertIn(current, {row['id'] for row in historical['items']})
        # Archival is a source-backed index policy; the caller must opt in to history.
        with self.store._lock:
            self.store._db.execute('INSERT INTO memory_archives VALUES(?,?,?,?,?,?)',
                                   (current, ACCOUNT, CHAT, MEMBER_A, self.clock, 'test_archive'))
            self.store._db.commit()
        excluded = self.call([current], includeSuperseded=True)
        self.assertEqual(excluded['items'], [])
        included = self.call([current], includeSuperseded=True, includeArchived=True)
        self.assertIn(continuation, {row['id'] for row in included['items']})
        self.store.forget({**self.scope(), 'memoryId': current})
        fresh_generation = self.store.stats(self.scope())['generation']
        forgotten = self.call([current], generation=fresh_generation, includeSuperseded=True,
                              includeArchived=True)
        self.assertEqual(forgotten['items'], [])

    def test_plain_slot_labels_do_not_cause_cross_preference_association(self):
        seed, _ = self.remember(60, '用户喜欢辣味', 'field:diet_preference',
                                source='记住，我喜欢辣味。', kind='preference', slot='diet_preference')
        other, _ = self.remember(61, '用户不能吃乳制品', 'field:diet_preference',
                                 source='我不能吃乳制品。', kind='preference', slot='diet_preference')
        result = self.call([seed], query='我喜欢辣味吗？')
        self.assertNotIn(other, {row['id'] for row in result['items']})

    def test_scan_and_extra_limits_are_hard_bounded(self):
        seeds = []
        for index in range(100, 110):
            mid, _ = self.remember(index, f'星河项目第{index}项进度', '星河项目',
                                   source=f'星河项目第{index}项进度。')
            seeds.append(mid)
        result = self.call(seeds[:12], query='星河项目的全部进度')
        self.assertLessEqual(result['scanned'], MAX_SCAN)
        self.assertLessEqual(len(result['items']), MAX_EXTRA)
        self.assertEqual(len({item['id'] for item in result['items']}), len(result['items']))


if __name__ == '__main__':
    unittest.main(verbosity=2)

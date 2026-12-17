"""Offline canonical-write regressions for negation and slot-local corrections."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import struct
import unittest
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal


ACCOUNT = 'a' * 64
SUBJECT = 'b' * 64
CHAT = 'wechat:private:305'
NOW = 1800000000000


class V305FactBoundaries(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.scope = {'accountScope': ACCOUNT, 'chatKey': CHAT}

    def write(self, request, content, text, slot='diet_preference', kind='fact',
              supersedes=None, source_id=None, records=True):
        source_id = source_id or format(len(request), 'x')[-1] * 64
        item = {'subjectId': SUBJECT, 'subject': '用户', 'kind': kind,
                'slot': slot, 'content': content, 'claimText': text,
                'sourceIds': [source_id], 'observedAt': NOW}
        if supersedes is not None:
            item['supersedes'] = supersedes
        body = {**self.scope, 'requestId': request,
                'expectedGeneration': self.store.stats(self.scope)['generation'],
                'items': [item]}
        if records:
            body['sourceRecords'] = [{'subjectId': SUBJECT, 'sourceId': source_id,
                                      'text': text, 'observedAt': NOW}]
        return self.store.remember(body)

    def test_negated_source_cannot_create_the_positive_fact_or_preference(self):
        for kind in ('fact', 'preference'):
            with self.subTest(kind=kind):
                result = self.write(kind, '用户喜欢咖啡', '我不喜欢咖啡。', kind=kind)
                self.assertEqual(result['stored'], 0)
                self.assertEqual(result['memoryIds'], [])
                self.assertEqual(result['rejected'][0]['reason'], 'source polarity mismatch')
        self.assertEqual(self.store.stats(self.scope)['total'], 0)

    def test_supported_negative_and_positive_facts_keep_their_polarity(self):
        negative = self.write('negative', '用户不喜欢咖啡', '我不喜欢咖啡。', source_id='c' * 64)
        positive = self.write('positive', '用户喜欢咖啡', '我喜欢咖啡。', source_id='d' * 64)
        self.assertEqual((negative['stored'], positive['stored']), (1, 1))
        self.assertNotEqual(negative['memoryIds'], positive['memoryIds'])
        self.assertEqual(self.store.stats(self.scope)['active'], 2)

    def test_literal_auxiliary_copula_and_residence_negations_keep_their_polarity(self):
        for index, (positive, negative, source, slot) in enumerate([
                ('用户在学Rust', '用户没有在学Rust', '我没有在学Rust。', 'study_language'),
                ('用户是医生', '用户不是医生', '我不是医生。', 'occupation'),
                ('用户住在上海', '用户不住在上海', '我不住在上海。', 'residence')]):
            with self.subTest(source=source):
                source_id = format(index, 'x') * 64
                rejected = self.write('literal-positive-' + str(index), positive, source,
                                      slot=slot, source_id=source_id)
                self.assertEqual(rejected['stored'], 0)
                self.assertEqual(rejected['memoryIds'], [])
                self.assertEqual(rejected['rejected'][0]['reason'], 'source polarity mismatch')
                accepted = self.write('literal-negative-' + str(index), negative, source,
                                      slot=slot, source_id=source_id)
                self.assertEqual(accepted['stored'], 1)

    def test_persisted_source_polarity_wins_over_a_changed_replay_excerpt(self):
        self.write('original', '用户不喜欢咖啡', '我不喜欢咖啡。', source_id='c' * 64)
        replay = self.write('changed-replay', '用户喜欢咖啡', '我喜欢咖啡。', source_id='c' * 64)
        self.assertEqual(replay['memoryIds'], [])
        self.assertEqual(replay['rejected'][0]['reason'], 'source polarity mismatch')
        self.assertEqual(self.store.stats(self.scope)['active'], 1)

    def test_missing_legacy_evidence_keeps_existing_permissive_behavior(self):
        result = self.write('legacy', '用户喜欢咖啡', '未保存的旧来源', records=False)
        self.assertEqual(result['stored'], 1)

    def correction_batch(self, target, request='bad-correction'):
        return {**self.scope, 'requestId': request, 'expectedGeneration': 0,
                'items': [
                    {'subjectId': SUBJECT, 'subject': '用户', 'kind': 'fact',
                     'slot': 'residence', 'content': '用户住在柏林', 'claimText': '更正，我住在柏林。',
                     'sourceIds': ['e' * 64], 'supersedes': target},
                    {'subjectId': SUBJECT, 'subject': '用户', 'kind': 'fact',
                     'slot': 'study_language', 'content': '用户学习Rust', 'claimText': '我学习Rust。',
                     'sourceIds': ['f' * 64]}],
                'sourceRecords': [
                    {'subjectId': SUBJECT, 'sourceId': 'e' * 64, 'text': '更正，我住在柏林。', 'observedAt': NOW},
                    {'subjectId': SUBJECT, 'sourceId': 'f' * 64, 'text': '我学习Rust。', 'observedAt': NOW}]}

    def test_cross_slot_supersedes_rejects_only_that_item_without_touching_the_other_fact(self):
        taste = self.write('taste', '用户喜欢咖啡', '我喜欢咖啡。')['memoryIds'][0]
        residence = self.write('residence', '用户住在上海', '我住在上海。', slot='residence')['memoryIds'][0]
        before = list(map(tuple, self.store._db.execute('SELECT * FROM memories ORDER BY id')))
        body = self.correction_batch(taste)
        result = self.store.remember(body)
        self.assertTrue(result['ok'])
        self.assertEqual(result['rejected'], [{'index': 0, 'reason': 'cross-slot supersedes'}])
        self.assertEqual(result['stored'], 1)
        self.assertEqual(len(result['memoryIds']), 1)
        accepted = result['memoryIds'][0]
        self.assertEqual(self.store._db.execute('SELECT content FROM memories WHERE id=?', (accepted,)).fetchone()[0],
                         '用户学习Rust')
        after = list(map(tuple, self.store._db.execute('SELECT * FROM memories WHERE id<>? ORDER BY id', (accepted,))))
        self.assertEqual(after, before)
        self.assertEqual(self.store.stats(self.scope)['active'], 3)
        self.assertEqual(result['sourceRecordsStored'], 1)
        self.assertIsNone(self.store._db.execute('SELECT 1 FROM source_records WHERE source_id=?', ('e' * 64,)).fetchone())
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_supersessions').fetchone()[0], 0)
        self.assertEqual(self.store.remember(body), result)
        self.assertEqual(self.store.stats(self.scope)['total'], 3)
        good = self.write('good-correction', '用户住在柏林', '更正，我住在柏林。',
                          slot='residence', supersedes=residence)
        self.assertEqual(good['stored'], 1)
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?', (taste,)).fetchone()[0], 1)
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?', (residence,)).fetchone()[0], 0)

    def test_cross_slot_rejection_retains_original_index_and_accepted_vector_after_filtering(self):
        taste = self.write('taste', '用户喜欢咖啡', '我喜欢咖啡。')['memoryIds'][0]
        body = self.correction_batch(taste)
        body['items'].insert(0, {'subjectId': SUBJECT, 'subject': '用户', 'kind': 'fact',
            'slot': 'diet_preference', 'content': '用户不喜欢咖啡',
            'claimText': '如果我说错了，更正：我不喜欢咖啡。',
            'sourceIds': ['d' * 64], 'supersedes': taste})
        vectors = [[1., 0.], [0., 1.], [.25, .75]]
        with patch.object(self.store, '_encode', return_value=('fixture', 2, vectors)):
            result = self.store.remember(body)
        self.assertEqual(result['rejected'], [
            {'index': 0, 'reason': 'conditional source cannot supersede memory'},
            {'index': 1, 'reason': 'cross-slot supersedes'}])
        self.assertEqual(result['stored'], 1)
        vector = self.store._db.execute('SELECT vector_blob FROM memories WHERE id=?',
                                        (result['memoryIds'][0],)).fetchone()[0]
        self.assertEqual(struct.unpack('<ff', vector), (.25, .75))

    def test_cross_slot_only_batch_returns_a_successful_rejection_receipt(self):
        taste = self.write('taste', '用户喜欢咖啡', '我喜欢咖啡。')['memoryIds'][0]
        body = self.correction_batch(taste)
        body['items'] = body['items'][:1]
        result = self.store.remember(body)
        self.assertTrue(result['ok'])
        self.assertEqual(result['stored'], 0)
        self.assertEqual(result['memoryIds'], [])
        self.assertEqual(result['rejected'], [{'index': 0, 'reason': 'cross-slot supersedes'}])
        self.assertEqual(result['sourceRecordsStored'], 0)
        self.assertEqual(self.store.stats(self.scope)['active'], 1)
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?', (taste,)).fetchone()[0], 1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_supersessions').fetchone()[0], 0)
        self.assertEqual(self.store.remember(body), result)

    def test_cross_slot_rejection_commits_valid_item_and_completes_leased_journal_job(self):
        taste = self.write('taste', '用户喜欢咖啡', '我喜欢咖啡。')['memoryIds'][0]
        journal = WriteJournal(self.store)
        body = self.correction_batch(taste, request='journal-correction')
        observations = [{'subjectId': record['subjectId'], 'subject': '用户',
                         'sourceId': record['sourceId'], 'text': record['text'],
                         'sourceText': record['text'], 'at': record['observedAt']}
                        for record in body['sourceRecords']]
        job = journal.enqueue({**self.scope, 'requestId': body['requestId'],
            'expectedGeneration': 0, 'subjectIds': [SUBJECT],
            'sourceIds': [record['sourceId'] for record in body['sourceRecords']],
            'observations': observations})
        lease = journal.claim({**self.scope, 'workerId': 'offline'})['items'][0]
        body.update(writeJobId=job['jobId'], writeLeaseToken=lease['leaseToken'])
        result = self.store.remember(body)
        self.assertEqual(result['stored'], 1)
        self.assertEqual(result['rejected'], [{'index': 0, 'reason': 'cross-slot supersedes'}])
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?', (taste,)).fetchone()[0], 1)
        self.assertEqual(journal.status({**self.scope, 'jobId': job['jobId']})['status'], 'stored')
        state = self.store._db.execute('SELECT payload,lease_token,error_code FROM memory_write_jobs WHERE job_id=?',
                                        (job['jobId'],)).fetchone()
        self.assertEqual(tuple(state), (None, None, None))
        self.assertEqual(journal.claim({**self.scope, 'workerId': 'offline'})['items'], [])
        self.assertEqual(self.store.remember(body), result)

    def test_same_slot_commitment_to_event_completion_remains_valid(self):
        plan = self.write('plan', '用户计划提交星河报告', '我计划提交星河报告。',
                          slot='xinghe_report', kind='commitment')['memoryIds'][0]
        done = self.write('completion', '用户已经提交星河报告', '我已经提交星河报告。',
                          slot='xinghe_report', kind='event', supersedes=plan)
        self.assertEqual(done['stored'], 1)
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?', (plan,)).fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()

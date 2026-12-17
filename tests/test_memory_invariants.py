import hashlib
import json
import random
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.memory import AssociationRecall
from core.memory.AssociationRecall import MAX_EXTRA, MAX_SCAN, expand_associations
from core.memory.MemoryStore import MemoryStore
import core.memory.MemoryStore as MemoryStoreModule
from core.memory.MemoryOrganization import MemoryMaintenance

sys.path.insert(0, str(ROOT / 'tests'))
from helpers.association_candidates import CandidateReadRecorder

ACCOUNTS = ('a' * 64, 'b' * 64)
MEMBERS = ('c' * 64, 'd' * 64)
CHATS = ('wechat:private:99123401', 'wechat:group:99123402', 'wechat:group:99123403')
TOPICS = ('星河项目', '星河一期研发', '月光计划', '交付流程')
NOW = 1_793_117_000_000


class MemoryInvariantTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / 'runtime' / 'test-data'
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.clock = NOW
        self.uuid_counter = 0
        self.uuid_patch = patch.object(MemoryStoreModule.uuid, 'uuid4', side_effect=self._next_uuid)
        self.uuid_patch.start()
        self.store = MemoryStore(Path(self.temp.name) / 'memory.db', now=lambda: self.clock)
        self.maintenance = MemoryMaintenance(self.store, {'organization': {'archiveMaxImportance': 1.0}})
        self.records = []
        self.serial = 0

    def tearDown(self):
        self.store.close()
        self.uuid_patch.stop()
        self.temp.cleanup()

    def _next_uuid(self):
        self.uuid_counter += 1
        return uuid.UUID(int=self.uuid_counter)

    def _choose_row(self, sql, args, rng):
        rows = self.store._db.execute(sql, args).fetchall()
        self.assertTrue(rows, 'expected at least one eligible row for the mutation')
        return rng.choice(rows)

    @staticmethod
    def _scope(account, chat):
        return {'accountScope': account, 'chatKey': chat}

    def _source_id(self, serial):
        return hashlib.sha256(f'invariant-source-{serial}'.encode()).hexdigest()

    def remember(self, account, chat, member, topic, *, text=None, supersedes=None):
        self.serial += 1
        serial = self.serial
        observed = self.clock
        date_text = f'2026-{(serial % 12) + 1:02d}-{(serial % 27) + 1:02d}'
        if text is None:
            text = (f'{topic} 于 {date_text} 完成阶段复核，事件编号 {serial}' if serial % 2 == 0
                    else f'{topic} 进入阶段复核，事件编号 {serial}')
        source_id = self._source_id(serial)
        item = {'subjectId': member, 'subject': '测试成员', 'kind': 'event',
                'slot': 'project_event', 'content': text, 'importance': .75,
                'confidence': .9, 'sourceIds': [source_id], 'topicKey': topic,
                'claimText': text}
        if supersedes:
            item['supersedes'] = supersedes
        scope = self._scope(account, chat)
        result = self.store.remember({
            **scope, 'requestId': f'invariant-{serial}',
            'expectedGeneration': self.store.stats(scope)['generation'],
            'items': [item],
            'sourceRecords': [{'subjectId': member, 'sourceId': source_id,
                               'text': text, 'observedAt': observed}],
        })
        self.assertTrue(result['ok'])
        mid = result['memoryIds'][0]
        self.records.append((account, chat, member, topic, mid))
        return mid

    def _archive(self, record):
        account, chat, member, _, mid = record
        scope = self._scope(account, chat)
        result = self.maintenance.archive({**scope, 'subjectIds': [member], 'memoryIds': [mid],
                                           'expectedGeneration': self.store.stats(scope)['generation'],
                                           'olderThanMs': 0, 'reason': 'invariant_test'})
        self.assertTrue(result['ok'])
        self.assertEqual(result['archived'], 1)

    def _body(self, record, query, **extra):
        account, chat, member, _, mid = record
        scope = self._scope(account, chat)
        return {**scope, 'subjectIds': [member], 'memoryIds': [mid],
                'expectedGeneration': self.store.stats(scope)['generation'],
                'query': query, 'originalQuery': query, 'queryBasis': 'literal_query', **extra}

    def _call(self, record, query, **extra):
        result = expand_associations(self.store, self._body(record, query, **extra))
        self.assertFalse(self.store._db.in_transaction, 'expand_associations left an open transaction')
        return result

    def _assert_invariants(self, record, query):
        result = self._call(record, query)
        account, chat, member, _, _ = record
        self.assertLessEqual(len(result['items']), MAX_EXTRA)
        self.assertLessEqual(result['scanned'], MAX_SCAN)
        item_ids = [item['id'] for item in result['items']]
        self.assertEqual(len(item_ids), len(set(item_ids)))
        self.assertEqual(len(result['links']), len({link['memoryId'] for link in result['links']}))
        for mid in item_ids:
            row = self.store._db.execute(
                'SELECT account,chat,subject_id FROM memories WHERE id=?', (mid,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual((row['account'], row['chat'], row['subject_id']), (account, chat, member))
        self.assertTrue(all(item['subjectId'] == member for item in result['items']))
        for link in result['links']:
            self.assertEqual(link['subjectId'], member)
            for endpoint in (link['seedId'], link['memoryId']):
                row = self.store._db.execute(
                    'SELECT account,chat,subject_id FROM memories WHERE id=?', (endpoint,)).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual((row['account'], row['chat'], row['subject_id']), (account, chat, member))
        second = self._call(record, query)
        self.assertEqual(json.dumps(item_ids, sort_keys=True),
                         json.dumps([item['id'] for item in second['items']], sort_keys=True))
        self.assertEqual(json.dumps(result['links'], sort_keys=True),
                         json.dumps(second['links'], sort_keys=True))
        return result

    def test_seeded_300_write_mixed_scope_property_invariants(self):
        rng = random.Random(20261027)
        for _ in range(200):
            self.clock += 1000
            account, chat, member, topic = rng.choice(ACCOUNTS), rng.choice(CHATS), rng.choice(MEMBERS), rng.choice(TOPICS)
            self.remember(account, chat, member, topic)
        self.assertEqual(len({record[4] for record in self.records}), 200)
        operations = ['remember'] * 75 + ['supersede'] * 75 + ['archive'] * 75 + ['forget'] * 75
        rng.shuffle(operations)
        successful = {key: 0 for key in ('remember', 'supersede', 'archive', 'forget')}
        nonempty_checkpoints = 0
        cues = ('later', '后续', '之前', '')
        for turn in range(300):
            self.clock += 1000
            operation = operations[turn]
            if operation == 'remember':
                self.remember(rng.choice(ACCOUNTS), rng.choice(CHATS), rng.choice(MEMBERS), rng.choice(TOPICS))
                successful[operation] += 1
            elif operation == 'supersede':
                row = self._choose_row(
                    'SELECT m.account,m.chat,m.subject_id,e.topic_key,m.id FROM memories m '
                    'JOIN episode_facts ef ON ef.memory_id=m.id JOIN episodes e ON e.id=ef.episode_id '
                    'WHERE m.active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id) '
                    'ORDER BY m.id', (), rng)
                record = (row['account'], row['chat'], row['subject_id'], row['topic_key'], row['id'])
                self.remember(record[0], record[1], record[2], record[3],
                              text=f'{record[3]} 修订确认版本 {turn}', supersedes=record[4])
                successful[operation] += 1
            elif operation == 'archive':
                row = self._choose_row(
                    'SELECT m.account,m.chat,m.subject_id,e.topic_key,m.id FROM memories m '
                    'JOIN episode_facts ef ON ef.memory_id=m.id JOIN episodes e ON e.id=ef.episode_id '
                    'WHERE m.active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id) '
                    'ORDER BY m.id', (), rng)
                record = (row['account'], row['chat'], row['subject_id'], row['topic_key'], row['id'])
                self._archive(record)
                successful[operation] += 1
            else:
                row = self._choose_row('SELECT account,chat,id FROM memories ORDER BY id', (), rng)
                self.store.forget({**self._scope(row['account'], row['chat']), 'memoryId': row['id']})
                successful[operation] += 1
            if (turn + 1) % 50 == 0:
                row = self._choose_row(
                    'SELECT m.account,m.chat,m.subject_id,e.topic_key,m.id FROM memories m '
                    'JOIN episode_facts ef ON ef.memory_id=m.id JOIN episodes e ON e.id=ef.episode_id '
                    'WHERE m.active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id) '
                    'ORDER BY m.id', (), rng)
                seed = (row['account'], row['chat'], row['subject_id'], row['topic_key'], row['id'])
                phrase = rng.choice(cues)
                query = f'{seed[3]} {phrase}发生了什么' if phrase else f'{seed[3]}进展如何'
                checkpoint = self._assert_invariants(seed, query)
                nonempty_checkpoints += bool(checkpoint['items'])
        self.assertEqual(sum(successful.values()), 300)
        self.assertEqual(successful, {'remember': 75, 'supersede': 75, 'archive': 75, 'forget': 75})
        self.assertEqual((turn + 1) // 50, 6)
        self.assertGreater(nonempty_checkpoints, 0)

    def test_stale_generation_and_mid_retrieval_generation_change(self):
        record = (ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0],
                  self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0]))
        body = self._body(record, f'{TOPICS[0]}后续进展')
        body['expectedGeneration'] += 1
        stale = self._call_with_body(body)
        self.assertTrue(stale['stale'])
        self.assertEqual(stale['items'], [])

        body = self._body(record, f'{TOPICS[0]}后续进展')
        original_revalidate = self.store.revalidate
        invoked = False

        def forget_then_revalidate(check_body):
            nonlocal invoked
            if not invoked:
                invoked = True
                self.store.forget({**self._scope(record[0], record[1]), 'memoryId': record[4]})
            return original_revalidate(check_body)

        with patch.object(self.store, 'revalidate', side_effect=forget_then_revalidate):
            changed = self._call_with_body(body)
        self.assertTrue(changed['stale'])
        self.assertEqual(changed['items'], [])
        self.assertFalse(self.store._db.in_transaction)

    def _call_with_body(self, body):
        result = expand_associations(self.store, body)
        self.assertFalse(self.store._db.in_transaction)
        return result

    def test_two_character_chinese_anchor_links_distinct_topics(self):
        seed = self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], '星河A',
                             text='星河A开始，星河关联复审编号 ZX-17')
        self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], '星河B',
                      text='星河B完成，星河关联复审编号 ZX-17')
        record = (ACCOUNTS[0], CHATS[0], MEMBERS[0], '星河A', seed)
        result = self._call(record, '星河后续关联复审怎么样？')
        self.assertTrue(result['links'], result)
        self.assertEqual(result['links'][0]['linkType'], 'shared_entity')

    def test_direction_without_event_dates_uses_observation_or_reports_stale(self):
        seed = self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0], text=f'{TOPICS[0]}准备启动')
        candidate = self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0], text=f'{TOPICS[0]}准备后续推进')
        record = (ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0], seed)
        result = self._call(record, f'{TOPICS[0]}后续如何？')
        if not result['stale']:
            self.assertIn(candidate, {item['id'] for item in result['items']})
            self.assertIn(result['links'][0]['timeBasis'], {'observed', 'none'})

    def test_forget_immediately_removes_candidate_and_leaves_no_transaction(self):
        seed = self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0], text=f'{TOPICS[0]}开始复核')
        forgotten = self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0], text=f'{TOPICS[0]}复核归档')
        self.store.forget({**self._scope(ACCOUNTS[0], CHATS[0]), 'memoryId': forgotten})
        result = self._call((ACCOUNTS[0], CHATS[0], MEMBERS[0], TOPICS[0], seed),
                            f'{TOPICS[0]}后续复核进展')
        self.assertNotIn(forgotten, {item['id'] for item in result['items']})
        self.assertNotIn(forgotten, {link['memoryId'] for link in result['links']})
        self.assertFalse(self.store._db.in_transaction)

    def test_seeded_anchor_candidate_completeness_and_link_soundness(self):
        rng = random.Random(20261028)
        tokens = ('星海', '云岚', '银杉', '海榕', '岚秋', '琥珀', '暮霜', '竹影',
                  '松涛', '玉阶', '墨莲', '霁月', '晨露', '青瓦', '白鹭', '枫桥',
                  '岩松', '溪谷', '雪原', '潮汐', '流萤', '远帆', '石榴', '秋水')
        eligible_pairs = 0
        guarded_pairs = 0
        guarded_samples = 0
        total_samples = 32

        for sample in range(total_samples):
            self.clock += 1000
            crowded = sample >= 28
            count = 6 + sample - 28 if crowded else rng.randint(4, 5)
            common = rng.sample(tokens, count)
            seed_topic = '|'.join(common)
            chat = f'wechat:private:{99124000 + sample}'
            seed_id = self.remember(ACCOUNTS[0], chat, MEMBERS[0], seed_topic,
                                    text=seed_topic)
            for index, token in enumerate(common):
                self.clock += 1000
                candidate_topic = f'{token}甲{sample}_{index}'
                self.remember(ACCOUNTS[0], chat, MEMBERS[0], candidate_topic,
                             text=candidate_topic)

            record = (ACCOUNTS[0], chat, MEMBERS[0], seed_topic, seed_id)
            query = f'{seed_topic}？'
            seed_row = self.store._db.execute(
                'SELECT m.account,m.chat,m.subject_id,m.content,e.topic_key FROM memories m '
                'JOIN episode_facts ef ON ef.memory_id=m.id JOIN episodes e ON e.id=ef.episode_id '
                'WHERE m.id=? AND e.account=m.account AND e.chat=m.chat AND e.subject_id=m.subject_id',
                (seed_id,),
            ).fetchone()
            # P2 oracle: derive every eligible same-scope pair from stored facts,
            # not merely the records this fixture intended to create.
            actual_facts = self.store._db.execute(
                'SELECT m.id,m.account,m.chat,m.subject_id,m.content,e.topic_key FROM memories m '
                'JOIN episode_facts ef ON ef.memory_id=m.id JOIN episodes e ON e.id=ef.episode_id '
                'WHERE m.account=? AND m.chat=? AND m.subject_id=? AND m.active=1 '
                'AND e.account=m.account AND e.chat=m.chat AND e.subject_id=m.subject_id '
                'AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id) '
                'AND EXISTS(SELECT 1 FROM sources s JOIN source_records sr ON sr.account=s.account '
                'AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id '
                'WHERE s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id AND s.memory_id=m.id)',
                (ACCOUNTS[0], chat, MEMBERS[0]),
            ).fetchall()
            expected = set()
            for candidate in actual_facts:
                if candidate['id'] == seed_id:
                    continue
                candidate_ref = {'topic_key': candidate['topic_key'], 'content': candidate['content']}
                same_topic = AssociationRecall._norm_topic(seed_row['topic_key']) == \
                    AssociationRecall._norm_topic(candidate['topic_key'])
                if same_topic:
                    qualifies = AssociationRecall._topic_in_query(seed_row['topic_key'], query)
                else:
                    qualifies = AssociationRecall._shared_entity(
                        {'topic_key': seed_row['topic_key'], 'content': seed_row['content']},
                        candidate_ref, query) is not None
                if qualifies and AssociationRecall._topic_in_query(seed_row['topic_key'], query):
                    expected.add(candidate['id'])

            with CandidateReadRecorder(self.store) as captured:
                result = self._call(record, query)

            diagnostics = result['diagnostics']
            self.assertLessEqual(diagnostics['anchorCount'], AssociationRecall.MAX_FTS_ANCHORS)
            self.assertLessEqual(diagnostics['shortAnchorCount'], AssociationRecall.MAX_SHORT_ANCHORS)
            self.assertLessEqual(result['rowsRead'], MAX_SCAN)
            self.assertLessEqual(len(result['items']), MAX_EXTRA)

            # P1: soundness is unconditional for every returned cross-topic link.
            candidate_rows = {row['id']: row for row in captured.rows}
            for link in result['links']:
                self.assertIn(link['linkType'], {'shared_entity', 'shared_topic'})
                self.assertEqual(link['seedId'], seed_id)
                candidate = candidate_rows[link['memoryId']]
                self.assertEqual((candidate['account'], candidate['chat'], candidate['subject_id']),
                                 (seed_row['account'], seed_row['chat'], seed_row['subject_id']))
                if link['linkType'] == 'shared_entity':
                    candidate_topic = candidate['topic_key']
                    seed_tokens = AssociationRecall._entity_tokens(seed_row['topic_key'])
                    candidate_tokens = AssociationRecall._entity_tokens(candidate_topic)
                    seed_content_tokens = AssociationRecall._entity_tokens(seed_row['content'])
                    candidate_content_tokens = AssociationRecall._entity_tokens(candidate['content'])
                    query_tokens = AssociationRecall._entity_tokens(query)
                    anchor = link['anchor']
                    self.assertIn(anchor, seed_tokens)
                    self.assertIn(anchor, candidate_tokens)
                    self.assertIn(anchor, seed_content_tokens)
                    self.assertIn(anchor, candidate_content_tokens)
                    self.assertIn(anchor, query_tokens)
                    self.assertEqual(AssociationRecall._shared_entity(
                        {'topic_key': seed_row['topic_key'], 'content': seed_row['content']},
                        {'topic_key': candidate_topic, 'content': candidate['content']}, query), anchor)
                    self.assertTrue(AssociationRecall._topic_in_query(seed_row['topic_key'], query))
                else:
                    self.assertEqual(AssociationRecall._norm_topic(seed_row['topic_key']),
                                     AssociationRecall._norm_topic(candidate['topic_key']))
                    self.assertTrue(AssociationRecall._topic_in_query(seed_row['topic_key'], query))

            eligible_pairs += len(expected)
            guarded = (
                diagnostics['anchorCount'] < AssociationRecall.MAX_FTS_ANCHORS
                and diagnostics['shortAnchorCount'] < AssociationRecall.MAX_SHORT_ANCHORS
                and diagnostics['budgetExhausted'] is False
            )
            if guarded:
                guarded_samples += 1
                guarded_pairs += len(expected)
                self.assertTrue(expected.issubset(captured.ids),
                                {'sample': sample, 'expected': expected, 'candidateIds': captured.ids,
                                 'diagnostics': diagnostics, 'rowsRead': result['rowsRead']})
            else:
                self.assertTrue(diagnostics['budgetExhausted'] or diagnostics['anchorTruncated'])
                if crowded:
                    self.assertGreaterEqual(diagnostics['shortAnchorCount'], AssociationRecall.MAX_SHORT_ANCHORS)

        coverage = guarded_pairs / eligible_pairs if eligible_pairs else 0.0
        print(f'anchor property guard coverage: {guarded_pairs}/{eligible_pairs} '
              f'eligible pairs across {guarded_samples}/{total_samples} samples ({coverage:.1%})')
        self.assertGreaterEqual(coverage, .70, 'property guard coverage below 70%; adjust fixture distribution')
        self.assertGreaterEqual(guarded_samples, total_samples * .70)

    def test_anchor_candidate_set_monotonic_when_neither_budget_is_touched(self):
        tokens = ('星海', '云岚', '银杉', '海榕')
        seed_topic = '|'.join(tokens)
        seed_id = self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], seed_topic, text=seed_topic)
        for index, token in enumerate(tokens):
            candidate_topic = f'{token}甲单调{index}'
            self.remember(ACCOUNTS[0], CHATS[0], MEMBERS[0], candidate_topic, text=candidate_topic)

        record = (ACCOUNTS[0], CHATS[0], MEMBERS[0], seed_topic, seed_id)
        query = f'{seed_topic}？'
        with ExitStack() as stack:
            stack.enter_context(patch.object(AssociationRecall, 'MAX_FTS_ANCHORS', 8))
            stack.enter_context(patch.object(AssociationRecall, 'MAX_SHORT_ANCHORS', 6))
            with CandidateReadRecorder(self.store) as lower_capture:
                lower = self._call(record, query)
        with ExitStack() as stack:
            stack.enter_context(patch.object(AssociationRecall, 'MAX_FTS_ANCHORS', 9))
            stack.enter_context(patch.object(AssociationRecall, 'MAX_SHORT_ANCHORS', 6))
            with CandidateReadRecorder(self.store) as upper_capture:
                upper = self._call(record, query)

        for result, max_anchors, max_short in ((lower, 8, 5), (upper, 9, 6)):
            self.assertLess(result['diagnostics']['anchorCount'], max_anchors)
            self.assertLess(result['diagnostics']['shortAnchorCount'], max_short)
            self.assertFalse(result['diagnostics']['budgetExhausted'])
            self.assertFalse(result['diagnostics']['anchorTruncated'])
        self.assertTrue(lower_capture.ids.issubset(upper_capture.ids))


if __name__ == '__main__':
    unittest.main(verbosity=2)

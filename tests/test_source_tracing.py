"""Synthetic provenance checks: temporary SQLite only, no model or transport."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import json
import tempfile
import unittest
from pathlib import Path
from core.memory.MemoryStore import MemoryStore
from core.memory.GrowthMemory import GrowthMemory, H, migrate
from services.MemoryService import validate_source_records, ApiError

A, S = 'a'*64, 'b'*64
NOW = 1700000000000

class SourceTracingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.store = MemoryStore(Path(self.tmp.name)/'synthetic.db', now=lambda: NOW)
        self.scope = dict(accountScope=A, chatKey='wechat:private:123')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def add(self, n, content='Synthetic coffee preference', role='user', supersedes=None, time_unknown=False, kind='fact'):
        original = '  First line\n\t<original>\x00' + '☕'*1400 + '\nLast line  '
        record = dict(subjectId=S, sourceId=f'{n:064x}', text=original[:100],
                      originalText=original, originalLength=len(original),
                      observedAt=NOW-n*1000, role=role, truncated=True, timeUnknown=time_unknown)
        item = dict(subjectId=S, subject='Synthetic', kind=kind, content=content,
                    sourceIds=[record['sourceId']], observedAt=NOW, importance=.8, confidence=.9)
        if supersedes:
            item['supersedes'] = supersedes
        result = self.store.remember(dict(self.scope, requestId=str(n), expectedGeneration=0,
                                         items=[item], sourceRecords=validate_source_records([record])))
        return result['memoryIds'][0], record

    def evidence(self, mid, **extra):
        return self.store.evidence(dict(self.scope, subjectIds=[S], memoryIds=[mid],
                                       expectedGeneration=0, maxChars=40, **extra))['items'][0]

    def test_validator_preserves_all_roles_and_verbatim_original(self):
        for n, role in enumerate(('user','assistant','third-party','system'), 1):
            with self.subTest(role=role):
                mid, record = self.add(n, content=f'Synthetic fact number {n}', role=role, kind='event')
                ev = self.evidence(mid, includeOriginal=True)
                self.assertEqual(ev['role'], role)
                self.assertEqual(ev['observedAt'], record['observedAt'])
                self.assertEqual(ev['originalText'], record['originalText'])
                self.assertEqual(ev['text'], record['text'][:40])

    def test_merge_correction_recall_and_json_export_keep_separate_sources(self):
        mid, one = self.add(10)
        merged, two = self.add(11, role='third-party')
        self.assertEqual(mid, merged)
        corrected, three = self.add(12, content='Synthetic tea preference', supersedes=mid)
        recalled = self.store.recall(dict(self.scope, query='Synthetic preference', includeSuperseded=True))['items']
        exported = json.loads(json.dumps(recalled, ensure_ascii=False))
        by_id = {x['id']: x for x in exported}
        for key, records in ((mid, [one,two]), (corrected,[three])):
            refs = by_id[key]['sourceReferences']
            self.assertEqual({r['sourceId'] for r in refs}, {r['sourceId'] for r in records})
            for record in records:
                ref = next(r for r in refs if r['sourceId']==record['sourceId'])
                self.assertEqual(ref['role'], record['role'])
                self.assertEqual(ref['observedAt'], record['observedAt'])
                self.assertTrue(ref['hasOriginal'])
            ev = self.evidence(key, includeOriginal=True, includeSuperseded=True)
            self.assertIn(ev['originalText'], [r['originalText'] for r in records])
        valid = self.store.revalidate(dict(self.scope, memoryIds=[corrected], expectedGeneration=0))
        self.assertEqual(valid['items'][0]['sourceReferences'], by_id[corrected]['sourceReferences'])

    def test_original_is_opt_in(self):
        mid, _ = self.add(20)
        self.assertNotIn('originalText', self.evidence(mid))
        with self.assertRaises(ValueError):
            self.evidence(mid, includeOriginal='yes')

    def test_original_validation_scope_restart_and_forget(self):
        mid, record = self.add(30)
        for patch in ({'role':'invented'}, {'originalText':'different'},
                      {'originalText':'x'*100001}, {'sourceStart':1}):
            with self.subTest(patch=list(patch)):
                with self.assertRaises(ApiError):
                    validate_source_records([{**record, **patch}])
        wrong = self.store.evidence(dict(self.scope, subjectIds=['c'*64], memoryIds=[mid],
                                         expectedGeneration=0, includeOriginal=True))
        self.assertEqual(wrong['items'], [])
        stale = self.store.evidence(dict(self.scope, subjectIds=[S], memoryIds=[mid],
                                         expectedGeneration=1, includeOriginal=True))
        self.assertTrue(stale['stale'])
        self.assertEqual(stale['items'], [])
        self.store.close()
        self.store = MemoryStore(Path(self.tmp.name)/'synthetic.db', now=lambda: NOW)
        self.assertEqual(self.evidence(mid, includeOriginal=True)['originalText'], record['originalText'])
        self.store.forget(dict(self.scope, memoryId=mid))
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)

    def test_fallback_time_provenance_survives_storage_and_recall(self):
        from core.memory.WriteJournal import WriteJournal
        observation = dict(subjectId=S, subject='Synthetic', sourceId='f'*64, text='Synthetic coffee preference', at=NOW, timeUnknown=True)
        payload = WriteJournal(self.store)._payload(dict(observations=[observation], subjectIds=[S], sourceIds=['f'*64]))
        self.assertTrue(payload['observations'][0]['timeUnknown'])
        mid, _ = self.add(40, time_unknown=True)
        self.assertTrue(self.evidence(mid, includeOriginal=True)['timeUnknown'])
        recalled = self.store.recall(dict(self.scope, query='Synthetic coffee'))['items']
        self.assertTrue(recalled[0]['sourceReferences'][0]['timeUnknown'])

    def test_local_unlink_preserves_original_and_explicit_revoke_erases_it(self):
        for index, operation in enumerate(('forget_memory', 'forget_subject', 'revoke_source', 'delete_source_link')):
            with self.subTest(operation=operation):
                # Each path uses a fresh scope so generations remain independent.
                self.scope['chatKey'] = 'wechat:private:' + str(200 + index)
                mid, record = self.add(50)
                self.assertEqual(self.evidence(mid, includeOriginal=True)['originalText'], record['originalText'])
                row = self.store._db.execute('SELECT original_text,role FROM source_records WHERE source_id=?', (record['sourceId'],)).fetchone()
                self.assertEqual(tuple(row), (record['originalText'], 'user'))
                if operation == 'revoke_source':
                    self.store.revoke_source(dict(self.scope, subjectId=S, sourceId=record['sourceId'], expectedGeneration=0))
                elif operation == 'delete_source_link':
                    # Unlinking an interpretation cannot revoke its shared raw message.
                    self.store._db.execute('DELETE FROM sources WHERE memory_id=?', (mid,))
                    self.store._db.commit()
                else:
                    self.store.forget(dict(self.scope, **({'memoryId':mid} if operation == 'forget_memory' else {'subjectId':S})))
                remaining = self.store._db.execute('SELECT original_text,role FROM source_records WHERE account=? AND chat=? AND source_id=?', (A, self.scope['chatKey'], record['sourceId'])).fetchall()
                self.assertEqual([tuple(row) for row in remaining], [] if operation == 'revoke_source' else [(record['originalText'], 'user')])
                generation = self.store.stats(self.scope)['generation']
                result = self.store.evidence(dict(self.scope, subjectIds=[S], memoryIds=[mid], expectedGeneration=generation, includeOriginal=True))
                self.assertEqual(result['items'], [])

    def test_legacy_missing_source_is_explicitly_incomplete(self):
        result = self.store.remember(dict(self.scope, requestId='legacy', expectedGeneration=0,
            items=[dict(subjectId=S, subject='Synthetic', kind='fact', content='Synthetic legacy coffee',
                        sourceIds=['legacy-reference'], observedAt=NOW)]))
        recalled = self.store.recall(dict(self.scope, query='Synthetic legacy coffee'))['items'][0]
        self.assertEqual(recalled['id'], result['memoryIds'][0])
        self.assertEqual(recalled['sourceReferences'], [dict(subjectId=S, sourceId='legacy-reference',
                          observedAt=None, role='unknown', hasOriginal=False)])

class AssistantOnlySupportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.store = MemoryStore(Path(self.tmp.name)/'synthetic.db', now=lambda: NOW)
        self.scope = dict(accountScope=A, chatKey='wechat:private:123', expectedGeneration=0)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def remember(self, roles, kind='preference', request='write', records=True):
        sources = [f'{i+1:064x}' for i in range(len(roles))]
        evidence = []
        for source, role in zip(sources, roles):
            record = dict(subjectId=S, sourceId=source, text='I prefer synthetic coffee', observedAt=NOW)
            if role is not None:
                record['role'] = role
            evidence.append(record)
        return self.store.remember(dict(self.scope, requestId=request,
            items=[dict(subjectId=S, subject='Synthetic user', kind=kind,
                        content='Prefers synthetic coffee', sourceIds=sources)],
            sourceRecords=evidence if records else []))

    def assert_rejected(self, result):
        self.assertEqual(result['stored'], 0)
        self.assertEqual(result['memoryIds'], [])
        self.assertEqual(result['rejected'], [dict(index=0, reason='assistant-only source support for fact/preference')])

    def test_assistant_only_facts_and_preferences_are_rejected(self):
        for kind in ('fact', 'preference'):
            with self.subTest(kind=kind):
                result = self.remember(['assistant', 'assistant'], kind, request=kind)
                self.assert_rejected(result)
                self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0], 0)
                self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 0)
                self.assertEqual(self.remember(['assistant', 'assistant'], kind, request=kind), result)

    def test_positive_controls(self):
        for i, roles in enumerate((['user'], ['user', 'assistant'], [None], ['assistant', None])):
            with self.subTest(roles=roles):
                self.scope['chatKey'] = f'wechat:private:{200+i}'
                self.assertEqual(self.remember(roles)['stored'], 1)
        self.scope['chatKey'] = 'wechat:private:300'
        self.assertEqual(self.remember(['assistant'], kind='event')['stored'], 1)
        self.scope['chatKey'] = 'wechat:private:301'
        self.assertEqual(self.remember([None], records=False)['stored'], 1)

    def test_persisted_role_is_authoritative_and_legacy_null_is_allowed(self):
        self.assertEqual(self.remember(['assistant'], kind='event', request='seed')['stored'], 1)
        self.assert_rejected(self.remember(['user'], request='forged'))
        self.assert_rejected(self.remember(['assistant'], request='omitted', records=False))
        # Synthetic legacy database row, not a NULL role in a new API record.
        self.store._db.execute('ALTER TABLE source_records DROP COLUMN role')
        self.store._db.execute('ALTER TABLE source_records ADD COLUMN role TEXT')
        self.store._db.commit()
        self.assertEqual(self.remember([None], request='legacy', records=False)['stored'], 1)

    def test_single_assistant_source_is_rejected(self):
        self.assert_rejected(self.remember(['assistant']))


class GrowthSourceRoleIntegrationTests(unittest.TestCase):
    chat = 'wechat:private:123'
    source_text = '我喜欢简洁回复。'
    content = '用户偏好简洁回复'

    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: NOW)
        self.addCleanup(self.store.close)
        migrate(self.store, synthetic=True)
        self.growth = GrowthMemory(self.store)
        self.scope = dict(accountScope=A, chatKey=self.chat,
                          subjectIds=[S], expectedGeneration=0)

    def remember(self, request, sources, *, kind='preference'):
        source_records = []
        for label, role in sources:
            record = dict(subjectId=S, sourceId=H(label), text=self.source_text,
                          observedAt=NOW)
            if role is not None:
                record['role'] = role
            source_records.append(record)
        result = self.store.remember(dict(self.scope, requestId=request,
            items=[dict(subjectId=S, subject='用户', kind=kind,
                        slot='reply_style', content=self.content, claimText=self.source_text,
                        confidence=.9, importance=.7,
                        sourceIds=[H(label) for label, _ in sources])],
            sourceRecords=source_records))
        self.assertTrue(result['ok'])
        self.assertEqual(result['rejected'], [])
        self.assertIsNone(self.store.growth_last_error)
        return result

    def heads(self):
        return self.growth._heads(A, self.scope['chatKey'], [S])

    def assert_support(self, count, score, state):
        heads = self.heads()
        self.assertEqual({head['family'] for head in heads}, {'user', 'self'})
        self.assertEqual(len(heads), 2)
        for head in heads:
            with self.subTest(predicate=head['predicate']):
                self.assertEqual(json.loads(head['metadata'])['supportCount'], count)
                self.assertAlmostEqual(head['score'], score)
                self.assertEqual(head['state'], state)

    def assert_derived_roles_match_persisted_sources(self):
        rows = self.store._db.execute(
            "SELECT e.metadata,sr.role FROM growth_events e "
            "JOIN growth_refs r ON r.event_id=e.event_id "
            "JOIN source_records sr ON sr.account=e.account AND sr.chat=e.chat "
            "AND sr.subject_id=e.subject_id AND sr.source_id=r.source_id "
            "WHERE e.event_kind IN ('user_fact','style_reference')").fetchall()
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(json.loads(row['metadata'])['authorRole'], row['role'])

    def test_adding_assistant_source_to_user_memory_does_not_promote_growth(self):
        first = self.remember('one-user', [('user-source', 'user')])
        self.assertEqual(first['stored'], 1)
        self.assert_support(1, .9, 'context_supported')

        # A fresh scope compares identical content with a larger source set,
        # without going through the Store's source-id retry short circuit.
        self.scope['chatKey'] = 'wechat:private:456'
        mixed = self.remember('mixed', [('user-source', 'user'),
                                        ('assistant-source', 'assistant')])
        self.assertEqual(mixed['stored'], 1)
        self.assertEqual(self.store._db.execute(
            'SELECT count(*) FROM sources WHERE chat=?', (self.scope['chatKey'],)).fetchone()[0], 2)
        self.assertEqual({row[0] for row in self.store._db.execute(
            'SELECT role FROM source_records WHERE chat=?', (self.scope['chatKey'],))},
                         {'user', 'assistant'})
        self.assert_support(1, .9, 'context_supported')
        self.assert_derived_roles_match_persisted_sources()

    def test_new_mixed_memory_counts_only_genuine_user_sources(self):
        self.remember('mixed-initial', [('user-one', 'user'),
                                        ('assistant', 'assistant'),
                                        ('unknown', 'unknown'),
                                        ('system', 'system'),
                                        ('third-party', 'third-party')])
        self.assert_support(1, .9, 'context_supported')
        self.assert_derived_roles_match_persisted_sources()

    def test_two_genuine_user_sources_remain_independent_despite_mixed_sources(self):
        self.remember('two-users', [('user-one', 'user'), ('user-two', 'user'),
                                    ('assistant', 'assistant'), ('unknown', 'unknown')])
        self.assert_support(2, 1.8, 'adopted')
        self.assert_derived_roles_match_persisted_sources()

    def test_non_user_only_events_remain_canonical_without_becoming_user_facts(self):
        for index, role in enumerate(('assistant', 'unknown', 'system', 'third-party', None)):
            with self.subTest(role=role):
                self.scope['chatKey'] = f'wechat:private:{200+index}'
                result = self.remember(f'event-{index}', [(f'event-source-{index}', role)], kind='event')
                self.assertEqual(result['stored'], 1)
                source = self.store._db.execute(
                    'SELECT role FROM source_records WHERE source_id=?',
                    (H(f'event-source-{index}'),)).fetchone()
                self.assertEqual(source['role'], role or 'unknown')
                self.assertEqual(self.growth._heads(A, self.scope['chatKey'], [S]), [])
                self.assertEqual(self.store._db.execute(
                    "SELECT count(*) FROM growth_events WHERE chat=? "
                    "AND event_kind IN ('user_fact','style_reference')",
                    (self.scope['chatKey'],)).fetchone()[0], 0)
                selected = self.growth.select(dict(self.scope, query='关于我的回复习惯'))
                self.assertEqual(selected['items'], [])

    def test_persisted_role_wins_over_relabeling_in_later_mixed_write(self):
        self.remember('assistant-event', [('immutable-source', 'assistant')], kind='event')
        self.remember('mixed-forged-role', [('new-user', 'user'), ('immutable-source', 'user')])
        self.assertEqual(self.store._db.execute(
            'SELECT role FROM source_records WHERE source_id=?',
            (H('immutable-source'),)).fetchone()[0], 'assistant')
        self.assert_support(1, .9, 'context_supported')
        self.assert_derived_roles_match_persisted_sources()


if __name__ == '__main__':
    unittest.main()

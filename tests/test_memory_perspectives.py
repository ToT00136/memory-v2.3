"""Four independent view namespaces using only synthetic in-memory databases."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryOrganization import MemoryMaintenance
from core.memory.AssociationRecall import expand_associations
from core.memory.CognitiveSupport import eligible
from core.memory.GrowthMemory import GrowthMemory, migrate
from core.memory.WriteJournal import WriteJournal

A, S, SOURCE = 'a' * 64, 'b' * 64, 'c' * 64
C = 'wechat:private:600042'
NOW = 1800000000000
VIEWS = ('self', 'user', 'third-person', 'hypothetical')
SCOPE = {'accountScope': A, 'chatKey': C}


class Embedder:
    name = 'synthetic'; dimension = 2
    def encode(self, texts):
        return [[1., 0.] for _ in texts]


class PerspectiveMemoryTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: NOW, embedder=Embedder())
        self.addCleanup(self.store.close)

    def write(self, view='self', request='same-request', source=SOURCE,
              content='synthetic mountain project', generation=0, **item_fields):
        return self.store.remember({**SCOPE, 'perspective': view,
            'requestId': request, 'expectedGeneration': generation,
            'sourceRecords': [{'subjectId': S, 'sourceId': source, 'text': content,
                               'role': 'user', 'observedAt': NOW}],
            'items': [{'subjectId': S, 'subject': 'synthetic', 'kind': 'event',
                       'content': content, 'sourceIds': [source], 'slot': 'mountain', 'topicKey': 'mountain',
                       **item_fields}]})

    def scope(self, view='self', **extra):
        return {**SCOPE, 'perspective': view, 'subjectIds': [S],
                'expectedGeneration': 0, **extra}

    def seed(self):
        return {view:self.write(view)['memoryIds'][0] for view in VIEWS}

    def test_same_receipt_source_and_content_have_four_disjoint_ids(self):
        ids = self.seed()
        self.assertEqual(len(set(ids.values())), 4)
        for view, mid in ids.items():
            self.assertTrue(mid.startswith(view + ':'))
            self.assertEqual(self.write(view)['memoryIds'], [mid])
            self.assertEqual(self.store.stats(self.scope(view))['active'], 1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources').fetchone()[0], 4)

    def test_default_self_stores_user_profile_facts_with_shared_raw_source_identity(self):
        content = '用户正在学习Rust'
        body = {**SCOPE, 'requestId': 'default-profile', 'expectedGeneration': 0,
            'sourceRecords': [{'subjectId': S, 'sourceId': SOURCE, 'text': content,
                               'role': 'user', 'observedAt': NOW}],
            'items': [{'subjectId': S, 'subject': '用户', 'kind': 'fact',
                       'slot': 'study_language', 'content': content, 'sourceIds': [SOURCE]}]}
        default = self.store.remember(body)
        self.assertEqual(default['stored'], 1)
        self.assertEqual(self.store.remember({**body, 'perspective': 'self'}), default)
        other = self.store.remember({**body, 'perspective': 'user'})
        self.assertEqual(other['stored'], 1)
        self.assertNotEqual(default['memoryIds'], other['memoryIds'])
        for view, result in [('self', default), ('user', other)]:
            items = self.store.revalidate(self.scope(view, memoryIds=result['memoryIds']))['items']
            self.assertEqual([(item['perspective'], item['content']) for item in items], [(view, content)])
            evidence = self.store.evidence(self.scope(view, memoryIds=result['memoryIds']))['items']
            self.assertEqual([(item['sourceId'], item['role']) for item in evidence], [(SOURCE, 'user')])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources').fetchone()[0], 2)

    def test_recall_dense_cache_fts_and_exact_id_reads_do_not_cross_views(self):
        ids = self.seed()
        for view in VIEWS * 2:
            body = self.scope(view, memoryIds=list(ids.values()), query='synthetic mountain')
            recalled = self.store.recall(body)['items']
            self.assertEqual([item['id'] for item in recalled], [ids[view]])
            self.assertEqual(recalled[0]['perspective'], view)
            self.assertEqual([x['id'] for x in self.store.revalidate(body)['items']], [ids[view]])
            evidence = self.store.evidence(body)['items']
            self.assertEqual(evidence[0]['memoryIds'], [ids[view]])
            working = self.store.working_set({**body, 'selectors': [
                {'subjectId': S, 'kind': 'event', 'slot': 'mountain'}]})['items']
            self.assertEqual([x['id'] for x in working], [ids[view]])
            eps = self.store.episodes(body)['items']
            self.assertEqual([x for ep in eps for x in ep['factIds']], [ids[view]])
            for other in VIEWS:
                self.assertEqual(eligible(self.store,A,C,ids[other],view,S) is not None, other == view)
        default = self.store.recall({**SCOPE, 'query': 'mountain'})['items']
        self.assertEqual([x['id'] for x in default], [ids['self']])
        self.assertEqual({key[2] for key in self.store._vector_cache}, set(VIEWS))

    def test_supersession_and_claim_conflicts_never_compare_other_views(self):
        first = self.write('self', content='我正在学习Rust', kind='fact', slot='study_language')['memoryIds'][0]
        second = self.write('user', content='我正在学习Go', kind='fact', slot='study_language')['memoryIds'][0]
        for view, mid in [('self', first), ('user', second)]:
            item = self.store.revalidate(self.scope(view,memoryIds=[mid]))['items'][0]
            self.assertEqual(item['claimState'], 'current')
            self.assertEqual(item['conflictIds'], [])
        with self.assertRaises(ValueError):
            self.write('user', request='bad-correction', source='d'*64,
                       content='我正在学习Python', supersedes=first, kind='fact', slot='study_language')
        corrected = self.write('user', request='correction', source='e'*64,
                       content='我正在学习Python', supersedes=second, kind='fact', slot='study_language')['memoryIds'][0]
        self.assertEqual(self.store.revalidate(self.scope('self',memoryIds=[first]))['items'][0]['id'],first)
        self.assertEqual(self.store.revalidate(self.scope('user',memoryIds=[second,corrected]))['items'][0]['id'],corrected)

    def test_forget_one_view_preserves_other_views_and_blocks_its_source_replay(self):
        ids = self.seed()
        forgotten = self.store.forget({**self.scope('user'), 'memoryId':ids['user']})
        self.assertEqual(forgotten['memoryIds'],[ids['user']])
        for view in ('self','third-person','hypothetical'):
            body=self.scope(view,expectedGeneration=1,memoryIds=[ids[view]])
            self.assertEqual(self.store.evidence(body)['items'][0]['memoryIds'],[ids[view]])
        replay=self.write('user',request='replay',generation=1)
        self.assertEqual(replay['memoryIds'],[])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],3)

    def test_foreign_id_forget_and_unsupported_optional_paths_fail_closed(self):
        ids = self.seed()
        self.assertEqual(self.store.forget({**self.scope('self'),'memoryId':ids['user']})['forgotten'],0)
        with self.assertRaises(ValueError):
            self.store.working_set(self.scope('user', coverageMode='resident_profile_v1',needKey='hobby'))
        with self.assertRaises(ValueError):
            expand_associations(self.store,self.scope('user',memoryIds=[ids['user']],query='mountain'))
        with self.assertRaises(ValueError):
            MemoryMaintenance(self.store).review(self.scope('user',expectedGeneration=1))
        with self.assertRaises(ValueError):
            WriteJournal(self.store).claim(self.scope('user',workerId='synthetic'))

    def test_supported_aliases_normalize_and_invalid_or_mixed_views_do_not_write(self):
        mid=self.write(' THIRD_PERSON ')['memoryIds'][0]
        self.assertTrue(mid.startswith('third-person:'))
        self.assertEqual(self.write('observer')['memoryIds'],[mid])
        for view in ('bogus',None,True,[],{}):
            with self.assertRaises(ValueError): self.write(view,request='bad')
        with self.assertRaises(ValueError):
            self.write('user',request='mixed',perspective='self')
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],1)

    def test_assistant_and_ai_aliases_reject_request_and_item_writes(self):
        for index, alias in enumerate(('assistant', 'ai', ' ASSISTANT ', ' Ai ')):
            with self.subTest(alias=alias, location='request'):
                with self.assertRaisesRegex(ValueError, 'assistant/ai.*self.*user-profile'):
                    self.write(alias, request='bad-request-' + str(index))
            with self.subTest(alias=alias, location='item'):
                with self.assertRaisesRegex(ValueError, 'assistant/ai.*self.*user-profile'):
                    self.write('self', request='bad-item-' + str(index), perspective=alias)
        for table in ('memories', 'sources', 'source_records', 'requests', 'perspective_requests'):
            self.assertEqual(self.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)

    def test_item_aliases_are_rejected_before_replayed_receipts(self):
        mid = self.write()['memoryIds'][0]
        for alias in ('assistant', 'ai', ' ASSISTANT ', ' Ai '):
            with self.subTest(alias=alias):
                with self.assertRaisesRegex(ValueError, 'assistant/ai.*self.*user-profile'):
                    self.write(perspective=alias)
        self.assertEqual(self.write()['memoryIds'], [mid])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM requests').fetchone()[0], 1)

    def test_journal_and_reads_reject_assistant_and_ai_aliases(self):
        journal = WriteJournal(self.store)
        for alias in ('assistant', 'ai', ' ASSISTANT ', ' Ai '):
            with self.subTest(alias=alias):
                body = {**SCOPE, 'perspective': alias, 'requestId': 'bad-journal',
                        'expectedGeneration': 0, 'subjectIds': [], 'sourceIds': [],
                        'observations': [], 'text': ''}
                with self.assertRaisesRegex(ValueError, 'assistant/ai.*self.*user-profile'):
                    journal.enqueue(body)
                with self.assertRaisesRegex(ValueError, 'assistant/ai.*self.*user-profile'):
                    self.store.recall(self.scope(alias, query='synthetic mountain'))
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_write_jobs').fetchone()[0], 0)

    def test_growth_only_consumes_self_canonical_evidence(self):
        migrate(self.store, synthetic=True)
        self.write('hypothetical',content='我通常喜欢简洁回答',kind='preference',slot='reply_style')
        growth=GrowthMemory(self.store)
        with self.store._lock:
            growth.refresh(A,C,[S])
            self.store._db.commit()
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM growth_events WHERE event_kind IN ('user_fact','style_reference')").fetchone()[0],0)
        with self.assertRaises(ValueError):growth.select(self.scope('hypothetical'))

    def test_explicit_source_revocation_removes_all_views_and_refreshes_claims(self):
        self.write('self',content='我正在学习Rust',kind='fact',slot='study_language')
        self.write('user',content='我正在学习Rust',kind='fact',slot='study_language')
        current=self.write('user',request='other',source='d'*64,content='我不正在学习Rust',kind='fact',slot='study_language')['memoryIds'][0]
        self.assertEqual(self.store.revalidate(self.scope('user',memoryIds=[current]))['items'][0]['claimState'],'disputed')
        revoked=self.store.revoke_source({**SCOPE,'subjectId':S,'sourceId':SOURCE,'expectedGeneration':0})
        self.assertEqual(revoked['forgotten'],2)
        checked=self.store.revalidate(self.scope('user',memoryIds=[current],expectedGeneration=1))['items']
        self.assertEqual(checked[0]['claimState'],'current')
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM perspective_requests').fetchone()[0],0)

    def test_managed_physical_source_tombstone_invalidates_reflection(self):
        from core.memory.IdentityConstitution import IdentityConstitution, TrustedPrincipal, migrate as migrate_identity
        from core.memory.ReflectionMemory import ReflectionMemory
        logical='d'*64
        class Provider:
            def selection_revision(self,**unused):return 0
            def resolve(self,*,account,chat,action):
                return TrustedPrincipal(S,account,chat,logical,frozenset({'memory.use','identity.manage'}),True)
        self.store.trusted_identity=Provider()
        migrate_identity(self.store,synthetic=True)
        provisioned=IdentityConstitution(self.store).provision({**SCOPE,'logicalId':logical,
            'core':{'personaDigest':'e'*64,'identityDigest':'f'*64}})
        generation=self.store.stats(SCOPE)['generation']
        mid=self.write(generation=generation)['memoryIds'][0]
        api=ReflectionMemory(self.store)
        body=self.scope(expectedGeneration=generation,subjectId=S,memoryIds=[mid])
        rid=api.generate(body)['reflection']['id']
        api.admit({**body,'reflectionId':rid})
        self.assertNotEqual(provisioned['namespace'],A)
        self.store._db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(A,C,S,SOURCE,NOW,generation))
        self.store._db.commit()
        checked=api.revalidate({**body,'reflectionIds':[rid]})
        self.assertEqual(checked['items'],[])
        self.assertIsNone(eligible(self.store,provisioned['namespace'],C,mid,'self',S))

    def test_per_view_source_tombstone_invalidates_only_its_reflection(self):
        from core.memory.ReflectionMemory import ReflectionMemory
        ids=self.seed();api=ReflectionMemory(self.store)
        body=self.scope('user',subjectId=S,memoryIds=[ids['user']])
        rid=api.generate(body)['reflection']['id']
        api.admit({**body,'reflectionId':rid})
        self.store._db.execute('INSERT INTO perspective_source_tombstones VALUES(?,?,?,?,?)',(A,C,'user',S,SOURCE))
        self.store._db.commit()
        self.assertEqual(api.revalidate({**body,'reflectionIds':[rid]})['items'],[])
        self.assertIsNone(eligible(self.store,A,C,ids['user'],'user',S))
        self.assertIsNotNone(eligible(self.store,A,C,ids['self'],'self',S))

    def test_failed_source_schema_migration_rolls_back_all_changes(self):
        mid=self.write()['memoryIds'][0]
        db=self.store._db
        db.execute('DROP TRIGGER IF EXISTS revoke_source_record_after_source_delete')
        db.execute('ALTER TABLE sources RENAME TO sources_new')
        db.execute('CREATE TABLE sources(account TEXT NOT NULL,chat TEXT NOT NULL,source_id TEXT NOT NULL,subject_id TEXT NOT NULL,kind TEXT NOT NULL,norm_content TEXT NOT NULL,memory_id TEXT NOT NULL REFERENCES memories(id),PRIMARY KEY(account,chat,source_id,subject_id,kind,norm_content))')
        db.execute('INSERT INTO sources SELECT * FROM sources_new')
        db.execute('DROP TABLE sources_new')
        db.commit()
        def deny_new_sources(action,name,*unused):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_CREATE_TABLE and name=='sources' else sqlite3.SQLITE_OK
        db.set_authorizer(deny_new_sources)
        try:
            with self.assertRaises(sqlite3.DatabaseError):self.store._init_perspective_schema()
        finally:db.set_authorizer(None)
        self.assertEqual(db.execute('SELECT memory_id FROM sources').fetchone()[0],mid)
        self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='sources_legacy_perspectives'").fetchone())
        self.assertNotIn('memory_id',[row[1] for row in db.execute('PRAGMA table_info(sources)') if row[5]])
        self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='memories_active_fact'").fetchone())

    def test_legacy_database_migration_preserves_ids_and_self_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'synthetic.sqlite3'
            legacy=MemoryStore(path,now=lambda:NOW)
            old_id=legacy.remember({**SCOPE,'requestId':'legacy','expectedGeneration':0,
                'sourceRecords':[{'subjectId':S,'sourceId':SOURCE,'text':'synthetic legacy event','observedAt':NOW,'role':'user'}],
                'items':[{'subjectId':S,'subject':'synthetic','kind':'event','content':'synthetic legacy event','sourceIds':[SOURCE]}]})['memoryIds'][0]
            # Downgrade just the namespace schema to emulate a pre-view store.
            db=legacy._db
            db.execute('PRAGMA foreign_keys=OFF')
            original_id='1'*32
            db.execute('UPDATE memories SET id=? WHERE id=?',(original_id,old_id))
            db.execute('UPDATE sources SET memory_id=? WHERE memory_id=?',(original_id,old_id))
            db.execute('UPDATE requests SET response=replace(response,?,?)',(old_id,original_id))
            old_id=original_id
            db.execute('DROP INDEX memories_active_fact')
            db.execute('DROP INDEX memories_perspective_scope')
            db.execute('DROP TRIGGER IF EXISTS revoke_source_record_after_source_delete')
            db.execute('ALTER TABLE sources RENAME TO sources_new')
            db.execute('CREATE TABLE sources(account TEXT NOT NULL,chat TEXT NOT NULL,source_id TEXT NOT NULL,subject_id TEXT NOT NULL,kind TEXT NOT NULL,norm_content TEXT NOT NULL,memory_id TEXT NOT NULL REFERENCES memories(id),PRIMARY KEY(account,chat,source_id,subject_id,kind,norm_content))')
            db.execute('INSERT INTO sources SELECT * FROM sources_new')
            db.execute('DROP TABLE sources_new')
            db.execute('ALTER TABLE memories DROP COLUMN perspective')
            db.commit();legacy.close()
            migrated=MemoryStore(path,now=lambda:NOW)
            try:
                row=migrated._db.execute('SELECT id,perspective FROM memories').fetchone()
                self.assertEqual(tuple(row),(old_id,'self'))
                self.assertEqual(migrated._db.execute('SELECT request_id FROM requests').fetchone()[0],'legacy')
                self.assertTrue(migrated.health()['ok'])
                evidence=migrated.evidence({**SCOPE,'subjectIds':[S],'memoryIds':[old_id],'expectedGeneration':0})['items']
                self.assertEqual(evidence[0]['text'],'synthetic legacy event')
                self.assertEqual(evidence[0]['role'],'user')
                self.assertEqual(migrated._request_receipt(A,C,'legacy','self')[0].count(old_id),1)
                other=migrated.remember({**SCOPE,'perspective':'user','requestId':'legacy','expectedGeneration':0,'items':[{'subjectId':S,'subject':'synthetic','kind':'event','content':'synthetic legacy event','sourceIds':[SOURCE]}]})
                self.assertTrue(other['memoryIds'][0].startswith('user:'))
                self.assertNotEqual(other['memoryIds'],[old_id])
            finally:migrated.close()


if __name__ == '__main__':unittest.main()

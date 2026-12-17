"""Owner contract: shared raw provenance, independently reassessed memories."""
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.GrowthMemory import migrate

A, S, C = 'a' * 64, 'b' * 64, 'wechat:private:123'
NOW = 1780000000000
VIEWS = ('self', 'user', 'third-person', 'hypothetical')


def source(label):
    return hashlib.sha256(label.encode()).hexdigest()


class SharedSourceRevocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='shared-revoke-')
        self.path = Path(self.tmp.name) / 'memory.sqlite3'
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.counter = 0

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def body(self, view='self', **kw):
        return dict(accountScope=A, chatKey=C, perspective=view, subjectIds=[S], **kw)

    def generation(self):
        return self.store.stats(self.body())['generation']

    def write(self, src, text, view='self', content=None, **kw):
        self.counter += 1
        item = dict(subjectId=S, subject='用户', kind='event', content=content or text,
                    sourceIds=[src], observedAt=NOW-100, confidence=.8, importance=.6)
        item.update(kw.pop('item', {}))
        record = dict(subjectId=S, sourceId=src, text=text, role='user', observedAt=item['observedAt'])
        record.update(kw.pop('record', {}))
        return self.store.remember(self.body(view, requestId=str(self.counter), expectedGeneration=self.generation(),
                                            items=[item], sourceRecords=[record], **kw))['memoryIds'][0]

    def revoke(self, src):
        return self.store.revoke_source(self.body(subjectId=S, sourceId=src, expectedGeneration=self.generation()))

    def read(self, mid, view='self'):
        return self.store.revalidate(self.body(view, memoryIds=[mid], expectedGeneration=self.generation(),
                                               includeSuperseded=True, includeArchived=True))['items']

    def test_one_raw_message_unlinked_from_every_view_with_independent_survivors(self):
        shared, other = source('shared'), source('independent')
        mids = {v: self.write(shared, 'shared original marker', v) for v in VIEWS}
        self.write(other, 'shared original marker', 'hypothetical', item={'confidence': .35, 'importance': .2})
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records WHERE source_id=?', (shared,)).fetchone()[0], 1)
        result = self.revoke(shared)
        self.assertEqual(set(result['memoryIds']), {mids[v] for v in VIEWS if v != 'hypothetical'})
        self.assertEqual(result['reevaluatedMemoryIds'], [mids['hypothetical']])
        self.assertEqual(result['forgotten'], 3)
        for v in VIEWS:
            items = self.read(mids[v], v)
            self.assertEqual(bool(items), v == 'hypothetical')
        survivor = self.read(mids['hypothetical'], 'hypothetical')[0]
        self.assertEqual((survivor['confidence'], survivor['importance']), (.35, .2))
        self.assertEqual([x['sourceId'] for x in survivor['sourceReferences']], [other])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources WHERE source_id=?', (shared,)).fetchone()[0], 0)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records WHERE source_id=?', (shared,)).fetchone()[0], 0)
        self.assertEqual(self.store.source_status(self.body(subjectId=S, sourceIds=[shared, other]))['revokedSourceIds'], [shared])

    def test_survivor_scores_and_observation_use_remaining_contributions_only(self):
        weak, strong = source('weak'), source('strong')
        mid = self.write(weak, 'independent surviving event', item={'confidence': .25, 'importance': .15, 'observedAt': NOW-500})
        self.assertEqual(mid, self.write(strong, 'independent surviving event', item={'confidence': .98, 'importance': .95, 'observedAt': NOW-10}))
        self.store._vector_cache['cached old vector'] = True
        result = self.revoke(strong)
        row = self.read(mid)[0]
        self.assertEqual(result['forgotten'], 0)
        self.assertEqual((row['confidence'], row['importance'], row['observedAt']), (.25, .15, NOW-500))
        self.assertEqual(self.store._vector_cache, {})
        self.assertEqual([r[0] for r in self.store._db.execute('SELECT source_id FROM memory_source_support')], [weak])

    def test_survivor_rebuilds_relative_time_status_claim_and_identity(self):
        known, unknown = source('known time'), source('unknown time')
        quote = '我今天计划提交报告'
        mid = self.write(known, quote, content='用户计划提交报告', item={'claimText': quote}, timeZone='UTC')
        self.write(unknown, quote, content='用户计划提交报告', item={'claimText': quote, 'sourceIds': [known, unknown]},
                   record={'timeUnknown': True}, timeZone='UTC')
        old = self.read(mid)[0]
        self.assertEqual(old['temporal']['status'], 'planned')
        self.assertIsNotNone(old['temporal']['eventStart'])
        self.revoke(known)
        row = self.read(mid)[0]
        self.assertEqual(row['temporal']['status'], 'planned')
        self.assertIsNone(row['temporal']['eventStart'])
        claim = self.store._db.execute('SELECT * FROM memory_claims WHERE memory_id=?', (mid,)).fetchone()
        self.assertTrue(claim is None or claim['time_context'] is None)
        norm = self.store._db.execute('SELECT norm_content FROM memories WHERE id=?', (mid,)).fetchone()[0]
        self.assertNotIn('date:', norm)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM episode_facts WHERE memory_id=?', (mid,)).fetchone()[0], 0)

    def test_status_and_claim_quote_from_removed_source_do_not_survive(self):
        original, keep = source('completion'), source('bare event')
        mid = self.write(original, '我已经提交报告', content='用户提交报告', item={'claimText': '我已经提交报告'})
        self.write(keep, '我提交报告', content='用户提交报告', item={'claimText': '我提交报告'})
        self.revoke(original)
        row = self.read(mid)[0]
        self.assertNotIn('temporal', row)
        claim = self.store._db.execute('SELECT claim_text FROM memory_claims WHERE memory_id=?', (mid,)).fetchone()
        self.assertTrue(claim is None or claim[0] == '我提交报告')

    def test_remaining_assistant_only_profile_support_becomes_non_recallable(self):
        user, assistant = source('user profile'), source('assistant profile')
        content = '用户喜欢简短回复'
        mid = self.write(user, '我喜欢简短回复', content=content, item={'kind': 'preference'})
        self.counter += 1
        self.store.remember(self.body(requestId=str(self.counter), expectedGeneration=0,
            sourceRecords=[dict(subjectId=S, sourceId=assistant, text='用户喜欢简短回复', role='assistant', observedAt=NOW-100)],
            items=[dict(subjectId=S, subject='用户', kind='preference', content=content, sourceIds=[user, assistant])]))
        result = self.revoke(user)
        self.assertIn(mid, result['memoryIds'])
        self.assertEqual(self.read(mid), [])
        self.assertEqual(self.store.recall(self.body(query=content, includeSuperseded=True))['items'], [])
        self.assertEqual(self.store.source_status(self.body(subjectId=S, sourceIds=[assistant]))['revokedSourceIds'], [])

    def test_assistant_and_contradictory_user_sources_cannot_jointly_preserve_profile(self):
        positive, assistant, negative = source('positive'), source('assistant'), source('negative')
        mid = self.write(positive, '我喜欢咖啡', content='用户喜欢咖啡', item={'kind': 'preference'})
        self.store.remember(self.body(requestId='mixed invalid profile', expectedGeneration=0,
            sourceRecords=[dict(subjectId=S, sourceId=assistant, text='我喜欢咖啡', role='assistant', observedAt=NOW-100),
                           dict(subjectId=S, sourceId=negative, text='我不喜欢咖啡', role='user', observedAt=NOW-100)],
            items=[dict(subjectId=S, subject='用户', kind='preference', content='用户喜欢咖啡',
                        sourceIds=[positive, assistant, negative])]))
        self.revoke(positive)
        self.assertEqual(self.read(mid), [])
        self.assertEqual(self.store.recall(self.body(query='咖啡', includeSuperseded=True))['items'], [])
        self.assertEqual(self.store.source_status(self.body(subjectId=S, sourceIds=[assistant, negative]))['revokedSourceIds'], [])

    def test_survivor_replaces_revoked_display_subject_slot_content_and_vector(self):
        gone, keep = source('sticky metadata'), source('fresh metadata')
        self.store._encode = lambda texts: ('synthetic', 2, [[1., 0.] for _ in texts])
        mid = self.write(gone, 'Shared supported outing', item={'subject': 'revoked-subject-canary', 'slot': 'revoked-slot-canary'})
        self.write(keep, 'shared supported outing', item={'subject': 'Synthetic subject'})
        self.revoke(gone)
        row = self.read(mid)[0]
        self.assertEqual((row['subject'], row['slot'], row['content']), ('Synthetic subject', None, 'shared supported outing'))
        stored = self.store._db.execute('SELECT model,vector_blob FROM memories WHERE id=?', (mid,)).fetchone()
        self.assertEqual(tuple(stored), (None, None))
        if self.store._has_fts:
            self.assertEqual(self.store._db.execute('SELECT content FROM memory_fts').fetchone()[0], 'shared supported outing')
        self.assertNotIn('revoked-subject-canary', '\n'.join(self.store._db.iterdump()))
        self.assertNotIn('revoked-slot-canary', '\n'.join(self.store._db.iterdump()))

    def test_literal_detail_supported_only_by_revoked_source_is_not_retained(self):
        for view in VIEWS:
            with self.subTest(view=view):
                gone, keep = source('detail gone '+view), source('detail keep '+view)
                content = 'synthetic outing violetcanary'
                mid = self.write(gone, content, view)
                # A multi-source interpretation cannot launder a literal detail
                # onto an unrelated source by merely listing its source ID.
                self.write(keep, 'synthetic outing', view, content=content,
                           item={'sourceIds': [gone, keep]})
                self.revoke(gone)
                self.assertEqual(self.read(mid, view), [])
                self.assertEqual(self.store.recall(self.body(view, query='violetcanary', includeSuperseded=True))['items'], [])
        self.assertNotIn('violetcanary', '\n'.join(self.store._db.iterdump()))

    def test_detail_outside_excerpt_is_checked_against_the_full_original(self):
        gone, keep = source('full original gone'), source('full original keep')
        excerpt, original = 'synthetic outing', 'synthetic outing violetcanary'
        mid = self.write(gone, excerpt, content=original, record={'originalText': original})
        self.write(keep, excerpt, content=original, item={'sourceIds': [gone, keep]})
        self.revoke(gone)
        self.assertEqual(self.read(mid), [])
        self.assertNotIn('violetcanary', '\n'.join(self.store._db.iterdump()))

    def test_multisource_display_labels_cannot_retain_details_exclusive_to_revoked_original(self):
        gone, keep = source('label gone'), source('label keep')
        mid = self.write(gone, 'shared outing violetcanary', content='shared outing',
                         item={'subject': 'violetcanary', 'slot': 'violetcanary'})
        self.write(keep, 'shared outing', content='shared outing',
                   item={'subject': 'violetcanary', 'slot': 'violetcanary', 'sourceIds': [gone, keep]})
        self.revoke(gone)
        row = self.read(mid)[0]
        self.assertEqual((row['subject'], row['slot']), ('Memory subject', None))
        self.assertNotIn('violetcanary', '\n'.join(self.store._db.iterdump()))

    def test_legacy_survivor_does_not_inherit_unattributable_aggregate_scores(self):
        gone, keep = source('legacy gone'), source('legacy keep')
        mid = self.write(gone, 'legacy independently observed event')
        self.write(keep, 'legacy independently observed event')
        self.store._db.execute('DELETE FROM memory_source_support')
        self.store._db.commit()
        self.revoke(gone)
        row = self.read(mid)[0]
        self.assertEqual((row['confidence'], row['importance']), (0, 0))
        self.assertEqual([r['sourceId'] for r in row['sourceReferences']], [keep])

    def test_revoked_affect_event_and_snapshot_replaced_by_remaining_event(self):
        old, latest = source('old emotion'), source('latest emotion')
        def tag(src, label, quote):
            return dict(label=label, evidenceText=quote, sourceId=src, valence=.7, arousal=.4, dominance=.5, intensity=.6, confidence=.8)
        mid = self.write(old, '我很开心', content='用户记录了自己的感受', item={'emotion': tag(old, 'happy', '我很开心'), 'observedAt': NOW-300})
        self.write(latest, '我很兴奋', content='用户记录了自己的感受', item={'emotion': tag(latest, 'excited', '我很兴奋'), 'observedAt': NOW-100})
        self.assertEqual(self.read(mid)[0]['emotion']['label'], 'excited')
        self.revoke(latest)
        self.assertEqual(self.read(mid)[0]['emotion']['label'], 'happy')
        history = self.store.emotion_history(self.body(memoryIds=[mid], expectedGeneration=1, includeEvidence=True))
        self.assertNotIn('兴奋', json.dumps(history, ensure_ascii=False))
        self.assertEqual(self.store._db.execute('SELECT source_id FROM memory_emotions').fetchone()[0], old)

    def test_last_source_erases_historical_and_active_content_from_fts_and_receipts(self):
        gone = source('secret marker')
        mid = self.write(gone, 'unique revoked text marker')
        self.store.forget(self.body(memoryId=mid))
        self.assertIsNotNone(self.store._db.execute('SELECT 1 FROM source_records WHERE source_id=?', (gone,)).fetchone())
        self.revoke(gone)
        for table in ('source_records', 'memory_source_support', 'sources', 'memories', 'memory_claims', 'requests', 'perspective_requests'):
            self.assertEqual(self.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0, table)
        if self.store._has_fts:
            self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'revoked'").fetchone()[0], 0)

    def test_disabled_fts_is_still_scrubbed_on_last_source_revocation(self):
        gone = source('disabled index')
        self.write(gone, 'index residue must disappear')
        self.store._has_fts = False
        self.revoke(gone)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_fts').fetchone()[0], 0)

    def test_revocation_after_local_forget_scrubs_a_previously_disabled_orphan_fts_row(self):
        gone = source('orphaned index')
        mid = self.write(gone, 'forgotten index revocation canary')
        self.store._has_fts = False
        self.store.forget(self.body(memoryId=mid))
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_fts').fetchone()[0], 1)
        self.revoke(gone)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_fts').fetchone()[0], 0)
        self.assertEqual(self.store.recall(self.body(query='revocation canary'))['items'], [])

    def test_unusable_fts_is_discarded_without_retaining_revoked_content(self):
        gone = source('broken index')
        self.write(gone, 'broken index unique revocation residue')
        denied = []
        def fail_first_index_delete(action, table, *rest):
            if action == sqlite3.SQLITE_DELETE and table == 'memory_fts' and not denied:
                denied.append(True)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.store._db.set_authorizer(fail_first_index_delete)
        try:
            result = self.revoke(gone)
        finally:
            self.store._db.set_authorizer(None)
        self.assertTrue(result['derivedDegraded'])
        self.assertFalse(self.store._db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_fts'").fetchone())
        self.assertEqual(self.store.recall(self.body(query='unique revocation residue'))['items'], [])

    def test_survivor_growth_quality_recomputed_from_weaker_source(self):
        self.store.close()
        self.store = MemoryStore(':memory:', now=lambda: NOW)
        migrate(self.store, synthetic=True)
        weak, strong = source('growth weak'), source('growth strong')
        mid = self.write(weak, '我平时喜欢简短回复', content='用户喜欢简短回复', item={'kind': 'preference', 'slot': 'reply_style', 'confidence': .3})
        self.write(strong, '我平时喜欢简短回复', content='用户喜欢简短回复', item={'kind': 'preference', 'slot': 'reply_style', 'confidence': .95})
        self.revoke(strong)
        rows = self.store._db.execute('SELECT metadata FROM growth_events e JOIN growth_refs r ON r.event_id=e.event_id WHERE r.source_id=? AND e.revoked=0', (weak,)).fetchall()
        self.assertTrue(rows)
        self.assertTrue(all(json.loads(r[0])['quality'] == .3 for r in rows))
        self.assertEqual(self.read(mid)[0]['confidence'], .3)

    def test_transaction_failure_restores_links_scores_and_derived_metadata(self):
        gone, keep = source('rollback gone'), source('rollback keep')
        mid = self.write(gone, 'transaction rollback event', item={'confidence': .9})
        self.write(keep, 'transaction rollback event', item={'confidence': .2})
        self.store._db.execute("CREATE TRIGGER abort_revoke BEFORE INSERT ON audit_events WHEN NEW.event='source_revoked' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        self.store._db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.revoke(gone)
        self.assertEqual(self.generation(), 0)
        self.assertEqual(self.read(mid)[0]['confidence'], .9)
        self.assertEqual(len(self.read(mid)[0]['sourceReferences']), 2)

    def test_restart_keeps_survivor_and_fences_shared_source_replay_in_all_views(self):
        gone, keep = source('restart gone'), source('restart keep')
        mid = self.write(gone, 'restart independent source event')
        self.write(keep, 'restart independent source event', item={'confidence': .4})
        self.revoke(gone)
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.assertEqual(self.read(mid)[0]['confidence'], .4)
        for view in VIEWS:
            result = self.store.remember(self.body(view, requestId='replay', expectedGeneration=1,
                items=[dict(subjectId=S, subject='用户', kind='event', content='revoked replay event', sourceIds=[gone])]))
            self.assertEqual(result['stored'], 0)
            self.assertEqual(result['sourceRecordsSkippedRevoked'], 1)
        again = self.store.revoke_source(self.body(subjectId=S, sourceId=gone, expectedGeneration=0))
        self.assertTrue(again['alreadyRevoked'])
        self.assertEqual(again['generation'], 1)


if __name__ == '__main__':
    unittest.main()

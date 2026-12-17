"""Owner source/perspective contract; synthetic temporary databases only."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.CognitiveSupport import eligible

A, S, SOURCE, OTHER = 'a' * 64, 'b' * 64, 'c' * 64, 'd' * 64
C, NOW = 'wechat:private:602001', 1800000000000
VIEWS = ('self', 'user', 'third-person', 'hypothetical')
SCOPE = {'accountScope': A, 'chatKey': C}


class SharedSourcePerspectiveTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'synthetic.sqlite3'
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.addCleanup(lambda: self.store.close())
        self.request = 0

    def body(self, view='self', **extra):
        return {**SCOPE, 'perspective': view, 'subjectIds': [S],
                'expectedGeneration': self.store.stats(SCOPE)['generation'], **extra}

    def write(self, view='self', content='synthetic shared mountain outing', source=SOURCE, **fields):
        self.request += 1
        result = self.store.remember(self.body(view, requestId=str(self.request),
            sourceRecords=[{'subjectId': S, 'sourceId': source, 'text': content,
                            'observedAt': NOW, 'role': 'user'}],
            items=[{'subjectId': S, 'subject': 'Synthetic', 'kind': 'event',
                    'content': content, 'sourceIds': [source], **fields}]))
        return result

    def test_shared_raw_source_has_one_record_and_independent_interpretations(self):
        ids = [self.write(view, content='synthetic interpretation ' + view)['memoryIds'][0]
               for view in VIEWS]
        self.assertEqual(len(set(ids)), 4)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources').fetchone()[0], 4)
        for view, mid in zip(VIEWS, ids):
            item = self.store.revalidate(self.body(view, memoryIds=ids))['items'][0]
            self.assertEqual(item['id'], mid)
            self.assertEqual(item['sourceReferences'][0]['sourceId'], SOURCE)
            self.assertEqual(item['content'], 'synthetic interpretation ' + view)

    def test_last_perspective_delete_preserves_raw_source_and_later_other_view(self):
        mid = self.write('user')['memoryIds'][0]
        self.store.forget(self.body('user', memoryId=mid))
        status = self.store.source_status(self.body(subjectId=S, sourceIds=[SOURCE]))
        self.assertEqual(status['revokedSourceIds'], [])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)
        self.assertEqual(self.write('user')['memoryIds'], [])
        other = self.write('self')['memoryIds'][0]
        self.assertIsNotNone(eligible(self.store, A, C, other, 'self', S))
        evidence = self.store.evidence(self.body(memoryIds=[other], includeOriginal=True))['items'][0]
        self.assertEqual(evidence['originalText'], 'synthetic shared mountain outing')

    def test_delete_does_not_invalidate_sibling_interpretations_of_same_raw_source(self):
        deleted = self.write('user', content='synthetic deleted mountain detail')['memoryIds'][0]
        sibling = self.write('user', content='synthetic retained mountain detail')['memoryIds'][0]
        other = self.write('self', content='synthetic assistant mountain detail')['memoryIds'][0]
        self.store.forget(self.body('user', memoryId=deleted))
        self.assertIsNotNone(eligible(self.store, A, C, sibling, 'user', S))
        self.assertIsNotNone(eligible(self.store, A, C, other, 'self', S))
        added = self.write('user', content='synthetic new mountain detail')['memoryIds']
        self.assertEqual(len(added), 1)
        self.assertEqual(self.store.source_status(self.body(subjectId=S, sourceIds=[SOURCE]))['revokedSourceIds'], [])

    def test_correction_changes_only_selected_perspective_and_keeps_original(self):
        ids = {view: self.write(view, content='我正在学习Rust', kind='fact', slot='study_language')['memoryIds'][0]
               for view in VIEWS}
        replacement = self.write('user', content='我正在学习Python', source=OTHER,
            kind='fact', slot='study_language', supersedes=ids['user'])['memoryIds'][0]
        self.assertEqual(self.store.revalidate(self.body('user', memoryIds=[ids['user'], replacement]))['items'][0]['id'], replacement)
        for view in ('self', 'third-person', 'hypothetical'):
            item = self.store.revalidate(self.body(view, memoryIds=[ids[view]]))['items'][0]
            self.assertEqual(item['content'], '我正在学习Rust')
            self.assertEqual(item['status'], 'current')
        self.assertEqual(self.store.source_status(self.body(subjectId=S, sourceIds=[SOURCE]))['revokedSourceIds'], [])
        self.assertEqual(self.store._db.execute('SELECT original_text FROM source_records WHERE source_id=?', (SOURCE,)).fetchone()[0], '我正在学习Rust')

    def test_source_contributions_survive_restart_without_copying_aggregate_authority(self):
        mid = self.write(confidence=.4, importance=.3, observedAt=NOW - 1000)['memoryIds'][0]
        self.write(source=OTHER, confidence=.95, importance=.9, observedAt=NOW)
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)
        support = self.store._db.execute('SELECT source_id,confidence,importance,observed_at,claim_text FROM memory_source_support WHERE memory_id=? ORDER BY source_id', (mid,)).fetchall()
        self.assertEqual([tuple(row) for row in support], [
            (SOURCE, .4, .3, NOW - 1000, 'synthetic shared mountain outing'),
            (OTHER, .95, .9, NOW, 'synthetic shared mountain outing')])

    def test_source_interpretation_snapshots_survive_restart_without_sticky_metadata(self):
        mid = self.write(subject='First display label', slot='first-only-slot', confidence=.3)['memoryIds'][0]
        self.write(source=OTHER, subject='Independent display label', confidence=.8)
        # Idempotent confirmation cannot rewrite the first source's snapshot.
        self.write(subject='changed retry display label', slot='changed retry slot')
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)
        rows = self.store._db.execute('SELECT source_id,subject,slot,content FROM memory_source_support WHERE memory_id=? ORDER BY source_id', (mid,)).fetchall()
        self.assertEqual([tuple(row) for row in rows], [
            (SOURCE, 'First display label', 'first-only-slot', 'synthetic shared mountain outing'),
            (OTHER, 'Independent display label', None, 'synthetic shared mountain outing')])

    def test_legacy_source_support_migration_does_not_fabricate_interpretations(self):
        self.write(subject='aggregate legacy display', slot='aggregate legacy slot')
        self.store._db.execute('ALTER TABLE memory_source_support DROP COLUMN subject')
        self.store._db.execute('ALTER TABLE memory_source_support DROP COLUMN slot')
        self.store._db.execute('ALTER TABLE memory_source_support DROP COLUMN content')
        self.store._db.commit()
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)
        row = self.store._db.execute('SELECT subject,slot,content FROM memory_source_support').fetchone()
        self.assertEqual(tuple(row), (None, None, None))

    def test_startup_removes_legacy_link_revocation_trigger(self):
        mid = self.write()['memoryIds'][0]
        self.store._db.execute('CREATE TRIGGER revoke_source_record_after_source_delete AFTER DELETE ON sources BEGIN DELETE FROM source_records WHERE source_id=OLD.source_id; END')
        self.store._db.commit()
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.store._db.execute('DELETE FROM sources WHERE memory_id=?', (mid,))
        self.store._db.commit()
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)
        self.assertFalse(self.store._db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='revoke_source_record_after_source_delete'").fetchone())

    def test_legacy_hash_case_repair_keeps_independent_perspective_links(self):
        ids = [self.write(view)['memoryIds'][0] for view in VIEWS]
        self.store._db.execute('UPDATE sources SET source_id=upper(source_id) WHERE memory_id=?', (ids[0],))
        self.store._db.commit()
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources WHERE source_id=?', (SOURCE,)).fetchone()[0], 4)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()

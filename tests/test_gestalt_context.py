"""Answer-context gestalt references over real components and RAM SQLite only."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import json
import unittest

from core.memory.MemoryStore import MemoryStore


A, S, C = 'a' * 64, 'b' * 64, 'wechat:private:600006'
AT = 1800000000000


class GestaltContextTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: AT,
                                 gestalt={'enabled': True})
        self.addCleanup(self.store.close)
        self.seed = self.remember('1', 'synthetic mountain walk')
        self.donor = self.remember('2',
            'synthetic mountain walk 2026-10-24 with companions', 'mountain_trip')

    def remember(self, marker, content, slot=None):
        result = self.store.remember({
            'accountScope': A, 'chatKey': C, 'requestId': marker,
            'expectedGeneration': 0,
            'sourceRecords': [{'subjectId': S, 'sourceId': marker * 64,
                'text': content, 'observedAt': AT, 'role': 'user'}],
            'items': [{'subjectId': S, 'subject': 'fixture', 'kind': 'event',
                'content': content, 'slot': slot, 'sourceIds': [marker * 64],
                'confidence': .8}]})
        return result['memoryIds'][0]

    def complete(self):
        return self.store.gestalt_complete({'accountScope': A, 'chatKey': C,
            'memoryId': self.seed, 'expectedGeneration': 0})['gestalt']

    def validate(self, item, generation=0, **kwargs):
        return self.store.gestalt.revalidate(A, C,
            [{'id': item['id'], 'basis': item['basis']}], generation,
            kwargs.pop('subject_ids', [S]), **kwargs)

    def canonical_rows(self):
        return {table: [dict(r) for r in self.store._db.execute(
            'SELECT * FROM ' + table + ' ORDER BY rowid')]
            for table in ('memories', 'sources', 'source_records',
                          'memory_time', 'memory_claims')}

    def test_context_projection_is_derived_with_seed_and_donor_provenance(self):
        before = self.canonical_rows()
        item = self.complete()
        self.assertTrue(item['derived'])
        self.assertFalse(item['evidence'])
        self.assertEqual(item['status'], 'hypothesis')
        self.assertEqual(item['subjectId'], S)
        self.assertEqual(item['seedMemoryId'], self.seed)
        fields = {c['field']: c for c in item['completions']}
        self.assertEqual(fields['time']['value'], '2026-10-24')
        self.assertEqual(fields['slot']['value'], 'mountain_trip')
        for completion in fields.values():
            self.assertEqual(completion['sourceMemoryIds'], [self.donor])
            self.assertEqual(completion['sourceIds'], ['2' * 64])
        members = {m['memoryId']: m for m in item['provenance']['dependencies']}
        self.assertEqual(set(members), {self.seed, self.donor})
        self.assertEqual(members[self.seed]['sources'],
                         [{'sourceId': '1' * 64, 'role': 'user'}])
        self.assertEqual(self.canonical_rows(), before)
        changes = self.store._db.total_changes
        self.assertEqual(self.validate(item)['items'], [item])
        self.assertEqual(self.store._db.total_changes, changes)

    def test_exact_references_do_not_cross_account_chat_subject_or_generation(self):
        item = self.complete()
        refs = [{'id': item['id'], 'basis': item['basis']}]
        self.assertEqual(self.store.gestalt.revalidate('d' * 64, C, refs, 0, [S])['items'], [])
        self.assertEqual(self.store.gestalt.revalidate(A, 'wechat:private:600007', refs, 0, [S])['items'], [])
        self.assertEqual(self.validate(item, subject_ids=['d' * 64])['items'], [])
        self.assertTrue(self.validate(item, generation=1)['stale'])
        self.assertEqual(self.validate(item, generation=1)['items'], [])
        altered = dict(item, basis='0' * 64)
        self.assertEqual(self.validate(altered)['items'], [])

    def test_same_generation_source_authorship_change_retires_old_reference(self):
        item = self.complete()
        self.store._db.execute("UPDATE source_records SET role='assistant' WHERE source_id=?", ('2' * 64,))
        self.store._db.commit()
        self.assertEqual(self.store._generation(A, C), 0)
        self.assertEqual(self.validate(item)['items'], [])
        current = self.complete()
        self.assertEqual(current['id'], item['id'])
        self.assertNotEqual(current['basis'], item['basis'])
        self.assertTrue(current['derived'])
        donor = next(m for m in current['provenance']['dependencies']
                     if m['memoryId'] == self.donor)
        self.assertEqual(donor['sources'][0]['role'], 'assistant')

    def test_original_and_time_metadata_changes_retire_reference_without_raw_provenance(self):
        for column, value in (('original_text', 'synthetic original correction canary'),
                              ('time_unknown', 1)):
            with self.subTest(column=column):
                item = self.complete()
                self.store._db.execute('UPDATE source_records SET ' + column + '=? WHERE source_id=?',
                    (value, '2' * 64))
                self.store._db.commit()
                self.assertEqual(self.validate(item)['items'], [])
                current = self.complete()
                self.assertNotEqual(current['basis'], item['basis'])
                self.assertNotIn('synthetic original correction canary',
                                 json.dumps(current['provenance']))
                self.assertNotIn('time_unknown', json.dumps(current['provenance']))
                self.assertEqual(self.validate(current)['items'], [dict(current, reused=False)])

    def test_same_generation_correction_does_not_refresh_old_reference(self):
        item = self.complete()
        self.store._db.execute("INSERT OR REPLACE INTO memory_claims(memory_id,predicate,value,claim_state) VALUES(?,?,?,'superseded')",
            (self.donor, 'event', 'mountain_trip'))
        self.store._db.commit()
        changes = self.store._db.total_changes
        self.assertEqual(self.validate(item)['items'], [])
        self.assertEqual(self.store._db.total_changes, changes)
        self.assertEqual(self.store.gestalt.list(A, C, S), [])

    def test_source_excerpt_and_corpus_changes_invalidate_old_basis(self):
        item = self.complete()
        self.store._db.execute('UPDATE source_records SET text=? WHERE source_id=?',
            ('a corrected source excerpt', '2' * 64))
        self.store._db.commit()
        self.assertEqual(self.validate(item)['items'], [])
        current = self.complete()
        self.remember('3', 'independent event about painting')
        self.assertEqual(self.validate(current)['items'], [])

    def test_revoked_donor_leaves_seed_fact_and_removes_repair(self):
        item = self.complete()
        revoked = self.store.revoke_source({'accountScope': A, 'chatKey': C,
            'subjectId': S, 'sourceId': '2' * 64, 'expectedGeneration': 0})
        self.assertTrue(revoked['sourceRevoked'])
        self.assertEqual(self.validate(item, revoked['generation'])['items'], [])
        self.assertEqual(self.store._db.execute('SELECT active FROM memories WHERE id=?',
            (self.seed,)).fetchone()[0], 1)
        self.assertEqual(self.store.gestalt.list(A, C, S), [])

    def test_forgotten_seed_cannot_be_recreated_by_reference_validation(self):
        item = self.complete()
        forgotten = self.store.forget({'accountScope': A, 'chatKey': C,
            'memoryId': self.seed})
        self.assertEqual(self.validate(item, forgotten['generation'])['items'], [])
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_gestalts').fetchone()[0], 0)

    def test_malformed_or_non_carried_auxiliary_fields_never_enter_context(self):
        item = self.complete()
        completion = dict(item['completions'][0], field='content', value='invented assertion')
        self.store._db.execute('UPDATE memory_gestalts SET completions=? WHERE id=?',
            (json.dumps([completion]), item['id']))
        self.store._db.commit()
        self.assertEqual(self.validate(item)['items'], [])
        self.assertEqual(self.store.gestalt.list(A, C, S), [])
        for refs in ([{'id': item['id']}], [{'id': item['id'], 'basis': False}],
                     [{'id': item['id'], 'basis': '0' * 63}]):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.store.gestalt.revalidate(A, C, refs, 0, [S])


if __name__ == '__main__':
    unittest.main()

"""Offline source-chain erasure through real derived records and temporary DBs."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.memory.MemoryOrganization import MemoryMaintenance, invalidate_derived
from core.memory.MemoryStore import MemoryStore
from core.memory.ReflectionMemory import ReflectionMemory


A, S, CHAT = 'a' * 64, 'b' * 64, 'wechat:private:630001'
SEED, RAW, OTHER = '1' * 64, '2' * 64, '3' * 64
NOW = 1800000000000
VIEWS = ('self', 'user', 'third-person', 'hypothetical')
SEED_TEXT = 'synthetic mountain walk'
RAW_TEXT = 'synthetic mountain walk 2026-10-24 with companions'
GUIDANCE = 'Check the revoked mountain itinerary before discussing companions.'


class LocalVectors:
    name, dimension, np = 'synthetic-fixed-vectors', 3, None

    def encode(self, texts):
        return [[1., 0., 0.] for _ in texts]


class SharedSourceDerivedTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket', side_effect=AssertionError('offline test attempted a socket'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'synthetic.sqlite3'
        self.request_serial = 0
        self.store = MemoryStore(self.path, now=lambda: NOW, embedder=LocalVectors(),
                                 gestalt={'enabled': True})
        self.addCleanup(lambda: self.store.close())

    def body(self, view='self', **extra):
        return {'accountScope': A, 'chatKey': CHAT, 'perspective': view,
                'expectedGeneration': self.store.stats({'accountScope': A, 'chatKey': CHAT})['generation'],
                **extra}

    def seed(self, view='self', *, sources=None):
        sources = sources or [RAW]
        seed = self.remember(view, SEED_TEXT, [SEED])
        donor = self.remember(view, RAW_TEXT, sources, slot='mountain_trip')
        gestalt = self.store.gestalt_complete(self.body(view, memoryId=seed))['gestalt']
        self.assertEqual({x['field'] for x in gestalt['completions']}, {'time', 'slot'})
        api = ReflectionMemory(self.store)
        reflection = api.generate(self.body(view, subjectId=S, memoryIds=[donor]))['reflection']
        api.admit(self.body(view, reflectionId=reflection['id']))
        corrected = api.correct(self.body(view, reflectionId=reflection['id'], content=GUIDANCE))['reflection']
        api.admit(self.body(view, reflectionId=corrected['id']))
        return seed, donor, gestalt, corrected

    def remember(self, view, content, sources, *, slot=None, supersedes=None):
        item = {'subjectId': S, 'subject': 'synthetic person', 'kind': 'event',
                'content': content, 'sourceIds': sources, 'confidence': .9, 'importance': .8}
        if slot:
            item['slot'] = slot
        if supersedes:
            item['supersedes'] = supersedes
        self.request_serial += 1
        result = self.store.remember(self.body(view, requestId='derived-fixture-' + str(self.request_serial),
            items=[item], sourceRecords=[{'subjectId': S, 'sourceId': source, 'text':
                SEED_TEXT if source == SEED else content, 'observedAt': NOW, 'role': 'user'}
                for source in sources]))
        self.assertTrue(result['ok'], result)
        return result['memoryIds'][0]

    def check_reflection(self, reflection, view='self'):
        return ReflectionMemory(self.store).revalidate(self.body(view, subjectIds=[S],
            reflectionIds=[reflection['id']]))['items']

    def check_gestalt(self, gestalt):
        return self.store.gestalt.revalidate(A, CHAT,
            [{'id': gestalt['id'], 'basis': gestalt['basis']}],
            self.body()['expectedGeneration'], [S])['items']

    def assert_derived_erased(self, gestalts, reflections):
        for view, gestalt in gestalts.items():
            self.assertEqual(self.check_gestalt(gestalt), [])
            self.assertEqual(self.store.gestalt.list(A, CHAT, S, perspective=view), [])
        for view, reflection in reflections.items():
            self.assertEqual(self.check_reflection(reflection, view), [])
        for table in ('memory_gestalts', 'memory_gestalt_sources', 'memory_clusters',
                      'memory_cluster_members', 'memory_reviews'):
            self.assertEqual(self.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0, table)
        self.assertEqual({tuple(r) for r in self.store._db.execute(
            'SELECT status,content FROM memory_reflections')}, {('revoked', '')})
        for table in ('memory_gestalts', 'memory_clusters', 'memory_reviews', 'memory_reflections'):
            persisted = json.dumps([dict(r) for r in self.store._db.execute('SELECT * FROM ' + table)])
            self.assertNotIn(RAW_TEXT, persisted, table)
            self.assertNotIn(GUIDANCE, persisted, table)

    def test_raw_revocation_erases_all_view_derivatives_summaries_and_reflection_guidance_after_restart(self):
        records = {view: self.seed(view) for view in VIEWS}
        for view, record in records.items():
            ReflectionMemory(self.store).generate(self.body(view, subjectId=S, memoryIds=[record[1]]))
        maintenance = MemoryMaintenance(self.store)
        clustered = maintenance.cluster(self.body(subjectIds=[S]))
        self.assertTrue(clustered['clusters'])
        # Review proposals retain literal evidence; they are also source-derived.
        db = self.store._db
        donor = records['self'][1]
        db.execute('INSERT INTO memory_reviews VALUES(?,?,?,?,?,?,?,?,?)',
                   ('synthetic-review', A, CHAT, S, json.dumps([donor]),
                    json.dumps({'evidence': RAW_TEXT}), NOW, self.body()['expectedGeneration'], 'pending'))
        db.commit()
        revoked = self.store.revoke_source(self.body(subjectId=S, sourceId=RAW))
        self.assertTrue(revoked['sourceRevoked'])
        self.assertEqual(revoked['forgotten'], 4)
        self.assert_derived_erased({v: r[2] for v, r in records.items()},
                                   {v: r[3] for v, r in records.items()})
        self.store.close()
        self.store = MemoryStore(self.path, now=lambda: NOW, gestalt={'enabled': True})
        self.assert_derived_erased({v: r[2] for v, r in records.items()},
                                   {v: r[3] for v, r in records.items()})

    def test_multisource_survivor_loses_old_derivatives_before_new_reflection_uses_remaining_source(self):
        seed, donor, gestalt, reflection = self.seed(sources=[RAW, OTHER])
        result = self.store.revoke_source(self.body(subjectId=S, sourceId=RAW))
        self.assertEqual(result['forgotten'], 0)
        checked = self.store.revalidate(self.body(subjectIds=[S], memoryIds=[donor]))
        self.assertEqual([r['id'] for r in checked['items']], [donor])
        self.assertEqual([r[0] for r in self.store._db.execute(
            'SELECT source_id FROM sources WHERE memory_id=?', (donor,))], [OTHER])
        evidence = self.store.evidence(self.body(subjectIds=[S], memoryIds=[donor]))
        self.assertEqual([r['sourceId'] for r in evidence['items']], [OTHER])
        self.assert_derived_erased({'self': gestalt}, {'self': reflection})
        api = ReflectionMemory(self.store)
        replacement = api.generate(self.body(subjectId=S, memoryIds=[donor]))['reflection']
        self.assertEqual(replacement['provenance']['sourceIds'], [OTHER])
        api.admit(self.body(reflectionId=replacement['id']))
        self.assertEqual([r['id'] for r in self.check_reflection(replacement)], [replacement['id']])

    def test_local_correction_or_deletion_keeps_sibling_gestalts_and_reflections_current(self):
        own = self.seed('user')
        sibling = self.seed('self')
        self.remember('user', 'synthetic corrected mountain walk', ['4' * 64],
                      slot='mountain_trip', supersedes=own[1])
        self.assertEqual(self.check_gestalt(own[2]), [])
        self.assertEqual(self.check_reflection(own[3], 'user'), [])
        self.assertEqual([r['id'] for r in self.check_gestalt(sibling[2])], [sibling[2]['id']])
        self.assertEqual([r['id'] for r in self.check_reflection(sibling[3])], [sibling[3]['id']])
        deleted = self.store.forget(self.body('user', memoryId=own[0]))
        self.assertEqual(deleted['forgotten'], 1)
        surviving = self.check_gestalt(sibling[2])
        self.assertEqual([r['id'] for r in surviving], [sibling[2]['id']])
        self.assertEqual(surviving[0]['generation'], deleted['generation'])
        self.assertEqual([r['id'] for r in self.check_reflection(sibling[3])], [sibling[3]['id']])
        completed = self.store.gestalt_complete(self.body(memoryId=sibling[0]))['gestalt']
        self.assertEqual(completed['id'], sibling[2]['id'])
        self.assertEqual(completed['generation'], deleted['generation'])

    def test_broken_gestalt_dependency_table_cannot_block_reflection_erasure(self):
        seed, donor, gestalt, reflection = self.seed()
        db = self.store._db
        db.execute('DROP TABLE memory_gestalt_sources')
        db.commit()
        result = self.store.revoke_source(self.body(subjectId=S, sourceId=RAW))
        self.assertTrue(result['sourceRevoked'])
        self.assertTrue(result['derivedDegraded'])
        self.assertEqual(self.check_reflection(reflection), [])
        self.assertEqual(db.execute('SELECT count(*) FROM memory_gestalts').fetchone()[0], 0)
        self.assertEqual({tuple(r) for r in db.execute('SELECT status,content FROM memory_reflections')},
                         {('revoked', '')})

    def test_broken_dependency_indexes_keep_local_forget_fallback_within_affected_view(self):
        own = self.seed('user')
        sibling = self.seed('self')
        db = self.store._db
        db.execute('DROP TABLE memory_gestalt_sources')
        db.execute('DROP TABLE memory_reflection_refs')
        db.commit()
        result = self.store.forget(self.body('user', memoryId=own[1]))
        self.assertEqual(result['memoryIds'], [own[1]])
        self.assertEqual(self.check_gestalt(own[2]), [])
        self.assertEqual(self.check_reflection(own[3], 'user'), [])
        self.assertEqual([r['id'] for r in self.check_gestalt(sibling[2])], [sibling[2]['id']])
        self.assertEqual([r['id'] for r in self.check_reflection(sibling[3])], [sibling[3]['id']])
        self.assertEqual({r[0] for r in db.execute('SELECT perspective FROM memory_gestalts')}, {'self'})
        self.assertEqual(tuple(db.execute('SELECT status,content FROM memory_reflections WHERE id=?',
                                         (sibling[3]['id'],)).fetchone()), ('admitted', GUIDANCE))
        self.assertEqual(self.store.source_status(self.body(subjectId=S, sourceIds=[RAW]))['revokedSourceIds'], [])

    def test_broken_dependency_index_without_canonical_view_fails_without_erasing_siblings(self):
        _, _, _, reflection = self.seed()
        db = self.store._db
        db.execute('DROP TABLE memory_reflection_refs')
        db.commit()
        with self.assertRaises(sqlite3.DatabaseError):
            invalidate_derived(db, A, CHAT, ['unknown-memory'])
        self.assertEqual(tuple(db.execute('SELECT status,content FROM memory_reflections WHERE id=?',
                                         (reflection['id'],)).fetchone()), ('admitted', GUIDANCE))
        db.rollback()

    def test_broken_reflection_dependency_index_erases_guidance_and_composes_with_rollback(self):
        seed, donor, gestalt, reflection = self.seed()
        db = self.store._db
        db.execute('DROP TABLE memory_reflection_refs')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        result = invalidate_derived(db, A, CHAT, [donor])
        self.assertTrue(result['degraded'])
        self.assertEqual({tuple(r) for r in db.execute('SELECT status,content FROM memory_reflections')},
                         {('revoked', '')})
        db.rollback()
        self.assertEqual(db.execute('SELECT content FROM memory_reflections WHERE id=?',
                                    (reflection['id'],)).fetchone()[0], GUIDANCE)
        result = self.store.revoke_source(self.body(subjectId=S, sourceId=RAW))
        self.assertTrue(result['sourceRevoked'])
        self.assertEqual({tuple(r) for r in db.execute('SELECT status,content FROM memory_reflections')},
                         {('revoked', '')})

    def test_remaining_legacy_reference_cannot_retain_copied_quote_from_revoked_source(self):
        # Legacy links may lack an excerpt; that must not preserve the removed
        # source's quote copied onto each contribution by a multi-source write.
        written = self.store.remember(self.body(requestId='legacy-quote-residue',
            sourceRecords=[{'subjectId': S, 'sourceId': RAW, 'text': RAW_TEXT,
                            'role': 'user', 'observedAt': NOW}],
            items=[{'subjectId': S, 'subject': 'synthetic person', 'kind': 'event',
                    'content': SEED_TEXT, 'sourceIds': [RAW, OTHER],
                    'claimText': RAW_TEXT, 'confidence': .9}]))
        mid = written['memoryIds'][0]
        self.assertEqual(self.store._db.execute(
            'SELECT claim_text FROM memory_source_support WHERE memory_id=? AND source_id=?',
            (mid, OTHER)).fetchone()[0], RAW_TEXT)
        self.store.revoke_source(self.body(subjectId=S, sourceId=RAW))
        persisted = json.dumps([dict(r) for r in self.store._db.execute(
            'SELECT * FROM memory_source_support WHERE memory_id=?', (mid,))])
        self.assertNotIn(RAW_TEXT, persisted)

    def test_unerasable_derived_scope_aborts_revocation_without_canonical_tombstone(self):
        seed, donor, gestalt, reflection = self.seed()
        db = self.store._db
        MemoryMaintenance(self.store).cluster(self.body(subjectIds=[S]))
        db.execute('INSERT INTO memory_reviews VALUES(?,?,?,?,?,?,?,?,?)',
                   ('synthetic-review', A, CHAT, S, json.dumps([donor]),
                    json.dumps({'evidence': RAW_TEXT}), NOW, self.body()['expectedGeneration'], 'pending'))
        db.commit()
        for table in ('memory_gestalts', 'memory_reflections', 'memory_clusters', 'memory_reviews'):
            with self.subTest(table=table):
                # Retain the derivative's data but make its scope unusable by
                # both dependency erasure and the conservative scoped fallback.
                db.execute('ALTER TABLE ' + table + ' RENAME COLUMN account TO unusable_scope')
                db.commit()
                before = '\n'.join(db.iterdump())
                try:
                    with self.assertRaises(sqlite3.DatabaseError):
                        self.store.revoke_source(self.body(subjectId=S, sourceId=RAW))
                    self.assertEqual('\n'.join(db.iterdump()), before)
                    self.assertEqual(self.body()['expectedGeneration'], 1)
                    self.assertEqual(db.execute('SELECT count(*) FROM source_record_tombstones').fetchone()[0], 0)
                    self.assertIsNotNone(db.execute('SELECT 1 FROM source_records WHERE source_id=?', (RAW,)).fetchone())
                    self.assertIsNotNone(db.execute('SELECT 1 FROM memories WHERE id=?', (donor,)).fetchone())
                finally:
                    db.execute('ALTER TABLE ' + table + ' RENAME COLUMN unusable_scope TO account')
                    db.commit()


if __name__ == '__main__':
    unittest.main()

"""Offline source identity regressions through tracing, journal and store."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.memory.MemoryStore import MemoryStore
from core.memory.SourceRevocation import revoke_source, source_status
from core.memory.SourceTracing import normalize_source_id
from core.memory.WriteJournal import WriteJournal


ACCOUNT = 'a' * 64
SUBJECT = 'b' * 64
SOURCE = 'cdef' * 16
NOW = 1_800_000_000_000
TEXT = '我喜欢咖啡，请记住这个偏好。'


class SourceIdRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: NOW)
        self.addCleanup(self.store.close)
        self.scope = dict(accountScope=ACCOUNT, chatKey='wechat:private:9223372036854775807')

    def item(self, source=SOURCE, **extra):
        return dict(subjectId=SUBJECT, subject='Synthetic user', kind='preference',
                    content='用户喜欢咖啡', sourceIds=[source], claimText='我喜欢咖啡', **extra)

    def record(self, source=SOURCE, **extra):
        return dict(subjectId=SUBJECT, sourceId=source, text=TEXT, observedAt=NOW,
                    role='user', **extra)

    def remember(self, request, *, source=SOURCE, record_source=SOURCE, generation=0,
                 records=None, **item_extra):
        return self.store.remember(dict(self.scope, requestId=request,
            expectedGeneration=generation, items=[self.item(source, **item_extra)],
            sourceRecords=records if records is not None else [self.record(record_source)]))

    def evidence(self, mid, generation=0):
        return self.store.evidence(dict(self.scope, subjectIds=[SUBJECT], memoryIds=[mid],
            expectedGeneration=generation, includeOriginal=True))['items']

    def enqueue_body(self, request='journal', source=SOURCE, **extra):
        return dict(self.scope, requestId=request, expectedGeneration=0,
            subjectIds=[SUBJECT], sourceIds=[source], text=TEXT,
            observations=[dict(subjectId=SUBJECT, subject='Synthetic user', sourceId=source,
                               text=TEXT, sourceText=TEXT, role='user', at=NOW)], **extra)

    def test_mixed_case_links_evidence_and_source_retry_share_one_identity(self):
        first = self.remember('upper', source=SOURCE.upper())
        self.assertEqual(first['sourceRecordsStored'], 1)
        mid = first['memoryIds'][0]
        rows = self.evidence(mid)
        self.assertEqual([(r['sourceId'], r['text'], r['originalText']) for r in rows],
                         [(SOURCE, TEXT, TEXT)])
        replay = self.remember('lower', record_source=SOURCE.upper())
        self.assertEqual(replay['memoryIds'], [mid])
        self.assertEqual(replay['stored'], 0)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources').fetchone()[0], 1)
        recalled = self.store.recall(dict(self.scope, query='咖啡'))['items'][0]
        self.assertTrue(recalled['sourceReferences'][0]['hasOriginal'])
        self.assertEqual(recalled['sourceReferences'][0]['sourceId'], SOURCE)

    def test_case_variants_deduplicate_without_replacing_first_excerpt(self):
        records = [self.record(SOURCE.upper()), self.record(SOURCE, originalLength=500)]
        result = self.remember('duplicates', records=records)
        self.assertEqual(result['sourceRecordsStored'], 1)
        row = self.store._db.execute('SELECT source_id,text,source_length FROM source_records').fetchone()
        self.assertEqual(tuple(row), (SOURCE, TEXT, None))
        self.assertEqual(self.evidence(result['memoryIds'][0])[0]['originalText'], TEXT)

    def test_case_change_cannot_relabel_persisted_assistant_as_user(self):
        seed = dict(self.scope, requestId='assistant', expectedGeneration=0,
                    items=[dict(self.item(SOURCE.upper()), kind='event')],
                    sourceRecords=[dict(self.record(), role='assistant')])
        self.assertEqual(self.store.remember(seed)['stored'], 1)
        attempt = self.remember('relabel', source=SOURCE.upper(), record_source=SOURCE.upper())
        self.assertEqual(attempt['stored'], 0)
        self.assertEqual(attempt['rejected'][0]['reason'],
                         'assistant-only source support for fact/preference')

    def test_journal_digest_claim_and_commit_use_canonical_source_ids(self):
        journal = WriteJournal(self.store)
        job = journal.enqueue(self.enqueue_body(source=SOURCE.upper()))
        duplicate = journal.enqueue(self.enqueue_body())
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(duplicate['jobId'], job['jobId'])
        claim = journal.claim(dict(self.scope, workerId='offline'))['items'][0]
        self.assertEqual(claim['task']['sourceIds'], [SOURCE])
        self.assertEqual(claim['task']['observations'][0]['sourceId'], SOURCE)
        result = self.store.remember(dict(self.scope, requestId='journal', expectedGeneration=0,
            writeJobId=job['jobId'], writeLeaseToken=claim['leaseToken'],
            items=[self.item(SOURCE.upper())], sourceRecords=[self.record(SOURCE.upper())]))
        self.assertEqual(result['stored'], 1)
        self.assertEqual(self.evidence(result['memoryIds'][0])[0]['sourceId'], SOURCE)
        self.assertEqual(journal.status(dict(self.scope, requestId='journal'))['status'], 'stored')

    def test_revocation_blocks_every_case_in_store_and_journal(self):
        first = self.remember('seed', source=SOURCE.upper())
        revoked = revoke_source(self.store, dict(self.scope, subjectId=SUBJECT,
            sourceId=SOURCE.upper(), expectedGeneration=0))
        self.assertEqual(revoked['memoryIds'], first['memoryIds'])
        generation = revoked['generation']
        status = source_status(self.store, dict(self.scope, subjectId=SUBJECT,
                                               sourceIds=[SOURCE.upper(), SOURCE]))
        self.assertEqual(status['revokedSourceIds'], [SOURCE])
        replay = self.remember('replay', source=SOURCE.upper(), generation=generation)
        self.assertEqual(replay['stored'], 0)
        self.assertEqual(replay['sourceRecordsSkippedRevoked'], 1)
        journal = WriteJournal(self.store)
        body = self.enqueue_body(source=SOURCE.upper())
        body['expectedGeneration'] = generation
        self.assertEqual(journal.enqueue(body)['status'], 'cancelled')
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0], 0)

    def test_decimal_legacy_ids_remain_exact_strings_in_sqlite(self):
        values = ['9007199254740992', '9007199254740993', '9223372036854775806',
                  '9223372036854775807', '9223372036854775808']
        for i, value in enumerate(values):
            self.remember('decimal-' + value, source=value, records=[], slot='legacy-' + str(i))
        rows = self.store._db.execute('SELECT source_id,typeof(source_id),chat,typeof(chat) FROM sources').fetchall()
        self.assertEqual({row[0] for row in rows}, set(values))
        self.assertTrue(all(row[1:] == ('text', self.scope['chatKey'], 'text') for row in map(tuple, rows)))

    def test_opaque_legacy_references_remain_case_sensitive(self):
        first = self.remember('opaque-upper', source='Legacy-Reference', records=[])
        second = self.remember('opaque-lower', source='legacy-reference', records=[])
        self.assertEqual(first['memoryIds'], second['memoryIds'])
        self.assertEqual({r[0] for r in self.store._db.execute('SELECT source_id FROM sources')},
                         {'Legacy-Reference', 'legacy-reference'})

    def test_invalid_raw_types_never_become_identifiers(self):
        for value in (9007199254740993, 9223372036854775807, True, None, [SOURCE], {'id': SOURCE}):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_source_id(value, allow_legacy=True)
                with self.assertRaises(ValueError):
                    self.remember('invalid', source=value, records=[])
                with self.assertRaises(ValueError):
                    WriteJournal(self.store).enqueue(self.enqueue_body(source=value))

    def test_historical_uppercase_links_reopen_with_evidence_and_no_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'legacy.sqlite3'
            self.store.close()
            self.store = MemoryStore(path, now=lambda: NOW)
            self.addCleanup(self.store.close)
            mid = self.remember('old-upper')['memoryIds'][0]
            # Reproduce the previous Store representation without touching any
            # real DB: uppercase source link, lowercase immutable excerpt.
            self.store._db.execute('UPDATE sources SET source_id=?', (SOURCE.upper(),))
            self.store._db.commit()
            self.store.close()
            self.store = MemoryStore(path, now=lambda: NOW)
            self.addCleanup(self.store.close)
            self.assertEqual(self.evidence(mid)[0]['sourceId'], SOURCE)
            replay = self.remember('new-lower')
            self.assertEqual(replay['memoryIds'], [mid])
            self.assertEqual(self.store._db.execute('SELECT count(*) FROM sources').fetchone()[0], 1)
            self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_record_tombstones').fetchone()[0], 0)
            self.store.close()

    def test_historical_case_collisions_are_rejected_without_deleting_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ambiguous.sqlite3'
            self.store.close()
            self.store = MemoryStore(path, now=lambda: NOW)
            self.addCleanup(self.store.close)
            self.remember('old-collision')
            self.store._db.execute('INSERT INTO sources SELECT account,chat,?,subject_id,kind,norm_content,memory_id FROM sources',
                                   (SOURCE.upper(),))
            self.store._db.commit()
            self.store.close()
            with self.assertRaisesRegex(ValueError, 'ambiguous sourceId'):
                MemoryStore(path, now=lambda: NOW)
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual({r[0] for r in db.execute('SELECT source_id FROM sources')},
                                 {SOURCE, SOURCE.upper()})
                self.assertEqual(db.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM source_record_tombstones').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()

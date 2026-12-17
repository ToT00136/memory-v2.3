"""Offline item 7 chain and fault regression; SQLite is always :memory:."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal
from core.memory.MemoryGestalt import MemoryGestalt

A, S, C, SRC = 'a'*64, 'b'*64, 'wechat:private:123', 'c'*64
TEXT = '我现在在学 Rust。'
AT = 1793620800000

class StubEmbedder:
    name, dimension = 'item7-offline-stub', 2
    def encode(self, texts):
        return [[1., 0.] for _ in texts]

class Scenario:
    def __init__(self):
        self.store = MemoryStore(':memory:', embedder=StubEmbedder(), now=lambda: AT)
        self.journal = WriteJournal(self.store)
    def body(self, **kw):
        return dict(accountScope=A, chatKey=C, subjectIds=[S], **kw)
    def seed(self):
        s = self.store
        result = s.remember(self.body(requestId='seed', expectedGeneration=0,
            items=[dict(subjectId=S, subject='Synthetic user', kind='preference', slot='study_language', content=TEXT, sourceIds=[SRC])],
            sourceRecords=[dict(subjectId=S, sourceId=SRC, text=TEXT, observedAt=AT)]))
        # A separate subject is a preservation control, not a target artifact.
        s.remember(self.body(requestId='control', expectedGeneration=0, items=[dict(subjectId='d'*64, subject='Control', kind='fact', content='独立的保留记录', sourceIds=['e'*64])]))
        self.job = self.journal.enqueue(self.body(requestId='queued', expectedGeneration=0, sourceIds=[SRC], observations=[dict(subjectId=S, subject='Synthetic user', sourceId=SRC, text=TEXT, sourceText=TEXT, at=AT)]))
        return result
    def inspect(self):
        # A logical export of every SQLite table, including derived and FTS tables.
        # This is a test inspection surface, not a claimed product export API.
        db = self.store._db
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        rows = {t: [dict(r) for r in db.execute('SELECT * FROM "'+t.replace('"','""')+'"')] for t in tables}
        return dict(rows=rows, logicalExport='\n'.join(db.iterdump()), vectorCache=repr(self.store._vector_cache), ftsAvailable=self.store._has_fts, foreignKeys=[list(r) for r in db.execute('PRAGMA foreign_key_check')])
    def call(self, route, body):
        methods = {'/remember':'remember', '/recall':'recall', '/revalidate':'revalidate', '/context-state':'context_state', '/v1/working-set':'working_set', '/working-set':'working_set', '/v1/revoke-source':'revoke_source', '/v1/source-status':'source_status', '/forget':'forget'}
        return getattr(self.store, methods[route])(body)

class ErasureChainTests(unittest.TestCase):
    def setUp(self):
        self.f = Scenario()
        self.addCleanup(self.f.store.close)
    def test_fts_chain_when_native_trigram_is_available(self):
        if not self.f.store._has_fts:
            self.skipTest('SQLite FTS5 trigram unavailable; no substitute index is used')
        self.f.seed()
        db = self.f.store._db
        self.assertEqual(db.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'Rust'").fetchone()[0], 1)
        forgotten = self.f.store.forget(self.f.body(subjectId=S))
        self.f.store.revoke_source(self.f.body(subjectId=S, sourceId=SRC, expectedGeneration=forgotten['generation']))
        self.assertEqual(db.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'Rust'").fetchone()[0], 0)
        self.assertNotIn(TEXT, self.f.inspect()['logicalExport'])
    def test_subject_forget_then_source_revoke_erases_logical_artifacts(self):
        f, s = self.f, self.f.store
        written = f.seed()
        self.assertIn(TEXT, f.inspect()['logicalExport'])
        self.assertTrue(s.recall(f.body(query=TEXT))['items'])
        self.assertTrue(s._vector_cache)
        self.assertIsNotNone(s._db.execute('SELECT vector_blob FROM memories WHERE id=?', written['memoryIds']).fetchone()[0])
        self.assertIn(TEXT, s._db.execute('SELECT payload FROM memory_write_jobs').fetchone()[0])
        lease = f.journal.claim(f.body(workerId='synthetic', leaseMs=30000))
        self.assertTrue(lease)
        forgotten = s.forget(f.body(subjectId=S))
        self.assertEqual(forgotten['forgotten'], 1)
        revoked = s.revoke_source(f.body(subjectId=S, sourceId=SRC, expectedGeneration=forgotten['generation']))
        self.assertTrue(revoked['sourceRevoked'])
        self.assertEqual(s._vector_cache, {})
        snapshot = f.inspect()
        self.assertNotIn(TEXT, snapshot['logicalExport'])
        self.assertEqual(snapshot['foreignKeys'], [])
        self.assertEqual(s._db.execute('SELECT payload FROM memory_write_jobs').fetchone()[0], None)
        self.assertEqual(s.recall(f.body(query=TEXT))['items'], [])
        self.assertEqual(s.revalidate(f.body(memoryIds=written['memoryIds'], expectedGeneration=revoked['generation']))['items'], [])
        self.assertEqual(s.stats(f.body())['total'], 1)
        replay = s.remember(f.body(requestId='replay', expectedGeneration=revoked['generation'], items=[dict(subjectId=S, subject='Synthetic user', kind='fact', content=TEXT, sourceIds=[SRC])]))
        self.assertEqual(replay['stored'], 0)
        self.assertNotIn(TEXT, f.inspect()['logicalExport'])

    def test_corrupt_review_does_not_roll_back_donor_cache_erasure(self):
        for action in ('forget', 'revoke_source'):
            with self.subTest(action=action):
                f = Scenario()
                self.addCleanup(f.store.close)
                s = f.store
                ids = []
                for n, slot in enumerate((None, 'deleted-slot-canary')):
                    result = s.remember(f.body(requestId=str(n), expectedGeneration=0, items=[dict(subjectId=S, subject='Synthetic user', kind='event', content='我去爬山了' + ('，路线很长' if n else ''), slot=slot, sourceIds=[str(n+1)*64])], sourceRecords=[dict(subjectId=S, sourceId=str(n+1)*64, text='我去爬山了', observedAt=AT)]))
                    ids.append(result['memoryIds'][0])
                gestalt = MemoryGestalt(s, {'enabled':True}).complete(A,C,ids[0])
                self.assertIn('deleted-slot-canary', json.dumps(gestalt))
                # Fault injection: an unrelated damaged optional review makes
                # invalidate_derived roll back its earlier cognitive deletion.
                s._db.execute('INSERT INTO memory_reviews VALUES(?,?,?,?,?,?,?,?,?)', ('bad',A,C,S,'{broken','{}',AT,0,'pending'))
                s._db.commit()
                body = f.body(memoryId=ids[1]) if action == 'forget' else f.body(subjectId=S, sourceId='2'*64, expectedGeneration=0)
                self.assertTrue(getattr(s, action)(body)['ok'])
                self.assertIsNotNone(s._db.execute('SELECT id FROM memories WHERE id=?',(ids[0],)).fetchone())
                self.assertNotIn('deleted-slot-canary', f.inspect()['logicalExport'])

if __name__ == '__main__':
    if '--fixture' in sys.argv:
        f = Scenario()
        try:
            for line in sys.stdin:
                command = json.loads(line)
                op = command['op']
                if op == 'seed': result = f.seed()
                elif op == 'inspect': result = f.inspect()
                else: result = f.call(command['route'], command['body'])
                print(json.dumps(result, ensure_ascii=False, default=lambda x: {'blobHex':x.hex()}), flush=True)
        finally: f.store.close()
    else: unittest.main()

"""Tester round-3 adversarial checks. Synthetic temp/in-memory stores only."""

from core.utf8_io import popen_utf8
import json, os, signal, sqlite3, subprocess, sys, tempfile, time, unittest
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'tests'))
from core.memory.MemoryStore import MemoryStore

A, S = 'a' * 64, 'b' * 64
NOW = 1_800_000_000_000
VIEWS = ('self', 'user', 'third-person', 'hypothetical')

def rec(src, text, role='user', at=NOW, **kw):
    return {'subjectId': S, 'sourceId': src, 'text': text, 'role': role, 'observedAt': at, **kw}

def item(src, content, kind='event', **kw):
    return {'subjectId': S, 'subject': 'fx', 'kind': kind, 'content': content, 'sourceIds': [src], **kw}


class A_Perspectives(unittest.TestCase):
    def setUp(self):
        self.st = MemoryStore(':memory:', now=lambda: NOW); self.addCleanup(self.st.close)
        self.sc = {'accountScope': A, 'chatKey': 'wechat:private:1'}
    def put(self, v, req='r', src='c'*64, content='我喜欢爬山', gen=0):
        return self.st.remember({**self.sc, 'perspective': v, 'requestId': req, 'expectedGeneration': gen,
            'sourceRecords': [rec(src, content)], 'items': [item(src, content, kind='preference', slot='hobby')]})['memoryIds']
    def ids_visible(self, v, gen):
        return [x['id'] for x in self.st.recall({**self.sc, 'perspective': v, 'subjectIds': [S], 'query': '爬山', 'expectedGeneration': gen})['items']]
    def test_four_ids_no_cross_read_forget_one(self):
        ids = {v: self.put(v)[0] for v in VIEWS}
        self.assertEqual(len(set(ids.values())), 4)
        for v in VIEWS:
            self.assertEqual(self.ids_visible(v, 0), [ids[v]])
            other = [ids[o] for o in VIEWS if o != v]
            ev = self.st.evidence({**self.sc, 'perspective': v, 'subjectIds': [S], 'memoryIds': other, 'expectedGeneration': 0})['items']
            self.assertEqual(ev, [], v)
        f = self.st.forget({**self.sc, 'perspective': 'third-person', 'subjectIds': [S], 'expectedGeneration': 0, 'memoryId': ids['third-person']})
        self.assertEqual(f['memoryIds'], [ids['third-person']])
        for v in VIEWS:
            self.assertEqual(self.ids_visible(v, 1), [] if v == 'third-person' else [ids[v]], v)
    def test_cross_view_forget_by_foreign_id_is_noop(self):
        ids = {v: self.put(v)[0] for v in VIEWS}
        for v in VIEWS:
            for o in VIEWS:
                if o != v:
                    r = self.st.forget({**self.sc, 'perspective': v, 'subjectIds': [S], 'expectedGeneration': 0, 'memoryId': ids[o]})
                    self.assertEqual(r['forgotten'], 0)
        self.assertEqual(self.st._db.execute('SELECT count(*) FROM memories WHERE active=1').fetchone()[0], 4)


class B_MixedCase(unittest.TestCase):
    def test_mixed_case_source_and_subject(self):
        st = MemoryStore(':memory:', now=lambda: NOW); self.addCleanup(st.close)
        sc = {'accountScope': A.upper(), 'chatKey': 'wechat:private:2'}
        mixed = ''.join(c.upper() if i % 3 else c for i, c in enumerate('cdef' * 16))
        r = st.remember({**sc, 'requestId': 'm', 'expectedGeneration': 0,
            'sourceRecords': [{**rec(mixed.lower(), '我喜欢茶'), 'subjectId': S.upper()}],
            'items': [{**item(mixed, '用户喜欢茶'), 'subjectId': S}]})
        self.assertEqual(len(r['memoryIds']), 1, r)
        ev = st.evidence({**sc, 'subjectIds': [S.upper()], 'memoryIds': r['memoryIds'], 'expectedGeneration': 0, 'includeOriginal': True})['items']
        self.assertEqual([(e['sourceId'], e['text']) for e in ev], [(mixed.lower(), '我喜欢茶')])
        rv = st.revoke_source({**sc, 'subjectId': S, 'sourceId': mixed.upper(), 'expectedGeneration': 0})
        self.assertEqual(rv['forgotten'], 1, rv)


class D_FtsBackfill(unittest.TestCase):
    def test_missing_rows_backfilled_idempotent(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        p = Path(td.name) / 'm.sqlite3'
        st = MemoryStore(p, now=lambda: NOW)
        sc = {'accountScope': A, 'chatKey': 'wechat:private:3'}
        for i in range(5):
            src = f'{i+1:064x}'
            st.remember({**sc, 'requestId': f'r{i}', 'expectedGeneration': 0, 'sourceRecords': [rec(src, f'fact number {i} alpine')],
                         'items': [item(src, f'fact number {i} alpine', slot=f's{i}')]})
        st._db.execute('DELETE FROM memory_fts WHERE rowid IN (SELECT rowid FROM memories LIMIT 3)'); st._db.commit(); st.close()
        counts = []
        for _ in range(3):
            st = MemoryStore(p, now=lambda: NOW)
            counts.append((st._db.execute('SELECT count(*) FROM memory_fts').fetchone()[0],
                           st._db.execute('SELECT count(*) FROM (SELECT rowid FROM memory_fts GROUP BY rowid HAVING count(*)>1)').fetchone()[0],
                           st._db.execute('SELECT count(*) FROM memories').fetchone()[0]))
            st.close()
        self.assertEqual(counts, [(5, 0, 5)] * 3)


class E_Conditional(unittest.TestCase):
    def test_variants_never_overwrite(self):
        from conditional_correction_fixture import apply_case
        cand = {'kind': 'preference', 'slot': 'diet_preference', 'content': '用户不喜欢辣味', 'claimText': '我不喜欢辣味', 'supersedes': 'old'}
        texts = ['如果我说错了，其实是我不喜欢辣味。', '要是我记错了，就不是喜欢辣味，是不喜欢辣味。', '假设我不喜欢辣味。',
                 '假如我说错了，其实我不喜欢辣味。', '万一我说错了，其实我不喜欢辣味。', '如果我之前说错了的话，其实我不喜欢辣味。',
                 '要是…就不是喜欢辣味了，我不喜欢辣味。', '假设一下：我不喜欢辣味。', '如果说我喜欢辣味是错的，那其实是不喜欢辣味。',
                 '倘若我说错了，其实我不喜欢辣味。', '要不是我说错了，其实我不喜欢辣味。', '如果，我是说如果，我说错了，其实我不喜欢辣味。']
        bad = []
        for t in texts:
            r = apply_case(t, dict(cand))
            if r['oldActive'] != 1 or r['edges'] != 0: bad.append(t)
        self.assertEqual(bad, [])


def millis(day): return int(datetime.fromisoformat(day + 'T12:00:00+00:00').timestamp() * 1000)

class F_ConflictTimes(unittest.TestCase):
    def test_same_original_conflicting_times_unresolved(self):
        from services.MemoryService import validate_source_records
        text = 'I finished the report yesterday'
        for days in (('2026-10-27', '2026-10-28'), ('2026-10-28', '2026-10-27'), ('2026-10-01', '2026-10-27', '2026-10-28')):
            st = MemoryStore(':memory:', now=lambda: millis('2026-11-03')); self.addCleanup(st.close)
            sc = {'accountScope': A, 'chatKey': 'wechat:private:4'}
            rs = [dict(subjectId=S, sourceId=f'{i+1:064x}', text=text, originalText=text, role='user', observedAt=millis(d), anchorDate=d, timeUnknown=False) for i, d in enumerate(days)]
            mid = st.remember({**sc, 'requestId': 'x', 'expectedGeneration': 0, 'timeZone': 'UTC', 'sourceRecords': validate_source_records(rs),
                               'items': [dict(subjectId=S, subject='u', kind='event', content=text, claimText=text, sourceIds=[r['sourceId'] for r in rs])]})['memoryIds'][0]
            t = st.revalidate({**sc, 'subjectIds': [S], 'memoryIds': [mid], 'expectedGeneration': 0})['items'][0]['temporal']
            self.assertIsNone(t['eventStart'], (days, t)); self.assertNotEqual(t['precision'], 'day', (days, t))


class G_DateRepair(unittest.TestCase):
    def test_dry_run_api_exists_and_apply_idempotent(self):
        st = MemoryStore(':memory:', now=lambda: NOW); self.addCleanup(st.close)
        has_dry = any('dry' in n.lower() for n in dir(st)) or 'dry' in MemoryStore._repair_unknown_event_dates.__code__.co_varnames
        # idempotency of the existing apply path on an empty store
        snap = lambda: st._db.execute('SELECT * FROM memory_time').fetchall()
        st._repair_unknown_event_dates(); a = snap(); st._repair_unknown_event_dates(); self.assertEqual(a, snap())
        self.assertTrue(has_dry, 'no dry-run mode for historical date repair found on MemoryStore')


WORKER = r'''
import sys, json; sys.path.insert(0, sys.argv[3])
from core.memory.MemoryStore import MemoryStore
st = MemoryStore(sys.argv[1], now=lambda: 1800000000000); w = int(sys.argv[2])
sc = {'accountScope': 'a'*64, 'chatKey': 'wechat:private:5'}
print('READY', flush=True); sys.stdin.readline()
for i in range(400):
    src = f'{w:08x}{i:056x}'; req = f'w{w}-{i}'
    r = st.remember({**sc, 'requestId': req, 'expectedGeneration': 0,
        'sourceRecords': [{'subjectId': 'b'*64, 'sourceId': src, 'text': f'worker {w} fact {i}', 'role': 'user', 'observedAt': 1800000000000}],
        'items': [{'subjectId': 'b'*64, 'subject': 'fx', 'kind': 'event', 'content': f'worker {w} fact {i}', 'sourceIds': [src], 'slot': f'w{w}i{i}'}]})
    if r.get('memoryIds'): print(req, flush=True)
'''

class H2_MultiProcessOpenFirst(unittest.TestCase):
    @unittest.skipUnless(hasattr(signal, 'SIGKILL'), 'posix')
    def test_sigkill_one_writer_after_all_opened(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        p = Path(td.name) / 'm.sqlite3'; MemoryStore(p, now=lambda: NOW).close()
        procs = []
        for w in range(4):
            pr = popen_utf8([sys.executable, '-c', WORKER, str(p), str(w), str(ROOT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(pr.stdout.readline().strip(), 'READY'); procs.append(pr)
        for pr in procs: pr.stdin.write('\n'); pr.stdin.flush()
        w0 = []
        while len(w0) < 20: w0.append(procs[0].stdout.readline().strip())
        os.kill(procs[0].pid, signal.SIGKILL)
        outs = [pr.communicate(timeout=600) for pr in procs]
        for pr, (o, e) in zip(procs[1:], outs[1:]): self.assertEqual(pr.returncode, 0, e[-1500:])
        committed = set(w0) | {l for o, _ in outs for l in o.split()}
        st = MemoryStore(p, now=lambda: NOW); self.addCleanup(st.close); db = st._db
        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        reqs = [r[0] for r in db.execute('SELECT request_id FROM requests')]
        self.assertEqual(len(reqs), len(set(reqs)))
        self.assertEqual(committed - set(reqs), set())
        self.assertEqual(db.execute('SELECT count(*) FROM (SELECT content FROM memories GROUP BY content HAVING count(*)>1)').fetchone()[0], 0)
        self.assertEqual(db.execute('SELECT count(*) FROM memories').fetchone()[0], len(set(reqs)))
        self.assertEqual(sum(1 for r in reqs if not r.startswith('w0-')), 1200)

class H_MultiProcess(unittest.TestCase):
    @unittest.skipUnless(hasattr(signal, 'SIGKILL'), 'posix')
    def test_sigkill_one_writer(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        p = Path(td.name) / 'm.sqlite3'; MemoryStore(p, now=lambda: NOW).close()
        procs = []
        for w in range(4):
            procs.append(popen_utf8([sys.executable, '-c', WORKER, str(p), str(w), str(ROOT)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            if os.environ.get('ADV_STAGGER'): time.sleep(float(os.environ['ADV_STAGGER']))
        time.sleep(4); os.kill(procs[0].pid, signal.SIGKILL)
        outs = [pr.communicate(timeout=300) for pr in procs]
        for pr, (o, e) in zip(procs[1:], outs[1:]): self.assertEqual(pr.returncode, 0, e[-2000:])
        # READY acknowledges opening the store; it is not a committed request.
        committed = {l for o, _ in outs for l in o.split() if l != 'READY'}
        self.assertGreater(len([l for l in committed if l.startswith('w0-')]), 0, 'worker0 committed nothing before kill')
        st = MemoryStore(p, now=lambda: NOW); self.addCleanup(st.close)
        db = st._db
        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        reqs = [r[0] for r in db.execute('SELECT request_id FROM requests')]
        self.assertEqual(len(reqs), len(set(reqs)))
        self.assertEqual(committed - set(reqs), set())
        self.assertEqual(db.execute('SELECT count(*) FROM (SELECT content FROM memories GROUP BY content HAVING count(*)>1)').fetchone()[0], 0)
        self.assertEqual(db.execute('SELECT count(*) FROM memories').fetchone()[0], len(set(reqs)))


class I_GestaltInertia(unittest.TestCase):
    def test_off_by_default(self):
        st = MemoryStore(':memory:', now=lambda: NOW); self.addCleanup(st.close)
        self.assertIsNone(st.inertia); self.assertIsNone(st.gestalt)
        sc = {'accountScope': A, 'chatKey': 'wechat:private:6'}
        self.assertFalse(st.gestalt_complete({**sc, 'memoryId': 'x', 'expectedGeneration': 0})['enabled'])
        self.assertFalse(st.record_inertia({**sc, 'items': []})['enabled'])
        import services.MemoryService as ms, inspect
        src = inspect.getsource(ms)
        self.assertNotIn("'inertia': {'enabled': True", src); self.assertNotIn('"inertia": {"enabled": true', src)
    def test_enabled_never_surfaces_assistant_only(self):
        st = MemoryStore(':memory:', now=lambda: NOW, inertia={'enabled': True}, gestalt={'enabled': True}); self.addCleanup(st.close)
        sc = {'accountScope': A, 'chatKey': 'wechat:private:7'}
        def put(req, src, role, content, slot=None):
            return st.remember({**sc, 'requestId': req, 'expectedGeneration': 0, 'sourceRecords': [rec(src, content, role=role)],
                                'items': [item(src, content, slot=slot, confidence=.8)]})['memoryIds']
        seed = put('1', '1'*64, 'user', 'synthetic mountain walk')[0]
        donors = put('2', '2'*64, 'assistant', 'synthetic mountain walk 2026-10-24 with SECRETASSIST', 'trip')
        ad = st.inertia_admit({**sc, 'subjectIds': [S], 'memoryIds': donors + [seed], 'expectedGeneration': 0})
        for d in donors: self.assertNotIn(d, ad['allowedMemoryIds'])
        g = st.gestalt_complete({**sc, 'memoryId': seed, 'expectedGeneration': 0})
        self.assertNotIn('SECRETASSIST', json.dumps(g, ensure_ascii=False))
        if donors:
            g2 = st.gestalt_complete({**sc, 'memoryId': donors[0], 'expectedGeneration': 0})
            self.assertNotIn('SECRETASSIST', json.dumps(g2.get('gestalt'), ensure_ascii=False), g2)
        lst = st.gestalt_list({**sc, 'subjectIds': [S], 'expectedGeneration': 0})
        self.assertNotIn('SECRETASSIST', json.dumps(lst, ensure_ascii=False))

if __name__ == '__main__': unittest.main()

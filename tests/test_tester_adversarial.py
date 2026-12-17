import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import json, tempfile, pathlib, unittest, re
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from core.memory.TemporalMemory import TemporalMemory
from core.memory.MemoryPipeline import MemoryPipeline
from tests.test_write_journal import JournalSourceRegressions, NOW

DATE = re.compile(r'20\d\d-\d\d-\d\d')
PHRASES = ['昨天', '上周', '前天', '去年', '上个月', '明天', '今天', 'yesterday', 'last week', 'last year',
           '大前天', '上上周', '昨 天', ' 昨天 ', '\t前天\n', '我昨天去了伦敦，上周也去过', '去年2月', '前天下午三点']

class TesterJournalAdversarial(JournalSourceRegressions):
    def test_a_assistant_role_rejected_through_claim(self):
        for role in ('assistant', 'ASSISTANT', 'Assistant'):
            with self.subTest(role=role):
                self.scope['chatKey'] = 'wechat:private:9' + str(len(role) + ord(role[1]))
                obs = {**self.observation(), 'role': role}
                try: recovered = self.recover(obs)
                except ValueError: continue  # rejected at enqueue: acceptable
                self.assertNotEqual(recovered.get('role'), 'user')
                res = self.remember(recovered, 'job')
                self.assertEqual(res['stored'], 0, res)

    def test_a_truncated_original_text_preserved_verbatim(self):
        text = '我昨天去了伦敦。'
        orig = text + ' 后续 原文\n第二行  末尾 '
        obs = {**self.observation(), 'role': 'user', 'originalText': orig, 'originalLength': len(orig)}
        rec = self.recover(obs)
        self.assertEqual(rec['originalText'], orig)
        self.assertEqual(rec['sourceText'], text)
        self.assertTrue(rec['truncated'])
        self.assertEqual(rec['originalLength'], len(orig))

    def test_b_time_unknown_revalidate_never_concrete(self):
        for i, phrase in enumerate(PHRASES):
            for anchor in (None, '2026-11-03'):
                with self.subTest(phrase=phrase, anchor=anchor):
                    self.scope['chatKey'] = f'wechat:private:{700 + i * 2 + (1 if anchor else 0)}'
                    text = f'我{phrase}去了伦敦。'
                    obs = {**self.observation(), 'role': 'user', 'timeUnknown': True,
                           'text': text, 'sourceText': text, 'originalText': text,
                           'originalLength': len(text), 'truncated': False}
                    if anchor: obs['anchorDate'] = anchor
                    res = self.remember(obs, 'u', kind='event')
                    for item in self.store.revalidate(dict(self.scope, memoryIds=res['memoryIds'], expectedGeneration=0))['items']:
                        t = item.get('temporal') or {}
                        self.assertIsNone(t.get('eventStart'), item)
                        self.assertIsNone(t.get('eventEnd'), item)
                        self.assertFalse(DATE.search(json.dumps(t)), item)

    def test_b_parse_direct(self):
        for phrase in PHRASES:
            for anchor in (None, '2026-11-03'):
                p = TemporalMemory.parse(phrase, NOW, 'Europe/London', anchor, time_unknown=True)
                self.assertTrue(p is None or (p['eventStart'] is None and p['eventEnd'] is None), (phrase, p))

class TesterQueueFull(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / 'idle-tidy.json'
        self.memory = {'organization': {'enabled': True}}
        self.app = SimpleNamespace(policy=lambda *k: ({}, self.memory), store_lease=lambda: nullcontext(object()))
    def inst(self):
        with patch('core.memory.MemoryPipeline.threading.Thread'): return MemoryPipeline(self.app, pending_path=self.path)
    def sched(self, p, chat, g):
        with patch('core.memory.MemoryPipeline.threading.Thread'): return p.schedule('account', chat, self.memory, g)
    def drain(self, p):
        calls = []; done = p._queue.task_done
        def settle():
            done()
            if not p._queue.unfinished_tasks: p._stop.set()
        p._queue.task_done = settle; p._last_recall = -1e12
        with patch('core.memory.MemoryPipeline.MemoryMaintenance') as m:
            m.return_value.maintain.side_effect = lambda b: (calls.append(b), {'ok': True, 'generation': b['expectedGeneration']})[1]
            if p._queue.qsize(): p._work()
        return calls

    def test_c_twenty_tasks_all_run_once(self):
        p = self.inst()
        for i in range(20): self.sched(p, str(i), i)
        self.assertEqual(len(p._pending), 20)
        calls = self.drain(p)
        self.assertEqual(sorted(c['chatKey'] for c in calls), sorted(map(str, range(20))))
        self.assertFalse(p._pending); self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['pending'], [])

    def test_c_twenty_tasks_survive_restart_no_duplicates(self):
        p = self.inst()
        for i in range(20): self.sched(p, str(i), i)
        for i in range(20): self.sched(p, str(i), i + 100)  # re-trigger while full
        p._stop.set()
        q = self.inst()
        self.assertEqual(len(q._pending), 20)
        calls = self.drain(q)
        keys = [c['chatKey'] for c in calls]
        self.assertEqual(sorted(keys), sorted(map(str, range(20))), keys)
        for c in calls: self.assertEqual(c['expectedGeneration'], int(c['chatKey']) + 100)
        self.assertFalse(self.inst()._pending)

    def test_c_partial_drain_then_restart(self):
        p = self.inst()
        for i in range(20): self.sched(p, str(i), i)
        first = []
        with patch('core.memory.MemoryPipeline.MemoryMaintenance') as m:
            def mt(b):
                first.append(b['chatKey'])
                if len(first) == 5: p._stop.set()
                return {'ok': True, 'generation': b['expectedGeneration']}
            m.return_value.maintain.side_effect = mt; p._last_recall = -1e12; p._work()
        q = self.inst()
        rest = [c['chatKey'] for c in self.drain(q)]
        self.assertEqual(len(first) + len(rest), 20, (first, rest))
        self.assertEqual(sorted(first + rest), sorted(map(str, range(20))))

if __name__ == '__main__': unittest.main()

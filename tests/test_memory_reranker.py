from __future__ import annotations
import os, pathlib, sys, threading, time, unittest
from core.assets import asset_path
ROOT = pathlib.Path(__file__).resolve().parents[1]
VENDOR = asset_path(ROOT / 'runtime' / 'vendor313')
PYRUNTIME = asset_path(ROOT / 'runtime' / 'python313')
sys.path.insert(0, str(ROOT / 'platform' / 'scripts'))
sys.path.insert(0, str(VENDOR))
if hasattr(os, 'add_dll_directory'):
    os.add_dll_directory(str(PYRUNTIME))
from memory_reranker import OnnxReranker, BudgetedReranker
MODEL = asset_path(ROOT / 'models' / 'bge-reranker-base-onnx')

class FakeModel:
    name = 'fake-cross-encoder'
    def __init__(self, scores=None, delay=0, error=None, started=None, release=None):
        self.scores = scores
        self.delay = delay
        self.error = error
        self.started = started
        self.release = release
        self.calls = 0
    def score_pairs(self, query, documents):
        self.calls += 1
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            self.release.wait(2)
        elif self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return list(self.scores if self.scores is not None else [0.1] * len(documents))

class RerankerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = OnnxReranker(MODEL, VENDOR, max_length=128, threads=2)

    def test_chinese_relevance_and_unrelated(self):
        scores = self.model.score_pairs('我最近在学 Rust 编程', [
            '用户正在学习 Rust，并计划做一个命令行小工具。',
            '用户周末喜欢逛公园，常去河边散步。'])
        self.assertEqual(len(scores), 2)
        self.assertTrue(all(0 <= s <= 1 for s in scores))
        self.assertGreater(scores[0], scores[1], scores)

    def test_negation_and_cancelled_plan(self):
        samples = [
            ('用户现在不喜欢喝咖啡了。', ['用户喜欢喝咖啡。', '用户明确说现在不喜欢喝咖啡。']),
            ('用户已经取消去上海的计划', ['用户计划下个月去上海旅行。', '用户已经取消了下个月去上海的旅行计划。']),
        ]
        for query, docs in samples:
            with self.subTest(query=query):
                scores = self.model.score_pairs(query, docs)
                self.assertGreater(scores[1], scores[0], scores)

    def test_empty(self):
        self.assertEqual(self.model.score_pairs('查询', []), [])

    def test_success_and_cache_copy_add_score_without_mutating_inputs(self):
        fake = FakeModel(scores=[0.2, 0.9])
        rr = BudgetedReranker(fake)
        original = [{'id':'a','text':'A'}, {'id':'b','text':'B'}]
        try:
            result = rr.rank('q', original, budget_ms=1000)
            self.assertEqual(result['status'], 'reranked')
            self.assertEqual([(x['id'], x['rerankScore']) for x in result['items']], [('b', 0.9), ('a', 0.2)])
            self.assertNotIn('rerankScore', original[0])
            cached = rr.rank('q', original, budget_ms=1000)
            self.assertEqual(cached['status'], 'cache')
            self.assertEqual(cached['items'][0]['rerankScore'], 0.9)
            self.assertNotIn('rerankScore', original[0])
        finally:
            rr.dispose()

    def test_slow_model_falls_back_within_budget_and_queue_is_bounded(self):
        started, release = threading.Event(), threading.Event()
        fake = FakeModel(scores=[0.9, 0.1], started=started, release=release)
        rr = BudgetedReranker(fake)
        items = [{'id':'1','text':'one'}, {'id':'2','text':'two'}]
        try:
            first = {}
            def call_first(): first.update(rr.rank('slow1', items, budget_ms=80))
            thread = threading.Thread(target=call_first)
            thread.start()
            self.assertTrue(started.wait(1))
            t = time.perf_counter()
            second = rr.rank('slow2', items, budget_ms=80) # occupies the single queued slot
            third = rr.rank('slow3', items, budget_ms=80)  # bounded queue is full
            elapsed = time.perf_counter() - t
            thread.join(0.5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(first['status'], 'timeout_fallback')
            self.assertEqual(second['status'], 'timeout_fallback')
            self.assertEqual(third['status'], 'busy_fallback')
            self.assertLess(elapsed, 0.2, elapsed)
            self.assertLessEqual(rr._queue.maxsize, 1)
            self.assertEqual(items, [{'id':'1','text':'one'}, {'id':'2','text':'two'}])
        finally:
            release.set()
            rr.dispose()

    def test_throw_nan_and_wrong_count_fallback_without_mutation(self):
        cases = [FakeModel(error=ValueError('boom')), FakeModel(scores=[float('nan'), 0.2]), FakeModel(scores=[0.3])]
        for fake in cases:
            with self.subTest(fake=fake):
                rr = BudgetedReranker(fake)
                items = [{'id':'x','text':'x'}, {'id':'y','text':'y'}]
                try:
                    result = rr.rank('fault', items, budget_ms=1000)
                    self.assertEqual(result['status'], 'error_fallback', result)
                    self.assertEqual(result['items'], items)
                    self.assertTrue(all('rerankScore' not in item for item in items))
                finally:
                    rr.dispose()

    def test_dispose_disables_before_consulting_old_cache(self):
        fake = FakeModel(scores=[0.1, 0.9])
        rr = BudgetedReranker(fake)
        items = [{'id':'x','text':'x'}, {'id':'y','text':'y'}]
        self.assertEqual(rr.rank('q', items, 1000)['status'], 'reranked')
        rr.dispose()
        calls = fake.calls
        result = rr.rank('q', items, 1000)
        self.assertEqual(result['status'], 'disabled')
        self.assertEqual(result['items'], items)
        self.assertEqual(fake.calls, calls)
        self.assertTrue(all('rerankScore' not in item for item in items))

if __name__ == '__main__':
    unittest.main(verbosity=2)

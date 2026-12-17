"""Bounded source evidence for change-detail questions, not all recall turns."""
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.MemoryStore import MemoryStore
from core.memory.QueryPlanner import plan_query

CFG = {'retrieval': {'enabled': True, 'evidenceLimit': 2, 'evidenceChars': 800},
       'reranker': {'enabled': False}}
A, S, C = 'a' * 64, 'b' * 64, 'wechat:private:77123'


class EvidenceDemandTests(unittest.TestCase):
    def test_change_question_requests_bounded_original_evidence(self):
        plan = plan_query('我最近作息有什么变化？', CFG)
        self.assertTrue(plan['expandEvidence'])
        self.assertFalse(plan['provenanceRequested'])
        self.assertEqual((plan['evidenceLimit'], plan['evidenceChars']), (2, 800))

    def test_general_change_questions_are_not_tied_to_a_sleep_keyword(self):
        for query in ('安排有哪些变化？', '项目后来如何变化？', 'What has changed?'):
            with self.subTest(query=query):
                self.assertTrue(plan_query(query, CFG)['expandEvidence'])

    def test_ordinary_recall_does_not_expand_all_sources(self):
        for query in ('我之前说过学哪门语言？', '我现在学什么？',
                      '我原来学什么，后来改学什么？'):
            with self.subTest(query=query):
                self.assertFalse(plan_query(query, CFG)['expandEvidence'])

    def test_quoted_or_code_change_phrase_does_not_request_memory_evidence(self):
        for query in ('翻译“有什么变化”', '排版 `如何改变` 这段文本'):
            with self.subTest(query=query):
                self.assertFalse(plan_query(query, CFG)['expandEvidence'])

    def test_explicit_zero_evidence_budget_remains_zero(self):
        cfg = {'retrieval': {'enabled': True, 'evidenceLimit': 0, 'evidenceChars': 0}}
        plan = plan_query('作息有什么变化？', cfg)
        self.assertTrue(plan['expandEvidence'])
        self.assertEqual((plan['evidenceLimit'], plan['evidenceChars']), (0, 0))

    def test_selected_fact_can_recover_its_original_sibling_predicate(self):
        parent = ROOT / 'work/evaluation-20261028/evidence-demand'
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            store = MemoryStore(Path(tmp) / 'memory.sqlite3')
            pipeline = MemoryPipeline(types.SimpleNamespace())
            try:
                import time
                source = 'c' * 64
                raw = '最近改上夜班了，白天睡觉。'
                saved = store.remember({'accountScope': A, 'chatKey': C,
                    'requestId': 'evidence-demand', 'expectedGeneration': 0,
                    'items': [{'subjectId': S, 'subject': 'Synthetic user', 'kind': 'event',
                        'slot': 'work_schedule', 'content': '最近改上夜班',
                        'claimText': '最近改上夜班了', 'sourceIds': [source],
                        'importance': .8, 'confidence': .95}],
                    'sourceRecords': [{'subjectId': S, 'sourceId': source,
                                      'text': raw, 'observedAt': int(time.time() * 1000)}]})
                self.assertTrue(saved['ok'])
                # The literal cue fixes the candidate under test. The query's
                # evidence demand, not a lower threshold, recovers the source.
                query = '最近改上夜班 作息有什么变化？'
                plan = plan_query(query, CFG)
                result = pipeline.recall(store, {'accountScope': A, 'chatKey': C,
                    'subjectIds': [S], 'query': query, 'plan': plan}, CFG)
                self.assertEqual([x['id'] for x in result['items']], saved['memoryIds'])
                self.assertEqual(len(result['evidence']), 1)
                self.assertEqual(result['evidence'][0]['text'], raw)
                self.assertIn(saved['memoryIds'][0], result['evidence'][0]['memoryIds'])
                self.assertEqual(store.stats({'accountScope': A, 'chatKey': C})['active'], 1)
                self.assertLessEqual(len(result['evidence']), plan['evidenceLimit'])
                self.assertLessEqual(sum(len(x['text']) for x in result['evidence']), plan['evidenceChars'])
            finally:
                pipeline.close()
                store.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)

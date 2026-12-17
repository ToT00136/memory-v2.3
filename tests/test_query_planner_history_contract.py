"""Historical wording must request versions without changing current facts."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.memory.QueryPlanner import plan_query

SETTINGS = {'retrieval': {'enabled': True}}


class QueryPlannerHistoryContractTests(unittest.TestCase):
    def test_old_wording_enables_version_lineage(self):
        for query in ('我之前说过选的是什么服务方案？请回想旧说法。',
                      '想核对一下旧表述。', '更正前的说法是什么？',
                      '最初的表述是什么？', '原先的说法是什么？'):
            with self.subTest(query=query):
                plan = plan_query(query, SETTINGS)
                self.assertEqual(plan['intent'], 'explicit_historical')
                self.assertTrue(plan['includeSuperseded'])
                self.assertTrue(plan['includeArchived'])

    def test_current_wording_does_not_request_old_versions(self):
        for query in ('我现在选择的服务方案是什么？', '当前方案是什么？',
                      '你觉得这个说法怎么样？', '哪个表述更自然？'):
            with self.subTest(query=query):
                self.assertFalse(plan_query(query, SETTINGS)['includeSuperseded'])

    def test_quoted_old_wording_is_not_a_history_request(self):
        for query in ('翻译“旧说法”这个词', '解释 `旧表述` 的含义',
                      '请排版 ```旧说法``` 这段文本'):
            with self.subTest(query=query):
                self.assertFalse(plan_query(query, SETTINGS)['includeSuperseded'])

    def test_disabled_policy_remains_disabled(self):
        plan = plan_query('回想旧说法', {'retrieval': {'enabled': False}})
        self.assertEqual(plan['action'], 'disabled')
        self.assertFalse(plan['includeSuperseded'])


if __name__ == '__main__':
    unittest.main(verbosity=2)

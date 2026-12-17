"""Synthetic offline CJK question recall, with no embedder or model loading."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import hashlib
import tempfile
import unittest
from pathlib import Path

from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.QueryPlanner import plan_query
from core.memory.TextIndex import scoped_lexical_ranks


class CjkQuestionFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore(Path(self.tmp.name) / 'synthetic.sqlite3', embedder=None,
                                 now=lambda: 1800000000000)
        self.addCleanup(self.store.close)
        self.scope = dict(accountScope='a' * 64, chatKey='wechat:private:123',
                          subjectIds=['b' * 64])
        self.edit_id = self.add('用户要求未经允许禁止修改文件', 'edit')
        self.reply_id = self.add('我喜欢简短回复', 'reply')
        self.pipeline = MemoryPipeline(object())
        # No configuration may initialize an embedding/reranking provider.
        self.pipeline.configure = lambda memory: None

    def add(self, content, slot):
        source = hashlib.sha256(slot.encode()).hexdigest()
        result = self.store.remember({**self.scope, 'requestId':slot,
            'expectedGeneration':self.store.stats(self.scope)['generation'],
            'items':[dict(subjectId='b' * 64, subject='Synthetic user',
                          kind='preference', slot=slot, content=content,
                          importance=.8, confidence=.95, sourceIds=[source])],
            'sourceRecords':[dict(subjectId='b' * 64, sourceId=source,
                                  text=content, observedAt=1800000000000)]})
        self.assertEqual(result['stored'], 1)
        return result['memoryIds'][0]

    def assert_edit_only(self, result):
        self.assertEqual([item['id'] for item in result['items']], [self.edit_id])
        self.assertTrue(result['items'][0]['lexicalHit'])
        self.assertIsNone(result['items'][0]['semanticScore'])

    def test_store_natural_questions_with_and_without_fts(self):
        for fts in (True, False):
            self.store._has_fts = fts
            for query in ('修改文件', '用户对修改文件有什么限制',
                          '用户对修改文件的要求是什么', '修改文件有什么要求吗？'):
                with self.subTest(fts=fts, query=query):
                    self.assert_edit_only(self.store.recall({**self.scope, 'query':query}))

    def test_pipeline_and_planner_natural_questions(self):
        for query in ('用户对修改文件有什么限制', '用户对修改文件的要求是什么'):
            with self.subTest(query=query):
                plan = plan_query(query, {'enabled':True})
                result = self.pipeline.recall(self.store,
                    {**self.scope, 'query':query, 'plan':plan},
                    {'reranker':{'enabled':False}})
                self.assert_edit_only(result)

    def test_other_topic_and_generic_question_do_not_match(self):
        for query in ('用户对修改头像有什么限制', '用户对删除文件的要求是什么',
                      '用户有什么要求', '用户的要求是什么',
                      '用户对不修改文件有什么要求',
                      '“用户对修改文件有什么限制”',
                      '用户对修改文件和删除记录有什么限制'):
            with self.subTest(query=query):
                self.assertEqual(self.store.recall({**self.scope, 'query':query})['items'], [])

    def test_general_questions_exclude_same_scope_distractors(self):
        cases = (('用户正在开发什么类型的游戏', '用户正在开发一款横板动作游戏'),
                 ('用户希望怎样开展游戏开发学习', '用户是游戏开发爱好者，希望边做边学'),
                 ('用户对改文件的要求是什么', '用户要求未经允许禁止修改文件'),
                 ('用户对修改文件有什么限制', '用户要求未经允许禁止修改文件'))
        for index, (query, fact) in enumerate(cases):
            self.scope['chatKey'] = f'wechat:private:{200 + index}'
            expected = self.add(fact, f'target-{index}')
            for number, distractor in enumerate(('我喜欢简短回复', '用户在学习高等数学',
                                                  '用户使用VPN访问课程网站')):
                self.add(distractor, f'distractor-{index}-{number}')
            for fts in (True, False):
                self.store._has_fts = fts
                with self.subTest(fts=fts, query=query):
                    result = self.store.recall({**self.scope, 'query':query})
                    self.assertEqual([item['id'] for item in result['items']], [expected])
                    self.assertTrue(result['items'][0]['lexicalHit'])
                    self.assertIsNone(result['items'][0]['semanticScore'])
                    plan = plan_query(query, {'enabled':True})
                    result = self.pipeline.recall(self.store,
                        {**self.scope, 'query':query, 'plan':plan},
                        {'reranker':{'enabled':False}})
                    self.assertEqual([item['id'] for item in result['items']], [expected])

    def test_general_coverage_requires_content_and_is_opt_in(self):
        rows = [{'rowid':1, 'content':'用户正在开发一款横板动作游戏'},
                {'rowid':2, 'content':'用户在学习高等数学'},
                {'rowid':3, 'content':'用户喜欢游戏'},
                {'rowid':4, 'content':'用户正在开发课程网站'}]
        for enabled, expected in ((False, set()), (True, {1})):
            ranks = scoped_lexical_ranks(self.store._db, '用户正在开发什么类型的游戏',
                'a', 'c', False, False, None, rows, False, cjk_fallback=enabled)
            self.assertEqual(set(ranks), expected)
        for query in ('用户希望怎样开展游戏开发学习', '用户目前有什么要求',
                      '“用户正在开发什么类型的游戏”', '用户不希望怎样开展游戏开发学习'):
            with self.subTest(query=query):
                ranks = scoped_lexical_ranks(self.store._db, query, 'a', 'c',
                    False, False, None, rows, False, cjk_fallback=True)
                self.assertEqual(ranks, {})

    def test_topic_extraction_is_general_and_preserves_restriction_topics(self):
        rows = [{'rowid':1, 'content':'用户禁止未经允许删除记录'},
                {'rowid':2, 'content':'用户要求简短回复'},
                {'rowid':3, 'content':'用户的访问限制是仅限本地'}]
        for query, expected in (('用户对删除记录有什么要求？', {1}),
                                ('用户的访问限制是什么？', {3})):
            with self.subTest(query=query):
                ranks = scoped_lexical_ranks(self.store._db, query, 'a', 'c',
                    False, False, None, rows, False)
                self.assertEqual(set(ranks), expected)


if __name__ == '__main__':
    unittest.main()

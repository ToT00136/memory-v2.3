"""Architecture boundaries and view allocation are executable, not file-size claims."""
import ast
from contextlib import nullcontext
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.memory.ports import ReadPort, WritePort, WriteLimits
from core.memory.MemoryRecall import recall_from_store
from core.memory.MemoryWrite import remember_in_store
from memory_core.view_merge import stratified_merge
import tests.test_v23_api as api

ROOT = Path(__file__).resolve().parents[1]


class EmptyConnection:
    in_transaction = False
    rowcount = 0
    def __init__(self): self.commits = 0
    def execute(self, sql, args=()): return self
    def fetchone(self): return None
    def fetchall(self): return []
    def __iter__(self): return iter(())
    def commit(self): self.commits += 1
    def rollback(self): pass


def never(*args, **kwargs):
    raise AssertionError('unused port capability was invoked')


class OperationPortTests(unittest.TestCase):
    def test_engines_do_not_import_or_access_the_store_namespace(self):
        for name in ('MemoryRecall', 'MemoryWrite', 'primitives', 'ports'):
            source = (ROOT/'core/memory'/f'{name}.py').read_text(encoding='utf-8')
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, 'core.memory.MemoryStore', name)
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id in ('port', 'self'):
                        self.assertFalse(node.attr.startswith('_'), (name, node.attr))
            self.assertNotIn('__import__(', source)
            self.assertNotIn('getattr(', source)
            self.assertNotIn('__getattr__', source)

    def test_empty_recall_runs_with_an_independent_read_port(self):
        connection = EmptyConnection()
        port = ReadPort(connection, nullcontext(), lambda b:('owner','partition'), lambda b:'self',
            lambda a,c:0, never, never, never, lambda:1800000000000, {}, False,
            object(), .55, 14., 12, authorize=lambda a,c,op,b:None)
        result = recall_from_store(port, {'query':'合成查询', 'expectedGeneration':0})
        self.assertEqual(result['items'], [])
        self.assertFalse(result.get('stale', False))
        self.assertEqual(connection.commits, 2)

    def test_write_receipt_replay_runs_with_an_independent_write_port(self):
        receipt = {'ok':True,'stored':0,'memoryIds':[],'generation':0}
        port = WritePort(
            connection=EmptyConnection(), mutex=nullcontext(), limits=WriteLimits(frozenset({'fact'}),2,240,12),
            scope=lambda b:('owner','partition'), perspective=lambda b:'self', validate_sources=lambda b:({},0),
            preflight=lambda *args:receipt, encode_passages=never, begin_write=never, generation=never,
            request_receipt=never, authorize=never, physical_owner=never, cited_records=never,
            ensure_acyclic=never, record_support=never, insert_emotion=never, refresh_claims=never,
            sync_growth=never, clock=lambda:1800000000000, new_id=never, vector_cache={}, has_fts=False)
        self.assertIs(remember_in_store(port,{'requestId':'synthetic','items':[],'expectedGeneration':0}), receipt)

    def test_caller_must_finish_transaction_before_remember(self):
        from core.memory.MemoryStore import MemoryStore
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory)/'synthetic.sqlite3')
            scope = {'accountScope':'a'*64,'chatKey':'cli:transaction'}
            body = {**scope,'requestId':'synthetic','expectedGeneration':0,'items':[
                {'subjectId':'b'*64,'subject':'Synthetic','kind':'fact','content':'合成事务事实','sourceIds':['c'*64]}]}
            try:
                store._generation('a'*64, 'cli:transaction')  # leaves the caller's scope insert uncommitted
                with self.assertRaisesRegex(sqlite3.OperationalError, 'idle store transaction'):
                    store.remember(body)
                self.assertTrue(store._db.in_transaction)
                self.assertEqual(store._db.execute('SELECT count(*) FROM scopes').fetchone()[0],1)
                store._db.commit()
                self.assertEqual(store.remember(body)['stored'],1)
            finally: store.close()

    def test_legacy_accepts_two_and_three_character_facts_but_not_one(self):
        from core.memory.MemoryStore import MemoryStore
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory)/'synthetic.sqlite3')
            scope = {'accountScope':'a'*64,'chatKey':'cli:short'}
            try:
                for i, text in enumerate(('我过敏','住巴黎','OK')):
                    body = {**scope,'requestId':str(i),'expectedGeneration':0,'items':[
                        {'subjectId':'b'*64,'subject':'Synthetic','kind':'fact','content':text,'sourceIds':[f'{i+1:064x}']}]}
                    self.assertEqual(store.remember(body)['stored'],1)
                    self.assertTrue(store.recall({**scope,'query':text})['items'])
                body['items'][0]['content']='好'
                with self.assertRaisesRegex(ValueError, '2..240'):
                    store.remember(body)
            finally: store.close()


class ViewBalanceTests(unittest.TestCase):
    def groups(self, left=12, right=12):
        return [('self',[{'memoryId':f'a{i}','score':100-i} for i in range(left)]),
                ('third-person',[{'memoryId':f'b{i}','score':.000001/(i+1)} for i in range(right)])]

    def test_extreme_score_distributions_cannot_starve_a_view(self):
        items, allocation = stratified_merge(self.groups(),6)
        self.assertEqual([item['memoryId'] for item in items],['a0','b0','a1','b1','a2','b2'])
        self.assertEqual(allocation['allocatedByView'],{'self':3,'third-person':3})
        self.assertFalse(allocation['scoreComparisonAcrossViews'])

    def test_nondivisible_limit_empty_and_exhausted_views(self):
        self.assertEqual(stratified_merge(self.groups(),5)[1]['allocatedByView'],{'self':3,'third-person':2})
        self.assertEqual(stratified_merge(self.groups(0,12),6)[1]['allocatedByView'],{'self':0,'third-person':6})
        self.assertEqual(stratified_merge(self.groups(1,12),6)[1]['allocatedByView'],{'self':1,'third-person':5})

    def test_impossible_guarantee_is_reported_when_limit_is_smaller_than_views(self):
        _, allocation = stratified_merge(self.groups(),1)
        self.assertTrue(allocation['limitBelowNonemptyViewCount'])
        self.assertEqual(allocation['unrepresentedNonemptyViews'],['third-person'])


class ViewPipelineTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    save = api.V2ApiTests.save
    payload = api.V2ApiTests.payload

    def test_v2_views_use_the_same_core_path_not_legacy_self_planning(self):
        self.config.value['credentials'][0]['grants'][0]['perspectives'].append('third-person')
        self.save()
        body=self.payload(key='history',source='history',generation=1)
        body['perspective']='third-person'
        self.assertEqual(self.call('remember',body)[0],200)
        with patch('core.memory.MemoryPipeline.MemoryPipeline.recall',side_effect=AssertionError('legacy path entered')):
            status, result=self.call('recall',{'query':'合成项目','perspectives':['self','third-person'],'limit':2})
        self.assertEqual(status,200,result)
        views=result['data']['retrieval']['views']
        self.assertEqual(views['self']['pipeline'],views['third-person']['pipeline'])
        self.assertFalse(views['self']['pipeline']['legacyPipeline'])
        self.assertEqual({item['perspective'] for item in result['data']['items']},{'self','third-person'})

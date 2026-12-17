import ast
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import tests.test_v23_api as api
from adapters.mcp import MCPBridge
from core.memory.MemoryStore import MemoryStore
from core.utf8_io import run_utf8

ROOT=Path(__file__).resolve().parents[1]


class ViewMCPScoreTests(unittest.TestCase):
    setUp=api.V2ApiTests.setUp
    call=api.V2ApiTests.call
    payload=api.V2ApiTests.payload
    save=api.V2ApiTests.save
    capabilities=api.V2ApiTests.capabilities

    def seed_views(self):
        self.config.value['credentials'][0]['grants'][0]['perspectives'].append('third-person')
        generation=self.save(content='合成检索档案偏好蓝色')['memoryGeneration']
        body=self.payload(content='合成检索历史项目周五交稿',source='history',key='history',generation=generation)
        body['perspective']='third-person'
        self.assertEqual(self.call('remember',body)[0],200)

    def test_v2_defaults_are_rules_not_legacy_backend_construction(self):
        features=self.capabilities()[1]['data']['features']
        self.assertTrue(all(v['enabled'] and v['status']=='available' for v in features.values()))
        with tempfile.TemporaryDirectory() as directory:
            store=MemoryStore(Path(directory)/'synthetic.sqlite3')
            try:
                self.assertIsNone(store.inertia);self.assertIsNone(store.gestalt)
                self.assertIsNone(store.reflection_config)
            finally:store.close()

    def test_explicit_cross_view_does_not_change_single_view_default(self):
        self.seed_views()
        plain=self.call('recall',{'query':'合成检索'})[1]['data']
        self.assertEqual({r['perspective'] for r in plain['items']},{'self'})
        merged=self.call('recall',{'query':'合成检索','perspectives':['self','third-person']})
        self.assertEqual(merged[0],200,merged)
        self.assertEqual({r['perspective'] for r in merged[1]['data']['items']},{'self','third-person'})
        self.assertEqual(self.call('recall',{'query':'合成','perspective':'self','perspectives':['third-person']})[0],400)

    def test_configured_default_views_and_all_view_authorization(self):
        self.seed_views()
        current=self.call('recall',{'query':'合成检索'})[1]
        self.assertEqual(self.call('forget',{'expectedGeneration':current['memoryGeneration'],'idempotencyKey':'remove-self',
            'selector':{'memoryIds':[r['memoryId'] for r in current['data']['items']]}})[0],200)
        self.assertEqual(self.call('recall',{'query':'合成检索'})[1]['data']['items'],[])
        self.config.value['scopes'][0]['defaultRecallPerspectives']=['self','third-person']
        history=self.call('recall',{'query':'合成检索'})[1]['data']['items']
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]['perspective'],'third-person')
        self.config.value['credentials'][0]['grants'][0]['perspectives'].remove('third-person')
        self.assertEqual(self.call('recall',{'query':'合成检索'})[0],403)

    def test_score_components_reconstruct_raw_score(self):
        self.save()
        item=self.call('recall',{'query':'合成项目'})[1]['data']['items'][0]
        parts=item['scoreBreakdown']
        product=parts['rrf']*parts['confidenceFactor']*parts['decayFactor']*parts['importanceFactor']*parts['v2InertiaMultiplier']
        self.assertAlmostEqual(product,item['score'])
        self.assertTrue(0<=item['scoreDisplay']<=1)
        self.assertIn('not relevance probability',parts['interpretation'])

    def bridge(self, events, token='synthetic-host-token'):
        def transport(method,url,headers,body):
            parsed=urlsplit(url);out=[]
            self.app.v2_service().handle(method,parsed.path+('?' + parsed.query if parsed.query else ''),headers,body,
                                        lambda status,value:out.extend((status,value)))
            return tuple(out)
        return MCPBridge({'baseUrl':'http://synthetic.invalid','scope':api.SCOPE,'subjectIds':['project:demo'],
                          'readPerspectives':['self','third-person']},lambda:token,events.append,transport=transport)

    def test_mcp_delegates_auth_scope_views_and_audits_without_query(self):
        self.seed_views();events=[];bridge=self.bridge(events)
        bridge.handle({'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})
        result=bridge.handle({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'memory_search','arguments':{'query':'合成检索'}}})
        value=json.loads(result['result']['content'][0]['text'])
        self.assertEqual(len(value['data']['items']),2)
        self.assertEqual(events[-1]['status'],'ok')
        self.assertNotIn('合成检索',json.dumps(events,ensure_ascii=False))
        rejected=bridge.handle({'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'memory_search','arguments':{'query':'x','scope':{'namespace':'foreign'}}}})
        self.assertIn('error',rejected)
        denied=self.bridge(events,token='wrong')
        denied.handle({'jsonrpc':'2.0','id':1,'method':'initialize'})
        result=denied.handle({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'memory_search','arguments':{'query':'合成'}}})
        self.assertTrue(result['result']['isError'])
        self.assertEqual(events[-1]['status'],'denied')

    def test_mcp_audit_failure_never_releases_content(self):
        self.seed_views();bridge=self.bridge([])
        bridge.handle({'jsonrpc':'2.0','id':1,'method':'initialize'})
        bridge.audit=lambda event:(_ for _ in ()).throw(OSError('synthetic audit failure'))
        result=bridge.handle({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'memory_search','arguments':{'query':'合成'}}})
        self.assertIn('error',result)
        self.assertNotIn('合成检索历史',json.dumps(result,ensure_ascii=False))

    def test_stdio_requires_explicit_config_and_emits_only_protocol(self):
        import sys
        result=run_utf8([sys.executable,str(ROOT/'scripts/memory-mcp-server.py')],capture_output=True,timeout=10)
        self.assertNotEqual(result.returncode,0);self.assertEqual(result.stdout,'')
        with tempfile.TemporaryDirectory() as directory:
            file=Path(directory)/'synthetic.json'
            file.write_text(json.dumps({'baseUrl':'http://127.0.0.1:1','scope':api.SCOPE,'subjectIds':['project:demo'],'tokenEnv':'SYNTHETIC_MCP_TOKEN'}),encoding='utf-8')
            result=run_utf8([sys.executable,str(ROOT/'scripts/memory-mcp-server.py'),'--config',str(file),'--audit',str(Path(directory)/'audit.jsonl')],
                input='{"jsonrpc":"2.0","id":1,"method":"initialize"}\n{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
                env={**os.environ,'SYNTHETIC_MCP_TOKEN':'synthetic'},capture_output=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(len([json.loads(line) for line in result.stdout.splitlines()]),2)
        source=(ROOT/'scripts/memory-mcp-server.py').read_text(encoding='utf-8')
        self.assertNotIn('sqlite3',source);self.assertNotIn('platform/state',source)

    def test_read_guard_is_explicit_and_preserves_callers_transaction(self):
        source=(ROOT/'core/memory/MemoryStore.py').read_text(encoding='utf-8')
        tree=ast.parse(source)
        guarded=[node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and any(isinstance(d,ast.Name) and d.id=='read_guard' for d in node.decorator_list)]
        self.assertEqual(len(guarded),12)
        self.assertNotIn('setattr(MemoryStore',source)
        with tempfile.TemporaryDirectory() as directory:
            store=MemoryStore(Path(directory)/'synthetic.sqlite3')
            try:
                store._db.execute("INSERT INTO scopes(account,chat,generation) VALUES(?,?,0)",('a'*64,'cli:test'))
                with self.assertRaises(ValueError):store.revalidate({'accountScope':'a'*64,'chatKey':'cli:test','memoryIds':42,'expectedGeneration':0})
                self.assertTrue(store._db.in_transaction)
                self.assertEqual(store._db.execute('SELECT count(*) FROM scopes').fetchone()[0],1)
            finally:store.close()

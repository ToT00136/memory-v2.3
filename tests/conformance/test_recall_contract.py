from __future__ import annotations
import json,sys,tempfile,threading,unittest,urllib.request,urllib.error,importlib.util
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from core.memory import MemoryStore as StoreModule
from core.memory import MemoryRecall as RecallModule

A='a'*64;P='c'*64;CHAT='wechat:private:99123401';NOW=1793188800000

class RecallContractTests(unittest.TestCase):
 def setUp(self):
  parent=ROOT/'tests/conformance/output/workspaces';parent.mkdir(parents=True,exist_ok=True)
  self.tmp=tempfile.TemporaryDirectory(dir=parent);self.clock=NOW
  self.store=MemoryStore(Path(self.tmp.name)/'memory.db',now=lambda:self.clock)
  self.serial=0
 def tearDown(self):self.store.close();self.tmp.cleanup()
 @property
 def scope(self):return {'accountScope':A,'chatKey':CHAT}
 def item(self,n,content):
  sid=f'{n:064x}'
  return {'subjectId':P,'subject':'实验成员','kind':'event','slot':'project_event','topicKey':'星河项目','content':content,'claimText':content,'importance':.8,'confidence':.95,'sourceIds':[sid],'sourceRecords':[{'subjectId':P,'sourceId':sid,'text':content,'observedAt':self.clock}]}
 def remember(self,n,content):
  self.serial+=1;item=self.item(n,content);records=item.pop('sourceRecords');result=self.store.remember({**self.scope,'requestId':f'recall-contract-{n}','expectedGeneration':self.store.stats(self.scope)['generation'],'items':[item],'sourceRecords':records})
  self.assertTrue(result['ok'],result);return result['memoryIds'][0]
 def test_t1_stale_generation(self):
  self.remember(1,'星河项目过期围栏事实')
  result=self.store.recall({**self.scope,'query':'星河项目过期围栏事实','limit':8,'expectedGeneration':999})
  self.observation=result
  self.assertIs(result.get('stale'),True,result);self.assertEqual(result['items'],[])
 def test_t2_current_generation_matches_unfenced_items_byte_for_byte(self):
  self.remember(2,'星河项目当前代际事实')
  plain=self.store.recall({**self.scope,'query':'星河项目当前代际事实','limit':8})
  fenced=self.store.recall({**self.scope,'query':'星河项目当前代际事实','limit':8,'expectedGeneration':0})
  self.assertEqual(json.dumps(fenced['items'],ensure_ascii=False,separators=(',',':')),json.dumps(plain['items'],ensure_ascii=False,separators=(',',':')))
  spec=importlib.util.spec_from_file_location('recall_before_contract',ROOT/'tests/conformance/output/recall-before.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
  before=module.MemoryStore.recall(self.store,{**self.scope,'query':'星河项目当前代际事实','limit':8})
  # Later rounds add fields (perspective, provenance). Old fields must stay byte-identical; additions are allowed.
  projected=[{k:item[k] for k in old if k in item} for old,item in zip(before['items'],fenced['items'])]
  self.assertEqual(len(before['items']),len(fenced['items']))
  self.assertEqual(json.dumps(before['items'],ensure_ascii=False,separators=(',',':')).encode(),json.dumps(projected,ensure_ascii=False,separators=(',',':')).encode())
  self.observation={'beforeItems':before['items'],'unfencedItems':plain['items'],'fencedItems':fenced['items'],'itemsByteEqual':True}
 def test_invalid_expected_generation_is_not_silently_accepted(self):
  for value in [-1,True,None,'0']:
   with self.subTest(value=value),self.assertRaises(ValueError):
    self.store.recall({**self.scope,'query':'星河项目','expectedGeneration':value})
  self.observation={'rejectedValues':[-1,True,None,'0'],'exception':'ValueError'}
 def test_t3_return_limit_exact_and_truncated(self):
  for n in range(3,7):self.remember(n,f'星河项目预算候选 {n}')
  exact=self.store.recall({**self.scope,'query':'星河项目预算候选','limit':4,'expectedGeneration':0})
  more=self.remember(7,'星河项目预算候选 overflow')
  over=self.store.recall({**self.scope,'query':'星河项目预算候选','limit':4,'expectedGeneration':0})
  self.assertEqual(len(exact['items']),4,exact)
  self.assertIs(exact.get('budgetExhausted'),False,exact)
  self.assertEqual(exact.get('budgetStage'),'store_return_limit',exact)
  self.assertEqual(len(over['items']),4,over)
  self.assertIs(over.get('budgetExhausted'),True,over)
  self.assertEqual(over.get('budgetStage'),'store_return_limit',over)
  self.observation={'exact':exact,'limitPlusOne':over}
 def test_t5_empty_result_is_unexhausted(self):
  result=self.store.recall({**self.scope,'query':'完全无关的查询串','limit':8,'expectedGeneration':0})
  self.assertEqual(result.get('items'),[],result)
  self.assertIs(result.get('budgetExhausted'),False,result)
  self.assertEqual(result.get('budgetStage'),'store_return_limit',result)
  self.observation=result
 def test_t6_reentrant_generation_change_is_simulated(self):
  mid=self.remember(8,'星河项目重入代际测试')
  from core.memory.TextIndex import scoped_lexical_ranks as lexical
  fault={'simulated':True,'kind':'reentrant forget during scoped lexical ranking'}
  def forget_during_rank(*args,**kwargs):
   self.store.forget({**self.scope,'memoryId':mid});return lexical(*args,**kwargs)
  with patch.object(RecallModule,'scoped_lexical_ranks',side_effect=forget_during_rank):
   result=self.store.recall({**self.scope,'query':'星河项目重入代际测试','limit':8,'expectedGeneration':0})
  self.assertIs(result.get('stale'),True,result);self.assertEqual(result.get('items'),[])
  self.assertTrue(fault['simulated'],fault)
  self.simulated_fault_result={'fault':fault,'response':result}

class RecallHTTPContractTests(unittest.TestCase):
 def setUp(self):
  parent=ROOT/'tests/conformance/output/workspaces';parent.mkdir(parents=True,exist_ok=True);self.tmp=tempfile.TemporaryDirectory(dir=parent);root=Path(self.tmp.name)
  (root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
  (root/'config/wechatagent.json').write_text(json.dumps({'memory':{'enabled':True,'embedding':{'backend':'lexical'},'reranker':{'enabled':False},'organization':{'enabled':False},'retrieval':{'enabled':True},'journal':{'enabled':False}},'wechat':{'whitelist':{'private':[99123401],'groups':[]}}}),encoding='utf-8')
  (root/'state/weflow/active-account.json').write_text(json.dumps({'id':A}),encoding='utf-8')
  from services.MemoryService import MemoryApplication,ThreadingHTTPServer,Handler
  from core.memory.MemoryPipeline import MemoryPipeline
  self.app=MemoryApplication(root);self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.app=self.app;self.server.daemon_threads=True
  self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.url=f'http://127.0.0.1:{self.server.server_port}';self.pipeline_cls=MemoryPipeline;self.mid=None
 def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join();self.app.close();self.tmp.cleanup()
 def rpc(self,path,data):
  req=urllib.request.Request(self.url+path,json.dumps({**self.scope,**data}).encode(),{'Authorization':'Bearer '+self.app.token,'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(req,timeout=5) as r:return r.status,json.load(r)
  except urllib.error.HTTPError as e:return e.code,json.loads(e.read())
 @property
 def scope(self):return {'accountScope':A,'chatKey':CHAT}
 def test_t4_pipeline_second_path_stale_is_http_200_and_explicit(self):
  # A source-less event is deliberately outside the initial profile/record filter.
  content='用户喜欢星河项目方案'
  status,w=self.rpc('/remember',{'requestId':'http-fence-seed','expectedGeneration':0,'items':[{'subjectId':P,'subject':'实验成员','kind':'event','slot':'project_event','content':content,'importance':.8,'confidence':.95,'sourceIds':['e'*64]}]})
  self.assertEqual(status,200,w);self.mid=w['memoryIds'][0]
  store=self.app.store;original=store.recall;calls=[]
  def before_native_recall(body):
   if len(calls)==1:store.forget({**self.scope,'memoryId':self.mid})
   result=original(body)
   calls.append({'expectedGeneration':body.get('expectedGeneration'),'types':body.get('types'),'response':result})
   return result
  with patch.object(store,'recall',side_effect=before_native_recall):
   status,result=self.rpc('/recall',{'query':content,'subjectIds':[P]})
  self.assertEqual(len(calls),2,calls)
  self.assertTrue(calls[0]['types'],calls)
  self.assertEqual(calls[0]['response']['items'],[])
  self.assertIsNone(calls[1]['types'])
  self.assertEqual(calls[1]['expectedGeneration'],0)
  self.assertIs(calls[1]['response'].get('stale'),True,calls)
  self.assertEqual(status,200,result);self.assertIs(result.get('stale'),True,result);self.assertEqual(result.get('items'),[],result)
  self.simulated_http_fault={'simulated':True,'injected':'forget immediately before native recall fallback call #2','calls':calls,'status':status,'result':result}
 def test_http_does_not_yet_honor_direct_expected_generation_field(self):
  status,result=self.rpc('/recall',{'query':'星河项目 HTTP代际复核','subjectIds':[P],'expectedGeneration':999})
  self.assertEqual(status,200,result)
  # This assertion records the current HTTP passthrough gap; it does not require service changes.
  self.assertIsNot(result.get('stale'),True)
  self.http_direct_expected_observation={'requestExpectedGeneration':999,'status':status,'stale':result.get('stale'),'honored':result.get('stale') is True,'scope':'unchanged service boundary'}

if __name__=='__main__':unittest.main(verbosity=2)

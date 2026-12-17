"""Opt-in observations through the real isolated HTTP handler; no model calls."""
import json,sys,sqlite3,unittest,threading
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_memory_context_api as fixture
from core.memory.RecallDiagnostics import begin,end,record,snapshot,rank
from core.memory.TextIndex import scoped_lexical_ranks

class RequestDiagnosticsTests(fixture.ContextApiTests):
 def query(self,text='Go 编程',**extra):
  return self.rpc('/recall',{'subjectIds':[fixture.P],'query':text,**extra})
 def memory_config(self,**values):
  p=self.app.config_file;cfg=json.loads(p.read_text(encoding='utf-8-sig'));cfg['memory'].update(values);p.write_text(json.dumps(cfg),encoding='utf-8');self.app.policy(fixture.A,fixture.CHAT);self.app._refresh_store()
 def test_opt_in_only_adds_sibling_and_preserves_sql_order_candidates_and_old_diagnostics(self):
  self.put(1,'正在学习 Go 编程');self.app.store.now=lambda:1790000000000
  self.query() # Warm SQLite's FTS internals before comparing identical requests.
  def run(**flags):
   statements=[];self.app.store._db.set_trace_callback(statements.append)
   try:code,response=self.query(**flags)
   finally:self.app.store._db.set_trace_callback(None)
   self.assertEqual(code,200,response);return response,statements
  before,sql0=run();off,sql1=run(includeDiagnostics=False);on,sql2=run(includeDiagnostics=True)
  self.assertNotIn('recallDiagnostics',before);self.assertNotIn('recallDiagnostics',off)
  diagnostic=on.pop('recallDiagnostics');self.assertEqual(before,off);self.assertEqual(before,on)
  self.assertEqual(sql0,sql1);self.assertEqual(sql0,sql2);self.assertEqual(diagnostic['noMatch'],False)
 def test_completed_zero_match_and_planner_skip_are_distinct(self):
  self.put(1,'正在学习 Go 编程')
  code,r=self.query('不存在的火星航线',includeDiagnostics=True);self.assertEqual(code,200);self.assertEqual(r['items'],[]);self.assertIs(r['recallDiagnostics']['noMatch'],True)
  code,r=self.query('你好',includeDiagnostics=True);self.assertEqual(r['recallDiagnostics']['execution'],'not_run');self.assertIsNone(r['recallDiagnostics']['noMatch'])
 def test_missing_dense_can_fall_back_with_or_without_a_lexical_match(self):
  self.put(1,'正在学习 Go 编程');self.memory_config(embedding={'backend':'onnx','modelDir':str(self.app.root/'absent-model'),'vendorDir':''})
  for text,matched in [('Go 编程',True),('不存在的火星航线',False)]:
   code,r=self.query(text,includeDiagnostics=True);self.assertEqual(code,200);d=r['recallDiagnostics'];self.assertIs(d['degraded'],True);self.assertEqual(bool(r['items']),matched)
   self.assertTrue(any(x['stage']=='dense' and x['status']=='unavailable' for x in d['steps']))
   self.assertIs(d['noMatch'],False if matched else None)
 def test_fts_error_records_the_real_token_fallback_without_changing_result(self):
  self.put(1,'正在学习 Go 编程');code,before=self.query();self.assertEqual(code,200)
  import core.memory.MemoryRecall as recall_module
  original=recall_module.scoped_lexical_ranks
  class FailingFts:
   def __init__(self,db):self.db=db
   def execute(self,sql,args=()):
    if 'memory_fts MATCH' in sql:raise sqlite3.OperationalError('synthetic FTS unavailable')
    return self.db.execute(sql,args)
  with patch.object(recall_module,'scoped_lexical_ranks',side_effect=lambda db,*args,**kw:original(FailingFts(db),*args,**kw)):
   code,after=self.query(includeDiagnostics=True)
  self.assertEqual(code,200);self.assertEqual([x['id'] for x in before['items']],[x['id'] for x in after['items']]);d=after['recallDiagnostics'];self.assertIs(d['degraded'],True)
  self.assertTrue(any(x['reason']=='fts_error_token_fallback' for x in d['steps']))
 def test_exception_is_not_a_successful_empty_result_and_next_request_is_clean(self):
  with patch.object(self.app.pipeline,'recall',side_effect=RuntimeError('SECRET-other-account-body')):
   code,r=self.query(includeDiagnostics=True)
  self.assertEqual(code,500);self.assertEqual(r['recallDiagnostics']['execution'],'failed');self.assertIsNone(r['recallDiagnostics']['noMatch']);self.assertNotIn('SECRET',json.dumps(r))
  code,r=self.query(includeDiagnostics=True);self.assertEqual(code,200);self.assertFalse(any(x['status']=='failed' for x in r['recallDiagnostics']['steps']))
  self.assertNotIn('recallDiagnostics',self.query()[1])
 def test_source_revocation_during_validation_is_not_reported_as_no_match(self):
  self.put(1,'正在学习 Go 编程');self.put(2,'另一个成员正在学习 Go 编程',subject=fixture.Q)
  store=self.app.store;original=store.revalidate;once=[False]
  def revoke(body):
   if not once[0]:
    once[0]=True
    with store._lock:store._db.execute('DELETE FROM sources WHERE account=? AND chat=? AND subject_id=?',(fixture.A,fixture.CHAT,fixture.P));store._db.commit()
   return original(body)
  with patch.object(store,'revalidate',side_effect=revoke):code,r=self.query(includeDiagnostics=True)
  self.assertEqual(code,200);self.assertEqual(r['items'],[]);d=r['recallDiagnostics'];self.assertIs(d['validationRejected'],True);self.assertIsNone(d['noMatch']);self.assertNotIn(fixture.Q,json.dumps(d))
  self.assertTrue(any(x.get('droppedCount',0)>0 and x['stage']=='validation' for x in d['steps']))
 def test_generation_race_remains_stale_without_claiming_a_match(self):
  self.put(1,'正在学习 Go 编程');store=self.app.store;original=store.revalidate;once=[False]
  def forget(body):
   if not once[0]:once[0]=True;store.forget({'accountScope':fixture.A,'chatKey':fixture.CHAT,'subjectId':fixture.P})
   return original(body)
  with patch.object(store,'revalidate',side_effect=forget):code,r=self.query(includeDiagnostics=True)
  self.assertEqual(code,200);self.assertTrue(r['stale']);self.assertEqual(r['items'],[]);self.assertIsNone(r['recallDiagnostics']['noMatch']);self.assertIs(r['recallDiagnostics']['validationRejected'],True)
 def test_store_truncation_survives_pipeline_and_service_projection(self):
  self.put(1,'正在学习 Go 编程');self.put(2,'使用 Go 开发工具',slot='work')
  self.memory_config(retrieval={'enabled':True,'candidateLimit':1,'implicitLimit':1,'explicitLimit':1,'contextLimit':1,'evidenceLimit':0,'evidenceChars':0,'minRerankScore':.05})
  code,r=self.query('Go',includeDiagnostics=True);self.assertEqual(code,200);self.assertEqual(len(r['items']),1);d=r['recallDiagnostics'];self.assertIs(d['budgetExhausted'],True)
  self.assertTrue(any(x['stage']=='store' and x.get('budgetExhausted') is True for x in d['steps']))
 def test_rerank_calls_order_scores_and_response_are_unchanged_by_observation(self):
  self.put(1,'正在学习 Go 编程');self.app.store.now=lambda:1790000000000
  self.memory_config(reranker={'enabled':True,'modelDir':'','vendorDir':''})
  class Ranker:
   def __init__(self):self.calls=[]
   def rank(self,query,items,**budget):
    self.calls.append((query,[x['id'] for x in items],budget));return {'status':'reranked','elapsedMs':0,'model':'deterministic-test','items':[{**x,'rerankScore':.99} for x in items]}
   def dispose(self):pass
  ranker=Ranker();self.app.pipeline.reranker=ranker
  with patch.object(self.app.pipeline,'configure',return_value=None):
   self.query();ranker.calls.clear();code,off=self.query();self.assertEqual(code,200);code,on=self.query(includeDiagnostics=True);self.assertEqual(code,200)
  d=on.pop('recallDiagnostics');self.assertEqual(on,off);self.assertEqual(len(ranker.calls),2);self.assertEqual(ranker.calls[0],ranker.calls[1]);self.assertTrue(any(x['stage']=='rerank' and x['status']=='reranked' for x in d['steps']))
 def test_scope_denial_and_foreign_member_do_not_expose_diagnostic_contents(self):
  self.put(1,'仅其他成员知道的秘密',subject=fixture.Q)
  code,r=self.query('秘密',includeDiagnostics=True);self.assertEqual(code,200);self.assertEqual(r['items'],[]);encoded=json.dumps(r['recallDiagnostics'],ensure_ascii=False)
  self.assertNotIn('秘密',encoded);self.assertNotIn(fixture.Q,encoded);self.assertNotIn(fixture.A,encoded)
  code,r=self.query(accountScope='f'*64,includeDiagnostics=True);self.assertEqual(code,403);self.assertEqual(r['recallDiagnostics']['execution'],'failed')
 def test_observation_does_not_write_and_contains_no_text_ids_or_fake_timing(self):
  self.put(1,'正在学习 Go 编程');store=self.app.store;before=store._db.total_changes
  code,r=self.query(includeDiagnostics=True);self.assertEqual(code,200);self.assertEqual(store._db.total_changes,before)
  d=r['recallDiagnostics'];self.assertLessEqual(len(d['steps']),64)
  for step in d['steps']:
   self.assertTrue(set(step)<={'stage','status','reason','inputCount','outputCount','droppedCount','degraded','validationRejected','budgetExhausted'})
  self.assertNotIn('Go',json.dumps(d));self.assertNotIn('elapsedMs',json.dumps(d))

class ObservationUnitTests(unittest.TestCase):
 def test_malformed_observed_status_is_unknown_without_changing_control_flow(self):
  rank({'not':'a status'},1,1)
  state,token=begin()
  try:
   rank({'not':'a status'},1,1);d=snapshot(state,{'items':[]});self.assertEqual(d['steps'][0]['status'],'unknown');self.assertIsNone(d['budgetExhausted'])
  finally:end(token)
 def test_contexts_are_thread_local_bounded_and_reset(self):
  barrier=threading.Barrier(2)
  def run(count):
   state,token=begin()
   try:
    record('store','completed',outputCount=count,budgetExhausted=False);barrier.wait();return snapshot(state,{'items':[]})
   finally:end(token)
  with ThreadPoolExecutor(max_workers=2) as pool:answers=list(pool.map(run,[1,2]))
  self.assertEqual([x['steps'][0]['outputCount'] for x in answers],[1,2])
  state,token=begin()
  try:
   for _ in range(70):record('store','completed',budgetExhausted=False)
   r=snapshot(state,{'items':[]});self.assertEqual(len(r['steps']),64);self.assertTrue(r['traceTruncated']);self.assertIsNone(r['noMatch']);self.assertIsNone(r['budgetExhausted'])
  finally:end(token)
 def test_exact_fts_cap_is_unknown_not_asserted_truncation(self):
  class Query:
   def fetchall(self):return [{'rowid':i} for i in range(200)]
  class Db:
   def execute(self,*args):return Query()
  state,token=begin()
  try:
   scoped_lexical_ranks(Db(),'abc','a','b',False,False,None,[],True)
   d=snapshot(state,{'items':[]});self.assertIsNone(d['budgetExhausted']);self.assertIsNone(d['steps'][0]['budgetExhausted'])
  finally:end(token)
 def test_stale_items_never_turn_unknown_into_a_positive_match(self):
  state,token=begin()
  try:self.assertIsNone(snapshot(state,{'stale':True,'items':[{'id':'old'}]})['noMatch'])
  finally:end(token)

if __name__=='__main__':unittest.main(verbosity=2)

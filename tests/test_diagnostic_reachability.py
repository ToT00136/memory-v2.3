"""R6/R7 through the real Handler, with isolated data and a gated fake scorer."""
import json,sys,threading,unittest
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
import test_memory_context_api as fixture
from core.memory.MemoryRerank import BudgetedReranker

class DiagnosticReachabilityTests(unittest.TestCase):
 setUp=fixture.ContextApiTests.setUp
 tearDown=fixture.ContextApiTests.tearDown
 rpc=fixture.ContextApiTests.rpc
 put=fixture.ContextApiTests.put

 def test_r6_real_timeout_is_a_time_budget_not_a_quantity_cut(self):
  mid=self.put(1,'正在学习 Go 编程');self.app.store.now=lambda:1790000000000
  p=self.app.config_file;cfg=json.loads(p.read_text(encoding='utf-8-sig'));cfg['memory']['reranker']={'enabled':True,'modelDir':'','vendorDir':'','budgetMs':200,'maxCandidates':8};p.write_text(json.dumps(cfg),encoding='utf-8');self.app.policy(fixture.A,fixture.CHAT);self.app._refresh_store();self.app.store.now=lambda:1790000000000
  class GatedModel:
   name='test-gated-scorer'
   def __init__(self):self.started=threading.Event();self.release=threading.Event();self.calls=0
   def score_pairs(self,query,documents):
    self.calls+=1;self.started.set()
    if not self.release.wait(3):raise RuntimeError('test scorer was not released')
    return [.9]*len(documents)
  def run(enabled):
   model=GatedModel();ranker=BudgetedReranker(model);self.app.pipeline.reranker=ranker
   try:
    with patch.object(self.app.pipeline,'configure',return_value=None):
     code,r=self.rpc('/recall',{'subjectIds':[fixture.P],'query':'Go 编程','includeDiagnostics':enabled})
    self.assertEqual(code,200,r);self.assertTrue(model.started.is_set());self.assertEqual(model.calls,1)
    self.assertEqual(r['retrieval']['reranker']['status'],'timeout_fallback')
    self.assertEqual([x['id'] for x in r['items']],[mid]);return r
   finally:model.release.set();ranker.dispose()
  off,on=run(False),run(True);d=on.pop('recallDiagnostics')
  self.assertEqual(on['items'],off['items']);self.assertEqual(on['plan'],off['plan']);self.assertEqual(on['diagnostics'],off['diagnostics'])
  self.assertIs(d['degraded'],True);self.assertIs(d['budgetExhausted'],True);self.assertIs(d['noMatch'],False)
  rank_steps=[x for x in d['steps'] if x['stage']=='rerank'];self.assertEqual(len(rank_steps),1);self.assertEqual(rank_steps[0]['status'],'timeout_fallback');self.assertEqual(rank_steps[0]['inputCount'],1);self.assertEqual(rank_steps[0]['outputCount'],1);self.assertIs(rank_steps[0]['budgetExhausted'],True)
  count_stages=[x for x in d['steps'] if x['stage'] in {'store','pipeline'}];self.assertTrue(count_stages);self.assertTrue(all(x.get('budgetExhausted') is False for x in count_stages));self.assertTrue(all(x['inputCount']==x['outputCount']==1 for x in count_stages))
  print('R6 reachable: timeout_fallback; time budget exhausted; candidate/return count unchanged (1 -> 1).')

 def test_r7_zero_authorized_candidates_needs_no_id_validation(self):
  self.put(1,'另一成员正在学习 Go 编程',subject=fixture.Q)
  request={'subjectIds':[fixture.P],'query':'Go 编程'}
  with patch.object(self.app.store,'revalidate',wraps=self.app.store.revalidate) as validate:
   code,off=self.rpc('/recall',request);self.assertEqual(code,200);code,on=self.rpc('/recall',{**request,'includeDiagnostics':True});self.assertEqual(code,200);self.assertEqual(validate.call_count,0)
  d=on.pop('recallDiagnostics');self.assertEqual(on,off);self.assertEqual(on['items'],[])
  self.assertEqual(d['execution'],'completed');self.assertIs(d['noMatch'],True);self.assertIs(d['budgetExhausted'],False);self.assertIsNone(d['validationRejected']);self.assertFalse(any(x['stage']=='validation' for x in d['steps']))
  store_steps=[x for x in d['steps'] if x['stage']=='store'];self.assertTrue(store_steps);self.assertTrue(all(x['status']=='completed' and x['inputCount']==x['outputCount']==0 for x in store_steps))
  self.assertNotIn(fixture.Q,json.dumps(d));self.assertNotIn('Go',json.dumps(d));print('R7 reachable: exact authorized scope returned 0 candidates; 0 revalidations; noMatch=true; validationRejected=null (not run).')

if __name__=='__main__':unittest.main(verbosity=2)

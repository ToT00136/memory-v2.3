"""Synthetic source revocation integration checks; no models or real state."""
import http.client,json,sqlite3,sys,tempfile,threading,unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from growth_protocol_fixture import verifier,signed,managed,grant,selected
from core.memory.GrowthMemory import GrowthMemory,migrate,H
from core.memory.WriteJournal import WriteJournal
from services.MemoryService import MemoryApplication,Handler
A,S,C='a'*64,'b'*64,'wechat:private:123'
MODEL,TOOL=H('synthetic-model'),H('wechat_file_receive@local-tool-boundary-v2')
class SourceRevocationTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix='source-revoke-');self.path=Path(self.tmp.name)/'memory.sqlite3';self.at=1761609600000
  self.store=MemoryStore(':memory:',now=lambda:self.at,trusted_execution=verifier(lambda:self.at));self.store.stats(self.body());migrate(self.store,synthetic=True);self.g=GrowthMemory(self.store)
  if self._testMethodName=='test_self_shared_user_and_inheritance_propagate':managed(self,C)
 def tearDown(self):self.store.close();self.tmp.cleanup()
 def body(self,**kw):return {'accountScope':A,'chatKey':C,'subjectIds':[S],**kw}
 def gen(self):return self.store.stats(self.body())['generation']
 def fact(self,n=1,sources=None,content='用户偏好简洁回复'):
  sources=sources or [H('source-'+str(n))];text='我平时喜欢简洁回复。'
  result=self.store.remember(self.body(requestId='fact-'+str(n),expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'preference','slot':'reply_style','content':content,'claimText':text,'sourceIds':sources,'confidence':.9}],sourceRecords=[{'subjectId':S,'sourceId':src,'text':text,'observedAt':self.at,'role':'user'} for src in sources]))
  return result['memoryIds'][0],sources[0]
 def revoke(self,src):return self.store.revoke_source(self.body(subjectId=S,sourceId=src,expectedGeneration=self.gen()))
 def select(self,logical=None):return selected(self,self.body(query='关于我的回复习惯，我们一起接收文件，你能接收文件吗',expectedGeneration=self.gen(),logicalId=logical or H(A+'\0assistant'),modelKey=MODEL,toolIds=[TOOL]))
 def execution(self,src):
  body=self.body(logicalId=self.p.logical if hasattr(self,'p') else H(A+'\0assistant'),type='user_turn',expectedGeneration=self.gen(),sourceIds=[src],batchId=H('batch-'+src),observedAt=self.at);self.g.ingest(body)
  request={**body,'type':'execution','execution':{'capability':'file_receive','outcome':'success','executorId':H('executor'),'executionId':H('execution-'+src),'modelKey':MODEL,'toolId':TOOL,'adapter':'local-tool-boundary-v2','independent':True,'influencedBy':[]}}
  if hasattr(self,'i'):self.i.register_executor(self.body(logicalId=self.p.logical,executorId=request['execution']['executorId']))
  return self.g.ingest(signed(request,self.at))
 def job(self,src,request='job'):
  text='我平时喜欢简洁回复。'
  return self.body(requestId=request,sourceIds=[src],expectedGeneration=self.gen(),observations=[{'subjectId':S,'subject':'用户','sourceId':src,'at':self.at,'text':text,'sourceText':text}])
 def test_erases_source_facts_evidence_and_search(self):
  mid,src=self.fact();self.assertTrue(self.select()['items']);self.store._vector_cache['test']=True
  result=self.revoke(src);self.assertEqual(result['forgotten'],1);self.assertEqual(result['memoryIds'],[mid]);self.assertEqual(self.store._vector_cache,{})
  for table in ['memories','sources','source_records','memory_claims','memory_time','episode_facts']:
   self.assertEqual(self.store._db.execute('SELECT count(*) FROM '+table).fetchone()[0],0,table)
  self.assertEqual(self.select()['items'],[]);self.assertEqual(self.store.recall(self.body(query='简洁回复'))['items'],[])
  self.assertEqual(self.store._db.execute('PRAGMA foreign_key_check').fetchall(),[])
 def test_absent_source_fence_idempotent_with_old_generation(self):
  src=H('not-materialized');self.assertEqual(self.revoke(src)['generation'],1)
  result=self.store.revoke_source(self.body(subjectId=S,sourceId=src,expectedGeneration=0))
  self.assertTrue(result['alreadyRevoked']);self.assertEqual(result['generation'],1)
  self.assertEqual(self.store._db.execute("SELECT count(*) FROM audit_events WHERE event='source_revoked'").fetchone()[0],1)
 def test_existing_incidental_tombstone_does_not_skip_explicit_cleanup(self):
  mid,src=self.fact();self.store._db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(A,C,S,src,self.at,0));self.store._db.commit()
  result=self.revoke(src);self.assertFalse(result['alreadyRevoked']);self.assertEqual(result['forgotten'],1)
  self.assertIsNone(self.store._db.execute('SELECT id FROM memories WHERE id=?',(mid,)).fetchone())
 def test_invalid_and_stale_requests_do_not_mutate(self):
  src=H('stale');result=self.store.revoke_source(self.body(subjectId=S,sourceId=src,expectedGeneration=3))
  self.assertTrue(result['stale']);self.assertFalse(result['sourceRevoked'])
  for change in [{'subjectId':'bad'},{'sourceId':'bad'},{'expectedGeneration':True}]:
   with self.assertRaises(ValueError):self.store.revoke_source({**self.body(subjectId=S,sourceId=src,expectedGeneration=0),**change})
  self.assertEqual(self.gen(),0);self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_record_tombstones').fetchone()[0],0)
 def test_restart_and_current_generation_replay(self):
  _,src=self.fact();self.revoke(src);fresh=MemoryStore(':memory:',now=lambda:self.at,trusted_execution=verifier(lambda:self.at));self.store._db.backup(fresh._db);self.store.close();self.store=fresh;self.g=GrowthMemory(self.store)
  result=self.store.remember(self.body(requestId='replay-new',expectedGeneration=1,items=[{'subjectId':S,'subject':'用户','kind':'fact','content':'用户偏好简洁回复','sourceIds':[src]}],sourceRecords=[{'subjectId':S,'sourceId':src,'text':'我平时喜欢简洁回复。','observedAt':self.at}]))
  self.assertEqual(result['stored'],0);self.assertEqual(result['sourceRecordsStored'],0);self.assertEqual(result['sourceRecordsSkippedRevoked'],1)
  self.assertEqual(self.store.source_status(self.body(subjectId=S,sourceIds=[src]))['revokedSourceIds'],[src])
 def test_late_remember_cannot_commit(self):
  src=H('late');entered,release=threading.Event(),threading.Event();original=self.store._encode;out=[];errors=[]
  def blocked(texts):
   entered.set()
   if not release.wait(5):raise RuntimeError('test release timed out')
   return original(texts)
  self.store._encode=blocked
  def worker():
   try:out.append(self.store.remember(self.body(requestId='late',expectedGeneration=0,items=[{'subjectId':S,'subject':'用户','kind':'fact','content':'用户偏好简洁回复','sourceIds':[src]}])))
   except Exception as error:errors.append(error)
  thread=threading.Thread(target=worker);thread.start();self.assertTrue(entered.wait(5))
  try:self.revoke(src)
  finally:release.set();thread.join(5)
  self.assertFalse(thread.is_alive());self.assertEqual(errors,[]);self.assertTrue(out[0]['stale']);self.assertEqual(self.store.stats(self.body())['total'],0)
 def test_cached_fact_and_growth_validation_become_stale(self):
  mid,src=self.fact();prior=self.select();self.revoke(src)
  checked=self.store.revalidate(self.body(memoryIds=[mid],expectedGeneration=0));self.assertTrue(checked['stale']);self.assertEqual(checked['items'],[])
  self.assertTrue(self.g.select(self.body(query='我的习惯',expectedGeneration=0,expectedRevision=prior['revision']))['stale'])
 def test_self_shared_user_and_inheritance_propagate(self):
  _,src=self.fact();self.execution(src);prior=self.select()
  self.assertTrue({'self','user','shared'}.issubset({r['family'] for r in self.g._heads(self.i.instance(A,C,self.p.logical)['namespace'],C,[S])}))
  claim=next(r for r in prior['items'] if r['predicate']=='capability.file_receive');target=H('next-logical')
  self.assertTrue(grant(self,self.body(fromLogicalId=H(A+'\0assistant'),logicalId=target,claimIds=[claim['id']]))['grantIds'])
  self.assertTrue(self.select(target)['items']);self.revoke(src);self.assertEqual(self.select()['items'],[]);self.assertEqual(self.select(target)['items'],[])
  with self.assertRaises(ValueError):self.execution(src)
 def test_typed_only_source_without_excerpt(self):
  src=H('typed-only');self.g.event(a=A,c=C,s=S,family='shared',kind='user_turn',predicate='task.participation',value=H('participation'),context='task:'+H('batch'),independence=src,at=self.at,meta={'sourceGeneration':0,'evidenceClass':'verified_participation_v1'},refs=[('',src,'','',0)])
  self.store._db.commit();self.revoke(src);self.assertEqual(self.store._db.execute('SELECT revoked FROM growth_events').fetchone()[0],1)
 def test_journal_payload_scrub_and_future_enqueue_blocked(self):
  journal=self.store.write_journal=WriteJournal(self.store);src=H('journal');pending=journal.enqueue(self.job(src));journal.claim(self.body(workerId='synthetic',leaseMs=30000));self.revoke(src)
  row=self.store._db.execute('SELECT status,payload,worker_id,lease_token,lease_until FROM memory_write_jobs WHERE job_id=?',(pending['jobId'],)).fetchone()
  self.assertEqual(tuple(row),('cancelled',None,None,None,None));count=self.store._db.execute('SELECT count(*) FROM memory_write_jobs').fetchone()[0]
  self.assertTrue(journal.enqueue(self.job(src,'new'))['sourceRevoked']);self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_write_jobs').fetchone()[0],count)
 def test_other_source_not_collaterally_tombstoned(self):
  target,other=H('target'),H('other');self.fact(sources=[target,other]);keep,_=self.fact(2,sources=[other],content='用户另有独立偏好');self.revoke(target)
  self.assertEqual(self.store.source_status(self.body(subjectId=S,sourceIds=[target,other]))['revokedSourceIds'],[target])
  self.assertIsNotNone(self.store._db.execute('SELECT id FROM memories WHERE id=?',(keep,)).fetchone());self.assertIsNotNone(self.store._db.execute('SELECT text FROM source_records WHERE source_id=?',(other,)).fetchone())
 def test_cross_scope_same_source_id_preserved(self):
  _,src=self.fact();other=self.body(accountScope='c'*64,chatKey='wechat:private:456',subjectId='d'*64)
  self.store.remember({**other,'requestId':'other','expectedGeneration':0,'items':[{'subjectId':'d'*64,'subject':'另一用户','kind':'fact','content':'另一用户喜欢详细回复','sourceIds':[src]}]});self.revoke(src)
  self.assertEqual(self.store.stats(other)['total'],1);self.assertEqual(self.store.source_status({**other,'sourceIds':[src]})['revokedSourceIds'],[])
 def test_corrupt_optional_review_does_not_veto_revoke(self):
  mid,src=self.fact();self.store._db.execute('INSERT INTO memory_reviews VALUES(?,?,?,?,?,?,?,?,?)',(H('review'),A,C,S,'{broken','{}',self.at,0,'pending'));self.store._db.commit()
  result=self.revoke(src);self.assertTrue(result['sourceRevoked']);self.assertTrue(result['derivedDegraded']);self.assertIsNone(self.store._db.execute('SELECT id FROM memories WHERE id=?',(mid,)).fetchone())
 def test_transaction_failure_rolls_back_all_canonical_state(self):
  mid,src=self.fact();self.store._db.execute("CREATE TRIGGER test_abort BEFORE INSERT ON audit_events WHEN NEW.event='source_revoked' BEGIN SELECT RAISE(ABORT,'synthetic fault'); END");self.store._db.commit()
  with self.assertRaises(sqlite3.IntegrityError):self.revoke(src)
  self.assertEqual(self.gen(),0);self.assertEqual(self.store.source_status(self.body(subjectId=S,sourceIds=[src]))['revokedSourceIds'],[]);self.assertIsNotNone(self.store._db.execute('SELECT id FROM memories WHERE id=?',(mid,)).fetchone())
 def test_mixed_batch_keeps_original_vector_alignment(self):
  import struct
  revoked,keep=H('vector-revoked'),H('vector-keep');self.revoke(revoked)
  self.store._encode=lambda texts:('synthetic-vectors',2,[[1.,0.],[0.,1.]])
  result=self.store.remember(self.body(requestId='mixed-vectors',expectedGeneration=1,items=[
   {'subjectId':S,'subject':'用户','kind':'fact','content':'用户已撤销的偏好','sourceIds':[revoked]},
   {'subjectId':S,'subject':'用户','kind':'fact','content':'用户仍保留的偏好','sourceIds':[keep]}]))
  self.assertEqual(result['stored'],1);self.assertEqual(result['sourceRecordsSkippedRevoked'],1)
  blob=self.store._db.execute('SELECT vector_blob FROM memories WHERE id=?',(result['memoryIds'][0],)).fetchone()[0]
  self.assertEqual(struct.unpack('<ff',blob),(0.,1.))
 def test_missing_optional_growth_tables_cannot_veto_canonical_revoke(self):
  for n,name in enumerate(['growth_refs','growth_edges','growth_versions','growth_events','growth_counters','growth_schema'],1):
   with self.subTest(table=name):
    mid,src=self.fact(n);self.store._db.execute('DROP TABLE '+name);self.store._db.commit()
    self.assertTrue(self.revoke(src)['sourceRevoked'])
    self.assertIsNone(self.store._db.execute('SELECT id FROM memories WHERE id=?',(mid,)).fetchone())
    self.assertEqual(self.store.source_status(self.body(subjectId=S,sourceIds=[src]))['revokedSourceIds'],[src])
 def test_restored_old_growth_refs_cannot_resurrect_revoked_source(self):
  _,src=self.fact();self.execution(src);self.assertTrue(self.select()['items'])
  sql=self.store._db.execute("SELECT sql FROM sqlite_master WHERE name='growth_refs'").fetchone()[0]
  refs=[tuple(r) for r in self.store._db.execute('SELECT * FROM growth_refs')]
  self.store._db.execute('DROP TABLE growth_refs');self.store._db.commit();self.revoke(src)
  self.store._db.execute(sql)
  self.store._db.executemany('INSERT INTO growth_refs VALUES(?,?,?,?,?,?)',refs);self.store._db.commit()
  self.assertEqual(self.select()['items'],[])
 def test_audit_has_only_ids_and_counts(self):
  _,src=self.fact();self.revoke(src);raw=self.store._db.execute("SELECT details FROM audit_events WHERE event='source_revoked'").fetchone()[0]
  self.assertNotIn('简洁',raw);self.assertEqual(set(json.loads(raw)),{'subjectId','sourceId','generation','forgotten'})
class SourceRevocationHttpTests(unittest.TestCase):
 def setUp(self):
  base=ROOT/'runtime/test-data';base.mkdir(parents=True,exist_ok=True)
  self.tmp=tempfile.TemporaryDirectory(prefix='source-revoke-http-',dir=base);root=Path(self.tmp.name);(root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
  (root/'state/weflow/active-account.json').write_text(json.dumps({'id':A}),encoding='utf-8')
  self.cfg={'memory':{'enabled':True},'wechat':{'whitelist':{'private':['123'],'groups':[]}}};self.config=root/'config/wechatagent.json';self.config.write_text(json.dumps(self.cfg),encoding='utf-8')
  self.app=MemoryApplication(root);self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.app=self.app;self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
 def tearDown(self):
  self.server.shutdown();self.server.server_close();self.thread.join(3);self.app.close();self.tmp.cleanup()
 def request(self,path='/v1/revoke-source',token=None,**kw):
  conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
  data={'accountScope':A,'chatKey':C,'subjectId':S,'sourceId':H('http-source'),'expectedGeneration':0,**kw}
  conn.request('POST',path,json.dumps(data),{'Authorization':'Bearer '+(self.app.token if token is None else token),'Content-Type':'application/json'})
  response=conn.getresponse();result=response.status,json.loads(response.read());conn.close();return result
 def test_forged_owner_cannot_replace_bearer(self):
  self.assertEqual(self.request(token='forged',owner=A,caller={'isOwner':True})[0],401);self.assertEqual(self.app.store.stats({'accountScope':A,'chatKey':C})['generation'],0)
 def test_active_account_whitelist_and_enable_policy(self):
  for change in [{'accountScope':'c'*64},{'chatKey':'wechat:private:456'}]:self.assertEqual(self.request(**change)[0],403)
  self.cfg['memory']['enabled']=False;self.config.write_text(json.dumps(self.cfg),encoding='utf-8');self.assertEqual(self.request()[0],403)
 def test_authenticated_revoke_and_status(self):
  status,result=self.request();self.assertEqual(status,200);self.assertTrue(result['sourceRevoked'])
  status,result=self.request('/v1/source-status',sourceIds=[H('http-source')]);self.assertEqual(status,200);self.assertEqual(result['revokedSourceIds'],[H('http-source')])
  self.assertEqual(self.request('/v1/source-status',token='forged',sourceIds=[H('http-source')])[0],401)
class SourceRevocationDispatchTests(SourceRevocationHttpTests):
 """Run the actual handler/auth/policy path in memory; never a wire assertion."""
 def setUp(self):
  base=ROOT/'runtime/test-data';base.mkdir(parents=True,exist_ok=True)
  self.tmp=tempfile.TemporaryDirectory(prefix='source-revoke-dispatch-',dir=base);root=Path(self.tmp.name)
  (root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
  (root/'state/weflow/active-account.json').write_text(json.dumps({'id':A}),encoding='utf-8')
  self.cfg={'memory':{'enabled':True},'wechat':{'whitelist':{'private':['123'],'groups':[]}}}
  self.config=root/'config/wechatagent.json';self.config.write_text(json.dumps(self.cfg),encoding='utf-8');self.app=MemoryApplication(root)
 def tearDown(self):self.app.close();self.tmp.cleanup()
 def request(self,path='/v1/revoke-source',token=None,**kw):
  from io import BytesIO
  from types import SimpleNamespace
  body={'accountScope':A,'chatKey':C,'subjectId':S,'sourceId':H('http-source'),'expectedGeneration':0,**kw}
  raw=json.dumps(body).encode();handler=Handler.__new__(Handler);handler.server=SimpleNamespace(app=self.app)
  handler.command='POST';handler.path=path;handler.headers={'Authorization':'Bearer '+(self.app.token if token is None else token),'Content-Length':str(len(raw))}
  handler.rfile=BytesIO(raw);handler.wfile=BytesIO();statuses=[]
  handler.send_response=lambda status:statuses.append(status);handler.send_header=lambda *args:None;handler.end_headers=lambda:None
  handler.dispatch_request()
  return statuses[-1],json.loads(handler.wfile.getvalue())
if __name__=='__main__':unittest.main()

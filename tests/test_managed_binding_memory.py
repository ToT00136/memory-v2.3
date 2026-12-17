"""Synthetic provider, RAM SQLite and pipe-only fake transport; no files/HTTP."""
import sys,json,hashlib,unittest,copy
from pathlib import Path
from types import SimpleNamespace
from io import BytesIO
from contextlib import contextmanager
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.MemoryService import Handler,ApiError
from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.IdentityConstitution import IdentityConstitution,TrustedPrincipal,IdentityDenied,migrate
from core.memory.ResidentIdentity import capture,physical_binding
H=lambda v:hashlib.sha256(v.encode()).hexdigest()
A='a'*64;S='b'*64;C='wechat:private:123'
class Provider:
 def __init__(self):self.logical=H('A');self.revision=0;self.after=None
 def selection_revision(self,**kw):return self.revision
 def switch(self,name):self.logical=H(name);self.revision+=1
 def resolve(self,*,account,chat,action):
  result=TrustedPrincipal(S,account,chat,self.logical,frozenset({'memory.use','identity.manage','identity.inherit'}),True)
  if self.after:self.after();self.after=None
  return result
class Fixture:
 def __init__(self,managed=True):
  self.p=Provider();self.s=MemoryStore(':memory:',trusted_identity=self.p);self.n=0
  if managed:
   migrate(self.s,synthetic=True);self.i=IdentityConstitution(self.s)
   for name in ['A','B']:self.i.provision(self.body(logicalId=H(name),core={'personaDigest':H('persona'),'identityDigest':H('core')}))
   self.seed('我现在学习 Rust');self.p.switch('B');self.seed('我现在学习 Go');self.p.switch('A')
  else:self.seed('我现在学习 Rust')
 def body(self,**kw):return {'accountScope':A,'chatKey':C,'subjectIds':[S],**kw}
 def gen(self):return self.s.stats(self.body())['generation']
 def seed(self,text,**kw):
  self.n+=1;src=H('source'+str(self.n));result=self.s.remember(self.body(requestId='r'+str(self.n),expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'preference','slot':'study_language','content':text,'sourceIds':[src],**kw}],sourceRecords=[{'subjectId':S,'sourceId':src,'text':text+'。','observedAt':self.s.now()}]));return result['memoryIds'][0],src
 def cold(self,**kw):
  # Literal corpus labels make retrieval deterministic; this tests bindings,
  # not whether a model/planner understands a generic language question.
  pipeline=MemoryPipeline(None)
  result=pipeline.recall(self.s,self.body(query='Rust Go Python',plan={'action':'recall','intent':'profile','types':['profile'],'candidateLimit':12,'limit':5},**kw),{'reranker':{'enabled':False}})
  pipeline.close();return result
 def hot(self,**kw):return self.s.working_set(self.body(expectedGeneration=self.gen(),coverageMode='resident_profile_v1',needKey='study_language',**kw))
 def dispatch(self,route,body):
  @contextmanager
  def lease():yield self.s
  def policy(a,c,**kw):
   if (a,c)!=(A,C):raise ApiError(403,'scope_denied')
   return {},{'enabled':True,'reranker':{'enabled':False},'growth':{'enabled':False}}
  pipeline=MemoryPipeline(None);app=SimpleNamespace(token='synthetic',policy=policy,store_lease=lease,_refresh_store=lambda:None,pipeline=pipeline,record_v4_request=lambda *a,**kw:None)
  handler=Handler.__new__(Handler);handler.server=SimpleNamespace(app=app);handler.command='POST';handler.path=route;raw=json.dumps(body).encode();handler.headers={'Authorization':'Bearer synthetic','Content-Length':str(len(raw))};handler.rfile=BytesIO(raw);handler.wfile=BytesIO();statuses=[];handler.send_response=lambda code:statuses.append(code);handler.send_header=lambda *a:None;handler.end_headers=lambda:None
  try:handler.dispatch_request();return statuses[-1],json.loads(handler.wfile.getvalue())
  finally:pipeline.close()
 def close(self):self.s.close()
class BindingTests(unittest.TestCase):
 def setUp(self):self.f=Fixture();self.addCleanup(self.f.close)
 def test_stable_managed_cold_and_hot_same_bindings(self):
  cold=self.f.cold();hot=self.f.hot();proof=cold['residentBindings']['study_language'];self.assertTrue(hot['coverage']['complete']);self.assertEqual(proof,hot['coverage']['admission']);self.assertEqual(proof['physicalScopeBinding'],physical_binding(A,C,[S],'study_language'))
 def test_same_generation_switch_changes_identity_not_physical_binding(self):
  old=self.f.cold();g=self.f.gen();self.f.p.switch('B');new=self.f.cold();self.assertEqual(g,self.f.gen());a=old['residentBindings']['study_language'];b=new['residentBindings']['study_language'];self.assertNotEqual(a['identityBinding'],b['identityBinding']);self.assertEqual(a['physicalScopeBinding'],b['physicalScopeBinding']);self.assertIn('Go',new['items'][0]['content'])
 def test_request_owner_namespace_revision_cannot_select_identity(self):
  plain=self.f.hot();forged=self.f.hot(owner=H('forged'),namespace=H('B'),revision=99,identityRevision=99);self.assertEqual(plain['coverage']['admission'],forged['coverage']['admission']);self.assertIn('Rust',forged['items'][0]['content'])
 def test_provider_missing_malformed_or_unversioned_does_not_downgrade(self):
  original=self.f.s.trusted_identity
  for provider in [None,object()]:
   self.f.s.trusted_identity=provider
   with self.assertRaises(IdentityDenied):self.f.cold()
  self.f.s.trusted_identity=original;original.revision='bad'
  with self.assertRaises(IdentityDenied):self.f.hot()
 def test_provider_switch_during_resolve_including_aba_is_rejected(self):
  def aba():self.f.p.switch('B');self.f.p.switch('A')
  self.f.p.after=aba
  with self.assertRaises(IdentityDenied):self.f.s.working_set(self.f.body(expectedGeneration=0,coverageMode='resident_profile_v1',needKey='study_language'))
 def test_identity_revision_freeze_retire_delete(self):
  one=self.f.hot()['coverage']['admission'];row=self.f.i.instance(A,C,H('A'))
  self.f.i.transition(self.f.body(logicalId=H('A'),state='frozen',expectedIdentityRevision=row['revision']))
  self.assertNotEqual(one['identityBinding'],self.f.hot()['coverage']['admission']['identityBinding'])
  row=self.f.i.instance(A,C,H('A'));self.f.i.transition(self.f.body(logicalId=H('A'),state='retired',expectedIdentityRevision=row['revision']))
  with self.assertRaises(IdentityDenied):self.f.hot()
  row=self.f.i.instance(A,C,H('A'));self.f.i.transition(self.f.body(logicalId=H('A'),state='deleted',expectedIdentityRevision=row['revision']))
  with self.assertRaises(IdentityDenied):self.f.cold()
 def test_physical_and_namespace_tombstones_prevent_coverage(self):
  for account in [A,self.f.s._scope(self.f.body())[0]]:
   with self.subTest(account=account):
    src=self.f.s._db.execute('SELECT source_id FROM source_records WHERE account=?',(self.f.s._scope(self.f.body())[0],)).fetchone()[0]
    self.f.s._db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(account,C,S,src,self.f.s.now(),self.f.gen()));self.f.s._db.commit();self.assertFalse(self.f.hot()['coverage']['complete']);self.f.s._db.execute('DELETE FROM source_record_tombstones');self.f.s._db.commit()
 def test_same_generation_new_and_corrected_records_invalidate_revision(self):
  old=self.f.hot()['coverage']['admission']['revision'];g=self.f.gen();self.f.seed('我现在学习 Python');self.assertEqual(g,self.f.gen());self.assertFalse(self.f.hot()['coverage']['complete']);self.assertNotEqual(old,self.f.cold()['residentBindings']['study_language']['revision'])
 def test_source_truncation_removes_proof(self):
  ns=self.f.s._scope(self.f.body())[0];self.f.s._db.execute('UPDATE source_records SET truncated=1 WHERE account=?',(ns,));self.f.s._db.commit();self.assertFalse(self.f.hot()['coverage']['complete']);self.assertEqual(self.f.cold()['residentBindings'],{})
 def test_epoch_reload_changes_even_same_snapshot(self):
  old=self.f.hot()['coverage']['admission'];fresh=MemoryStore(':memory:',trusted_identity=self.f.p);self.f.s._db.backup(fresh._db);self.f.s.close();self.f.s=fresh;self.f.i=IdentityConstitution(fresh);new=self.f.hot()['coverage']['admission'];self.assertEqual(old['identityBinding'],new['identityBinding']);self.assertNotEqual(old['storeEpoch'],new['storeEpoch'])
 def test_physical_generation_floor_is_readonly(self):
  ns=self.f.s._scope(self.f.body())[0];prior=self.f.gen();self.f.s._db.execute('INSERT INTO scopes VALUES(?,?,?)',(A,C,5));self.f.s._db.commit();before=self.f.s._db.total_changes
  result=self.f.s.working_set(self.f.body(expectedGeneration=0,coverageMode='resident_profile_v1',needKey='study_language'))
  self.assertTrue(result['stale']);self.assertEqual(result['generation'],5);self.assertEqual(before,self.f.s._db.total_changes);self.assertEqual(self.f.s._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(ns,C)).fetchone()[0],prior)
 def test_correction_without_generation_change_changes_admission(self):
  old=self.f.hot();mid=old['items'][0]['id'];g=self.f.gen();self.f.seed('我现在学习 Python',supersedes=mid);new=self.f.hot()
  self.assertEqual(g,self.f.gen());self.assertTrue(new['coverage']['complete']);self.assertNotEqual(old['coverage']['admission']['revision'],new['coverage']['admission']['revision']);self.assertIn('Python',new['items'][0]['content'])
 def test_unversioned_provider_refuses_proof(self):
  self.f.p.selection_revision=None
  with self.assertRaisesRegex(IdentityDenied,'snapshot_required'):self.f.cold()
 def test_switch_after_audit_before_return_rejects_proof(self):
  from unittest.mock import patch
  from core.memory.ResidentSourceProof import audit_profile_scope
  def switched(*args,**kw):
   result=audit_profile_scope(*args,**kw);self.f.p.switch('B');return result
  generation=self.f.gen()
  with patch('core.memory.ResidentSourceProof.audit_profile_scope',switched):
   with self.assertRaises(IdentityDenied):self.f.s.working_set(self.f.body(expectedGeneration=generation,coverageMode='resident_profile_v1',needKey='study_language'))
 def test_pipeline_switch_after_cold_read_cannot_relabel_A_as_B(self):
  pipeline=MemoryPipeline(None);original=pipeline._recall_impl
  def switched(*args):
   result=original(*args);self.f.p.switch('B');return result
  pipeline._recall_impl=switched
  try:
   with self.assertRaises(IdentityDenied):pipeline.recall(self.f.s,self.f.body(query='Rust Go Python',plan={'action':'recall','intent':'profile','types':['profile'],'candidateLimit':12,'limit':5}),{'reranker':{'enabled':False}})
  finally:pipeline.close()
 def test_real_authenticated_handler_binds_cold_and_hot_and_ignores_claimed_authority(self):
  status,cold=self.f.dispatch('/recall',self.f.body(query='Rust Go Python',owner=H('attacker'),namespace=H('B'),identityRevision=99))
  self.assertEqual(status,200);self.assertIn('Rust',cold['items'][0]['content'])
  status,hot=self.f.dispatch('/v1/working-set',self.f.body(expectedGeneration=self.f.gen(),coverageMode='resident_profile_v1',needKey='study_language',owner=H('attacker'),namespace=H('B'),identityRevision=99))
  self.assertEqual(status,200);self.assertEqual(cold['residentBindings']['study_language'],hot['coverage']['admission'])
  self.assertEqual(self.f.dispatch('/recall',{**self.f.body(query='Rust Go Python'),'accountScope':H('forged')})[0],403)
 def test_real_handler_missing_managed_provider_refuses_cold(self):
  self.f.s.trusted_identity=None
  self.assertEqual(self.f.dispatch('/recall',self.f.body(query='Rust Go Python'))[0],403)
 def test_local_source_mutation_during_cold_binding_refuses_old_proof(self):
  from unittest.mock import patch
  from core.memory.ResidentIdentity import bindings
  def changed(store,*args,**kw):
   result=bindings(store,*args,**kw);store._db.execute('UPDATE source_records SET truncated=1');return result
  with patch('core.memory.ResidentIdentity.bindings',changed):
   with self.assertRaisesRegex(IdentityDenied,'snapshot_changed'):self.f.cold()
 def test_unmanaged_compatible(self):
  f=Fixture(managed=False)
  try:self.assertFalse(f.cold()['residentBindings']['study_language']['managed']);self.assertTrue(f.hot()['coverage']['complete'])
  finally:f.close()
def server():
 f=Fixture()
 for line in sys.stdin:
  try:
   cmd=json.loads(line);op=cmd.get('op')
   if op=='switch':f.p.switch(cmd['name']);result={'ok':True}
   elif op=='missing':f.s.trusted_identity=None;result={'ok':True}
   elif op=='seed':f.seed(cmd['text']);result={'ok':True}
   elif op=='reload':
    fresh=MemoryStore(':memory:',trusted_identity=f.p);f.s._db.backup(fresh._db);f.s.close();f.s=fresh;f.i=IdentityConstitution(fresh);result={'ok':True}
   elif op=='unmanaged':f.close();f=Fixture(False);result={'ok':True}
   elif op=='manageLegacy':
    migrate(f.s,synthetic=True);f.i=IdentityConstitution(f.s);f.i.provision(f.body(logicalId=H('A'),core={'personaDigest':H('persona'),'identityDigest':H('core')}));f.seed('我现在学习 Go')
    f.marker_backup=(f.s._db.execute("SELECT sql FROM sqlite_master WHERE name='identity_schema'").fetchone()[0],[tuple(r) for r in f.s._db.execute('SELECT * FROM identity_schema')]);result={'ok':True}
   elif op=='damageMarker':f.s._db.execute('DROP TABLE identity_schema');f.s._db.commit();result={'ok':True}
   elif op=='restoreMarker':
    sql,rows=f.marker_backup;f.s._db.execute(sql);f.s._db.executemany('INSERT INTO identity_schema VALUES(?,?,?)',rows);f.s._db.commit();result={'ok':True}
   elif op=='restoreProvider':f.s.trusted_identity=f.p;result={'ok':True}
   elif op=='boundCold':result=f.cold()
   elif op=='call':
    # Fake authenticated transport dispatches actual Handler without sockets.
    # Literal query labels isolate binding behavior from retrieval-quality tests.
    route=cmd['route'];body=cmd.get('body') or f.body(query='Rust Go Python')
    body={**body};body.pop('planVersion',None)
    if route=='/recall':body['query']='Rust Go Python'
    status,result=f.dispatch(route,body)
    if status!=200:result={**result,'ok':False}
   else:raise ValueError('unknown fixture operation')
   print(json.dumps(result,ensure_ascii=False),flush=True)
  except Exception as error:print(json.dumps({'ok':False,'error':type(error).__name__+':'+str(error)}),flush=True)
 f.close()
if __name__=='__main__':
 if '--pipe' in sys.argv:server()
 else:unittest.main(verbosity=2)

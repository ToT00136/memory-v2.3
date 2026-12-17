"""Pure RAM SQLite and in-memory request dispatch; no files, socket or rename."""
import copy,hashlib,hmac,json,sys,threading,time,unittest
from pathlib import Path
from io import BytesIO
from contextlib import contextmanager
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from core.memory.GrowthMemory import GrowthMemory,migrate,H,J
from core.memory.IdentityConstitution import IdentityConstitution,TrustedPrincipal,IdentityDenied,migrate as identity_migrate
from core.memory.ExecutionAuthority import HmacExecutionVerifier,ExecutionDenied,canonical,binding
from core.memory.WriteJournal import WriteJournal
from services.MemoryService import Handler,ApiError
A='a'*64;S='b'*64;C='wechat:private:123';ISSUER=H('synthetic-issuer')
SECRET=b'synthetic independent producer!!';TOKEN='ordinary bearer transport token'
MODEL=H('model');TOOL=H('wechat_file_receive@local-tool-boundary-v2')
class Principal:
 def __init__(self):self._logical=H('one');self._human=True;self.revision=0
 @property
 def logical(self):return self._logical
 @logical.setter
 def logical(self,value):self._logical=value;self.revision+=1
 @property
 def human(self):return self._human
 @human.setter
 def human(self,value):self._human=value;self.revision+=1
 def selection_revision(self,*,account,chat):return self.revision
 def resolve(self,*,account,chat,action):return TrustedPrincipal(S,account,chat,self.logical,frozenset({'memory.use','identity.manage','identity.inherit'}),self.human)
class SecurityMemoryTests(unittest.TestCase):
 def setUp(self):
  self.at=1793340000000
  self.verifier=HmacExecutionVerifier(secret=SECRET,issuer_id=ISSUER,accounts=[A],now=lambda:self.at)
  self.s=MemoryStore(':memory:',now=lambda:self.at,trusted_execution=self.verifier);migrate(self.s,synthetic=True);self.g=GrowthMemory(self.s);self.s.stats(self.body())
 def tearDown(self):
  self.assertTrue(all(not row[2] for row in self.s._db.execute('PRAGMA database_list')));self.s.close()
 def body(self,**kw):return {'accountScope':A,'chatKey':C,'subjectIds':[S],**kw}
 def gen(self):return self.s.stats(self.body())['generation']
 def logical(self):return self.p.logical if hasattr(self,'p') else H(A+'\0assistant')
 def managed(self):
  identity_migrate(self.s,synthetic=True);self.p=Principal();self.s.trusted_identity=self.p;self.i=IdentityConstitution(self.s)
  for logical in [self.p.logical,H('two')]:self.i.provision(self.body(logicalId=logical,core={'personaDigest':H('p'),'identityDigest':H('core')}))
 def fact(self,n):
  src=H('source'+str(n));text='我平时喜欢简洁回复。'
  result=self.s.remember(self.body(requestId='fact'+str(n),expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'preference','slot':'reply_style','content':'用户平时喜欢简洁回复','sourceIds':[src],'claimText':text}],sourceRecords=[{'subjectId':S,'sourceId':src,'text':text,'observedAt':self.at,'role':'user'}]))
  return src,result['memoryIds'][0]
 def captured(self,n):
  src,_=self.fact(n);batch=H('batch'+str(n))
  self.g.ingest(self.body(type='user_turn',logicalId=self.logical(),sourceIds=[src],batchId=batch,observedAt=self.at,expectedGeneration=self.gen()))
  return src,batch
 def sign(self,body,secret=SECRET,issued=None):
  unsigned={'version':1,'issuerId':ISSUER,'issuedAt':self.at if issued is None else issued,'nonce':H('nonce'+body['execution']['executionId'])}
  signature=hmac.new(secret,('execution/producer/v1\0'+canonical({'binding':binding(body),'receipt':unsigned})).encode(),hashlib.sha256).hexdigest()
  return {**body,'executionAttestation':{**unsigned,'signature':signature}}
 def execution(self,n,executor=None):
  src,batch=self.captured(n);executor=executor or H('executor'+str(n))
  if hasattr(self,'i'):self.i.register_executor(self.body(logicalId=self.logical(),executorId=executor))
  data={'capability':'file_receive','outcome':'success','executorId':executor,'executionId':H('execution'+str(n)),'modelKey':MODEL,'toolId':TOOL,'adapter':'local-tool-boundary-v2','independent':True,'influencedBy':[],
        'result':{'version':2,'reason':'completed','scope':'file_copy','resourceKey':H('resource'+str(n)),'sessionKey':H('session'),'turnKey':H('turn'+str(n)),'callKey':H('call'+str(n))}}
  return self.sign(self.body(type='execution',logicalId=self.logical(),expectedGeneration=self.gen(),sourceIds=[src],batchId=batch,observedAt=self.at,execution=data))
 def select(self):
  return self.g.select(self.body(query='你能接收文件吗，关于我的回复习惯',logicalId=self.logical(),expectedGeneration=self.gen(),modelKey=MODEL,toolIds=[TOOL]))
 def dispatch(self,action,data,token=TOKEN):
  @contextmanager
  def lease():yield self.s
  def policy(account,chat,**kw):
   if account!=A or chat!=C:raise ApiError(403,'scope_denied')
   return {},{'growth':{'enabled':True}}
  app=SimpleNamespace(token=TOKEN,policy=policy,_refresh_store=lambda:None,store_lease=lease)
  handler=Handler.__new__(Handler);handler.server=SimpleNamespace(app=app);handler.command='POST';handler.path=action if action.startswith('/') else '/growth/'+action
  raw=json.dumps(data).encode();handler.headers={'Authorization':'Bearer '+token,'Content-Length':str(len(raw))};handler.rfile=BytesIO(raw);handler.wfile=BytesIO();statuses=[]
  handler.send_response=lambda status:statuses.append(status);handler.send_header=lambda *args:None;handler.end_headers=lambda:None
  handler.dispatch_request();return statuses[-1],json.loads(handler.wfile.getvalue())
 def test_unmanaged_bearer_inheritance_denied_with_valid_existing_claim(self):
  self.fact(1);claim=self.select()['items'][0]
  status,result=self.dispatch('inherit',self.body(fromLogicalId=self.logical(),logicalId=H('target'),claimIds=[claim['id']]))
  self.assertEqual(status,403);self.assertEqual(result['error'],'host_identity_grant_required')
  self.assertEqual(self.s._db.execute("SELECT count(*) FROM growth_events WHERE event_kind='inheritance'").fetchone()[0],0)
  with self.assertRaises(IdentityDenied):self.g.inherit(self.body(fromLogicalId=self.logical(),logicalId=H('target'),claimIds=[claim['id']]))
 def test_explicit_verified_host_grant_remains_available(self):
  self.managed();self.fact(1);claim=self.select()['items'][0]
  result=self.i.grant(self.body(fromLogicalId=self.logical(),logicalId=H('two'),claimIds=[claim['id']]))
  self.assertTrue(result['grantIds'])
  self.p.logical=H('two');self.assertTrue(any(x.get('inherited') for x in self.select()['items']))
 def test_bearer_v2_shape_and_claimed_authority_do_not_authorize_execution(self):
  request=self.execution(1);request.pop('executionAttestation');request['owner']=S;request['trusted_execution']=True
  self.assertEqual(self.dispatch('ingest',request)[0],403)
  self.assertFalse(any(x['predicate'].startswith('capability.') for x in self.select()['items']))
 def test_missing_host_verifier_denies_even_signed_result(self):
  request=self.execution(1);self.s.trusted_execution=None
  with self.assertRaisesRegex(ExecutionDenied,'trusted_execution_producer_required'):self.g.ingest(request)
 def test_transport_token_cannot_sign_tool_success(self):
  request=self.execution(1);bad=self.sign(request,secret=TOKEN.encode())
  self.assertEqual(self.dispatch('ingest',bad)[0],403)
 def test_reusing_transport_token_as_producer_key_is_rejected(self):
  self.verifier.assert_transport_separation(TOKEN)
  with self.assertRaisesRegex(ExecutionDenied,'reuses_transport_token'):self.verifier.assert_transport_separation(SECRET.decode())
  for value in [None,[],{'binding':[]}]:
   with self.subTest(value=value),self.assertRaises(ExecutionDenied):self.verifier.record(value)
 def test_trusted_signature_positive_and_exact_retry_is_idempotent(self):
  request=self.execution(1);self.assertTrue(self.g.ingest(request)['ok']);first=self.select();self.assertTrue(any(x['predicate']=='capability.file_receive' for x in first['items']))
  rows=self.s._db.execute("SELECT count(*) FROM growth_events WHERE event_kind='execution'").fetchone()[0]
  self.g.ingest(request);self.assertEqual(rows,self.s._db.execute("SELECT count(*) FROM growth_events WHERE event_kind='execution'").fetchone()[0]);self.assertEqual(first['revision'],self.select()['revision'])
 def test_signature_binds_outcome_resource_call_logical_and_identity(self):
  request=self.execution(1)
  for field,value in [('executionId',H('forged')),('executorId',H('other')),('modelKey',H('model2'))]:
   with self.subTest(field=field):
    bad=copy.deepcopy(request);bad['execution'][field]=value
    with self.assertRaises(ExecutionDenied):self.g.ingest(bad)
  bad=copy.deepcopy(request);bad['execution']['result']['callKey']=H('new-call')
  with self.assertRaises(ExecutionDenied):self.g.ingest(bad)
  bad=copy.deepcopy(request);bad['execution']['outcome']='failure';bad['execution']['result']['reason']='executor_error'
  with self.assertRaises(ExecutionDenied):self.g.ingest(bad)
  bad=copy.deepcopy(request);bad['logicalId']=H('different')
  with self.assertRaises(ExecutionDenied):self.g.ingest(bad)
 def test_expired_attestation_is_not_new_evidence(self):
  request=self.execution(1);expired=self.sign(request,issued=self.at-300001)
  with self.assertRaisesRegex(ExecutionDenied,'expired'):self.g.ingest(expired)
 def test_new_v1_admission_denied_and_historical_unattested_row_not_retrusted(self):
  request=self.execution(1);legacy=copy.deepcopy(request);legacy['execution'].pop('result');legacy['execution']['adapter']='local-tool-boundary-v1'
  with self.assertRaises(ValueError):self.g.ingest(legacy)
  a,c=self.s._scope(self.body());data=legacy['execution'];src=request['sourceIds'][0]
  self.g.event(a=a,c=c,s=S,family='self',kind='execution',predicate='capability.file_receive',value=H('result_observed'),context='condition:'+MODEL+':'+TOOL,logical=self.logical(),model=MODEL,execution=data['executionId'],independence=H('legacy'),at=self.at,meta={**data,'sourceGeneration':self.gen(),'sourceIds':[src],'batchId':request['batchId'],'quality':1},refs=[('',src,'','',0)])
  self.s._db.commit();self.assertFalse(any(x['predicate'].startswith('capability.') for x in self.select()['items']))
  self.assertEqual(self.s._db.execute("SELECT count(*) FROM growth_events WHERE event_kind='execution'").fetchone()[0],1)
 def test_damaged_refs_revoke_repair_cannot_revive_but_other_executor_survives(self):
  self.managed();one=self.execution(1);two=self.execution(2);self.g.ingest(one);self.g.ingest(two)
  self.assertTrue(any(x['predicate']=='capability.file_receive' for x in self.select()['items']))
  sql=self.s._db.execute("SELECT sql FROM sqlite_master WHERE name='growth_refs'").fetchone()[0];refs=[tuple(x) for x in self.s._db.execute('SELECT * FROM growth_refs')]
  self.s._db.execute('DROP TABLE growth_refs');self.s._db.commit()
  result=self.i.revoke_executor(self.body(logicalId=self.logical(),executorId=one['execution']['executorId']));self.assertTrue(result['derivedDegraded'])
  self.assertEqual(self.s._db.execute('SELECT revoked FROM growth_events WHERE execution_id=?',(one['execution']['executionId'],)).fetchone()[0],0)
  self.s._db.execute(sql);self.s._db.executemany('INSERT INTO growth_refs VALUES(?,?,?,?,?,?)',refs);self.s._db.commit()
  capabilities=[x for x in self.select()['items'] if x['predicate']=='capability.file_receive'];self.assertTrue(capabilities)
  self.assertNotIn(one['execution']['executorId'],capabilities[0]['executorIds']);self.assertIn(two['execution']['executorId'],capabilities[0]['executorIds'])
 def test_bad_growth_json_cannot_roll_back_durable_executor_revoke(self):
  self.managed();request=self.execution(1);self.g.ingest(request);eid=request['execution']['executionId']
  metadata=self.s._db.execute('SELECT metadata FROM growth_events WHERE execution_id=?',(eid,)).fetchone()[0]
  self.s._db.execute("UPDATE growth_events SET metadata='{broken' WHERE execution_id=?",(eid,));self.s._db.commit()
  result=self.i.revoke_executor(self.body(logicalId=self.logical(),executorId=request['execution']['executorId']));self.assertTrue(result['derivedDegraded'])
  ns=self.i.instance(A,C,self.logical())['namespace'];self.assertEqual(self.s._db.execute('SELECT revoked FROM identity_executors WHERE namespace=? AND executor_id=?',(ns,request['execution']['executorId'])).fetchone()[0],1)
  self.s._db.execute('UPDATE growth_events SET metadata=? WHERE execution_id=?',(metadata,eid));self.s._db.commit()
  self.assertFalse(any(x['predicate'].startswith('capability.') for x in self.select()['items']))
 def test_freeze_correction_retry_queue_and_source_delete_still_work_in_memory(self):
  self.managed();src,mid=self.fact(1);journal=WriteJournal(self.s)
  text='我平时喜欢简洁回复。';journal.enqueue(self.body(requestId='job',expectedGeneration=self.gen(),sourceIds=[src],observations=[{'subjectId':S,'subject':'用户','sourceId':src,'text':text,'sourceText':text,'at':self.at}]))
  row=self.i.instance(A,C,self.logical());self.i.transition(self.body(logicalId=self.logical(),expectedIdentityRevision=row['revision'],state='frozen'))
  self.assertEqual(journal.pending_chats(A,[C]),[])
  request=self.body(requestId='correct',expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'preference','content':'用户偏好详细回复','sourceIds':[H('correction')],'supersedes':mid}])
  first=self.s.remember(request);self.assertEqual(first,self.s.remember(request))
  self.assertTrue(self.s.revoke_source(self.body(subjectId=S,sourceId=src,expectedGeneration=self.gen()))['sourceRevoked'])
  self.assertTrue(self.s.forget(self.body(subjectId=S))['ok'])
 def test_ram_snapshot_reload_preserves_executor_and_source_revocations(self):
  self.managed();one=self.execution(1);two=self.execution(2);self.g.ingest(one);self.g.ingest(two)
  self.i.revoke_executor(self.body(logicalId=self.logical(),executorId=one['execution']['executorId']))
  src,mid=self.fact(3);self.s.revoke_source(self.body(subjectId=S,sourceId=src,expectedGeneration=self.gen()))
  fresh=MemoryStore(':memory:',now=lambda:self.at,trusted_identity=self.p,trusted_execution=self.verifier)
  self.s._db.backup(fresh._db);self.s.close();self.s=fresh;self.g=GrowthMemory(fresh);self.i=IdentityConstitution(fresh)
  caps=[x for x in self.select()['items'] if x['predicate']=='capability.file_receive'];self.assertTrue(caps)
  self.assertNotIn(one['execution']['executorId'],caps[0]['executorIds']);self.assertIn(two['execution']['executorId'],caps[0]['executorIds'])
  survivor=self.s.revalidate(self.body(memoryIds=[mid],expectedGeneration=self.gen()))['items'][0]
  self.assertEqual(survivor['id'],mid)
  self.assertEqual((survivor['content'],survivor['subject'],survivor['slot']),('用户平时喜欢简洁回复','用户','reply_style'))
  self.assertEqual((survivor['confidence'],survivor['importance']),(.7,.5))
  remaining={H('source1'),H('source2')}
  self.assertEqual({ref['sourceId'] for ref in survivor['sourceReferences']},remaining)
  self.assertEqual({row[0] for row in self.s._db.execute('SELECT source_id FROM memory_source_support WHERE memory_id=?',(mid,))},remaining)
  self.assertEqual(self.s._db.execute('SELECT count(*) FROM source_records WHERE source_id=?',(src,)).fetchone()[0],0)
  self.assertEqual(self.s.source_status(self.body(subjectId=S,sourceIds=[src,*sorted(remaining)]))['revokedSourceIds'],[src])
  with self.assertRaises(IdentityDenied):self.i.register_executor(self.body(logicalId=self.logical(),executorId=one['execution']['executorId']))
 def coverage(self):
  return self.s.working_set(self.body(expectedGeneration=self.gen(),coverageMode='resident_profile_v1',needKey='reply_style'))
 def test_coverage_is_namespace_bound_and_retired_identity_cannot_read(self):
  self.managed();self.fact(1);one=self.coverage();self.assertTrue(one['coverage']['complete']);self.assertEqual(one['coverage']['cardinality'],1)
  self.i.transition(self.body(logicalId=self.logical(),expectedIdentityRevision=self.i.instance(A,C,self.logical())['revision'],state='frozen'));self.assertTrue(self.coverage()['coverage']['complete'])
  self.i.transition(self.body(logicalId=self.logical(),expectedIdentityRevision=self.i.instance(A,C,self.logical())['revision'],state='retired'))
  with self.assertRaises(IdentityDenied):self.s.working_set(self.body(expectedGeneration=0,coverageMode='resident_profile_v1',needKey='reply_style'))
  self.p.logical=H('two');self.fact(2);two=self.coverage();self.assertTrue(two['coverage']['complete']);self.assertNotEqual(one['coverage']['scopeBinding'],two['coverage']['scopeBinding'])
 def test_physical_source_tombstone_prevents_namespace_coverage_proof(self):
  self.managed();src,mid=self.fact(1);self.assertTrue(self.coverage()['coverage']['complete'])
  self.s._db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(A,C,S,src,self.at,self.gen()));self.s._db.commit()
  result=self.coverage();self.assertFalse(result['coverage']['complete']);self.assertEqual(result['items'],[])
  self.assertEqual(self.s._db.execute('SELECT count(*) FROM memories WHERE id=?',(mid,)).fetchone()[0],1)
 def test_working_set_handler_checks_identity_before_coverage(self):
  self.managed();self.fact(1);request=self.body(expectedGeneration=self.gen(),coverageMode='resident_profile_v1',needKey='reply_style')
  self.assertEqual(self.dispatch('/v1/working-set',request)[0],200)
  self.s.trusted_identity=None
  self.assertEqual(self.dispatch('/v1/working-set',request)[0],403)
if __name__=='__main__':unittest.main(verbosity=2)
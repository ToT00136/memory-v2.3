import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import unittest
"""Synthetic integrated identity/trust/namespace/source/tool checks."""
from test_source_revocation import SourceRevocationTests,A,S,C,H,MODEL,TOOL
from core.memory.IdentityConstitution import IdentityConstitution,TrustedPrincipal,IdentityDenied,migrate
from core.memory.WriteJournal import WriteJournal
from core.memory.ToolExecutionEvidence import validate_execution
class Principal:
 def __init__(self):self.logical=H('logical-one');self.human=True
 def resolve(self,*,account,chat,action):
  return TrustedPrincipal(S,account,chat,self.logical,frozenset({'memory.use','identity.manage','identity.inherit'}),self.human)
class IntegratedIdentityTests(unittest.TestCase):
 body=SourceRevocationTests.body
 gen=SourceRevocationTests.gen
 fact=SourceRevocationTests.fact
 revoke=SourceRevocationTests.revoke
 execution=SourceRevocationTests.execution
 job=SourceRevocationTests.job
 tearDown=SourceRevocationTests.tearDown
 def setUp(self):
  SourceRevocationTests.setUp(self);migrate(self.store,synthetic=True);self.p=Principal();self.store.trusted_identity=self.p;self.i=IdentityConstitution(self.store)
  self.one=self.p.logical;self.two=H('logical-two')
  for logical in [self.one,self.two]:self.i.provision(self.body(logicalId=logical,core={'personaDigest':H('persona'),'identityDigest':H('core')}))
 def select(self,logical=None):
  return self.g.select(self.body(query='关于我的回复习惯，你有什么经验',expectedGeneration=self.gen(),logicalId=logical or self.p.logical,modelKey=MODEL,toolIds=[TOOL]))
 def state(self,target):
  row=self.i.instance(A,C,self.p.logical)
  return self.i.transition(self.body(logicalId=self.p.logical,expectedIdentityRevision=row['revision'],state=target))
 def test_request_owner_fields_cannot_replace_host_identity(self):
  self.p.human=False
  with self.assertRaises(IdentityDenied):self.i.transition(self.body(owner=True,human_verified=True,logicalId=self.one,expectedIdentityRevision=1,state='frozen'))
  self.store.trusted_identity=None
  with self.assertRaises(IdentityDenied):self.store.stats(self.body(owner=A))
 def test_freeze_blocks_growth_but_allows_correction_and_delete(self):
  mid,src=self.fact();self.state('frozen')
  with self.assertRaises(IdentityDenied):self.fact(2)
  result=self.store.remember(self.body(requestId='correction',expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'preference','slot':'reply_style','content':'用户偏好详细回复','sourceIds':[H('correct')],'supersedes':mid}]))
  self.assertEqual(result['stored'],1);self.assertTrue(self.revoke(src)['sourceRevoked'])
  self.assertTrue(self.store.forget(self.body(subjectId=S))['ok'])
 def test_namespaces_isolate_and_explicit_grants_revalidate_origin(self):
  _,src=self.fact();origin=self.select()['items'];self.assertTrue(origin);claim=origin[0]
  self.p.logical=self.two;self.assertEqual(self.select()['items'],[])
  self.i.grant(self.body(fromLogicalId=self.one,logicalId=self.two,claimIds=[claim['id']]))
  before=self.select();self.assertTrue(any(x.get('inherited') for x in before['items']))
  self.p.logical=self.one;self.revoke(src);self.p.logical=self.two
  self.assertEqual(self.select()['items'],[]);self.assertNotEqual(before['revision'],self.select()['revision'])
 def test_physical_raw_revoke_cascades_all_namespaces_and_new_namespace_replay(self):
  _,src=self.fact();self.p.logical=self.two;self.fact(2,sources=[src]);self.assertEqual(self.store.stats(self.body())['total'],1)
  self.p.logical=self.one;self.assertEqual(self.revoke(src)['forgotten'],2);self.p.logical=self.two
  self.assertEqual(self.store.stats(self.body())['total'],0)
  three=H('third');self.i.provision(self.body(logicalId=three,core={'personaDigest':H('persona'),'identityDigest':H('core')}));self.p.logical=three
  result=self.store.remember(self.body(requestId='replay-third',expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'fact','content':'用户偏好简洁回复','sourceIds':[src]}]))
  self.assertEqual(result['stored'],0)
 def test_frozen_origin_cannot_gain_support_from_inherited_selection(self):
  self.fact();claim=self.select()['items'][0];self.i.grant(self.body(fromLogicalId=self.one,logicalId=self.two,claimIds=[claim['id']]))
  self.state('frozen');count=self.store._db.execute('SELECT count(*) FROM growth_events').fetchone()[0]
  self.p.logical=self.two;self.select();self.assertEqual(count,self.store._db.execute('SELECT count(*) FROM growth_events').fetchone()[0])
 def test_stale_export_is_rejected_instead_of_silently_importing_new_version(self):
  self.fact();archive=self.i.export_references(self.body(logicalId=self.one));self.fact(2)
  self.p.logical=self.two
  with self.assertRaises((IdentityDenied,ValueError)):self.i.import_references(self.body(logicalId=self.two,archive=archive))
 def test_legacy_inherit_cannot_bypass_verified_managed_grants(self):
  self.fact();claim=self.select()['items'][0]
  with self.assertRaises(IdentityDenied):self.g.inherit(self.body(fromLogicalId=self.one,logicalId=self.one,claimIds=[claim['id']]))
 def test_retired_and_deleted_instances_cannot_be_read_and_erasure_is_real(self):
  self.fact();self.state('retired')
  with self.assertRaises(IdentityDenied):self.store.recall(self.body(query='我的习惯'))
  self.state('deleted');ns=self.i.instance(A,C,self.one)['namespace']
  for table in ['memories','sources','source_records']:
   self.assertEqual(self.store._db.execute('SELECT count(*) FROM '+table+' WHERE account=? AND chat=?',(ns,C)).fetchone()[0],0)
 def test_journal_recovery_resolves_physical_account_to_current_namespace(self):
  journal=self.store.write_journal=WriteJournal(self.store);src=H('journal-managed');journal.enqueue(self.job(src))
  self.assertEqual(journal.pending_chats(A,[C]),[C]);self.state('frozen');self.assertEqual(journal.pending_chats(A,[C]),[])
 def test_optional_fts_damage_and_malformed_audit_cannot_veto_source_revoke(self):
  _,src=self.fact();self.store._db.execute('DROP TABLE memory_fts');self.store._db.execute('CREATE TABLE memory_fts(key TEXT PRIMARY KEY) WITHOUT ROWID')
  self.store._db.execute("INSERT INTO audit_events(account,chat,event,at,details) VALUES(?,?,?,?,?)",(self.i.instance(A,C,self.one)['namespace'],C,'source_revoked',self.at,'{bad'));self.store._db.commit()
  self.assertTrue(self.revoke(src)['sourceRevoked']);self.assertFalse(self.store._has_fts)
 def test_v2_metadata_is_bounded_and_cannot_claim_wrong_capability(self):
  data={'capability':'web_page_text','outcome':'partial','executorId':H('executor'),'executionId':H('e'),'modelKey':MODEL,'toolId':H('web_reader_read@local-tool-boundary-v2'),'adapter':'local-tool-boundary-v2','independent':True,'influencedBy':[],
   'result':{'version':2,'reason':'truncated','scope':'page_text','resourceKey':H('url'),'sessionKey':H('s'),'turnKey':H('t'),'callKey':H('c')}}
  self.assertEqual(validate_execution(data)['outcome'],'partial')
  with self.assertRaises(ValueError):validate_execution({**data,'rawOutput':'secret'})
  with self.assertRaises(ValueError):validate_execution({**data,'capability':'file_receive'})
 def test_owner_is_host_bound_and_cannot_be_replaced_by_request_owner(self):
  original=self.p.resolve
  self.p.resolve=lambda **kw:TrustedPrincipal('c'*64,kw['account'],kw['chat'],self.one,frozenset({'memory.use','identity.manage','identity.inherit'}),True)
  with self.assertRaises(IdentityDenied):self.i.transition(self.body(owner=S,logicalId=self.one,expectedIdentityRevision=1,state='frozen'))
  self.p.resolve=original
 def test_revoking_absent_executor_is_terminal(self):
  executor=H('executor');self.i.revoke_executor(self.body(logicalId=self.one,executorId=executor))
  with self.assertRaises(IdentityDenied):self.i.register_executor(self.body(logicalId=self.one,executorId=executor))
  other=H('other-executor');self.i.register_executor(self.body(logicalId=self.one,executorId=other))
 def test_exhausted_origin_cannot_be_granted_or_injected(self):
  self.fact();claim=self.select()['items'][0];self.i.grant(self.body(fromLogicalId=self.one,logicalId=self.two,claimIds=[claim['id']]))
  row=list(self.store._db.execute('SELECT * FROM growth_events LIMIT 1').fetchone())
  for n in range(1025):
   copy=row[:];copy[0]=H('overflow'+str(n));self.store._db.execute('INSERT INTO growth_events VALUES('+','.join('?' for _ in copy)+')',copy)
  self.store._db.commit()
  with self.assertRaises(IdentityDenied):self.i.grant(self.body(fromLogicalId=self.one,logicalId=self.two,claimIds=[claim['id']]))
  self.p.logical=self.two;self.assertEqual(self.select()['items'],[])
 def test_deleted_instance_erases_episodes_and_preserves_other_instance(self):
  self.fact();ns=self.i.instance(A,C,self.one)['namespace'];self.store._db.execute('INSERT INTO episodes VALUES(?,?,?,?,?,?,?,?)',(H('ep'),ns,C,S,'SYNTHETIC_TOPIC',self.at,self.at,self.gen()));self.store._db.commit()
  self.p.logical=self.two;self.fact(2);other=self.i.instance(A,C,self.two)['namespace'];self.p.logical=self.one;self.state('retired');self.state('deleted')
  self.assertEqual(self.store._db.execute('SELECT count(*) FROM episodes WHERE account=?',(ns,)).fetchone()[0],0)
  self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories WHERE account=?',(other,)).fetchone()[0],1)
 def test_frozen_manual_delete_survives_corrupt_fts_and_review(self):
  self.fact();self.state('frozen');self.store._db.execute('DROP TABLE memory_fts');self.store._db.execute('CREATE TABLE memory_fts(key TEXT PRIMARY KEY) WITHOUT ROWID')
  self.store._db.commit();self.assertTrue(self.store.forget(self.body(subjectId=S))['ok'])

 def test_frozen_committed_correction_retries_idempotently(self):
  mid,_=self.fact();self.state('frozen')
  request=self.body(requestId='frozen-repeat',expectedGeneration=self.gen(),items=[{'subjectId':S,'subject':'用户','kind':'preference','content':'用户偏好详细回复','sourceIds':[H('frozen-correction')],'supersedes':mid}])
  first=self.store.remember(request);self.assertEqual(first['stored'],1);self.assertEqual(self.store.remember(request),first)

 def test_existing_executor_revocation_withdraws_its_capability_evidence(self):
  _,src=self.fact();executor=H('executor');self.i.register_executor(self.body(logicalId=self.one,executorId=executor));self.execution(src)
  self.assertTrue(any(x['predicate']=='capability.file_receive' for x in self.select()['items']))
  self.i.revoke_executor(self.body(logicalId=self.one,executorId=executor))
  self.assertFalse(any(x['predicate']=='capability.file_receive' for x in self.select()['items']))
from test_source_revocation import SourceRevocationDispatchTests
class IdentityEndpointTests(unittest.TestCase):
 request=SourceRevocationDispatchTests.request
 tearDown=SourceRevocationDispatchTests.tearDown
 def setUp(self):
  SourceRevocationDispatchTests.setUp(self);migrate(self.app.store,synthetic=True)
 def test_transport_token_plus_request_owner_cannot_provision_human_identity(self):
  status,result=self.request('/identity/provision',owner=S,human_verified=True,logicalId=H('endpoint'),core={'personaDigest':H('p'),'identityDigest':H('i')})
  self.assertEqual(status,403);self.assertEqual(result['error'],'host_trust_root_required')
 def test_only_code_injected_host_principal_can_manage_the_synthetic_instance(self):
  provider=Principal();self.app.trusted_identity=provider;self.app.store.trusted_identity=provider
  status,result=self.request('/identity/provision',logicalId=provider.logical,core={'personaDigest':H('p'),'identityDigest':H('i')})
  self.assertEqual(status,200);self.assertEqual(result['state'],'active')
  provider.human=False
  status,result=self.request('/identity/transition',logicalId=provider.logical,expectedIdentityRevision=1,state='frozen',owner=S,human_verified=True)
  self.assertEqual(status,403);self.assertEqual(result['error'],'verified_human_owner_required')

 def test_native_growth_http_path_uses_host_identity_not_producer_default_lineage(self):
  from core.memory.GrowthMemory import migrate as growth_migrate
  growth_migrate(self.app.store,synthetic=True);provider=Principal();self.app.trusted_identity=provider;self.app.store.trusted_identity=provider
  self.cfg['memory']['growth']={'enabled':True};self.config.write_text(__import__('json').dumps(self.cfg),encoding='utf-8')
  self.i=IdentityConstitution(self.app.store);self.i.provision({'accountScope':A,'chatKey':C,'logicalId':provider.logical,'core':{'personaDigest':H('p'),'identityDigest':H('i')}})
  generation=self.app.store.stats({'accountScope':A,'chatKey':C})['generation'];src=H('http-growth');text='我平时喜欢简洁回复。'
  self.app.store.remember({'accountScope':A,'chatKey':C,'requestId':'http-growth','expectedGeneration':generation,'items':[{'subjectId':S,'subject':'用户','kind':'preference','slot':'reply_style','content':'用户偏好简洁回复','sourceIds':[src],'claimText':text}],'sourceRecords':[{'subjectId':S,'sourceId':src,'text':text,'observedAt':self.app.store.now(),'role':'user'}]})
  status,result=self.request('/growth/select',logicalId=H(A+'\0assistant'),subjectIds=[S],expectedGeneration=generation,query='关于我的回复习惯')
  self.assertEqual(status,200);self.assertTrue(result['items']);self.assertTrue(all(x['logicalId'] in {'',provider.logical} for x in result['items']))

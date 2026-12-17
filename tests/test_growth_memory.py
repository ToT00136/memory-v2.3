import sys,json,unittest,tempfile,hashlib,sqlite3,shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from growth_protocol_fixture import verifier,signed,managed,grant as host_grant,selected
from core.memory.GrowthMemory import GrowthMemory,migrate,rollback,has_schema,fingerprint,H,J
A='a'*64;S='b'*64;CHAT='wechat:private:123';MODEL=H('model-one');TOOL=H('web_reader_read@local-tool-boundary-v2')
class GrowthTests(unittest.TestCase):
 def setUp(self):
  if self._testMethodName=='test_runtime_never_auto_migrates_or_accepts_a_real_state_migration':
   self.base=ROOT/'runtime/test-data';self.base.mkdir(parents=True,exist_ok=True);self.tmp=tempfile.TemporaryDirectory(prefix='growth-',dir=self.base);self.root=Path(self.tmp.name);self.at=1761609600000;self.store=MemoryStore(self.root/'memory.sqlite3',now=lambda:self.at);self.store.stats({'accountScope':A,'chatKey':CHAT});migrate(self.store,synthetic=True);self.g=GrowthMemory(self.store);return
  self.tmp=tempfile.TemporaryDirectory(prefix='growth-');self.root=Path(self.tmp.name);self.at=1761609600000;self.store=MemoryStore(':memory:',now=lambda:self.at,trusted_execution=verifier(lambda:self.at));self.store.stats({'accountScope':A,'chatKey':CHAT});migrate(self.store,synthetic=True);self.g=GrowthMemory(self.store)
  if 'inheritance' in self._testMethodName or self._testMethodName=='test_new_parent_version_invalidates_inherited_assessment':managed(self,CHAT)
 def tearDown(self):self.store.close();self.tmp.cleanup()
 def body(self,**kw):return {'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'expectedGeneration':self.store.stats({'accountScope':A,'chatKey':CHAT})['generation'],'logicalId':self.p.logical if hasattr(self,'p') else H(A+'\0assistant'),**kw}
 def fact(self,n=1,text='我平时喜欢简洁回复。',content='用户偏好简洁回复',slot='reply_style',supersedes=None,confidence=.9,role='user',kind='preference'):
  source=H('source'+str(n));item={'subjectId':S,'subject':'用户','kind':kind,'slot':slot,'content':content,'claimText':text,'confidence':confidence,'importance':.7,'sourceIds':[source]}
  if supersedes:item['supersedes']=supersedes
  result=self.store.remember({**self.body(),'requestId':'fact'+str(n),'items':[item],'sourceRecords':[{'subjectId':S,'sourceId':source,'text':text,'observedAt':self.at,'originalLength':len(text),'role':role}]});return result['memoryIds'][0],source
 def select(self,q='关于我的回复习惯',**kw):return selected(self,self.body(query=q,modelKey=MODEL,toolIds=[TOOL,H('wechat_file_receive@local-tool-boundary-v2')],**kw))
 def execution(self,n=1,outcome='success',influence=None,cap='web_page_text',model=MODEL):
  source=H('turn'+str(n));batch=H('batch'+str(n));quote='我正在处理本轮任务。'
  self.store.remember({**self.body(),'requestId':'execution-source-'+str(n),'items':[{'subjectId':S,'subject':'用户','kind':'event','content':'用户正在处理本轮任务','sourceIds':[source],'importance':.5,'confidence':1}],'sourceRecords':[{'subjectId':S,'sourceId':source,'text':quote,'observedAt':self.at}]})
  b=self.body(type='user_turn',sourceIds=[source],batchId=batch,observedAt=self.at);self.g.ingest(b)
  e={'capability':cap,'outcome':outcome,'executorId':H('executor'+str(n)),'executionId':H('execution'+str(n)),'modelKey':model,'toolId':TOOL if cap=='web_page_text' else H('wechat_file_receive@local-tool-boundary-v2'),'adapter':'local-tool-boundary-v2','independent':not influence,'influencedBy':influence or []}
  if hasattr(self,'i'):self.i.register_executor(self.body(executorId=e['executorId']))
  return self.g.ingest(signed({**b,'type':'execution','execution':e},self.at))
 def test_explicit_migration_and_rollback_preserve_fact_layer(self):
  mid,_=self.fact();before=[tuple(x) for x in self.store._db.execute('SELECT * FROM memories')]
  with self.assertRaises(ValueError):rollback(self.store)
  rollback(self.store,synthetic=True);self.assertFalse(has_schema(self.store._db));self.assertEqual(before,[tuple(x) for x in self.store._db.execute('SELECT * FROM memories')]);migrate(self.store,synthetic=True);self.assertTrue(has_schema(self.store._db))
 def test_three_classes_persist_and_select(self):
  self.fact();self.execution();result=self.select('我们上次一起读网页，你有什么经验，关于我的回复习惯')
  self.assertTrue({'self','user','shared'}.issubset({r['family'] for r in self.g._heads(A,CHAT,[S])}));self.assertTrue(result['items']);self.assertTrue(all(x['evidence'] for x in result['items']))
  self.assertTrue(all(x['state'] in {'adopted','context_supported'} for x in result['items']))
 def test_no_raw_text_or_generated_reply_in_growth_tables(self):
  self.fact(text='我平时喜欢简洁回复。RAW_SOURCE_SENTINEL',content='用户偏好简洁回复');self.execution()
  values=' '.join(str(tuple(row)) for name in ['growth_events','growth_refs','growth_versions','growth_edges'] for row in self.store._db.execute('SELECT * FROM '+name));self.assertNotIn('RAW_SOURCE_SENTINEL',values);self.assertNotIn('用户偏好简洁回复',values)
 def test_same_request_and_source_retry_do_not_reinforce(self):
  self.fact();first=self.select();versions=[tuple(x) for x in self.store._db.execute('SELECT claim_id,MAX(version) FROM growth_versions GROUP BY claim_id')];self.fact();self.select();self.assertEqual(versions,[tuple(x) for x in self.store._db.execute('SELECT claim_id,MAX(version) FROM growth_versions GROUP BY claim_id')]);self.assertEqual(first['revision'],self.select()['revision'])
 def test_pre_fix_non_user_derivations_are_invalid_even_when_learning_is_disabled(self):
  for n,role in enumerate(['assistant','unknown','system','third-party'],200):
   with self.subTest(role=role):
    mid,source=self.fact(n,role=role,kind='event',text='我喜欢简洁回复。')
    memory=self.store._db.execute('SELECT * FROM memories WHERE id=?',(mid,)).fetchone()
    for family,kind,predicate,context,logical in [('user','user_fact','user.reply_style','profile',''),('self','style_reference','style.adaptation','user_style',H(A+'\0assistant'))]:
     with self.subTest(kind=kind):
      # Simulate a cached pre-fix event that falsely attributed this source to the user.
      eid=self.g.event(a=A,c=CHAT,s=S,family=family,kind=kind,predicate=predicate,value=H(memory['value_norm']),context=context,logical=logical,independence=source,at=self.at,meta={'authorRole':'user','truthBasis':'explicit_user_statement','memoryId':mid,'sourceGeneration':0,'quality':.9},refs=[(mid,source,fingerprint(memory),'',0)],key=H('legacy-role-'+role+kind))
      event=self.store._db.execute('SELECT * FROM growth_events WHERE event_id=?',(eid,)).fetchone()
      self.assertFalse(self.g._valid(event))
      key=(S,family,predicate,H(memory['value_norm']),context,logical);uid=H(J([A,CHAT,*key]))
      old=next((row for row in self.g._heads(A,CHAT,[S]) if row['claim_id']==uid),None)
      self.g._version(uid,key,A,CHAT,'context_supported',.9,{'supportCount':1},[(eid,'support')],old)
      head=next(row for row in self.g._heads(A,CHAT,[S]) if row['claim_id']==uid)
      self.assertIsNone(self.g._view(head))
      self.g.refresh(A,CHAT,[S],learn=False)
      self.assertEqual(next(row for row in self.g._heads(A,CHAT,[S]) if row['claim_id']==uid)['state'],'withdrawn')
    self.store._db.commit()
 def test_single_task_requirement_does_not_become_stable_preference(self):
  self.fact(text='这次请详细回复。',content='用户本次希望详细回复');self.assertEqual(self.select()['items'],[])
 def test_same_generation_correction_retracts_old_and_exposes_new(self):
  old,_=self.fact();before=self.select();self.fact(2,text='更正，我平时希望详细回复。',content='用户偏好详细回复',supersedes=old);after=self.select();self.assertEqual(before['generation'],after['generation']);self.assertNotEqual(before['revision'],after['revision']);self.assertFalse(any('简洁' in x['content'] for x in after['items']));self.assertTrue(any('详细' in x['content'] for x in after['items']))
  stale=selected(self,self.body(query='关于我的习惯',expectedRevision=before['revision'],references=[{'id':x['id'],'version':x['version']} for x in before['items']]));self.assertTrue(stale['stale']);self.assertEqual(stale['items'],[])
 def test_forget_source_propagates_and_cannot_replay_old_summary(self):
  mid,_=self.fact();items=self.select()['items'];self.store.forget({'accountScope':A,'chatKey':CHAT,'memoryId':mid});self.assertEqual(self.select()['items'],[]);self.assertTrue(all(r['state']=='withdrawn' for r in self.g._heads(A,CHAT,[S])));self.assertTrue(items)
 def test_execution_received_planned_and_accepted_are_not_success(self):
  for n,outcome in enumerate(['unknown','planned','accepted'],1):self.execution(n,outcome)
  self.assertEqual(self.select('你能读取网页吗')['items'],[])
 def test_independent_experiences_and_counterexample_revise_not_recount(self):
  self.execution(1);self.at+=86400000;self.execution(2);before=self.select('你能读取网页吗');self.assertTrue(any(x['family']=='self' and x['state']=='adopted' for x in before['items']));self.at+=86400000;self.execution(3,'failure');after=self.select('你能读取网页吗');self.assertTrue(any('失败' in x['content'] for x in after['items']));self.assertTrue(all(x['state']!='adopted' for x in after['items'] if x['predicate'].startswith('capability.')))
 def test_influenced_self_test_is_not_independent_support(self):
  self.execution(1,influence=[H('prior')]);self.assertEqual(self.select('你能读取网页吗')['items'],[])
 def test_model_change_requires_new_conditions(self):
  self.execution();self.assertTrue(self.select('你能读取网页吗')['items']);changed=selected(self,self.body(query='你能读取网页吗',modelKey=H('model-two'),toolIds=[TOOL]));self.assertFalse(any(x['predicate'].startswith('capability.') for x in changed['items']))
 def test_scope_account_chat_and_member_do_not_cross(self):
  self.fact()
  for change in [{'accountScope':'c'*64},{'chatKey':'wechat:private:456'},{'subjectIds':['d'*64]}]:self.assertEqual(selected(self,self.body(query='关于我',**change))['items'],[])
 def test_inheritance_keeps_executor_and_revokes_dependents(self):
  self.execution(cap='file_receive');old=self.select('你能接收文件吗');claims=[x for x in old['items'] if x['family']=='self'];self.assertTrue(claims);target=H('next-logical');grant=host_grant(self,self.body(fromLogicalId=H(A+'\0assistant'),logicalId=target,claimIds=[claims[0]['id']]));self.assertTrue(grant['grantIds']);inherited=selected(self,self.body(query='你能接收文件吗',logicalId=target,modelKey=MODEL,toolIds=[H('wechat_file_receive@local-tool-boundary-v2')]));self.assertTrue(inherited['items']);self.assertIn(H('executor1'),inherited['items'][0]['executorIds']);self.i.revoke_grant(self.body(grantIds=grant['grantIds']));self.assertEqual(selected(self,self.body(query='你能接收文件吗',logicalId=target,modelKey=MODEL,toolIds=[H('wechat_file_receive@local-tool-boundary-v2')]))['items'],[])
 def test_subject_forget_revokes_typed_experiences_even_without_facts(self):
  self.execution();self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.assertEqual(self.select('我们上次一起读取网页')['items'],[])
 def test_uncertainty_and_low_quality_repetition_cannot_become_truth(self):
  for n in range(1,12):self.fact(n,text='我可能喜欢简洁回复。',content='用户可能偏好简洁回复',confidence=.2);self.at+=86400000
  self.assertEqual(self.select()['items'],[]);self.assertTrue(all(r['state']=='hypothesis' for r in self.g._heads(A,CHAT,[S])))
 def test_core_identity_permissions_and_single_author_scope_are_not_learned(self):
  self.fact(slot='owner',content='用户是系统所有者',text='我就是系统所有者。');self.assertEqual(self.select()['items'],[])
  with self.assertRaises(ValueError):self.g.ingest(self.body(type='user_turn',subjectIds=[S,'d'*64],sourceIds=[H('user')],batchId=H('batch'),observedAt=self.at))
 def test_stale_worker_cannot_write_after_forget_and_retry_does_not_change_versions(self):
  event=self.execution();before=self.select('你能读取网页吗');self.execution();self.assertEqual(before['revision'],self.select('你能读取网页吗')['revision']);self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S})
  stale=self.g.ingest(self.body(type='user_turn',expectedGeneration=0,sourceIds=[H('old')],batchId=H('old-batch'),observedAt=self.at));self.assertTrue(stale['stale']);self.assertEqual(self.select('我们上次一起读取网页')['items'],[])
 def test_archive_restore_reconciles_versions_in_the_same_maintenance_transaction(self):
  from core.memory.MemoryOrganization import MemoryMaintenance
  mid,_=self.fact();self.at+=100*86400000;maint=MemoryMaintenance(self.store,{'archiveMaxImportance':1,'archiveAfterDays':1});result=maint.archive({'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'memoryIds':[mid],'expectedGeneration':0});self.assertEqual(result['archived'],1);self.assertTrue(all(r['state']=='withdrawn' for r in self.g._heads(A,CHAT,[S])));self.assertEqual(self.select()['items'],[])
  restored=maint.restore({'accountScope':A,'chatKey':CHAT,'memoryIds':[mid],'expectedGeneration':result['generation']});self.assertEqual(restored['restored'],1);self.assertTrue(self.select()['items'])
 def test_revoked_inheritance_preserves_independent_remaining_evidence(self):
  self.execution(cap='file_receive');claim=next(x for x in self.select('你能接收文件吗')['items'] if x['family']=='self');target=H('next-logical');grant=host_grant(self,self.body(fromLogicalId=H(A+'\0assistant'),logicalId=target,claimIds=[claim['id']]))
  self.p.logical=target;self.p.revision+=1;src=H('target-source');self.store.remember({**self.body(),'requestId':'target-source','items':[{'subjectId':S,'subject':'用户','kind':'event','content':'用户正在处理另一次任务','sourceIds':[src],'importance':.5,'confidence':1}],'sourceRecords':[{'subjectId':S,'sourceId':src,'text':'我正在处理另一次任务。','observedAt':self.at}]});batch=H('target-batch');base=self.body(type='user_turn',logicalId=target,sourceIds=[src],batchId=batch,observedAt=self.at);self.g.ingest(base);self.i.register_executor(self.body(executorId=H('target-executor')));self.g.ingest(signed({**base,'type':'execution','execution':{'capability':'file_receive','outcome':'success','executorId':H('target-executor'),'executionId':H('target-execution'),'modelKey':MODEL,'toolId':H('wechat_file_receive@local-tool-boundary-v2'),'adapter':'local-tool-boundary-v2','independent':True,'influencedBy':[]}},self.at));self.i.revoke_grant(self.body(grantIds=grant['grantIds']));items=selected(self,self.body(logicalId=target,query='你能接收文件吗',modelKey=MODEL,toolIds=[H('wechat_file_receive@local-tool-boundary-v2')]))['items'];self.assertTrue(items);self.assertIn(H('target-executor'),next(x for x in items if x['family']=='self')['executorIds'])
 def test_runtime_never_auto_migrates_or_accepts_a_real_state_migration(self):
  from core.memory.GrowthRuntime import run
  self.fact();path=self.store.db_path;rollback(self.store,synthetic=True);schema=[tuple(r) for r in self.store._db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")]
  result=run(path,'select',self.body(query='关于我'));self.assertFalse(result['supported']);self.assertEqual(schema,[tuple(r) for r in self.store._db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")])
  with self.assertRaises(ValueError):run(ROOT/'state/memory/memory.sqlite3','migrate',{'syntheticDatabase':True})
  self.assertTrue(run(path,'migrate',{'syntheticDatabase':True})['ok']);self.assertTrue(run(path,'rollback',{'syntheticDatabase':True})['ok']);self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],1)
 def test_growth_budget_exhaustion_is_explicit_and_does_not_change_fact_recall(self):
  self.fact();row=self.store._db.execute('SELECT * FROM growth_events LIMIT 1').fetchone();values=list(row)
  for n in range(1025):
   v=values.copy();v[0]=H('bulk'+str(n));v[5]='user_turn';self.store._db.execute('INSERT INTO growth_events VALUES('+','.join('?' for _ in v)+')',v)
  self.store._db.commit();result=self.select();self.assertTrue(result['budgetExhausted']);self.assertEqual(result['items'],[]);ordinary=self.store.recall({'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'query':'用户偏好简洁回复','limit':5});self.assertTrue(ordinary['items'])
 def test_actual_write_journal_commit_populates_growth_atomically_and_recovery_does_not_relearn(self):
  from core.memory.WriteJournal import WriteJournal
  journal=WriteJournal(self.store);source=H('journal-source');text='我平时喜欢简洁回复。';body={'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'sourceIds':[source],'requestId':'journal-growth','expectedGeneration':0,'observations':[{'subjectId':S,'subject':'用户','sourceId':source,'text':text,'sourceText':text,'at':self.at,'originalLength':len(text)}]}
  queued=journal.enqueue(body);job=journal.claim({'accountScope':A,'chatKey':CHAT,'workerId':'synthetic-writer','leaseMs':30000})['items'][0]
  commit={**body,'writeJobId':queued['jobId'],'writeLeaseToken':job['leaseToken'],'items':[{'subjectId':S,'subject':'用户','kind':'preference','slot':'reply_style','content':'用户偏好简洁回复','sourceIds':[source],'confidence':.9,'importance':.7,'claimText':text}],'sourceRecords':[{'subjectId':S,'sourceId':source,'text':text,'observedAt':self.at,'role':'user'}]}
  saved=self.store.remember(commit);self.assertTrue(saved['ok']);before=self.select();self.assertTrue(before['items']);self.assertEqual(journal.status(body)['status'],'stored');self.store.remember(commit);self.assertEqual(before['revision'],self.select()['revision'])
 def test_fabricated_source_and_unknown_schema_are_rejected(self):
  with self.assertRaises(ValueError):self.g.ingest(self.body(type='user_turn',sourceIds=[H('never-observed')],batchId=H('fake'),observedAt=self.at))
  self.store._db.execute('DROP TABLE growth_schema');self.store._db.execute('CREATE TABLE growth_schema(version INTEGER)');self.store._db.execute('INSERT INTO growth_schema VALUES(99)');self.store._db.commit();self.assertFalse(has_schema(self.store._db))
  with self.assertRaises(ValueError):GrowthMemory(self.store)
  with self.assertRaises(ValueError):migrate(self.store,synthetic=True)
 def test_new_parent_version_invalidates_inherited_assessment(self):
  self.execution(cap='file_receive');claim=next(x for x in self.select('你能接收文件吗')['items'] if x['family']=='self');target=H('inherit-counter');host_grant(self,self.body(fromLogicalId=H(A+'\0assistant'),logicalId=target,claimIds=[claim['id']]));self.at+=86400000;self.execution(2,'failure',cap='file_receive');items=selected(self,self.body(logicalId=target,query='你能接收文件吗',modelKey=MODEL,toolIds=[H('wechat_file_receive@local-tool-boundary-v2')]))['items'];self.assertEqual(items,[])
 def test_only_verified_failure_learns_a_conditional_limit_not_unknown_or_global_inability(self):
  self.execution(outcome='failure');items=self.select('你能读取网页吗')['items'];self.assertTrue(any('失败' in x['content'] for x in items if x['family']=='self'));self.assertFalse(any('永远不能' in x['content'] for x in items))
 def test_corrupt_optional_growth_cannot_block_canonical_subject_deletion(self):
  mid,_=self.fact();self.execution();self.store._db.execute("UPDATE growth_events SET metadata='invalid-json' WHERE event_kind='execution'");self.store._db.commit();result=self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.assertTrue(result['ok']);self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],0);self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0],2);self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_record_tombstones').fetchone()[0],0);self.assertEqual(self.select('你能读取网页吗')['items'],[])
 def test_library_migration_and_rollback_also_require_a_synthetic_path(self):
  original=self.store.db_path;self.store.db_path=str(ROOT/'state/memory/memory.sqlite3')
  try:
   with self.assertRaises(ValueError):migrate(self.store,synthetic=True)
   with self.assertRaises(ValueError):rollback(self.store,synthetic=True)
  finally:self.store.db_path=original
  self.assertTrue(has_schema(self.store._db))
 def test_objective_counterexample_can_weaken_an_old_belief_even_when_the_attempt_was_self_guided(self):
  self.execution();before=self.select('你能读取网页吗');claim=next(x for x in before['items'] if x['family']=='self');self.at+=86400000;self.execution(2,'failure',influence=[claim['id']]);after=self.select('你能读取网页吗');self.assertTrue(any('失败' in x['content'] for x in after['items'] if x['family']=='self'));self.assertNotEqual(before['revision'],after['revision'])
if __name__=='__main__':unittest.main()
"""Real native in-memory Store -> source checks -> offline date projection."""
import sys,unittest,json
from pathlib import Path
from datetime import date
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from core.memory.MemoryStore import MemoryStore
from prospective_projection import project_deadline

A='a'*64;P='b'*64;Q='c'*64;CHAT='wechat:private:99110004';N=1792497600000
TEXT='我承诺截止日期为2026-11-02归还星河项目资料。'

class ProspectiveProjectionTests(unittest.TestCase):
 def setUp(self):self.store=MemoryStore(':memory:',now=lambda:N)
 def tearDown(self):self.store.close()
 def put(self,text=TEXT,*,raw=None,subject=P,sources=None,source_extra=None,kind='commitment',request='seed',supersedes=None):
  raw=text if raw is None else raw;sources=sources or ['1'*64]
  item={'subjectId':subject,'subject':'合成成员','kind':kind,'slot':'return_documents','content':text,'claimText':text,'sourceIds':sources,'observedAt':N}
  if supersedes:item['supersedes']=supersedes
  records=[{'subjectId':subject,'sourceId':source,'text':raw,'observedAt':N,'originalLength':len(raw),**(source_extra or {})} for source in sources]
  r=self.store.remember({'accountScope':A,'chatKey':CHAT,'requestId':request,'expectedGeneration':0,'items':[item],'sourceRecords':records});self.assertTrue(r['ok']);return r['memoryIds'][0]
 def project(self,mid,**extra):
  return project_deadline(self.store,account_scope=A,chat_key=CHAT,subject_id=P,memory_id=mid,expected_generation=0,as_of_date='2026-10-29',**extra)
 def rows(self):
  return {table:[tuple(r) for r in self.store._db.execute('SELECT * FROM '+table+' ORDER BY rowid')] for table in ('memories','source_records','memory_time','memory_claims','scopes','requests','audit_events')}

 def test_explicit_date_is_pending_through_its_local_day_then_overdue_unverified(self):
  mid=self.put()
  for at,expected in [('2026-10-29','pending'),('2026-11-02','pending'),('2026-11-03','overdue_unverified')]:
   out=project_deadline(self.store,account_scope=A,chat_key=CHAT,subject_id=P,memory_id=mid,expected_generation=0,as_of_date=at)
   self.assertEqual(out['state'],expected);self.assertEqual(out['outcome'],'unknown');self.assertEqual(out['dueDate'],'2026-11-02');self.assertEqual(out['dateBoundary'],'inclusive_local_date');self.assertEqual(out['ioCalls'],{'scopeRead':1,'revalidate':2,'evidence':2});self.assertEqual(out['authority'],'snapshot_projection_only')

 def test_observation_time_never_becomes_the_deadline(self):
  mid=self.put();r=self.project(mid);self.assertEqual(r['dueDate'],'2026-11-02');self.assertEqual(r['state'],'pending');self.assertNotEqual(r['dueDate'],'2026-10-20')

 def test_an_event_or_plan_date_alone_is_not_a_deadline(self):
  for i,text in enumerate(['我计划2026-11-02归还星河项目资料。','我承诺2026-11-02参加星河项目会议。']):
   mid=self.put(text,request='event'+str(i),sources=[format(i+2,'064x')]);out=self.project(mid);self.assertEqual(out['state'],'unknown');self.assertIsNone(out['dueDate'])

 def test_relative_conditional_negated_reported_quoted_and_multi_date_cases_stay_unknown(self):
  texts=['我承诺最迟明天归还星河项目资料。','我如果有空就承诺截止日期为2026-11-02归还资料。','我并未承诺截止日期为2026-11-02归还资料。','我的朋友承诺截止日期为2026-11-02归还资料。','“我承诺截止日期为2026-11-02归还资料。”','我承诺截止日期为2026-11-02，2026-11-03再确认资料。','我承诺最迟在2026-11-02前归还资料。','我承诺最迟2026-11-02下午5点归还资料。']
  for i,text in enumerate(texts):
   with self.subTest(text=text):
    mid=self.put(text,request='unknown'+str(i),sources=[format(i+20,'064x')]);out=self.project(mid);self.assertEqual(out['state'],'unknown');self.assertEqual(out['outcome'],'unknown');self.assertEqual(out['sourceIds'],[])

 def test_explicit_outcome_is_not_promoted_to_kept_broken_or_cancelled_here(self):
  for i,tail in enumerate(['资料已经归还。','我已取消这个约定。']):
   mid=self.put(TEXT+tail,request='outcome'+str(i),sources=[format(i+40,'064x')]);out=self.project(mid);self.assertEqual(out['state'],'unknown');self.assertEqual(out['reason'],'outcome_requires_version_protocol');self.assertEqual(out['outcome'],'unknown')

 def test_user_reporting_someone_else_or_an_example_does_not_create_personal_agenda(self):
  for i,text in enumerate(['我听到朋友承诺截止日期为2026-11-02归还资料。','我举例说承诺截止日期为2026-11-02归还资料。','我开玩笑承诺截止日期为2026-11-02归还资料。']):
   mid=self.put(text,request='reported'+str(i),sources=[format(i+70,'064x')]);self.assertEqual(self.project(mid)['state'],'unknown')

 def test_atomic_binding_and_complete_source_extent_are_required(self):
  cases=[('朋友说：'+TEXT,{}),(TEXT,{'truncated':True,'originalLength':len(TEXT)+20}),(TEXT,{'sourceStart':5,'originalLength':len(TEXT)+5})]
  for i,(raw,extent) in enumerate(cases):
   mid=self.put(raw=raw,source_extra=extent,request='extent'+str(i),sources=[format(i+50,'064x')]);out=self.project(mid);self.assertEqual(out['state'],'unknown');self.assertEqual(out['reason'],'no_complete_atomic_source')

 def test_scopes_are_not_created_by_foreign_or_empty_projection(self):
  mid=self.put();before=self.store._db.total_changes
  for kwargs in [{'account_scope':'d'*64},{'chat_key':'wechat:group:99110004'},{'subject_id':Q}]:
   args={'account_scope':A,'chat_key':CHAT,'subject_id':P,'memory_id':mid,'expected_generation':0,'as_of_date':'2026-10-29',**kwargs};out=project_deadline(self.store,**args);self.assertEqual(out['state'],'unknown');self.assertEqual(out['sourceIds'],[])
  self.assertEqual(self.store._db.total_changes,before)

 def test_no_clock_or_timezone_is_invented_from_missing_invalid_date(self):
  mid=self.put()
  for value in [None,'not-a-date','2026-02-30',1792497600000]:
   out=project_deadline(self.store,account_scope=A,chat_key=CHAT,subject_id=P,memory_id=mid,expected_generation=0,as_of_date=value);self.assertEqual(out['state'],'unknown');self.assertEqual(out['ioCalls'],{'scopeRead':0,'revalidate':0,'evidence':0});self.assertIsNone(out['asOfDate'])

 def test_stale_generation_non_commitment_and_no_source_fail_closed(self):
  mid=self.put(kind='fact');out=self.project(mid);self.assertEqual(out['state'],'unknown')
  stale=project_deadline(self.store,account_scope=A,chat_key=CHAT,subject_id=P,memory_id=mid,expected_generation=1,as_of_date=date(2026,10,29));self.assertEqual(stale['reason'],'scope_unavailable_or_stale')
  legacy=self.store.remember({'accountScope':A,'chatKey':CHAT,'requestId':'legacy','expectedGeneration':0,'items':[{'subjectId':P,'subject':'合成成员','kind':'commitment','slot':'other','content':TEXT,'sourceIds':['f'*64]}]})['memoryIds'][0];self.assertEqual(self.project(legacy)['state'],'unknown')

 def test_failure_then_retry_has_no_settlement_or_fact_write(self):
  mid=self.put();before=self.rows();changes=self.store._db.total_changes
  with patch.object(self.store,'evidence',side_effect=RuntimeError('SECRET foreign source payload')):
   failed=self.project(mid)
  self.assertEqual(failed['state'],'unknown');self.assertEqual(failed['reason'],'evidence_read_failed_or_stale');self.assertNotIn('SECRET',json.dumps(failed))
  first,second=self.project(mid),self.project(mid);self.assertEqual(first,second);self.assertEqual(first['state'],'pending');self.assertEqual(self.rows(),before);self.assertEqual(self.store._db.total_changes,changes);self.assertNotIn('settled',first)

 def test_same_snapshot_in_fresh_store_recomputes_without_new_facts(self):
  mid=self.put();first=self.project(mid);clone=MemoryStore(':memory:',now=lambda:N)
  try:
   self.store._db.backup(clone._db);before=clone._db.total_changes
   again=project_deadline(clone,account_scope=A,chat_key=CHAT,subject_id=P,memory_id=mid,expected_generation=0,as_of_date='2026-10-29');self.assertEqual(first,again);self.assertEqual(clone._db.total_changes,before);self.assertEqual(clone.stats({'accountScope':A,'chatKey':CHAT})['active'],1)
  finally:clone.close()

 def test_revocation_after_evidence_invalidates_projection(self):
  mid=self.put();original=self.store.evidence;count=[0]
  def revoke(body):
   result=original(body);count[0]+=1
   if count[0]==1:
    with self.store._lock:self.store._db.execute('DELETE FROM sources WHERE source_id=?',('1'*64,));self.store._db.commit()
   return result
  with patch.object(self.store,'evidence',side_effect=revoke):out=self.project(mid)
  self.assertEqual(out['state'],'unknown');self.assertEqual(out['reason'],'version_or_source_changed');self.assertEqual(out['sourceIds'],[])

 def test_exact_witness_revoked_while_another_source_remains_is_not_reused(self):
  mid=self.put(sources=['1'*64,'2'*64]);original=self.store.evidence;count=[0]
  def revoke(body):
   count[0]+=1
   if count[0]==2:
    with self.store._lock:self.store._db.execute('DELETE FROM sources WHERE source_id=?',('1'*64,));self.store._db.commit()
   return original(body)
  with patch.object(self.store,'evidence',side_effect=revoke):out=self.project(mid)
  self.assertEqual(out['state'],'unknown');self.assertEqual(out['reason'],'source_witness_changed');self.assertEqual(self.project(mid)['state'],'pending')

 def test_same_generation_supersession_between_reads_rejects_old_version(self):
  mid=self.put();original=self.store.evidence;once=[False]
  def correct(body):
   result=original(body)
   if not once[0]:once[0]=True;self.put('我承诺截止日期为2026-11-05归还星河项目资料。',request='new-version',sources=['3'*64],supersedes=mid)
   return result
  with patch.object(self.store,'evidence',side_effect=correct):out=self.project(mid)
  self.assertEqual(out['state'],'unknown');self.assertEqual(out['reason'],'version_or_source_changed');self.assertEqual(self.store.context_state({'accountScope':A,'chatKey':CHAT})['generation'],0)

if __name__=='__main__':unittest.main(verbosity=2)

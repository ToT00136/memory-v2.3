"""Existing promise evidence remains unknown after a date passes; no new lifecycle."""
import sys,unittest
from pathlib import Path
from datetime import datetime,timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore

class CommitmentEvidenceBoundaryTests(unittest.TestCase):
 def check_no_inferred_outcome(self,text):
  clock=[int(datetime(2026,10,20,12,tzinfo=timezone.utc).timestamp()*1000)];store=MemoryStore(':memory:',now=lambda:clock[0]);scope={'accountScope':'a'*64,'chatKey':'wechat:private:99110004'};subject='b'*64;source='c'*64
  try:
   saved=store.remember({**scope,'requestId':'promise-original','expectedGeneration':0,'items':[{'subjectId':subject,'subject':'测试成员','kind':'commitment','slot':'return_documents','content':text,'claimText':text,'sourceIds':[source],'observedAt':clock[0]}],'sourceRecords':[{'subjectId':subject,'sourceId':source,'text':text,'observedAt':clock[0]}]});mid=saved['memoryIds'][0]
   def view():return store.revalidate({**scope,'subjectIds':[subject],'memoryIds':[mid],'expectedGeneration':saved['generation']})['items'][0]
   before=view();raw_before=tuple(store._db.execute('SELECT content,observed_at,created_at,updated_at FROM memories WHERE id=?',(mid,)).fetchone());date_before=tuple(store._db.execute('SELECT event_start,event_end,event_status FROM memory_time WHERE memory_id=?',(mid,)).fetchone())
   clock[0]+=90*86400000;after=view();evidence=store.evidence({**scope,'subjectIds':[subject],'memoryIds':[mid],'expectedGeneration':saved['generation'],'maxChars':1200})['items'][0]
   self.assertEqual(after['kind'],'commitment');self.assertEqual(after['status'],'current');self.assertEqual(after['id'],mid);self.assertEqual(after['content'],before['content']);self.assertEqual(tuple(store._db.execute('SELECT content,observed_at,created_at,updated_at FROM memories WHERE id=?',(mid,)).fetchone()),raw_before);self.assertEqual(tuple(store._db.execute('SELECT event_start,event_end,event_status FROM memory_time WHERE memory_id=?',(mid,)).fetchone()),date_before)
   self.assertEqual(evidence['text'],text);self.assertEqual(evidence['observedAt'],before['observedAt']);self.assertNotIn('fulfilmentState',after);self.assertNotIn('broken',after);self.assertNotIn('kept',after)
   print('Elapsed-date control: original commitment and source unchanged; no fulfilment/breach conclusion is inferred.')
  finally:store.close()

 def test_elapsed_planned_date_does_not_rewrite_commitment_fact_or_evidence(self):
  self.check_no_inferred_outcome('我计划2026-10-21归还星河项目资料。')

 def test_explicit_promise_deadline_passes_without_evidence_of_fulfilment_or_breach(self):
  self.check_no_inferred_outcome('我承诺最迟在2026-10-21前归还星河项目资料。')

if __name__=='__main__':unittest.main(verbosity=2)

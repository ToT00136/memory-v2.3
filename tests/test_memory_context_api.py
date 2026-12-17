import sys,json,threading,unittest,urllib.request,urllib.error,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.MemoryService import MemoryApplication,ThreadingHTTPServer,Handler
A='a'*64;P='b'*64;Q='c'*64;CHAT='wechat:private:99000001'
class ContextApiTests(unittest.TestCase):
 def setUp(self):
  parent=Path(__file__).resolve().parents[1]/'runtime/test-data';parent.mkdir(parents=True,exist_ok=True)
  self.tmp=tempfile.TemporaryDirectory(dir=parent);root=Path(self.tmp.name);(root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
  (root/'config/wechatagent.json').write_text(json.dumps({'memory':{'enabled':True,'journal':{'enabled':True},'retrieval':{'enabled':True},'reranker':{'enabled':False},'organization':{'enabled':False}},'wechat':{'whitelist':{'private':[99000001,99000002],'groups':[]}}}),encoding='utf-8')
  (root/'state/weflow/active-account.json').write_text(json.dumps({'id':A}),encoding='utf-8');self.app=MemoryApplication(root);self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.app=self.app;self.server.daemon_threads=True;self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
 def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join();self.app.close();self.tmp.cleanup()
 def rpc(self,route,data):
  req=urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}'+route,json.dumps({'accountScope':A,'chatKey':CHAT,**data}).encode(),{'Authorization':'Bearer '+self.app.token,'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(req,timeout=3) as r:return r.status,json.load(r)
  except urllib.error.HTTPError as e:return e.code,json.loads(e.read())
 def put(self,n,content,*,slot='study_language',subject=P,source=None,kind='fact',quote=None,topic=None,at=None,anchor=None):
  src=format(n,'064x');at=at or int(time.time()*1000);raw=source or content
  item={'subjectId':subject,'subject':'person','kind':kind,'slot':slot,'content':content,'claimText':quote or content,'sourceIds':[src]}
  if topic:item['topicKey']=topic
  record={'subjectId':subject,'sourceId':src,'text':raw,'observedAt':at,'originalLength':len(raw)}
  if anchor:record['anchorDate']=anchor
  code,result=self.rpc('/remember',{'requestId':'r'+str(n),'expectedGeneration':0,'items':[item],'sourceRecords':[record]});self.assertEqual(code,200,result);return result['memoryIds'][0]
 def test_scoped_context_references_are_authoritative_and_forget_invalidates(self):
  mid=self.put(1,'正在学习 Go 编程')
  request={'query':'那现在呢？','contextQuery':'那现在呢 study_language','referenceIds':[mid],'referenceGeneration':0,'subjectIds':[P]}
  code,r=self.rpc('/recall',request);self.assertEqual(code,200);self.assertTrue(r['contextAccepted']);self.assertIn(mid,{i['id'] for i in r['items']})
  code,r=self.rpc('/recall',{**request,'subjectIds':[Q]});self.assertFalse(r['contextAccepted']);self.assertEqual(r['items'],[])
  self.rpc('/forget',{'subjectId':P});code,r=self.rpc('/recall',request);self.assertFalse(r['contextAccepted']);self.assertEqual(r['items'],[])
 def test_episode_references_expand_only_matching_scoped_topic(self):
  first=self.put(1,'星河计划开始设计',slot='project_design',topic='星河')
  second=self.put(2,'星河计划已经完成开发',slot='project_development',topic='星河')
  self.put(3,'星河计划正在暂停',slot='project_development',topic='星河',subject=Q)
  code,r=self.rpc('/recall',{'query':'那后来呢？','contextQuery':'星河后来进展','referenceIds':[first],'referenceGeneration':0,'subjectIds':[P]})
  self.assertEqual(code,200,r);self.assertTrue(r['episodes']);self.assertTrue({first,second}.issubset({x['id'] for x in r['items']}),r);self.assertTrue(all(x['subjectId']==P for x in r['items']))
 def test_source_supported_conflict_does_not_choose_a_side_or_confuse_parallel_preferences(self):
  yes=self.put(1,'偏好辣味',slot='diet_preference',source='我喜欢辣味',quote='我喜欢辣味',kind='preference')
  no=self.put(2,'不爱辣味',slot='diet_preference',source='我不喜欢辣味',quote='我不喜欢辣味',kind='preference')
  code,r=self.rpc('/recall',{'query':'不爱辣味','subjectIds':[P]});self.assertEqual(code,200);self.assertTrue(r['hasConflict']);self.assertEqual({x['id'] for x in r['items']},{yes,no})
  self.rpc('/forget',{'memoryId':yes});code,r=self.rpc('/recall',{'query':'不爱辣味','subjectIds':[P]});self.assertFalse(r['hasConflict']);self.assertEqual(r['items'][0]['claimState'],'current')
 def test_event_time_range_uses_occurrence_not_record_time(self):
  old=self.put(1,'2026-09-20参加面试',slot='interview',kind='event')
  new=self.put(2,'2026-10-20参加面试',slot='interview',kind='event')
  rows=self.app.store.recall({'accountScope':A,'chatKey':CHAT,'subjectIds':[P],'query':'参加面试','timeRange':{'start':'2026-10-01','end':'2026-10-31'}})['items']
  self.assertEqual({x['id'] for x in rows},{new});self.assertNotIn(old,{x['id'] for x in rows})
 def test_same_relative_event_on_different_days_remains_two_events(self):
  from datetime import datetime,timezone
  one=int(datetime(2026,10,25,12,tzinfo=timezone.utc).timestamp()*1000);two=one+86400000
  first=self.put(1,'明天开会讨论项目',slot='meeting',kind='commitment',at=one,anchor='2026-10-25')
  second=self.put(2,'明天开会讨论项目',slot='meeting',kind='commitment',at=two,anchor='2026-10-26')
  self.assertNotEqual(first,second)
 def test_ambiguous_reference_asks_without_searching_unrelated_facts(self):
  self.put(1,'正在学习 Go 编程')
  code,r=self.rpc('/recall',{'query':'那件事呢？','subjectIds':[P],'needsClarification':True});self.assertEqual(code,200);self.assertEqual(r['plan']['action'],'clarify');self.assertEqual(r['items'],[])
if __name__=='__main__':unittest.main(verbosity=2)

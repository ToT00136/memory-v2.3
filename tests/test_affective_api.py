"""Real HTTP checks for source-backed emotion history and scoped WMM recall."""
import json, sys, tempfile, threading, time, unittest, urllib.request, urllib.error
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from services.MemoryService import MemoryApplication,ThreadingHTTPServer,Handler
ACCOUNT='a'*64;OTHER_ACCOUNT='e'*64;MEMBER='b'*64;OTHER='c'*64
CHAT='wechat:private:99110004';OTHER_CHAT='wechat:private:99110005'

class AffectiveApiTests(unittest.TestCase):
 def setUp(self):
  parent=ROOT/'runtime'/'test-data';parent.mkdir(parents=True,exist_ok=True)
  self.tmp=tempfile.TemporaryDirectory(dir=parent);root=Path(self.tmp.name)
  (root/'config').mkdir();(root/'state'/'weflow').mkdir(parents=True)
  config={'memory':{'enabled':True,'emotion':{'enabled':True},'wormhole':{'enabled':True,'limit':2},
   'retrieval':{'enabled':True,'candidateLimit':12,'implicitLimit':2,'explicitLimit':1,'evidenceLimit':2,'evidenceChars':800,'minRerankScore':.05,'explicitMinRerankScore':.005},
   'journal':{'enabled':False},'organization':{'enabled':False},'embedding':{'backend':'lexical','modelDir':'','vendorDir':''},'reranker':{'enabled':False}},
   'wechat':{'whitelist':{'private':[99110004,99110005],'groups':[]}}}
  (root/'config'/'wechatagent.json').write_text(json.dumps(config),encoding='utf-8')
  (root/'state'/'weflow'/'active-account.json').write_text(json.dumps({'id':ACCOUNT}),encoding='utf-8')
  self.app=MemoryApplication(root);self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
  self.server.app=self.app;self.server.daemon_threads=True
  self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

 def tearDown(self):
  self.server.shutdown();self.server.server_close();self.thread.join();self.app.close();self.tmp.cleanup()

 def rpc(self,path,chat,body=None,account=ACCOUNT):
  payload={'accountScope':account,'chatKey':chat,**(body or {})}
  request=urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}'+path,
   json.dumps(payload,ensure_ascii=False).encode('utf-8'),
   {'Authorization':'Bearer '+self.app.token,'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(request,timeout=5) as response:return response.status,json.load(response)
  except urllib.error.HTTPError as error:return error.code,json.loads(error.read())

 def put(self,n,chat,content,topic,source,emotion=None,*,subject=MEMBER,account=ACCOUNT,slot='project_stage'):
  source_id=f'{n:064x}';scope={'accountScope':account,'chatKey':chat}
  generation=self.app.store.stats(scope)['generation']
  item={'subjectId':subject,'subject':'测试成员','kind':'event','slot':slot,'content':content,'topicKey':topic,
   'claimText':content,'importance':.8,'confidence':.95,'sourceIds':[source_id]}
  if emotion is not None:item['emotion']={**emotion,'sourceId':source_id}
  status,result=self.rpc('/remember',chat,{'requestId':f'affect-{n}','expectedGeneration':generation,'items':[item],
   'sourceRecords':[{'subjectId':subject,'sourceId':source_id,'text':source,'observedAt':int(time.time()*1000)}]},account)
  self.assertEqual(status,200,result);self.assertTrue(result.get('ok'),result)
  return result['memoryIds'][0],source_id

 @staticmethod
 def emotion(label,quote,*,current=True,valence=-.65,arousal=.72,dominance=.3,intensity=.9):
  return {'label':label,'evidenceText':quote,'valence':valence,'arousal':arousal,'dominance':dominance,
   'intensity':intensity,'confidence':.95,'current':current}

 def recall_with_context(self,query,seeds,*,chat=CHAT,subject=MEMBER):
  scope={'accountScope':ACCOUNT,'chatKey':chat};generation=self.app.store.stats(scope)['generation']
  return self.rpc('/recall',chat,{'query':query,'contextQuery':'星河项目复审申请未通过','referenceIds':seeds,
   'referenceGeneration':generation,'subjectIds':[subject],'limit':8})

 def test_literal_emotion_history_and_cross_topic_same_entity_recall(self):
  declined,_=self.put(1,CHAT,'星河项目复审申请未通过','星河项目复审',
   '星河项目复审申请未通过。那时我非常失望。',
   self.emotion('disappointed','我非常失望',current=False))
  current,_=self.put(2,CHAT,'星河项目复审申请未通过','星河项目复审',
   '星河项目复审申请未通过。我现在安心多了。',
   self.emotion('calm','我现在安心多了',current=True,valence=.56,arousal=.25,dominance=.62,intensity=.74))
  self.assertEqual(current,declined,'two sourced emotion events belong to the same deduplicated fact')
  passed,_=self.put(3,CHAT,'星河项目复审进展随后通过','星河项目复审进展',
   '星河项目复审进展随后通过。后来我特别兴奋。',
   self.emotion('excited','我特别兴奋',current=True,valence=.75,arousal=.91,dominance=.67,intensity=.96),slot='review_stage')
  unrelated,_=self.put(4,CHAT,'月光项目报奖未通过','月光项目',
   '月光项目报奖未通过。我非常失望。',self.emotion('disappointed','我非常失望',current=True))
  foreign,_=self.put(5,OTHER_CHAT,'星河项目复审期间顺利','星河项目复审',
   '星河项目复审期间我很兴奋。',self.emotion('excited','我很兴奋',current=True,valence=.75,arousal=.88,dominance=.65,intensity=.9))

  code,history=self.rpc('/emotion-history',CHAT,{'subjectIds':[MEMBER],'memoryIds':[declined],'expectedGeneration':0,'limit':4})
  self.assertEqual(code,200,history);self.assertFalse(history['stale'])
  self.assertEqual({(e['label'],e['current']) for e in history['items'][0]['emotions']},
   {('disappointed',False),('calm',True)})
  self.assertTrue(all('evidenceText' not in e and 'sourceId' not in e for e in history['items'][0]['emotions']))

  code,expanded=self.recall_with_context('星河项目复审前后的心情如何？',[declined])
  self.assertEqual(code,200,expanded);self.assertFalse(expanded.get('stale',False))
  ids={item['id'] for item in expanded['items']}
  self.assertIn(declined,ids);self.assertIn(passed,ids)
  self.assertTrue(any(edge['memoryId']==passed and edge['linkType']=='shared_entity' for edge in expanded.get('wormholeLinks',[])),expanded.get('wormholeLinks'))
  self.assertNotIn(unrelated,ids,'matching affect alone must not retrieve another project')
  self.assertNotIn(foreign,ids,'same named entity in another chat must remain isolated')
  self.assertTrue(all(item['subjectId']==MEMBER for item in expanded['items']))
  self.assertTrue(any(row['memoryId']==declined and any(e['label']=='disappointed' for e in row['emotions'])
   for row in expanded.get('emotionHistory',[])))

 def test_history_endpoint_is_member_chat_account_and_generation_scoped(self):
  memory_id,_=self.put(20,CHAT,'月光项目申请未通过','月光项目','月光项目申请未通过。那时我很失望。',
   self.emotion('disappointed','我很失望',current=False))
  base={'subjectIds':[MEMBER],'memoryIds':[memory_id],'expectedGeneration':0,'limit':4}
  status,valid=self.rpc('/emotion-history',CHAT,base)
  self.assertEqual(status,200);self.assertFalse(valid['stale']);self.assertFalse(valid['items'][0]['emotions'][0]['current'])
  status,wrong_subject=self.rpc('/emotion-history',CHAT,{**base,'subjectIds':[OTHER]})
  self.assertEqual(status,200);self.assertEqual(wrong_subject['items'],[])
  status,wrong_chat=self.rpc('/emotion-history',OTHER_CHAT,base)
  self.assertEqual(status,200);self.assertEqual(wrong_chat['items'],[])
  status,wrong_account=self.rpc('/emotion-history',CHAT,base,account=OTHER_ACCOUNT)
  self.assertEqual(status,403)
  forget_status,forgot=self.rpc('/forget',CHAT,{'memoryId':memory_id})
  self.assertEqual(forget_status,200);self.assertTrue(forgot['ok'])
  status,stale=self.rpc('/emotion-history',CHAT,base)
  self.assertEqual(status,200);self.assertTrue(stale['stale']);self.assertEqual(stale['items'],[])

if __name__=='__main__':unittest.main(verbosity=2)

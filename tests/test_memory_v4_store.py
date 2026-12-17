import sys, tempfile, unittest, importlib.util
from pathlib import Path
ROOT=Path(__file__).parents[1]
SCRIPT=ROOT/'platform'/'scripts'
sys.path.insert(0,str(SCRIPT))
spec=importlib.util.spec_from_file_location('memory_store_v4',SCRIPT/'memory_store.py')
ms=importlib.util.module_from_spec(spec); spec.loader.exec_module(ms)
A='a'*64; S='b'*64; SRC='d'*64
class StoreV4(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.now=[1800000000000]
  self.s=ms.MemoryStore(Path(self.tmp.name)/'m.db',now=lambda:self.now[0])
  self.scope={'accountScope':A,'chatKey':'wechat:group:123'}
 def tearDown(self): self.s.close(); self.tmp.cleanup()
 def add(self,req,content,**kw):
  item=dict(subjectId=S,subject='A',kind='fact',content=content,importance=.8,confidence=.9,sourceIds=[SRC],observedAt=self.now[0]); item.update(kw)
  return self.s.remember({**self.scope,'requestId':req,'expectedGeneration':self.s.stats(self.scope)['generation'],'items':[item], 'sourceRecords':[dict(subjectId=S,sourceId=SRC,text='原始消息片段',observedAt=self.now[0])]})
 def test_evidence_current_historical_and_chain_forget(self):
  one=self.add('r1','A 喜欢简短回答',slot='reply-style')['memoryIds'][0]
  two=self.add('r2','A 喜欢详细回答',slot='reply-style',sourceIds=['new-source'],supersedes=one)['memoryIds'][0]
  now=self.s.recall({**self.scope,'query':'喜欢详细回答'})['items']
  hist=self.s.recall({**self.scope,'query':'喜欢简短回答','includeSuperseded':True})['items']
  self.assertTrue(now and now[0]['status']=='current'); self.assertTrue(hist and hist[0]['status']=='superseded')
  self.assertEqual(self.s.recall({**self.scope,'query':'喜欢简短回答'})['items'],[])
  self.assertEqual(self.s.forget({**self.scope,'memoryId':two})['forgotten'],2)
  self.assertEqual(self.s.stats(self.scope)['total'],0)
 def test_shared_source_forget_preserves_original_and_other_interpretation(self):
  item1=dict(subjectId=S,subject='A',kind='fact',content='A 喜欢咖啡饮品',importance=.8,confidence=.9,sourceIds=[SRC],observedAt=self.now[0])
  item2=dict(subjectId=S,subject='A',kind='fact',content='A 周末徒步活动',importance=.8,confidence=.9,sourceIds=[SRC],observedAt=self.now[0])
  self.s.remember({**self.scope,'requestId':'shared','expectedGeneration':0,'items':[item1,item2],'sourceRecords':[dict(subjectId=S,sourceId=SRC,text='共享原话资料',observedAt=self.now[0])]})
  mids=[r[0] for r in self.s._db.execute('select id from memories order by content')]
  self.s.forget({**self.scope,'memoryId':mids[0]})
  self.assertEqual(self.s._db.execute('select count(*) from source_records').fetchone()[0],1)
  self.assertEqual(self.s.stats(self.scope)['active'],1)
  self.assertEqual(self.s._db.execute('select count(*) from source_record_tombstones').fetchone()[0],0)
  result=self.s.remember({**self.scope,'requestId':'new-replay','expectedGeneration':1,'items':[item2],'sourceRecords':[dict(subjectId=S,sourceId=SRC,text='试图重放',observedAt=self.now[0])]})
  self.assertEqual(result['sourceRecordsStored'],0)
  self.assertEqual(self.s._db.execute('select count(*) from source_records').fetchone()[0],1)
 def test_revalidate_scope_generation_and_no_embedding(self):
  m=self.add('x','普通事实内容')['memoryIds'][0]
  def fail(_): raise AssertionError('embedding called')
  self.s.embedder=type('E',(),{'encode':staticmethod(fail)})()
  good=self.s.revalidate({**self.scope,'expectedGeneration':0,'memoryIds':[m],'subjectIds':[S]})
  self.assertEqual(good['items'][0]['id'],m)
  wrong=self.s.revalidate({**self.scope,'expectedGeneration':0,'memoryIds':[m],'subjectIds':['c'*64]})
  self.assertEqual(wrong['items'],[])
  stale=self.s.revalidate({**self.scope,'expectedGeneration':4,'memoryIds':[m]})
  self.assertTrue(stale['stale'])

 def test_candidate_only_is_scoped_bounded_and_default_threshold_is_unchanged(self):
  class LowSimilarity:
   name='low'; dimension=2
   def encode(self,texts): return [[1.0,0.0] if t=='query' else [0.49,(1-0.49**2)**0.5] for t in texts]
  self.s.embedder=LowSimilarity()
  m=self.add('low','unrelated stored fact')['memoryIds'][0]
  # Candidate pool includes the scoped best vector below the legacy threshold.
  candidates=self.s.recall({**self.scope,'query':'query','candidateOnly':True,'limit':12})['items']
  self.assertEqual([x['id'] for x in candidates],[m])
  self.assertAlmostEqual(candidates[0]['semanticScore'],.49,places=5)
  self.assertFalse(candidates[0]['lexicalHit'])
  # Legacy default continues to enforce the configured cosine gate.
  self.assertEqual(self.s.recall({**self.scope,'query':'query'})['items'],[])
  # The candidate pool does not leak records across account/chat/subject scope.
  self.assertEqual(self.s.recall({**self.scope,'query':'query','candidateOnly':True,'subjectIds':['c'*64]})['items'],[])


 def test_link_delete_preserves_shared_excerpt(self):
  item1=dict(subjectId=S,subject='A',kind='fact',content='A 喜欢咖啡饮品',importance=.8,confidence=.9,sourceIds=[SRC],observedAt=self.now[0])
  item2=dict(subjectId=S,subject='A',kind='fact',content='A 周末徒步活动',importance=.8,confidence=.9,sourceIds=[SRC],observedAt=self.now[0])
  self.s.remember({**self.scope,'requestId':'legacy-shared','expectedGeneration':0,'items':[item1,item2],'sourceRecords':[dict(subjectId=S,sourceId=SRC,text='需要清除的原始片段',observedAt=self.now[0])]})
  target=self.s._db.execute("select memory_id from sources order by norm_content limit 1").fetchone()[0]
  # Simulate the V3 forget path: delete source link without any V4 cleanup code.
  self.s._db.execute('delete from sources where memory_id=?',(target,)); self.s._db.commit()
  self.assertEqual(self.s._db.execute('select count(*) from source_records').fetchone()[0],1)
  self.assertEqual(self.s._db.execute('select count(*) from source_record_tombstones where account=? and chat=? and subject_id=? and source_id=?',(A,self.scope['chatKey'],S,SRC)).fetchone()[0],0)
  self.assertEqual(self.s.stats(self.scope)['active'],2) # direct unlink changes neither canonical fact

if __name__=='__main__': unittest.main()

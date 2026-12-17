import sys, tempfile, unittest
from pathlib import Path
from datetime import datetime, timezone
sys.path.insert(0, str(Path(__file__).parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.TemporalMemory import TemporalMemory

ACCOUNT='a'*64; SUBJECT='b'*64; CHAT='wechat:group:123'

def ms(s): return int(datetime.strptime(s,'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()*1000)
class MemorySemanticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parents[1]/'work')
        self.now=ms('2026-10-27')+3600000
        self.store=MemoryStore(Path(self.tmp.name)/'semantics.sqlite',now=lambda:self.now)
        self.scope={'accountScope':ACCOUNT,'chatKey':CHAT}
    def tearDown(self): self.store.close(); self.tmp.cleanup()
    def put(self, content, req, src, **extra):
        rec={'subjectId':SUBJECT,'sourceId':src,'text':extra.pop('sourceText',content),'observedAt':self.now,'truncated':extra.pop('truncated',False)}
        if 'originalLength' in extra: rec['originalLength']=extra.pop('originalLength')
        if 'sourceStart' in extra: rec['sourceStart']=extra.pop('sourceStart')
        if 'anchorDate' in extra: rec['anchorDate']=extra.pop('anchorDate')
        item={'subjectId':SUBJECT,'subject':'A','kind':'fact','content':content,'sourceIds':[src],'slot':extra.pop('slot',None),**extra}
        return self.store.remember({**self.scope,'requestId':req,'expectedGeneration':0,'items':[item],'sourceRecords':[rec]})
    def test_source_bounds_and_truncation_are_monotonic(self):
        src='1'*64
        self.put('已知事实A','r1',src,sourceText='已知事实A 原文',truncated=True,originalLength=20,sourceStart=3)
        result=self.store.evidence({**self.scope,'subjectIds':[SUBJECT],'expectedGeneration':0,'memoryIds':self.store.recall({**self.scope,'query':'已知事实A'})['items'][:1] and [self.store.recall({**self.scope,'query':'已知事实A'})['items'][0]['id']]})
        row=result['items'][0]
        self.assertTrue(row['truncated']); self.assertEqual(row['sourceLength'],20); self.assertEqual(row['sourceStart'],3)
        with self.assertRaises(ValueError): self.put('另一个事实B','r2','2'*64,originalLength=2)
    def test_relative_time_needs_source_anchor_and_absolute_date_is_day_precision(self):
        self.assertIsNone(TemporalMemory.parse('昨天开会',self.now))
        self.assertEqual(TemporalMemory.parse('2026-10-26开会')['precision'],'day')
        src='3'*64
        out=self.put('小明昨天计划参加会议','r3',src,sourceText='小明昨天计划参加会议',anchorDate='2026-10-27')
        mid=out['memoryIds'][0]
        meta=self.store.revalidate({**self.scope,'memoryIds':[mid],'expectedGeneration':0})['items'][0]
        self.assertEqual(meta['temporal']['eventStart'],'2026-10-26')
        self.assertEqual(meta['temporal']['observedAt'],self.now)
    def test_opposition_disputes_same_slot_but_parallel_languages_do_not(self):
        first=self.put('我喜欢咖啡','r4','4'*64,sourceText='我喜欢咖啡',slot='drink')
        second=self.put('我不喜欢咖啡','r5','5'*64,sourceText='我不喜欢咖啡',slot='drink')
        ids=[first['memoryIds'][0],second['memoryIds'][0]]
        metas=self.store.revalidate({**self.scope,'memoryIds':ids,'expectedGeneration':0})['items']
        self.assertEqual({m['claimState'] for m in metas},{'disputed'})
        self.assertTrue(all(m['conflictIds'] for m in metas))
        self.put('我在学 Rust','r6','6'*64,sourceText='我在学 Rust',slot='skills')
        self.put('我在学 Go','r7','7'*64,sourceText='我在学 Go',slot='skills')
        rust=self.store.recall({**self.scope,'query':'Rust'})['items'][0]
        go=self.store.recall({**self.scope,'query':'Go'})['items'][0]
        self.assertNotEqual(rust['id'],go['id'])
        self.assertEqual(self.store.revalidate({**self.scope,'memoryIds':[rust['id']],'expectedGeneration':0})['items'][0]['claimState'],'current')
        self.store.forget({**self.scope,'memoryId':ids[0]})
        survivor=self.store.revalidate({**self.scope,'memoryIds':[ids[1]],'expectedGeneration':1})['items'][0]
        self.assertEqual(survivor['claimState'],'current'); self.assertEqual(survivor['conflictIds'],[])
    def test_absolute_and_approximate_date_and_fact_specific_cues(self):
        self.assertEqual(TemporalMemory.parse('2026-10-26',timezone_name='zone-that-is-not-installed')['eventStart'],'2026-10-26')
        approx=TemporalMemory.parse('约2026-10-26')
        self.assertEqual(approx['precision'],'approx_day'); self.assertIn('约',approx['text']); self.assertIsNone(approx['eventStart'])
        src='9'*64; source='昨天面试；明天复诊；约2026-10-29安排'
        body={**self.scope,'requestId':'multi-date','expectedGeneration':0,
            'sourceRecords':[{'subjectId':SUBJECT,'sourceId':src,'text':source,'observedAt':self.now,'anchorDate':'2026-10-27'}],
            'items':[{'subjectId':SUBJECT,'subject':'A','kind':'event','content':'明天复诊','sourceIds':[src]},
                     {'subjectId':SUBJECT,'subject':'A','kind':'event','content':'昨天面试','sourceIds':[src]},
                     {'subjectId':SUBJECT,'subject':'A','kind':'event','content':'约2026-10-29安排','sourceIds':[src]}]}
        out=self.store.remember(body); metas=self.store.revalidate({**self.scope,'memoryIds':out['memoryIds'],'expectedGeneration':0})['items']
        by_content={m['content']:m for m in metas}
        self.assertEqual(by_content['明天复诊']['temporal']['eventStart'],'2026-10-28')
        self.assertEqual(by_content['昨天面试']['temporal']['eventStart'],'2026-10-26')
        self.assertEqual(by_content['约2026-10-29安排']['temporal']['precision'],'approx_day')
    def test_source_text_preserves_whitespace_and_bounds_before_length_use(self):
        src='a'*64
        self.put('有用事实C','rspace',src,sourceText='  有用事实C  ',truncated=True,originalLength=13)
        item=self.store.recall({**self.scope,'query':'有用事实C'})['items'][0]
        ev=self.store.evidence({**self.scope,'subjectIds':[SUBJECT],'memoryIds':[item['id']],'expectedGeneration':0})['items'][0]
        self.assertEqual(ev['text'],'  有用事实C  ')
        bad={'subjectId':SUBJECT,'sourceId':'f'*64,'text':[], 'observedAt':self.now,'originalLength':100}
        with self.assertRaises(ValueError): self.store.remember({**self.scope,'requestId':'badtext','expectedGeneration':0,'items':[],'sourceRecords':[bad]})
    def test_literal_cited_topic_episode_and_forget(self):
        src='8'*64
        out=self.put('我们讨论行程安排','r8',src,sourceText='主题：旅行；我们讨论行程安排',topicKey='旅行')
        mid=out['memoryIds'][0]
        episodes=self.store.episodes({**self.scope,'memoryIds':[mid],'expectedGeneration':0})['items']
        self.assertEqual(len(episodes),1); self.assertEqual(episodes[0]['factIds'],[mid])
        forgotten=self.store.forget({**self.scope,'memoryId':mid})
        self.assertEqual(forgotten['forgotten'],1)
        self.assertEqual(self.store.episodes({**self.scope,'memoryIds':[mid],'expectedGeneration':1})['items'],[])

if __name__=='__main__': unittest.main()


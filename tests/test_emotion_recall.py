import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.memory.EmotionRecall import recall_emotions
from core.memory.MemoryStore import MemoryStore

ACCOUNT='a'*64
SUBJECT='b'*64
OTHER='c'*64
CHAT='wechat:private:49002'

class EmotionRecallTests(unittest.TestCase):
    def setUp(self):
        parent=ROOT/'runtime'/'test-temp';parent.mkdir(parents=True,exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=parent)
        self.clock=[1800000000000]
        self.store=MemoryStore(Path(self.tmp.name)/'memory.sqlite3',now=lambda:self.clock[0])
        self.scope={'accountScope':ACCOUNT,'chatKey':CHAT}

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def put(self,request,text,label,*,content='星河项目上线',subject=SUBJECT,source=None,observed=None):
        source=source or format(len(request)+10,'064x')
        observed=observed or self.clock[0]
        emotion={'label':label,'valence':{'sad':-.7,'happy':.7,'calm':.3,'relieved':.4}.get(label,-.4),
                 'arousal':.6,'dominance':.4,'intensity':.8,'confidence':.9,
                 'evidenceText':text,'sourceId':source}
        item={'subjectId':subject,'subject':'成员甲','kind':'event','slot':'project_event',
              'content':content,'importance':.7,'confidence':.9,'sourceIds':[source],
              'observedAt':observed,'emotion':emotion}
        body={**self.scope,'requestId':request,'expectedGeneration':self.store.stats(self.scope)['generation'],
              'items':[item],'sourceRecords':[{'subjectId':subject,'sourceId':source,'text':text,'observedAt':observed}]}
        result=self.store.remember(body)
        return result['memoryIds'][0]

    def call(self,query,*,subjects=None,limit=3,**extra):
        stats=self.store.stats(self.scope)
        return recall_emotions(self.store,{**self.scope,'query':query,'subjectIds':subjects or [SUBJECT],
            'expectedGeneration':stats['generation'],**extra},limit=limit)

    def test_only_explicit_emotional_history_question_uses_affect_axis(self):
        mid=self.put('happy','我很开心。','happy')
        current_statement=self.call('我现在很难过。')
        present_question=self.call('我现在很难过吗？')
        ordinary=self.call('这个项目是哪天上线的？')
        self.assertFalse(current_statement['eligible'])
        self.assertFalse(present_question['eligible'])
        self.assertFalse(ordinary['eligible'])
        result=self.call('以前哪件事让我特别开心？')
        self.assertTrue(result['eligible']);self.assertEqual(result['matchedLabels'],['happy'])
        self.assertEqual(result['items'][0]['id'],mid)
        negated=self.call('以前哪次我不开心？')
        self.assertFalse(negated['eligible'])

    def test_same_memory_different_emotion_events_are_searched_by_matched_past_label(self):
        old_at=self.clock[0]-30*86400000
        mid=self.put('old-sad','去年项目失败时，我很难过。','sad',
                     content='项目上线失败',source='d'*64,observed=old_at)
        self.clock[0]+=60_000
        same=self.put('current-calm','修好后我很安心。','calm',
                      content='项目上线失败',source='e'*64)
        self.assertEqual(same,mid)
        sad=self.call('以前哪件事让我难过？')
        calm=self.call('之前哪次我很安心？')
        self.assertEqual(sad['items'][0]['id'],mid)
        self.assertEqual(sad['items'][0]['emotionMatch']['label'],'sad')
        self.assertFalse(sad['items'][0]['emotionMatch']['current'])
        self.assertEqual(calm['items'][0]['emotionMatch']['label'],'calm')
        self.assertTrue(calm['items'][0]['emotionMatch']['current'])
        # Multiple PAD labels may share a literal feeling word; the shared
        # query label searches either explicit, sourced tag.
        self.put('alternate-calm','项目修好之后我很安心。','relieved',
                 content='项目上线恢复',source='9'*64)
        shared_word=self.call('以前哪件事让我很安心？')
        self.assertTrue(shared_word['items'])
        self.assertEqual(shared_word['matchedLabels'],['calm','relieved'])
        self.assertIn('项目上线失败',sad['items'][0]['content'])

    def test_source_quote_is_disclosed_only_when_both_requested_and_available(self):
        mid=self.put('quote-sad','项目失败之后，我很难过。','sad',source='f'*64)
        ordinary=self.call('以前哪件事让我难过？')
        self.assertNotIn('evidenceText',ordinary['items'][0]['emotionMatch'])
        explicit=self.call('以前哪次我很难过？原话是什么？',includeEvidence=True)
        item=next(x for x in explicit['items'] if x['id']==mid)
        self.assertEqual(item['emotionMatch']['evidenceText'],'项目失败之后，我很难过。')
        self.assertEqual(item['emotionMatch']['sourceId'],'f'*64)
        disabled=self.call('以前哪次我很难过？原话是什么？',includeEvidence=False)
        self.assertNotIn('evidenceText',disabled['items'][0]['emotionMatch'])

    def test_subject_account_chat_generation_and_forget_fences_remain_hard(self):
        mid=self.put('scope-sad','项目失败了，我很难过。','sad',source='1'*64)
        self.assertEqual(self.call('以前哪件事让我难过？',subjects=[OTHER])['items'],[])
        other_chat={**self.scope,'chatKey':'wechat:group:888'}
        b={**other_chat,'query':'以前哪件事让我难过？','subjectIds':[SUBJECT],
           'expectedGeneration':self.store.stats(other_chat)['generation']}
        self.assertEqual(recall_emotions(self.store,b)['items'],[])
        stale={**self.scope,'query':'以前哪件事让我难过？','subjectIds':[SUBJECT],
               'expectedGeneration':20}
        self.assertTrue(recall_emotions(self.store,stale)['stale'])
        self.store.forget({**self.scope,'memoryId':mid})
        after=self.call('以前哪件事让我难过？')
        self.assertEqual(after['items'],[])

    def test_superseded_emotion_memory_requires_explicit_history_flag(self):
        old=self.put('old-version','去年项目失败时，我很难过。','sad',
                     content='项目失败事件',source='3'*64,
                     observed=self.clock[0]-86400000)
        source='4'*64
        new={'subjectId':SUBJECT,'subject':'成员甲','kind':'event','slot':'project_event',
             'content':'项目失败事件已更正','importance':.7,'confidence':.9,
             'sourceIds':[source],'supersedes':old,'observedAt':self.clock[0]}
        self.store.remember({**self.scope,'requestId':'replace-old-emotion',
            'expectedGeneration':self.store.stats(self.scope)['generation'],'items':[new],
            'sourceRecords':[{'subjectId':SUBJECT,'sourceId':source,'text':'项目事件已更正。','observedAt':self.clock[0]}]})
        default=self.call('以前哪件事让我难过？')
        self.assertEqual(default['items'],[])
        historical=self.call('以前哪件事让我难过？',includeHistory=True)
        self.assertEqual(historical['items'][0]['id'],old)

    def test_final_exact_id_revalidation_catches_forget_during_recall(self):
        mid=self.put('race','我很难过。','sad',content='一次失败事件',source='5'*64)
        revalidate=self.store.revalidate
        once=[False]
        def forget_before_revalidation(body):
            if not once[0]:
                once[0]=True
                self.store.forget({**self.scope,'memoryId':mid})
            return revalidate(body)
        self.store.revalidate=forget_before_revalidation
        result=self.call('以前哪件事让我难过？')
        self.assertTrue(result['stale'])
        self.assertEqual(result['items'],[])

    def test_quoted_or_code_mentioned_emotion_does_not_trigger_recall(self):
        self.put('happy','我很开心。','happy')
        quoted='代码示例 '+chr(96)+'以前哪次让我开心？'+chr(96)
        for query in [quoted,'请解释这句话“以前哪次让我开心？”','我现在心情很难过。']:
            result=self.call(query)
            self.assertFalse(result['eligible'],query)

    def test_bounds_and_schema_flags_are_validated(self):
        self.put('happy','我很开心。','happy')
        with self.assertRaises(ValueError):self.call('以前哪次让我开心？',limit=0)
        with self.assertRaises(ValueError):self.call('以前哪次让我开心？',includeHistory='yes')
        no_force=self.call('以前哪次让我开心？')
        self.assertEqual(len(no_force['items']),1)

if __name__=='__main__':
    unittest.main(verbosity=2)

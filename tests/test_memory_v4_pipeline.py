import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'platform' / 'scripts'))
from memory_pipeline import MemoryPipeline
from memory_planner import plan_query
from memory_store import MemoryStore


class Store:
    def __init__(self, rows): self.rows, self.generation = rows, 7; self.calls=[]
    def context_state(self, b): return {'ok':True,'generation':self.generation,'items':[]}
    def recall(self, b):
        self.calls.append(b)
        rows=[r for r in self.rows if (not b.get('types') or r['memoryType'] in b['types'])
              and (not b.get('subjectIds') or r['subjectId'] in b['subjectIds'])
              and (b.get('includeSuperseded') or r.get('status','current')=='current')]
        return {'ok':True,'generation':self.generation,'items':rows[:b['limit']]}
    def revalidate(self,b):
        if b['expectedGeneration'] != self.generation: return {'ok':True,'stale':True,'generation':self.generation,'items':[]}
        rows=[r for r in self.rows if r['id'] in b['memoryIds'] and r['subjectId'] in b['subjectIds']
              and (b.get('includeSuperseded') or r.get('status','current')=='current')]
        return {'ok':True,'stale':False,'generation':self.generation,'items':rows}
    def evidence(self,b):
        return {'ok':True,'generation':self.generation,'items':[{'sourceId':'s','subjectId':'a'*64,'text':'quoted source','memoryIds':b['memoryIds']}]}

def row(id='m1', typ='profile', status='current', subject='a'*64):
    return {'id':id,'memoryType':typ,'status':status,'subjectId':subject,'content':id,
            'lexicalHit':True,'semanticScore':.8}

class RankSpy:
    def rank(self, q, items, budget_ms): return {'status':'reranked','items':[dict(x,rerankScore=.5) for x in reversed(items)]}

class LowHistoryRank:
    def rank(self, q, items, budget_ms): return {'status':'reranked','items':[dict(x,rerankScore=0.0) for x in items]}

class PipelineV4Tests(unittest.TestCase):
    def run_plan(self, query, rows, ranker=None, subjects=None):
        p=MemoryPipeline(object()); p.configure=lambda memory:None; p.reranker=ranker
        plan=plan_query(query, {'enabled':True,'candidateLimit':8,'implicitLimit':2,'explicitLimit':5,
                                'evidenceLimit':2,'evidenceChars':800})
        result=p._recall_impl(Store(rows), {'query':query,'accountScope':'b'*64,'chatKey':'wechat:private:1','plan':plan,'subjectIds':subjects},
                              {'reranker':{'enabled':bool(ranker)}})
        return result
    def test_history_explicit_and_evidence(self):
        q='我以前喜欢什么，后来改成什么？以前的原话'
        result=self.run_plan(q,[row('old',status='superseded'),row('new')],RankSpy(),['a'*64])
        self.assertEqual({x['id'] for x in result['items']},{'old','new'})
        self.assertTrue(result['evidence'])
        self.assertEqual(result['generation'],7)
    def test_subject_scope_and_filtered_fallback(self):
        result=self.run_plan('我平时喜欢吃什么？',[row('wrong',subject='c'*64)],subjects=['a'*64])
        self.assertEqual(result['items'],[])
    def test_empty_explicit_abstains_but_ordinary_does_not(self):
        explicit=self.run_plan('你还记得我之前说过什么吗？',[])
        ordinary=self.run_plan('请帮我解释这个概念',[])
        self.assertTrue(explicit['abstain']); self.assertFalse(ordinary['abstain'])
    def test_generation_change_fails_closed(self):
        store=Store([row()])
        store.context_state=lambda b:{'ok':True,'generation':7,'items':[]}
        def raced(b): store.generation=8; return {'ok':True,'generation':8,'items':store.rows}
        store.recall=raced
        p=MemoryPipeline(object()); p.configure=lambda m:None
        plan=plan_query('之前跟我说过什么？',{'enabled':True})
        result=p._recall_impl(store,{'query':'之前跟我说过什么？','accountScope':'b'*64,'chatKey':'wechat:private:1','plan':plan,'subjectIds':['a'*64]}, {})
        self.assertEqual(result['items'],[])
    def test_legacy_path_unchanged_when_no_plan(self):
        p=MemoryPipeline(object()); p.configure=lambda m:None
        class Legacy:
            def recall(self,b): return {'generation':1,'items':[]}
        result=p._recall_impl(Legacy(),{'query':'hello','accountScope':'x','chatKey':'y'}, {})
        self.assertIn('archiveRecall',result); self.assertNotIn('plan',result)
    def test_ranker_failure_falls_back(self):
        class Broken:
            def rank(self,*a,**k): raise RuntimeError('synthetic')
        result=self.run_plan('我平时喜欢吃什么？',[row()],Broken(),['a'*64])
        self.assertEqual([x['id'] for x in result['items']],['m1'])
        self.assertEqual(result['retrieval']['reranker']['status'],'failed_fallback')
    def test_typed_empty_uses_bounded_untyped_fallback(self):
        store=Store([row('record','event')])
        original=store.recall
        def typed_empty(b):
            if b.get('types'): store.calls.append(b); return {'ok':True,'generation':store.generation,'items':[]}
            return original(b)
        store.recall=typed_empty
        p=MemoryPipeline(object()); p.configure=lambda m:None
        plan=plan_query('我平时喜欢吃什么？',{'enabled':True})
        out=p._recall_impl(store,{'query':'我平时喜欢吃什么？','accountScope':'b'*64,'chatKey':'wechat:private:1',
            'plan':plan,'subjectIds':['a'*64]}, {})
        self.assertTrue(any(call.get('types') for call in store.calls))
        self.assertTrue(out['retrieval']['fallback'])
    def test_candidate_pool_enabled_and_cross_encoder_rejects_unrelated(self):
        class Capturing(Store):
            def __init__(self, rows): super().__init__(rows); self.candidate_only=[]
            def recall(self,b): self.candidate_only.append(b.get('candidateOnly',False)); return super().recall(b)
        store=Capturing([row('weak')])
        p=MemoryPipeline(object()); p.configure=lambda m:None
        class StrictRank:
            def rank(self,q,items,budget_ms): return {'status':'reranked','items':[]}
        p.reranker=StrictRank(); plan=plan_query('请回忆相关内容',{'enabled':True})
        result=p._recall_impl(store,{'query':'请回忆相关内容','accountScope':'b'*64,'chatKey':'wechat:private:1',
            'subjectIds':['a'*64],'plan':plan},{'reranker':{'enabled':True}})
        self.assertTrue(store.candidate_only[0]); self.assertEqual(result['items'],[])
    def test_reranker_failure_uses_original_relevance_gate(self):
        p=MemoryPipeline(object()); p.configure=lambda m:None
        class WeakStore(Store):
            semantic_threshold=.55
            def recall(self,b): return {'ok':True,'generation':7,'items':[dict(row(),lexicalHit=False,semanticScore=.49)]}
            def revalidate(self,b): return {'ok':True,'stale':False,'generation':7,'items':[dict(row(),lexicalHit=False,semanticScore=.49)]}
        class Broken:
            def rank(self,*a,**k): raise RuntimeError()
        p.reranker=Broken()
        plan=plan_query('ordinary question',{'enabled':True})
        out=p._recall_impl(WeakStore([]),{'query':'ordinary question','accountScope':'b'*64,'chatKey':'wechat:private:1',
            'subjectIds':['a'*64],'plan':plan},{'reranker':{'enabled':True}})
        self.assertEqual(out['items'],[])
    def test_explicit_history_adds_supersedes_lineage_only(self):
        old=row('old',status='superseded'); old['supersedes']=None
        cur=row('current'); cur['supersedes']='old'
        store=Store([old,cur])
        class CurrentOnlyRank:
            def rank(self,q,items,budget_ms): return {'status':'reranked','items':[dict(cur,rerankScore=.8)]}
        p=MemoryPipeline(object()); p.configure=lambda m:None; p.reranker=CurrentOnlyRank()
        plan=plan_query('What was the previous version?',{'enabled':True})
        plan.update(includeSuperseded=True,includeArchived=True,limit=2,candidateLimit=4)
        out=p._recall_impl(store,{'query':'What was the previous version?','accountScope':'b'*64,
            'chatKey':'wechat:private:1','subjectIds':['a'*64],'plan':plan},{'reranker':{'enabled':True}})
        self.assertEqual([x['id'] for x in out['items']],['current','old'])
        self.assertEqual(out['items'][1]['selectionReason'],'version_lineage')
        self.assertNotIn('rerankScore',out['items'][1])

    def test_low_rank_history_rescues_only_current_matching_slot_seed(self):
        old=row('old'); old.update(status='superseded',slot='study_language',content='正在学习 Rust 编程',supersedes=None)
        current=row('new'); current.update(slot='study_language',content='正在学习 Go 编程，已不再学习 Rust',supersedes='old')
        pet=row('pet'); pet.update(slot='pet_name',content='学会照顾小猫，名字叫 Rust')
        query='我原来学的是什么，后来改学什么？'
        out=self.run_plan(query,[old,current,pet],LowHistoryRank(),['a'*64])
        self.assertEqual([x['id'] for x in out['items']],['new','old'])
        self.assertEqual(out['items'][0]['selectionReason'],'historical_slot_anchor')
        self.assertEqual(out['items'][1]['selectionReason'],'version_lineage')
        self.assertEqual(out['items'][0]['rerankScore'],0.0)
        self.assertEqual(out['retrieval']['diagnostics']['candidateCount'],3)
        self.assertEqual(out['retrieval']['diagnostics']['acceptedCount'],1)

    def test_historical_classmate_pet_query_does_not_rescue_study_slot(self):
        study=row('study'); study.update(slot='study_language',content='正在学习 Go 编程')
        query='我原来同学的宠物叫什么名字？'
        out=self.run_plan(query,[study],LowHistoryRank(),['a'*64])
        self.assertEqual(out['items'],[])
        self.assertTrue(out['abstain'])

class SQLitePipelineRaceTests(unittest.TestCase):
    ACCOUNT='b'*64; SUBJECT='a'*64; CHAT='wechat:private:123'
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'work')
        self.clock=[1_800_000_000_000]
        self.store=MemoryStore(Path(self.tmp.name)/'pipeline.sqlite',now=lambda:self.clock[0])
        self.source='d'*64
        seed=self.store.remember({'accountScope':self.ACCOUNT,'chatKey':self.CHAT,'requestId':'seed','expectedGeneration':0,
            'items':[{'subjectId':self.SUBJECT,'subject':'me','kind':'preference','slot':'diet','content':'I like tea',
                      'importance':.8,'confidence':.9,'sourceIds':[self.source]}],
                      'sourceRecords':[{'subjectId':self.SUBJECT,'sourceId':self.source,'text':'I like tea','observedAt':self.clock[0]}]})
        self.assertTrue(seed.get('ok'),seed)
    def tearDown(self): self.store.close(); self.tmp.cleanup()
    def invoke(self, ranker=None, hook=None, include_evidence=True):
        p=MemoryPipeline(object()); p.configure=lambda m:None; p.reranker=ranker
        query='tea'
        plan=plan_query(query,{'enabled':True,'candidateLimit':8,'explicitLimit':5,'implicitLimit':2,
                               'evidenceLimit':2 if include_evidence else 0,'evidenceChars':800})
        plan.update(intent='explicit_recall',includeArchived=True,expandEvidence=True,
                    evidenceLimit=2 if include_evidence else 0,evidenceChars=800,limit=8,candidateLimit=12)
        direct=self.store.recall({'accountScope':self.ACCOUNT,'chatKey':self.CHAT,'subjectIds':[self.SUBJECT],
                                  'query':query,'limit':8,'includeArchived':True})
        self.assertTrue(direct['items'],direct)
        orig_recall=self.store.recall; self.pipeline_recall=[]
        def record_recall(b):
            r=orig_recall(b); self.pipeline_recall.append((b,r)); return r
        self.store.recall=record_recall
        original_evidence=self.store.evidence
        if hook:
            def wrapped(body):
                ev=original_evidence(body); hook(); return ev
            self.store.evidence=wrapped
        try:
            result=p._recall_impl(self.store,{'accountScope':self.ACCOUNT,'chatKey':self.CHAT,
                'subjectIds':[self.SUBJECT],'query':query,'plan':plan}, {'reranker':{'enabled':ranker is not None}})
        finally: self.store.evidence=original_evidence; self.store.recall=orig_recall
        self.last_pipeline_recall=self.pipeline_recall
        return result
    def silence_same_generation(self, mid):
        with self.store._lock:
            self.store._db.execute('UPDATE memories SET active=0 WHERE id=?',(mid,)); self.store._db.commit()
    def test_correction_during_rank_is_revalidated_without_generation_change(self):
        mid=self.store.recall({'accountScope':self.ACCOUNT,'chatKey':self.CHAT,'query':'tea','subjectIds':[self.SUBJECT]})['items'][0]['id']
        class CorrectDuringRank:
            def rank(inner,q,items,budget_ms):
                self.silence_same_generation(mid)
                return {'status':'reranked','items':[dict(x,rerankScore=.8) for x in items]}
        out=self.invoke(CorrectDuringRank(),include_evidence=False)
        self.assertEqual(out['retrieval']['diagnostics']['candidateCount'],1,(out,self.last_pipeline_recall))
        self.assertEqual(out['items'],[])
        self.assertEqual(out['generation'],0)
    def test_correction_during_evidence_removes_fact_and_ghost_sources(self):
        mid=self.store.recall({'accountScope':self.ACCOUNT,'chatKey':self.CHAT,'query':'tea','subjectIds':[self.SUBJECT]})['items'][0]['id']
        out=self.invoke(hook=lambda:self.silence_same_generation(mid))
        self.assertEqual(out['retrieval']['diagnostics']['candidateCount'],1,out)
        self.assertEqual(out['items'],[]); self.assertEqual(out['evidence'],[])
        self.assertEqual(out['generation'],0)
    def test_forget_generation_race_fails_closed(self):
        mid=self.store.recall({'accountScope':self.ACCOUNT,'chatKey':self.CHAT,'query':'tea','subjectIds':[self.SUBJECT]})['items'][0]['id']
        class ForgetDuringRank:
            def rank(inner,q,items,budget_ms):
                self.store.forget({'accountScope':self.ACCOUNT,'chatKey':self.CHAT,'memoryId':mid})
                return {'status':'reranked','items':[dict(x,rerankScore=.8) for x in items]}
        out=self.invoke(ForgetDuringRank(),include_evidence=False)
        self.assertEqual(out['items'],[]); self.assertTrue(out.get('stale'))
    def test_revalidation_does_not_embed_again(self):
        class Embed:
            name='spy'; dimension=3
            def __init__(self): self.calls=0
            def encode(self,texts): self.calls+=1; return [[1.,0.,0.] for _ in texts]
        embed=Embed(); self.store.embedder=embed
        original=self.store.revalidate; fences=[]
        def fenced(b):
            before=embed.calls; out=original(b); fences.append((before,embed.calls)); return out
        self.store.revalidate=fenced
        out=self.invoke(include_evidence=False)
        self.assertTrue(out['items'])
        self.store.revalidate=original
        self.assertEqual(len(fences),2)
        self.assertTrue(all(before==after for before,after in fences))

if __name__=='__main__': unittest.main()

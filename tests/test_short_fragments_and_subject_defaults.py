"""Synthetic identifier-fragment recall and subject omission semantics."""
import unittest

from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.TextIndex import short_fragment_coverage
import tests.test_v23_api as api

A, B, C = 'a'*64, 'b'*64, 'c'*64
SCOPE = {'accountScope':A, 'chatKey':'cli:fragment-tests'}


class ShortFragmentTests(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore(':memory:',now=lambda:1800000000000)
        self.addCleanup(self.store.close)
        self.serial=0

    def put(self,text,subject=B,view='self'):
        self.serial+=1
        result=self.store.remember({**SCOPE,'perspective':view,'requestId':str(self.serial),'expectedGeneration':0,
            'items':[{'subjectId':subject,'subject':'Synthetic','kind':'preference','content':text,
                      'importance':1.,'confidence':1.,'sourceIds':[f'{self.serial:064x}']}]})
        return result['memoryIds'][0]

    def recall(self,query,**extra):
        return self.store.recall({**SCOPE,'query':query,**extra})

    def test_ratio_rule_is_shared_by_letters_digits_and_nfkc(self):
        self.assertAlmostEqual(short_fragment_coverage('2.3','合成 memory-v2.3。'),.75)
        self.assertAlmostEqual(short_fragment_coverage('Pyth','合成 Python'),4/6)
        self.assertAlmostEqual(short_fragment_coverage('２.３','合成ｖ２.３'),.75)
        for query,text in [('Go','Django'),('Rust','RustPython'),('5kg','15kg'),
                           ('2.3','v12.3'),('2.3','v2.30'),('12345','x12345y')]:
            with self.subTest(query=query,text=text):self.assertIsNone(short_fragment_coverage(query,text))
        self.assertIsNone(short_fragment_coverage('2.3','完整词 2.3'))

    def test_lone_partial_is_actually_downweighted_after_rrf_reenumeration(self):
        mid=self.put('合成版本 v2.3')
        strict=self.recall('v2.3')['items'][0]
        weak=self.recall('2.3')['items'][0]
        self.assertEqual(weak['id'],mid)
        self.assertFalse(weak['lexicalHit']);self.assertTrue(weak['partialHit'])
        self.assertAlmostEqual(weak['partialCoverage'],.75)
        self.assertAlmostEqual(weak['score'],strict['score']*.2)
        self.assertEqual(weak['scoreBreakdown']['lexicalWeight'],.2)

    def test_strict_and_partial_merge_without_weakening_go_or_numeric_runs(self):
        exact=self.put('合成完整版本 2.3')
        partial=self.put('合成带前缀版本 v2.3')
        self.put('合成不匹配版本 v12.3')
        self.put('合成语言 Django')
        self.put('合成语言 Python')
        self.put('合成重量 15kg')
        items=self.recall('2.3')['items']
        self.assertEqual([item['id'] for item in items],[exact,partial])
        self.assertGreater(items[0]['score'],items[1]['score'])
        self.assertEqual(self.recall('Go')['items'],[])
        self.assertEqual(self.recall('5kg')['items'],[])
        self.assertTrue(self.recall('Pyth')['items'][0]['partialHit'])

    def test_no_fts_and_ftserror_paths_keep_the_same_partial_candidates(self):
        mid=self.put('合成版本 v2.3')
        before=self.recall('2.3')['items']
        self.store._has_fts=False
        self.assertEqual(self.recall('2.3')['items'],before)
        self.store._db.execute('DROP TABLE memory_fts');self.store._db.commit()
        self.store._has_fts=True
        self.assertEqual([r['id'] for r in self.recall('2.3')['items']],[mid])

    def test_weak_candidates_do_not_take_strict_candidate_budget(self):
        for i in range(205):self.put(f'合成前缀版本 v2.3 条目{i}')
        exact=self.put('合成完整版本 2.3')
        result=self.recall('2.3',limit=1)
        self.assertEqual(result['items'][0]['id'],exact)
        self.assertFalse(result['items'][0]['partialHit'])
        self.assertTrue(result['budgetExhausted'])

    def test_scope_subject_view_and_forget_apply_to_partial_matches(self):
        own=self.put('合成版本 v2.3',B)
        other=self.put('合成版本 v2.3',C)
        history=self.put('合成版本 v2.3',B,'third-person')
        self.assertEqual({r['id'] for r in self.recall('2.3')['items']},{own,other})
        self.assertEqual([r['id'] for r in self.recall('2.3',subjectIds=[B])['items']],[own])
        self.assertEqual([r['id'] for r in self.recall('2.3',subjectIds=[B],perspective='third-person')['items']],[history])
        self.assertEqual(self.recall('2.3',chatKey='cli:other')['items'],[])
        self.store.forget({**SCOPE,'memoryId':own})
        self.assertEqual(self.recall('2.3',subjectIds=[B])['items'],[])

    def test_legacy_pipeline_preserves_the_marked_weak_hit(self):
        self.put('合成版本 v2.3')
        pipeline=MemoryPipeline(None)
        self.addCleanup(pipeline.close)
        result=pipeline.recall(self.store,{**SCOPE,'subjectIds':[B],'query':'2.3',
            'plan':{'action':'recall','intent':'ordinary','candidateLimit':8,'limit':8}},
            {'reranker':{'enabled':False},'retrieval':{'enabled':True}})
        self.assertTrue(result['items'],result)
        self.assertTrue(result['items'][0]['partialHit'])


class V2FragmentSubjectTests(unittest.TestCase):
    setUp=api.V2ApiTests.setUp
    call=api.V2ApiTests.call
    payload=api.V2ApiTests.payload
    save=api.V2ApiTests.save

    def test_v2_exposes_weak_signal_and_defaults_to_granted_subjects_only(self):
        first=self.save(content='合成版本 v2.3')
        body=self.payload(content='另一主体合成版本 v2.3',source='other',key='other',generation=first['memoryGeneration'])
        body['items'][0]['subjectId']='project:other'
        body['items'][0]['sourceRefs'][0]['subjectId']='project:other'
        body['sourceRecords'][0]['subjectId']='project:other'
        self.assertEqual(self.call('remember',body)[0],200)
        data=self.call('recall',{'query':'2.3'})[1]['data']
        self.assertEqual({r['subjectId'] for r in data['items']},{'project:demo','project:other'})
        self.assertTrue(all(r['retrievalSignals']['partialHit'] for r in data['items']))
        self.assertTrue(all(not r['retrievalSignals']['lexicalHit'] for r in data['items']))
        self.config.value['credentials'][0]['grants'][0]['subjectIds']=['project:demo']
        items=self.call('recall',{'query':'2.3'})[1]['data']['items']
        self.assertEqual({r['subjectId'] for r in items},{'project:demo'})
        self.assertEqual(self.call('recall',{'query':'2.3','subjectIds':['project:other']})[0],403)

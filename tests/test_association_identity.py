import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.memory.AssociationRecall import adopt_associations, expand_associations
from core.memory.MemoryStore import MemoryStore

ACCOUNT='a'*64; MEMBER='c'*64; OTHER_MEMBER='d'*64
CHAT='wechat:private:99123401'; OTHER_CHAT='wechat:group:99123403'


class AssociationIdentityTests(unittest.TestCase):
    def setUp(self):
        parent=ROOT/'runtime'/'test-data';parent.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=parent)
        self.clock=1_790_000_000_000;self.store=MemoryStore(Path(self.temp.name)/'memory.db',now=lambda:self.clock);self.serial=1

    def tearDown(self):
        self.store.close();self.temp.cleanup()

    def scope(self,account=ACCOUNT,chat=CHAT,subject=MEMBER):
        return {'accountScope':account,'chatKey':chat,'subjectIds':[subject]}

    def add(self,topic,content,*,subject=MEMBER,account=ACCOUNT,chat=CHAT):
        n=self.serial;self.serial+=1;source_id=f'{n:064x}'
        result=self.store.remember({**self.scope(account,chat,subject),'requestId':f'identity-{n}',
            'expectedGeneration':self.store.stats(self.scope(account,chat,subject))['generation'],
            'items':[{'subjectId':subject,'subject':'测试成员','kind':'event','slot':'project_event',
                'content':content,'importance':.8,'confidence':.95,'sourceIds':[source_id],
                'topicKey':topic,'claimText':content}],
            'sourceRecords':[{'subjectId':subject,'sourceId':source_id,'text':content,'observedAt':self.clock}]})
        self.assertTrue(result['ok'],result);return result['memoryIds'][0],source_id

    def expand(self,seed,query):
        body={**self.scope(),'memoryIds':[seed],
            'expectedGeneration':self.store.stats(self.scope())['generation'],
            'query':query,'originalQuery':query,'queryBasis':'literal_query'}
        return body,expand_associations(self.store,body)

    def adopt(self,body,raw):return adopt_associations(self.store,body,raw)

    def test_same_project_full_object_across_development_and_launch_is_allowed(self):
        seed,_=self.add('星河一期研发','星河一期研发启动。')
        target,_=self.add('星河一期上线','星河一期上线完成。')
        body,raw=self.expand(seed,'星河一期后续进展如何？')
        self.assertIn(target,{x['id'] for x in raw['items']})
        accepted=self.adopt(body,raw)
        self.assertEqual([x['id'] for x in accepted['items']],[target])
        self.assertEqual(accepted['links'][0]['linkType'],'shared_entity')
        self.assertEqual(accepted['identityRejectedIds'],[])
        self.assertGreaterEqual(accepted['identityValidationCalls'],1)

    def test_three_explicit_phase_suffixes_reduce_to_the_same_full_object(self):
        seed,_=self.add('星河项目复审','星河项目复审开始。')
        target,_=self.add('星河项目复审进展','星河项目复审进展完成。')
        body,raw=self.expand(seed,'星河项目复审进展后续如何？')
        self.assertTrue(raw['items'])
        self.assertEqual([x['id'] for x in self.adopt(body,raw)['items']],[target])

    def test_same_id_content_update_returns_fresh_validated_text_not_expansion_copy(self):
        seed,_=self.add('星河一期研发','星河一期研发启动。')
        target,_=self.add('星河一期上线','星河一期上线旧版完成。')
        body,raw=self.expand(seed,'星河一期后续怎么样？')
        self.assertIn('旧版',next(x['content'] for x in raw['items'] if x['id']==target))
        with self.store._lock:
            self.store._db.execute('UPDATE memories SET content=? WHERE id=?',('星河一期上线新版完成。',target))
            self.store._db.commit()
        fresh=next(x for x in self.adopt(body,raw)['items'] if x['id']==target)
        self.assertIn('新版',fresh['content']);self.assertNotIn('旧版',fresh['content'])

    def test_generic_full_name_is_not_an_entity_identity(self):
        seed,_=self.add('项目研发','项目研发开始。')
        target,_=self.add('项目上线','项目上线完成。')
        body,raw=self.expand(seed,'项目后续怎么样？')
        forged={**raw,'items':[{'id':target,'subjectId':MEMBER,'topicKey':'项目上线','content':'项目上线完成。','hasEvidence':True}],
            'links':[{'seedId':seed,'memoryId':target,'subjectId':MEMBER,'anchor':'项目','linkType':'shared_entity'}]}
        self.assertEqual(self.adopt(body,forged)['items'],[])

    def test_same_name_technology_cafe_and_community_are_not_the_same_object(self):
        seed,_=self.add('星河科技研发','星河科技研发开始。')
        cafe,_=self.add('星河咖啡馆研发','星河咖啡馆研发开始。')
        community,_=self.add('星河社区研发','星河社区研发开始。')
        body,raw=self.expand(seed,'星河后续有哪些进展？')
        raw_by_id={x['id']:x for x in raw['items']}
        self.assertIn(cafe,raw_by_id);self.assertIn(community,raw_by_id)
        adopted=self.adopt(body,raw)
        self.assertEqual(adopted['items'],[])
        self.assertEqual(set(adopted['identityRejectedIds']),{cafe,community})

    def test_cooccurring_object_names_or_explicit_same_name_question_are_rejected(self):
        seed,_=self.add('星河科技研发','星河科技研发启动。')
        cafe,_=self.add('星河咖啡馆研发','星河咖啡馆研发中提到星河科技。')
        body,raw=self.expand(seed,'星河科技和星河咖啡馆后续进展如何？')
        raw['items']=[x for x in raw['items'] if x['id']==cafe]
        raw['links']=[x for x in raw['links'] if x['memoryId']==cafe]
        denied=self.adopt(body,raw)
        self.assertEqual(denied['items'],[])
        self.assertIn(cafe,denied['identityRejectedIds'])
        explicit={**body,'query':'星河科技和星河咖啡馆是不是同一个对象？','originalQuery':'星河科技和星河咖啡馆是不是同一个对象？'}
        self.assertEqual(self.adopt(explicit,raw)['items'],[])

    def test_ambiguity_language_in_current_content_is_also_rejected(self):
        seed,_=self.add('星河科技研发','星河科技研发启动。')
        cafe,_=self.add('星河咖啡馆研发','星河咖啡馆研发；这是另一个对象。')
        body,raw=self.expand(seed,'星河科技和星河咖啡馆后续如何？')
        forged={**raw,'items':[x for x in raw['items'] if x['id']==cafe],
            'links':[x for x in raw['links'] if x['memoryId']==cafe]}
        self.assertEqual(self.adopt(body,forged)['items'],[])

    def test_cross_topic_candidate_without_full_object_in_query_is_rejected(self):
        seed,_=self.add('星河一期研发','星河一期研发启动。')
        target,_=self.add('星河一期上线','星河一期上线完成。')
        body,raw=self.expand(seed,'星河一期后续怎么样？')
        missing={**body,'query':'研发后续怎么样？','originalQuery':'研发后续怎么样？'}
        self.assertEqual(self.adopt(missing,raw)['items'],[])

    def test_cross_scope_or_missing_evidence_candidate_cannot_fallback_to_old_text(self):
        seed,_=self.add('星河一期研发','星河一期研发启动。')
        foreign,_=self.add('星河一期上线','星河一期上线完成。',chat=OTHER_CHAT)
        body,raw=self.expand(seed,'星河一期后续怎么样？')
        forged={**raw,'items':[{'id':foreign,'subjectId':MEMBER,'content':'旧的跨聊天文本','hasEvidence':True,'status':'current'}],
            'links':[{'seedId':seed,'memoryId':foreign,'subjectId':MEMBER,'anchor':'星河一期','linkType':'shared_entity'}]}
        cross=self.adopt(body,forged)
        self.assertEqual(cross['items'],[]);self.assertIn(foreign,cross['identityRejectedIds'])

        candidate,source=self.add('星河一期上线','星河一期上线复核完成。')
        body2,raw2=self.expand(seed,'星河一期后续怎么样？')
        with self.store._lock:
            self.store._db.execute('DELETE FROM sources WHERE account=? AND chat=? AND subject_id=? AND source_id=?',
                (ACCOUNT,CHAT,MEMBER,source));self.store._db.commit()
        denied=self.adopt(body2,raw2)
        self.assertEqual(denied['items'],[]);self.assertIn(candidate,denied['identityRejectedIds'])
        self.assertEqual(denied['rowsRead'],raw2['rowsRead'])

    def test_generation_change_during_adoption_returns_stale_empty_without_old_items(self):
        seed,_=self.add('星河一期研发','星河一期研发启动。')
        target,_=self.add('星河一期上线','星河一期上线完成。')
        scope=self.scope();body={**scope,'memoryIds':[seed],
            'expectedGeneration':self.store.stats(scope)['generation'],'query':'星河一期后续进展如何？',
            'originalQuery':'星河一期后续进展如何？','queryBasis':'literal_query'}
        raw=expand_associations(self.store,body)
        self.store.forget({**scope,'memoryId':target})
        stale=self.adopt(body,raw)
        self.assertTrue(stale['stale']);self.assertEqual(stale['items'],[]);self.assertEqual(stale['links'],[])
        self.assertEqual(stale['identityRejectedIds'],[target])

    def test_final_context_generation_recheck_and_non_ok_revalidation_fail_closed(self):
        seed,_=self.add('星河一期研发','星河一期研发启动。')
        target,_=self.add('星河一期上线','星河一期上线完成。')
        body,raw=self.expand(seed,'星河一期后续怎么样？')
        original_context=self.store.context_state
        def changed_context(check_body):
            state=original_context(check_body);state['generation']+=1;return state
        self.store.context_state=changed_context
        stale=self.adopt(body,raw)
        self.assertTrue(stale['stale']);self.assertEqual(stale['items'],[])
        self.assertEqual(stale['links'],[])
        self.store.context_state=original_context
        original_revalidate=self.store.revalidate
        self.store.revalidate=lambda _body:{'ok':False,'stale':False,'generation':body['expectedGeneration'],'items':[]}
        rejected=self.adopt(body,raw)
        self.assertTrue(rejected['stale']);self.assertEqual(rejected['items'],[])
        self.store.revalidate=original_revalidate

    def test_same_topic_requires_full_topic_in_query_and_revalidates_current_scope(self):
        seed,_=self.add('星河项目','星河项目开始准备。')
        target,_=self.add('星河项目','星河项目完成复核。')
        body,raw=self.expand(seed,'星河项目后续如何？')
        self.assertTrue(raw['items'])
        self.assertEqual([x['id'] for x in self.adopt(body,raw)['items']],[target])
        body_without_name={**body,'query':'后续如何？','originalQuery':'后续如何？'}
        self.assertEqual(self.adopt(body_without_name,raw)['items'],[])


if __name__=='__main__':unittest.main(verbosity=2)

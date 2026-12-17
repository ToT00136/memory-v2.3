import sys, tempfile, unittest
from pathlib import Path

ROOT=Path(__file__).parents[1]
sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore

ACCOUNT='a'*64
SUBJECT='b'*64
CHAT='wechat:group:99887766'

class CorrectionDedup(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.clock=[1800000000000]
        self.store=MemoryStore(Path(self.tmp.name)/'memory.db',now=lambda:self.clock[0])
        self.scope={'accountScope':ACCOUNT,'chatKey':CHAT}

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def remember(self, request, content, source, claim, supersedes=None, evidence=None):
        item={'subjectId':SUBJECT,'subject':'成员甲','kind':'preference','slot':'diet_preference',
              'content':content,'importance':.8,'confidence':.95,'sourceIds':[source],
              'observedAt':self.clock[0],'claimText':claim}
        if supersedes is not None: item['supersedes']=supersedes
        return self.store.remember({**self.scope,'requestId':request,
            'expectedGeneration':self.store.stats(self.scope)['generation'],'items':[item],
            'sourceRecords':[{'subjectId':SUBJECT,'sourceId':source,'text':evidence or claim,'observedAt':self.clock[0]}]})

    def test_explicit_correction_to_existing_value_reuses_id_and_resolves_conflict(self):
        positive=self.remember('positive','成员甲喜欢辣味','c'*64,'我喜欢辣味。')['memoryIds'][0]
        self.clock[0]+=1000
        negative=self.remember('negative','成员甲不喜欢辣味','d'*64,'我不喜欢辣味。')['memoryIds'][0]
        claims=self.store._db.execute('SELECT claim_state FROM memory_claims WHERE memory_id IN (?,?)',(positive,negative)).fetchall()
        self.assertEqual({r[0] for r in claims},{'disputed'})
        self.clock[0]+=1000
        corrected=self.remember('correction','成员甲不喜欢辣味','e'*64,
                                 '更正：我不喜欢辣味，之前说喜欢的作废。',
                                 supersedes=positive,evidence='不在claimText里的来源片段。')
        self.assertEqual(corrected['memoryIds'],[negative])
        self.assertEqual(corrected['stored'],0)
        active=self.store._db.execute('SELECT id,active,supersedes FROM memories WHERE id IN (?,?)',(positive,negative)).fetchall()
        state={r['id']:(r['active'],r['supersedes']) for r in active}
        self.assertEqual(state[positive][0],0)
        self.assertEqual(state[negative],(1,positive))
        self.assertEqual(self.store._db.execute('SELECT claim_state FROM memory_claims WHERE memory_id=?',(negative,)).fetchone()[0],'current')
        self.assertEqual(self.store.stats(self.scope)['active'],1)
        result=self.store.remember({**self.scope,'requestId':'correction','expectedGeneration':2,'items':[]})
        self.assertEqual(result['memoryIds'],corrected['memoryIds'])

    def test_duplicate_correction_wrapper_does_not_erase_supported_conflict_claim(self):
        positive=self.remember('taste-positive','成员甲喜欢辣味','2'*64,'我喜欢辣味。')['memoryIds'][0]
        self.clock[0]+=1000
        negative=self.remember('taste-negative','成员甲不喜欢辣味','3'*64,'我不喜欢辣味。')['memoryIds'][0]
        self.clock[0]+=1000
        # This is the same canonical negative value, but the copied claim includes
        # correction instructions and an explicit quote of the opposite statement.
        duplicate=self.remember('taste-confirm','成员甲不喜欢辣味','4'*64,
                                '更正一下，现在明确按不喜欢辣味来记，之前说喜欢的那条作废。')
        self.assertEqual(duplicate['memoryIds'],[negative])
        claims={r['memory_id']:(r['claim_state'],r['claim_text']) for r in self.store._db.execute(
            'SELECT memory_id,claim_state,claim_text FROM memory_claims WHERE memory_id IN (?,?)',(positive,negative))}
        self.assertEqual(claims[positive][0],'disputed')
        self.assertEqual(claims[negative],('disputed','我不喜欢辣味。'))

    def test_supersedes_target_must_be_same_scope_and_subject(self):
        old=self.remember('old','成员甲喜欢辣味','f'*64,'我喜欢辣味。')['memoryIds'][0]
        other={'accountScope':'9'*64,'chatKey':CHAT,'requestId':'other','expectedGeneration':0,
               'items':[{'subjectId':SUBJECT,'subject':'成员甲','kind':'preference','slot':'diet_preference',
                         'content':'成员甲不喜欢辣味','importance':.8,'confidence':.9,'sourceIds':['1'*64],
                         'supersedes':old}],
               'sourceRecords':[{'subjectId':SUBJECT,'sourceId':'1'*64,'text':'我不喜欢辣味。','observedAt':self.clock[0]}]}
        with self.assertRaises(ValueError): self.store.remember(other)
        wrong_subject={'subjectId':'c'*64,'subject':'成员乙','kind':'preference','slot':'diet_preference',
                       'content':'成员乙不喜欢辣味','importance':.8,'confidence':.9,'sourceIds':['2'*64],
                       'supersedes':old}
        wrong_body={**self.scope,'requestId':'wrong-subject','expectedGeneration':self.store.stats(self.scope)['generation'],
                    'items':[wrong_subject],
                    'sourceRecords':[{'subjectId':'c'*64,'sourceId':'2'*64,'text':'我不喜欢辣味。','observedAt':self.clock[0]}]}
        with self.assertRaises(ValueError): self.store.remember(wrong_body)

    def test_supersession_cycle_is_rejected_without_mutating_graph(self):
        older=self.remember('cycle-old','成员甲喜欢辣味','4'*64,'我喜欢辣味。')['memoryIds'][0]
        newer=self.remember('cycle-new','成员甲不喜欢辣味','5'*64,'我不喜欢辣味。')['memoryIds'][0]
        # Simulate a corrupt/legacy reverse relation; the attempted edge would close it.
        self.store._db.execute('INSERT INTO memory_supersessions(newer_id,older_id) VALUES(?,?)',(older,newer))
        self.store._db.commit()
        with self.assertRaisesRegex(ValueError,'cycle'):
            self.remember('cycle-close','成员甲不喜欢辣味','6'*64,'更正：我不喜欢辣味。',supersedes=older)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_supersessions').fetchone()[0],1)

    def test_legacy_single_supersedes_column_is_migrated(self):
        older=self.remember('legacy-old','成员甲喜欢辣味','7'*64,'我喜欢辣味。')['memoryIds'][0]
        newer=self.remember('legacy-new','成员甲不喜欢辣味','8'*64,'我不喜欢辣味。')['memoryIds'][0]
        self.store._db.execute('UPDATE memories SET supersedes=? WHERE id=?',(older,newer))
        self.store._db.execute('DELETE FROM memory_supersessions WHERE newer_id=?',(newer,))
        self.store._db.commit()
        self.store.close()
        self.store=MemoryStore(Path(self.tmp.name)/'memory.db',now=lambda:self.clock[0])
        edge=self.store._db.execute('SELECT older_id FROM memory_supersessions WHERE newer_id=?',(newer,)).fetchone()
        self.assertEqual(edge['older_id'],older)

    def test_forgetting_reused_correction_id_removes_full_lineage(self):
        old=self.remember('old','成员甲喜欢辣味','3'*64,'我喜欢辣味。')['memoryIds'][0]
        current=self.remember('new','成员甲不喜欢辣味','4'*64,'我不喜欢辣味。')['memoryIds'][0]
        resolved=self.remember('resolve','成员甲不喜欢辣味','5'*64,'更正：我不喜欢辣味，之前说喜欢的作废。',supersedes=old)['memoryIds'][0]
        self.assertEqual(current,resolved)
        forgotten=self.store.forget({**self.scope,'memoryId':resolved})
        self.assertEqual(set(forgotten['memoryIds']),{old,current})
        self.assertEqual(self.store.stats(self.scope)['total'],0)

    def test_reused_fact_keeps_all_predecessors_across_repeated_corrections(self):
        first=self.remember('first','成员甲喜欢辣味','6'*64,'我喜欢辣味。')['memoryIds'][0]
        second=self.remember('second','成员甲不喜欢辣味','7'*64,'更正：我不喜欢辣味。',supersedes=first)['memoryIds'][0]
        third=self.remember('third','成员甲喜欢辣味','8'*64,'我喜欢辣味。')['memoryIds'][0]
        self.assertNotEqual(first,third)
        resolved=self.remember('resolve-again','成员甲不喜欢辣味','9'*64,
                               '再次更正：我不喜欢辣味。',supersedes=third)['memoryIds'][0]
        self.assertEqual(second,resolved)
        edges={(r['newer_id'],r['older_id']) for r in self.store._db.execute('SELECT newer_id,older_id FROM memory_supersessions')}
        self.assertEqual(edges,{(second,first),(second,third)})
        history=self.store.recall({**self.scope,'query':'辣味','includeSuperseded':True,'limit':12})['items']
        states={x['id']:x['status'] for x in history}
        self.assertEqual(states,{first:'superseded',second:'current',third:'superseded'})
        forgotten=self.store.forget({**self.scope,'memoryId':second})
        self.assertEqual(set(forgotten['memoryIds']),{first,second,third})
        self.assertEqual(self.store.stats(self.scope)['total'],0)

    def test_source_replay_cannot_change_immutable_excerpt_start(self):
        item={'subjectId':SUBJECT,'subject':'成员甲','kind':'fact','content':'成员甲正在读科幻小说',
              'importance':.5,'confidence':.8,'sourceIds':['a'*64],'observedAt':self.clock[0]}
        first={'subjectId':SUBJECT,'sourceId':'a'*64,'text':'完整原始消息','observedAt':self.clock[0],
               'sourceStart':2,'originalLength':10}
        self.store.remember({**self.scope,'requestId':'source-start','expectedGeneration':0,'items':[item],'sourceRecords':[first]})
        replay={**first,'sourceStart':7,'originalLength':20}
        self.store.remember({**self.scope,'requestId':'source-start-replay','expectedGeneration':0,
                             'items':[item],'sourceRecords':[replay]})
        row=self.store._db.execute('SELECT text,source_start,source_length FROM source_records').fetchone()
        self.assertEqual((row['text'],row['source_start'],row['source_length']),('完整原始消息',2,10))

    def test_explicit_completion_status_respects_aspect_and_negation(self):
        cases=[('completed','星河项目在2026年10月24日已经完成开发。','completed'),
               ('pending','星河项目在2026年10月24日尚未完成开发。',None),
               ('planned','星河项目计划于2026年10月24日提交开发成果。','planned')]
        for index,(req,quote,expected) in enumerate(cases):
            source=('a','b','c')[index]*64
            item={'subjectId':SUBJECT,'subject':'成员甲','kind':'event','content':quote,
                  'importance':.7,'confidence':.9,'sourceIds':[source],
                  'observedAt':self.clock[0],'claimText':quote}
            result=self.store.remember({**self.scope,'requestId':'event-'+req,
                'expectedGeneration':self.store.stats(self.scope)['generation'],'items':[item],
                'sourceRecords':[{'subjectId':SUBJECT,'sourceId':source,
                                  'text':quote,'observedAt':self.clock[0]}]})
            memory_id=result['memoryIds'][0]
            row=self.store._db.execute('SELECT event_status FROM memory_time WHERE memory_id=?',(memory_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['event_status'],expected)

class CorrectionSourceAssessment(unittest.TestCase):
    def test_original_taste_resolution_source_supports_the_selected_value(self):
        import json
        from core.memory.SourceAssessment import assess_source
        cases=json.loads((ROOT/'tests/correction-dialogue-cases.json').read_text(encoding='utf-8'))['cases']
        source=next(row['text'] for row in cases if row['id']=='taste-resolve')
        result=assess_source('用户不喜欢辣味', source)
        self.assertTrue(result['eligible'])
        self.assertFalse(result['uncertain'])
        self.assertFalse(assess_source('用户喜欢辣味', source)['eligible'])
        query=next(row['text'] for row in cases if row['id']=='taste-current')
        self.assertFalse(assess_source('用户喜欢辣味', query)['eligible'])

    def test_open_object_replacement_is_supported_without_a_known_entity_list(self):
        from core.memory.SourceAssessment import assess_source
        for source, content in [
            ('不是Rust，是我自己写的一个小脚本语言。', '用户学习我自己写的一个小脚本语言'),
            ('我说的不是那家店，是公司楼下新开的面馆。', '用户说的是公司楼下新开的面馆'),
        ]:
            with self.subTest(source=source):
                self.assertTrue(assess_source(content, source)['eligible'])

        for source in ['不是Rust，可能是我自己写的一个小脚本语言。',
                       '朋友说，不是Rust，是我自己写的一个小脚本语言。',
                       '“不是Rust，是我自己写的一个小脚本语言。”']:
            result=assess_source('用户学习我自己写的一个小脚本语言', source)
            self.assertTrue(not result['eligible'] or result['uncertain'])
        self.assertTrue(assess_source('用户学习Rust', '我学习Rust。“不对”是示例。')['eligible'])

    def test_sentence_final_retraction_does_not_support_the_retracted_positive(self):
        from core.memory.SourceAssessment import assess_source
        for ending in ['其实不对', '才不是呢', '不对', '没有']:
            with self.subTest(ending=ending):
                result=assess_source('用户学习Rust', '我学习Rust……'+ending+'。')
                self.assertFalse(result['eligible'])
                self.assertFalse(assess_source('用户学习Rust', '我学习Rust'+ending+'。')['eligible'])

    def test_final_negation_targets_rust_not_the_selected_go(self):
        from core.memory.SourceAssessment import assess_source
        source='我学的是Go，不是Rust。'
        self.assertTrue(assess_source('用户学的是Go', source)['eligible'])
        self.assertFalse(assess_source('用户学的是Rust', source)['eligible'])

if __name__=='__main__': unittest.main()

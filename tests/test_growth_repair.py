import sys,json,tempfile,unittest,sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from growth_protocol_fixture import verifier,signed,managed,grant as host_grant
from core.memory.GrowthMemory import GrowthMemory,migrate,rollback,H,TABLES,has_schema
A='a'*64;S='b'*64;CHAT='wechat:private:123'
class GrowthRepairTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix='growth-repair-');self.at=1761609600000;self.store=MemoryStore(':memory:',now=lambda:self.at,trusted_execution=verifier(lambda:self.at));migrate(self.store,synthetic=True);self.g=GrowthMemory(self.store)
 def tearDown(self):self.store.close();self.tmp.cleanup()
 def scope(self,**kw):return {'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'logicalId':H(A+'\0assistant'),'expectedGeneration':self.store.stats({'accountScope':A,'chatKey':CHAT})['generation'],**kw}
 def seed(self,n=1,source='我平时喜欢柠檬。',summary='用户喜欢柠檬',slot='diet_preference',supersedes=None):
  sid=H('repair-source'+str(n));item={'subjectId':S,'subject':'用户','kind':'preference','slot':slot,'content':summary,'claimText':source,'importance':.7,'confidence':.99,'sourceIds':[sid]}
  if supersedes:item['supersedes']=supersedes
  return self.store.remember({**self.scope(),'requestId':'repair-'+str(n),'items':[item],'sourceRecords':[{'subjectId':S,'sourceId':sid,'text':source,'observedAt':self.at,'role':'user'}]})
 def select(self):return self.g.select(self.scope(query='关于我的偏好，我喜欢什么'))
 def test_missing_growth_refs_cannot_rollback_a_legal_subject_forget(self):
  self.seed();self.store._db.execute('DROP TABLE growth_refs');self.store._db.commit();result=self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.assertTrue(result['ok']);self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],0)
 def test_trusted_original_uncertainty_cannot_be_erased_by_a_high_confidence_summary(self):
  self.seed(source='我可能喜欢柠檬。',summary='用户喜欢柠檬');result=self.select();self.assertEqual(result['items'],[]);self.assertTrue(all(r['state']=='hypothesis' for r in self.g._heads(A,CHAT,[S])))
 def typed(self,chat='wechat:group:123',sid=S,label='old',generation=0):
  root=Path(self.tmp.name);file=root/'state/social-messages.json';file.parent.mkdir(parents=True,exist_ok=True)
  row={'id':label,'platform':'wechat','kind':'group','conversation_id':chat.split(':')[-1],'sender_id':'456','self_id':'101','sender_key':sid,'message_id':label,'text':'请处理这个任务','timestamp':self.at/1000,'outgoing':False}
  data=json.loads(file.read_text(encoding='utf-8')) if file.exists() else {'version':1,'chats':{}};data['chats'].setdefault(chat,[]).append(row);file.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
  source=H(chat+'\0'+sid+'\0'+label);self.store.remember(self.scope(chatKey=chat,subjectIds=[sid],expectedGeneration=generation,requestId='typed-'+label,items=[{'subjectId':sid,'subject':'用户','kind':'event','content':'用户请求处理任务','sourceIds':[source]}],sourceRecords=[{'subjectId':sid,'sourceId':source,'text':row['text'],'observedAt':self.at}]));body=self.scope(chatKey=chat,subjectIds=[sid],expectedGeneration=generation,type='user_turn',sourceIds=[source],batchId=H('batch-'+label),observedAt=self.at);self.g.ingest(body)
  execution={**body,'type':'execution','execution':{'capability':'file_receive','outcome':'success','executorId':H('executor-'+label),'executionId':H('execution-'+label),'modelKey':H('model'),'toolId':H('wechat_file_receive@local-tool-boundary-v2'),'adapter':'local-tool-boundary-v2','independent':True,'influencedBy':[]}};execution=signed(execution,self.at);self.g.ingest(execution);return body,execution
 def typed_select(self,chat='wechat:group:123',sid=S):
  return self.g.select(self.scope(chatKey=chat,subjectIds=[sid],expectedGeneration=self.store.stats({'accountScope':A,'chatKey':chat})['generation'],query='你能接收文件吗，我们上次共同处理的经历',modelKey=H('model'),toolIds=[H('wechat_file_receive@local-tool-boundary-v2')]))
 def snapshot_growth(self):
  return {name:([x[1] for x in self.store._db.execute('PRAGMA table_info('+name+')')],[tuple(r) for r in self.store._db.execute('SELECT * FROM '+name)]) for name in TABLES}
 def restore_growth(self,data):
  rollback(self.store,synthetic=True);migrate(self.store,synthetic=True)
  for name in reversed(TABLES):
   cols,rows=data[name]
   for row in rows:self.store._db.execute('INSERT OR REPLACE INTO '+name+'('+','.join(cols)+') VALUES('+','.join('?' for _ in row)+')',row)
  self.store._db.commit();self.g=GrowthMemory(self.store)
 def test_every_missing_optional_table_keeps_canonical_delete_and_repair_fence(self):
  for name in TABLES:
   with self.subTest(table=name):
    self.seed(n=name);self.store._db.execute('DROP TABLE '+name);self.store._db.commit();deleted=self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.assertTrue(deleted['ok']);self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories WHERE subject_id=?',(S,)).fetchone()[0],0)
    rollback(self.store,synthetic=True);migrate(self.store,synthetic=True);self.g=GrowthMemory(self.store);self.at+=1000
 def test_partial_column_damage_cannot_block_legal_delete(self):
  self.seed();self.store._db.execute('DROP TABLE growth_refs');self.store._db.execute('CREATE TABLE growth_refs(event_id TEXT)');self.store._db.commit();self.assertFalse(has_schema(self.store._db));result=self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.assertTrue(result['ok']);self.assertEqual(self.store._db.execute('SELECT count(*) FROM source_records').fetchone()[0],1)
 def test_restoring_old_derived_rows_cannot_resurrect_typed_evidence_after_subject_delete(self):
  body,execution=self.typed();self.assertTrue(self.typed_select()['items']);old=self.snapshot_growth();self.store._db.execute('DROP TABLE growth_refs');self.store._db.commit();self.at+=1000;deleted=self.store.forget({'accountScope':A,'chatKey':body['chatKey'],'subjectId':S});self.assertTrue(deleted['ok']);self.restore_growth(old);self.assertEqual(self.typed_select()['items'],[])
  self.assertTrue(self.g.ingest(execution)['stale'])
  with self.assertRaises(ValueError):self.g.ingest({**body,'expectedGeneration':deleted['generation'],'batchId':H('relabelled-retry')})
  self.at+=1000;self.typed(label='genuinely-new',generation=deleted['generation']);self.assertTrue(self.typed_select()['items'])
 def test_subject_fence_does_not_revoke_another_group_member_or_chat(self):
  self.typed(label='subject-one');other='c'*64;self.typed(sid=other,label='subject-two');self.typed(chat='wechat:group:456',label='other-chat');old=self.snapshot_growth();self.store._db.execute('DROP TABLE growth_refs');self.store._db.commit();self.at+=1000;self.store.forget({'accountScope':A,'chatKey':'wechat:group:123','subjectId':S});self.restore_growth(old);self.assertEqual(self.typed_select()['items'],[]);self.assertTrue(self.typed_select(sid=other)['items']);self.assertTrue(self.typed_select(chat='wechat:group:456')['items'])
 def test_quotes_and_third_party_statements_do_not_become_self_knowledge(self):
  for n,source in enumerate(['朋友说她喜欢柠檬。','“我喜欢柠檬。”','他说，我喜欢柠檬。','张三喜欢柠檬。','我引用原文：我喜欢柠檬。'],10):
   with self.subTest(source=source):
    self.seed(n,source=source);self.assertEqual(self.select()['items'],[]);self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.at+=1000
 def test_natural_positive_and_own_statement_outside_third_party_uncertainty_are_kept(self):
  for n,source in enumerate(['我平时喜欢柠檬。','朋友说她可能喜欢柠檬，但我一直喜欢柠檬。','我一直喜欢“柠檬”这种味道。'],30):
   with self.subTest(source=source):
    self.seed(n,source=source);self.assertTrue(self.select()['items']);self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.at+=1000
 def test_explicit_correction_from_uncertain_to_certain_revises_the_hypothesis(self):
  old=self.seed(source='我可能喜欢柠檬。');self.assertEqual(self.select()['items'],[]);self.at+=1000;self.seed(2,source='更正：我现在明确确认喜欢柠檬。',supersedes=old['memoryIds'][0]);self.assertTrue(self.select()['items'])
 def test_uncertain_hypothesis_cannot_be_promoted_by_logical_inheritance(self):
  managed(self,CHAT);self.seed(source='我可能喜欢简洁回复。',summary='用户喜欢简洁回复',slot='reply_style')
  namespace=self.i.instance(A,CHAT,self.p.logical)['namespace'];heads=self.g._heads(namespace,CHAT,[S]);self.assertTrue(heads);self.assertTrue(all(r['state']=='hypothesis' for r in heads))
  # Host grants require live supported claims; uncertain references are rejected.
  with self.assertRaisesRegex(ValueError,'live source claim required'):
   host_grant(self,self.scope(fromLogicalId=self.p.logical,logicalId=H('new-logical'),claimIds=[r['claim_id'] for r in heads]))
  grant={'grantIds':[r[0] for r in self.store._db.execute('SELECT grant_id FROM identity_grants')]};self.assertEqual(grant['grantIds'],[])

 def test_persisted_bad_summary_is_reassessed_without_changing_the_fact_or_counting_a_new_source(self):
  self.seed(source='我可能喜欢柠檬。');before=self.store._db.execute('SELECT count(*) FROM growth_events').fetchone()[0]
  for event in self.store._db.execute('SELECT event_id,metadata FROM growth_events').fetchall():
   meta=json.loads(event['metadata']);meta['uncertain']=False;meta.pop('sourceAssessment',None);self.store._db.execute('UPDATE growth_events SET metadata=? WHERE event_id=?',(json.dumps(meta),event['event_id']))
  self.store._db.execute("UPDATE growth_versions SET state='context_supported'");self.store._db.commit();self.assertEqual(self.select()['items'],[]);self.assertEqual(self.store._db.execute('SELECT count(*) FROM growth_events').fetchone()[0],before);self.assertEqual(self.store._db.execute('SELECT content FROM memories').fetchone()[0],'用户喜欢柠檬')
 def test_a_quoted_entity_named_possible_is_not_uncertain_speech(self):
  self.seed(source='我平时喜欢“可能”这首歌。',summary='用户喜欢“可能”这首歌',slot='hobby');self.assertTrue(self.select()['items'])
 def test_family_subject_and_reported_first_person_are_not_user_assertions(self):
  for n,source in enumerate(['我爸喜欢柠檬。','我哥喜欢柠檬。','我同学喜欢柠檬。','我转述“我喜欢柠檬”。','我转述他的原话：我喜欢柠檬。'],80):
   with self.subTest(source=source):
    try:self.seed(n,source=source);self.assertEqual(self.select()['items'],[])
    finally:self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.at+=1000
  self.seed(99,source='我爸喜欢苹果，但我平时喜欢柠檬。');self.assertTrue(self.select()['items'])
 def test_restored_legacy_events_without_a_source_generation_cannot_cross_subject_fence(self):
  body,_=self.typed();old=self.snapshot_growth()
  cols,rows=old['growth_events'];at=cols.index('metadata');updated=[]
  for row in rows:
   row=list(row);meta=json.loads(row[at]);meta.pop('sourceGeneration',None);row[at]=json.dumps(meta);updated.append(tuple(row))
  old['growth_events']=(cols,updated);self.store._db.execute('DROP TABLE growth_refs');self.store._db.commit();self.at+=1000;self.store.forget({'accountScope':A,'chatKey':body['chatKey'],'subjectId':S});self.restore_growth(old);self.assertEqual(self.typed_select()['items'],[])
 def test_guess_and_whether_unknown_remain_hypotheses_despite_strong_summaries(self):
  for n,source in enumerate(['我猜我平时喜欢柠檬。','我不清楚是否喜欢柠檬。','我不清楚是不是喜欢柠檬。'],110):
   with self.subTest(source=source):
    try:
     self.seed(n,source=source);self.assertEqual(self.select()['items'],[]);heads=self.g._heads(A,CHAT,[S]);self.assertTrue(heads);self.assertTrue(all(x['state']=='hypothesis' for x in heads))
    finally:self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.at+=1000
 def test_guess_lexical_uses_and_quoted_titles_are_not_epistemic_uncertainty(self):
  from core.memory.SourceAssessment import has_uncertainty
  for source in ['我猜中了谜底。','我猜对了答案。','我猜谜时喜欢喝茶。','我喜欢“我猜”这首歌。','我喜欢“不清楚是否”这个标题。','我已经弄清楚是否需要改期。']:
   with self.subTest(source=source):self.assertFalse(has_uncertainty(source))
  self.seed(120,source='我平时喜欢“我猜”这首歌。',summary='用户喜欢“我猜”这首歌',slot='hobby');self.assertTrue(self.select()['items'])
 def test_guess_and_whether_unknown_are_detected_without_an_explicit_first_person(self):
  from core.memory.SourceAssessment import has_uncertainty
  for source in ['我猜喜欢柠檬。','我猜想喜欢柠檬。','不清楚是否喜欢柠檬。','我不清楚 是否喜欢柠檬。']:
   with self.subTest(source=source):self.assertTrue(has_uncertainty(source))
 def test_guess_can_be_corrected_by_a_new_explicit_confirmation(self):
  old=self.seed(130,source='我猜我平时喜欢柠檬。');self.assertEqual(self.select()['items'],[]);self.at+=1000
  self.seed(131,source='更正：我现在明确确认喜欢柠檬。',supersedes=old['memoryIds'][0]);self.assertTrue(self.select()['items'])
 def test_other_person_guess_does_not_block_a_clear_own_preference(self):
  self.seed(140,source='朋友猜她喜欢柠檬，但我一直喜欢柠檬。');self.assertTrue(self.select()['items'])
 def test_confirmation_about_another_tea_cannot_clear_the_guessed_fact(self):
  from core.memory.SourceAssessment import assess_source
  assessment=assess_source('用户喜欢喝柠檬茶','我猜我喜欢喝柠檬茶，但我确认喜欢喝红茶。');self.assertTrue(assessment['uncertain'])
  confirmed=assess_source('用户喜欢喝柠檬茶','我猜我喜欢喝柠檬茶，但我现在明确确认喜欢喝柠檬茶。');self.assertTrue(confirmed['eligible']);self.assertFalse(confirmed['uncertain'])
  own=assess_source('用户喜欢喝柠檬茶','我猜我喜欢喝红茶，但我平时喜欢喝柠檬茶。');self.assertTrue(own['eligible']);self.assertFalse(own['uncertain'])
 def test_long_form_and_pointwise_instructions_override_brief_but_not_their_negations(self):
  from core.memory.SourceAssessment import style_compatible
  for query in ['请长篇论述这个方案','请逐点说明理由','别省略证明，逐点说明理由']:
   with self.subTest(query=query):self.assertFalse(style_compatible(query,'用户偏好简洁回复'))
  for query in ['不要长篇论述，给出结论','不必逐点说明，简洁即可','帮我推荐一部长篇小说','解释“长篇论述”这个词是什么意思','“逐点说明”是什么意思？','帮我列三个选项']:
   with self.subTest(query=query):self.assertTrue(style_compatible(query,'用户偏好简洁回复'))
 def test_new_detailed_instructions_are_filtered_in_growth_selection(self):
  self.seed(150,source='我平时喜欢简洁回复。',summary='用户偏好简洁回复',slot='reply_style')
  for query in ['请长篇论述这个方案','请逐点说明理由']:
   with self.subTest(query=query):self.assertFalse(any('简洁' in row['content'] for row in self.g.select(self.scope(query=query))['items']))
  self.assertTrue(self.g.select(self.scope(query='帮我列三个可行选项'))['items'])
  from core.memory.SourceAssessment import style_compatible
  self.assertFalse(style_compatible('不要长篇论述，逐点说明理由','用户偏好简洁回复'))
  self.assertTrue(style_compatible('“不要长篇论述”这句话是什么意思','用户偏好详细回复'))


class SourceQualifierGrowthTests(unittest.TestCase):
    def derive(self, source, summary='用户喜欢咖啡'):
        store = MemoryStore(':memory:', now=lambda: 1761609600000)
        self.addCleanup(store.close)
        migrate(store, synthetic=True)
        growth = GrowthMemory(store)
        source_id = H('qualifier-source')
        scope = {
            'accountScope': A,
            'chatKey': CHAT,
            'subjectIds': [S],
            'logicalId': H(A + '\0assistant'),
            'expectedGeneration': 0,
        }
        remembered = store.remember({
            **scope,
            'requestId': 'qualifier-memory',
            'items': [{
                'subjectId': S,
                'subject': '用户',
                'kind': 'preference',
                'slot': 'diet_preference',
                'content': summary,
                'claimText': source,
                'confidence': .99,
                'importance': .7,
                'sourceIds': [source_id],
            }],
            'sourceRecords': [{
                'subjectId': S,
                'sourceId': source_id,
                'text': source,
                'observedAt': 1761609600000,
                'role': 'user',
            }],
        })
        self.assertTrue(remembered['memoryIds'])
        result = growth.select({**scope, 'query': '关于我的偏好，我喜欢什么'})
        self.assertFalse(result.get('stale'))
        # The canonical summary survives; only derived authority is constrained.
        self.assertEqual(store._db.execute('SELECT content FROM memories').fetchone()[0], summary)
        return result, growth._heads(A, CHAT, [S])

    def assert_not_supported(self, source, summary='用户喜欢咖啡'):
        result, heads = self.derive(source, summary)
        self.assertEqual(result['items'], [])
        self.assertFalse(any(row['state'] in {'context_supported', 'adopted'} for row in heads))

    def test_leading_conditions_keep_comma_following_preferences_hypothetical(self):
        for qualifier in ('如果', '假如', '要是', '假设'):
            for comma in ('，', ','):
                source = f'{qualifier}我住在意大利{comma}我喜欢咖啡。'
                with self.subTest(source=source):
                    result, heads = self.derive(source)
                    self.assertEqual(result['items'], [])
                    self.assertTrue(heads)
                    self.assertTrue(all(row['state'] == 'hypothesis' for row in heads))

    def test_leading_past_scope_cannot_support_a_current_or_unqualified_preference(self):
        for qualifier in ('以前', '过去', '曾经', '小时候'):
            for summary in ('用户喜欢咖啡', '用户现在喜欢咖啡'):
                with self.subTest(qualifier=qualifier, summary=summary):
                    self.assert_not_supported(f'{qualifier}，我喜欢咖啡。', summary)

    def test_scope_spans_multiple_comma_clauses_and_confirmation_inside_a_condition(self):
        for source in (
            '如果我住在意大利，天气不错，我喜欢咖啡。',
            '如果我住在意大利，我明确确认喜欢咖啡。',
            '现在如果我住在意大利，我喜欢咖啡。',
            '如果我住在意大利，我喜欢咖啡，现在如果搬到巴黎，我喜欢咖啡。',
            '如果我住在意大利，我每天喝2.5杯茶，我喜欢咖啡。',
            '以前，我住在意大利，我喜欢咖啡。',
            '小时候，我住在意大利，我喜欢咖啡。',
        ):
            with self.subTest(source=source):
                self.assert_not_supported(source)

    def test_independent_current_statements_and_sentence_boundaries_remain_supported(self):
        for source in (
            '以前不喜欢，现在我喜欢咖啡。',
            '以前，我喜欢茶，现在我喜欢咖啡。',
            '以前，我喜欢茶，现在明确按喜欢咖啡来记。',
            '如果我住在意大利，我喜欢咖啡，现在我喜欢咖啡。',
            '如果我住在意大利，我喜欢咖啡，但我现在喜欢咖啡。',
            '如果我住在意大利，我喜欢咖啡。我喜欢咖啡。',
            '如果我住在意大利，我喜欢茶。现在我喜欢咖啡。',
            '以前，我喜欢咖啡。现在我喜欢咖啡。',
            '以前，我喜欢茶；我喜欢咖啡。',
            '我喜欢咖啡，如果下雨就待在家里。',
            '我喜欢咖啡。',
        ):
            with self.subTest(source=source):
                result, heads = self.derive(source)
                self.assertTrue(result['items'])
                self.assertTrue(any(row['state'] in {'context_supported', 'adopted'} for row in heads))



if __name__=='__main__':unittest.main()

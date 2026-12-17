import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore

A='a'*64
S='b'*64
CHAT='wechat:private:49001'
SRC='c'*64

class EmotionMemoryTests(unittest.TestCase):
    def setUp(self):
        parent=ROOT/'runtime'/'test-temp'
        parent.mkdir(parents=True,exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=parent)
        self.path=Path(self.tmp.name)/'memory.sqlite3'
        self.now=[1800000000000]
        self.store=MemoryStore(self.path,now=lambda:self.now[0])
        self.scope={'accountScope':A,'chatKey':CHAT}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def tag(self, *, source=SRC, text='我很难过。', **changes):
        value={'label':'sad','valence':-.75,'arousal':.6,'dominance':.25,
               'intensity':.8,'confidence':.9,'evidenceText':text,'sourceId':source}
        value.update(changes)
        return value

    def remember(self, request, *, source=SRC, quote='妈妈离世后，我很难过。',
                 content='用户记录妈妈离世这件事', emotion=None, kind='event', slot='family_event'):
        source_record={'subjectId':S,'sourceId':source,'text':quote,'observedAt':self.now[0]}
        item={'subjectId':S,'subject':'成员甲','kind':kind,'slot':slot,'content':content,
              'importance':.7,'confidence':.9,'sourceIds':[source],'observedAt':self.now[0]}
        if emotion is not None:item['emotion']=emotion
        return self.store.remember({**self.scope,'requestId':request,
            'expectedGeneration':self.store.stats(self.scope)['generation'],
            'items':[item],'sourceRecords':[source_record]})

    def rows(self, memory_id):
        return self.store._db.execute('SELECT * FROM memory_emotion_events WHERE memory_id=? ORDER BY observed_at,source_id',(memory_id,)).fetchall()

    def test_emotion_tag_is_literal_self_report_and_metadata_hides_raw_evidence(self):
        result=self.remember('sad-event',emotion=self.tag())
        memory_id=result['memoryIds'][0]
        row=self.store._db.execute('SELECT * FROM memory_emotions WHERE memory_id=?',(memory_id,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['label'],'sad')
        self.assertEqual(row['evidence_text'],'我很难过。')
        self.assertEqual(row['source_id'],SRC)
        self.assertEqual(row['observed_at'],self.now[0])
        raw=self.store._db.execute('SELECT * FROM memories WHERE id=?',(memory_id,)).fetchone()
        view=self.store._memory_metadata(raw,A,CHAT)
        self.assertEqual(view['emotion']['valence'],-.75)
        self.assertNotIn('evidenceText',view['emotion'])
        self.assertNotIn('sourceId',view['emotion'])

    def test_emotion_history_requires_explicit_scoped_ids_and_only_returns_source_on_request(self):
        emotion=self.tag()
        first=self.remember('history-first',source=SRC,quote='我很难过。',
                            content='记录妈妈离世的心情',emotion=emotion)
        memory_id=first['memoryIds'][0]
        self.now[0]+=10
        source='d'*64
        self.remember('history-second',source=source,quote='我很伤心。',
                      content='记录妈妈离世的心情',
                      emotion=self.tag(source=source,text='我很伤心。',label='sad'))
        body={**self.scope,'memoryIds':[memory_id],'subjectIds':[S],
              'expectedGeneration':self.store.stats(self.scope)['generation'],'limit':1}
        default=self.store.emotion_history(body)
        self.assertEqual(len(default['items']),1)
        self.assertEqual(len(default['items'][0]['emotions']),1)
        self.assertNotIn('sourceId',default['items'][0]['emotions'][0])
        self.assertNotIn('evidenceText',default['items'][0]['emotions'][0])
        explicit=self.store.emotion_history({**body,'includeEvidence':True,'limit':8})
        self.assertEqual(len(explicit['items'][0]['emotions']),2)
        self.assertTrue(all('sourceId' in e and 'evidenceText' in e for e in explicit['items'][0]['emotions']))
        wrong_member=self.store.emotion_history({**body,'subjectIds':['f'*64]})
        self.assertEqual(wrong_member['items'],[])
        stale=self.store.emotion_history({**body,'expectedGeneration':8})
        self.assertTrue(stale['stale']);self.assertEqual(stale['items'],[])
        with self.assertRaises(ValueError):self.store.emotion_history({**body,'limit':9})

    def test_new_affect_tables_migrate_additively_without_backfilling_or_erasing_facts(self):
        row=self.remember('legacy',content='content evidence exists but has no affect')
        memory_id=row['memoryIds'][0]
        self.store._db.execute('DROP TABLE memory_emotion_events')
        self.store._db.execute('DROP TABLE memory_emotions')
        self.store.close()
        self.store=MemoryStore(self.path,now=lambda:self.now[0])
        self.assertEqual(self.store.stats(self.scope)['active'],1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotion_events').fetchone()[0],0)
        self.assertIsNotNone(self.store._db.execute('SELECT id FROM memories WHERE id=?',(memory_id,)).fetchone())

    def test_older_affect_tables_gain_current_flag_without_erasing_existing_tags(self):
        result=self.remember('legacy-affect',emotion=self.tag())
        memory_id=result['memoryIds'][0]
        self.store.close()
        db=sqlite3.connect(self.path)
        db.execute('ALTER TABLE memory_emotions DROP COLUMN is_current')
        db.execute('ALTER TABLE memory_emotion_events DROP COLUMN is_current')
        db.commit();db.close()
        self.store=MemoryStore(self.path,now=lambda:self.now[0])
        current=self.store._db.execute('SELECT is_current FROM memory_emotions WHERE memory_id=?',(memory_id,)).fetchone()
        event=self.store._db.execute('SELECT is_current FROM memory_emotion_events WHERE memory_id=?',(memory_id,)).fetchone()
        self.assertEqual(current['is_current'],1)
        self.assertEqual(event['is_current'],1)

    def test_emotion_requires_exact_accepted_same_subject_source(self):
        # Wrong source ID is ignored, while the factual memory is still stored.
        mismatched=self.remember('mismatch',source='d'*64,emotion=self.tag(source=SRC))
        self.assertEqual(mismatched['stored'],1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)
        # A citation belonging to another member cannot tag this member's fact.
        other_source='e'*64
        item={'subjectId':S,'subject':'成员甲','kind':'event','slot':'family_event',
              'content':'用户记录第二件事','importance':.7,'confidence':.9,
              'sourceIds':[other_source],'observedAt':self.now[0],'emotion':self.tag(source=other_source)}
        body={**self.scope,'requestId':'other-subject-source',
              'expectedGeneration':self.store.stats(self.scope)['generation'],'items':[item],
              'sourceRecords':[{'subjectId':'f'*64,'sourceId':other_source,'text':'我很难过。','observedAt':self.now[0]}]}
        result=self.store.remember(body)
        self.assertEqual(result['stored'],1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)

    def test_quotes_code_third_person_and_negated_emotions_are_not_tagged(self):
        cases=[
            ('“我很难过。”', '我很难过。'),
            (chr(96)*3+'我很难过'+chr(96)*3, '我很难过'),
            ('妈妈很难过。', '妈妈很难过。'),
            ('我并不难过。', '我并不难过。'),
            ('我不生气。', '我不生气。'),
        ]
        for index,(source_text,evidence) in enumerate(cases):
            src=format(index+10,'064x')
            self.remember(f'unsupported-{index}',source=src,quote=source_text,
                          content=f'用户记录情绪事实{index}',emotion=self.tag(source=src,text=evidence))
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],5)

    def test_a_third_party_report_of_first_person_emotion_is_not_self_evidence(self):
        source='朋友说我很难过。'
        self.remember('reported-emotion',quote=source,
                      emotion=self.tag(text='我很难过。'))
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memories').fetchone()[0],1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)

    def test_past_self_emotion_is_retained_as_an_historical_memory_not_current_mood(self):
        source='那次项目失败时，我很难过。'
        result=self.remember('past-affect',quote=source,
            content='用户记录那次项目失败的心情',emotion=self.tag(text='我很难过。'))
        memory_id=result['memoryIds'][0]
        latest=self.store._db.execute('SELECT is_current FROM memory_emotions WHERE memory_id=?',(memory_id,)).fetchone()
        history=self.store.emotion_history({**self.scope,'memoryIds':[memory_id],'subjectIds':[S],
            'expectedGeneration':self.store.stats(self.scope)['generation'],'limit':4})
        self.assertEqual(latest['is_current'],0)
        self.assertEqual(history['items'][0]['emotions'][0]['current'],False)

    def test_future_prediction_is_not_persisted_as_felt_emotion(self):
        self.remember('future-affect',quote='我以后会很开心。',
                      content='用户预测未来项目状态',
                      emotion=self.tag(text='我以后会很开心。',label='happy',valence=.7,arousal=.5,dominance=.6))
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)

    def test_invalid_dimensions_and_unknown_diagnostic_label_are_rejected_or_omitted(self):
        with self.assertRaises(ValueError):
            self.remember('bad-valence',emotion=self.tag(valence=1.01))
        self.assertEqual(self.store.stats(self.scope)['total'],0)
        result=self.remember('diagnosis',emotion=self.tag(label='PTSD'))
        self.assertEqual(result['stored'],1)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)

    def test_same_fact_keeps_source_events_idempotently_and_latest_by_observation_time(self):
        first=self.remember('mood-first',source=SRC,quote='我很难过。',
                            content='用户感受到了情绪变化',emotion=self.tag())
        memory_id=first['memoryIds'][0]
        self.now[0]+=5000
        second_source='d'*64
        second=self.remember('mood-second',source=second_source,quote='我现在安心了。',
                             content='用户感受到了情绪变化',
                             emotion=self.tag(source=second_source,text='我现在安心了。',
                                 label='calm',valence=.35,arousal=.2,dominance=.65,intensity=.4))
        self.assertEqual(second['memoryIds'],[memory_id])
        self.assertEqual(len(self.rows(memory_id)),2)
        latest=self.store._db.execute('SELECT label,source_id,observed_at FROM memory_emotions WHERE memory_id=?',(memory_id,)).fetchone()
        self.assertEqual((latest['label'],latest['source_id'],latest['observed_at']),('calm',second_source,self.now[0]))
        replay=self.remember('mood-replay',source=second_source,quote='我现在安心了。',
                             content='用户感受到了情绪变化',
                             emotion=self.tag(source=second_source,text='我现在安心了。',
                                 label='calm',valence=.35,arousal=.2,dominance=.65,intensity=.4))
        self.assertEqual(replay['memoryIds'],[memory_id])
        self.assertEqual(len(self.rows(memory_id)),2)

    def test_forgetting_fact_cascades_emotion_history(self):
        result=self.remember('forget-me',emotion=self.tag())
        memory_id=result['memoryIds'][0]
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotion_events WHERE memory_id=?',(memory_id,)).fetchone()[0],1)
        self.store.forget({**self.scope,'memoryId':memory_id})
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotions').fetchone()[0],0)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_emotion_events').fetchone()[0],0)

    def test_emotion_event_history_is_bounded_and_out_of_order_import_cannot_rewind_latest(self):
        base=self.remember('event-0',source=format(200,'064x'),
                           quote='我很难过。',content='用户记录了同一件压力事件',
                           emotion=self.tag(source=format(200,'064x')))
        memory_id=base['memoryIds'][0]
        newest_source='d'*64
        self.now[0]+=100000
        self.remember('event-newest',source=newest_source,quote='我现在安心了。',
                      content='用户记录了同一件压力事件',
                      emotion=self.tag(source=newest_source,text='我现在安心了。',
                          label='calm',valence=.2,arousal=.2,dominance=.6,intensity=.35))
        newest_row=self.store._db.execute('SELECT source_id,observed_at FROM memory_emotions WHERE memory_id=?',(memory_id,)).fetchone()
        self.assertEqual((newest_row['source_id'],newest_row['observed_at']),(newest_source,self.now[0]))
        for index in range(1,19):
            source=format(200+index,'064x')
            self.now[0]+=1000
            self.remember(f'event-{index}',source=source,
                quote='我为这个结果很开心。',content='用户记录了同一件压力事件',
                emotion=self.tag(source=source,text='我为这个结果很开心。',
                    label='happy',valence=.65,arousal=.7,dominance=.7,intensity=.7))
        self.assertEqual(len(self.rows(memory_id)),16)
        self.assertEqual(self.store._db.execute('SELECT source_id FROM memory_emotions WHERE memory_id=?',(memory_id,)).fetchone()[0],format(218,'064x'))

if __name__=='__main__':
    unittest.main(verbosity=2)

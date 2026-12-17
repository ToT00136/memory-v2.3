"""Authoritative resident profile reads; synthetic SQLite only, no model calls."""
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryOrganization import MemoryMaintenance
A='a'*64;S='b'*64;CHAT='wechat:private:123'
H=lambda x:hashlib.sha256(str(x).encode()).hexdigest()
class ResidentCoverageTests(unittest.TestCase):
 def setUp(self):
  self.base=ROOT/'runtime/test-data';self.base.mkdir(parents=True,exist_ok=True)
  self.tmp=tempfile.TemporaryDirectory(prefix='resident-coverage-',dir=self.base);self.db=Path(self.tmp.name)/'memory.sqlite3';self.store=MemoryStore(self.db);self.n=0
 def tearDown(self):
  self.store.close();self.assertTrue(Path(self.tmp.name).resolve().is_relative_to(self.base.resolve()));self.tmp.cleanup()
 def generation(self,a=A,c=CHAT):return self.store.stats({'accountScope':a,'chatKey':c})['generation']
 def fact(self,content='用户现在在学Rust',source='我现在在学Rust。',slot='study_language',kind='preference',a=A,c=CHAT,sid=S,supersedes=None,importance=.7):
  self.n+=1;src=H('resident-source-'+str(self.n));item={'subjectId':sid,'subject':'用户','kind':kind,'slot':slot,'content':content,'claimText':source,'sourceIds':[src],'importance':importance,'confidence':.95}
  if supersedes:item['supersedes']=supersedes
  result=self.store.remember({'accountScope':a,'chatKey':c,'expectedGeneration':self.generation(a,c),'requestId':'resident-'+str(self.n),'items':[item],'sourceRecords':[{'subjectId':sid,'sourceId':src,'text':source,'observedAt':self.store.now()}]});self.assertTrue(result['ok']);return result['memoryIds'][0],src
 def view(self,**kw):
  row=self.store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(A,CHAT)).fetchone();generation=row[0] if row else 0
  return self.store.working_set({'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'expectedGeneration':generation,'coverageMode':'resident_profile_v1','needKey':'study_language',**kw})
 def test_unique_snapshot_is_complete_bound_and_read_only(self):
  mid,_=self.fact();before=self.store._db.total_changes;r=self.view();again=self.view();self.assertEqual(self.store._db.total_changes,before)
  self.assertEqual([x['id'] for x in r['items']],[mid]);self.assertTrue(r['coverage']['complete']);self.assertEqual(r['coverage']['cardinality'],1);self.assertFalse(r['budgetExhausted'])
  binding=H(json.dumps(['resident_profile_v1',A,CHAT,[S],'study_language'],separators=(',',':')));self.assertEqual(r['coverage']['scopeBinding'],binding);self.assertRegex(r['coverage']['revision'],r'^[a-f0-9]{64}$');self.assertEqual(r['coverage']['revision'],again['coverage']['revision'])
 def test_empty_is_not_a_negative_personal_fact(self):
  r=self.view();self.assertEqual(r['items'],[]);self.assertTrue(r['coverage']['complete']);self.assertEqual(r['coverage']['cardinality'],0);self.assertFalse(r['budgetExhausted']);self.assertIsNone(r['coverage']['revision'])
 def test_two_and_three_rows_honestly_exceed_single_value_capacity(self):
  self.fact();self.fact('用户现在在学Go','我现在在学Go。');r=self.view();self.assertEqual(r['items'],[]);self.assertTrue(r['budgetExhausted']);self.assertTrue(r['coverage']['truncated']);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['cardinality'])
  self.fact('用户现在在学Java','我现在在学Java。');self.assertTrue(self.view()['budgetExhausted'])
 def test_all_aliases_participate_in_uniqueness(self):
  self.fact(slot='hobby',content='用户平时的爱好是游泳',source='我平时的爱好是游泳。');self.fact(slot='interests',content='用户平时的兴趣是阅读',source='我平时的兴趣是阅读。');r=self.view(needKey='hobby');self.assertEqual(r['items'],[]);self.assertTrue(r['budgetExhausted'])
  self.assertFalse(r['coverage']['complete']);self.assertTrue(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'capacity_exceeded');self.assertIsNone(r['coverage']['revision']);self.assertIsNone(r['coverage']['cardinality'])
 def test_every_hobby_alias_pair_reaches_the_capacity_guard(self):
  # A fresh subject per ordered pair prevents one earlier pair's rows from
  # satisfying a later pair. Equal aliases are included, not just permutations.
  aliases=('hobby','interests','hobbies')
  for left in aliases:
   for right in aliases:
    with self.subTest(left=left,right=right):
     sid=H('hobby-pair-'+left+'-'+right)
     first,_=self.fact(sid=sid,slot=left,content='用户平时的爱好是游泳',source='我平时的爱好是游泳。')
     second,_=self.fact(sid=sid,slot=right,content='用户平时的兴趣是阅读',source='我平时的兴趣是阅读。')
     self.assertNotEqual(first,second)
     active=self.store._db.execute('SELECT id,slot FROM memories WHERE account=? AND chat=? AND subject_id=? AND active=1',(A,CHAT,sid)).fetchall()
     self.assertEqual({row['id'] for row in active},{first,second});self.assertCountEqual([row['slot'] for row in active],[left,right])
     self.assertEqual(self.store._db.execute('SELECT memory_id FROM memory_archives WHERE memory_id IN (?,?)',(first,second)).fetchall(),[])
     r=self.view(subjectIds=[sid],needKey='hobby')
     self.assertEqual(r['items'],[]);self.assertTrue(r['budgetExhausted']);self.assertFalse(r['coverage']['complete']);self.assertTrue(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'capacity_exceeded');self.assertIsNone(r['coverage']['revision']);self.assertIsNone(r['coverage']['cardinality'])
 def test_each_hobby_alias_accepts_one_explicit_sourced_assertion(self):
  for slot in ('hobby','interests','hobbies'):
   for noun in ('爱好','兴趣'):
    with self.subTest(slot=slot,predicate=noun):
     sid=H('one-hobby-'+slot+'-'+noun)
     mid,_=self.fact(sid=sid,slot=slot,content='用户平时的'+noun+'是游泳',source='我平时的'+noun+'是游泳。')
     r=self.view(subjectIds=[sid],needKey='hobby')
     self.assertEqual([row['id'] for row in r['items']],[mid]);self.assertTrue(r['coverage']['complete']);self.assertEqual(r['coverage']['cardinality'],1);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'fresh_unique');self.assertRegex(r['coverage']['revision'],r'^[a-f0-9]{64}$')
 def test_general_likes_do_not_become_hobby_evidence(self):
  # Keep the original rejected two-record fixture as a safety negative.
  self.fact(slot='hobby',content='用户平时喜欢游泳',source='我平时喜欢游泳。');self.fact(slot='interests',content='用户平时喜欢阅读',source='我平时喜欢阅读。')
  r=self.view(needKey='hobby')
  self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'unclassified_profile')
  for slot in ('hobby','interests','hobbies'):
   for value in ('游泳','阅读'):
    with self.subTest(slot=slot,value=value):
     sid=H('general-like-'+slot+'-'+value)
     self.fact(sid=sid,slot=slot,content='用户平时喜欢'+value,source='我平时喜欢'+value+'。')
     r=self.view(subjectIds=[sid],needKey='hobby')
     self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'unclassified_profile')
 def test_scope_is_filtered_before_uniqueness_and_unknown_guards(self):
  mid,_=self.fact();self.fact(sid='c'*64);self.fact(c='wechat:private:456');self.fact(a='d'*64);self.fact(slot='unknown',sid='e'*64)
  r=self.view();self.assertEqual([x['id'] for x in r['items']],[mid]);self.assertTrue(r['coverage']['complete'])
 def test_unknown_slot_in_same_scope_prevents_completeness(self):
  # Preserve the old source/claim pair. Its recognizable dietary predicate
  # rejects the empty slot before evaluating the additional source qualifier.
  self.fact();self.fact(content='用户喜欢清淡饮食',source='我平时喜欢清淡饮食。',slot=None);r=self.view();self.assertEqual(r['items'],[]);self.assertEqual(r['coverage']['reason'],'slot_source_mismatch')
  self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertIsNone(r['coverage']['cardinality']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated'])
 def test_recognized_predicate_with_wrong_nonempty_slot_blocks_completeness(self):
  self.fact();self.fact(content='用户平时喜欢清淡饮食',source='我平时喜欢清淡饮食。',slot='hobby')
  r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'slot_source_mismatch')
 def test_matching_predicate_and_time_with_empty_slot_blocks_completeness(self):
  self.fact();self.fact(content='用户平时喜欢清淡饮食',source='我平时喜欢清淡饮食。',slot=None)
  r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'slot_source_mismatch')
 def test_unknown_predicate_is_unclassified_even_with_a_known_slot(self):
  self.fact();self.fact(content='用户平时欣赏游泳',source='我平时欣赏游泳。',slot='hobby')
  r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'unclassified_profile')
 def test_correct_slot_does_not_erase_an_extra_source_qualifier(self):
  self.fact();self.fact(content='用户喜欢清淡饮食',source='我平时喜欢清淡饮食。',slot='diet_preference')
  r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.assertIsNone(r['coverage']['revision']);self.assertFalse(r['budgetExhausted']);self.assertFalse(r['coverage']['truncated']);self.assertEqual(r['coverage']['reason'],'source_contract_unproven')
 def test_unknown_custom_profile_slot_prevents_completeness(self):
  self.fact();self.fact('用户现在在学Go','我现在在学Go。',slot='legacy_language');self.assertFalse(self.view()['coverage']['complete'])
 def test_event_in_a_profile_slot_is_not_a_profile_authority(self):
  self.fact(kind='event');r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete'])
 def test_uncertain_quoted_third_party_and_historical_sources_do_not_authorize(self):
  for source in ['我猜我现在在学Rust。','我不清楚是否在学Rust。','“我现在在学Rust。”','我爸现在在学Rust。','我以前在学Rust。']:
   with self.subTest(source=source):
    self.fact(source=source);r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete']);self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S})
 def test_missing_source_record_does_not_become_legacy_authority(self):
  _,src=self.fact();self.store._db.execute('DELETE FROM source_records WHERE source_id=?',(src,));self.store._db.commit();r=self.view();self.assertEqual(r['items'],[]);self.assertFalse(r['coverage']['complete'])
 def test_revoked_source_marker_blocks_even_if_source_text_was_restored(self):
  _,src=self.fact();self.store._db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(A,CHAT,S,src,1,0));self.store._db.commit();self.assertEqual(self.view()['items'],[])
 def test_disputed_claim_does_not_authorize(self):
  mid,_=self.fact();self.store._db.execute("UPDATE memory_claims SET claim_state='disputed' WHERE memory_id=?",(mid,));self.store._db.commit();self.assertEqual(self.view()['items'],[])
 def test_missing_structured_claim_does_not_erase_a_clear_sourced_fact(self):
  mid,_=self.fact();self.store._db.execute('DELETE FROM memory_claims WHERE memory_id=?',(mid,));self.store._db.commit();r=self.view();self.assertEqual([x['id'] for x in r['items']],[mid]);self.assertTrue(r['coverage']['complete'])
 def test_explicit_noncurrent_claim_is_not_authorized(self):
  mid,_=self.fact();changed=self.store._db.execute("UPDATE memory_claims SET claim_state='uncertain' WHERE memory_id=?",(mid,)).rowcount;self.assertEqual(changed,1);self.store._db.commit();self.assertFalse(self.view()['coverage']['complete'])
 def test_archive_restore_and_forget_keep_original_generation_contract(self):
  mid,_=self.fact(importance=.2);old=self.view();m=MemoryMaintenance(self.store,{})
  archived=m.archive({'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'memoryIds':[mid],'expectedGeneration':0,'olderThanMs':0});self.assertGreater(archived['generation'],0);self.assertTrue(self.view(expectedGeneration=0)['stale']);self.assertEqual(self.view()['items'],[])
  m.restore({'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'memoryIds':[mid],'expectedGeneration':archived['generation']});self.assertEqual(self.view()['items'][0]['id'],mid)
  self.store.forget({'accountScope':A,'chatKey':CHAT,'subjectId':S});self.assertEqual(self.view()['items'],[]);self.assertTrue(self.view(expectedGeneration=old['generation'])['stale'])
 def test_same_generation_new_record_invalidates_the_previous_unique_view(self):
  self.fact();old=self.view();self.fact('用户现在在学Go','我现在在学Go。');r=self.view();self.assertEqual(old['generation'],r['generation']);self.assertFalse(r['coverage']['complete']);self.assertTrue(r['budgetExhausted'])
 def test_normal_correction_returns_the_new_sole_record_without_reusing_old_proof(self):
  mid,_=self.fact();old=self.view();new,_=self.fact('用户现在在学Go','我现在在学Go。',supersedes=mid);r=self.view();self.assertEqual(r['generation'],old['generation']);self.assertEqual(r['items'][0]['id'],new);self.assertNotEqual(r['coverage']['revision'],old['coverage']['revision'])
 def test_simulated_same_id_source_and_content_update_returns_a_fresh_revision(self):
  mid,src=self.fact();old=self.view();self.store._db.execute('UPDATE memories SET content=? WHERE id=?',('用户现在在学Go',mid));self.store._db.execute('UPDATE source_records SET text=? WHERE source_id=?',('我现在在学Go。',src));self.store._db.commit();r=self.view();self.assertEqual(r['items'][0]['id'],mid);self.assertIn('Go',r['items'][0]['content']);self.assertNotEqual(r['coverage']['revision'],old['coverage']['revision']);self.assertEqual(r['generation'],old['generation'])
 def test_external_commit_during_snapshot_fails_closed(self):
  self.fact();original=self.store._memory_metadata;done=False
  def interleave(row,a,c):
   nonlocal done
   if not done:
    done=True
    other=sqlite3.connect(self.db)
    try:other.execute('UPDATE memories SET confidence=.8');other.commit()
    finally:other.close()
   return original(row,a,c)
  self.store._memory_metadata=interleave;r=self.view();self.assertTrue(r['stale']);self.assertEqual(r['items'],[]);self.assertEqual(r['coverage']['reason'],'concurrent_change')
 def test_simulated_same_connection_write_during_read_is_not_authorized(self):
  self.fact();original=self.store._memory_metadata
  def interleave(row,a,c):
   result=original(row,a,c);self.store._db.execute('UPDATE memories SET confidence=.8');return result
  self.store._memory_metadata=interleave;r=self.view();self.assertTrue(r['stale']);self.assertEqual(r['items'],[])
 def test_cross_process_commit_is_seen_on_the_next_fresh_read(self):
  self.fact();old=self.view();code='import sqlite3,sys;db=sqlite3.connect(sys.argv[1]);db.execute("UPDATE memories SET confidence=.8");db.commit();db.close()'
  subprocess.run([sys.executable,'-B','-c',code,str(self.db)],check=True,capture_output=True);r=self.view();self.assertTrue(r['coverage']['complete']);self.assertNotEqual(r['coverage']['revision'],old['coverage']['revision'])
 def test_restart_and_store_replacement_change_epoch_not_generation(self):
  self.fact();old=self.view();self.store.close();self.store=MemoryStore(self.db);r=self.view();self.assertEqual(r['generation'],old['generation']);self.assertNotEqual(r['coverage']['storeEpoch'],old['coverage']['storeEpoch']);self.assertNotEqual(r['coverage']['revision'],old['coverage']['revision'])
 def test_source_budget_is_explicit_and_never_authorizes_a_partial_evidence_set(self):
  for _ in range(13):self.fact()
  r=self.view();self.assertEqual(r['items'],[]);self.assertTrue(r['budgetExhausted']);self.assertEqual(r['coverage']['reason'],'source_budget_exceeded')
 def test_no_schema_or_default_legacy_response_change(self):
  self.fact();before=[tuple(x) for x in self.store._db.execute('SELECT name,sql FROM sqlite_master ORDER BY name')];self.view();after=[tuple(x) for x in self.store._db.execute('SELECT name,sql FROM sqlite_master ORDER BY name')];self.assertEqual(before,after)
  legacy=self.store.working_set({'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'expectedGeneration':0,'selectors':[{'subjectId':S,'kind':'preference','slot':'study_language'}]});self.assertNotIn('coverage',legacy);self.assertNotIn('budgetExhausted',legacy)
 def test_busy_or_invalid_requests_do_not_commit_an_unrelated_transaction(self):
  self.fact();self.store._db.execute('BEGIN');r=self.view();self.assertEqual(r['coverage']['reason'],'transaction_busy');self.assertFalse(r['ok']);self.assertIsNone(r['generation']);self.assertIsNone(r['stale']);self.assertTrue(self.store._db.in_transaction);self.store._db.rollback()
  for fields in [{'needKey':'unknown'},{'subjectIds':[S,'c'*64]},{'coverageMode':'unknown'},{'expectedGeneration':True}]:
   with self.subTest(fields=fields):
    with self.assertRaises(ValueError):self.view(**fields)
if __name__=='__main__':unittest.main()

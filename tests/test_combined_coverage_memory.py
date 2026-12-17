"""Joint coverage/identity tests: actual SQLite RAM only, no file DB or HTTP socket."""
import hashlib,json,sys,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
import test_security_revision_memory as security
from core.memory.IdentityConstitution import IdentityDenied
class CombinedCoverageMemoryTests(unittest.TestCase):
 def setUp(self):
  self.fixture=security.SecurityMemoryTests();self.fixture.setUp();self.fixture.managed();self.source,self.mid=self.fixture.fact(1);self.store=self.fixture.s;self.db=self.store._db
  self.ns=self.fixture.i.instance(security.A,security.C,self.fixture.logical())['namespace'];self.initial=self.db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(self.ns,security.C)).fetchone()[0]
 def tearDown(self):self.fixture.tearDown()
 def view(self,expected=None,**extra):
  return self.store.working_set(self.fixture.body(expectedGeneration=self.initial if expected is None else expected,coverageMode='resident_profile_v1',needKey='reply_style',**extra))
 def add_profile(self,tag,content,source,slot,supersedes=None):
  src=security.H('joint-extra-'+tag)
  response=self.store.remember(self.fixture.body(requestId='joint-extra-'+tag,expectedGeneration=self.initial,items=[{'subjectId':security.S,'subject':'用户','kind':'preference','slot':slot,'content':content,'claimText':source,'sourceIds':[src],**({'supersedes':supersedes} if supersedes else {})}],sourceRecords=[{'subjectId':security.S,'sourceId':src,'text':source,'observedAt':self.fixture.at}]))
  return response['memoryIds'][0],src
 def floor(self,value):
  self.db.execute('INSERT INTO scopes(account,chat,generation) VALUES(?,?,?) ON CONFLICT(account,chat) DO UPDATE SET generation=excluded.generation',(security.A,security.C,value));self.db.commit()
 def test_higher_physical_floor_rejects_old_namespace_generation_without_sync(self):
  self.floor(self.initial+3);before=self.db.total_changes
  with patch.object(self.store,'_generation',side_effect=AssertionError('write-generation helper called')):
   result=self.view();self.assertTrue(result['stale']);self.assertEqual(result['generation'],self.initial+3);self.assertFalse(result['coverage']['complete']);self.assertEqual(result['items'],[])
  self.assertEqual(self.db.total_changes,before);self.assertEqual(self.db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(self.ns,security.C)).fetchone()[0],self.initial)
 def test_exact_effective_floor_can_read_without_writing_namespace(self):
  self.floor(self.initial+4);before=self.db.total_changes
  with patch.object(self.store,'_generation',side_effect=AssertionError('write-generation helper called')):
   result=self.view(self.initial+4);self.assertTrue(result['coverage']['complete']);self.assertEqual(result['items'][0]['id'],self.mid);self.assertEqual(result['generation'],self.initial+4)
  self.assertEqual(self.db.total_changes,before)
 def test_namespace_generation_is_not_downgraded_by_a_lower_physical_floor(self):
  self.floor(0);result=self.view();self.assertTrue(result['coverage']['complete']);self.assertEqual(result['generation'],self.initial)
 def test_missing_namespace_scope_does_not_get_created_by_coverage(self):
  self.floor(4);self.db.execute('DELETE FROM scopes WHERE account=? AND chat=?',(self.ns,security.C));self.db.commit();before=self.db.total_changes
  self.assertTrue(self.view(0)['stale']);result=self.view(4);self.assertTrue(result['coverage']['complete']);self.assertEqual(result['generation'],4);self.assertEqual(self.db.total_changes,before);self.assertIsNone(self.db.execute('SELECT 1 FROM scopes WHERE account=? AND chat=?',(self.ns,security.C)).fetchone())
 def test_missing_physical_scope_uses_existing_namespace_without_insert(self):
  self.db.execute('DELETE FROM scopes WHERE account=? AND chat=?',(security.A,security.C));self.db.commit();before=self.db.total_changes;self.assertTrue(self.view()['coverage']['complete']);self.assertEqual(self.db.total_changes,before);self.assertIsNone(self.db.execute('SELECT 1 FROM scopes WHERE account=? AND chat=?',(security.A,security.C)).fetchone())
 def test_physical_revocation_survives_restored_namespace_source(self):
  self.db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(security.A,security.C,security.S,self.source,self.fixture.at,self.initial));self.db.commit();result=self.view();self.assertEqual(result['items'],[]);self.assertFalse(result['coverage']['complete']);self.assertIsNotNone(self.db.execute('SELECT 1 FROM source_records WHERE source_id=?',(self.source,)).fetchone())
 def test_namespace_revocation_is_checked_independently_of_physical_account(self):
  self.db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(self.ns,security.C,security.S,self.source,self.fixture.at,self.initial));self.db.commit();self.assertFalse(self.view()['coverage']['complete'])
 def test_identity_is_rechecked_inside_the_coverage_snapshot(self):
  original=self.store._resident_profile_view
  def retire_after_outer_guard(body):
   self.db.execute("UPDATE identity_instances SET state='retired' WHERE namespace=?",(self.ns,));self.db.commit();return original(body)
  with patch.object(self.store,'_resident_profile_view',side_effect=retire_after_outer_guard):
   with self.assertRaises(IdentityDenied):self.view()
  self.assertFalse(self.db.in_transaction)
 def test_binding_uses_host_resolved_namespace_not_claimed_owner(self):
  result=self.view(owner='f'*64);self.assertTrue(result['coverage']['complete']);expected=hashlib.sha256(json.dumps(['resident_profile_v1',self.ns,security.C,[security.S],'reply_style'],separators=(',',':')).encode()).hexdigest();physical=hashlib.sha256(json.dumps(['resident_profile_v1',security.A,security.C,[security.S],'reply_style'],separators=(',',':')).encode()).hexdigest();self.assertEqual(result['coverage']['scopeBinding'],expected);self.assertNotEqual(expected,physical)
  supplied=self.view(logicalId=security.H('two'));self.assertEqual(supplied['coverage']['scopeBinding'],expected);self.assertEqual(supplied['items'][0]['id'],self.mid)
 def test_freeze_invalidates_old_generation_but_does_not_forbid_reads(self):
  row=self.fixture.i.instance(security.A,security.C,self.fixture.logical());self.fixture.i.transition(self.fixture.body(logicalId=self.fixture.logical(),expectedIdentityRevision=row['revision'],state='frozen'));self.assertTrue(self.view()['stale']);self.assertTrue(self.view(self.initial+1)['coverage']['complete'])
 def test_handler_reports_effective_floor_without_a_write_sync(self):
  self.floor(self.initial+2);before=self.db.total_changes
  with patch.object(self.store,'_generation',side_effect=AssertionError('write-generation helper called')):
   status,result=self.fixture.dispatch('/v1/working-set',self.fixture.body(expectedGeneration=self.initial,coverageMode='resident_profile_v1',needKey='reply_style'));self.assertEqual(status,200);self.assertTrue(result['stale']);self.assertEqual(result['generation'],self.initial+2)
  self.assertEqual(self.db.total_changes,before)
 def test_corrupt_optional_fts_cannot_roll_back_ram_source_revocation(self):
  self.assertTrue(self.store._has_fts)
  self.db.execute('DROP TABLE memory_fts');self.db.execute('CREATE TABLE memory_fts(k TEXT PRIMARY KEY) WITHOUT ROWID');self.db.commit()
  result=self.store.revoke_source(self.fixture.body(subjectId=security.S,sourceId=self.source,expectedGeneration=self.initial));self.assertTrue(result['sourceRevoked']);self.assertTrue(result['derivedDegraded']);self.assertIsNone(self.db.execute('SELECT 1 FROM memories WHERE id=?',(self.mid,)).fetchone());read=self.view(result['generation']);self.assertFalse(read['stale']);self.assertEqual(read['items'],[]);self.assertEqual(read['coverage']['cardinality'],0)
 def test_restored_ram_fact_and_source_cannot_override_canonical_revocation(self):
  tables=['memories','source_records','sources'];saved={}
  for name in tables:
   columns=[r[1] for r in self.db.execute('PRAGMA table_info('+name+')')];rows=[tuple(r) for r in self.db.execute('SELECT * FROM '+name)];saved[name]=(columns,rows)
  result=self.store.revoke_source(self.fixture.body(subjectId=security.S,sourceId=self.source,expectedGeneration=self.initial));self.assertTrue(result['sourceRevoked'])
  for name in tables:
   columns,rows=saved[name]
   for row in rows:self.db.execute('INSERT OR REPLACE INTO '+name+'('+','.join(columns)+') VALUES('+','.join('?' for _ in row)+')',row)
  self.db.commit();read=self.view(result['generation']);self.assertEqual(read['items'],[]);self.assertFalse(read['coverage']['complete']);self.assertIsNotNone(self.db.execute('SELECT 1 FROM memories WHERE id=?',(self.mid,)).fetchone())
 def test_nonselected_record_physical_revocation_blocks_the_whole_audit(self):
  _,src=self.add_profile('language','用户现在在学Rust','我现在在学Rust。','study_language');self.assertTrue(self.view()['coverage']['complete'])
  self.db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(security.A,security.C,security.S,src,self.fixture.at,self.initial));self.db.commit();result=self.view();self.assertFalse(result['stale']);self.assertFalse(result['coverage']['complete']);self.assertEqual(result['coverage']['reason'],'source_contract_unproven');self.assertEqual(result['items'],[])
 def test_nonselected_record_namespace_revocation_also_blocks_audit(self):
  _,src=self.add_profile('language','用户现在在学Rust','我现在在学Rust。','study_language');self.assertTrue(self.view()['coverage']['complete'])
  self.db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(self.ns,security.C,security.S,src,self.fixture.at,self.initial));self.db.commit();self.assertFalse(self.view()['coverage']['complete'])
 def test_tombstones_of_other_members_and_chats_do_not_pollute_the_audit(self):
  _,src=self.add_profile('language','用户现在在学Rust','我现在在学Rust。','study_language')
  for account,chat,subject in [(security.A,security.C,'c'*64),(self.ns,'wechat:private:456',security.S)]:self.db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',(account,chat,subject,src,self.fixture.at,self.initial))
  self.db.commit();self.assertTrue(self.view()['coverage']['complete'])
 def test_audit_requires_the_explicit_trusted_revocation_collection(self):
  from core.memory.ResidentSourceProof import audit_profile_scope
  with self.assertRaises(TypeError):audit_profile_scope(self.db,self.ns,security.C,security.S)
  for accounts in [(),(security.A,),(self.ns,security.A,'d'*64)]:
   with self.subTest(accounts=accounts):self.assertEqual(audit_profile_scope(self.db,self.ns,security.C,security.S,revocation_accounts=accounts)['reason'],'revocation_scope_unproven')
 def test_nonselected_temporal_mismatch_cannot_hide_behind_a_safe_selected_fact(self):
  self.add_profile('past-language','用户现在在学Rust','我以前在学Rust。','study_language');result=self.view();self.assertFalse(result['coverage']['complete']);self.assertEqual(result['items'],[])
 def test_same_generation_correction_keeps_qualifier_and_predicate_in_new_proof(self):
  before=self.view();src=security.H('joint-correction');text='我平时喜欢详细回复。';response=self.store.remember(self.fixture.body(requestId='joint-correction',expectedGeneration=self.initial,items=[{'subjectId':security.S,'subject':'用户','kind':'preference','slot':'reply_style','content':'用户平时喜欢详细回复','claimText':text,'sourceIds':[src],'supersedes':self.mid}],sourceRecords=[{'subjectId':security.S,'sourceId':src,'text':text,'observedAt':self.fixture.at}]))
  result=self.view();self.assertEqual(result['generation'],before['generation']);self.assertTrue(result['coverage']['complete']);self.assertEqual(result['items'][0]['id'],response['memoryIds'][0]);self.assertIn('平时喜欢详细回复',result['items'][0]['content']);self.assertNotEqual(result['coverage']['revision'],before['coverage']['revision'])
 def test_zero_slot_cardinality_does_not_claim_absence_of_source_semantics(self):
  self.add_profile('two-facets','用户现在口味偏清淡','我现在口味偏清淡。我现在在学Rust。','diet_preference')
  result=self.store.working_set(self.fixture.body(expectedGeneration=self.initial,coverageMode='resident_profile_v1',needKey='study_language'));self.assertTrue(result['coverage']['complete']);self.assertEqual(result['coverage']['cardinality'],0);self.assertEqual(result['items'],[]);self.assertEqual(result['coverage']['proofScope'],'bounded_literal_active_records');self.assertIsNone(result['coverage']['revision'])
 def test_nonselected_predicate_mismatch_blocks_coverage_without_rewriting_fact(self):
  mid,_=self.add_profile('like-prefer','用户现在偏好清淡饮食','我现在喜欢清淡饮食。','diet_preference');result=self.view();self.assertFalse(result['coverage']['complete']);self.assertEqual(self.db.execute('SELECT content FROM memories WHERE id=?',(mid,)).fetchone()[0],'用户现在偏好清淡饮食')
 def test_original_recent_change_source_does_not_prove_an_explicit_present_summary(self):
  mid,src=self.add_profile('recent-source','用户现在在学Go','我最近改学 Go 了。','study_language');result=self.store.working_set(self.fixture.body(expectedGeneration=self.initial,coverageMode='resident_profile_v1',needKey='study_language'));self.assertFalse(result['coverage']['complete']);self.assertEqual(result['items'],[]);self.assertEqual(self.db.execute('SELECT text FROM source_records WHERE source_id=?',(src,)).fetchone()[0],'我最近改学 Go 了。')
 def test_original_recent_change_canonical_is_preserved_for_ordinary_fallback(self):
  mid,_=self.add_profile('recent-canonical','我最近改学 Go 了。','我最近改学 Go 了。','study_language');result=self.store.working_set(self.fixture.body(expectedGeneration=self.initial,coverageMode='resident_profile_v1',needKey='study_language'));self.assertFalse(result['coverage']['complete']);self.assertEqual(result['items'],[])
  ordinary=self.store.working_set(self.fixture.body(expectedGeneration=self.initial,selectors=[{'subjectId':security.S,'kind':'preference','slot':'study_language'}]));self.assertEqual(ordinary['items'][0]['id'],mid);self.assertEqual(ordinary['items'][0]['content'],'我最近改学 Go 了。');self.assertNotIn('coverage',ordinary)
 def test_omitted_habit_qualifier_is_rejected_and_faithful_correction_remains_usable(self):
  mid,_=self.add_profile('habit-omitted','用户的饮食口味偏清淡','我平时口味偏清淡。','diet_preference');read=lambda:self.store.working_set(self.fixture.body(expectedGeneration=self.initial,coverageMode='resident_profile_v1',needKey='diet_preference'));self.assertFalse(read()['coverage']['complete'])
  new,_=self.add_profile('habit-faithful','用户平时的饮食口味偏清淡','我平时口味偏清淡。','diet_preference',supersedes=mid);result=read();self.assertTrue(result['coverage']['complete']);self.assertEqual(result['items'][0]['id'],new);self.assertIn('平时',result['items'][0]['content'])
if __name__=='__main__':unittest.main(verbosity=2)

"""Identity schema residue regressions: only synthetic SQLite :memory:."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]));sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_managed_binding_memory import Fixture,A,C,S,H
from core.memory.MemoryStore import MemoryStore
from core.memory.IdentityConstitution import IdentityConstitution,IdentityDenied,installed,migrate
class ResidueTests(unittest.TestCase):
 def setUp(self):
  self.f=Fixture(False);self.addCleanup(self.f.close)
 def manage(self):
  migrate(self.f.s,synthetic=True);self.f.i=IdentityConstitution(self.f.s)
  self.f.i.provision(self.f.body(logicalId=H('A'),core={'personaDigest':H('persona'),'identityDigest':H('core')}))
  self.f.seed('我现在学习 Go');self.g=self.f.gen()
  db=self.f.s._db;self.marker_sql=db.execute("SELECT sql FROM sqlite_master WHERE name='identity_schema'").fetchone()[0];self.marker_rows=[tuple(r) for r in db.execute('SELECT * FROM identity_schema')]
 def damage(self):self.f.s._db.execute('DROP TABLE identity_schema');self.f.s._db.commit()
 def restore(self):
  self.f.s._db.execute(self.marker_sql);self.f.s._db.executemany('INSERT INTO identity_schema VALUES(?,?,?)',self.marker_rows);self.f.s._db.commit()
 def request(self):return self.f.body(expectedGeneration=self.g,coverageMode='resident_profile_v1',needKey='study_language')
 def assert_policy_denied(self):
  for action in [lambda:installed(self.f.s._db),self.f.cold,lambda:self.f.s.recall(self.f.body(query='Rust Go Python')),lambda:self.f.s.working_set(self.request())]:
   with self.subTest(action=action),self.assertRaisesRegex(IdentityDenied,'identity_policy_unavailable'):action()
  for route,body in [('/recall',self.f.body(query='Rust Go Python')),('/v1/working-set',self.request())]:
   status,result=self.f.dispatch(route,body);self.assertEqual(status,403);self.assertEqual(result['error'],'identity_policy_unavailable');self.assertNotIn('residentBindings',result);self.assertNotIn('coverage',result);self.assertNotIn('items',result)
 def test_missing_marker_and_missing_provider_never_reopens_physical_facts(self):
  self.manage();self.f.s.trusted_identity=None
  with self.assertRaises(IdentityDenied):self.f.cold()
  self.damage();self.assert_policy_denied()
  self.assertEqual(self.f.s._db.execute('SELECT count(*) FROM identity_instances').fetchone()[0],1)
  self.assertEqual(self.f.s._db.execute('SELECT count(*) FROM memories WHERE account=?',(A,)).fetchone()[0],1)
 def test_configured_provider_cannot_bless_missing_policy_marker(self):
  self.manage();self.damage();self.assert_policy_denied()
 def test_exact_policy_restore_does_not_restore_missing_provider(self):
  self.manage();self.damage();self.f.s.trusted_identity=None;self.assert_policy_denied();self.restore()
  with self.assertRaises(IdentityDenied):self.f.cold()
  self.f.s.trusted_identity=self.f.p;cold=self.f.cold();hot=self.f.hot()
  self.assertTrue(hot['coverage']['complete']);self.assertTrue(hot['coverage']['admission']['managed']);self.assertTrue(cold['residentBindings']['study_language']['managed']);self.assertTrue(cold['items']);self.assertTrue(all('Go' in r['content'] and 'Rust' not in r['content'] for r in cold['items']));self.assertEqual(cold['residentBindings']['study_language'],hot['coverage']['admission'])
 def test_missing_policy_survives_ram_snapshot_reload_as_denial(self):
  self.manage();self.damage();fresh=MemoryStore(':memory:',trusted_identity=None);self.f.s._db.backup(fresh._db);self.f.s.close();self.f.s=fresh;self.assert_policy_denied()
 def test_residual_empty_or_partial_objects_are_not_an_unmanaged_store(self):
  for sql in ['CREATE TABLE identity_instances(namespace TEXT)','CREATE TABLE identity_audit(note TEXT)','CREATE VIEW identity_grants AS SELECT 1 AS grant_id','CREATE TABLE IDENTITY_ORPHAN(note TEXT)']:
   with self.subTest(sql=sql):
    f=Fixture(False)
    try:
     f.s._db.execute(sql);f.s._db.commit();before=[tuple(r) for r in f.s._db.execute('SELECT name,type FROM sqlite_master ORDER BY name')]
     with self.assertRaisesRegex(IdentityDenied,'identity_policy_unavailable'):f.cold()
     with self.assertRaisesRegex(IdentityDenied,'identity_policy_unavailable'):migrate(f.s,synthetic=True)
     self.assertEqual(before,[tuple(r) for r in f.s._db.execute('SELECT name,type FROM sqlite_master ORDER BY name')])
    finally:f.close()
 def test_valid_marker_cannot_mask_incomplete_required_schema(self):
  self.manage();self.f.s._db.execute('DROP TABLE identity_grants');self.f.s._db.commit();self.assert_policy_denied()
 def test_temp_policy_shadow_is_rejected(self):
  self.manage();self.f.s._db.execute('CREATE TEMP VIEW identity_schema AS SELECT 1 AS version');self.assert_policy_denied()
 def test_fresh_unmanaged_and_well_formed_unmanaged_scope_still_work(self):
  self.assertFalse(installed(self.f.s._db));self.assertFalse(self.f.cold()['residentBindings']['study_language']['managed']);self.assertTrue(self.f.hot()['coverage']['complete'])
  migrate(self.f.s,synthetic=True);self.f.s.trusted_identity=None;self.assertTrue(installed(self.f.s._db));self.assertFalse(self.f.cold()['residentBindings']['study_language']['managed']);self.assertTrue(self.f.hot()['coverage']['complete'])
if __name__=='__main__':unittest.main(verbosity=2)

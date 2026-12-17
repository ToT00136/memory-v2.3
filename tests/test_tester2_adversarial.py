"""Tester round-2 adversarial combination tests (temp/in-memory stores only)."""
import hashlib,json,os,socket,sys,tempfile,threading,unittest,urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from core.memory.GrowthMemory import GrowthMemory,migrate,H
A='a'*64;S='b'*64;CHAT='wechat:private:123';NOW=1761609600000
TEXT='我平时喜欢咖啡。'
def scope(store):return {'accountScope':A,'chatKey':CHAT,'subjectIds':[S],'logicalId':H(A+'\0assistant'),'expectedGeneration':store.stats({'accountScope':A,'chatKey':CHAT})['generation']}

class GrowthRoleMixTests(unittest.TestCase):
 def derive(self,roles,source=TEXT,summary='用户喜欢咖啡'):
  store=MemoryStore(':memory:',now=lambda:NOW);self.addCleanup(store.close);migrate(store,synthetic=True);g=GrowthMemory(store)
  for n,role in enumerate(roles):
   sid=H('mix'+str(n));rec={'subjectId':S,'sourceId':sid,'text':source,'observedAt':NOW-n*86400000*3}
   if role is not None:rec['role']=role
   store.remember({**scope(store),'requestId':'mix-'+str(n),'items':[{'subjectId':S,'subject':'用户','kind':'preference','slot':'diet_preference','content':summary,'claimText':source,'importance':.7,'confidence':.99,'sourceIds':[sid]}],'sourceRecords':[rec]})
  res=g.select({**scope(store),'query':'关于我的偏好，我喜欢什么'})
  heads=[h for h in g._heads(A,CHAT,[S]) if h['family']=='user']
  return res,heads
 def support(self,heads):return sum(json.loads(h['metadata']).get('supportCount',0) for h in heads)
 def promoted(self,heads):return any(h['state'] in {'context_supported','adopted'} for h in heads)
 def test_user_only_counts_and_promotes(self):
  res,h=self.derive(['user','user']);self.assertTrue(res['items']);self.assertTrue(self.promoted(h));self.assertEqual(self.support(h),2)
 def test_assistant_only_never_supports(self):
  res,h=self.derive(['assistant','assistant','assistant']);self.assertEqual(res['items'],[]);self.assertFalse(self.promoted(h));self.assertEqual(self.support(h),0)
 def test_unknown_role_conservative(self):
  for roles in ([None],[None,None],['system'],['tool','bogus']):
   with self.subTest(roles=roles):
    try:res,h=self.derive(roles)
    except ValueError:continue  # rejected at write: conservative;self.assertEqual(res['items'],[]);self.assertFalse(self.promoted(h));self.assertEqual(self.support(h),0)
 def test_mixed_counts_only_user(self):
  _,u=self.derive(['user']);res,h=self.derive(['user','assistant','assistant',None])
  self.assertEqual(self.support(h),1);self.assertEqual([x['state'] for x in h],[x['state'] for x in u]);self.assertEqual([x['score'] for x in h],[x['score'] for x in u])

class QualifierScopeTests(unittest.TestCase):
 derive=GrowthRoleMixTests.derive;promoted=GrowthRoleMixTests.promoted
 def ok(self,src,want):
  res,h=self.derive(['user'],source=src)
  self.assertEqual(bool(res['items']) and self.promoted(h),want,src)
 def test_qualified_clause_not_certain(self):
  for q in ('如果','要是','假如'):
   for s in (f'{q}，我喜欢咖啡。',f'{q}我有钱，我喜欢咖啡。',f'{q}我有钱，天气好，周末，我喜欢咖啡。',f'{q}以前我有钱，我喜欢咖啡。',f'{q}我小时候要是有钱，我喜欢咖啡。'):
    with self.subTest(s=s):self.ok(s,False)
  for q in ('以前','曾经','小时候'):
   for s in (f'{q}，我喜欢咖啡。',f'{q}我住在北京，我喜欢咖啡。',f'{q}，我住在北京，夏天，我喜欢咖啡。',f'{q}如果有空，我喜欢咖啡。'):
    with self.subTest(s=s):self.ok(s,False)
 def test_independent_current_clause_certain(self):
  for q in ('如果我有钱','要是我有钱','假如我有钱','以前','曾经','小时候我住在北京','以前，如果有空，我喜欢茶'):
   for tail in ('，现在我喜欢咖啡。','，我现在喜欢咖啡。','。我喜欢咖啡。'):
    s=q+('，我喜欢茶' if not q.endswith('茶') else '')+tail
    with self.subTest(s=s):self.ok(s,True)
 def test_user_example_location(self):
  res,h=self.derive(['user'],source='小时候我住在北京，现在我住在伦敦',summary='用户住在伦敦')
  self.assertTrue(res['items'] or self.promoted(h))
  res,h=self.derive(['user'],source='小时候我住在北京，现在我住在伦敦',summary='用户住在北京')
  self.assertFalse(self.promoted(h))

class GraphServiceLiveTests(unittest.TestCase):
 def test_live_readonly_loopback(self):
  from services.MemoryGraphService import MemoryGraphApplication,Handler
  from http.server import ThreadingHTTPServer
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);db=Path(tmp.name)/'memory.sqlite3'
  st=MemoryStore(db,now=lambda:NOW)
  for n,role in enumerate(['user','assistant']):
   sid=f'{n+1:064x}';c='I study Rust.' if role=='user' else 'Assistant said hello.'
   st.remember({'accountScope':A,'chatKey':CHAT,'requestId':'g'+str(n),'expectedGeneration':0,'items':[{'subjectId':S,'subject':'T','kind':'fact' if role=='user' else 'event','content':c,'sourceIds':[sid]}],'sourceRecords':[{'subjectId':S,'sourceId':sid,'text':c,'role':role,'observedAt':NOW}]})
  st.close()
  snap=lambda:(sorted(os.listdir(tmp.name)),{f:(os.stat(Path(tmp.name)/f).st_mtime_ns,os.stat(Path(tmp.name)/f).st_size,hashlib.sha256((Path(tmp.name)/f).read_bytes()).hexdigest()) for f in os.listdir(tmp.name)})
  before=snap()
  srv=ThreadingHTTPServer(('127.0.0.1',0),Handler);srv.app=MemoryGraphApplication(db);self.addCleanup(srv.server_close)
  threading.Thread(target=srv.serve_forever,kwargs={'poll_interval':.05},daemon=True).start();self.addCleanup(srv.shutdown)
  host,port=srv.socket.getsockname()[:2];self.assertEqual(host,'127.0.0.1');self.assertEqual(srv.socket.family,socket.AF_INET)
  for _ in range(3):body=json.loads(urllib.request.urlopen(f'http://127.0.0.1:{port}/memory/graph').read())
  blob=json.dumps(body,ensure_ascii=False);self.assertIn('user',blob);self.assertIn('assistant',blob)
  req=urllib.request.Request(f'http://127.0.0.1:{port}/memory/graph',method='POST',data=b'{}')
  with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(req)
  self.assertEqual(e.exception.code,405)
  self.assertEqual(snap(),before)
  # missing DB must not be created
  srv.app=MemoryGraphApplication(Path(tmp.name)/'nope.sqlite3')
  with self.assertRaises(urllib.error.HTTPError):urllib.request.urlopen(f'http://127.0.0.1:{port}/memory/graph')
  self.assertEqual(snap(),before)
 def test_main_binds_loopback(self):
  import services.MemoryGraphService as m,inspect
  self.assertIn("ThreadingHTTPServer(('127.0.0.1'",inspect.getsource(m.main))
if __name__=='__main__':unittest.main()

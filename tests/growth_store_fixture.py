"""One-shot synthetic transport fixture. No listening socket or daemon."""
import sys,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from core.memory.MemoryStore import MemoryStore
from core.memory.GrowthMemory import migrate
from core.memory.GrowthMemory import GrowthMemory
from core.memory.GrowthRuntime import assess_facts
sys.path.insert(0,str(ROOT/'tests'))
from growth_protocol_fixture import verifier,Principal
from core.memory.GrowthMemory import H
from core.memory.IdentityConstitution import IdentityConstitution,migrate as identity_migrate
body=json.loads(sys.stdin.read());root=pathlib.Path(sys.argv[1]).resolve()
if not any(root.is_relative_to(ROOT/'runtime'/folder) for folder in ['test-data','test-temp']):raise ValueError('synthetic fixture root required')
root.mkdir(parents=True,exist_ok=True);db=root/'state/memory/memory.sqlite3'
# This separate synthetic host state selects the principal. HTTP request fields
# cannot select it or grant identity-management capabilities.
host_state=root/'state/synthetic-host-identity.json';host=json.loads(host_state.read_text(encoding='utf-8')) if host_state.exists() else None
principal=Principal(host['logicalId']) if host else None
if principal:principal.revision=host['revision']
store=MemoryStore(db,trusted_identity=principal,trusted_execution=verifier(lambda:__import__('time').time_ns()//1000000))
try:
 action=body.get('action')
 if action=='erase_source_records':
  r=body['request'];store._db.execute('DELETE FROM source_records WHERE account=? AND chat=? AND subject_id=?',(r['accountScope'],r['chatKey'],r['subjectId']));store._db.commit();result={'ok':True}
 elif action=='erase_source_links':
  r=body['request'];store._db.execute('DELETE FROM sources WHERE account=? AND chat=? AND subject_id=? AND memory_id=?',(r['accountScope'],r['chatKey'],r['subjectId'],r['memoryId']));store._db.commit();result={'ok':True}
 elif action=='init':
  result=migrate(store,synthetic=True)
  if body.get('managed'):
   identity_migrate(store,synthetic=True);principal=Principal(H('a'*64+'\0assistant'));store.trusted_identity=principal
   result=IdentityConstitution(store).provision({'accountScope':'a'*64,'chatKey':'wechat:private:123','logicalId':principal.logical,'core':{'personaDigest':H('synthetic-persona'),'identityDigest':H('synthetic-core')}})
   host_state.write_text(json.dumps({'logicalId':principal.logical,'revision':0}),encoding='utf-8')
 elif action.startswith('host_'):
  if principal is None:raise ValueError('managed synthetic host required')
  identity=IdentityConstitution(store);request=body['request']
  if action=='host_register_executor':result=identity.register_executor(request)
  elif action=='host_grant':
   identity.provision({**request,'core':{'personaDigest':H('synthetic-persona'),'identityDigest':H('synthetic-core')}})
   result=identity.grant(request)
  elif action=='host_revoke_grant':result=identity.revoke_grant(request)
  elif action=='host_select':
   identity.instance(request['accountScope'],request['chatKey'],request['logicalId'])
   host_state.write_text(json.dumps({'logicalId':request['logicalId'],'revision':principal.revision+1}),encoding='utf-8');result={'ok':True}
  else:raise ValueError('unsupported host fixture action')
 elif action=='http':
  route=body['route'];request=body['request'];methods={'/recall':store.recall,'/remember':store.remember,'/forget':store.forget,'/working-set':store.working_set,'/evidence':store.evidence}
  growth=GrowthMemory(store)
  methods.update({'/growth/'+name:method for name,method in {'ingest':growth.ingest,'select':growth.select,'revalidate':growth.select,'revoke':growth.revoke,'facts_validate':store.revalidate,'facts_assess':lambda data:assess_facts(store,data)}.items()})
  result=methods[route](request)
  if route=='/recall':result['plan']={'action':'recall','intent':'ordinary','expandEvidence':False,'includeSuperseded':False}
  if route=='/remember' and result.get('memoryIds'):result['facts']=store.revalidate({**request,'memoryIds':result['memoryIds'],'subjectIds':list({x['subjectId'] for x in request['items']}),'expectedGeneration':result['generation']})['items']
 else:raise ValueError('unsupported fixture action')
except Exception as exc:result={'ok':False,'error':str(type(exc).__name__)}
finally:store.close()
sys.stdout.reconfigure(encoding='utf-8');print(json.dumps(result,ensure_ascii=False,separators=(',',':')))

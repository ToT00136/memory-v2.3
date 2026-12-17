"""Execute current native semantics; this is observation, not an ABI oracle."""
from __future__ import annotations
import copy,hashlib,json,sys,tempfile,threading,urllib.request,urllib.error
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT));sys.dont_write_bytecode=True
from core.memory.MemoryStore import MemoryStore
from core.memory.AssociationRecall import expand_associations,MAX_SCAN
from services.MemoryService import MemoryApplication,Handler,ThreadingHTTPServer
A='a'*64;B='b'*64;P='c'*64;Q='d'*64;CHAT='wechat:private:99123401';OTHER='wechat:private:99123402';NOW=1793188800000
BASE=ROOT/'tests/conformance/output';BASE.mkdir(parents=True,exist_ok=True)

def put_body(n,text='星河项目开始准备',**extra):
 sid=hashlib.sha256(str(n).encode()).hexdigest()
 item={'subjectId':P,'subject':'实验成员','kind':'event','slot':'project_event','topicKey':'星河项目','content':text,'claimText':text,'importance':.8,'confidence':.95,'sourceIds':[sid]}
 item.update(extra.pop('item',{}))
 return {'accountScope':A,'chatKey':CHAT,'requestId':f'p0-{n}','expectedGeneration':0,'items':[item],
  'sourceRecords':[{'subjectId':P,'sourceId':sid,'text':text,'observedAt':NOW}],**extra}

def native_probe():
 work=tempfile.TemporaryDirectory(dir=BASE);s=MemoryStore(Path(work.name)/'memory.db',now=lambda:NOW);out={}
 scope={'accountScope':A,'chatKey':CHAT}
 def count(table):return s._db.execute('SELECT count(*) FROM '+table).fetchone()[0]
 try:
  body=put_body(1);r=s.remember(body);mid=r['memoryIds'][0]
  replay=s.remember(body);changed=copy.deepcopy(body);changed['items'][0]['content']='同一请求号提交另一段事实';changed['items'][0]['claimText']=changed['items'][0]['content']
  out['P0-R01']={'first':r,'sameRequestReplay':replay,'sameRequestDifferentPayload':s.remember(changed),'rows':count('memories')}
  duplicate=s.remember(put_body(2));out['P0-R02']={'response':duplicate,'sameId':duplicate['memoryIds']==r['memoryIds'],'rows':count('memories')}
  before=count('memories');batch=put_body(3,'星河项目新一批合法事实');bad=copy.deepcopy(batch['items'][0]);bad['kind']='invalid_kind';batch['items'].append(bad)
  try:s.remember(batch);out['P0-R03']={'unexpectedSuccess':True}
  except Exception as e:out['P0-R03']={'exception':type(e).__name__,'message':str(e),'before':before,'after':count('memories'),'transactionOpen':s._db.in_transaction}
  query={**scope,'query':'星河项目','subjectIds':[P],'limit':12}
  out['P0-R04']={}
  for name,override in [('account',{'accountScope':B}),('chat',{'chatKey':OTHER}),('subject',{'subjectIds':[Q]})]:out['P0-R04'][name]=s.recall({**query,**override})
  out['P0-R05']={'generationAfterWrites':s.stats(scope)['generation'],'recallWithStaleExpected':s.recall({**query,'expectedGeneration':999}),'revalidateWithStaleExpected':s.revalidate({**scope,'subjectIds':[P],'memoryIds':[mid],'expectedGeneration':999})}
  for n in range(10,18):s.remember(put_body(n,f'星河项目第{n}项进度'))
  limited=s.recall({**query,'limit':1});complete=s.recall(query)
  out['P0-R06']={'limited':limited,'eligibleCountAtLimit12':len(complete['items']),'hasBudgetExhausted':'budgetExhausted' in limited}
  statements=[];s._db.set_trace_callback(statements.append);s.recall(query);s._db.set_trace_callback(None)
  out['P0-SQL']={'queries':statements,'prefilterCandidatesSQL':[x for x in statements if 'FROM memories WHERE account=' in x]}
  linked_before=count('memories');assoc=expand_associations(s,{**scope,'subjectIds':[P],'memoryIds':[mid],'expectedGeneration':0,'query':'星河项目'})
  out['P0-R07']={'result':assoc,'factRowsBefore':linked_before,'factRowsAfter':count('memories')}
  for n in range(20,150):s.remember(put_body(n,f'星河项目第{n}项预算候选'))
  budget=expand_associations(s,{**scope,'subjectIds':[P],'memoryIds':[mid],'expectedGeneration':0,'query':'星河项目'})
  out['P0-R08']={'rowsRead':budget['rowsRead'],'scanned':budget['scanned'],'budgetExhausted':budget['budgetExhausted'],'MAX_SCAN':MAX_SCAN}
  legacy=put_body(200,'旧格式记录没有原文摘录');legacy['sourceRecords']=[];lr=s.remember(legacy);lid=lr['memoryIds'][0]
  out['P0-R09']={'write':lr,'revalidated':s.revalidate({**scope,'subjectIds':[P],'memoryIds':[lid],'expectedGeneration':0}),'evidence':s.evidence({**scope,'subjectIds':[P],'memoryIds':[lid],'expectedGeneration':0})}
  f=s.forget({**scope,'memoryId':mid});g=s.stats(scope)['generation'];post=s.recall(query)
  out['P0-R10']={'forget':f,'rowStillExists':s._db.execute('SELECT count(*) FROM memories WHERE id=?',(mid,)).fetchone()[0],'recallContainsDeleted':mid in [x['id'] for x in post['items']],'memoryTombstones':count('tombstones'),'sourceTombstones':count('source_record_tombstones'),'generation':g}
  same=copy.deepcopy(body);same['requestId']='new-request-same-source';same['expectedGeneration']=g
  new=put_body(201);new['expectedGeneration']=g
  out['P0-R11']={'cachedOldRequest':s.remember(body),'sameSourceFreshRequest':s.remember(same),'newSourceSameContent':s.remember(new),'forgetAgain':s.forget({**scope,'memoryId':mid})}
  out['P0-R12']={'nativeExportPresent':hasattr(s,'export') or hasattr(s,'export_data'),'nativeImportPresent':hasattr(s,'import_data'),'nativeCapabilitiesPresent':hasattr(s,'capabilities'),'migrationRoundTrip':'unsupported; not executed'}
  q={**query,'expectedGeneration':s.stats(scope)['generation']};out['P0-R13']={'readReplayByteEqual':json.dumps(s.recall(q),sort_keys=True)==json.dumps(s.recall(q),sort_keys=True),'forgetMissingOnce':s.forget({**scope,'memoryId':'nonexistent-id'}),'forgetMissingTwice':s.forget({**scope,'memoryId':'nonexistent-id'})}
  out['P0-R14']={}
  for name,call in [('invalid_scope',lambda:s.recall({**query,'accountScope':'invalid'})),('invalid_limit',lambda:s.recall({**query,'limit':13})),('missing_expected',lambda:s.remember({k:v for k,v in put_body(202).items() if k!='expectedGeneration'}))]:
   try:out['P0-R14'][name]={'result':call()}
   except Exception as e:out['P0-R14'][name]={'exception':type(e).__name__,'message':str(e)}
  text='星河项目片段测试';body2=put_body(203,text);body2['expectedGeneration']=s.stats(scope)['generation'];body2['sourceRecords'][0].update(text='前缀，'+text+'，后缀',sourceStart=10,originalLength=100)
  r2=s.remember(body2);mid2=r2['memoryIds'][0];g2=r2['generation']
  evidence=s.evidence({**scope,'subjectIds':[P],'memoryIds':[mid2],'expectedGeneration':g2})
  out['P0-R15']={'evidence':evidence,'write':r2}
  body3=copy.deepcopy(body2);body3['requestId']='immutable-source-confirm';body3['sourceRecords'][0]['text']='另一段原文，'+text
  confirm=s.remember(body3)
  record=s._db.execute('SELECT text,source_start,source_length FROM source_records WHERE source_id=?',(body2['items'][0]['sourceIds'][0],)).fetchone()
  out['P0-R16']={'confirmation':confirm,'persistedSource':dict(record)}
 finally:s.close();work.cleanup()
 return out

def http_probe():
 work=tempfile.TemporaryDirectory(dir=BASE);root=Path(work.name);(root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
 (root/'config/wechatagent.json').write_text(json.dumps({'memory':{'enabled':True,'retrieval':{'enabled':True},'embedding':{'backend':'lexical'},'reranker':{'enabled':False},'organization':{'enabled':False}},'wechat':{'whitelist':{'private':[99123401],'groups':[]}}}),encoding='utf-8')
 (root/'state/weflow/active-account.json').write_text(json.dumps({'id':A}),encoding='utf-8')
 app=MemoryApplication(root);server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.app=app;server.daemon_threads=True;t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
 def rpc(route,body):
  req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+route,json.dumps(body).encode(),{'Authorization':'Bearer '+app.token,'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(req,timeout=5) as r:return {'status':r.status,'body':json.load(r)}
  except urllib.error.HTTPError as e:return {'status':e.code,'body':json.loads(e.read())}
 try:
  q={'accountScope':A,'chatKey':CHAT,'subjectIds':[P],'query':'星河项目'}
  return {'P0-H01':rpc('/recall',{**q,'accountScope':B}),'P0-H02':rpc('/recall',{**q,'chatKey':OTHER}),'P0-H03':rpc('/recall',{**q,'subjectIds':[Q]}),'P0-H04':rpc('/export',q),'P0-H05':rpc('/import',q),'P0-H06':rpc('/capabilities',q)}
 finally:server.shutdown();server.server_close();t.join();app.close();work.cleanup()

if __name__=='__main__':
 result={'native':native_probe(),'http':http_probe()};(BASE/'p0-observations.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 for name,r in result['native'].items():print(name,json.dumps(r,ensure_ascii=False)[:1000])
 for name,r in result['http'].items():print(name,json.dumps(r,ensure_ascii=False))

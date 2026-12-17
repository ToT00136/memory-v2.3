"""Configuration-only experiments against an isolated real MemoryService."""
from __future__ import annotations

import argparse,copy,json,subprocess,sys,threading,time,urllib.request,urllib.error,uuid,importlib,itertools,types
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(Path(__file__).parent)]
from core.utf8_io import run_utf8
from services.MemoryService import MemoryApplication,Handler,ThreadingHTTPServer
from memory_cases import build_cases,GROUPS

A='a'*64;B='b'*64;P='c'*64;Q='d'*64
NOW=1793188800000
from core.assets import asset_path
PY=asset_path(ROOT/'runtime/python313/python.exe')

def save(path,value):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 tmp=path.with_name(path.name+'.tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8',newline='\n');tmp.replace(path)

def config_for(overrides):
 cfg=json.loads((ROOT/'platform/config/wechatagent.example.json').read_text(encoding='utf-8-sig'))
 cfg['memory']['enabled']=True
 for group in ['retrieval','reranker','wormhole','emotion','organization']:cfg['memory'][group]['enabled']=True
 cfg['memory']['embedding']['backend']='onnx'
 cfg['wechat']['whitelist']={'private':list(range(99180000,99180200)),'groups':[]}
 for dotted,value in overrides.items():
  obj=cfg['memory'];parts=dotted.split('.')
  for part in parts[:-1]:obj=obj[part]
  obj[parts[-1]]=value
 return cfg

class Apparatus:
 def __init__(self,folder,cfg):
  self.root=Path(folder);self.cfg=cfg;self.now=NOW;self.serial=0;self.http=[]
  # Fixed fixture IDs in this isolated process, independent of maintenance UUIDs.
  store_module=importlib.import_module('core.memory.MemoryStore')
  ids=itertools.count(1)
  store_module.uuid=types.SimpleNamespace(uuid4=lambda:uuid.UUID(int=next(ids),version=4))
  save(self.root/'config/wechatagent.json',cfg);save(self.root/'state/weflow/active-account.json',{'id':A})
  self.app=MemoryApplication(self.root);self.app.store.now=lambda:self.now
  self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.app=self.app;self.server.daemon_threads=True
  self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
  cfg['memory']['port']=self.server.server_port;save(self.root/'config/wechatagent.json',cfg)
 def rpc(self,route,chat,data=None,account=A):
  body={'accountScope':account,'chatKey':chat,**(data or {})}
  request=urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}'+route,json.dumps(body).encode(),{'Authorization':'Bearer '+self.app.token,'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(request,timeout=30) as r:status,value=r.status,json.load(r)
  except urllib.error.HTTPError as e:status,value=e.code,json.loads(e.read())
  self.http.append({'route':route,'request':body,'status':status,'response':value})
  return status,value
 def put(self,chat,row,ids,account=A):
  self.serial+=1;self.now=NOW+self.serial*1000
  source=f'{self.serial:064x}';subject=Q if row.get('subject')=='q' else P
  item={k:row[k] for k in ['content','kind','slot','topicKey','importance','emotion'] if k in row}
  item.update(subjectId=subject,subject='实验成员',confidence=.95,importance=row.get('importance',.8),sourceIds=[source],claimText=row.get('source',row['content']))
  if 'emotion' in item:item['emotion']={**item['emotion'],'sourceId':source}
  if row.get('supersedesKey'):item['supersedes']=ids[row['supersedesKey']]
  status,stats=self.rpc('/stats',chat,account=account)
  status,result=self.rpc('/remember',chat,{'requestId':f'experiment-{self.serial}','expectedGeneration':stats['generation'],'items':[item],
   'sourceRecords':[{'subjectId':subject,'sourceId':source,'text':row.get('source',row['content']),'observedAt':self.now,'anchorDate':'2026-10-28'}]},account)
  if status!=200 or not result.get('memoryIds'):raise RuntimeError(f'fixture write failed: {status} {result}')
  return result['memoryIds'][0]
 def close(self):
  self.app.pipeline.drain(30);self.server.shutdown();self.server.server_close();self.thread.join();self.app.close()

def node_read(app,cases,outdir):
 payload={'root':str(app.root),'config':app.cfg,'account':A,'subject':P,'now':app.now,'cases':cases,'output':str(outdir/'contexts.json')}
 save(outdir/'node-input.json',payload)
 r=run_utf8(['node',str(Path(__file__).with_name('service_context.mjs')),str(outdir/'node-input.json')],capture_output=True,text=True,encoding='utf-8')
 (outdir/'node.stdout.log').write_text(r.stdout,encoding='utf-8');(outdir/'node.stderr.log').write_text(r.stderr,encoding='utf-8')
 if r.returncode:raise RuntimeError('node apparatus failed: '+r.stderr)
 return json.loads((outdir/'contexts.json').read_text(encoding='utf-8'))

def measure(label,overrides,outdir):
 outdir=Path(outdir);outdir.mkdir(parents=True,exist_ok=False);cfg=config_for(overrides)
 save(outdir/'validation-input.json',{'validateOnly':True,'config':cfg})
 valid=run_utf8(['node',str(Path(__file__).with_name('service_context.mjs')),str(outdir/'validation-input.json')],capture_output=True,text=True,encoding='utf-8')
 if valid.returncode:
  result={'label':label,'valid':False,'reason':'configuration_rejected','error':valid.stderr,'overrides':overrides};save(outdir/'results.json',result);return result
 app=Apparatus(outdir/'workspace',cfg);started=time.perf_counter();cases=build_cases();prepared=[];maps={}
 try:
  for i,case in enumerate(cases):
   chat=f'wechat:private:{99180000+i}';ids={}
   for row in case['records']:
    account=B if row.get('scope')=='other_account' else A
    target=f'wechat:private:{99180100+i}' if row.get('scope')=='other_chat' else chat
    if account!=A:save(app.root/'state/weflow/active-account.json',{'id':account})
    ids[row['key']]=app.put(target,row,ids,account)
    if account!=A:
     if not app.app.pipeline.drain(30):raise RuntimeError('foreign-account maintenance did not drain')
     save(app.root/'state/weflow/active-account.json',{'id':A})
   _,stats=app.rpc('/stats',chat);request=copy.deepcopy(case['request'])
   if 'referenceKeys' in request:
    request['referenceIds']=[ids[k] for k in request.pop('referenceKeys')];request['referenceGeneration']=stats['generation']
   prepared.append({'id':case['id'],'chat':chat,'query':case['query'],'request':request});maps[case['id']]=ids
  if not app.app.pipeline.drain(30):raise RuntimeError('initial maintenance did not drain')
  backend={'embedding':app.app.embedding_status,'reranker':app.app.pipeline.reranker_status}
  if cfg['memory']['embedding']['backend']=='onnx' and backend['embedding']['backend']!='onnx-cpu':raise RuntimeError('required dense model unavailable')
  if cfg['memory']['reranker']['enabled'] and backend['reranker']['backend']!='onnx-cpu-cross-encoder':raise RuntimeError('required reranker unavailable')
  contexts=node_read(app,prepared,outdir);rows=[]
  for case,actual in zip(cases,contexts):
   assert case['id']==actual['id'];ids=maps[case['id']];expected=case['expect'];response=actual.get('response') or {};injected=set(actual.get('injectedIds',[]));checks={}
   checks['real_http_response']=actual.get('status')==200
   for key in expected['presentKeys']:checks['present:'+key]=ids[key] in injected
   for key in expected['absentKeys']:checks['absent:'+key]=ids[key] not in injected and ids[key] not in {x['id'] for x in response.get('items',[])}
   if expected['abstain'] is not None:checks['abstain']=response.get('abstain') is expected['abstain']
   for key in expected['evidenceKeys']:checks['evidence:'+key]=any(x.get('memoryId')==ids[key] or ids[key] in x.get('memoryIds',[]) for x in response.get('evidence',[]))
   for key in expected['emotionKeys']:checks['emotion:'+key]=any(x.get('memoryId')==ids[key] and x.get('emotions') for x in response.get('emotionHistory',[]))
   for key in expected['associationKeys']:checks['association:'+key]=any(x.get('memoryId')==ids[key] for x in response.get('associationLinks',[]))
   checks['budget']=isinstance(actual.get('contextChars'),int) and actual['contextChars']<=cfg['memory']['maxContextChars']
   rows.append({'id':case['id'],'group':case['group'],'passed':all(checks.values()),'checks':checks,'contextChars':actual.get('contextChars'),'primaryCounts':actual.get('primaryCounts',{}),'sources':actual.get('sources',[]),'elapsedMs':actual['elapsedMs'],'retrieval':response.get('retrieval'),'apiPrimaryCounts':response.get('diagnostics',{}).get('primaryCounts',{})})
  result={'label':label,'valid':True,'overrides':overrides,'cases':rows,'backend':backend,'elapsedSeconds':time.perf_counter()-started}
  save(outdir/'results.json',result);return result
 finally:
  app.close();save(outdir/'http.json',app.http)

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--label',required=True);p.add_argument('--overrides',default='{}');p.add_argument('--output',required=True);args=p.parse_args()
 try:
  result=measure(args.label,json.loads(args.overrides),args.output)
  print(json.dumps({'label':args.label,'valid':result['valid'],'passed':sum(x['passed'] for x in result.get('cases',[])),'total':len(result.get('cases',[])),'reason':result.get('reason')},ensure_ascii=False))
 except Exception as e:
  save(Path(args.output)/'error.json',{'error':repr(e)});raise

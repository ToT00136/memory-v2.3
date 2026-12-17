from __future__ import annotations
import copy,json,sys,tempfile,threading,urllib.request,urllib.error
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT));sys.dont_write_bytecode=True
from adapter import Adapter,ABIError,unsupported
from core.memory.MemoryStore import MemoryStore
from core.memory.AssociationRecall import expand_associations
NOW=1793188800000

def normalize(request):
 """Map the ABI fixture's nested excerpt fields to the native wire spelling."""
 body=copy.deepcopy(request);records=body.pop('sourceRecords',[])
 for item in body.get('items',[]):
  item.pop('key',None);records.extend(item.pop('sourceRecords',[]))
 for source in records:
  if 'sourceLength' in source:source['originalLength']=source.pop('sourceLength')
 if records:body['sourceRecords']=records
 return body

def decorated(result):
 code='stale_generation' if result.get('stale') else 'budget_exhausted' if result.get('budgetExhausted') else None
 return {**result,'_abi':{'code':code}}

class ReferenceAdapter(Adapter):
 def __init__(self):
  parent=ROOT/'tests/conformance/output/workspaces';parent.mkdir(parents=True,exist_ok=True)
  self.temp=tempfile.TemporaryDirectory(dir=parent);self.store=MemoryStore(Path(self.temp.name)/'memory.db',now=lambda:NOW);self.trace=[]
 def call(self,fn,request):
  self.trace.append({'operation':getattr(fn,'__name__','native_call'),'request':copy.deepcopy(request)})
  try:return decorated(fn(normalize(request)))
  except ValueError as e:raise ABIError('invalid_request',str(e),{'type':'ValueError','message':str(e)}) from e
 def remember(self,request):return self.call(self.store.remember,request)
 def recall(self,request):
  if request.get('association'):
   body=normalize(request);body.pop('association',None);limit=body.pop('limit',2)
   return self.call(lambda b:expand_associations(self.store,b,limit=limit),body)
  return self.call(self.store.recall,request)
 def revalidate(self,request):return self.call(self.store.revalidate,request)
 def forget(self,request):return self.call(self.store.forget,request)
 def export_data(self,request):
  self.trace.append({'operation':'export','request':copy.deepcopy(request)});return unsupported('native export')
 def import_data(self,request):
  self.trace.append({'operation':'import','request':copy.deepcopy(request)});return unsupported('native import')
 def capabilities(self):
  return {'adapter':'native-memory-store','backend':'lexical','operations':{'remember':True,'recall':True,'revalidate':True,'forget':True,'export':False,'import':False,'capabilities':True},
   'invariants':{'I1':True,'I2':False,'I3':False,'I4':True,'I5':False,'I6':False},'level':0,
   'extensions':['observe: evidence/sql_recall/snapshot','recall: association'],
   'nativeCapabilitiesEndpoint':False,'limitations':['legacy source-less writes','remember does not increment generation','ordinary recall ignores expectedGeneration','no native migration','generic recall clipping has no budget flag']}
 def observe(self,request):
  action=request.get('action','snapshot');body=request.get('body',request)
  if action=='evidence':return self.call(self.store.evidence,body)
  if action=='sql_recall':
   sql=[];self.store._db.set_trace_callback(sql.append)
   try:r=self.recall(body)
   finally:self.store._db.set_trace_callback(None)
   return {'sql':sql,'result':r}
  if action!='snapshot':return unsupported('observe:'+str(action))
  with self.store._lock:
   facts=[]
   for row in self.store._db.execute('SELECT * FROM memories').fetchall():
    facts.append({**dict(row),**self.store._memory_metadata(row,row['account'],row['chat'])})
   data={'facts':facts}
   for key,table in [('sourceRecords','source_records'),('sources','sources'),('tombstones','tombstones'),('sourceTombstones','source_record_tombstones')]:
    data[key]=[dict(row) for row in self.store._db.execute('SELECT * FROM '+table)]
   data['generation']=self.store.stats(body)['generation']
   return data
 def close(self):self.store.close();self.temp.cleanup()

class MemoryServiceAdapter(Adapter):
 """Optional real HTTP bridge; unsupported native operations remain unsupported."""
 def __init__(self,base_url=None,token=None):
  self.app=None;self.server=None;self.thread=None;self.temp=None
  if base_url is None:
   from services.MemoryService import MemoryApplication,ThreadingHTTPServer,Handler
   parent=ROOT/'tests/conformance/output/workspaces';parent.mkdir(parents=True,exist_ok=True);self.temp=tempfile.TemporaryDirectory(dir=parent);root=Path(self.temp.name)
   (root/'config').mkdir();(root/'state/weflow').mkdir(parents=True)
   (root/'config/wechatagent.json').write_text(json.dumps({'memory':{'enabled':True,'embedding':{'backend':'lexical'},'reranker':{'enabled':False},'organization':{'enabled':False},'retrieval':{'enabled':True}},'wechat':{'whitelist':{'private':[99123401,99123402],'groups':[]}}}),encoding='utf-8')
   (root/'state/weflow/active-account.json').write_text(json.dumps({'id':'a'*64}),encoding='utf-8')
   self.app=MemoryApplication(root);self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.app=self.app;self.server.daemon_threads=True
   self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();base_url=f'http://127.0.0.1:{self.server.server_port}';token=self.app.token
  self.base=base_url;self.token=token
 def rpc(self,route,request):
  req=urllib.request.Request(self.base+route,json.dumps(normalize(request)).encode(),{'Authorization':'Bearer '+str(self.token),'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(req,timeout=5) as r:return decorated(json.load(r))
  except urllib.error.HTTPError as e:
   native=json.loads(e.read());code={400:'invalid_request',403:'scope_denied',404:'not_found'}.get(e.code,'internal');raise ABIError(code,native.get('error','HTTP error'),native) from e
 def remember(self,r):return self.rpc('/remember',r)
 def recall(self,r):return self.rpc('/recall',r)
 def revalidate(self,r):return unsupported('HTTP revalidate endpoint')
 def forget(self,r):return self.rpc('/forget',r)
 def export_data(self,r):return unsupported('HTTP export')
 def import_data(self,r):return unsupported('HTTP import')
 def capabilities(self):return {'operations':{'remember':True,'recall':True,'revalidate':False,'forget':True,'export':False,'import':False,'capabilities':True},'level':0,'invariants':{k:False for k in ['I1','I2','I3','I4','I5','I6']},'note':'No backend SQL inspection or complete strict-invariant certification over this HTTP surface.'}
 def observe(self,r):return unsupported('backend inspection over HTTP')
 def close(self):
  if self.server:self.server.shutdown();self.server.server_close();self.thread.join()
  if self.app:self.app.close()
  if self.temp:self.temp.cleanup()

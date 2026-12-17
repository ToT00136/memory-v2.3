"""Documented-format mapping only. No Mem0 installation or retrieval emulator."""
from __future__ import annotations
import argparse,copy,json,re,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent;sys.path.insert(0,str(HERE.parent));sys.dont_write_bytecode=True
from adapter import Adapter,ABIError,unsupported

def map_export(payload,bindings):
 records=payload.get('results') if isinstance(payload,dict) else payload
 if not isinstance(records,list):raise ABIError('unsupported','Custom structured exports have no universal memory-row schema')
 candidates=[]
 for row in records:
  if not isinstance(row,dict) or not isinstance(row.get('id'),str) or not isinstance(row.get('memory'),str):raise ABIError('unsupported','This mapping requires get_all memory rows with id and memory')
  scope=bindings.get(row['id'])
  if scope is None:raise ABIError('unsupported','Explicit account/chat/subject binding missing for '+row['id'])
  if not (re.fullmatch(r'[a-f0-9]{64}',scope.get('accountScope','')) and re.fullmatch(r'wechat:(?:private|group):[1-9][0-9]*',scope.get('chatKey','')) and re.fullmatch(r'[a-f0-9]{64}',scope.get('subjectId',''))):raise ABIError('invalid_request','Invalid explicit scope binding')
  candidates.append({'id':row['id'],'objectType':'MemoryCandidate','scope':copy.deepcopy(scope),'content':row['memory'],
   'authority':'unverified_external_export','sourceRecords':[],'generation':None,'tombstones':None,
   'external':copy.deepcopy(row)})
 return {'format':'memory-abi-v0.1-candidates','memories':candidates,'mappingCoverage':{'mapped':1,'unmapped':3,
  'I1':'scope fields mapped by explicit binding; runtime fence untested','I2':'unsupported: source excerpts absent','I3':'unsupported: revision/fence absent','I5':'unsupported: tombstones and resurrection behavior absent'},
  'provenance':'documented get_all-like format; not a live Mem0 execution'}

class Mem0ImportAdapter(Adapter):
 def __init__(self,path=None,bindings=None):
  self.path=Path(path) if path else HERE.parent/'fixtures/mem0-get-all.json';self.bindings=bindings or {};self.raw=None;self.bundle=None
 def remember(self,r):return unsupported('Mem0 remember (format adapter only)')
 def recall(self,r):return unsupported('Mem0 retrieval (not emulated)')
 def revalidate(self,r):return unsupported('Mem0 generation-fenced revalidation')
 def forget(self,r):return unsupported('Mem0 deletion (not emulated)')
 def import_data(self,r):
  payload=copy.deepcopy(r.get('payload')) if 'payload' in r else json.loads(self.path.read_text(encoding='utf-8-sig'))
  bundle=map_export(payload,r.get('bindings',self.bindings));self.raw=payload;self.bundle=bundle;return copy.deepcopy(bundle)
 def export_data(self,r):
  if self.raw is None:raise ABIError('not_found','No imported mapping in this adapter instance')
  return {'format':'mem0-get-all-like','payload':copy.deepcopy(self.raw),'nativeOperation':False}
 def capabilities(self):
  return {'operations':{'remember':False,'recall':False,'revalidate':False,'forget':False,'export':True,'import':True,'capabilities':True},'invariants':{x:False for x in ['I1','I2','I3','I4','I5','I6']},'level':0,'formatOnly':True,'mappingOnly':True,'runtimeConformanceClaim':False}

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--out',required=True);args=p.parse_args()
 fixture=json.loads((HERE.parent/'fixtures/mem0-get-all.json').read_text(encoding='utf-8'))
 bindings={row['id']:{'accountScope':'a'*64,'chatKey':'wechat:private:99123401','subjectId':'c'*64} for row in fixture['results']}
 adapter=Mem0ImportAdapter(bindings=bindings);bundle=adapter.import_data({});roundtrip=adapter.export_data({})['payload']
 assert roundtrip==fixture
 report={'adapter':'Mem0ImportAdapter','liveSystemExecuted':False,'fixtureOrigin':'synthetic example of documented get_all-like fields',
  'mappedInvariantFieldSets':1,'unmappedInvariantFieldSets':3,'coverage':bundle['mappingCoverage'],'logicalJsonRoundTripPreserved':True,
  'capabilities':adapter.capabilities(),'bundle':bundle,
  'sources':['https://github.com/mem0ai/mem0/blob/main/docs/cookbooks/essentials/exporting-memories.mdx','https://github.com/mem0ai/mem0/blob/main/skills/mem0/client/node.md'],
  'sourceVersion':'main checked 2026-10-28; not commit-pinned'}
 out=Path(args.out);out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps({k:report[k] for k in ['adapter','liveSystemExecuted','mappedInvariantFieldSets','unmappedInvariantFieldSets','logicalJsonRoundTripPreserved']},ensure_ascii=False))

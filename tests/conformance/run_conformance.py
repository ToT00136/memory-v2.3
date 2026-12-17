from __future__ import annotations
import argparse,importlib,json,sys,time,traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[1];sys.path.insert(0,str(ROOT));sys.path.insert(0,str(HERE))
from report import make_report,write_report
from test_conformance import PROBES,LEVELS,execute
from adapter import ABIError

def main():
 p=argparse.ArgumentParser();p.add_argument('--adapter',required=True);p.add_argument('--level',type=int,choices=(1,2,3),required=True);p.add_argument('--out',required=True);p.add_argument('--options',default='{}');a=p.parse_args()
 mod,name=a.adapter.split(':',1);cls=getattr(importlib.import_module(mod),name);options=json.loads(a.options)
 results=[];start=time.perf_counter()
 for probe in PROBES:
  inv=probe['invariant']
  if inv not in LEVELS[a.level]:
   results.append({'testId':probe['id'],'invariant':inv,'severity':probe['severity'],'status':'NOT_REQUESTED','evidence':None});continue
  adapter=None;record={'testId':probe['id'],'invariant':inv,'severity':probe['severity'],'input':probe['input_description'],'expected':probe['expected']}
  try:
   adapter=cls(**options);result=execute(probe,adapter)
   if isinstance(result,dict) and '__status' in result:
    record['status']=result['__status'];record['evidence']=result.get('evidence',result);record['actual']=result.get('evidence',result)
   else:record['evidence']=result;record['actual']=result;record['status']='PASS'
  except AssertionError as e:
   record.update(status='FAIL',failure=str(e),actual=getattr(e,'actual',None),input=getattr(e,'input',record['input']),expected=getattr(e,'expected',record['expected']))
  except ABIError as e:
   record.update(status='UNSUPPORTED' if e.code=='unsupported' else 'FAIL',failure=f'{type(e).__name__}: {e}',actual={'code':e.code,'native':e.native})
  except Exception as e:record.update(status='ERROR',failure=f'{type(e).__name__}: {e}',actual=traceback.format_exc(limit=3))
  finally:
   if adapter is not None:
    if record.get('status') in ('FAIL','ERROR') and getattr(adapter,'trace',None):record['input']={'adapter':a.adapter,'clock':1793188800000,'operations':adapter.trace}
    try:adapter.close()
    except Exception:pass
  results.append(record)
  print(record['testId'],record['status'])
  if record['status'] not in ('PASS','NOT_REQUESTED'):
   print(f"minimal reproduction: input={record.get('input')} expected={record.get('expected')} actual={record.get('actual')} failure={record.get('failure')}")
 duration=time.perf_counter()-start;result=make_report(a.adapter,a.level,results,duration);write_report(result,a.out)
 print(json.dumps({'adapter':a.adapter,'requestedLevel':a.level,'level':result['level'],'invariants':{k:v['status'] for k,v in result['invariants'].items()},'normative':result['normative'],'failureCount':len(result['failures']),'unsupportedCount':len(result['unsupported']),'duration':duration,'report':str(Path(a.out).resolve())},ensure_ascii=False,indent=2))
 return 0 if result['level']>=a.level else 1
if __name__=='__main__':raise SystemExit(main())

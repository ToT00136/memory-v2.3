"""Test automatic organization only; simulated clock means MemoryStore.now."""
from __future__ import annotations
import argparse,json,sys,time,importlib,types
from unittest.mock import patch
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parents[1])]
from service_experiment import A,P,NOW,Apparatus,config_for,save,node_read

DAY=86400000

def run(enabled:int,days:int,outdir:str):
 out=Path(outdir);out.mkdir(parents=True,exist_ok=False)
 cfg=config_for({'organization.enabled':bool(enabled)})
 app=Apparatus(out/'workspace',cfg)
 real_monotonic=time.monotonic
 pipeline_module=importlib.import_module('core.memory.MemoryPipeline')
 facade=types.SimpleNamespace(monotonic=lambda:real_monotonic()+(app.now-NOW)/1000,sleep=time.sleep,time=time.time)
 clock_patch=patch.object(pipeline_module,'time',facade);clock_patch.start()
 service_module=importlib.import_module('services.MemoryService')
 service_clock=patch.object(service_module,'time',types.SimpleNamespace(time=lambda:app.now/1000,monotonic=real_monotonic,sleep=time.sleep));service_clock.start()
 results=[];contexts=[]
 try:
  chat='wechat:private:99180150';subject=P
  specs=[('low','fact','organization低重要度实验事实',.4),
         ('high','fact','organization高重要度实验事实',.9),
         ('commitment','commitment','organization履行会议承诺实验事实',.4)]
  for age in (0,30,90):
   app.now=NOW+age*DAY
   if age==0:
    _,stats=app.rpc('/stats',chat);items=[];sources=[]
    for n,(key,kind,content,importance) in enumerate(specs,1):
     sid=f'{n:064x}'
     items.append({'subjectId':P,'subject':'实验成员','kind':kind,'slot':key,
      'content':content,'claimText':content,'importance':importance,'confidence':.95,
      'sourceIds':[sid],'observedAt':NOW})
     sources.append({'subjectId':P,'sourceId':sid,'text':content,'observedAt':NOW,'anchorDate':'2026-10-28'})
    st,written=app.rpc('/remember',chat,{'requestId':'org-initial','expectedGeneration':stats['generation'],'items':items,'sourceRecords':sources})
    if st!=200 or len(written.get('memoryIds',[]))!=3:raise RuntimeError(f'fixture insert failed: {st} {written}')
    ids=dict(zip((x[0] for x in specs),written['memoryIds']))
   else:
    _,stats=app.rpc('/stats',chat);sid=f'{100+age:064x}';content=f'维护时钟推进至第{age}天'
    st,written=app.rpc('/remember',chat,{'requestId':f'org-trigger-{age}','expectedGeneration':stats['generation'],
     'items':[{'subjectId':P,'subject':'实验成员','kind':'commitment','slot':'clock_marker','content':content,
       'claimText':content,'importance':1,'confidence':1,'sourceIds':[sid],'observedAt':app.now}],
     'sourceRecords':[{'subjectId':P,'sourceId':sid,'text':content,'observedAt':app.now}]})
    if st!=200:raise RuntimeError(f'background trigger failed: {st} {written}')
   if not app.app.pipeline.drain(30):raise RuntimeError('organization worker did not drain')
   # Observe DB archive flags in test, then exercise ordinary/current and explicit
   # history recall separately. The history path may deliberately include archives.
   archived={}
   with app.app.store_lease() as store:
    for key,mid in ids.items():
     row=store._db.execute('SELECT active FROM memories WHERE id=?',(mid,)).fetchone()
     arch=store._db.execute('SELECT 1 FROM memory_archives WHERE memory_id=?',(mid,)).fetchone()
     archived[key]={'active':bool(row['active']) if row else None,'archived':arch is not None}
   cases=[]
   for key,mid in ids.items():
    query={'id':f'{age}-{key}-current','chat':chat,'query':f'{next(x[2] for x in specs if x[0]==key)}怎么样？','request':{'subjectIds':[subject]}}
    cases.append(query)
    history={'id':f'{age}-{key}-history','chat':chat,'query':f'我以前提到的{next(x[2] for x in specs if x[0]==key)}原来是什么？','request':{'subjectIds':[subject]}}
    cases.append(history)
    query['expectedMemoryId']=mid;history['expectedMemoryId']=mid
   # No generative LLM calls; local ONNX retrieval and rendering remain enabled.
   point=out/f'day-{age}';point.mkdir();contexts.extend(node_read(app,cases,point))
   for case,ctx in zip(cases,contexts[-len(cases):]):
    expected=case['expectedMemoryId'];key=case['id'].split('-')[1]
    returned={x['id'] for x in ctx.get('response',{}).get('items',[])}
    injected=set(ctx.get('injectedIds',[]))
    results.append({'id':case['id'],'ageDays':age,'enabled':bool(enabled),'item':key,
      'historyQuery':case['id'].endswith('-history'),'archival':archived[key],
      'returned':expected in returned,'injected':expected in injected,
      'contextChars':ctx.get('contextChars'),'primaryCounts':ctx.get('primaryCounts',{}),
      'status':ctx.get('status'),'elapsedMs':ctx.get('elapsedMs')})
  payload={'experiment':'organization_background_time_series','enabled':bool(enabled),
    'simulatedClock':'MemoryStore.now, service timestamp validation and pipeline scheduling advance together; Node wall clock unchanged',
    'archiveAfterDays':cfg['memory']['organization']['archiveAfterDays'],
    'archiveMaxImportance':cfg['memory']['organization']['archiveMaxImportance'],
    'maxItems':cfg['memory']['organization']['maxItems'],'results':results,'contexts':contexts}
  save(out/'series.json',payload);save(out/'http.json',app.http)
  return {'enabled':bool(enabled),'points':len(results),'directory':str(out)}
 finally:
  app.close();service_clock.stop();clock_patch.stop()

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--enabled',type=int,choices=(0,1),required=True);p.add_argument('--days',default='0,30,90');p.add_argument('--out',required=True)
 args=p.parse_args()
 if tuple(int(x) for x in args.days.split(','))!=(0,30,90):raise SystemExit('days must remain the preregistered 0,30,90')
 print(json.dumps(run(args.enabled,30,args.out),ensure_ascii=False))

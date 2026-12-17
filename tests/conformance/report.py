"""Machine-readable conformance result, preserving observed gaps."""
from __future__ import annotations
import json
from pathlib import Path

KEYS=('I1','I2','I3','I4','I5','I6')
PROFILES={1:('I1','I3'),2:('I1','I2','I3','I5'),3:KEYS}

def make_report(adapter,requested,results,duration):
    invariants={}
    for key in KEYS:
        rows=[x for x in results if x['invariant']==key and x['status']!='NOT_REQUESTED']
        if not rows: status='NOT_REQUESTED'
        elif all(x['status']=='PASS' for x in rows): status='PASS'
        elif any(x['status']=='FAIL' for x in rows): status='GAP'
        elif any(x['status']=='UNSUPPORTED' for x in rows): status='UNSUPPORTED'
        else: status='GAP'
        invariants[key]={'status':status,'evidence':[{'testId':x['testId'],'status':x['status'],'actual':x.get('actual')} for x in rows]}
    level=0
    for n,keys in PROFILES.items():
        if all(invariants[k]['status']=='PASS' for k in keys):level=n
        else:break
    failures=[{k:x.get(k) for k in ('testId','invariant','status','failure','input','expected','actual')} for x in results if x['status'] in ('FAIL','ERROR')]
    unsupported=[{k:x.get(k) for k in ('testId','invariant','status','failure','input','expected','actual')} for x in results if x['status']=='UNSUPPORTED']
    return {'adapter':adapter,'requestedLevel':requested,'level':level,'invariants':invariants,'failures':failures,'unsupported':unsupported,'duration':duration,
     'normative':{'passed':sum(x['severity']=='MUST' and x['status']=='PASS' for x in results),'total':sum(x['severity']=='MUST' for x in results)},
     'testResults':results}

def write_report(data,path):
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+'.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(p)

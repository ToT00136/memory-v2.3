"""Run each measured configuration in a separate interpreter and workspace."""

import argparse,json,subprocess,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
from core.utf8_io import run_utf8
ARMS={'A1':{'embedding.backend':'lexical'},'A2':{'reranker.enabled':False},
 'A3':{'wormhole.enabled':False},'A4':{'emotion.enabled':False},'A5':{'organization.enabled':False},
 'A6':{'embedding.backend':'lexical','reranker.enabled':False,'wormhole.enabled':False,'emotion.enabled':False,'organization.enabled':False}}
SCANS={'retrieval.candidateLimit':[4,8,12],'retrieval.contextLimit':[2,5,8],
 'retrieval.evidenceLimit':[0,2,4],'retrieval.minRerankScore':[0,.05,.15],
 'wormhole.limit':[0,1,2],'maxContextChars':[900,1800,3600]}
p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--stage',choices=['arms','scans','organization'],required=True);a=p.parse_args();out=Path(a.root)
jobs=list(ARMS.items())+[('A0_repeat',{})] if a.stage=='arms' else [(f'B-{k.replace(".","-")}-{v}',{k:v}) for k,values in SCANS.items() for v in values]
if a.stage=='organization':jobs=[('C-off',False),('C-on',True)]
for name,override in jobs:
 if a.stage=='organization':cmd=[sys.executable,str(HERE/'organization_series.py'),'--enabled',str(int(override)),'--out',str(out/name)]
 else:cmd=[sys.executable,str(HERE/'service_experiment.py'),'--label',name,'--overrides',json.dumps(override),'--output',str(out/name)]
 r=run_utf8(cmd,cwd=ROOT,capture_output=True,text=True,encoding='utf-8')
 (out/(name+'.stdout.log')).write_text(r.stdout,encoding='utf-8');(out/(name+'.stderr.log')).write_text(r.stderr,encoding='utf-8')
 print(name,'exit',r.returncode,r.stdout.strip(),flush=True)
 if r.returncode:
  print(r.stderr,flush=True);raise SystemExit(r.returncode)

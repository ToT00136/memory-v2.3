"""Summarize only experiment artifacts that exist; never impute missing runs."""
from __future__ import annotations
import argparse, csv, html, json, math
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from memory_statistics import analyze

ARMS=('A0','A1','A2','A3','A4','A5','A6')
GROUPS=('explicit_profile','semantic_recall','unknown_abstention','account_isolation','chat_isolation','member_isolation','correction','temporal_filter','association','emotion_history','source_evidence','context_budget','ordinary_chat_skip')
SCANS={'retrieval-candidateLimit':'retrieval.candidateLimit','retrieval-contextLimit':'retrieval.contextLimit','retrieval-evidenceLimit':'retrieval.evidenceLimit','retrieval-minRerankScore':'retrieval.minRerankScore','wormhole-limit':'wormhole.limit','maxContextChars':'maxContextChars'}
OBS='该模块无独立开关，本表为观测性归因，不是因果贡献。'

def read(p):
    try:return json.loads(p.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:return None
def cases(d): return d.get('cases') if d and d.get('valid') is True and isinstance(d.get('cases'),list) else None
def write_csv(path,fields,rows):
    with path.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)
def svg(path,title,points):
    if not points:return
    W,H,L,T,PW,PH=640,390,65,45,530,280
    xs=[p['meanChars'] for p in points];ys=[p['passRate']*100 for p in points]
    x0,x1=min(xs),max(xs);y0,y1=min(ys),max(ys)
    if x0==x1:x0-=1;x1+=1
    if y0==y1:y0=max(0,y0-1);y1=min(100,y1+1)
    X=lambda x:L+(x-x0)/(x1-x0)*PW;Y=lambda y:T+PH-(y-y0)/(y1-y0)*PH
    z=['<svg xmlns="http://www.w3.org/2000/svg" width="640" height="390"><rect width="100%" height="100%" fill="white"/>',f'<text x="65" y="24">{html.escape(title)} (observational)</text>','<path d="M65,45 V325 H595" fill="none" stroke="#222"/>','<text x="330" y="370" text-anchor="middle">mean contextChars</text>','<text transform="translate(16 190) rotate(-90)" text-anchor="middle">pass rate (%)</text>']
    for i in range(5):
        xv=x0+(x1-x0)*i/4;yv=y0+(y1-y0)*i/4
        z += [f'<path d="M{X(xv):.1f},45 V325 M65,{Y(yv):.1f} H595" stroke="#ddd"/>',f'<text x="{X(xv):.1f}" y="343" text-anchor="middle" font-size="10">{xv:.0f}</text>',f'<text x="58" y="{Y(yv)+3:.1f}" text-anchor="end" font-size="10">{yv:.1f}</text>']
    pts=sorted(zip(xs,ys));z.append('<polyline fill="none" stroke="#1769aa" points="'+' '.join(f'{X(x):.1f},{Y(y):.1f}' for x,y in pts)+'"/>')
    for i,p in enumerate(points):
        x,y=X(p['meanChars']),Y(p['passRate']*100);label=str(p.get('value'))
        z.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4"><title>{html.escape(label)}: {p["meanChars"]:.1f} chars, {p["passRate"]*100:.2f}%</title></circle>')
        z.append(f'<text x="{x+5:.1f}" y="{y-6+(i%2)*12:.1f}" font-size="10">{html.escape(label)}</text>')
    z.append('</svg>');path.write_text('\n'.join(z)+'\n',encoding='utf-8')
def main(root):
    if (root/'INVALID.json').exists():raise ValueError('This run was invalidated; do not compute causal summaries.')
    ds={a:read(root/a/'results.json') for a in ARMS}; allcases={a:cases(d) for a,d in ds.items()}
    matrix=[]
    for a in ARMS:
        row={'arm':a,'valid':allcases[a] is not None}
        for g in GROUPS:
            q=[x for x in allcases[a] or [] if x.get('group')==g]
            row[g]=f'{sum(bool(x.get("passed")) for x in q)}/{len(q)}' if allcases[a] is not None else ('INVALID' if ds[a] else 'MISSING')
        matrix.append(row)
    write_csv(root/'matrix.csv',['arm','valid',*GROUPS],matrix)
    paired={k:v for k,v in allcases.items() if v is not None};stat=[]
    if 'A0' in paired and len(paired)>1:
        stat=analyze(paired,baseline='A0',family_size=12)
        for r in stat:r['module']={'A1':'Dense','A2':'Reranker','A3':'Association','A4':'Emotion subsystem','A5':'Organization background','A6':'Supported switch groups'}.get(r['arm']);r['family_size']=12
    write_csv(root/'paired-statistics.csv',['arm','module','n','b','c','delta_pp','p_raw','p_holm','family_size'],stat)
    # Primary share denominator is injected-item occurrences, not the 39 cases.
    share_map={}
    if allcases['A0'] is not None:
        denom=sum(sum((x.get('primaryCounts') or {}).values()) for x in allcases['A0'])
        numer={k:sum((x.get('primaryCounts') or {}).get(k,0) for x in allcases['A0']) for k in ('dense','rerank','association','emotion')}
        share_map={'A1':(numer['dense']/denom if denom else None,denom),'A2':(numer['rerank']/denom if denom else None,denom),'A3':(numer['association']/denom if denom else None,denom),'A4':(numer['emotion']/denom if denom else None,denom),'A5':(None,denom)}
    groups={'A1':('explicit_profile','semantic_recall'),'A2':('explicit_profile','semantic_recall'),'A3':('association',),'A4':('emotion_history',),'A5':()};signals={'A1':'dense','A2':'rerank','A3':'association','A4':'emotion','A5':None};statmap={x['arm']:x for x in stat};quadrants=[]
    for arm in ('A1','A2','A3','A4','A5'):
        share,denom=share_map.get(arm,(None,0));s=statmap.get(arm);delta=s.get('delta_pp') if s else None;ph=s.get('p_holm') if s else None
        exercised=allcases['A0'] is not None and any(x.get('group') in groups[arm] and x.get('passed') for x in allcases['A0']) and any(signals[arm] in s.get('allSrc',[]) for x in allcases['A0'] for s in x.get('sources',[])) if signals[arm] else False
        if share is None:status='N/A: no exclusive primary share'
        elif not exercised:status='unexercised in A0 cases'
        elif delta is None or ph is None:status='comparison unavailable'
        elif delta!=0 and ph>=.05:status='inconclusive'
        elif delta<0 and ph<.05:status='hidden loadbearing' if share<.10 else 'mainstay'
        elif delta>0 and ph<.05:status='harmful'
        elif delta==0 and share>=.10:status='decoration candidate; not removal proof'
        else:status='zero observed share; not dead-code proof'
        quadrants.append({'arm':arm,'module':{'A1':'Dense','A2':'Reranker','A3':'Association','A4':'Emotion subsystem','A5':'Organization background'}[arm],'a0_primary_share':share,'share_denominator_injected_occurrences':denom,'delta_pp':delta,'p_holm':ph,'classification':status})
    write_csv(root/'quadrants.csv',['arm','module','a0_primary_share','share_denominator_injected_occurrences','delta_pp','p_holm','classification'],quadrants)
    scans=[];curves={}
    for name,key in SCANS.items():
        for d in sorted(root.glob('B-'+name+'-*')):
            raw=read(d/'results.json')
            if raw is None:continue
            cs=cases(raw)
            if cs is None:scans.append({'scan':name,'value':raw.get('overrides',{}).get(key),'valid':False,'n':0,'reason':raw.get('reason','invalid')});continue
            ch=[x['contextChars'] for x in cs if isinstance(x.get('contextChars'),(int,float))]
            if not cs or not ch:continue
            p={'scan':name,'value':raw.get('overrides',{}).get(key),'valid':True,'n':len(cs),'meanChars':sum(ch)/len(ch),'passRate':sum(bool(x.get('passed')) for x in cs)/len(cs),'reason':''};scans.append(p);curves.setdefault(name,[]).append(p)
    if scans:write_csv(root/'budget-frontier.csv',['scan','value','valid','n','meanChars','passRate','reason'],scans)
    for name,pts in curves.items():svg(root/(name+'.svg'),name,pts)
    def scan_frontier(pts):
        pts=sorted(pts,key=lambda x:(x['meanChars'],-x['passRate']));pareto=[];best=-math.inf
        for p in pts:
            if p['passRate']>best:pareto.append(p);best=p['passRate']
            elif p['passRate']==best and pareto and p['meanChars']==pareto[-1]['meanChars']:pareto.append(p)
        knee=None;reason='fewer than three distinct points';unique={(p['meanChars'],p['passRate']) for p in pareto}
        if len(unique)>2:
            dx=pareto[-1]['meanChars']-pareto[0]['meanChars'];dy=max(p['passRate'] for p in pareto)-min(p['passRate'] for p in pareto)
            if dx and dy:
                ds=[abs((p['meanChars']-pareto[0]['meanChars'])/dx-(p['passRate']-pareto[0]['passRate'])/dy) for p in pareto];mx=max(ds)
                winners=[p for p,d in zip(pareto,ds) if math.isclose(d,mx,rel_tol=1e-9,abs_tol=1e-12)]
                if len(winners)==1:knee=winners[0];reason='unique descriptive knee; not causal'
                else:reason='tied knee; no unique point'
            else:reason='flat axis; no unique knee'
        return {'pareto':pareto,'knee':knee,'knee_reason':reason,'interpretation':'noncausal budget trade-off'}
    per_scan={name:scan_frontier(pts) for name,pts in curves.items()}
    combined=scan_frontier([p for pts in curves.values() for p in pts])
    if scans:(root/'frontier.json').write_text(json.dumps({'per_scan':per_scan,'combined':combined,'interpretation':'noncausal; per-scan and combined frontiers are descriptive only'},ensure_ascii=False,indent=2),encoding='utf-8')
    base=allcases['A0'];obs=[];co={}
    if base is not None:
        totals={}
        for x in base:
            for k,v in x.get('primaryCounts',{}).items():totals[k]=totals.get(k,0)+v
            for s in x.get('sources',[]):
                ts=s.get('allSrc',[])
                for i,a in enumerate(ts):
                    for b in ts[i+1:]:co[tuple(sorted((a,b)))]=co.get(tuple(sorted((a,b))),0)+1
        n=len(base);denom=sum(totals.values())
        obs=[{'module':'TextIndex / FTS','primaryShare':totals.get('fts',0)/denom if denom else None,'denominatorInjectedOccurrences':denom,'status':'observational','note':OBS},{'module':'TemporalMemory','primaryShare':totals.get('temporal',0)/denom if denom else None,'denominatorInjectedOccurrences':denom,'status':'observational','note':OBS}]
        obs += [{'module':m,'primaryShare':None,'denominatorInjectedOccurrences':denom,'status':'N/A','note':OBS} for m in ('RankFusion','QueryPlanner','Conflict / claim')]
        write_csv(root/'observational.csv',['module','primaryShare','denominatorInjectedOccurrences','status','note'],obs)
        write_csv(root/'cooccurrence.csv',['source_a','source_b','injected_item_occurrences'],[{'source_a':a,'source_b':b,'injected_item_occurrences':v} for (a,b),v in sorted(co.items())])
    repeat_dir='A0_repeat' if (root/'A0_repeat'/'results.json').exists() else 'A0_check' if (root/'A0_check'/'results.json').exists() else None
    repeat=cases(read(root/repeat_dir/'results.json')) if repeat_dir else None;rep=None
    if base is not None and repeat is not None:
        a={x['id']:x for x in base};b={x['id']:x for x in repeat}
        if a.keys()==b.keys():rep={'run_label':repeat_dir,'ids_match':True,'pass_diff':sum(x['passed'] for x in repeat)-sum(x['passed'] for x in base),'contextChars_equal':all(a[i].get('contextChars')==b[i].get('contextChars') for i in a),'primaryCounts_equal':all(a[i].get('primaryCounts')==b[i].get('primaryCounts') for i in a)}
        else:rep={'run_label':repeat_dir,'ids_match':False,'reason':'case IDs differ; paired noise comparison not computed','pass_diff_unpaired':sum(bool(x.get('passed')) for x in repeat)-sum(bool(x.get('passed')) for x in base)}
    summary={'valid_arms':[a for a,c in allcases.items() if c is not None],'effective_comparisons':len(stat),'holm_family_size':12,'budget_points':len(scans),'A0_repeat':rep,'unit':'paired test-case IDs, not assertions','caution':'non-significant is not proof of no loss; zero primary share is not dead code; missing files are not imputed'}
    (root/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8');return summary
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--root',required=True);print(json.dumps(main(Path(ap.parse_args().root)),ensure_ascii=False,indent=2))

"""Paired ablation statistics and budget-frontier helpers (stdlib only)."""
from __future__ import annotations
import csv
import math


def _binom_two_sided(b: int, c: int) -> float:
    n=b+c
    if n==0:return 1.0
    k=min(b,c)
    return min(1.0,2.0*sum(math.comb(n,i) for i in range(k+1))/(2**n))


def _holm(pvals, family_size=None):
    m=family_size or len(pvals)
    if m < len(pvals): raise ValueError('family_size smaller than p-value count')
    order=sorted(range(len(pvals)),key=lambda i:pvals[i]); adj=[1.0]*len(pvals);running=0.0
    for rank,i in enumerate(order):
        running=max(running,min(1.0,(m-rank)*pvals[i]));adj[i]=running
    return adj


def analyze(arms, baseline='A0', family_size=12, share_threshold=.10, alpha=.05):
    if baseline not in arms: raise ValueError('missing baseline arm')
    base=arms[baseline];bmap={x['id']:x for x in base}
    if len(bmap)!=len(base):raise ValueError('duplicate baseline case id')
    rows=[]
    for name,cases in arms.items():
        cmap={x['id']:x for x in cases}
        if len(cmap)!=len(cases):raise ValueError(f'{name}: duplicate case id')
        if set(cmap)!=set(bmap): raise ValueError(f'{name}: incomplete or mismatched paired cases')
        if name==baseline:continue
        b=sum(bool(bmap[i]['passed']) and not bool(cmap[i]['passed']) for i in bmap)
        c=sum(not bool(bmap[i]['passed']) and bool(cmap[i]['passed']) for i in bmap)
        p=_binom_two_sided(b,c);delta=100*(sum(bool(x['passed']) for x in cases)-sum(bool(x['passed']) for x in base))/len(base)
        rows.append(dict(arm=name,n=len(base),b=b,c=c,delta_pp=delta,p_raw=p))
    adj=_holm([r['p_raw'] for r in rows],family_size)
    for r,p in zip(rows,adj):r['p_holm']=p
    return rows


def write_csv(rows,path):
    fields=['arm','n','b','c','delta_pp','p_raw','p_holm']
    with open(path,'w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)


def frontier(points):
    """Pareto points for higher passRate/lower contextChars; knee is descriptive only."""
    valid=[p for p in points if p.get('contextChars') is not None and p.get('passRate') is not None]
    ordered=sorted(valid,key=lambda p:(p['contextChars'],-p['passRate']))
    pareto=[];best=-float('inf')
    for p in ordered:
        if p['passRate']>best:pareto.append(p);best=p['passRate']
        elif p['passRate']==best and pareto and p['contextChars']==pareto[-1]['contextChars']:pareto.append(p)
    knee=None
    unique={(p['contextChars'],p['passRate']) for p in pareto}
    if len(unique)>2:
        x=[p['contextChars'] for p in pareto];y=[p['passRate'] for p in pareto]
        dx=max(x)-min(x);dy=max(y)-min(y)
        if dx and dy:
            scores=[abs((p['contextChars']-x[0])/dx-(p['passRate']-y[0])/dy) for p in pareto]
            ix=max(range(len(scores)),key=scores.__getitem__);knee=pareto[ix]
    return {'pareto':pareto,'knee':knee,'interpretation':'noncausal; knee is descriptive and may be non-unique'}

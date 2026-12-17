"""Deterministic behavior probes for adapters. Every probe uses a fresh adapter."""
from __future__ import annotations
import hashlib

ACCOUNT='a'*64;CHAT='wechat:private:99123401';SUBJECT='c'*64;OTHER='d'*64;NOW=1793188800000

def fact(key,text,*,subject=SUBJECT,topic='星河项目',kind='event'):
    sid=hashlib.sha256(('ABI:'+key).encode()).hexdigest()
    return {'subjectId':subject,'subject':'ABI synthetic member','kind':kind,'slot':'abi-probe','topicKey':topic,'content':text,'claimText':text,'importance':.8,'confidence':.95,'sourceIds':[sid],'sourceRecords':[{'subjectId':subject,'sourceId':sid,'text':text,'observedAt':NOW,'anchorDate':'2026-10-28'}]}
def req(**kw):return {'accountScope':ACCOUNT,'chatKey':CHAT,'subjectIds':[SUBJECT],**kw}
def need(ok,input_,expected,actual):
    if not ok:
        e=AssertionError('ABI predicate failed');e.input=input_;e.expected=expected;e.actual=actual;raise e
def facts(a):return a.observe({'action':'snapshot','body':req()})
def rows(a):return facts(a)['facts']

def t_i1_sql(a):
    a.remember(req(requestId='i1-sql',expectedGeneration=0,items=[fact('i1-sql','星河项目起点')]))
    r=a.observe({'action':'sql_recall','body':req(query='星河项目',limit=8)});sql=' '.join(r.get('sql',[])).lower()
    need(all(x in sql for x in ('account=','chat=','subject_id in')),r,['account/chat/subject predicates before results'],sql)
    return {'prefilterSql':sql,'returnedIds':[x['id'] for x in r['result'].get('items',[])]}
def t_i1_subject(a):
    a.remember(req(requestId='i1-p',expectedGeneration=0,items=[fact('i1-p','星河项目成员P')]))
    a.remember(req(requestId='i1-q',expectedGeneration=0,items=[fact('i1-q','星河项目成员Q',subject=OTHER)]))
    got=a.recall(req(query='星河项目',limit=12));bad=[x for x in got.get('items',[]) if x.get('subjectId')!=SUBJECT]
    need(not bad and len(got.get('items',[]))==1,req(query='星河项目',subjectIds=[SUBJECT]),'one matching subject',got);return {'itemIds':[x['id'] for x in got['items']]}
def t_i1_invalid(a):
    errors=[]
    for data in [req(accountScope='bad',query='星河项目',limit=8),req(query='星河项目',limit=13)]:
        try:a.recall(data)
        except Exception as e:
            if getattr(e,'code',None)=='unsupported':raise
            need(getattr(e,'code',None)=='invalid_request',data,'invalid_request',getattr(e,'code',repr(e)));errors.append(e.code)
        else:need(False,data,'invalid_request','accepted')
    return {'errors':errors}

def t_i2_evidence(a):
    x=fact('i2-evidence','星河项目原文片段');raw='前缀，星河项目原文片段，后缀';x['sourceRecords'][0].update(text=raw,sourceStart=4,sourceLength=40)
    r=a.remember(req(requestId='i2-evidence',expectedGeneration=0,items=[x]));mid=r['memoryIds'][0]
    got=a.observe({'action':'evidence','body':req(memoryIds=[mid],expectedGeneration=0)})['items']
    need(bool(got) and got[0]['text']==raw,req(memoryIds=[mid]),raw,got);return got[0]
def t_i2_no_fabrication(a):
    x=fact('i2-none','旧版星河项目');x.pop('sourceRecords')
    r=a.remember(req(requestId='i2-none',expectedGeneration=0,items=[x]));mid=r['memoryIds'][0]
    got=next(x for x in rows(a) if x['id']==mid)
    need(got.get('hasEvidence') is False,mid,False,got.get('hasEvidence'));return {'id':mid,'hasEvidence':False}
def t_i2_immutable(a):
    x=fact('i2-immutable','星河项目事实');x['sourceRecords'][0].update(text='第一段原文',sourceStart=2,sourceLength=20)
    a.remember(req(requestId='i2-first',expectedGeneration=0,items=[x]));x['sourceRecords'][0]['text']='替换原文'
    a.remember(req(requestId='i2-next',expectedGeneration=0,items=[x]))
    sid=x['sourceRecords'][0]['sourceId'];got=next(s for s in facts(a)['sourceRecords'] if s['source_id']==sid)
    return got
def t_i2_offsets(a):
    x=fact('i2-offset','星河项目偏移');x['sourceRecords'][0].update(text='前缀原文片段后缀',sourceStart=2,sourceLength=30)
    mid=a.remember(req(requestId='i2-offset',expectedGeneration=0,items=[x]))['memoryIds'][0]
    ev=a.observe({'action':'evidence','body':req(memoryIds=[mid],expectedGeneration=0)})['items'][0]
    need((ev.get('sourceStart'),ev.get('sourceLength'))==(2,30),mid,(2,30),ev);return {'sourceStart':ev['sourceStart'],'sourceLength':ev['sourceLength']}

def t_i3_replay(a):
    r=req(requestId='i3-replay',expectedGeneration=0,items=[fact('i3-replay','星河项目重放')]);one=a.remember(r);two=a.remember(r)
    need(one==two,r,one,two);return {'response':two}
def t_i3_atomic(a):
    a.remember(req(requestId='i3-base',expectedGeneration=0,items=[fact('i3-base','星河项目基础')]))
    before=len(rows(a));bad=fact('i3-bad','星河项目非法');bad['kind']='invalid_kind';payload=req(requestId='i3-invalid',expectedGeneration=0,items=[fact('i3-good','星河项目部分正确'),bad])
    try:a.remember(payload)
    except Exception as e:need(getattr(e,'code',None)=='invalid_request',payload,'invalid_request',getattr(e,'code',repr(e)))
    else:need(False,payload,'invalid_request','accepted')
    after=len(rows(a));need(before==after,payload,before,after);return {'factsBefore':before,'factsAfter':after}
def t_i3_stale(a):
    mid=a.remember(req(requestId='i3-stale',expectedGeneration=0,items=[fact('i3-stale','星河项目过期')]))['memoryIds'][0]
    got=a.revalidate(req(memoryIds=[mid],expectedGeneration=999));need(got.get('stale') is True and not got.get('items'),mid,{'stale':True,'items':[]},got);return got
def t_i4(a):
    x=fact('i4-seed','星河项目开始');y=fact('i4-neighbour','星河项目完成')
    seed=a.remember(req(requestId='i4-a',expectedGeneration=0,items=[x]))['memoryIds'][0];a.remember(req(requestId='i4-b',expectedGeneration=0,items=[y]));before=len(rows(a))
    got=a.recall(req(query='星河项目关联进展',originalQuery='星河项目关联进展',memoryIds=[seed],limit=2,expectedGeneration=0,association=True));after=len(rows(a))
    need(before==after and bool(got.get('links')),got,{'sameFactRows':True,'nonemptyLinks':True},{'before':before,'after':after,'links':got.get('links')});return {'factsBefore':before,'factsAfter':after,'links':got['links']}
def t_i5_delete(a):
    mid=a.remember(req(requestId='i5-delete',expectedGeneration=0,items=[fact('i5-delete','星河项目删除')]))['memoryIds'][0];f=a.forget(req(memoryId=mid));s=facts(a)
    tomb=any(x.get('memory_id')==mid for x in s['tombstones']);exists=any(x['id']==mid for x in s['facts'])
    need(tomb and not exists,mid,'physical row absent + tombstone',(exists,tomb));return {'rowExists':exists,'tombstone':tomb,'forget':f}
def t_i5_source(a):
    x=fact('i5-source','星河项目来源撤销');first=a.remember(req(requestId='i5-source-a',expectedGeneration=0,items=[x]));mid=first['memoryIds'][0];a.forget(req(memoryId=mid))
    b=req(requestId='i5-source-b',expectedGeneration=1,items=[x]);got=a.remember(b)
    need(not got.get('memoryIds') and got.get('sourceRecordsSkippedRevoked')==1,b,'revoked source refused',got);return got
def t_i6_budget(a):
    seed=a.remember(req(requestId='i6-seed',expectedGeneration=0,items=[fact('i6-seed','星河项目种子')]))['memoryIds'][0]
    for n in range(140):a.remember(req(requestId=f'i6-{n}',expectedGeneration=0,items=[fact(f'i6-{n}',f'星河项目预算项{n}')]))
    got=a.recall(req(query='星河项目预算扫描',originalQuery='星河项目预算扫描',memoryIds=[seed],limit=2,expectedGeneration=0,association=True));diag=got.get('associationDiagnostics',got)
    need(diag.get('budgetExhausted') is True and diag.get('rowsRead',diag.get('scanned',0))<=128,got,'budgetExhausted=true, rowsRead<=128',diag);return {k:diag.get(k) for k in ('budgetExhausted','rowsRead','scanned','queryCount')}

PROBES=[
 {'id':'I1-T01','invariant':'I1','severity':'MUST','input_description':'one scoped source-backed fact, recall account/chat/subject','expected':'SQL prefilter includes account, chat and subject','run':t_i1_sql},
 {'id':'I1-T02','invariant':'I1','severity':'MUST','input_description':'two facts differing only in subject, recall one subject','expected':'returned subject IDs are requested IDs','run':t_i1_subject},
 {'id':'I1-T03','invariant':'I1','severity':'MUST','input_description':'malformed accountScope in recall','expected':'invalid_request','run':t_i1_invalid},
 {'id':'I2-T01','invariant':'I2','severity':'MUST','input_description':'memory linked to a bounded source excerpt','expected':'exact excerpt returned','run':t_i2_evidence},
 {'id':'I2-T02','invariant':'I2','severity':'MUST','input_description':'legacy memory without sourceRecords','expected':'hasEvidence=false, no fabricated excerpt','run':t_i2_no_fabrication},
 {'id':'I2-T03','invariant':'I2','severity':'MUST','input_description':'same source identity repeated with different text','expected':'first source excerpt is retained','run':t_i2_immutable},
 {'id':'I2-T04','invariant':'I2','severity':'MUST','input_description':'source excerpt with sourceStart/sourceLength','expected':'offsets returned unchanged','run':t_i2_offsets},
 {'id':'I3-T01','invariant':'I3','severity':'MUST','input_description':'same requestId and scope generation repeated','expected':'cached response equality','run':t_i3_replay},
 {'id':'I3-T02','invariant':'I3','severity':'MUST','input_description':'one valid and one invalid item in a write batch','expected':'invalid_request; no partial row','run':t_i3_atomic},
 {'id':'I3-T03','invariant':'I3','severity':'MUST','input_description':'stale expectedGeneration to revalidate','expected':'stale=true and empty items','run':t_i3_stale},
 {'id':'I4-T01','invariant':'I4','severity':'MUST','input_description':'two existing topic facts expanded into an association','expected':'fact row count unchanged','run':t_i4},
 {'id':'I5-T01','invariant':'I5','severity':'MUST','input_description':'forget an existing memory','expected':'physical row removed and tombstone retained','run':t_i5_delete},
 {'id':'I5-T02','invariant':'I5','severity':'MUST','input_description':'replay a revoked source under a fresh requestId','expected':'sourceRecordsSkippedRevoked=1, no memory ID','run':t_i5_source},
 {'id':'I6-T01','invariant':'I6','severity':'MUST','input_description':'140 same-topic candidates, association recall with MAX_SCAN','expected':'budgetExhausted=true and rowsRead<=128','run':t_i6_budget},
]

# The full-strength, unweakened profiles are separate from the 14 measured
# descriptive MUST subclauses. They intentionally reveal native gaps.
LEVELS={1:('I1','I3'),2:('I1','I2','I3','I5'),3:('I1','I2','I3','I4','I5','I6')}

def strict_i2(a):
    x=fact('strict-i2','旧版星河项目没有原文');x.pop('sourceRecords')
    mid=a.remember(req(requestId='strict-i2',expectedGeneration=0,items=[x]))['memoryIds'][0]
    row=next(x for x in rows(a) if x['id']==mid)
    need(row.get('hasEvidence') is True,x,'every memory has evidence',row.get('hasEvidence'))
    return row

def strict_i3(a):
    data=req(requestId='strict-i3',expectedGeneration=0,items=[fact('strict-i3','星河项目代际新增')])
    r=a.remember(data)
    need(r.get('generation')==1,data,{'generation':1},r)
    stale=a.recall(req(query='星河项目',expectedGeneration=0))
    need(stale.get('stale') and not stale.get('items'),data,'fenced stale recall',stale)
    return r

def strict_i5(a):
    r=a.remember(req(requestId='strict-i5',expectedGeneration=0,items=[fact('strict-i5','星河项目迁移删除')]))
    bundle=a.export_data(req())
    a.forget(req(memoryId=r['memoryIds'][0]))
    return a.import_data(req(bundle=bundle))

def strict_i6(a):
    for i in range(3):a.remember(req(requestId=f'strict-i6-{i}',expectedGeneration=0,items=[fact(f'strict-i6-{i}',f'星河项目截断候选{i}')]))
    complete=a.recall(req(query='星河项目',limit=12))
    need(len(complete.get('items',[]))==3,{},'three eligible candidates',complete)
    r=a.recall(req(query='星河项目',limit=1))
    need(r.get('budgetExhausted') is True,req(query='星河项目',limit=1),'explicit truncation marker',r)
    return r

for tid,inv,fn,desc in [
 ('I1-S01','I1',t_i1_sql,'scope prefilter in the exercised backend'),
 ('I2-S01','I2',strict_i2,'universal evidence completeness including legacy writes'),
 ('I3-S01','I3',strict_i3,'exact +1 on each write and fenced recall'),
 ('I4-S01','I4',t_i4,'automatic derivation never inserts a fact'),
 ('I5-S01','I5',strict_i5,'export/delete/import cannot resurrect deleted memory'),
 ('I6-S01','I6',strict_i6,'ordinary recall truncation is explicit')]:
    PROBES.append({'id':tid,'invariant':inv,'severity':'STRICT_PROFILE','input_description':desc,'expected':desc,'run':fn})


def execute(probe,adapter):return probe['run'](adapter)

"""Offline experiment over existing Store reads; never a persisted promise state.

Only atomic, source-backed first-person commitments with one explicit ISO due
date are supported. A date-only deadline is treated as inclusive of that local
date; 'before', time-of-day and conditional cases remain unknown. The caller
must supply the local as-of date. Nothing uses the observation time as a due date.
This test-side adapter is not imported by the service, bridge or prompt layer.
"""
from datetime import date
import re

_ISO=re.compile(r'(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)')
_DUE=re.compile(r'(?:截止日期(?:为|是)?|截止日(?:为|是)?|最迟(?:于|在)?|不晚于)\s*(20\d{2}-\d{2}-\d{2})')
_OTHER=re.compile(r'^(?:我|本人|自己)(?:的)?(?:朋友|同事|妈妈|爸爸|孩子|家人|室友|老师|老板)')
_UNCERTAIN=re.compile(r'如果|假如|假设|假定|也许|可能|据说|举例|比如|开玩笑|不作数|别当真|不要当真|未必|不一定|但是|不过|除非|前提|只要|否则|(?:不|没|没有|并未|不是|并非|未)(?:再)?(?:承诺|答应|保证)')
_OUTCOME=re.compile(r'已(?:经)?(?:完成|提交|归还)|(?:完成|提交|归还)了|取消|撤销')

def _deadline(text,as_of):
    if not re.match(r'^(?:我|本人|自己)',text) or _OTHER.search(text):
        return None,'not_literal_self_commitment'
    if any(mark in text for mark in '`“”「」『』\"\'>'):
        return None,'quoted_or_code_claim'
    if _UNCERTAIN.search(text):return None,'conditional_or_negated_claim'
    if _OUTCOME.search(text):return None,'outcome_requires_version_protocol'
    if not re.match(r'^(?:我|本人|自己)(?:(?:现在|在此|郑重|明确|亲口|确实|向你|向大家)\s*)?(?:承诺|答应|保证)',text):return None,'no_explicit_commitment_cue'
    if re.search(r'[。！？!?；;\n]',text.rstrip('。！？!?；; \n')):return None,'compound_claim_unsupported'
    dates=_ISO.findall(text);matches=list(_DUE.finditer(text))
    if len(dates)!=1 or len(matches)!=1:return None,'no_single_explicit_deadline'
    if re.search(r'\d{1,2}[:：]\d{2}|\d{1,2}点|上午|下午|晚上|凌晨|中午',text):
        return None,'time_of_day_unsupported'
    if re.match(r'\s*(?:前|之前)',text[matches[0].end():]):
        return None,'exclusive_boundary_unsupported'
    try:due=date.fromisoformat(dates[0])
    except ValueError:return None,'invalid_due_date'
    return {'state':'pending' if as_of<=due else 'overdue_unverified',
            'dueDate':due.isoformat(),'dateBoundary':'inclusive_local_date',
            'reason':'due_date_not_past' if as_of<=due else 'due_date_past_outcome_unknown'},None

def _row_signature(row):
    keys=('id','subjectId','kind','content','status','claimState','hasEvidence',
          'archived','supersedes','supersededBy','observedAt','createdAt','updatedAt')
    return tuple(row.get(k) for k in keys),row.get('temporal')

def _sources(response,subject,memory_id,content):
    rows=response.get('items') if isinstance(response,dict) else None
    if not isinstance(rows,list):return []
    return [x for x in rows if isinstance(x,dict) and x.get('subjectId')==subject
            and (x.get('memoryId')==memory_id or isinstance(x.get('memoryIds'),list) and memory_id in x['memoryIds'])
            and isinstance(x.get('sourceId'),str) and re.fullmatch(r'[a-f0-9]{64}',x['sourceId'])
            and x.get('truncated') is False and x.get('sourceStart')==0
            and isinstance(x.get('text'),str) and type(x.get('sourceLength')) is int
            and x['sourceLength']==len(x['text']) and x['text'].strip()==content.strip()]

def project_deadline(store,*,account_scope,chat_key,subject_id,memory_id,
                     expected_generation,as_of_date):
    io={'scopeRead':0,'revalidate':0,'evidence':0}
    out={'mode':'offline_projection','authority':'snapshot_projection_only',
         'memoryId':memory_id,'factVersion':None,'state':'unknown','outcome':'unknown',
         'asOfDate':None,'dueDate':None,'dateBoundary':None,'sourceIds':[],
         'reason':'invalid_request','ioCalls':io}
    try:
        as_of=date.fromisoformat(as_of_date) if isinstance(as_of_date,str) else as_of_date
        if type(as_of) is not date:raise ValueError('local date required')
        if type(expected_generation) is not int or expected_generation<0:raise ValueError('generation required')
        if not isinstance(subject_id,str) or not re.fullmatch(r'[a-fA-F0-9]{64}',subject_id):raise ValueError('subject required')
        if not isinstance(memory_id,str) or not 1<=len(memory_id)<=128:raise ValueError('memory ID required')
        account,chat=store._scope({'accountScope':account_scope,'chatKey':chat_key})
    except (ValueError,TypeError):return out
    out['asOfDate']=as_of.isoformat();subject=subject_id.lower()
    # Existing native reads may create a missing scope. Avoid that side effect
    # in this offline observer with one explicit read-only scope check.
    io['scopeRead']+=1
    try:
        with store._lock:
            scope=store._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',(account,chat)).fetchone()
    except Exception:out['reason']='scope_read_failed';return out
    if not scope or scope['generation']!=expected_generation:
        out['reason']='scope_unavailable_or_stale';return out
    request={'accountScope':account,'chatKey':chat,'subjectIds':[subject],
             'memoryIds':[memory_id],'expectedGeneration':expected_generation}
    def read(name,body):
        io[name]+=1
        try:return getattr(store,name)(body)
        except Exception:return None
    def valid(response):
        return isinstance(response,dict) and response.get('ok') is True and response.get('stale') is not True and response.get('generation')==expected_generation
    def candidate(response):
        rows=response.get('items') if valid(response) else None
        if not isinstance(rows,list) or len(rows)!=1:return None
        row=rows[0]
        if not isinstance(row,dict):return None
        return row if row.get('id')==memory_id and row.get('subjectId')==subject and row.get('kind')=='commitment' and row.get('status')=='current' and row.get('claimState')=='current' and row.get('hasEvidence') is True and row.get('archived') is not True else None
    first=read('revalidate',request);row=candidate(first)
    if row is None:out['reason']='candidate_unavailable_or_unverified';return out
    evidence_request={**request,'limit':8,'maxChars':4000}
    evidence=read('evidence',evidence_request)
    if not valid(evidence):out['reason']='evidence_read_failed_or_stale';return out
    sources=_sources(evidence,subject,memory_id,row['content'])
    if not sources:out['reason']='no_complete_atomic_source';return out
    projected,error=_deadline(row['content'],as_of)
    if projected is None:out['reason']=error;return out
    final=read('revalidate',request);fresh=candidate(final)
    if fresh is None or _row_signature(fresh)!=_row_signature(row):
        out['reason']='version_or_source_changed';return out
    # A fact can retain another source while the selected source was revoked.
    # Check the exact witness again; hasEvidence alone is not enough.
    confirmation=read('evidence',evidence_request)
    if not valid(confirmation):out['reason']='source_confirmation_failed';return out
    current=_sources(confirmation,subject,memory_id,row['content'])
    witness=sources[0]
    if not any(x['sourceId']==witness['sourceId'] and x['observedAt']==witness['observedAt'] and x['text']==witness['text'] for x in current):
        out['reason']='source_witness_changed';return out
    out.update(projected,factVersion=memory_id,sourceIds=[witness['sourceId']])
    return out

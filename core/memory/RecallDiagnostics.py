"""Request-local observations only. Never stores queries, text, IDs or model output."""
from contextvars import ContextVar

_current=ContextVar('recall_diagnostics',default=None)
_COUNTS={'inputCount','outputCount','droppedCount'}
_STAGES={'store','lexical','dense','rerank','validation','pipeline','service','association','planner','evidence'}
_STATUSES={'completed','not_attempted','unknown','stale','failed','unavailable','disabled','empty','cache','reranked','busy_fallback','timeout_fallback','error_fallback','failed_fallback','unavailable_fallback','partial','rejected'}

def begin():
    state={'steps':[],'truncated':False,'denseExpected':None}
    return state,_current.set(state)

def end(token):
    _current.reset(token)

def configure_dense(expected):
    state=_current.get()
    if state is not None:state['denseExpected']=expected

def dense_absent():
    state=_current.get()
    if state is not None:
        expected=state['denseExpected']
        record('dense','unavailable' if expected is True else 'not_attempted' if expected is False else 'unknown',
               reason='embedder_absent',degraded=True if expected is True else False if expected is False else None)

def record(stage,status,*,reason=None,degraded=None,validationRejected=None,**values):
    state=_current.get()
    if state is None:return
    if len(state['steps'])>=64:state['truncated']=True;return
    if not isinstance(stage,str) or stage not in _STAGES:return
    step={'stage':stage,'status':status if isinstance(status,str) and status in _STATUSES else 'unknown','reason':reason}
    for key in _COUNTS:
        if key in values and type(values[key]) is int and values[key]>=0:step[key]=values[key]
    for key,value in [('degraded',degraded),('validationRejected',validationRejected)]:
        if value is not None:step[key]=value
    if 'budgetExhausted' in values:step['budgetExhausted']=values['budgetExhausted']
    state['steps'].append(step)

def rank(status,input_count,output_count):
    if _current.get() is None:return
    status=status if isinstance(status,str) and status in _STATUSES else 'unknown'
    record('rerank',status,inputCount=input_count,outputCount=output_count,
           degraded=None if status=='unknown' else status in {'unavailable','unavailable_fallback','failed_fallback','busy_fallback','timeout_fallback','error_fallback'},
           budgetExhausted=None if status=='unknown' else status=='timeout_fallback')

def snapshot(state,result=None,*,execution='completed',reason=None):
    steps=[dict(x) for x in state['steps']]
    def flag(key):
        values=[x[key] for x in steps if key in x]
        return True if True in values else None if not values or None in values else False
    degraded,validation,budget=flag('degraded'),flag('validationRejected'),flag('budgetExhausted')
    if state['truncated']:
        degraded=True if degraded is True else None
        validation=True if validation is True else None
        budget=True if budget is True else None
    result=result if isinstance(result,dict) else {}
    skipped=result.get('skipped') is True or (result.get('plan') or {}).get('action') in {'skip','clock','clarify','disabled'}
    if execution=='completed' and skipped:execution='not_run'
    has_store=any(s['stage']=='store' and s['status']=='completed' for s in steps)
    uncertain=state['truncated'] or result.get('stale') is True or result.get('staleAfterRecall') is True or any(s['status'] in {'failed','unavailable','unknown','stale'} for s in steps)
    stale=result.get('stale') is True or result.get('staleAfterRecall') is True
    no_match=False if execution=='completed' and not stale and result.get('items') else True if execution=='completed' and has_store and not uncertain and degraded is not True and validation is not True and budget is False else None
    return {'version':1,'execution':execution,'reason':reason,'noMatch':no_match,
            'degraded':degraded,'validationRejected':validation,'budgetExhausted':budget,
            'traceTruncated':state['truncated'],'steps':steps}

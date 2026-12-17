"""Validate bounded local-executor metadata; never accept raw tool output."""
import hashlib

from core.contracts.wire import HEX, EXECUTION, wire_integer
BASE=set(EXECUTION['baseFields'])
RESULT=set(EXECUTION['resultFields'])
ADAPTER=EXECUTION['adapter']
def validate_execution(data, *, allow_legacy=False):
    if not isinstance(data,dict):raise ValueError('invalid typed result')
    v2=data.get('adapter')==ADAPTER
    if set(data)!=(BASE|{'result'} if v2 else BASE):raise ValueError('invalid typed result fields')
    if not isinstance(data['capability'],str) or data['capability'] not in EXECUTION['tools'] or type(data['independent']) is not bool or not isinstance(data['influencedBy'],list) or len(data['influencedBy'])>EXECUTION['maxInfluences']:raise ValueError('invalid typed result')
    for name in EXECUTION['identityFields']:
        if not isinstance(data[name],str) or not HEX.fullmatch(data[name]):raise ValueError('invalid execution identity')
    if any(not isinstance(x,str) or not HEX.fullmatch(x) for x in data['influencedBy']):raise ValueError('invalid influence ref')
    if not v2:
        if not allow_legacy:raise ValueError('legacy_execution_admission_disabled')
        if data['adapter']!=EXECUTION['legacyAdapter'] or not isinstance(data['outcome'],str) or data['outcome'] not in EXECUTION['legacyOutcomes']:raise ValueError('unsupported execution adapter')
        return data
    result=data['result']
    if not isinstance(result,dict) or set(result)!=RESULT or wire_integer(result['version'])!=2:raise ValueError('invalid result metadata')
    for name in EXECUTION['contextFields']:
        if not isinstance(result[name],str) or not HEX.fullmatch(result[name]):raise ValueError('invalid result context')
    tool=EXECUTION['tools'][data['capability']]
    if data['toolId']!=hashlib.sha256((tool+'@'+ADAPTER).encode()).hexdigest():raise ValueError('tool capability mismatch')
    if not isinstance(result['scope'],str) or result['scope'] not in EXECUTION['scopes'][data['capability']]:raise ValueError('result scope mismatch')
    reasons=EXECUTION['reasons']
    if not isinstance(data['outcome'],str) or not isinstance(result['reason'],str) or data['outcome'] not in reasons or result['reason'] not in reasons[data['outcome']]:raise ValueError('outcome reason mismatch')
    if data['capability']=='file_receive' and data['outcome']=='partial':raise ValueError('file copy has no partial success')
    if result['scope']=='price_quotes' and (data['outcome']!='unknown' or result['reason']!='unsupported_quotes'):raise ValueError('quotes are not page text')
    return {**data,'result':{**result,'version':2}}

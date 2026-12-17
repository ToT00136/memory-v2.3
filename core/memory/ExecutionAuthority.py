"""Host-injected execution authority. Transport tokens and result shapes are not proof.

No key is generated, loaded from memory-token, or enabled by this module.
Receipts contain bounded IDs only. Identical signed execution IDs are idempotent;
changing any bound field requires a new trusted-producer signature.
"""
import hashlib,hmac,time,sqlite3
from core.contracts.wire import HEX, EXECUTION, canonical, execution_binding
FIELDS=tuple(EXECUTION['fields'])
class ExecutionDenied(ValueError):pass
def binding(body):
    try:
        return execution_binding(body)
    except (ValueError, TypeError, KeyError) as error:
        raise ExecutionDenied('invalid_execution_binding') from error

class HmacExecutionVerifier:
    def __init__(self,*,secret,issuer_id,accounts,now=None,max_age_ms=300000):
        if not isinstance(secret,bytes) or len(secret)<32 or not isinstance(issuer_id,str) or not HEX.fullmatch(issuer_id):raise ValueError('explicit independent host producer credential required')
        if not accounts or any(not isinstance(v,str) or not HEX.fullmatch(v) for v in accounts):raise ValueError('explicit producer account scopes required')
        self._secret=secret;self.issuer_id=issuer_id;self.accounts=frozenset(accounts)
        self.now=now or (lambda:int(time.time()*1000));self.max_age_ms=max_age_ms
    def assert_transport_separation(self,token):
        if isinstance(token,str) and hmac.compare_digest(self._secret,token.encode()):raise ExecutionDenied('execution_producer_credential_reuses_transport_token')
    def _verify(self,proof,*,fresh):
        if not isinstance(proof,dict) or set(proof)!={'binding','receipt'}:raise ExecutionDenied('execution_producer_proof_required')
        data=binding(proof['binding']);receipt=proof['receipt']
        if not isinstance(receipt,dict) or set(receipt)!={'version','issuerId','issuedAt','nonce','signature'} or type(receipt['version']) is not int or receipt['version']!=1:raise ExecutionDenied('invalid_execution_receipt')
        if receipt['issuerId']!=self.issuer_id or data['accountScope'] not in self.accounts:raise ExecutionDenied('execution_producer_scope_denied')
        if type(receipt['issuedAt']) is not int or any(not isinstance(receipt[k],str) or not HEX.fullmatch(receipt[k]) for k in ('nonce','signature')):raise ExecutionDenied('invalid_execution_receipt')
        if fresh and not -60000<=self.now()-receipt['issuedAt']<=self.max_age_ms:raise ExecutionDenied('execution_receipt_expired')
        unsigned={k:receipt[k] for k in ('version','issuerId','issuedAt','nonce')}
        expected=hmac.new(self._secret,(EXECUTION['signaturePrefix']+canonical({'binding':data,'receipt':unsigned})).encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(receipt['signature'],expected):raise ExecutionDenied('execution_producer_signature_invalid')
        return {'binding':data,'receipt':dict(receipt)}
    def admission(self,body,*,account,chat,logical,subject):
        proof=self._verify({'binding':binding(body),'receipt':body.get('executionAttestation')},fresh=True)
        data=proof['binding']
        if (data['accountScope'],data['chatKey'],data['logicalId'],data['subjectIds'])!=(account,chat,logical,[subject]):raise ExecutionDenied('execution_producer_binding_mismatch')
        return proof
    def record(self,proof):return self._verify(proof,fresh=False)

def require_execution(store,body,*,account,chat,logical,subject):
    verifier=getattr(store,'trusted_execution',None)
    if type(verifier) is not HmacExecutionVerifier:raise ExecutionDenied('trusted_execution_producer_required')
    return verifier.admission(body,account=account,chat=chat,logical=logical,subject=subject)

def execution_is_live(store,event,metadata,refs):
    """Consume canonical executor revocation even when optional indexes were repaired."""
    try:
        from core.memory.IdentityConstitution import state_for,physical_account
        row=state_for(store,event['account'],event['chat'])
        if row:
            if row['state'] not in {'active','frozen'}:return False
            executor=store._db.execute('SELECT revoked FROM identity_executors WHERE namespace=? AND executor_id=?',(event['account'],metadata.get('executorId'))).fetchone()
            if not executor or executor[0]:return False
        verifier=getattr(store,'trusted_execution',None)
        if type(verifier) is not HmacExecutionVerifier:return False
        proof=verifier.record(metadata.get('executionProof'));data=proof['binding']
        actual={'accountScope':physical_account(store,event['account'],event['chat']),'chatKey':event['chat'],'logicalId':event['logical_id'],
                'subjectIds':[event['subject_id']],'sourceIds':sorted({r['source_id'] for r in refs if r['source_id']}),
                'batchId':metadata['batchId'],'expectedGeneration':metadata['sourceGeneration'],'observedAt':event['observed_at'],
                'execution':{k:metadata[k] for k in ('capability','outcome','executorId','executionId','modelKey','toolId','adapter','independent','influencedBy','result')}}
        return canonical(data)==canonical(binding(actual)) and metadata['executionId']==event['execution_id'] and metadata['modelKey']==event['model_key'] and event['predicate']=='capability.'+metadata['capability']
    except (ValueError,TypeError,KeyError,sqlite3.DatabaseError):return False

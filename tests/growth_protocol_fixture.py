"""Synthetic v2 producer for offline growth scenarios; no host credentials."""
import hashlib,hmac
from core.memory.GrowthMemory import H
from core.memory.ExecutionAuthority import HmacExecutionVerifier,canonical,binding
SECRET=b'round-two synthetic producer key!'
ISSUER=H('round-two synthetic producer')
def verifier(now):
 return HmacExecutionVerifier(secret=SECRET,issuer_id=ISSUER,accounts=['a'*64],now=now)
def signed(body,at):
 body={**body,'logicalId':body.get('logicalId',H(body['accountScope']+'\0assistant')),'execution':dict(body['execution'])};e=body['execution'];cap=e['capability']
 e['adapter']='local-tool-boundary-v2'
 e['toolId']=H(('wechat_file_receive' if cap=='file_receive' else 'web_reader_read')+'@local-tool-boundary-v2')
 e['result']={'version':2,'reason':{'success':'completed','failure':'executor_error','unknown':'empty','planned':'unrecognized','accepted':'not_ready'}[e['outcome']],
  'scope':'file_copy' if cap=='file_receive' else 'page_text','resourceKey':H('resource:'+e['executionId']),
  'sessionKey':H('synthetic-session'),'turnKey':body['batchId'],'callKey':e['executionId']}
 receipt={'version':1,'issuerId':ISSUER,'issuedAt':at,'nonce':H('nonce:'+e['executionId'])}
 signature=hmac.new(SECRET,('execution/producer/v1\0'+canonical({'binding':binding(body),'receipt':receipt})).encode(),hashlib.sha256).hexdigest()
 return {**body,'executionAttestation':{**receipt,'signature':signature}}

from core.memory.IdentityConstitution import IdentityConstitution,TrustedPrincipal,migrate as identity_migrate
class Principal:
 def __init__(self,logical):self.logical=logical;self.revision=0
 def selection_revision(self,**kw):return self.revision
 def resolve(self,*,account,chat,action):
  return TrustedPrincipal('b'*64,account,chat,self.logical,frozenset({'memory.use','identity.manage','identity.inherit'}),True)
def managed(test,chat):
 identity_migrate(test.store,synthetic=True);test.p=Principal(H('a'*64+'\0assistant'));test.store.trusted_identity=test.p;test.i=IdentityConstitution(test.store)
 provision(test,chat,test.p.logical)
def provision(test,chat,logical):
 test.i.provision({'accountScope':'a'*64,'chatKey':chat,'logicalId':logical,'core':{'personaDigest':H('synthetic-persona'),'identityDigest':H('synthetic-core')}})
def grant(test,body):
 provision(test,body['chatKey'],body['logicalId'])
 return test.i.grant(body)
def selected(test,body):
 if not hasattr(test,'p'):return test.g.select(body)
 old=test.p.logical;test.p.logical=body.get('logicalId',old);test.p.revision+=1
 try:return test.g.select({**body,'expectedGeneration':test.store.stats({'accountScope':body['accountScope'],'chatKey':body['chatKey']})['generation']})
 finally:test.p.logical=old;test.p.revision+=1

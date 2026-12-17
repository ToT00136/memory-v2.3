// Pure RAM: no database file, socket, rename, SDK, model or network calls.
import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import path from 'node:path';
import {spawnPythonSync} from './python-runtime.mjs';
import {createGrowthEvidence} from '../core/memory/GrowthEvidence.mjs';
import {createExecutionAttester} from '../core/memory/ExecutionAuthority.mjs';
import {executionReporter,fileExecutionResult,isExecutorCompletion,withExecutionContext,EXECUTION_ADAPTER,evidenceKey} from '../core/memory/ExecutionResult.mjs';
import {sourceRevokeRequest,createSourceRevocationControl,consumeSourceGeneration} from '../core/memory/SourceRevocation.mjs';
import {createWorkModeSlots} from '../platform/packages/dsh-social-bridge-plugin/work-modes.mjs';
const H=value=>crypto.createHash('sha256').update(String(value)).digest('hex');
const A='a'.repeat(64),S='b'.repeat(64),KEY='wechat:private:123',BATCH=H('batch1');
const SECRET=Buffer.from('synthetic independent producer!!'),ISSUER=H('synthetic-issuer');
const ROOT=path.resolve(import.meta.dirname,'..');
function fixture({authority=createExecutionAttester({secret:SECRET,issuerId:ISSUER,accounts:[A]})}={}){
 const calls=[];
 const growth=createGrowthEvidence({accountScope:A,provider:'synthetic',model:'synthetic',enabled:()=>true,allowed:key=>key===KEY,executionAuthority:authority,runImpl:async(action,body)=>{calls.push({action,body});return {ok:true};}});
 const scope={batchId:BATCH,sessionId:'synthetic-session',turnId:'synthetic-turn',callId:'synthetic-call',generation:0,toolId:'wechat_file_receive',adapter:EXECUTION_ADAPTER,resourceKey:evidenceKey('synthetic-resource'),observations:[{subjectId:S,sourceId:H('source1'),at:1}],influencedBy:[]};
 return {growth,calls,scope};
}
function reportFor(f){
 let completion;
 const done=executionReporter(event=>{
  if(event.phase==='start')return f.growth.callStarted(KEY,{...f.scope,adapter:event.adapter,resourceKey:event.resourceKey});
  completion=withExecutionContext(event,{batchId:BATCH,turnId:f.scope.turnId});
 },{toolName:'wechat_file_receive',capability:'file_receive',resource:'synthetic-resource'});
 done(fileExecutionResult('wechat_file_receive',{status:'ready',path:'synthetic-only',size:1,id:H('file')}));
 return completion;
}
test('v1 fake callback cannot create successful execution evidence',async()=>{
 const f=fixture();assert.equal(f.growth.callStarted(KEY,{...f.scope,adapter:'local-tool-boundary-v1'}),null);
 assert.equal((await f.growth.completed(KEY,{capability:'file_receive',outcome:'success'})).ignored,true);
 await f.growth.drain();assert.equal(f.calls.filter(x=>x.body.type==='execution').length,0);
});
test('no code-injected producer disables new typed execution evidence',async()=>{
 const f=fixture({authority:null});assert.equal(f.growth.callStarted(KEY,f.scope),null);
 assert.equal((await f.growth.completed(KEY,reportFor(f))).ignored,true);
 await f.growth.drain();assert.equal(f.calls.length,0);
});
test('ordinary v2 data and JSON copies cannot become executor completions',async()=>{
 const f=fixture(),event=reportFor(f);assert.equal(isExecutorCompletion(event),true);
 assert.equal(Object.isFrozen(event),true);assert.equal(Object.isFrozen(event.result),true);
 const copy=JSON.parse(JSON.stringify(event));assert.equal(isExecutorCompletion(copy),false);assert.equal(withExecutionContext(copy,{}),null);
 assert.equal((await f.growth.completed(KEY,copy)).ignored,true);
 assert.equal(f.calls.filter(x=>x.body.type==='execution').length,0);
 assert.equal((await f.growth.completed(KEY,event)).ok,true);await f.growth.drain();
 const submitted=f.calls.filter(x=>x.body.type==='execution');assert.equal(submitted.length,1);
 assert.equal(submitted[0].body.execution.adapter,EXECUTION_ADAPTER);assert.equal(submitted[0].body.executionAttestation.issuerId,ISSUER);
 assert.equal((await f.growth.completed(KEY,event)).ignored,true);
});
test('real adapter completion verifies and produces capability through actual Python RAM store',async()=>{
 const f=fixture(),event=reportFor(f);await f.growth.completed(KEY,event);await f.growth.drain();
 const body=f.calls.find(x=>x.body.type==='execution').body;
 const code=`import json,sys
sys.path.insert(0,sys.argv[1]);sys.path.insert(0,sys.argv[1]+'/tests')
from test_security_revision_memory import SecurityMemoryTests
body=json.load(sys.stdin);t=SecurityMemoryTests();t.setUp()
try:
 t.s.now=lambda:body['observedAt'];t.verifier.now=lambda:body['executionAttestation']['issuedAt']
 t.captured(1);result=t.g.ingest(body)
 selected=t.g.select(t.body(query='你能接收文件吗',logicalId=t.logical(),expectedGeneration=t.gen(),modelKey=body['execution']['modelKey'],toolIds=[body['execution']['toolId']]))
 assert result['ok'] and any(x['predicate']=='capability.file_receive' for x in selected['items'])
 print(json.dumps({'ok':True,'capability':True}))
finally:t.tearDown()
`;
 const child=spawnPythonSync(['-B','-c',code,ROOT],{input:JSON.stringify(body),encoding:'utf8',windowsHide:true,env:{...process.env,PYTHONDONTWRITEBYTECODE:'1'}});
 assert.equal(child.status,0,child.stderr);assert.deepEqual(JSON.parse(child.stdout),{ok:true,capability:true});
});
test('producer configuration requires explicit strong key and account scopes',()=>{
 assert.throws(()=>createExecutionAttester({}),/CONFIGURATION_REQUIRED/);
 assert.throws(()=>createExecutionAttester({secret:Buffer.alloc(8),issuerId:ISSUER,accounts:[A]}),/CONFIGURATION_REQUIRED/);
 const attester=createExecutionAttester({secret:SECRET,issuerId:ISSUER,accounts:[A]});
 assert.throws(()=>attester.attest({accountScope:H('other'),subjectIds:[S],sourceIds:[H('source')],execution:{adapter:EXECUTION_ADAPTER}}),/SCOPE_DENIED/);
});
test('source revoke fences in-flight result before authoritative await',async()=>{
 let resolve,epoch=0;const wait=new Promise(done=>resolve=done),retained=[];
 const control=createSourceRevocationControl({isAllowed:()=>true,invalidate:()=>epoch++,persistRevocation:()=>{},bridge:{revokeSource:()=>wait}});
 const captured=epoch;const request={conversationKey:KEY,subjectId:S,messageId:'synthetic-message',expectedGeneration:0};
 const pending=control.revoke(request);assert.equal(epoch,1);
 if(captured===epoch)retained.push('late output');assert.deepEqual(retained,[]);
 resolve({ok:true,sourceRevoked:true,generation:1});assert.equal((await pending).generation,1);assert.equal(epoch,2);
});
test('commit then local failure is recovered from authority without file or rename',async()=>{
 let committed=0;
 const control=createSourceRevocationControl({isAllowed:()=>true,invalidate(){},persistRevocation:()=>{throw Error('synthetic persistence failed');},bridge:{revokeSource:async()=>{committed=1;return {ok:true,sourceRevoked:true,generation:1};}}});
 await assert.rejects(control.revoke({conversationKey:KEY,subjectId:S,messageId:'synthetic-message',expectedGeneration:0}),/persistence failed/);assert.equal(committed,1);
 const profiles={[KEY]:{sourceGeneration:0}},mappings={[KEY]:'old'},state={profiles,mappings,key:KEY,invalidate(){},retire(){delete mappings[KEY];},persist(){}};
 assert.equal(consumeSourceGeneration(state,{ok:true,generation:1}).retired,true);assert.equal(mappings[KEY],undefined);
 assert.throws(()=>consumeSourceGeneration(state,{ok:true,generation:0}),/REGRESSED/);
});
test('work mode change preserves source fence and discards older session slot',async()=>{
 const profiles={[KEY]:{workMode:'social',generation:8,sourceGenerationFloor:8,sourceGeneration:4,sourceRevocationEpoch:2}},mappings={[KEY]:'social-8'};
 const slots={[KEY]:{assistant:{sessionId:'assistant-2',profile:{generation:2}}}};
 const modes=createWorkModeSlots({profiles,mappings,slots,identity:(_key,generation,mode)=>mode+'-'+generation,persist(){},isBusy:()=>false,release:async()=>{}});
 await modes.select(KEY,'assistant');assert.equal(mappings[KEY],undefined);assert.equal(profiles[KEY].sourceRevocationEpoch,2);assert.equal(profiles[KEY].generation,8);
});
test('request owner claims do not authorize source management',()=>{
 assert.throws(()=>sourceRevokeRequest({conversationKey:KEY,subjectId:S,messageId:'synthetic-message',expectedGeneration:0,owner:true}),/INVALID_REQUEST/);
});

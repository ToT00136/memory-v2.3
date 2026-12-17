import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createWorkingMemory} from '../core/memory/WorkingMemory.mjs';
import {physicalScopeBinding,validBinding,admissionFor,markResidentResult} from '../core/memory/ResidentBinding.mjs';
import {sourceRevokeRequest,sourceStatusRequest} from '../core/memory/SourceRevocation.mjs';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import {makeExtractionContract} from '../core/memory/FactExtraction.mjs';
import {createGrowthEvidence} from '../core/memory/GrowthEvidence.mjs';
import {classifyMemoryWrite} from '../core/memory/WritePolicy.mjs';
import {createExecutionAttester} from '../core/memory/ExecutionAuthority.mjs';
import {activeReaderAccount} from '../platform/scripts/reader-account-state.mjs';
import {EXECUTION_ADAPTER,evidenceKey,executionReporter,webExecutionResult,fileExecutionResult,withExecutionContext} from '../core/memory/ExecutionResult.mjs';
import {createAffectState} from '../core/dialogue/AffectState.mjs';
import {createEmotionExpression} from '../core/dialogue/EmotionExpression.mjs';
const A='a'.repeat(64),S='b'.repeat(64),SRC='c'.repeat(64),C='wechat:private:123',B='d'.repeat(64),T=1800000000000;
const invalid=id=>[['array',[id]],['object',{toString(){throw Error('identity coercion');}}],['boxed',new String(id)],['null',null],['undefined',undefined],['number',123],['boolean',true],['bigint',1n],['symbol',Symbol('id')]];
const observation=(changes={})=>({subjectId:S,sourceId:SRC,subject:'user',text:'我现在学习 Rust',sourceText:'我现在学习 Rust',at:T,...changes});
const fact={id:'opaque-store-fact',subjectId:S,kind:'preference',slot:'study_language',topicKey:'study_language',content:'我现在学习 Rust',status:'current',claimState:'current',hasEvidence:true,archived:false};
const binding=()=>({version:2,needKey:'study_language',managed:false,physicalScopeBinding:physicalScopeBinding(A,C,[S],'study_language'),identityBinding:'e'.repeat(64),storeEpoch:'f'.repeat(64),revision:'1'.repeat(64)});
const config={memory:{enabled:true,chats:{[C]:true},journal:{enabled:false},growth:{enabled:false},emotion:{enabled:false},arbiter:{enabled:false},retrieval:{enabled:true}},wechat:{whitelist:{private:['123'],groups:[]}}};
function bridge(t,...args){
 const accountScope=args.length?args[0]:A;
 const calls=[],value=createMemoryBridge({accountScope,config,isAllowed:()=>true,log:{debug(){}},authorityTransport:async(route,body)=>{
  calls.push({route,body});if(route==='/v1/source-status')return {ok:true,generation:7,revokedSourceIds:[]};
  if(route==='/v1/revoke-source')return {ok:true,generation:8,sourceRevoked:true};
  if(route==='/recall')return {ok:true,generation:7,items:[fact],plan:{action:'recall',intent:'profile'}};
  throw Error('unexpected synthetic route '+route);
 }});t.after(()=>value.dispose());return {value,calls};
}
const invalidRequest=code=>error=>error.message===code&&error.status===400;

test('memory bridge rejects raw account/chat/subject/source types before transport',async t=>{
 for(const field of ['accountScope','chatKey','subjectId','sourceId'])for(const [name,value]of invalid(field==='chatKey'?C:field==='subjectId'?S:field==='sourceId'?SRC:A))await t.test(field+'-'+name,async child=>{
  const f=bridge(child,field==='accountScope'?value:A),key=field==='chatKey'?value:C,obs=observation(field==='subjectId'||field==='sourceId'?{[field]:value}:{});
  const recalled=await f.value.recallTurn(key,[obs],'typed-input');assert.equal(recalled.text,'');assert.equal(f.calls.length,0);
  await assert.rejects(()=>f.value.sourceStatus(key,[obs]),invalidRequest('SOURCE_STATUS_INVALID_REQUEST'));
  await assert.rejects(()=>f.value.revokeSource(key,{subjectId:obs.subjectId,sourceId:obs.sourceId,expectedGeneration:7}),invalidRequest('SOURCE_REVOKE_INVALID_REQUEST'));assert.equal(f.calls.length,0);
 });
});

test('source management rejects malformed raw fields and bodies without lowercase errors',async t=>{
 const f=bridge(t);
 for(const field of ['subjectId','sourceId'])for(const [name,value]of invalid(field==='subjectId'?S:SRC))await t.test(field+'-'+name,async()=>{
  assert.throws(()=>sourceStatusRequest({conversationKey:C,observations:[observation({[field]:value})]}),invalidRequest('SOURCE_STATUS_INVALID_REQUEST'));
  if(field==='subjectId')assert.throws(()=>sourceRevokeRequest({conversationKey:C,subjectId:value,messageId:'opaque-id',expectedGeneration:7}),invalidRequest('SOURCE_REVOKE_INVALID_REQUEST'));
 });
 for(const [,value]of invalid(C)){
  assert.throws(()=>sourceStatusRequest({conversationKey:value,observations:[]}),invalidRequest('SOURCE_STATUS_INVALID_REQUEST'));
  assert.throws(()=>sourceRevokeRequest({conversationKey:value,subjectId:S,messageId:'opaque-id',expectedGeneration:7}),invalidRequest('SOURCE_REVOKE_INVALID_REQUEST'));
 }
 for(const body of [null,[],true,123,'body'])await assert.rejects(()=>f.value.revokeSource(C,body),invalidRequest('SOURCE_REVOKE_INVALID_REQUEST'));
 assert.equal(f.calls.length,0);
 const uppercase=observation({subjectId:S.toUpperCase(),sourceId:SRC.toUpperCase()});assert.equal((await f.value.sourceStatus(C,[uppercase])).ok,true);
 assert.deepEqual(f.calls.at(-1).body.subjectId,S);assert.deepEqual(f.calls.at(-1).body.sourceIds,[SRC]);
 assert.equal((await f.value.revokeSource(C,{...uppercase,expectedGeneration:7})).sourceRevoked,true);
 assert.equal(sourceRevokeRequest({conversationKey:C,subjectId:S.toUpperCase(),messageId:'opaque-id',expectedGeneration:7}).subjectId,S);
 assert.deepEqual(sourceStatusRequest({conversationKey:C,observations:[uppercase]}).observations,[{subjectId:S,sourceId:SRC}]);
 assert.match((await f.value.recallTurn(C,[uppercase],'valid')).text,/Rust/);
});

test('invalid account remains closed with optional shadow channels and malformed readIdentity never becomes a bound view',async t=>{
 for(const [,accountScope]of invalid(A)){
  const b=createMemoryBridge({accountScope,config,isAllowed:()=>true,residency:{enabled:true,shadowChannels:true},authorityTransport:async()=>{throw Error('invalid scope reached authority');},log:{debug(){}}});t.after(()=>b.dispose());
  assert.equal((await b.recallTurn(C,[observation()],'no-account')).text,'');
 }
 for(const [,readIdentity]of invalid(binding().identityBinding)){
  const b=createMemoryBridge({accountScope:A,config,isAllowed:()=>true,residency:{enabled:true},authorityTransport:async()=>({ok:true,generation:7,items:[fact],readIdentity,residentBindings:{study_language:binding()},plan:{action:'recall',intent:'profile'}}),log:{debug(){}}});t.after(()=>b.dispose());
  const view=await b.recallTurn(C,[observation()],'bad-read-identity');assert.equal(view.residency.hit,false);assert.equal('needsFreshRead' in view.residency,false);
 }
});

test('resident bindings and working memory keep raw identity types separate from receipt activity',async t=>{
 for(const [name,value]of invalid(A))await t.test('account-'+name,()=>assert.throws(()=>createWorkingMemory({accountScope:value}),/accountScope/));
 for(const field of ['physicalScopeBinding','identityBinding','storeEpoch','revision'])for(const [name,value]of invalid(binding()[field]))await t.test(field+'-'+name,()=>assert.equal(validBinding({...binding(),[field]:value}),false));
 const result=()=>markResidentResult({generation:7,items:[fact],query:'我现在学习什么语言？',readIdentity:binding().identityBinding,residentBindings:{study_language:binding()}});
 assert.equal(validBinding(binding()),true);assert.equal(validBinding(Object.assign([],binding())),false);assert.ok(admissionFor(result(),A,C,[S],'study_language'));
 for(const [,value]of invalid(S))assert.equal(admissionFor(result(),A,C,[value],'study_language'),null);
 for(const [name,value]of invalid(SRC))await t.test('receipt-'+name,()=>{
  const wm=createWorkingMemory({accountScope:A,now:()=>T,residency:{enabled:true,shadowChannels:true}});
  assert.doesNotThrow(()=>wm.accept({chatKey:C,observations:[observation({sourceId:value})],result:result(),requestId:'bad-source',residencySource:'retrieval',shadowUserOrigin:true}));
  const shadow=wm.shadowSnapshot({chatKey:C,observations:[observation()]});assert.equal(shadow.events.user_rehearsal,0);assert.equal(wm.residentSnapshot({chatKey:C,observations:[observation()]}).turn,0);
 });
 const wm=createWorkingMemory({accountScope:A,now:()=>T,residency:{enabled:true,shadowChannels:true}});wm.accept({chatKey:C,observations:[observation()],result:result(),requestId:'valid-source',residencySource:'retrieval',shadowUserOrigin:true});
 assert.equal(wm.shadowSnapshot({chatKey:C,observations:[observation()]}).events.user_rehearsal,1);assert.equal(wm.residentSnapshot({chatKey:C,observations:[observation()]}).turn,1);
 const selected=wm.shadowSnapshot({chatKey:C,observations:[observation()]}).selection;
 for(const [,value]of invalid(C)){
  assert.equal(wm.residentPlan({chatKey:value,observations:[observation()],query:'我现在学什么语言？'}).eligible,false);
  assert.deepEqual(wm.residentSnapshot({chatKey:value,observations:[observation()]}).entries,[]);
  wm.residentInvalidate({chatKey:value,observations:[observation()]});wm.shadowBeginTurn({chatKey:value,observations:[observation()]});
  assert.equal(wm.residentSnapshot({chatKey:C,observations:[observation()]}).entries.length,1);assert.deepEqual(wm.shadowSnapshot({chatKey:C,observations:[observation()]}).selection,selected);
  assert.throws(()=>physicalScopeBinding(A,value,[S],'study_language'),/invalid resident scope/);
 }
});

test('source rows preserve explicit numeric transport IDs but never coerce member identity objects',()=>{
 const row={sender_id:123,self_id:456,message_id:7,text:'我现在学习 Rust',timestamp:Date.now()};
 const numeric=memoryObservations(C,[row]),string=memoryObservations(C,[{...row,sender_id:'123',message_id:'7'}]);assert.equal(numeric.length,1);assert.equal(numeric[0].sourceId,string[0].sourceId);
 for(const [,value]of invalid(C))assert.deepEqual(memoryObservations(value,[row]),[]);
 for(const [,value]of invalid(S))assert.deepEqual(memoryObservations('wechat:group:123',[{...row,sender_key:value}]),[]);
 for(const value of [[123],{toString(){throw Error('no transport coercion');}},new Number(123),null])assert.deepEqual(memoryObservations(C,[{...row,sender_id:value}]),[]);
 assert.equal(memoryObservations('wechat:group:123',[{...row,sender_key:S.toUpperCase()}])[0].subjectId,S);
 assert.equal(memoryObservations(C,[{...row,message_id:7n}])[0].sourceId,string[0].sourceId);
 assert.deepEqual(memoryObservations(C,[{...row,message_id:[7]}]),[]);
});

test('extraction aliases never manufacture provenance from object-valued identifiers',()=>{
 for(const field of ['subjectId','sourceId'])for(const [,value]of invalid(S)){
  assert.throws(()=>makeExtractionContract({observations:[observation({[field]:value})]}),/MEMORY_EXTRACTION_INVALID_OBSERVATIONS/);
  assert.equal(classifyMemoryWrite([observation({[field]:value})]).write,false);
 }
 assert.equal(classifyMemoryWrite([observation({text:'记住我现在学习 Rust'})]).write,true);
 const contract=makeExtractionContract({observations:[observation()],existingFacts:[]}),out=contract.rebind([{subjectId:'p1',sourceIds:['s1'],content:'literal fact'}]);
 assert.equal(out.invalid,0);assert.equal(out.items[0].subjectId,S);assert.deepEqual(out.items[0].sourceIds,[SRC]);
});

test('emotion state and expression reject non-string scope/source without disabling valid emotion',()=>{
 const scope={accountScope:A,chatKey:C,subjectId:S},affect=createAffectState({now:()=>T}),expression=createEmotionExpression({now:()=>T});
 const observed=affect.observe({...scope,sourceId:SRC,text:'我现在很开心',at:T});assert.equal(observed.accepted,true);
 assert.equal(expression.observe({...scope,sourceId:SRC,observedAt:T,userAffect:observed.state}).accepted,true);
 for(const field of ['accountScope','chatKey','subjectId','sourceId'])for(const [,value]of invalid(field==='chatKey'?C:S)){
  assert.equal(affect.observe({...scope,sourceId:SRC,text:'我现在很开心',at:T,[field]:value}).accepted,false);
  assert.equal(expression.observe({...scope,sourceId:SRC,observedAt:T,userAffect:observed.state,[field]:value}).accepted,false);
 }
});

test('growth rejects malformed hashed identities and keeps verified execution learning usable',async t=>{
 const calls=[],g=createGrowthEvidence({accountScope:A,enabled:()=>true,allowed:()=>true,executionAuthority:{attest:async()=> 'synthetic-attestation'},runImpl:async(action,body)=>{calls.push({action,body});return {ok:true};}});t.after(()=>g.dispose());
 const scope={adapter:EXECUTION_ADAPTER,resourceKey:evidenceKey('synthetic-resource'),batchId:B,sessionId:'opaque-session',turnId:'opaque-turn',callId:'opaque-call',toolId:'web_reader_read',generation:7,observations:[observation()]};
 for(const field of ['resourceKey','batchId','subjectId','sourceId'])for(const [,value]of invalid(S)){
  const bad=field==='subjectId'||field==='sourceId'?{...scope,observations:[observation({[field]:value})]}:{...scope,[field]:value};assert.equal(g.callStarted(C,bad),null);
 }
 for(const field of ['sessionId','turnId','callId'])for(const [,value]of invalid(S))assert.equal(g.callStarted(C,{...scope,[field]:value}),null);
 for(const [,value]of invalid(S))assert.equal((await g.admit(C,[observation({sourceId:value})],B,7)).admitted,false);
 assert.equal((await g.admit(C,[observation()],B,7)).admitted,true);
 assert.equal(g.callStarted(C,{...scope,observations:null}),null);assert.equal(calls.length,0);
 for(const [,value]of invalid(A)){
  const denied=createGrowthEvidence({accountScope:value,enabled:()=>true,allowed:()=>true,runImpl:async()=>{throw Error('invalid account reached runtime');}});
  assert.equal((await denied.select(C,{subjectIds:[S]})).ok,false);denied.dispose();
 }
 for(const [,value]of invalid(S))assert.equal((await g.select(C,{subjectIds:[value]})).error,'growth_invalid_request');
 for(const [,value]of invalid('e'.repeat(64))){const denied=createGrowthEvidence({accountScope:A,logicalId:value,enabled:()=>true,allowed:()=>true,runImpl:async()=>{throw Error('invalid logical scope reached runtime');}});assert.equal((await denied.select(C,{subjectIds:[S]})).ok,false);denied.dispose();}
 let completed;const finish=executionReporter(event=>event.phase==='start'?g.callStarted(C,{...scope,resourceKey:event.resourceKey}):(completed=g.completed(C,withExecutionContext(event,{batchId:B,turnId:scope.turnId}))),{toolName:'web_reader_read',capability:'web_page_text',resource:'synthetic-resource',callId:scope.callId});
 finish(webExecutionResult({text:'synthetic literal result'}));assert.equal((await completed).ok,true);await g.drain();
 assert.ok(calls.some(call=>call.body.type==='user_turn'));assert.ok(calls.some(call=>call.body.type==='execution'));assert.ok(calls.every(call=>call.body.accountScope===A&&call.body.chatKey===C&&call.body.subjectIds[0]===S&&call.body.sourceIds[0]===SRC));
 assert.equal(fileExecutionResult('wechat_file_receive',{status:'ready',path:'synthetic',size:1,id:SRC}).outcome,'success');
 for(const [,value]of invalid(SRC))assert.equal(fileExecutionResult('wechat_file_receive',{status:'ready',path:'synthetic',size:1,id:value}).outcome,'unknown');
});

test('execution producer rejects non-string hashed authority fields before signing',()=>{
 const secret=Buffer.from('synthetic-only-producer-secret-32-bytes'),issuerId='2'.repeat(64);
 for(const [,value]of invalid(A)){
  assert.throws(()=>createExecutionAttester({secret,issuerId:value,accounts:[A]}),/EXPLICIT_EXECUTION_PRODUCER_CONFIGURATION_REQUIRED/);
  assert.throws(()=>createExecutionAttester({secret,issuerId,accounts:[value]}),/EXPLICIT_EXECUTION_PRODUCER_CONFIGURATION_REQUIRED/);
 }
 const attester=createExecutionAttester({secret,issuerId,accounts:[A],now:()=>T}),body={accountScope:A,chatKey:C,logicalId:'3'.repeat(64),batchId:B,subjectIds:[S],sourceIds:[SRC],expectedGeneration:7,observedAt:T,execution:{adapter:EXECUTION_ADAPTER,capability:'web_page_text',outcome:'success',executorId:'5'.repeat(64),executionId:'6'.repeat(64),modelKey:'7'.repeat(64),toolId:evidenceKey('web_reader_read@'+EXECUTION_ADAPTER),independent:true,influencedBy:[],result:{version:2,reason:'completed',scope:'page_text',resourceKey:'4'.repeat(64),sessionKey:'8'.repeat(64),turnKey:'9'.repeat(64),callKey:'a'.repeat(64)}}};
 assert.equal(typeof attester.attest(body).signature,'string');
 for(const field of ['accountScope','chatKey','logicalId','batchId','subjectIds','sourceIds'])for(const [,value]of invalid(A)){
  const bad=field==='subjectIds'||field==='sourceIds'?{...body,[field]:[value]}:{...body,[field]:value};assert.throws(()=>attester.attest(bad),/EXECUTION_PRODUCER_SCOPE_DENIED/);
 }
});

test('active reader identity rejects malformed JSON scalars instead of falling into legacy identity',()=>{
 const root=path.resolve(import.meta.dirname,'../__ram_reader_account'),file=path.join(root,'state/weflow/active-account.json'),exists=fs.existsSync,read=fs.readFileSync;let value;
 fs.existsSync=target=>target===file?true:exists(target);fs.readFileSync=(target,...args)=>target===file?JSON.stringify(value):read(target,...args);
 try{
  for(const id of [[A],{value:A},null,123,true]){value={id,legacyId:'5'.repeat(64)};assert.throws(()=>activeReaderAccount(root),/READER_ACCOUNT_STATE_INVALID/);}
  for(const invalidBody of [[],null,123]){value=invalidBody;assert.throws(()=>activeReaderAccount(root),/READER_ACCOUNT_STATE_INVALID/);}
  value={id:A,legacyId:''};assert.deepEqual(activeReaderAccount(root),value);value={legacyId:A};assert.deepEqual(activeReaderAccount(root),{id:'',legacyId:A});
 }finally{fs.existsSync=exists;fs.readFileSync=read;}
});

import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import {sourceRevokeRequest} from '../core/memory/SourceRevocation.mjs';
import {createGrowthEvidence} from '../core/memory/GrowthEvidence.mjs';
import {EXECUTION_ADAPTER,executionReporter,withExecutionContext,webExecutionResult} from '../core/memory/ExecutionResult.mjs';

const A='a'.repeat(64),S='b'.repeat(64),SRC='c'.repeat(64),OTHER='d'.repeat(64),BASIS='e'.repeat(64),CHAT='wechat:private:600026';
const CONTENT='用户喜欢游泳运动',GUIDANCE='回答前核对游泳来源。';
const fact={id:'self:shared-source-fact',perspective:'self',subjectId:S,subject:'fixture',kind:'preference',slot:'hobby',content:CONTENT,status:'current',claimState:'current',hasEvidence:true};
const reflection={id:'reflection:self:shared-source',subjectId:S,perspective:'self',kind:'reflection',status:'admitted',evidence:false,content:GUIDANCE,provenance:{basis:BASIS,generator:'source-discipline-v1',memoryIds:[fact.id],sourceIds:[SRC]}};
const observations=[{subjectId:S,subject:'fixture',sourceId:OTHER,role:'user',text:'我的爱好是什么？',sourceText:'我的爱好是什么？',at:Date.now()}];
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const settings={memory:{enabled:true,journal:{enabled:false},retrieval:{enabled:true,evidenceLimit:0,evidenceChars:0},arbiter:{enabled:false},growth:{enabled:false}},wechat:{whitelist:{private:['600026']}}};

function fixture(t,{transport,config=settings}={}){
 const calls=[];let generation=7,revoked=false;
 const bridge=createMemoryBridge({accountScope:A,config,channelConsumption:{enabled:true},log:{debug(){}},authorityTransport:async(route,body)=>{
  calls.push({route,body:structuredClone(body)});
  if(transport){const result=await transport(route,body);if(result!==undefined)return result;}
  if(route==='/recall')return {ok:true,generation,items:revoked?[]:[structuredClone(fact)],reflections:revoked?[]:[structuredClone(reflection)]};
  if(route==='/reflection/revalidate')return {ok:true,generation,items:revoked?[]:[structuredClone(reflection)]};
  if(route==='/v1/revoke-source'){revoked=true;generation++;return {ok:true,sourceRevoked:true,generation};}
  if(route==='/v1/source-status')return {ok:true,generation,revokedSourceIds:revoked?[SRC]:[]};
  throw Error('unexpected offline route '+route);
 }});
 t.after(()=>bridge.dispose());
 return {bridge,calls,ask:(id,obs=observations)=>bridge.recallTurn(CHAT,obs,id),revoke:()=>bridge.revokeSource(CHAT,{subjectId:S,sourceId:SRC,expectedGeneration:generation})};
}

test('one raw transport message keeps its canonical source ID in every perspective',()=>{
 const raw={sender_id:'600026',message_id:'90071992547409930001',text:'我喜欢游泳运动。',timestamp:Date.now()};
 const rows=['self','user','third-person','hypothetical'].map(perspective=>memoryObservations(CHAT,[{...raw,perspective}],{includeSourceText:true})[0]);
 assert.equal(new Set(rows.map(row=>row.sourceId)).size,1);
 assert.ok(rows.every(row=>row.originalText===raw.text));
 assert.equal(sourceRevokeRequest({conversationKey:CHAT,subjectId:rows[0].subjectId,messageId:raw.message_id,expectedGeneration:0}).sourceId,rows[0].sourceId);
});

test('raw revocation immediately erases every retained context and working channel before authority returns',async t=>{
 const entered=deferred(),release=deferred();
 const f=fixture(t,{transport:async route=>{if(route==='/v1/revoke-source'){entered.resolve();await release.promise;return {ok:true,sourceRevoked:true,generation:8};}}});
 const input=[{...observations[0],sourceId:SRC,text:'我喜欢游泳运动。',sourceText:'我喜欢游泳运动。'}];
 const states=[await f.ask('one',input),await f.ask('two',input)];
 assert.ok(states.every(state=>state.text.includes(CONTENT)&&state.text.includes(GUIDANCE)));
 assert.ok(states.every(state=>state.sourceRecords.length===1&&state.writePolicy.observations.length===1));
 assert.ok(f.bridge.shadowSnapshot({chatKey:CHAT,subjectId:S}).channels.fact.length);
 const pending=f.revoke();await entered.promise;
 for(const state of states){
  assert.equal(state.text,'');assert.equal(state.staleAfterRecall,true);assert.deepEqual(state.items,[]);
  assert.deepEqual(state.reflection,{baseText:'',items:[]});assert.deepEqual(state.sourceRecords,[]);
  assert.equal(JSON.stringify(state).includes(CONTENT),false);assert.equal(JSON.stringify(state).includes(GUIDANCE),false);
  assert.equal(f.bridge.scheduleExtract(CHAT,observations,'reply','old',state),false);
 }
 assert.deepEqual(f.bridge.shadowSnapshot({chatKey:CHAT,subjectId:S}).channels.fact,[]);
 release.resolve();await pending;
});

test('discovering a source revoked by another process retires cached context',async t=>{
 const f=fixture(t,{transport:async route=>route==='/v1/source-status'?{ok:true,generation:8,revokedSourceIds:[SRC]}:undefined});
 const state=await f.ask('before-status');assert.match(state.text,/游泳/);
 assert.deepEqual((await f.bridge.sourceStatus(CHAT,[{subjectId:S,sourceId:SRC}])).revokedSourceIds,[SRC]);
 assert.equal(state.text,'');assert.equal(JSON.stringify(state).includes(CONTENT),false);
 assert.deepEqual(f.bridge.shadowSnapshot({chatKey:CHAT,subjectId:S}).channels.fact,[]);
});

test('source revocation during admission cannot refill working memory from an obsolete response',async t=>{
 const entered=deferred(),release=deferred();
 const config={...settings,memory:{...settings.memory,inertia:{enabled:true}}};
 const f=fixture(t,{config,transport:async(route,body)=>{
  if(route==='/inertia/admit'){entered.resolve();await release.promise;return {ok:true,enabled:true,generation:7,items:body.memoryIds.map(memoryId=>({memoryId,allowed:true,generation:7,evidence:false,memoryBasis:BASIS,sourceIds:[SRC]}))};}
 }});
 const pending=f.ask('admission-race');await entered.promise;await f.revoke();release.resolve();
 const state=await pending;assert.equal(state.text,'');
 assert.deepEqual(f.bridge.shadowSnapshot({chatKey:CHAT,subjectId:S}).channels.fact,[]);
 assert.equal(f.calls.some(call=>call.route==='/reflection/revalidate'),false);
});

test('fresh recall after revocation uses the surviving source interpretation without obsolete guidance',async t=>{
 let revoked=false;
 const survivor={...fact,content:'用户喜欢户外运动',confidence:.55,sourceCount:1,sourceIds:[OTHER]};
 const f=fixture(t,{transport:async route=>{
  if(route==='/v1/revoke-source'){revoked=true;return {ok:true,sourceRevoked:true,generation:8};}
  if(route==='/recall'&&revoked)return {ok:true,generation:8,items:[survivor],reflections:[]};
 }});
 const old=await f.ask('before');await f.revoke();const fresh=await f.ask('after');
 assert.equal(old.text,'');assert.match(fresh.text,/户外运动/);assert.doesNotMatch(fresh.text,/游泳/);
 assert.equal(fresh.reflection,undefined);assert.equal(JSON.stringify(fresh).includes(GUIDANCE),false);
 assert.deepEqual(fresh.contextItemIds,[fact.id]);
});

test('late growth revalidation cannot restore revoked context or derived text',async t=>{
 const entered=deferred(),release=deferred();
 const item={id:BASIS,version:1,subjectId:S,logicalId:'',family:'user',state:'context_supported',content:'游泳相关的背景认识',evidence:[{eventId:BASIS,sourceId:SRC}]};
 const config={...settings,memory:{...settings.memory,growth:{enabled:true}}};
 const f=fixture(t,{config,transport:async(route,body)=>{
  if(route==='/growth/facts_assess')return {ok:true,generation:7,allowedMemoryIds:[fact.id]};
  if(route==='/growth/facts_validate')return {ok:true,generation:7,items:[fact]};
  if(route==='/growth/select')return {ok:true,generation:7,revision:1,items:[item]};
  if(route==='/growth/revalidate'){entered.resolve();await release.promise;return {ok:true,generation:7,revision:1,items:[item]};}
 }});
 const state=await f.ask('growth');assert.match(state.text,/游泳相关的背景认识/);
 const pending=f.bridge.revalidateGrowth(CHAT,state);await entered.promise;await f.revoke();release.resolve();await pending;
 assert.equal(state.text,'');assert.equal(state.staleAfterRecall,true);
 assert.equal(JSON.stringify(state).includes('游泳'),false);assert.deepEqual(state.growth.items,[]);
});

test('retained context budget scrubs evicted views and disposal clears the remaining views',async t=>{
 const f=fixture(t),states=[];
 for(let i=0;i<65;i++)states.push(await f.ask('retained-'+i));
 assert.equal(states[0].text,'');assert.equal(states[0].staleAfterRecall,true);
 assert.equal(states[0].residency,undefined);assert.equal(JSON.stringify(states[0]).includes(CONTENT),false);
 assert.match(states.at(-1).text,/游泳/);
 f.bridge.dispose();
 assert.ok(states.every(state=>state.text===''&&!JSON.stringify(state).includes(CONTENT)));
});

test('a source status response started before revocation cannot declare the old source current',async t=>{
 const entered=deferred(),release=deferred();
 const f=fixture(t,{transport:async route=>{
  if(route==='/v1/source-status'){entered.resolve();await release.promise;return {ok:true,generation:7,revokedSourceIds:[]};}
 }});
 const pending=f.bridge.sourceStatus(CHAT,[{subjectId:S,sourceId:SRC}]);await entered.promise;
 await f.revoke();release.resolve();await assert.rejects(pending,/SOURCE_STATUS_UNAVAILABLE/);
});

test('source invalidation cancels queued growth payloads and fences running growth responses',async t=>{
 const entered=deferred(),release=deferred(),calls=[];
 const growth=createGrowthEvidence({accountScope:A,enabled:()=>true,allowed:()=>true,runImpl:async(action,body)=>{
  calls.push({action,body});if(body.query==='first'){entered.resolve();await release.promise;}
  return {ok:true,items:[{content:body.query}]};
 }});t.after(()=>growth.dispose());
 const running=growth.select(CHAT,{query:'first'});await entered.promise;
 const queued=growth.select(CHAT,{query:'revoked queued content'});
 growth.invalidate(CHAT);release.resolve();
 assert.equal((await running).stale,true);assert.equal((await queued).ok,false);
 assert.equal(calls.some(call=>call.body.query==='revoked queued content'),false);
 const current=await growth.select(CHAT,{query:'fresh'});assert.equal(current.ok,true);
 assert.deepEqual(current.items,[{content:'fresh'}]);await growth.drain();assert.equal(growth.pending,0);
});

test('revocation while execution attestation is pending prevents old-source growth ingestion',async t=>{
 const entered=deferred(),release=deferred(),calls=[];
 const growth=createGrowthEvidence({accountScope:A,enabled:()=>true,allowed:()=>true,
  executionAuthority:{attest:async()=>{entered.resolve();await release.promise;return 'synthetic-attestation';}},
  runImpl:async(action,body)=>{calls.push({action,body});return {ok:true};}
 });t.after(()=>growth.dispose());
 const batchId=BASIS,turnId='synthetic-turn';let completed;
 const finish=executionReporter(event=>event.phase==='start'
  ?growth.callStarted(CHAT,{sessionId:'synthetic-session',turnId,callId:'synthetic-call',batchId,generation:7,toolId:event.toolName,adapter:EXECUTION_ADAPTER,resourceKey:event.resourceKey,observations:[{subjectId:S,sourceId:SRC,at:Date.now()}]})
  :(completed=growth.completed(CHAT,withExecutionContext(event,{batchId,turnId}))),
  {toolName:'web_reader_read',capability:'web_page_text',resource:'synthetic-resource'});
 finish(webExecutionResult({text:'synthetic tool result'}));await entered.promise;
 growth.invalidate(CHAT);release.resolve();assert.equal((await completed).stale,true);await growth.drain();
 assert.equal(calls.some(call=>call.body.type==='execution'),false);
});

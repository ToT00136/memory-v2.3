import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {syncInstructionSlot,retireInstructionSlot,renewInstructionSlot} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';

const A='a'.repeat(64),S='b'.repeat(64),SRC='c'.repeat(64),BASIS='d'.repeat(64),C='wechat:private:600008';
const fact={id:'public-gate-fact',subjectId:S,subject:'fixture',kind:'event',content:'用户喜欢咖啡',status:'current',claimState:'current',hasEvidence:true};
const observe=(text='我喜欢咖啡。',source=SRC,subject=S)=>[{subjectId:subject,subject:'fixture',sourceId:source,text,sourceText:text,at:1800000000000,role:'user'}];
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {resolve,promise};};
const publicDecision=(extra={})=>({memoryId:fact.id,allowed:true,generation:0,evidence:false,memoryBasis:BASIS,sourceIds:[SRC],...extra});
const admitted=(items=[publicDecision()])=>({ok:true,enabled:true,generation:0,stale:false,items});

function fixture(t,{inertia=true,transport}={}){
 const calls=[],config={memory:{enabled:true,timeoutMs:2000,journal:{enabled:false},arbiter:{enabled:false},growth:{enabled:false},gestalt:{enabled:false},inertia:{enabled:inertia},retrieval:{enabled:true,evidenceLimit:0,evidenceChars:0}},wechat:{whitelist:{private:['600008']}}};
 const bridge=createMemoryBridge({accountScope:A,config,log:{debug(){}},authorityTransport:async(route,body)=>{
  calls.push({route,body:structuredClone(body)});
  if(transport){const handled=await transport(route,body);if(handled!==undefined)return handled;}
  if(route==='/recall')return {ok:true,generation:0,items:[structuredClone(fact)]};
  if(route==='/inertia/admit')return admitted();
  if(route==='/inertia/record')return {ok:true,recorded:1};
  throw Error('Unexpected synthetic route '+route);
 }});
 t.after(()=>bridge.dispose());
 return {bridge,calls,ask:(batch='batch',observations=observe())=>bridge.recallTurn(C,observations,batch)};
}

for(const [name,decision] of [
 ['wrong item generation',publicDecision({generation:1})],
 ['fact-like evidence flag',publicDecision({evidence:true})],
 ['missing basis',publicDecision({memoryBasis:undefined})],
 ['missing user support references',publicDecision({sourceIds:[]})],
])test('malformed public admission fails closed: '+name,async t=>{
 const f=fixture(t,{transport:async route=>route==='/inertia/admit'?admitted([decision]):undefined});
 const state=await f.ask();assert.doesNotMatch(state.text,/用户喜欢咖啡/);assert.deepEqual(state.items,[]);
});

test('ambiguous duplicate admission decisions fail closed',async t=>{
 const f=fixture(t,{transport:async route=>route==='/inertia/admit'?admitted([publicDecision(),publicDecision({memoryBasis:'e'.repeat(64)})]):undefined});
 const state=await f.ask();assert.doesNotMatch(state.text,/用户喜欢咖啡/);
});

test('failed public revalidation retires text, evidence and IDs permanently for that view',async t=>{
 let checks=0;
 const f=fixture(t,{transport:async route=>{
  if(route==='/inertia/admit'&&++checks===2)throw Error('synthetic unavailable');
 }}),state=await f.ask();assert.match(state.text,/用户喜欢咖啡/);
 await f.bridge.revalidateCognition(C,state);
 assert.equal(state.text,'');assert.deepEqual(state.items,[]);assert.deepEqual(state.evidence,[]);assert.deepEqual(state.contextItemIds,[]);
 await f.bridge.revalidateCognition(C,state);
 assert.equal(state.text,'');assert.equal(checks,2,'a retired cached view cannot restore its old base');
});

test('a copied context has no public admission authority',async t=>{
 const f=fixture(t),state=await f.ask(),copy=structuredClone(state);
 await f.bridge.revalidateCognition(C,copy);
 assert.equal(copy.text,'');assert.deepEqual(copy.items,[]);assert.match(state.text,/用户喜欢咖啡/);
});

for(const mutation of ['source_epoch','new_request'])test('late revalidation cannot restore stale context after '+mutation,async t=>{
 const entered=deferred(),release=deferred();let checks=0;
 const f=fixture(t,{transport:async route=>{if(route==='/inertia/admit'&&++checks===2){entered.resolve();await release.promise;return admitted();}}});
 t.after(()=>release.resolve());
 const state=await f.ask('old'),checking=f.bridge.revalidateCognition(C,state);await entered.promise;
 assert.equal(state.text,'','old text is retired before awaiting authority');
 let latest;
 if(mutation==='source_epoch')f.bridge.invalidateSourceState(C);
 else latest=await f.ask('new',observe('我喜欢咖啡。','e'.repeat(64)));
 release.resolve();await checking;assert.equal(state.text,'');
 if(latest)assert.match(latest.text,/用户喜欢咖啡/);
});

test('current user corrections are passed with subject binding to fresh authority admission',async t=>{
 const other='f'.repeat(64),f=fixture(t,{transport:async(route,body)=>{
  if(route==='/inertia/admit'){
   const corrections=body.observations.filter(row=>row.subjectId===S&&row.role==='user'&&row.text==='我不喜欢咖啡了。');
   return admitted(corrections.length?[]:[publicDecision()]);
  }
 }});
 const otherCorrection=await f.ask('other',observe('我不喜欢咖啡了。',SRC,other));
 assert.doesNotMatch(otherCorrection.text,/用户喜欢咖啡/,'scope filtering also excludes another member fact');
 const corrected=await f.ask('own',observe('我不喜欢咖啡了。'));
 assert.doesNotMatch(corrected.text,/用户喜欢咖啡/);
 const call=f.calls.findLast(row=>row.route==='/inertia/admit');
 assert.deepEqual(call.body.observations,[{subjectId:S,role:'user',text:'我不喜欢咖啡了。'}]);
 assert.equal(call.body.expectedGeneration,0);assert.equal(call.body.accountScope,A);assert.equal(call.body.chatKey,C);
});

test('disabled inertia retains the previous ordinary context without gate requests',async t=>{
 const f=fixture(t,{inertia:false}),state=await f.ask();assert.match(state.text,/用户喜欢咖啡/);
 assert.ok(!f.calls.some(row=>row.route.startsWith('/inertia/')));assert.equal(state.cognition,undefined);
});

function nativeRetry(bridge,state){
 const source=fs.readFileSync(new URL('../platform/packages/dsh-social-bridge-plugin/native-context.mjs',import.meta.url),'utf8');
 const start=source.indexOf("ctx.on('agent/request'"),end=source.indexOf('\n  },{global:true});',start);
 const callback=source.slice(source.indexOf(',',start)+1,end)+'\n  }';
 const sid='public-native-retry',old={batchId:'old',memoryRecallDone:true,memoryRecall:state,memoryObservations:observe()},pending=new Map([[sid,old]]),profiles={[C]:{workMode:'social'}};
 const events=[],nodes=[],session={id:sid,surface:{nodes},snapshotEvents:()=>events,append(type,data,options={}){
  const seq=events.length+1;events.push({seq,type,data});const op=options.surfaceOp;
  if(op==='append')nodes.push(seq);
  else if(op?.op==='replace'){const index=nodes.findIndex(n=>n>=op.startSeq);for(const n of [...nodes])if(n>=op.startSeq&&n<=op.endSeq)nodes.splice(nodes.indexOf(n),1);nodes.splice(index<0?nodes.length:index,0,seq);}
  return {seq,type,data};
 }};
 const createUserMessage=data=>({role:'user',...data}),messages=[];
 syncInstructionSlot(session,createUserMessage,'long-term-memory',state.text,messages);old.residentAdmissionRef=new WeakRef(messages);
 const env={keyFor:()=>C,profiles,pending,memoryBridge:bridge,createUserMessage,syncInstructionSlot,retireInstructionSlot,renewInstructionSlot,staged:new Set(),reconcilePersona(){},contextState:()=>({initialized:true}),syncExtensions:async()=>{},log:{warn(){}},taskFault:code=>Object.assign(Error(code),{code})};
 const run=vm.runInNewContext('('+callback+')',env),agent={session};
 return {pending,old,profiles,run:()=>run({agent},async()=>({})),active:()=>nodes.map(seq=>events.find(e=>e.seq===seq)).filter(e=>e?.data?.source?.socialInstructionSlot==='long-term-memory'&&!e.data.source.socialInstructionRetired).flatMap(e=>e.data.content).map(b=>b.text??'').join('')};
}

for(const change of ['batch','source_revision'])test('actual native retry rejects context replaced while public admission awaits: '+change,async t=>{
 const entered=deferred(),release=deferred();let checks=0;
 const f=fixture(t,{transport:async route=>{if(route==='/inertia/admit'&&++checks===2){entered.resolve();await release.promise;return admitted();}}});
 t.after(()=>release.resolve());const state=await f.ask(),host=nativeRetry(f.bridge,state),running=host.run();await entered.promise;
 assert.equal(host.active(),'','the session slot retires before authority read');
 if(change==='batch')host.pending.set('public-native-retry',{batchId:'new',memoryRecallDone:false,memoryObservations:observe('现在换个问题。')});
 else host.profiles[C].sourceRevocationEpoch=1;
 release.resolve();await assert.rejects(running,{code:'SOURCE_REVOKED'});assert.equal(host.active(),'');
});

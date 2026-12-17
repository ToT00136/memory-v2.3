import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const A='a'.repeat(64), S='b'.repeat(64), SRC='c'.repeat(64), CHAT='wechat:private:600006';
const observations=[{subjectId:S,subject:'fixture',sourceId:SRC,text:'我的爱好是什么？',sourceText:'我的爱好是什么？',at:1800000000000,role:'user'}];
const fact={id:'synthetic-fact',subjectId:S,subject:'fixture',kind:'preference',slot:'hobby',content:'用户的爱好是游泳',status:'current',claimState:'current',hasEvidence:true,sourceIds:[SRC]};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {resolve,promise};};
function fixture(t,{holdInertia=false}={}){
 const calls=[],entered=deferred(),release=deferred();
 const config={memory:{enabled:true,journal:{enabled:false},retrieval:{enabled:true,evidenceLimit:0,evidenceChars:0},arbiter:{enabled:false},growth:{enabled:false},inertia:{enabled:true},gestalt:{enabled:true}},wechat:{whitelist:{private:['600006']}}};
 const bridge=createMemoryBridge({accountScope:A,config,log:{debug(){}},
  extractImpl:async()=>({items:[]}),
  authorityTransport:async(route,body)=>{
   calls.push({route,body:structuredClone(body)});
   if(route==='/recall')return {ok:true,generation:7,items:[structuredClone(fact)]};
   if(route==='/inertia/admit')return {ok:true,enabled:true,generation:7,items:[{memoryId:fact.id,allowed:true,generation:7,evidence:false,memoryBasis:'d'.repeat(64),sourceIds:[SRC]}]};
   if(route==='/inertia/record'){
    entered.resolve();if(holdInertia)await release.promise;
    return {ok:true,recorded:1};
   }
   if(route==='/gestalt/complete')return {ok:true,gestalt:{status:'hypothesis'}};
   throw Error('unexpected synthetic route '+route);
  }});
 t.after(()=>{release.resolve();bridge.dispose();});
 return {bridge,calls,entered,release,ask:(input=observations)=>bridge.recallTurn(CHAT,input,'synthetic-batch')};
}

for(const role of [undefined,'unknown','assistant','third-party','system']){
 test('non-user observation earns no inertia signals: '+String(role),async t=>{
  const f=fixture(t),input=observations.map(o=>({...o,role}));
  const state=await f.ask(input);await tick();
  assert.deepEqual(state.diagnostics.injectedIds,[fact.id]);
  f.bridge.scheduleExtract(CHAT,input,'synthetic assistant output','synthetic-batch',state);
  await tick();
  assert.equal(f.calls.filter(x=>x.route==='/inertia/record').length,0);
 });
}

test('first recall admits user-supported memory before any reinforcement',async t=>{
 const f=fixture(t),state=await f.ask();await tick();
 assert.deepEqual(state.diagnostics.injectedIds,[fact.id]);
 const admission=f.calls.findIndex(x=>x.route==='/inertia/admit');
 const reinforcement=f.calls.findIndex(x=>x.route==='/inertia/record');
 assert.ok(admission>=0&&reinforcement>admission);
});

test('foreground repairs precede recall signals and empty hypotheses stay out of context',async t=>{
 const f=fixture(t);const state=await f.ask();await tick();
 assert.deepEqual(state.diagnostics.injectedIds,[fact.id]);
 const signals=f.calls.filter(x=>['/inertia/record','/gestalt/complete'].includes(x.route));
 assert.deepEqual(signals.map(x=>x.route),['/gestalt/complete','/inertia/record']);
 for(const {body} of signals){assert.equal(body.expectedGeneration,7);assert.equal(body.accountScope,A);assert.equal(body.chatKey,CHAT);}
 assert.deepEqual(signals[1].body.items,[{memoryId:fact.id,subjectId:S,perspective:'self',signal:'recall'}]);
 assert.equal(signals[0].body.memoryId,fact.id);
 assert.doesNotMatch(state.text,/hypothesis/);
});

for(const action of ['invalidate','dispose']){
 test(action+' while inertia is in flight suppresses output signals after the foreground repair',async t=>{
  const f=fixture(t,{holdInertia:true});const state=await f.ask();await f.entered.promise;
  if(action==='dispose')f.bridge.dispose();else f.bridge.invalidateSourceState(CHAT);
  f.release.resolve();await tick();
  f.bridge.scheduleExtract(CHAT,observations,'synthetic assistant output','synthetic-batch',state);
  await tick();
  assert.equal(f.calls.filter(x=>x.route==='/inertia/record').length,1);
  assert.equal(f.calls.filter(x=>x.route==='/gestalt/complete').length,1);
  assert.equal(f.calls.filter(x=>x.route==='/remember').length,0);
 });
}

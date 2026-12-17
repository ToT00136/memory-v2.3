// Ordinary synthetic functionality only: RAM transports, no SDK/model/listener.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryCandidateRequest} from '../core/memory/MemoryCandidates.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createMemoryBridge as baselineBridge} from './fixtures/memory-candidate-baseline/core/memory/MemoryRecall.mjs';
const A='a'.repeat(64),S='b'.repeat(64),SRC='c'.repeat(64),CHAT='wechat:private:501';
const cfg={memory:{enabled:true,chats:{[CHAT]:true,'wechat:private:502':true},minCharsToExtract:100,emotion:{enabled:false},journal:{enabled:false},arbiter:{enabled:false},growth:{enabled:false},wormhole:{enabled:true,limit:2},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0}},wechat:{whitelist:{private:['501','502'],groups:[]}}};
const obs=(sid=S)=>[{subjectId:sid,subject:'虚构用户',sourceId:SRC,text:'我的爱好是什么？',sourceText:'我的爱好是什么？',at:1790000000000}];
const row=(id='fact-1',extra={})=>({id,subjectId:S,subject:'虚构用户',kind:'preference',slot:'hobby',content:'用户的爱好是游泳',status:'current',claimState:'current',hasEvidence:true,sourceIds:[SRC],src:['fts','rerank'],...extra});
const response=(items=[row()],extra={})=>({ok:true,generation:7,items,plan:{action:'recall',intent:'profile'},...extra});
function fixture(t,{factory=createMemoryBridge,result=response(),onTrace,config=cfg,transport}={}){
 const calls=[];const bridge=factory({accountScope:A,config,isAllowed:()=>true,log:{debug(){}},onMemoryRequestTrace:onTrace,authorityTransport:async(route,body,options)=>{calls.push([route,structuredClone(body)]);return transport?transport(route,body,options):structuredClone(result);}});
 t.after(()=>bridge.dispose());return {bridge,calls,ask:(batch='batch-1',input=obs(),chat=CHAT)=>bridge.recallTurn(chat,input,batch)};
}
test('one entry keeps original identity/order, mixed provenance, dedup and cap',()=>{
 const a=row(),duplicate=row('same-text'),b=row('association',{content:'用户也喜欢陶艺',retrievalSource:'association'}),c=row('last',{content:'用户还喜欢阅读'});
 const q=createMemoryCandidateRequest({scope:{accountScope:A,chatKey:CHAT,subjectIds:[S]}});
 const chosen=q.select({items:[a,duplicate,b,c],limit:2,accept:()=>true,identityKey:x=>x.content});
 assert.deepEqual(chosen,[a,b]);assert.equal(chosen[0],a);const trace=q.finish({generation:7});
 assert.equal(trace.steps[0].counts.inputCount,4);assert.deepEqual(trace.steps[0].reasons,{duplicate:1,candidate_limit:1});
 assert.equal(trace.steps[1].references[1].origin,'association');assert.deepEqual(trace.steps[1].references[0].sources.ids,[SRC]);
});
test('unknown and observed-zero sources/evidence remain distinct without copying bodies',()=>{
 const q=createMemoryCandidateRequest();q.observe('selected',{items:[row('unknown',{sourceIds:undefined,content:'RAW_FACT_SECRET',prompt:'RAW_PROMPT_SECRET'}),row('zero',{sourceIds:[],evidence:[]}),row('versioned',{memoryVersion:3,claimVersion:'claim-2'})]});
 const s=q.finish();assert.equal(s.steps[0].references[0].sources.status,'unknown');assert.equal(s.steps[0].references[0].sources.ids,null);
 assert.deepEqual(s.steps[0].references[1].sources,{status:'observed',ids:[],truncated:false});assert.equal(s.steps[0].references[1].evidence.status,'observed');
 assert.equal(s.steps[0].references[2].versions.memory,3);assert.equal(s.steps[0].references[0].versions.memory,null);
 assert.doesNotMatch(JSON.stringify(s),/RAW_|content|prompt|arguments|signature|token/);
});
test('bounded trace explicitly truncates and closes once with deep immutable output',()=>{
 let calls=0;const q=createMemoryCandidateRequest({maxRefs:1,maxSteps:2,onTrace:()=>calls++});q.select({items:[row(),row('two')],limit:2});q.observe('later',{items:[]});
 const result=q.finish();assert.equal(result.traceTruncated,true);assert.equal(result.steps.length,2);assert.equal(result.steps[0].refsTruncated,true);
 assert.ok(Object.isFrozen(result.steps[0].references[0].sources));assert.equal(calls,1);assert.equal(q.finish(),null);assert.throws(()=>q.select({items:[]}),/CLOSED/);assert.throws(()=>q.observe('later'),/CLOSED/);
});
test('missing batch observations do not fabricate observed-zero input counts',()=>{
 const q=createMemoryCandidateRequest();q.select({items:undefined});const step=q.finish().steps[0];assert.equal(step.status,'unknown');assert.equal(step.references,null);assert.deepEqual(step.counts,{});
});
test('one evidence witness preserves multiple memory refs and explicit partial/truncated metadata',()=>{
 const q=createMemoryCandidateRequest();q.observe('evidence',{items:[{memoryIds:['a','b'],sourceId:SRC,text:'not copied'}, {memoryIds:Array.from({length:20},(_,i)=>'m'+i),sourceIds:[null]}, {sourceIds:[]}]});
 const trace=q.finish(),refs=trace.steps[0].references;assert.deepEqual(refs[0].memoryIds,['a','b']);assert.equal(refs[0].memoryIdsStatus,'observed');assert.deepEqual(refs[0].sources.ids,[SRC]);
 assert.equal(refs[1].memoryIds.length,16);assert.equal(refs[1].memoryIdsTruncated,true);assert.equal(refs[1].sources.status,'partial');assert.equal(refs[1].sources.invalidCount,1);assert.equal(refs[2].sources.status,'observed');assert.equal(trace.traceTruncated,true);assert.doesNotMatch(JSON.stringify(trace),/not copied/);
});
test('real bridge preserves complete baseline response and calls with/without observer',async t=>{
 const traces=[],items=[row(),row('duplicate'),row('assoc',{content:'用户还在练陶艺',retrievalSource:'association',src:['association','fts']}),row('other',{subjectId:'d'.repeat(64),content:'其他成员资料'})];
 const old=fixture(t,{factory:baselineBridge,result:response(items)}),off=fixture(t,{result:response(items)}),on=fixture(t,{result:response(items),onTrace:x=>traces.push(x)});
 const expected=await old.ask(),without=await off.ask(),actual=await on.ask();assert.deepEqual(without,expected);assert.deepEqual(actual,expected);assert.deepEqual(on.calls,old.calls);assert.deepEqual(off.calls,old.calls);
 assert.equal(traces.length,1);assert.equal(traces[0].outcome,'completed');assert.equal('requestTrace'in actual,false);
 assert.deepEqual(traces[0].steps.find(x=>x.stage==='rendered').references.map(x=>x.memoryId),actual.diagnostics.injectedIds);
 assert.ok(traces[0].steps.some(x=>x.stage==='selected'&&x.references.some(y=>y.origin==='association')));
 assert.doesNotMatch(JSON.stringify(traces[0]),/用户|游泳|我的爱好|其他成员资料/);assert.equal(actual.candidateCount,2);
});
test('observer exceptions and rejected promises do not alter public recall',async t=>{
 const old=fixture(t,{factory:baselineBridge}),throwing=fixture(t,{onTrace(){throw Error('observer-only');}}),rejecting=fixture(t,{onTrace:()=>Promise.reject(Error('observer-only'))});
 const expected=await old.ask();assert.deepEqual(await throwing.ask(),expected);assert.deepEqual(await rejecting.ask(),expected);await Promise.resolve();
});
test('skip, stale and transport failure finish with distinct non-success states',async t=>{
 for(const [kind,options,input]of [['skip',{},[]],['stale',{result:response([row()],{stale:true})},obs()],['failed',{transport(){throw Error('ordinary simulated transport error');}},obs()]]){
  const traces=[],f=fixture(t,{...options,onTrace:x=>traces.push(x)});const state=await f.ask(kind,input);assert.equal(state.text,'');assert.equal(traces.length,1);
  assert.equal(traces[0].outcome,kind==='skip'?'skipped':kind);assert.ok(!traces[0].steps.some(x=>x.stage==='rendered'));
 }
});
test('interleaved actual recall calls finish with their own references and generation',async t=>{
 let release,entered;const gate=new Promise(r=>release=r),ready=new Promise(r=>entered=r),traces=[];
 const f=fixture(t,{onTrace:x=>traces.push(x),transport:async(route,body)=>{if(body.chatKey===CHAT){entered();await gate;}return response([row(body.chatKey,{subjectId:body.subjectIds[0]})],{generation:body.chatKey===CHAT?7:8});}});
 const first=f.ask('first');await ready;const other='e'.repeat(64);await f.ask('second',obs(other),'wechat:private:502');release();await first;
 assert.deepEqual(traces.map(x=>x.requestRef),['second','first']);assert.deepEqual(traces.map(x=>x.generation.value),[8,7]);
 assert.deepEqual(traces[0].scope.subjectIds,[other]);assert.deepEqual(traces[1].scope.subjectIds,[S]);
});
test('continuity candidates really use the shared selector and preserve baseline',async t=>{
 const traces=[];const make=()=>{let n=0;return ()=>++n===1?response():response([],{continuityItems:[row()]});};
 const old=fixture(t,{factory:baselineBridge,transport:make()}),current=fixture(t,{transport:make(),onTrace:x=>traces.push(x)});
 assert.deepEqual(await current.ask('one'),await old.ask('one'));assert.deepEqual(await current.ask('two'),await old.ask('two'));
 assert.ok(traces[1].steps.some(x=>x.stage==='selected'&&x.origin==='continuity'&&x.references[0]?.memoryId==='fact-1'));
});
test('legacy context records only actually rendered references, no public change',async t=>{
 const config=structuredClone(cfg);config.memory.retrieval.enabled=false;config.memory.maxContextChars=256;const rows=Array.from({length:10},(_,i)=>row('long-'+i,{content:'这是一段用于明确测试上下文预算的虚构记忆内容。'.repeat(3)+i})),traces=[];
 const old=fixture(t,{factory:baselineBridge,result:response(rows),config}),current=fixture(t,{result:response(rows),config,onTrace:x=>traces.push(x)});
 const expected=await old.ask(),actual=await current.ask();assert.deepEqual(actual,expected);
 const rendered=traces[0].steps.find(x=>x.stage==='rendered');assert.deepEqual(rendered.references.map(x=>x.memoryId),actual.diagnostics.injectedIds);assert.ok(rendered.references.length<rows.length);
});
test('already-checked derived candidates use same entry and actual growth rendering',async t=>{
 const config=structuredClone(cfg);config.memory.growth={enabled:true};const traces=[];
 const derived={id:'f'.repeat(64),version:2,subjectId:S,logicalId:'',family:'user',state:'context_supported',content:'用户偏好编号步骤',evidence:[{eventId:'1'.repeat(64),sourceId:SRC}]};
 const transport=route=>route==='/recall'?response():route==='/growth/facts_assess'?{ok:true,generation:7,allowedMemoryIds:['fact-1']}:route==='/growth/select'?{ok:true,generation:7,items:[derived],revision:'derived-rev'}:{ok:true,generation:7};
 const old=fixture(t,{factory:baselineBridge,config,transport}),current=fixture(t,{config,transport,onTrace:x=>traces.push(x)});
 const expected=await old.ask(),actual=await current.ask();assert.deepEqual(actual,expected);assert.deepEqual(current.calls,old.calls);
 assert.ok(actual.growth?.items.length);const selected=traces[0].steps.find(x=>x.stage==='selected'&&x.origin==='growth');assert.equal(selected.references[0].versions.derived,2);
 assert.deepEqual(traces[0].steps.find(x=>x.stage==='growth_rendered').references.map(x=>x.memoryId),actual.growth.items.map(x=>x.id));
});

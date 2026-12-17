import test from 'node:test';
import assert from 'node:assert/strict';
import {createWorkingMemory} from '../core/memory/WorkingMemory.mjs';
import {markResidentResult,physicalScopeBinding} from '../core/memory/ResidentBinding.mjs';

const ACCOUNT='d'.repeat(64), A='a'.repeat(64), B='b'.repeat(64);
const residency={enabled:true,halfLifeMs:300000,fadeThreshold:.1,leaseMs:180000,leaseTurns:2};
const obs=(subjectId=A,text='我现在学什么语言？')=>[{subjectId,sourceId:'c'.repeat(64),text,sourceText:text,at:0}];
const memory=(id='m-language',extra={})=>({id,subjectId:A,subject:'用户',kind:'preference',memoryType:'profile',slot:'study_language',topicKey:'study_language',content:'我现在在学 Rust。',status:'current',claimState:'current',hasEvidence:true,...extra});
const result=(items=[memory()],generation=7,extra={})=>bound({generation,query:'我现在学什么语言？',items,...extra});
// Synthetic trusted transport: unit fixtures explicitly supply the R2 binding.
function bound(result){
 const identity='1'.repeat(64),residentBindings={};
 for(const needKey of ['study_language','diet_preference','hobby','reply_style'])residentBindings[needKey]={version:2,needKey,managed:false,physicalScopeBinding:physicalScopeBinding(ACCOUNT,'wechat:private:1',[A],needKey),identityBinding:identity,storeEpoch:'2'.repeat(64),revision:'3'.repeat(64)};
 return markResidentResult({...result,readIdentity:identity,residentBindings});
}
const create=(extra={})=>createWorkingMemory({accountScope:ACCOUNT,residency,now:()=>0,...extra});

test('residency disabled preserves the legacy plan shape and does not expose residency diagnostics',()=>{
 const w=createWorkingMemory({accountScope:ACCOUNT});
 w.accept({chatKey:'wechat:private:1',observations:obs(),result:result()});
 const p=w.plan({chatKey:'wechat:private:1',observations:obs(),query:'为什么？'});
 assert.deepEqual(Object.keys(p).sort(),['query','contextQuery','referenceGeneration','referenceIds','topicCandidates','needsClarification'].sort());
 assert.equal('residency' in p,false);
 assert.equal('residentPlan' in w,false);
});

test('eligible current self-profile can be selected for a resident hit with scoped generation',()=>{
 const w=create(); const chatKey='wechat:private:1';
 assert.ok(w.accept({chatKey,observations:obs(),result:result()}));
 const p=w.residentPlan({chatKey,observations:obs(),query:'我正在学习哪门语言？',requestId:'turn-2'});
 assert.equal(p.eligible,true); assert.deepEqual(p.memoryIds,['m-language']);
 assert.equal(p.expectedGeneration,7); assert.deepEqual(p.subjectIds,[A]); assert.equal(p.needSlot,'study_language');
 const snap=w.residentSnapshot({chatKey,observations:obs()});
 assert.deepEqual(snap.entries.map(x=>x.id),['m-language']);
 assert.ok(snap.entries[0].activity>0);
});

test('only supported self-current slot questions qualify; historical, why, quote and correction require full recall',()=>{
 const w=create(); const chatKey='wechat:private:1';w.accept({chatKey,observations:obs(),result:result()});
 for(const query of ['我现在学什么语言？','我正在学习哪门语言？']) assert.equal(w.residentPlan({chatKey,observations:obs(A,query),query}).eligible,true,query);
 for(const query of ['我以前学什么语言？','我为什么学 Rust？','我哪天开始学 Rust？','我之前原话怎么说？','我没学 Rust，是 Go','我记错了，现在学 Go'])
  assert.equal(w.residentPlan({chatKey,observations:obs(A,query),query}).eligible,false,query);
});

test('profile slots reject emotion, uncertain, archived, disputed and unsupported facts',()=>{
 for(const bad of [{slot:'temporary_emotion'},{hasEvidence:false},{status:'archived',archived:true},{claimState:'disputed'},{status:'superseded',superseded:true},{slot:'career'}]){
  const w=create();w.accept({chatKey:'wechat:private:1',observations:obs(),result:result([memory('bad',bad)])});
  assert.equal(w.residentPlan({chatKey:'wechat:private:1',observations:obs(),query:'我现在学什么语言？'}).eligible,false,JSON.stringify(bad));
 }
});

test('diet residency requires explicit food context; hobby and reply-style self-current questions are supported',()=>{
 const cases=[
  ['diet_preference','我喜欢吃什么？',true],['diet_preference','我喜欢什么口味？',true],
  ['diet_preference','我喜欢什么颜色？',false],['hobby','我有什么兴趣爱好？',true],
  ['interests','我有什么爱好？',true],['reply_style','我喜欢你怎么回复？',true]
 ];
 for(const [slot,query,expected] of cases){
  const w=create(),chatKey='wechat:private:1',item=memory(slot,{slot,topicKey:slot,content:slot==='diet_preference'?'我喜欢清淡饮食。':'我喜欢简短直接的表达。'});
  w.accept({chatKey,observations:obs(A,query),result:result([item])});
  assert.equal(w.residentPlan({chatKey,observations:obs(A,query),query}).eligible,expected,`${slot}: ${query}`);
 }
});

test('triple scope and member isolation fence resident state; multi-member queries decline',()=>{
 const w=create(),chat='wechat:group:9';w.accept({chatKey:chat,observations:obs(A),result:result()});
 assert.equal(w.residentPlan({chatKey:'wechat:private:9',observations:obs(A),query:'我现在学什么语言？'}).eligible,false);
 assert.equal(w.residentPlan({chatKey:chat,observations:obs(B),query:'我现在学什么语言？'}).eligible,false);
 assert.equal(w.residentPlan({chatKey:chat,observations:[...obs(A),...obs(B)],query:'我现在学什么语言？'}).eligible,false);
 const otherAccount=create({accountScope:'e'.repeat(64)});
 assert.deepEqual(otherAccount.residentSnapshot({chatKey:chat,observations:obs(A)}).entries,[]);
});

test('duplicate retrieval and assistant-side activity do not refresh or amplify; real distinct user query only refreshes activity',()=>{
 let t=0;const w=create({now:()=>t}),chat='wechat:private:1',o=obs();
 w.accept({chatKey:chat,observations:o,result:result(),requestId:'same',residencySource:'retrieval'});
 const before=w.residentSnapshot({chatKey:chat,observations:o}).entries[0];t=1000;
 const beforeRetry=w.residentSnapshot({chatKey:chat,observations:o}).entries[0];
 w.accept({chatKey:chat,observations:o,result:result(),requestId:'same',residencySource:'retrieval'});
 const retry=w.residentSnapshot({chatKey:chat,observations:o}).entries[0];assert.equal(retry.activity,beforeRetry.activity);
 const old=w.residentPlan({chatKey:chat,observations:o,query:'我现在学什么语言？',requestId:'retrieval-only'});
 assert.equal(old.eligible,true);const versionBefore=retry.factVersion??retry.version;
 w.accept({chatKey:chat,observations:o,result:result(),requestId:'read',residencySource:'validated-resident'});
 const afterValidation=w.residentSnapshot({chatKey:chat,observations:o}).entries[0];assert.equal(afterValidation.activity,retry.activity);
 const userObs=obs(A,'我正在学习哪门语言？');w.residentPlan({chatKey:chat,observations:userObs,query:userObs[0].text,requestId:'distinct-user-turn'});
 const after=w.residentSnapshot({chatKey:chat,observations:userObs}).entries[0];assert.ok(after.activity>=retry.activity);assert.equal(after.factVersion??after.version,versionBefore);
});

test('three consecutive new-source elliptical turns renew one current topic without resetting fact identity',()=>{
 let t=0;const w=create({now:()=>t}),chat='wechat:private:1';
 w.accept({chatKey:chat,observations:obs(),result:result(),requestId:'seed'});
 const original=w.residentSnapshot({chatKey:chat,observations:obs()}).entries[0];
 for(let i=0;i<3;i++){
  t+=1000;const sourceId=(i+13).toString(16).repeat(64),observations=obs(A,'那现在呢？');observations[0].sourceId=sourceId;
  const plan=w.residentPlan({chatKey:chat,observations,query:'那现在呢？',requestId:'follow-'+i});
  assert.equal(plan.eligible,true,`follow-up ${i+1}`);assert.deepEqual(plan.memoryIds,['m-language']);
  w.accept({chatKey:chat,observations,result:bound({generation:7,query:'那现在呢？',items:[memory()]}),requestId:'follow-'+i,residencySource:'validated-resident'});
 }
 const latest=w.residentSnapshot({chatKey:chat,observations:obs()}).entries[0];
 assert.equal(latest.id,original.id);assert.equal(latest.factVersion,original.factVersion);assert.ok(latest.leaseUntil>original.leaseUntil);
});

test('activity decays by elapsed time, leases expire, and cold instances do not restore resident state',()=>{
 let t=0;const chat='wechat:private:1',o=obs(),w=create({now:()=>t});
 w.accept({chatKey:chat,observations:o,result:result()});const start=w.residentSnapshot({chatKey:chat,observations:o}).entries[0].activity;
 t=300000;const later=w.residentSnapshot({chatKey:chat,observations:o}).entries[0].activity;assert.ok(later<start);
 const cold=create({now:()=>t});assert.deepEqual(cold.residentSnapshot({chatKey:chat,observations:o}).entries,[]);
});

test('topic switch, unsupported slot and expired resident cannot silently become a hit',()=>{
 let t=0;const w=create({now:()=>t}),chat='wechat:private:1',o=obs();w.accept({chatKey:chat,observations:o,result:result()});
 assert.equal(w.residentPlan({chatKey:chat,observations:o,query:'今晚天气怎么样？'}).eligible,false);
 assert.equal(w.residentPlan({chatKey:chat,observations:o,query:'我喜欢什么口味？'}).eligible,false);
 t=360000;assert.equal(w.residentPlan({chatKey:chat,observations:o,query:'我现在学什么语言？'}).eligible,false);
});

test('dedup saturation is observable and fails closed instead of rolling the seen-source window',()=>{
 const w=create(),chat='wechat:private:1';
 for(let i=0;i<256;i++){
  const observations=obs(A,'我现在学什么语言？');observations[0].sourceId=i.toString(16).padStart(64,'0');
  w.accept({chatKey:chat,observations,result:result(),requestId:'unique-'+i});
 }
 const q=obs(A,'我现在学什么语言？');q[0].sourceId='f'.repeat(64);
 const plan=w.residentPlan({chatKey:chat,observations:q,query:q[0].text,requestId:'after-cap'});
 assert.equal(plan.eligible,false);assert.equal(plan.reason,'dedup_saturated');
 assert.equal(w.residentSnapshot({chatKey:chat,observations:q}).dedupSaturated,true);
});


test('source-ID case changes are retries, not new user events',()=>{
 let t=0;const w=create({now:()=>t}),chat='wechat:private:1';
 w.accept({chatKey:chat,observations:obs(),result:result(),requestId:'original'});
 const before=w.residentSnapshot({chatKey:chat,observations:obs()});
 t=1000;const replay=obs();replay[0].sourceId=replay[0].sourceId.toUpperCase();
 w.accept({chatKey:chat,observations:replay,result:result(),requestId:'redelivered'});
 const after=w.residentSnapshot({chatKey:chat,observations:obs()});
 assert.equal(after.turn,before.turn);assert.equal(after.entries[0].leaseUntil,before.entries[0].leaseUntil);
 assert.ok(after.entries[0].activity<before.entries[0].activity);
});

for(const defect of ['missing-binding','untrusted-copy'])test('resident authority loss retires a previously seeded shortcut: '+defect,()=>{
 const w=create(),chatKey='wechat:private:1';
 w.accept({chatKey,observations:obs(),result:result()});
 assert.equal(w.residentPlan({chatKey,observations:obs(),query:'我现在学什么语言？'}).eligible,true);
 const reply=defect==='missing-binding'?markResidentResult({generation:7,items:[memory()]}):JSON.parse(JSON.stringify(result()));
 assert.equal(w.accept({chatKey,observations:obs(),result:reply}),false);
 assert.equal(w.residentPlan({chatKey,observations:obs(),query:'我现在学什么语言？'}).eligible,false);
 assert.deepEqual(w.residentSnapshot({chatKey,observations:obs()}).entries,[]);
});

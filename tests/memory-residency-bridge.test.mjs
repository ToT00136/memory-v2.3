import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import crypto from 'node:crypto';
import path from 'node:path';
import {physicalScopeBinding} from '../core/memory/ResidentBinding.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ACCOUNT='a'.repeat(64), SUBJECT='b'.repeat(64), CHAT='wechat:private:99234102';
const cfg={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:false},wormhole:{enabled:false,limit:2},
 retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05},
 port:5032,timeZone:'Europe/London',timeoutMs:250,extractTimeoutMs:1500,minCharsToExtract:8,chats:{[CHAT]:true}},
 wechat:{whitelist:{private:['99234102'],groups:[]}}};
const row=(id='m-language',content='我现在在学 Rust。',extra={})=>({id,src:'fts',subjectId:SUBJECT,subject:'用户',kind:'preference',memoryType:'profile',slot:'study_language',topicKey:'study_language',content,status:'current',claimState:'current',hasEvidence:true,sourceIds:['e'.repeat(64)],archived:false,...extra});
const identity=crypto.createHash('sha256').update(JSON.stringify(['resident_identity_v2',ACCOUNT,CHAT,'unmanaged'])).digest('hex');
const binding=(items,generation,epoch='1'.repeat(64))=>({version:2,needKey:'study_language',physicalScopeBinding:physicalScopeBinding(ACCOUNT,CHAT,[SUBJECT],'study_language'),identityBinding:identity,managed:false,storeEpoch:epoch,revision:hashView([identity,epoch,generation,items])});
const api=(items=[row()],generation=7,extra={})=>({ok:true,generation,plan:{action:'recall',intent:'profile'},abstain:false,items,readIdentity:identity,residentBindings:{study_language:binding(items,generation)},...extra});
const hashView=value=>crypto.createHash('sha256').update(JSON.stringify(value)).digest('hex');
// Explicit test authority over a whole current corpus, never an automatic
// upgrade of legacy ID-only validator responses.
function authoritySnapshot(request,corpus,epoch='1'.repeat(64)){
 const groups={study_language:['study_language','study-language','learning_language','learning-language'],diet_preference:['diet_preference','diet-preference','diet'],hobby:['hobby','hobbies','interests'],reply_style:['reply_style','reply-style','communication_style','communication-style']};
 const slots=groups[request.needKey]??[],all=corpus.items.filter(x=>request.subjectIds.includes(x.subjectId)&&!x.archived&&x.status==='current'),rows=all.filter(x=>slots.includes(x.slot));
 const complete=rows.length===1&&!all.some(x=>!Object.values(groups).flat().includes(x.slot));
 const admission=binding(rows,corpus.generation,epoch);
 return {...corpus,items:complete?rows:[],budgetExhausted:rows.length>1,coverage:{physicalScopeBinding:admission.physicalScopeBinding,identityBinding:identity,admission,version:1,basis:'authoritative_slot_snapshot',sourceContract:'literal_profile_v3',snapshotOnly:true,proofScope:'bounded_literal_active_records',needKey:request.needKey,scopeBinding:hashView(['resident_profile_v1',request.accountScope,request.chatKey,[...request.subjectIds].sort(),request.needKey]),complete,cardinality:rows.length>1?null:rows.length,truncated:rows.length>1,revision:hashView([epoch,corpus.generation,rows]),storeEpoch:epoch}};
}
const obs=(text,sourceId='c'.repeat(64))=>[{subjectId:SUBJECT,sourceId,subject:'用户',text,sourceText:text,at:Date.now()}];
async function fixture({response=api(),residency,memory={},bridgeFactory=createMemoryBridge}={}){
 const base=os.tmpdir();await fs.mkdir(base,{recursive:true});const root=await fs.mkdtemp(path.join(base,'residency-'));
 await fs.mkdir(path.join(root,'state'),{recursive:true});await fs.writeFile(path.join(root,'state/memory-token.txt'),'test-token');
 const calls=[];const bridge=bridgeFactory({root,accountScope:ACCOUNT,config:{...cfg,memory:{...cfg.memory,...memory,retrieval:{...cfg.memory.retrieval,...memory.retrieval}}},isAllowed:()=>true,log:{debug(){}},residency,
  fetchImpl:async(url,init)=>{calls.push({url:String(url),body:JSON.parse(init.body)});return new Response(JSON.stringify(typeof response==='function'?response():response));}});
 return {bridge,calls,close:async()=>{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}};
}
const recallCount=f=>f.calls.filter(x=>x.url.endsWith('/recall')).length;

test('default-off bridge keeps legacy result contract and performs ordinary full recall',async()=>{
 const f=await fixture({});try{
  const state=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'off');
  assert.equal(recallCount(f),1);assert.equal('residency' in state,false);assert.equal('residency' in state.diagnostics,false);
  assert.deepEqual(state.items.map(x=>x.id),['m-language']);
 }finally{await f.close();}
});

test('default-off prototype output is byte-for-byte JSON-equivalent to the frozen bridge baseline',async()=>{
 // Compare against the existing frozen snapshot, independent of this worktree.
 const original=await import('./fixtures/memory-candidate-baseline/core/memory/MemoryRecall.mjs');
 const body=api([row('m-language','我现在在学 Rust。')]);
 const baseline=await fixture({response:body,bridgeFactory:original.createMemoryBridge});
 const prototype=await fixture({response:body});
 try{
  const input=obs('我现在学什么语言？');
  const originalResult=await baseline.bridge.recallTurn(CHAT,input,'equivalence-request');
  const prototypeResult=await prototype.bridge.recallTurn(CHAT,input,'equivalence-request');
  assert.equal(JSON.stringify(prototypeResult),JSON.stringify(originalResult));
  assert.equal(recallCount(baseline),1);assert.equal(recallCount(prototype),1);
 }finally{await baseline.close();await prototype.close();}
});

test('same-ID content change falls back to cold recall before a fresh validated resident hit',async()=>{
 let response=api([row()]);const validated=[];
 const f=await fixture({response:()=>response,residency:{enabled:true,now:()=>Date.now(),validate:async(request,options)=>{validated.push({request,options});response=api([row('m-language','我现在在学 Go。')]);return authoritySnapshot(request,response);}}});
 try{
  const first=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'first');assert.equal(recallCount(f),1);assert.match(first.text,/Rust/);
  const changed=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'second');
  assert.equal(changed.residency.hit,false);assert.equal(changed.residency.fullRecallCalls,1);assert.equal(recallCount(f),2);
  assert.deepEqual(changed.contextItemIds,['m-language']);assert.match(changed.text,/Go/);assert.doesNotMatch(changed.text,/Rust/);
  const second=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？','e'.repeat(64)),'fresh-hit');
  assert.equal(recallCount(f),2,'a validated resident hit must not call the full recall endpoint');assert.equal(validated.length,2);
  assert.deepEqual(second.contextItemIds,['m-language']);assert.match(second.text,/Go/);assert.doesNotMatch(second.text,/Rust/);
  assert.ok(validated[0].options.signal instanceof AbortSignal);
  assert.equal(second.diagnostics.contextChars,second.text.length);assert.ok(second.text.length<=1800);assert.ok(second.contextItemIds.length<=5);
  assert.equal(second.residency.hit,true);assert.equal(second.residency.fullRecallCalls,0);assert.equal(second.residency.validationCalls,1);
  assert.doesNotMatch(second.text,/activity|halfLife|lease|residentPlan|residency|validationCalls/);
 }finally{await f.close();}
});

test('missing validator and rejected/stale validator results fall back to complete recall',async t=>{
 const cases=[['no-validator',undefined],['stale',{ok:true,stale:true}],['missing-row',{ok:true,generation:7,items:[]}],['wrong-generation',{ok:true,generation:6,items:[row()]}],['revoked-source',{ok:true,generation:7,items:[row('m-language','我现在在学 Rust。',{hasEvidence:false,sourceIds:[]})]}],['archived',{ok:true,generation:7,items:[row('m-language','我现在在学 Rust。',{archived:true,status:'archived'})]}],['disputed',{ok:true,generation:7,items:[row('m-language','我现在在学 Rust。',{claimState:'disputed'})]}],['historical-status',{ok:true,generation:7,items:[row('m-language','我以前学 Rust。',{status:'historical'})]}],['malformed',{}],['not-accepted',{ok:false,generation:7,items:[row()]}]];
 for(const [name,answer] of cases){await t.test(name,async()=>{
  let response=api([row()]);const residency=answer===undefined?{enabled:true}:{enabled:true,validate:async()=>answer};
  const f=await fixture({response:()=>response,residency});try{
   await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
   const second=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'attempt');
   assert.equal(recallCount(f),answer===undefined?2:2);assert.equal(second.residency.hit,false);assert.ok(second.residency.fullRecallCalls>=1);
  }finally{await f.close();}
 });}
});

test('validator exceptions and missing validator decline the shortcut and perform full recall',async t=>{
 for(const [name,residency] of [['throws',{enabled:true,validate:async()=>{throw Error('validation unavailable');}}],['undefined',{enabled:true,validate:async()=>undefined}]]) await t.test(name,async()=>{
  const f=await fixture({residency});try{
   await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
   const state=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'validator-failure');
   assert.equal(recallCount(f),2);assert.equal(state.residency.hit,false);assert.ok(state.residency.fullRecallCalls>=1);
  }finally{await f.close();}
 });
});

test('validator timeout uses configured deadline, aborts signal, and falls back',async()=>{
 let signal;const f=await fixture({memory:{timeoutMs:50},residency:{enabled:true,validate:async(_request,options)=>{signal=options.signal;return new Promise(()=>{});}}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
  const state=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'timeout');
  assert.equal(state.residency.reason,'validation_timeout');assert.equal(state.residency.hit,false);assert.equal(recallCount(f),2);assert.ok(signal?.aborted);
 }finally{await f.close();}
});

test('explicit historical and multi-member queries never get skipped merely because resident state exists',async()=>{
 const f=await fixture({residency:{enabled:true,validate:async()=>{throw Error('should not validate unsupported query');}}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
  const historical=await f.bridge.recallTurn(CHAT,obs('我以前学什么语言？','d'.repeat(64)),'history');
  assert.equal(recallCount(f),2);assert.equal(historical.residency.hit,false);
  const multi=await f.bridge.recallTurn(CHAT,[...obs('我现在学什么语言？','e'.repeat(64)),{subjectId:'e'.repeat(64),sourceId:'f'.repeat(64),text:'成员现在学什么语言？',sourceText:'成员现在学什么语言？'}],'multi');
  assert.equal(recallCount(f),3);assert.equal(multi.residency.hit,false);
 }finally{await f.close();}
});

test('why, duration, event-history, pronoun, emotion-history and compound needs always take full recall',async()=>{
 let validations=0;const f=await fixture({residency:{enabled:true,validate:async()=>{validations++;return {ok:true,generation:7,items:[row()]};}}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
  const queries=['我为什么学 Rust？','我学 Rust 多久了？','我后来学了什么？','他呢？','我以前学语言时是什么心情？','我现在学什么语言，也有什么兴趣爱好？'];
  for(let i=0;i<queries.length;i++){
   const state=await f.bridge.recallTurn(CHAT,obs(queries[i],(String(i+10).repeat(64)).slice(0,64)),'query-'+i);
   assert.equal(state.residency.hit,false,queries[i]);
  }
  assert.equal(validations,0);assert.equal(recallCount(f),1+queries.length);
 }finally{await f.close();}
});

test('three new-source elliptical follow-ups renew the same topic resident and do not call full recall',async()=>{
 let validates=0;const f=await fixture({residency:{enabled:true,validate:async request=>{validates++;return authoritySnapshot(request,api([row()]));}}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
  for(let i=0;i<3;i++){
   const state=await f.bridge.recallTurn(CHAT,obs('那现在呢？',(i+10).toString(16).repeat(64)),'followup-'+i);
   assert.equal(state.residency.hit,true,`follow-up ${i+1}`);assert.deepEqual(state.contextItemIds,['m-language']);
  }
  assert.equal(recallCount(f),1);assert.equal(validates,3);
 }finally{await f.close();}
});

test('unsafe source payloads always use full recall even when their display text looks eligible',async t=>{
 const cases=[
  ['sourceText-mismatch',o=>({...o,sourceText:'转述：我正在学习哪门语言？'})],
  ['quoted',o=>({...o,quoted:true})],['isQuoted',o=>({...o,isQuoted:true})],['code',o=>({...o,code:true})],
  ['forwarded',o=>({...o,forwarded:true})],['isForwarded',o=>({...o,isForwarded:true})],
  ['forwardedRecord',o=>({...o,forwardedRecord:true})],['quoteReply',o=>({...o,quoteReply:true})],
  ['assistant-role',o=>({...o,role:'assistant'})],['assistant-source',o=>({...o,sourceType:'assistant'})],
  ['quote-source',o=>({...o,sourceType:'quote'})],['code-source',o=>({...o,sourceType:'code'})],['forward-source',o=>({...o,sourceType:'forward'})]
 ];
 for(const [name,decorate] of cases)await t.test(name,async()=>{
  let validations=0;const f=await fixture({residency:{enabled:true,validate:async()=>{validations++;return {ok:true,generation:7,items:[row()]};}}});try{
   await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
   const second=decorate(obs('我正在学习哪门语言？','d'.repeat(64))[0]);
   const state=await f.bridge.recallTurn(CHAT,[second],'unsafe-source');
   assert.equal(state.residency.hit,false);assert.equal(validations,0);assert.equal(recallCount(f),2);
  }finally{await f.close();}
 });
});

test('quoted, paraphrased, code, forwarded, and assistant observations never qualify for fast validation',async t=>{
 const cases=[
  ['source-text-mismatch',o=>({...o,sourceText:'转述：我正在学习哪门语言？'})],
  ['quoted',o=>({...o,quoted:true})],['code',o=>({...o,code:true})],
  ['forwarded',o=>({...o,forwarded:true})],['is-forwarded',o=>({...o,isForwarded:true})],
  ['forwarded-record',o=>({...o,forwardedRecord:true})],['quote-reply',o=>({...o,quoteReply:true})],
  ['assistant-role',o=>({...o,role:'assistant'})],['assistant-source-type',o=>({...o,sourceType:'assistant'})],
  ['forward-source-type',o=>({...o,sourceType:'forward'})]
 ];
 for(const [name,decorate] of cases)await t.test(name,async()=>{
  let validations=0;const f=await fixture({residency:{enabled:true,validate:async()=>{validations++;return {ok:true,generation:7,items:[row()]};}}});try{
   await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
   const second=decorate(obs('我正在学习哪门语言？','d'.repeat(64))[0]);
   const state=await f.bridge.recallTurn(CHAT,[second],'unsafe-source');
   assert.equal(state.residency.hit,false);assert.equal(validations,0);assert.equal(recallCount(f),2);
  }finally{await f.close();}
 });
});

test('same-ID current correction uses fresh validator content; old emotion cannot qualify as current residency',async()=>{
 let answer=row('m-language','我现在在学 Go。');let validations=0,corpus=api([row('m-language','我现在在学 Rust。')]);
 const f=await fixture({response:()=>corpus,residency:{enabled:true,validate:async request=>{validations++;corpus=api([answer]);return authoritySnapshot(request,corpus);}}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
  const corrected=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'correction');
  assert.equal(corrected.residency.hit,false);assert.equal(corrected.residency.fullRecallCalls,1);assert.equal(recallCount(f),2);assert.deepEqual(corrected.contextItemIds,['m-language']);assert.match(corrected.text,/Go/);assert.doesNotMatch(corrected.text,/Rust/);
  answer=row('m-language','我以前学 Rust 时很焦虑。',{slot:'temporary_emotion',emotion:{label:'anxious',current:false},kind:'event'});
  const historical=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？','f'.repeat(64)),'old-emotion');
  assert.equal(historical.residency.hit,false);assert.equal(historical.residency.reason,'validation_rejected');assert.equal(recallCount(f),3);assert.equal(validations,2);
 }finally{await f.close();}
});

test('expired resident lease falls back to full recall without waiting',async()=>{
 let tick=0,validated=0;const f=await fixture({residency:{enabled:true,now:()=>tick,validate:async()=>{validated++;return {ok:true,generation:7,items:[row()]};}}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');tick=180001;
  const state=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'after-expiry');
  assert.equal(state.residency.hit,false);assert.equal(validated,0);assert.equal(recallCount(f),2);
 }finally{await f.close();}
});

test('resident path retains scope and answer budget; no process-local state survives a cold bridge',async()=>{
 let response=api([row()]);const f=await fixture({response:()=>response,residency:{enabled:true,validate:async request=>authoritySnapshot(request,response)}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'seed');
  const state=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'resident');
  assert.deepEqual(state.items.map(x=>x.subjectId),[SUBJECT]);assert.ok(state.diagnostics.contextChars<=1800);assert.ok(state.contextItemIds.length<=5);
  assert.doesNotMatch(state.text,/a{64}|b{64}|c{64}|d{64}|subjectId|memoryId|generation/);
 }finally{await f.close();}
 const cold=await fixture({residency:{enabled:true,validate:async()=>({ok:true,generation:7,items:[row()]})}});try{
  await cold.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','e'.repeat(64)),'cold');assert.equal(recallCount(cold),1);
 }finally{await cold.close();}
});


test('coverage: legacy ID-only validation is never a completeness proof',async()=>{
 const f=await fixture({residency:{enabled:true,validate:async()=>({ok:true,generation:7,items:[row()]})}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'legacy-seed');const next=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'legacy-next');assert.equal(next.residency.hit,false);assert.equal(next.residency.reason,'validation_rejected');assert.equal(recallCount(f),2);
 }finally{await f.close();}
});

test('coverage: incomplete, cross-scope or malformed authority replies fail closed',async t=>{
 const cases=[['incomplete',x=>x.coverage.complete=false],['wrong-account',x=>x.coverage.physicalScopeBinding='f'.repeat(64)],['wrong-need',x=>x.coverage.needKey='hobby'],['multiple',x=>x.coverage.cardinality=2],['truncated',x=>x.coverage.truncated=true],['budget',x=>x.budgetExhausted=true],['no-revision',x=>x.coverage.revision=null],['no-epoch',x=>x.coverage.storeEpoch=null],['unknown-version',x=>x.coverage.version=2]];
 for(const [name,modify] of cases)await t.test(name,async()=>{
  const f=await fixture({residency:{enabled:true,validate:async request=>{const result=authoritySnapshot(request,api([row()]));modify(result);return result;}}});try{
   await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'bad-proof-seed');const next=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'bad-proof-next');assert.equal(next.residency.hit,false);assert.equal(recallCount(f),2);
  }finally{await f.close();}
 });
});

test('coverage: a same-generation second fact forces full recall instead of hiding it',async()=>{
 let corpus=api([row()]);const f=await fixture({response:()=>corpus,residency:{enabled:true,validate:async request=>authoritySnapshot(request,corpus)}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'one-value');corpus=api([row(),row('m-second','我也在学 Go。')]);const next=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'two-values');assert.equal(next.residency.hit,false);assert.equal(recallCount(f),2);assert.deepEqual([...next.contextItemIds].sort(),['m-language','m-second']);
 }finally{await f.close();}
});

test('coverage: Store epoch replacement retires the old view before reactivation',async()=>{
 let epoch='1'.repeat(64);const f=await fixture({response:()=>api([row()],7,{residentBindings:{study_language:binding([row()],7,epoch)}}),residency:{enabled:true,validate:async request=>authoritySnapshot(request,api([row()]),epoch)}});try{
  await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'epoch-cold');const first=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'epoch-one');assert.equal(first.residency.hit,true);epoch='2'.repeat(64);
  const swapped=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？','e'.repeat(64)),'epoch-swap');assert.equal(swapped.residency.hit,false);assert.equal(recallCount(f),2);
  const fresh=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','f'.repeat(64)),'epoch-fresh');assert.equal(fresh.residency.hit,true);assert.equal(recallCount(f),2);
 }finally{await f.close();}
});


test('coverage: a cold hint has no authority before the first fresh Store view',async()=>{
 let corpus=api([row()]);const f=await fixture({response:()=>corpus,residency:{enabled:true,validate:async request=>{const items=[row('m-language','我现在在学 Go。')];corpus=api(items,7,{residentBindings:{study_language:binding(items,7,'2'.repeat(64))}});return authoritySnapshot(request,corpus,'2'.repeat(64));}}});try{
  const cold=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？'),'first-store-cold');assert.match(cold.text,/Rust/);
  const current=await f.bridge.recallTurn(CHAT,obs('我正在学习哪门语言？','d'.repeat(64)),'replacement-first-read');assert.equal(current.residency.hit,false);assert.equal(current.residency.fullRecallCalls,1);assert.match(current.text,/Go/);assert.doesNotMatch(current.text,/Rust/);assert.equal(recallCount(f),2);
  const fresh=await f.bridge.recallTurn(CHAT,obs('我现在学什么语言？','e'.repeat(64)),'replacement-fresh-hit');assert.equal(fresh.residency.hit,true);assert.equal(fresh.residency.fullRecallCalls,0);assert.match(fresh.text,/Go/);assert.doesNotMatch(fresh.text,/Rust/);assert.equal(recallCount(f),2);
 }finally{await f.close();}
});

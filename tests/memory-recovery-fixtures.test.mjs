import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import fs from 'node:fs/promises';
import {createGrowthEvidence} from '../core/memory/GrowthEvidence.mjs';
import {EXECUTION_ADAPTER,executionReporter,fileExecutionResult,withExecutionContext} from '../core/memory/ExecutionResult.mjs';

const ACCOUNT='a'.repeat(64), SUBJECT='b'.repeat(64), SOURCE='c'.repeat(64), CHAT='wechat:private:12345';
const config={memory:{enabled:true,journal:{enabled:true},retrieval:{enabled:true},arbiter:{enabled:false}},wechat:{whitelist:{private:[12345]}}};
const job={jobId:'fixture-job',chatKey:CHAT,requestId:'fixture-request',generation:0,leaseToken:'fixture-lease',task:{observations:[{subjectId:SUBJECT,subject:'fixture',sourceId:SOURCE,text:'我正在学习 Rust 编程',sourceText:'我正在学习 Rust 编程',at:1800000000000}]}};
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
function fixture(t,transport,extractImpl=async()=>({items:[]})){
 const calls=[];
 const bridge=createMemoryBridge({accountScope:ACCOUNT,config,extractImpl,log:{debug(){}},
  // No filesystem, credentials, HTTP, service, or model access.
  authorityTransport:async(route,body)=>{calls.push({route,body:structuredClone(body)});return transport(route,body);}});
 t.after(()=>bridge.dispose());
 return {bridge,calls};
}

test('recovery discards an entire response when a source is invalidated in flight',async t=>{
 const entered=deferred(),response=deferred();let extracted=0;
 const {bridge,calls}=fixture(t,async route=>{
  assert.equal(route,'/writes/recover');entered.resolve();return response.promise;
 },async()=>{extracted++;return {items:[]};});
 const draining=bridge.drain();await entered.promise;
 assert.equal(bridge.diagnostics().activeWriter,true);
 bridge.invalidateSourceState(CHAT);
 response.resolve({items:[job],statuses:[]});
 assert.equal(await draining,false);
 assert.equal(extracted,0);
 assert.equal(bridge.diagnostics().queuedWrites,0);
 assert.deepEqual(calls.map(x=>x.route),['/writes/recover']);
});

test('disposing while recovery awaits transport suppresses late jobs and errors',async t=>{
 for(const fails of [false,true]){
  const entered=deferred(),response=deferred();
  const {bridge,calls}=fixture(t,async()=>{entered.resolve();await response.promise;if(fails)throw Error('late transport failure');return {items:[job]};});
  const draining=bridge.drain();await entered.promise;bridge.dispose();response.resolve();
  assert.equal(await draining,false);
  assert.equal(bridge.diagnostics().queuedWrites,0);
  assert.equal(bridge.diagnostics().lastErrorStage,null);
  assert.equal(calls.length,1);
 }
});

test('duplicate recovered requests extract once using a freshly loaded working set',async t=>{
 const inputs=[];let recovered=false;
 const fact={id:'existing',subjectId:SUBJECT,status:'current',kind:'fact',content:'已经学习 Rust 编程'};
 const {bridge,calls}=fixture(t,async route=>{
  if(route==='/writes/recover'){if(recovered)return {items:[],statuses:[]};recovered=true;return {items:[job,job],statuses:[]};}
  if(route==='/working-set')return {ok:true,generation:0,items:[fact,{...fact,id:'wrong-subject',subjectId:'d'.repeat(64)}]};
  if(route==='/writes/finish')return {ok:true,status:'ignored'};
  assert.fail('unexpected route '+route);
 },async input=>{inputs.push(input);return {items:[]};});
 assert.equal(await bridge.drain(),true);
 assert.equal(inputs.length,1);
 assert.deepEqual(inputs[0].existingFacts.map(x=>x.id),['existing']);
 assert.equal(calls.filter(x=>x.route==='/writes/finish').length,1);
 assert.equal(bridge.diagnostics().queuedWrites,0);
});

for(const finish of ['transport-failure','stale','nonterminal']){
 test('finish '+finish+' retains the job for authoritative recovery status',async t=>{
  let recoveries=0;
  const {bridge,calls}=fixture(t,async(route,body)=>{
   if(route==='/writes/recover'){
    if(++recoveries===1)return {items:[job]};
    return {items:[],statuses:[{jobId:job.jobId,status:'ignored'}]};
   }
   if(route==='/working-set')return {ok:true,generation:0,items:[]};
   if(route==='/writes/finish'){
    if(finish==='transport-failure')throw Error('synthetic unavailable');
    return finish==='stale'?{ok:true,stale:true,status:'ignored'}:{ok:true,status:'retry_wait'};
   }
   assert.fail('unexpected route '+route);
  });
  assert.equal(await bridge.drain(),true);
  assert.ok(recoveries>=2);
  assert.ok(calls.some(x=>x.route==='/writes/recover'&&x.body.watchJobs.some(w=>w.jobId===job.jobId&&w.chatKey===CHAT)));
  assert.equal(calls.filter(x=>x.route==='/writes/finish').length,1);
  assert.equal(bridge.diagnostics().queuedWrites,0);
 });
}

test('source invalidation during extraction prevents remember and finish',async t=>{
 const entered=deferred(),extracted=deferred();let recovered=false;
 const {bridge,calls}=fixture(t,async route=>{
  if(route==='/writes/recover'){if(recovered)return {items:[]};recovered=true;return {items:[job]};}
  if(route==='/working-set')return {ok:true,generation:0,items:[]};
  assert.fail('stale task attempted '+route);
 },async()=>{entered.resolve();await extracted.promise;return {items:[]};});
 const draining=bridge.drain();await entered.promise;
 bridge.invalidateSourceState(CHAT);extracted.resolve();
 assert.equal(await draining,true);
 assert.equal(calls.some(x=>['/remember','/writes/finish'].includes(x.route)),false);
});

for(const stale of [false,true]){
 test('recovered context '+(stale?'generation change':'temporary rejection')+' preserves completion classification',async t=>{
  let recoveries=0,contexts=0,extracted=0;
  const {bridge,calls}=fixture(t,async(route,body)=>{
   if(route==='/writes/recover'){
    recoveries++;
    if(recoveries===1)return {items:[job]};
    // Synthetic authority makes the retained retry ready with a fresh lease.
    if(!stale&&recoveries===2)return {items:[{...job,leaseToken:'retry-lease'}]};
    return {items:[],statuses:[{jobId:job.jobId,status:stale?'failed':'ignored'}]};
   }
   if(route==='/working-set'){
    if(++contexts===1)return {ok:false,stale,generation:stale?1:0,items:[]};
    return {ok:true,generation:0,items:[]};
   }
   if(route==='/writes/finish')return {ok:true,status:body.status};
   assert.fail('unexpected route '+route);
  },async()=>{extracted++;return {items:[]};});
  assert.equal(await bridge.drain(),true);
  assert.equal(extracted,stale?0:1);
  const finishes=calls.filter(x=>x.route==='/writes/finish');
  assert.equal(finishes.length,stale?1:2);
  assert.equal(finishes[0].body.status,stale?'failed':'retry_wait');
  assert.equal(finishes[0].body.errorCode,stale?'generation_changed':'storage_error');
  if(!stale){
   assert.equal(finishes[1].body.status,'ignored');
   assert.equal(finishes[1].body.leaseToken,'retry-lease');
  }
  assert.equal(bridge.diagnostics().queuedWrites,0);
  assert.equal(bridge.diagnostics().activeWriter,false);
 });
}

// Scheduling admission is independent of eventual execution success.
{
const ACCOUNT='a'.repeat(64),SUBJECT='b'.repeat(64),SOURCE='c'.repeat(64),CHAT='wechat:private:12345';
const observations=[{subjectId:SUBJECT,sourceId:SOURCE,text:'请记住我正在学习 Rust 编程',at:1800000000000}];
const state={generation:0,subjectIds:[SUBJECT],items:[]};
const policy={write:true,observations};
const config=journal=>({memory:{enabled:true,journal:{enabled:journal},retrieval:{enabled:true},growth:{enabled:false},arbiter:{enabled:false}},wechat:{whitelist:{private:[12345]}}});
function fixture(t,{journal=false,transport=async()=>({items:[]}),extractImpl=async()=>({items:[]}),...options}={}){
 const calls=[],inputs=[];
 const bridge=createMemoryBridge({accountScope:ACCOUNT,config:config(journal),log:{debug(){}},
  authorityTransport:async(route,body)=>{calls.push({route,body});return transport(route,body);},
  extractImpl:async input=>{inputs.push(input);return extractImpl(input);},...options});
 t.after(()=>bridge.dispose());
 return {bridge,calls,inputs};
}
const schedule=(bridge,id='request',snapshot=state)=>bridge.scheduleExtract(CHAT,observations,'',id,snapshot);

test('local acceptance and active dedup remain true even when the queue is full',async t=>{
 const {bridge,inputs}=fixture(t);
 for(let i=0;i<64;i++)assert.equal(schedule(bridge,'request-'+i),true);
 assert.equal(bridge.diagnostics().queuedWrites,64);
 assert.equal(schedule(bridge,'request-0'),true);
 assert.equal(bridge.diagnostics().queuedWrites,64);
 assert.equal(schedule(bridge,'overflow'),false);
 await bridge.drain();
 assert.equal(inputs.length,64);
 assert.equal(new Set(inputs.map(input=>input.batchId)).size,64);
});

test('an active worker counts as accepted dedup without adding another extraction',async t=>{
 let release,entered;const started=new Promise(resolve=>{entered=resolve;}),waiting=new Promise(resolve=>{release=resolve;});
 const {bridge,inputs}=fixture(t,{extractImpl:async()=>{entered();await waiting;return {items:[]};}});
 assert.equal(schedule(bridge),true);await started;
 assert.equal(schedule(bridge),true);
 release();await bridge.drain();assert.equal(inputs.length,1);
});

for(const invalidation of ['source','generation']){
test(invalidation+' change admits a fresh same-batch task and stale cleanup preserves its dedup ownership',async t=>{
 const oldStarted=deferred(),oldRelease=deferred(),freshStarted=deferred(),freshRelease=deferred();let count=0,generation=0;
 const {bridge,inputs}=fixture(t,{transport:async()=>({generation,items:[],plan:{}}),extractImpl:async()=>{
  if(++count===1){oldStarted.resolve();await oldRelease.promise;}
  else{freshStarted.resolve();await freshRelease.promise;}
  return {items:[]};
 }});
 t.after(()=>{oldRelease.resolve();freshRelease.resolve();});
 const old=await bridge.recallTurn(CHAT,observations,'same-batch');
 assert.equal(schedule(bridge,'same-batch',old),true);await oldStarted.promise;
 if(invalidation==='source')bridge.invalidateSourceState(CHAT);else generation=1;
 const fresh=await bridge.recallTurn(CHAT,observations,'same-batch');
 assert.equal(schedule(bridge,'same-batch',fresh),true);
 assert.equal(bridge.diagnostics().queuedWrites,1,'fresh work must actually be retained');
 oldRelease.resolve();await freshStarted.promise;
 assert.equal(inputs.length,2,'the fresh task must run after the stale worker is fenced');
 assert.equal(schedule(bridge,'same-batch',fresh),true);
 assert.equal(bridge.diagnostics().queuedWrites,0,'stale cleanup must preserve the running replacement owner');
 freshRelease.resolve();await bridge.drain();assert.equal(inputs.length,2);
});
}

test('local callback failure after enqueue preserves acceptance and retained work',async t=>{
 const {bridge,inputs}=fixture(t);
 const microtask=t.mock.method(globalThis,'queueMicrotask',()=>{throw Error('synthetic notification failure');});
 assert.equal(schedule(bridge),true);
 assert.equal(bridge.diagnostics().queuedWrites,1);
 microtask.mock.restore();
 await bridge.drain();assert.equal(inputs.length,1);
});

test('a preparation exception rejects without leaving a phantom active duplicate',async t=>{
 const {bridge,inputs}=fixture(t);
 const broken={...state,get subjectIds(){throw Error('invalid snapshot');}};
 assert.equal(schedule(bridge,'request',broken),false);
 assert.equal(bridge.diagnostics().queuedWrites,0);
 assert.equal(schedule(bridge),true);
 await bridge.drain();assert.equal(inputs.length,1);
});

test('shutdown, disabled policy, invalid input, and stale source snapshots reject',async t=>{
 const {bridge}=fixture(t);
 assert.equal(schedule(bridge,'invalid',{...state,generation:null}),false);
 assert.equal(schedule(bridge,'skip',{...state,writePolicy:{write:false}}),false);
 assert.equal(bridge.scheduleExtract(CHAT,observations,null,'invalid-output',state),false);
 const snapshot=await bridge.recallTurn(CHAT,observations,'stale');
 bridge.invalidateSourceState(CHAT);
 assert.equal(schedule(bridge,'stale',snapshot),false);
 bridge.dispose();assert.equal(schedule(bridge),false);
 const disabled=fixture(t,{config:{memory:{enabled:false}}}).bridge;
 assert.equal(schedule(disabled),false);
 const legacy=fixture(t,{config:{...config(false),memory:{...config(false).memory,retrieval:{enabled:false},minCharsToExtract:100}}}).bridge;
 assert.equal(schedule(legacy),false);
});

for(const status of ['pending','processing','leased','retry_wait']){
 test('journal '+status+' work and dedup stay accepted while foreground work defers recovery',t=>{
  const {bridge,calls}=fixture(t,{journal:true,foregroundBusy:()=>true});
  const snapshot={...state,writePolicy:policy,writeAdmission:{jobId:'retained-job',status}};
  assert.equal(schedule(bridge,'request',snapshot),true);
  assert.equal(schedule(bridge,'request',snapshot),true);
  assert.equal(bridge.diagnostics().queuedWrites,1);
  assert.equal(calls.length,0);
  bridge.dispose();assert.equal(schedule(bridge,'request',snapshot),false);
 });
}

for(const status of ['stored','ignored','failed','cancelled','expired','queue_full','rejected']){
 test('journal '+status+' admission rejects a new scheduling attempt',t=>{
  const {bridge,calls}=fixture(t,{journal:true});
  const admission={status,...(!['queue_full','rejected'].includes(status)?{jobId:'finished-job'}:{})};
  assert.equal(schedule(bridge,'request',{...state,writePolicy:policy,writeAdmission:admission}),false);
  assert.equal(calls.length,0);
 });
}

for(const admission of [undefined,{status:'unavailable'}]){
 test('journal '+(admission?'unavailable':'missing')+' admission accepts a deferred retry despite later storage rejection',async t=>{
  const {bridge,calls}=fixture(t,{journal:true,transport:async()=>{throw Error('synthetic database busy');}});
  assert.equal(schedule(bridge,'request',{...state,writePolicy:policy,writeAdmission:admission}),true);
  await Promise.resolve();await Promise.resolve();
  assert.equal(calls.filter(call=>call.route==='/writes/enqueue').length,1);
 });
}

test('journal notification failure after retaining a job still returns true',t=>{
 const {bridge}=fixture(t,{journal:true});
 t.mock.method(globalThis,'setTimeout',()=>{throw Error('synthetic timer failure');});
 assert.equal(schedule(bridge,'request',{...state,writePolicy:policy,writeAdmission:{jobId:'retained-job',status:'retry_wait'}}),true);
 assert.equal(bridge.diagnostics().queuedWrites,1);
});

test('growth duplicate execution rejects before enqueueing another participation task',async t=>{
 const ingested=[];
 const growth=createGrowthEvidence({accountScope:ACCOUNT,enabled:()=>true,allowed:()=>true,executionAuthority:{attest:async()=>''},runImpl:async(action,body)=>{ingested.push({action,body});return {ok:true};}});
 t.after(()=>growth.dispose());
 let scope={observations,batchId:'d'.repeat(64),generation:0,sessionId:'session',turnId:'turn',callId:'call',toolId:'wechat_file_receive',adapter:EXECUTION_ADAPTER},token,completed;
 const finish=executionReporter(event=>{
  if(event.phase==='start'){scope={...scope,resourceKey:event.resourceKey};return token=growth.callStarted(CHAT,scope);}
  completed=withExecutionContext(event,{batchId:scope.batchId,turnId:scope.turnId});
 },{toolName:'wechat_file_receive',capability:'file_receive',resource:'synthetic-resource'});
 assert.equal(typeof token,'string');
 assert.equal(growth.pending,1);
 assert.equal(growth.callStarted(CHAT,scope),null);
 assert.equal(growth.pending,1);
 await growth.drain();assert.equal(ingested.length,1);
 assert.equal(growth.callStarted(CHAT,scope),null);
 await growth.drain();assert.equal(ingested.length,1);
 finish(fileExecutionResult('wechat_file_receive',{status:'ready',path:'synthetic',size:1,id:SOURCE}));
 assert.equal((await growth.completed(CHAT,completed)).ok,true);
 await growth.drain();const before=ingested.length;
 assert.equal(growth.callStarted(CHAT,scope),null);
 await growth.drain();assert.equal(ingested.length,before);
});

test('growth task queue capacity rejects only the new request and accepted tasks keep completion promises',async t=>{
 let release;const held=new Promise(resolve=>{release=resolve;});let ran=0;
 const growth=createGrowthEvidence({accountScope:ACCOUNT,enabled:()=>true,allowed:()=>true,runImpl:async()=>{ran++;await held;return {ok:true};}});
 t.after(()=>growth.dispose());
 const accepted=Array.from({length:64},()=>growth.select(CHAT,{}));
 assert.equal(growth.pending,64);
 assert.equal((await growth.select(CHAT,{})).error,'growth_queue_full');
 assert.equal(growth.pending,64);
 release();assert.ok((await Promise.all(accepted)).every(result=>result.ok));
 await growth.drain();assert.equal(growth.pending,0);assert.equal(ran,64);
});

test('growth task completion can fail after admission, while disabled and invalid requests enqueue nothing',async t=>{
 let enabled=false,ran=0;
 const growth=createGrowthEvidence({accountScope:ACCOUNT,enabled:()=>enabled,allowed:()=>true,runImpl:async()=>{ran++;throw Error('synthetic storage busy');}});
 t.after(()=>growth.dispose());
 assert.equal((await growth.select(CHAT,{})).disabled,true);assert.equal(growth.pending,0);
 enabled=true;
 assert.equal((await growth.validateFacts(CHAT,{subjectIds:['invalid']})).error,'growth_invalid_request');assert.equal(growth.pending,0);
 const accepted=growth.select(CHAT,{});assert.equal(growth.pending,1);
 assert.equal((await accepted).error,'growth_unavailable');
 await growth.drain();assert.equal(growth.pending,0);assert.equal(ran,1);
 const cancelled=growth.select(CHAT,{});growth.dispose();
 assert.equal((await cancelled).disabled,true);
 assert.equal((await growth.select(CHAT,{})).disabled,true);
 await growth.drain();assert.equal(growth.pending,0);assert.equal(ran,1);
});

// Private scheduling helpers have no public return-value surface. Expose only
// their names in an in-memory module copy so the real bodies can be checked.
async function helperModule(relative,transform){
 const url=new URL(relative,import.meta.url),source=await fs.readFile(url,'utf8');
 const resolved=source.replace(/from '(\.[^']+)'/g,(_,name)=>`from '${new URL(name,url).href}'`);
 return import('data:text/javascript;base64,'+Buffer.from(transform(resolved,url)).toString('base64'));
}

test('recovery timer returns true for enqueue, earlier timer dedup, and unref failure; false after shutdown',async t=>{
 t.mock.method(Date,'now',()=>1000); // The module's clock reads Date.now; factory has no `now` option.
 const {createMemoryBridge:factory}=await helperModule('../core/memory/MemoryRecall.mjs',source=>source.replace('return {recallTurn,scheduleExtract,','return {scheduleRecovery,recallTurn,scheduleExtract,'));
 const timers=[];
 let fail=false,failClear=false;
 t.mock.method(globalThis,'setTimeout',(callback,delay)=>{if(fail)throw Error('synthetic timer failure');const timer={callback,delay,unref(){throw Error('synthetic unref failure');}};timers.push(timer);return timer;});
 t.mock.method(globalThis,'clearTimeout',()=>{if(failClear)throw Error('synthetic clear failure');});
 const bridge=factory({accountScope:ACCOUNT,config:config(true),authorityTransport:async()=>({items:[]})});
 t.after(()=>bridge.dispose());
 assert.equal(timers.length,1);
 assert.equal(bridge.scheduleRecovery(5000),true);assert.equal(timers.length,1);
 fail=true;assert.equal(bridge.scheduleRecovery(0),true);assert.equal(timers.length,1);
 fail=false;
 assert.equal(bridge.scheduleRecovery(0),true);assert.equal(timers.length,2);
 failClear=true;
 assert.equal(bridge.scheduleRecovery(-1),true);assert.equal(timers.length,3);
 timers[1].callback(); // A superseded timer must not erase its replacement.
 fail=true;assert.equal(bridge.scheduleRecovery(-2),true);assert.equal(timers.length,3);
 fail=false;failClear=false;
 bridge.dispose();assert.equal(bridge.scheduleRecovery(0),false);assert.equal(timers.length,3);
 fail=true;
 const unscheduled=factory({accountScope:ACCOUNT,config:config(true),authorityTransport:async()=>({items:[]})});
 assert.equal(unscheduled.scheduleRecovery(0),false);
 fail=false;assert.equal(unscheduled.scheduleRecovery(0),true);
 unscheduled.dispose();
});

test('receipt pruning timer returns true only for retained timer work, including unref failure',async t=>{
 const {ReceiptCorrelation}=await helperModule('../platform/components/qq-bridge/src/core/receipt-correlation.js',source=>source.replaceAll('#schedule','scheduleForTest').replace("const ROOT = path.resolve(import.meta.dirname, '../../../../..');","const ROOT='/tmp/schedule-admission-unused';"));
 const timers=[];
 let fail=false,failClear=false;
 t.mock.method(globalThis,'setTimeout',(callback,delay)=>{if(fail)throw Error('synthetic timer failure');const timer={callback,delay,unref(){throw Error('synthetic unref failure');}};timers.push(timer);return timer;});
 t.mock.method(globalThis,'clearTimeout',()=>{if(failClear)throw Error('synthetic clear failure');});
 const store=new ReceiptCorrelation({enabled:true,root:'/tmp/schedule-admission-unused',now:()=>1000});
 const ledger={batches:{one:{expiresAt:1200}}};
 assert.equal(store.scheduleForTest({batches:{}}),false);
 fail=true;assert.equal(store.scheduleForTest(ledger),false);
 fail=false;
 assert.equal(store.scheduleForTest(ledger),true);
 assert.equal(timers.at(-1).delay,200);
 fail=true;assert.equal(store.scheduleForTest(ledger),true);assert.equal(timers.length,1);
 fail=false;
 failClear=true;
 assert.equal(store.scheduleForTest(ledger),true);
 assert.equal(timers.length,2);
 timers[0].callback(); // A late callback cannot clear the active replacement.
 fail=true;assert.equal(store.scheduleForTest(ledger),true);assert.equal(timers.length,2);
 fail=false;failClear=false;
 store.disable();assert.equal(store.scheduleForTest(ledger),false);assert.equal(timers.length,2);
});
}

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {Worker} from 'node:worker_threads';
import {EventEmitter} from 'node:events';
import {spawnSync} from 'node:child_process';
import {pathToFileURL} from 'node:url';
import {ReceiptCorrelation,ReceiptCorrelationWorker,receiptScope,receiptSourceFence,readStoredReceiptEvidence} from '../platform/components/qq-bridge/src/core/receipt-correlation.js';
import {SocialEngine} from '../platform/components/qq-bridge/src/core/social-engine.js';
import {MessageBuffer} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import {receiptWindowFromRef,hostReceiptProof} from '../platform/packages/dsh-social-bridge-plugin/receipt-correlation-contract.mjs';
const H=n=>n.toString(16).padStart(64,'0'),KEY='wechat:private:123',BASE=path.resolve(import.meta.dirname,'../runtime/test-data'),MODULE=pathToFileURL(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js')).href;
function fixture(t){
  fs.mkdirSync(BASE,{recursive:true});const root=fs.mkdtempSync(path.join(BASE,'receipt-r5-')),closers=[];
  t.after(async()=>{for(const close of closers.reverse())await close();assert.ok(root.startsWith(BASE+path.sep));fs.rmSync(root,{recursive:true,force:true});});
  const source=path.join(root,'state/social-messages.json'),buffer=new MessageBuffer(source),row=buffer.append({platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'original',text:'explicit original source',timestamp:Date.now()/1000}),scope=receiptScope(KEY,row),input={batchId:H(1),...scope,rowIds:[row.id],throughId:row.id,windowStartedAt:Math.floor(row.timestamp*1000),sources:memoryObservations(KEY,[row]).map(({sourceId,subjectId})=>({sourceId,subjectId})),parts:[{deliveryId:H(2),kind:'text'}]};
  return {root,closers,source,buffer,row,scope,input,file:path.join(root,'state/receipt-correlation/associations.json')};
}
function pausedFactory(ctx,phase='published'){let worker,resolve;const paused=new Promise(done=>resolve=done);return {paused,worker:()=>worker,factory:options=>{
  const script=`const fs=require('node:fs'),{parentPort}=require('node:worker_threads'),unlink=fs.unlinkSync,rename=fs.renameSync,file=${JSON.stringify(ctx.file)};fs.unlinkSync=(name,...args)=>{if(${JSON.stringify(phase)}==='published'&&name===file+'.lock'){parentPort.postMessage({kind:'test-pause'});Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,10000);}return unlink(name,...args);};fs.renameSync=(from,to,...args)=>{const value=rename(from,to,...args);if(${JSON.stringify(phase)}==='ticket'&&String(to).includes('ticket.')){parentPort.postMessage({kind:'test-pause'});Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,10000);}return value;};import(${JSON.stringify(MODULE)});`;
  worker=new Worker(script,{...options,eval:true});worker.on('message',message=>{if(message.kind==='test-pause')resolve();});return worker;
}};}
async function reached(promise){let timer;try{await Promise.race([promise,new Promise((_,reject)=>timer=setTimeout(()=>reject(Error('worker barrier not reached')),5000))]);}finally{clearTimeout(timer);}}

test('R5 source authority: deletion after final check cannot become current complete after publication',async t=>{
  const ctx=fixture(t),window=receiptWindowFromRef(ctx.scope.chatRef,ctx.input),input={...ctx.input,requestBatchId:ctx.input.batchId,hostProof:hostReceiptProof({window,sessionId:'host-session',turnId:'native-turn',batchId:ctx.input.batchId,status:'completed',admitted:true,decision:'reply',final:true})};
  const factory=options=>new Worker(`const fs=require('node:fs'),rename=fs.renameSync;let deleted=false;fs.renameSync=(from,to,...args)=>{if(to===${JSON.stringify(ctx.file)}&&!deleted){deleted=true;fs.writeFileSync(${JSON.stringify(ctx.source)},JSON.stringify({version:1,chats:{${JSON.stringify(KEY)}:[]}}));}return rename(from,to,...args);};import(${JSON.stringify(MODULE)});`,{...options,eval:true});
  const store=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:factory});ctx.closers.push(()=>store.disable());const ack=await store.recordBatch(input);await store.recordPart({batchId:input.batchId,...ctx.scope,deliveryId:H(2),delivery:{accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id',message_id:'9001'}}}});
  const audit=await store.read({batchId:input.batchId,...ctx.scope});t.diagnostic(JSON.stringify({recorded:ack.recorded,sourceState:ack.sourceState??null,captureState:audit.captureState,chain:audit.receiptChainState}));
  assert.notEqual(audit.captureState,'current');assert.notEqual(audit.receiptChainState,'complete');assert.equal(ack.sourceState,'historical');
});

test('R5 dynamic owners: an earlier worker can recover a later terminated owner',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  const earlier=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>earlier.disable());await earlier.flush();
  const controlled=pausedFactory(ctx),later=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>later.disable());const pending=later.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);await controlled.worker().terminate();await pending;
  const result=await earlier.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});assert.equal(result.recorded,true,JSON.stringify(result));
});

test('R5 conditional initialization fault: listener registration failure terminates each actual worker and releases slots',async t=>{
  const ctx=fixture(t),workers=[];
  for(let attempt=0;attempt<260;attempt++){
    const before=workers.length;let exit;const stopped=new Promise(done=>exit=done);
    const failed=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:options=>{const worker=new Worker('setInterval(()=>{},1000)',{...options,eval:true});workers.push(worker);EventEmitter.prototype.on.call(worker,'exit',exit);const on=worker.on;let injected=false;worker.on=function(...args){if(!injected){injected=true;throw Error('conditional listener registration fault');}return on.apply(this,args);};return worker;}});
    assert.equal(failed.status.code,'worker_unavailable');await failed.disable();if(workers.length>before)await stopped;
  }
  assert.ok(workers.every(worker=>worker.threadId===-1));const healthy=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>healthy.disable());const result=await healthy.flush();assert.equal(result.status,'flushed',JSON.stringify(result));
});


for(const phase of ['published','ticket'])for(const order of ['A-first','B-first'])test('R5 dynamic lifecycle fence: '+order+' / '+phase+' protects live B and lets existing A recover after exit',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  if(phase==='ticket'){
    const child=spawnSync(process.execPath,['--input-type=module','-e',`import fs from 'node:fs';const file=${JSON.stringify(ctx.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));`],{encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  }
  const controlled=pausedFactory(ctx,phase);let a,b;
  const makeA=()=>{a=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>a.disable());return a.flush();};
  const makeB=()=>{b=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>b.disable());return b.flush();};
  if(order==='A-first'){await makeA();await makeB();}else{await makeB();await makeA();}
  const pending=b.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);const intent=fs.readFileSync(ctx.file+'.lock');
  assert.equal((await a.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'})).code,'write_locked');assert.deepEqual(fs.readFileSync(ctx.file+'.lock'),intent);
  await controlled.worker().terminate();await pending;assert.equal((await a.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'})).recorded,true);assert.equal(fs.existsSync(ctx.file+'.lock'),false);
});

test('R5 dynamic lifecycle fence: one existing worker recovers three successively created terminated owners',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});seed.recordBatch(ctx.input);seed.disable();const a=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>a.disable());await a.flush();
  for(let round=0;round<3;round++){
    const controlled=pausedFactory(ctx),b=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>b.disable());const pending=b.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);await controlled.worker().terminate();await pending;assert.equal((await a.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'})).recorded,true);
  }
});

for(const point of ['message-listener','error-listener','unref'])test('R5 initialization rollback: '+point+' failure has a terminal actual worker and a reusable registry',async t=>{
  const ctx=fixture(t);let actual;
  const failed=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:options=>{
    actual=new Worker('setInterval(()=>{},1000)',{...options,eval:true});const on=actual.on;
    actual.on=function(name,...args){if(point===name+'-listener')throw Error('conditional listener setup failure');return on.call(this,name,...args);};
    if(point==='unref')actual.unref=()=>{throw Error('conditional unref setup failure');};return actual;
  }});
  assert.equal(failed.status.code,'worker_unavailable');await failed.disable();assert.equal(actual.threadId,-1);const healthy=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>healthy.disable());assert.equal((await healthy.flush()).status,'flushed');
});

function completedInput(ctx){const window=receiptWindowFromRef(ctx.scope.chatRef,ctx.input);return {...ctx.input,requestBatchId:ctx.input.batchId,hostProof:hostReceiptProof({window,sessionId:'host-session',turnId:'native-turn',batchId:ctx.input.batchId,status:'completed',admitted:true,decision:'reply',final:true})};}

test('R5 read authority: direct store read/find/latest and host recovery cannot promote a missing source',async t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());const input=completedInput(ctx);assert.equal(store.recordBatch(input).sourceState,'current');store.recordPart({batchId:input.batchId,...ctx.scope,deliveryId:H(2),delivery:{accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id',message_id:'9002'}}}});
  fs.writeFileSync(ctx.source,JSON.stringify({version:1,chats:{[KEY]:[]}}));
  for(const result of [store.read({batchId:input.batchId,...ctx.scope}),store.findByDelivery({deliveryId:H(2),...ctx.scope}),store.latest(ctx.scope)]){assert.equal(result.sourceState,'historical');assert.equal(result.authority,'historical_snapshot_only');}
  assert.deepEqual(await readStoredReceiptEvidence({root:ctx.root,accountRef:ctx.scope.accountRef,chatKey:KEY,windowId:receiptWindowFromRef(ctx.scope.chatRef,ctx.input).windowId}),[]);
});

test('R5 read fence: a ledger commit replacement during source validation is not current',t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());store.recordBatch(ctx.input);const record=store.read({batchId:ctx.input.batchId,...ctx.scope}).record,read=fs.readFileSync;let changed=false;
  try{fs.readFileSync=(file,...args)=>{const value=read(file,...args);if(String(file)===ctx.source&&!changed){changed=true;const ledger=JSON.parse(read(ctx.file));ledger.commitId=crypto.randomUUID();fs.writeFileSync(ctx.file,JSON.stringify(ledger));}return value;};assert.equal(receiptSourceFence({root:ctx.root,record}).sourceState,'historical');}
  finally{fs.readFileSync=read;}
  assert.equal(changed,true);assert.equal(receiptSourceFence({root:ctx.root,record}).sourceState,'current');
});

test('R5 read linearization: a returned witness is as-of its source snapshot, never a lease or reusable cache',t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());store.recordBatch(ctx.input);const record=store.read({batchId:ctx.input.batchId,...ctx.scope}).record,read=fs.readFileSync;let changed=false,witness;
  try{fs.readFileSync=(file,...args)=>{const value=read(file,...args);if(String(file)===ctx.source&&!changed){changed=true;fs.writeFileSync(ctx.source,JSON.stringify({version:1,chats:{[KEY]:[]}}));}return value;};witness=receiptSourceFence({root:ctx.root,record});}
  finally{fs.readFileSync=read;}
  assert.equal(changed,true);assert.equal(witness.sourceState,'current');assert.match(witness.sourceVersion,/^[a-f0-9]{64}$/);assert.ok(Number.isSafeInteger(witness.sourceCheckedAt));assert.equal(receiptSourceFence({root:ctx.root,record}).sourceState,'historical');
});


test('R5 initialization rollback: an already-stopped factory result does not create an impossible exit wait',async t=>{
  const ctx=fixture(t),stopped=new Worker('0',{eval:true});await stopped.terminate();assert.equal(stopped.threadId,-1);
  const failed=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:()=>stopped});assert.equal(failed.status.code,'worker_unavailable');await failed.disable();const live=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>live.disable());assert.equal((await live.flush()).status,'flushed');
});

test('R5 unknown evidence: an absent ledger cannot be described as a checked current or historical record',t=>{
  const ctx=fixture(t),witness=receiptSourceFence({root:ctx.root,batchId:ctx.input.batchId,...ctx.scope,windowId:receiptWindowFromRef(ctx.scope.chatRef,ctx.input).windowId});assert.equal(witness.sourceState,'unknown');assert.equal(witness.sourceCheckedAt,null);assert.equal(witness.sourceVersion,null);
});


test('R5 source-write compatibility: explicit receipt activation alone enables bounded atomic-replace sharing retries',async t=>{
  if(process.platform!=='win32'){t.diagnostic('Windows-only sharing fault injection');return;}
  const ctx=fixture(t),rename=fs.renameSync;let denied=0;
  const message={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'replacement-off',text:'new source',timestamp:Date.now()/1000};
  try{fs.renameSync=(from,to,...args)=>{if(to===ctx.source&&denied++===0)throw Object.assign(Error('one sharing conflict'),{code:'EPERM'});return rename(from,to,...args);};assert.throws(()=>ctx.buffer.append(message),{code:'EPERM'});}
  finally{fs.renameSync=rename;}
  const engine=new SocialEngine({buffer:ctx.buffer,receiptCorrelation:{enabled:true,root:ctx.root},decide:async()=>{throw Error('no model calls');},send:async()=>{throw Error('no sends');}});ctx.closers.push(async()=>{engine.stop();await engine.receiptCorrelation.disable();});denied=0;
  try{fs.renameSync=(from,to,...args)=>{if(to===ctx.source&&denied++===0)throw Object.assign(Error('one sharing conflict'),{code:'EPERM'});return rename(from,to,...args);};ctx.buffer.append({...message,message_id:'replacement-on'});}
  finally{fs.renameSync=rename;}
  assert.equal(denied,2);assert.ok(JSON.parse(fs.readFileSync(ctx.source)).chats[KEY].some(row=>row.message_id==='replacement-on'));
  engine.stop();await engine.receiptCorrelation.disable();assert.equal(ctx.buffer.receiptReadGuard(),false);
});

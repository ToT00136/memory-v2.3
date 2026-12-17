import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import {Worker} from 'node:worker_threads';
import {spawnSync} from 'node:child_process';
import {pathToFileURL} from 'node:url';
import {ReceiptCorrelation,ReceiptCorrelationWorker,receiptScope} from '../platform/components/qq-bridge/src/core/receipt-correlation.js';
import {MessageBuffer} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';

const H=n=>n.toString(16).padStart(64,'0'),KEY='wechat:private:123',BASE=os.tmpdir(),MODULE=pathToFileURL(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js')).href;
function fixture(t,at=Date.now()){
  fs.mkdirSync(BASE,{recursive:true});const root=fs.mkdtempSync(path.join(BASE,'receipt-r4-')),closers=[];
  t.after(async()=>{for(const close of closers.reverse())await close();assert.ok(root.startsWith(BASE+path.sep));fs.rmSync(root,{recursive:true,force:true});});
  const buffer=new MessageBuffer(path.join(root,'state/social-messages.json')),message={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'source-one',text:'explicit original source',timestamp:at/1000},row=buffer.append(message),scope=receiptScope(KEY,row);
  const input={batchId:H(1),...scope,rowIds:[row.id],throughId:row.id,windowStartedAt:Math.floor(row.timestamp*1000),sources:memoryObservations(KEY,[row]).map(({sourceId,subjectId})=>({sourceId,subjectId})),parts:[{deliveryId:H(2),kind:'text'}]};
  return {root,closers,buffer,row,scope,input,file:path.join(root,'state/receipt-correlation/associations.json')};
}
function pausedFactory(ctx,phase){
  let resolve;const paused=new Promise(done=>resolve=done);let worker;
  const factory=options=>{
    const script=`const fs=require('node:fs'),{parentPort}=require('node:worker_threads'),unlink=fs.unlinkSync,rename=fs.renameSync,file=${JSON.stringify(ctx.file)};function pause(){parentPort.postMessage({kind:'test-pause'});Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,10000);}fs.unlinkSync=(name,...args)=>{if(${JSON.stringify(phase)}==='published'&&name===file+'.lock')pause();return unlink(name,...args);};fs.renameSync=(from,to,...args)=>{const value=rename(from,to,...args);if(${JSON.stringify(phase)}==='ticket'&&String(to).includes('ticket.'))pause();return value;};import(${JSON.stringify(MODULE)});`;
    worker=new Worker(script,{...options,eval:true});worker.on('message',message=>{if(message.kind==='test-pause')resolve();});return worker;
  };
  return {factory,paused,worker:()=>worker};
}
async function reached(promise){let timer;try{await Promise.race([promise,new Promise((_,reject)=>timer=setTimeout(()=>reject(Error('worker barrier not reached')),5000))]);}finally{clearTimeout(timer);}}

for(const phase of ['published','ticket'])test('R4 worker lifecycle: terminate '+phase+' owner while host PID remains alive',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  if(phase==='ticket'){
    const child=spawnSync(process.execPath,['--input-type=module','-e',`import fs from 'node:fs';const file=${JSON.stringify(ctx.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));`],{encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  }
  const controlled=pausedFactory(ctx,phase),first=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>first.disable());
  const pending=first.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);await controlled.worker().terminate();await pending;
  const next=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>next.disable());const result=await next.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});
  assert.equal(result.recorded,true,JSON.stringify(result));assert.equal(fs.existsSync(ctx.file+'.lock'),false);assert.deepEqual(fs.readdirSync(ctx.file+'.recovery'),[]);
});

test('R4 published lock unlink: one EPERM neither strands the same process nor repeats the write',t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());assert.equal(store.recordBatch(ctx.input).recorded,true);
  const unlink=fs.unlinkSync,platform=Object.getOwnPropertyDescriptor(process,'platform');let injected=0;
  // Exercise the documented Windows sharing-error retry on every test host.
  Object.defineProperty(process,'platform',{...platform,value:'win32'});
  try{fs.unlinkSync=(file,...args)=>{if(file===ctx.file+'.lock'&&injected++===0)throw Object.assign(Error('one sharing denial'),{code:'EPERM'});return unlink(file,...args);};
    const first=store.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});assert.equal(first.recorded,true,JSON.stringify(first));
  }finally{fs.unlinkSync=unlink;Object.defineProperty(process,'platform',platform);}
  const again=store.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});assert.equal(again.recorded,true,JSON.stringify(again));assert.equal(fs.existsSync(ctx.file+'.lock'),false);
});

for(const mode of ['store','worker'])test('R4 source boundary: '+mode+' rejects a renewed clock after old batch deletion',async t=>{
  const old=Date.now()-31*86400000,ctx=fixture(t,old);let now=old;
  const seed=new ReceiptCorrelation({enabled:true,root:ctx.root,now:()=>now});assert.equal(seed.recordBatch(ctx.input).recorded,true);now=Date.now();seed.pruneExpired();assert.equal(seed.read({batchId:ctx.input.batchId,...ctx.scope}).recorded,false);seed.disable();
  const store=mode==='store'?new ReceiptCorrelation({enabled:true,root:ctx.root}):new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());
  const replay=await store.recordBatch({...ctx.input,windowStartedAt:Date.now()});assert.equal(replay.recorded,false,JSON.stringify(replay));assert.equal((await store.read({batchId:ctx.input.batchId,...ctx.scope})).recorded,false);
});


for(const phase of ['published','ticket'])test('R4 lifecycle fence: a live '+phase+' owner is preserved until its actual exit, including an already-created replacement',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  if(phase==='ticket'){
    const child=spawnSync(process.execPath,['--input-type=module','-e',`import fs from 'node:fs';const file=${JSON.stringify(ctx.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));`],{encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  }
  const controlled=pausedFactory(ctx,phase),first=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>first.disable());
  const pending=first.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);const locked=fs.readFileSync(ctx.file+'.lock');
  const next=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>next.disable());const before=await next.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});assert.equal(before.code,'write_locked');assert.deepEqual(fs.readFileSync(ctx.file+'.lock'),locked);
  await controlled.worker().terminate();await pending;const after=await next.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});assert.equal(after.recorded,true,JSON.stringify(after));
});

test('R4 lock ownership: reentrant same-thread code cannot steal an active published owner',t=>{
  const ctx=fixture(t),first=new ReceiptCorrelation({enabled:true,root:ctx.root}),second=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>first.disable(),()=>second.disable());assert.equal(first.recordBatch(ctx.input).recorded,true);
  const unlink=fs.unlinkSync;let intervened=false;
  try{fs.unlinkSync=(file,...args)=>{if(file===ctx.file+'.lock'&&!intervened){intervened=true;assert.equal(second.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'}).code,'write_locked');}return unlink(file,...args);};assert.equal(first.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'}).recorded,true);}
  finally{fs.unlinkSync=unlink;}
  assert.equal(intervened,true);
});

test('R4 published residue: repaired IO permits exact same-instance commit cleanup without replay',t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());assert.equal(store.recordBatch(ctx.input).recorded,true);const unlink=fs.unlinkSync;
  try{fs.unlinkSync=(file,...args)=>{if(file===ctx.file+'.lock')throw Object.assign(Error('cleanup unavailable'),{code:'EIO'});return unlink(file,...args);};assert.equal(store.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'}).recorded,false);}
  finally{fs.unlinkSync=unlink;}
  const committed=JSON.parse(fs.readFileSync(ctx.file)).commitId,intent=JSON.parse(fs.readFileSync(ctx.file+'.lock'));assert.equal(committed,intent.commitId);
  const next=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>next.disable());assert.equal(next.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'}).recorded,true);assert.equal(fs.existsSync(ctx.file+'.lock'),false);
});

test('R4 unknown ownership: a live PID with an unknown instance token is never reclaimed',t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());assert.equal(store.recordBatch(ctx.input).recorded,true);
  const intent={version:3,commitId:JSON.parse(fs.readFileSync(ctx.file)).commitId,ownerPid:process.pid,ownerId:crypto.randomUUID(),ownerThreadId:999999,state:'writing'};fs.writeFileSync(ctx.file+'.lock',JSON.stringify(intent));
  assert.equal(store.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'}).code,'write_locked');assert.deepEqual(JSON.parse(fs.readFileSync(ctx.file+'.lock')),intent);
});

const mutations={
  account:input=>({...input,accountRef:H(999)}),
  chat:input=>({...input,chatRef:receiptScope('wechat:private:456',{self_id:'101'}).chatRef}),
  member:input=>({...input,sources:input.sources.map(ref=>({...ref,subjectId:H(998)}))}),
  source:input=>({...input,sources:input.sources.map(ref=>({...ref,sourceId:H(997)}))}),
  omittedSource:input=>({...input,sources:[]}),
  clock:input=>({...input,windowStartedAt:input.windowStartedAt+1}),
  missingRow:input=>{const id=crypto.randomUUID();return {...input,rowIds:[id],throughId:id};},
};
for(const mode of ['store','worker'])for(const [name,mutate]of Object.entries(mutations))test('R4 source fence: '+mode+' rejects '+name+' substitution at first write',async t=>{
  const ctx=fixture(t),store=mode==='store'?new ReceiptCorrelation({enabled:true,root:ctx.root}):new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());
  const result=await store.recordBatch(mutate(ctx.input));assert.equal(result.recorded,false,JSON.stringify(result));assert.equal(fs.existsSync(ctx.file),false);
});

for(const defect of ['absent','missingTime','duplicateId','outgoing','reversed'])test('R4 source evidence: '+defect+' cannot acquire a fallback clock or source authority',async t=>{
  const ctx=fixture(t),file=path.join(ctx.root,'state/social-messages.json');
  if(defect==='absent')fs.unlinkSync(file);else{
    const saved=JSON.parse(fs.readFileSync(file)),rows=saved.chats[KEY];
    if(defect==='missingTime')delete rows[0].timestamp;
    if(defect==='duplicateId')rows.push({...rows[0]});
    if(defect==='outgoing')rows[0].outgoing=true;
    if(defect==='reversed'){
      const another={...rows[0],id:crypto.randomUUID(),message_id:'second-source'};rows.push(another);ctx.input.rowIds=[another.id,rows[0].id];ctx.input.throughId=rows[0].id;ctx.input.sources=memoryObservations(KEY,[another,rows[0]]).map(({sourceId,subjectId})=>({sourceId,subjectId}));
    }
    fs.writeFileSync(file,JSON.stringify(saved));
  }
  const store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());assert.equal(store.recordBatch(ctx.input).recorded,false);assert.equal(fs.existsSync(ctx.file),false);
});

for(const change of ['timestamp','member','text'])test('R4 source snapshot: concurrent '+change+' change before publish aborts without an acknowledged or stranded record',t=>{
  const ctx=fixture(t),file=path.join(ctx.root,'state/social-messages.json'),original=fs.readFileSync(file),open=fs.openSync;let changed=false;
  const store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());
  try{fs.openSync=(name,...args)=>{const fd=open(name,...args);if(String(name).startsWith(ctx.file+'.')&&String(name).endsWith('.tmp')&&!changed){changed=true;const data=JSON.parse(fs.readFileSync(file)),row=data.chats[KEY][0];if(change==='timestamp')row.timestamp+=1;if(change==='member')row.sender_id='456';if(change==='text')row.text='changed original content';fs.writeFileSync(file,JSON.stringify(data));}return fd;};
    const result=store.recordBatch(ctx.input);assert.equal(result.recorded,false);assert.equal(result.code,'source_changed');
  }finally{fs.openSync=open;}
  assert.equal(changed,true);assert.equal(fs.existsSync(ctx.file),false);assert.equal(fs.existsSync(ctx.file+'.lock'),false);fs.writeFileSync(file,original);assert.equal(store.recordBatch(ctx.input).recorded,true);
});

test('R4 source snapshot: unrelated append and processing flags do not change the verified selected source',t=>{
  const ctx=fixture(t),file=path.join(ctx.root,'state/social-messages.json'),open=fs.openSync;let changed=false;const store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());
  try{fs.openSync=(name,...args)=>{const fd=open(name,...args);if(String(name).startsWith(ctx.file+'.')&&String(name).endsWith('.tmp')&&!changed){changed=true;const data=JSON.parse(fs.readFileSync(file));data.chats[KEY][0].processed=true;data.chats[KEY].push({...data.chats[KEY][0],id:crypto.randomUUID(),message_id:'other-source',text:'other content'});fs.writeFileSync(file,JSON.stringify(data));}return fd;};assert.equal(store.recordBatch(ctx.input).recorded,true);}
  finally{fs.openSync=open;}
  assert.equal(changed,true);assert.deepEqual(store.read({batchId:ctx.input.batchId,...ctx.scope}).record.sources,ctx.input.sources);
});


test('R4 lifecycle recovery: three real recovery-worker terminations still permit a later acknowledged write',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  const child=spawnSync(process.execPath,['--input-type=module','-e',`import fs from 'node:fs';const file=${JSON.stringify(ctx.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));`],{encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  for(let restart=0;restart<3;restart++){
    const controlled=pausedFactory(ctx,'ticket'),store=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>store.disable());const pending=store.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);await controlled.worker().terminate();assert.equal((await pending).recorded,false);
  }
  const next=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>next.disable());assert.equal((await next.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'})).recorded,true);assert.deepEqual(fs.readdirSync(ctx.file+'.recovery'),[]);assert.equal(fs.existsSync(ctx.file+'.lock'),false);
});

test('R4 disable boundary: terminal lifecycle evidence is RAM-only and does not perform disabled IO',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  const controlled=pausedFactory(ctx,'published'),store=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>store.disable());const pending=store.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);
  const published=fs.readFileSync(ctx.file),intent=fs.readFileSync(ctx.file+'.lock');await store.disable();assert.equal((await pending).recorded,false);assert.deepEqual(fs.readFileSync(ctx.file),published);assert.deepEqual(fs.readFileSync(ctx.file+'.lock'),intent);
  assert.equal((await store.recordBatch(ctx.input)).status,'disabled');assert.deepEqual(fs.readFileSync(ctx.file),published);
  const next=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>next.disable());assert.equal((await next.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'})).recorded,true);
});

for(const mode of ['store','worker'])test('R4 group source fence: '+mode+' derives the actual member and refuses a different member claim',async t=>{
  const ctx=fixture(t),key='wechat:group:789',row=ctx.buffer.append({platform:'wechat',kind:'group',conversation_id:'789',self_id:'101',sender_id:'456',sender_key:H(101),message_id:'group-original',text:'member-owned source',timestamp:Date.now()/1000}),scope=receiptScope(key,row),input={...ctx.input,...scope,rowIds:[row.id],throughId:row.id,windowStartedAt:Math.floor(row.timestamp*1000),sources:memoryObservations(key,[row]).map(({sourceId,subjectId})=>({sourceId,subjectId}))};
  const store=mode==='store'?new ReceiptCorrelation({enabled:true,root:ctx.root}):new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());
  const bad={...input,sources:memoryObservations(key,[{...row,sender_key:H(102)}]).map(({sourceId,subjectId})=>({sourceId,subjectId}))};assert.equal((await store.recordBatch(bad)).recorded,false);const valid=await store.recordBatch(input);assert.equal(valid.recorded,true);assert.deepEqual(valid.record.sources,input.sources);assert.equal(valid.record.sources[0].subjectId,H(101));
});


test('R4 source rejection: an unproven duplicate cannot poison a previously valid association',t=>{
  const ctx=fixture(t),store=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>store.disable());assert.equal(store.recordBatch(ctx.input).recorded,true);const before=fs.readFileSync(ctx.file);
  const result=store.recordBatch({...ctx.input,sources:[{sourceId:H(991),subjectId:H(992)}]});assert.equal(result.recorded,false);assert.deepEqual(fs.readFileSync(ctx.file),before);assert.equal(store.read({batchId:ctx.input.batchId,...ctx.scope}).record.conflict,false);
});


for(const phase of ['published','ticket'])test('R4 direct store recovery: parent exit evidence authorizes a new sync store after '+phase+' worker termination',async t=>{
  const ctx=fixture(t),seed=new ReceiptCorrelation({enabled:true,root:ctx.root});assert.equal(seed.recordBatch(ctx.input).recorded,true);seed.disable();
  if(phase==='ticket'){
    const child=spawnSync(process.execPath,['--input-type=module','-e',`import fs from 'node:fs';const file=${JSON.stringify(ctx.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));`],{encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  }
  const controlled=pausedFactory(ctx,phase),worker=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:controlled.factory});ctx.closers.push(()=>worker.disable());const pending=worker.recordPart({batchId:ctx.input.batchId,...ctx.scope,deliveryId:H(2),state:'unknown'});await reached(controlled.paused);await controlled.worker().terminate();await pending;
  const direct=new ReceiptCorrelation({enabled:true,root:ctx.root});ctx.closers.push(()=>direct.disable());const result=direct.recordBatch({...ctx.input,batchId:H(900),parts:[]});assert.equal(result.recorded,true,JSON.stringify(result));assert.equal(fs.existsSync(ctx.file+'.lock'),false);assert.deepEqual(fs.readdirSync(ctx.file+'.recovery'),[]);
});


test('R4 supervisor lifecycle: failed construction cannot exhaust instance ownership slots',async t=>{
  const ctx=fixture(t);
  for(let attempt=0;attempt<260;attempt++){const failed=new ReceiptCorrelationWorker({enabled:true,root:ctx.root,workerFactory:()=>{throw Error('construction failed before worker exists');}});assert.equal(failed.status.code,'worker_unavailable');await failed.disable();}
  const live=new ReceiptCorrelationWorker({enabled:true,root:ctx.root});ctx.closers.push(()=>live.disable());const result=await live.recordBatch(ctx.input);assert.equal(result.recorded,true,JSON.stringify(result));
});

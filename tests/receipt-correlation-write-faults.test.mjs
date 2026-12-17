import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {ReceiptCorrelation,receiptScope} from '../platform/components/qq-bridge/src/core/receipt-correlation.js';
import {MessageBuffer} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';

for(const fault of ['partial-write','fsync'])test('receipt publication fails closed after '+fault,t=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'receipt-write-fault-'));
 const store=new ReceiptCorrelation({enabled:true,root});
 t.after(()=>{store.disable();fs.rmSync(root,{recursive:true,force:true});});
 const key='wechat:private:123',buffer=new MessageBuffer(path.join(root,'state/social-messages.json'));
 const row=buffer.append({platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'synthetic',text:'synthetic source',timestamp:Date.now()/1000});
 const scope=receiptScope(key,row),batchId='1'.repeat(64),deliveryId='2'.repeat(64);
 const input={batchId,...scope,rowIds:[row.id],throughId:row.id,windowStartedAt:Math.floor(row.timestamp*1000),sources:memoryObservations(key,[row]).map(({sourceId,subjectId})=>({sourceId,subjectId})),parts:[{deliveryId,kind:'text'}]};
 assert.equal(store.recordBatch(input).recorded,true);
 const original=fs.readFileSync(store.file),open=fs.openSync,write=fs.writeFileSync,sync=fs.fsyncSync;
 let target, injected=false;
 try{
  fs.openSync=(file,...args)=>{const fd=open(file,...args);if(String(file).startsWith(store.file+'.')&&String(file).endsWith('.tmp'))target=fd;return fd;};
  fs.writeFileSync=(fd,data,...args)=>{if(fault==='partial-write'&&fd===target){injected=true;write(fd,String(data).slice(0,17));throw Object.assign(Error('synthetic disk full'),{code:'ENOSPC'});}return write(fd,data,...args);};
  fs.fsyncSync=fd=>{if(fault==='fsync'&&fd===target){injected=true;throw Object.assign(Error('synthetic sync failure'),{code:'EIO'});}return sync(fd);};
  assert.equal(store.recordPart({batchId,...scope,deliveryId,state:'unknown'}).recorded,false);
 }finally{fs.openSync=open;fs.writeFileSync=write;fs.fsyncSync=sync;}
 assert.equal(injected,true);
 assert.deepEqual(fs.readFileSync(store.file),original,'failed replacement must preserve the prior ledger bytes');
 assert.equal(fs.readdirSync(path.dirname(store.file)).some(name=>name.endsWith('.tmp')),false);
 assert.equal(fs.existsSync(store.file+'.lock'),true,'retain failed write intent for inspection');
 assert.equal(store.read({batchId,...scope}).recorded,false,'do not acknowledge an unresolved write');
});

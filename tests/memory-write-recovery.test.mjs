import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import net from 'node:net';
import {spawnPython} from './python-runtime.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
const BASE=path.resolve(import.meta.dirname,'..'),A='a'.repeat(64),P='b'.repeat(64),S='c'.repeat(64),CHAT='wechat:private:99000001';
const delay=ms=>new Promise(r=>setTimeout(r,ms));
test('durable admission survives a bridge restart and forget cancels an unfinished source',async()=>{
 const parent=path.join(BASE,'runtime/test-data');await fs.mkdir(parent,{recursive:true});const root=await fs.mkdtemp(path.join(parent,'write-recovery-'));
 await fs.mkdir(path.join(root,'config'));await fs.mkdir(path.join(root,'state/weflow'),{recursive:true});
 const holder=net.createServer();await new Promise(r=>holder.listen(0,'127.0.0.1',r));const port=holder.address().port;await new Promise(r=>holder.close(r));
 const config={memory:{enabled:true,port,journal:{enabled:true},retrieval:{enabled:true},embedding:{backend:'lexical',modelDir:'',vendorDir:''},reranker:{enabled:false},organization:{enabled:false},arbiter:{enabled:false}},wechat:{whitelist:{private:[99000001],groups:[]}}};
 await fs.writeFile(path.join(root,'config/wechatagent.json'),JSON.stringify(config));await fs.writeFile(path.join(root,'state/weflow/active-account.json'),JSON.stringify({id:A}));
 const child=spawnPython([path.join(BASE,'services/MemoryService.py'),'--root',root,'--port',String(port)],{windowsHide:true,stdio:['ignore','ignore','pipe']});let token='',errors='';child.stderr.on('data',x=>errors+=x);
 let first,second,third;const rpc=async(route,data)=>{const r=await fetch(`http://127.0.0.1:${port}${route}`,{method:data?'POST':'GET',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},...(data?{body:JSON.stringify({accountScope:A,chatKey:CHAT,...data})}:{}),signal:AbortSignal.timeout(3000)});const j=await r.json();assert.equal(r.status,200,JSON.stringify(j));return j;};
 try{
  for(let i=0;i<50;i++){try{token=(await fs.readFile(path.join(root,'state/memory-token.txt'),'utf8')).trim();await rpc('/health');break;}catch{await delay(100);}}
  let calls=0,invalid=false;const inputs=[];const extractImpl=async input=>{calls++;inputs.push(input);if(invalid)return {malformed:true};return {items:[{subjectId:P,subject:'person',kind:'fact',slot:'study_language',content:'正在学习 Rust',claimText:'我正在学习 Rust',importance:.7,confidence:.9,sourceIds:[input.observations[0].sourceId]}]};};
  const make=busy=>createMemoryBridge({root,accountScope:A,config,isAllowed:()=>true,foregroundBusy:()=>busy,extractImpl,log:{debug(){}}});
  const text='我正在学习 Rust。'+('🙂'.repeat(1300));const obs=[{subjectId:P,subject:'person',sourceId:S,text:'我正在学习 Rust。',sourceText:text,at:Date.now()}];
  first=make(true);const state=await first.recallTurn(CHAT,obs,'persist-before-reply');assert.equal(state.writeAdmission?.status,'pending');first.dispose();first=null;assert.equal(calls,0);
  second=make(false);assert.equal(await second.drain(),true);assert.equal(calls,1);
  const status=await rpc('/writes/status',{requestId:'persist-before-reply'});assert.equal(status.status,'stored');
  const result=await rpc('/recall',{subjectIds:[P],query:'Rust',limit:5});assert.equal(result.items.length,1);
  const evidence=await rpc('/evidence',{subjectIds:[P],memoryIds:[result.items[0].id],expectedGeneration:result.generation,maxChars:1200});assert.equal(evidence.items[0].truncated,true);assert.equal(evidence.items[0].sourceLength,Array.from(text).length);assert.equal(Array.from(evidence.items[0].text).length,1200);
  await second.recallTurn(CHAT,[{...obs[0],sourceId:'f'.repeat(64)}],'confirm-existing');await second.drain();assert.equal(calls,2);assert.ok(inputs[1].existingFacts.some(x=>x.content.includes('Rust')),'recovered jobs rehydrate authoritative facts before extraction');
  second.dispose();second=null;
  third=make(true);const stale=await third.recallTurn(CHAT,[{...obs[0],sourceId:'d'.repeat(64)}],'pending-forget');assert.equal(stale.writeAdmission.status,'pending');
  await rpc('/forget',{subjectId:P});third.dispose();third=null;
  assert.equal((await rpc('/writes/status',{requestId:'pending-forget'})).status,'cancelled');
  second=make(false);await second.drain();assert.equal(calls,2);assert.equal((await rpc('/recall',{subjectIds:[P],query:'Rust'})).items.length,0);
  invalid=true;const bad=await second.recallTurn(CHAT,[{...obs[0],sourceId:'e'.repeat(64)}],'invalid-extraction');assert.equal(bad.writeAdmission.status,'pending');await second.drain();const invalidStatus=await rpc('/writes/status',{requestId:'invalid-extraction'});assert.equal(invalidStatus.status,'failed');assert.equal(invalidStatus.errorCode,'invalid_result');assert.equal((await rpc('/recall',{subjectIds:[P],query:'Rust'})).items.length,0);
 }finally{first?.dispose();second?.dispose();third?.dispose();child.kill();await new Promise(r=>child.exitCode!==null?r():child.once('exit',r));}
 assert.equal(errors,'');
});

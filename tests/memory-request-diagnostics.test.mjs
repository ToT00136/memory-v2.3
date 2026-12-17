import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ROOT=path.resolve(import.meta.dirname,'..'),A='a'.repeat(64),P='b'.repeat(64),CHAT='wechat:private:99123401';
const cfg={memory:{enabled:true,emotion:{enabled:false},wormhole:{enabled:false,limit:2},journal:{enabled:false},retrieval:{enabled:true,contextLimit:5,evidenceLimit:0,evidenceChars:0},arbiter:{enabled:false}},wechat:{whitelist:{private:[99123401],groups:[]}}};
const obs=(subject=P)=>[{subjectId:subject,subject:'测试成员',sourceId:'d'.repeat(64),text:'我有什么兴趣爱好？',sourceText:'我有什么兴趣爱好？',at:1790000000000}];
const row={id:'m-hobby',subjectId:P,subject:'测试成员',kind:'preference',slot:'hobby',content:'用户的兴趣爱好是摄影',status:'current',claimState:'current',hasEvidence:true,src:'fts'};
const diagnostic={version:1,execution:'completed',reason:null,noMatch:false,degraded:false,validationRejected:false,budgetExhausted:false,traceTruncated:false,steps:[{stage:'store',status:'completed',reason:null,inputCount:1,outputCount:1,budgetExhausted:false}]};
async function mockFixture(response={ok:true,generation:0,items:[row],plan:{action:'recall'},recallDiagnostics:diagnostic},status=200){
 const root=await fs.mkdtemp(path.join(ROOT,'runtime/test-data/request-observation-'));await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state/memory-token.txt'),'test-token');const calls=[];
 const bridge=createMemoryBridge({root,accountScope:A,config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{calls.push(JSON.parse(init.body));return new Response(JSON.stringify(response),{status});}});
 return {bridge,calls,async close(){bridge.dispose();await fs.rm(root,{recursive:true,force:true});}};
}

test('per-turn opt-in changes only the request flag and diagnostic sibling, never the prompt or old contract',async()=>{
 const off=await mockFixture(),on=await mockFixture();try{
  const base=await off.bridge.recallTurn(CHAT,obs(),'same');const result=await on.bridge.recallTurn(CHAT,obs(),'same',{includeDiagnostics:true});
  const d=result.recallDiagnostics;delete result.recallDiagnostics;assert.deepEqual(result,base);assert.equal('recallDiagnostics' in base,false);assert.equal('includeDiagnostics' in off.calls[0],false);
  assert.equal(on.calls[0].includeDiagnostics,true);delete on.calls[0].includeDiagnostics;assert.deepEqual(on.calls,off.calls);assert.equal(d.execution,'completed');assert.equal(d.noMatch,false);assert.equal(d.steps.at(-1).stage,'context');
  assert.doesNotMatch(base.text+base.replyBoundary,/recallDiagnostics|validationRejected|noMatch|traceTruncated/);
 }finally{await off.close();await on.close();}
});

test('diagnostic projection rejects text, IDs, unknown stages/reasons and foreign scope payloads',async()=>{
 const bad={...diagnostic,query:'SECRET_QUERY',accountScope:'f'.repeat(64),steps:[{stage:'store',status:'completed',reason:'FOREIGN_SECRET',content:'SECRET_TEXT',sourceId:'e'.repeat(64),inputCount:1,outputCount:1},{stage:'SECRET_STAGE',status:'completed'}]};
 const f=await mockFixture({ok:true,generation:0,items:[row],recallDiagnostics:bad});try{const r=await f.bridge.recallTurn(CHAT,obs(),'privacy',{includeDiagnostics:true});assert.doesNotMatch(JSON.stringify(r.recallDiagnostics),/SECRET|e{64}|f{64}|sourceId|query/);assert.equal(r.recallDiagnostics.steps[0].reason,null);assert.equal(r.contextItemIds[0],row.id);}finally{await f.close();}
});

test('HTTP failure remains an empty fact result but is visibly failed only when opted in',async()=>{
 const response={ok:false,error:'internal_error',recallDiagnostics:{...diagnostic,execution:'failed',noMatch:null,reason:'internal_error'}};const f=await mockFixture(response,500);try{const r=await f.bridge.recallTurn(CHAT,obs(),'error',{includeDiagnostics:true});assert.equal(r.text,'');assert.equal(r.recallDiagnostics.execution,'failed');assert.equal(r.recallDiagnostics.noMatch,null);assert.equal(r.recallDiagnostics.steps.at(-1).stage,'bridge');}finally{await f.close();}
});

test('an older service without diagnostics is unknown, not falsely reported as a successful complete search',async()=>{
 const f=await mockFixture({ok:true,generation:0,items:[]});try{const r=await f.bridge.recallTurn(CHAT,obs(),'older',{includeDiagnostics:true});assert.equal(r.recallDiagnostics.execution,'unknown');assert.equal(r.recallDiagnostics.noMatch,null);assert.equal(r.recallDiagnostics.reason,'response_unavailable');}finally{await f.close();}
});

test('stale responses cannot advertise a match even when an adapter attached stale items',async()=>{
 const f=await mockFixture({ok:true,generation:0,stale:true,items:[row],recallDiagnostics:diagnostic});try{const r=await f.bridge.recallTurn(CHAT,obs(),'stale',{includeDiagnostics:true});assert.equal(r.text,'');assert.equal(r.recallDiagnostics.noMatch,null);assert.equal(r.recallDiagnostics.validationRejected,true);}finally{await f.close();}
});

test('context omissions remain unknown unless their budget cause was actually observed',async()=>{
 const items=Array.from({length:7},(_,i)=>({...row,id:'m-'+i,content:'兴趣爱好第'+i+'项是摄影'}));const f=await mockFixture({ok:true,generation:0,items,recallDiagnostics:diagnostic});try{const r=await f.bridge.recallTurn(CHAT,obs(),'context-cap',{includeDiagnostics:true});assert.equal(r.contextItemIds.length,5);assert.equal(r.recallDiagnostics.steps.at(-1).inputCount,7);assert.equal(r.recallDiagnostics.steps.at(-1).outputCount,5);assert.equal(r.recallDiagnostics.budgetExhausted,null);assert.equal(r.diagnostics.contextChars,r.text.length);}finally{await f.close();}
});

test('real Handler to Node propagation preserves the same selected and injected facts and full legacy response',async()=>{
 const child=spawnPython(['-B',path.join(ROOT,'tests/working-memory-store-fixture.py')],{windowsHide:true,stdio:['pipe','pipe','pipe']});
 const rl=createInterface({input:child.stdout}),queue=[],pending=[];let stderr='';child.stderr.setEncoding('utf8').on('data',x=>stderr+=x);rl.on('line',line=>{const next=pending.shift();next?next(line):queue.push(line);});
 const read=()=>queue.length?Promise.resolve(queue.shift()):new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('fixture timeout '+stderr)),10000);pending.push(x=>{clearTimeout(timer);resolve(x);});});
 const send=async body=>{child.stdin.write(JSON.stringify(body)+'\n');return JSON.parse(await read());};const ready=JSON.parse(await read()),chat=ready.chats[0],subject=ready.members[0];const bridges=[];
 try{
  const source='e'.repeat(64),text='我的兴趣爱好是摄影。';const seed=await send({op:'http',route:'/remember',request:{accountScope:ready.account,chatKey:chat,requestId:'diagnostic-paired-seed',expectedGeneration:0,items:[{subjectId:subject,subject:'测试成员',kind:'preference',slot:'hobby',content:text,claimText:text,sourceIds:[source]}],sourceRecords:[{subjectId:subject,sourceId:source,text,observedAt:1790000000000}]}});assert.equal(seed.status,200);
  const calls=[];for(let i=0;i<2;i++)bridges.push(createMemoryBridge({root:ready.root,accountScope:ready.account,config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{const r=await send({op:'http',route:new URL(url).pathname,request:JSON.parse(init.body)});calls.push(r);return new Response(JSON.stringify(r.body),{status:r.status});}}));
  // Use a topic absent from the synthetic store for the empty-result case;
  // hobby questions are supported by the current literal profile retriever.
  for(const [index,text] of ['你还记得我的火星旅行吗？','你还记得我的兴趣爱好吗？'].entries()){
   const input=obs(subject).map(x=>({...x,text,sourceText:text}));
   const before=await bridges[0].recallTurn(chat,input,'same-real-'+index),after=await bridges[1].recallTurn(chat,input,'same-real-'+index,{includeDiagnostics:true});
   assert.equal(after.recallDiagnostics.execution,'completed');assert.ok(after.recallDiagnostics.steps.some(x=>x.stage==='store'));if(index===1)assert.ok(after.contextItemIds.length>0);else assert.equal(after.contextItemIds.length,0);
   delete after.recallDiagnostics;assert.deepEqual(after,before);assert.deepEqual(calls[index*2+1].storeRecallCalls,calls[index*2].storeRecallCalls);assert.equal(calls[index*2+1].nativeRevalidateCount,calls[index*2].nativeRevalidateCount);
  }
 }finally{for(const bridge of bridges)bridge.dispose();try{await send({op:'stop'});}finally{child.stdin.end();if(child.exitCode===null)await new Promise(resolve=>child.once('exit',resolve));rl.close();}assert.equal(stderr,'');}
});

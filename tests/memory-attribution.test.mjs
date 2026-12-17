import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {fileURLToPath} from 'node:url';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const HERE=path.dirname(fileURLToPath(import.meta.url));
const ACCOUNT='a'.repeat(64), SUBJECT='b'.repeat(64), CHAT='wechat:private:99234102';
const NAMES=['association','emotion','temporal','rerank','fts','dense','unknown'];
const PRIMARY=['association','emotion','temporal','rerank','fts','dense','unknown'];
const priority=rows=>rows.map(row=>row.primarySrc);

async function bridge(response, {emotion=true, contextLimit=5}={}) {
 const parent=os.tmpdir();
 await fs.mkdir(parent,{recursive:true});
 const root=await fs.mkdtemp(path.join(parent,'primary-source-'));
 await fs.mkdir(path.join(root,'state'),{recursive:true});
 await fs.writeFile(path.join(root,'state','memory-token.txt'),'test-token');
 const config={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:emotion},wormhole:{enabled:false,limit:2},
  retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit,evidenceLimit:0,evidenceChars:0,minRerankScore:.05,explicitMinRerankScore:.005},
  port:5032,timeZone:'Europe/London'},
  wechat:{whitelist:{private:['99234102'],groups:[]}}};
 const instance=createMemoryBridge({root,accountScope:ACCOUNT,config,isAllowed:()=>true,log:{debug(){}},
  fetchImpl:async()=>new Response(JSON.stringify(response),{status:200,headers:{'Content-Type':'application/json'}})});
 return {instance,close:async()=>{instance.dispose();await fs.rm(root,{recursive:true,force:true});}};
}
const item=(id,src,content)=>({id,src,subjectId:SUBJECT,subject:'测试用户',kind:'fact',slot:'work',content,status:'current',claimState:'current',hasEvidence:true});

test('primary attribution is exclusive, preserves overlapping counts, and chooses all seven tiers',async()=>{
 const input=NAMES.map((name,i)=>item(name, name==='unknown'?[]:PRIMARY.slice(i), '星河项目记录'+i));
 const f=await bridge({ok:true,generation:1,plan:{action:'recall',intent:'direct_recall'},items:input},{emotion:false,contextLimit:8});
 try{
  const state=await f.instance.recallTurn(CHAT,[{subjectId:SUBJECT,sourceId:'c'.repeat(64),subject:'测试用户',text:'星河项目进展如何？',sourceText:'星河项目进展如何？',at:Date.now()}],'primary-seven');
  const d=state.diagnostics;
  assert.deepEqual(priority(d.sources),['association','emotion','temporal','rerank','fts','dense','unknown']);
  assert.equal(d.countMode,'overlapping_signals');
  assert.equal(d.counts.dense,6);
  assert.equal(d.primaryCounts.association,1);
  assert.equal(Object.keys(d.primaryCounts).length,7);
  assert.equal(d.sources.length,state.diagnostics.injectedIds.length);
  assert.equal(new Set(d.sources.map(x=>x.id)).size,d.sources.length);
  assert.equal(Object.values(d.primaryCounts).reduce((a,b)=>a+b,0),d.sources.length);
  for(const x of d.sources)assert.ok(x.allSrc.length>0);
  const visible=state.text+'\n'+state.replyBoundary;
  for(const term of ['sources','primarySrc','allSrc','primaryCounts'])assert.ok(!visible.includes(term));
 }finally{await f.close();}
});

test('actually injected emotion-history IDs contribute emotion without duplicate rows',async()=>{
 const response={ok:true,generation:2,plan:{action:'recall',intent:'explicit_recall'},items:[item('fact',['dense','fts'],'星河项目完成复核')],
  emotionHistory:[{memoryId:'fact',subjectId:SUBJECT,emotions:[{label:'excited',observedAt:Date.now()},{label:'calm',observedAt:Date.now()}]}]};
 const f=await bridge(response);
 try{
  const state=await f.instance.recallTurn(CHAT,[{subjectId:SUBJECT,sourceId:'d'.repeat(64),subject:'测试用户',text:'以前星河项目的心情如何？',sourceText:'以前星河项目的心情如何？',at:Date.now()}],'primary-emotion');
  assert.equal(state.diagnostics.primaryCounts.emotion,1);
  assert.equal(state.diagnostics.sources.filter(x=>x.id==='fact').length,1);
  assert.ok(state.diagnostics.sources.find(x=>x.id==='fact').allSrc.includes('emotion'));
 }finally{await f.close();}
});

test('only rendered IDs receive primary attribution when the context cap truncates candidates',async()=>{
 const rows=Array.from({length:8},(_,i)=>item('f'+i,['dense','fts'],'星河项目第'+i+'项记录'));
 const f=await bridge({ok:true,generation:3,plan:{action:'recall',intent:'direct_recall'},items:rows},{emotion:false,contextLimit:5});
 try{
  const state=await f.instance.recallTurn(CHAT,[{subjectId:SUBJECT,sourceId:'e'.repeat(64),subject:'测试用户',text:'星河项目有哪些进展？',sourceText:'星河项目有哪些进展？',at:Date.now()}],'primary-truncate');
  const injected=state.diagnostics.injectedIds;
  assert.equal(injected.length,5);
  assert.deepEqual(state.diagnostics.sources.map(x=>x.id),injected);
  assert.ok(state.diagnostics.sources.every(x=>x.primarySrc==='fts'));
  assert.equal(Object.values(state.diagnostics.primaryCounts).reduce((a,b)=>a+b,0),5);
 }finally{await f.close();}
});

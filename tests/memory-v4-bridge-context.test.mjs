import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {createMemoryBridge} from '../platform/packages/dsh-social-bridge-plugin/memory-bridge.mjs';
const A='a'.repeat(64),B='b'.repeat(64),S='c'.repeat(64),KEY='wechat:private:501';
const cfg={memory:{enabled:true,retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,evidenceLimit:2,evidenceChars:800,minRerankScore:.05},port:5032,timeZone:'Europe/London',timeoutMs:250,extractTimeoutMs:2000,minCharsToExtract:8,chats:{[KEY]:true}},wechat:{whitelist:{private:['501'],groups:[]}}};
async function fixture(fetchImpl,options={}){
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'v4-bridge-'));
 await fs.mkdir(path.join(root,'state'),{recursive:true});
 await fs.writeFile(path.join(root,'state/memory-token.txt'),'unit-token');
 const bridge=createMemoryBridge({root,accountScope:'c'.repeat(64),config:options.config??cfg,isAllowed:()=>true,fetchImpl,extractImpl:options.extractImpl,log:{debug(){}}});
 return {root,bridge,close:async()=>{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}};
}
const source=(text='我正在学Rust',subjectId=A,sourceId=S)=>[{subjectId,subject:'测试用户',sourceId,text,sourceText:text+'\n原始换行',at:Date.now()}];

test('v4 context keeps current/history status and expands only linked exact evidence',async()=>{
 let requests=0;
 const f=await fixture(async(_url)=>{requests++;return new Response(JSON.stringify({ok:true,generation:9,plan:{enabled:true,action:'recall',intent:'explicit_historical',types:['profile','event','record'],includeSuperseded:true,expandEvidence:true,evidenceLimit:1,evidenceChars:80},items:[
  {id:'current-1',subjectId:A,subject:'测试用户',kind:'preference',memoryType:'profile',slot:'study_language',status:'current',content:'现在学习Python',observedAt:Date.now()},
  {id:'old-1',subjectId:A,subject:'测试用户',kind:'preference',memoryType:'profile',slot:'study_language',status:'superseded',supersededBy:'current-1',content:'之前学习Rust',observedAt:Date.now()-86400000},
  {id:'foreign-1',subjectId:B,subject:'同名其他成员',memoryType:'profile',status:'current',content:'泄漏内容',observedAt:Date.now()}
 ],evidence:[{memoryId:'old-1',subjectId:A,sourceId:S,observedAt:Date.now()-86400000,text:'我之前说的是 Rust，不是 Rust 半年以后才学'},{memoryId:'foreign-1',subjectId:B,sourceId:B,text:'不得跨成员注入'}]}));});
 try{
  const state=await f.bridge.recallTurn(KEY,source('我以前说过的原话是什么？'),'hist-1');
  assert.equal(requests,1);assert.equal(state.items.length,1,'only current facts enter correction candidates');
  assert.match(state.text,/历史版本/);assert.match(state.text,/之前说的是 Rust/);
  assert.doesNotMatch(state.text,/泄漏内容|不得跨成员注入|同名其他成员/);
  assert.equal(state.plan.intent,'explicit_historical');
 }finally{await f.close();}
});

test('clock context uses API UTC instant with validated London time zone and injects no facts',async()=>{
 const f=await fixture(async()=>new Response(JSON.stringify({ok:true,generation:7,plan:{enabled:true,action:'clock',intent:'current_time',timeZone:'Europe/London'},items:[],evidence:[],currentTime:{currentUtc:'2026-10-26T15:04:00Z',timeZone:'Europe/London'}})));
 try{
  const state=await f.bridge.recallTurn(KEY,source('现在伦敦几点？'),'clock-1');
  assert.match(state.text,/2026-10-26 15:04/);assert.ok(state.text.includes('Europe/London'));
  assert.doesNotMatch(state.text,/Rust|Python/);assert.equal(state.items.length,0);
  assert.equal(state.writePolicy.write,false);
 }finally{await f.close();}
});

test('skip plan preserves generation for background writes but bypasses extraction on acknowledgements',async()=>{
 let hits=0;const f=await fixture(async()=>{hits++;return new Response(JSON.stringify({ok:true,generation:12,plan:{enabled:true,action:'skip',intent:'no_long_term_memory_needed'},items:[],evidence:[],abstain:false}));});
 try{
  const greeting=source('晚上好'),state=await f.bridge.recallTurn(KEY,greeting,'skip-1');
  assert.equal(hits,1);assert.equal(state.generation,12);assert.equal(state.plan.action,'skip');
  assert.equal(state.writePolicy.write,false);assert.equal(f.bridge.scheduleExtract(KEY,greeting,'RESPOND: 嗨','skip-1',state),false);
 }finally{await f.close();}
});

test('one accepted fact persists its bounded attributed raw source once with the same request ID and generation',async()=>{
 const calls=[];const f=await fixture(async(url,init)=>{const route=String(url).slice(String(url).lastIndexOf('/'));calls.push({route,body:init?.body?JSON.parse(init.body):null});if(route==='/recall')return new Response(JSON.stringify({ok:true,generation:3,plan:{enabled:true,action:'recall',intent:'profile_context',limit:2,candidateLimit:4},items:[],evidence:[]}));if(route==='/working-set')return new Response(JSON.stringify({ok:true,generation:3,items:[]}));return new Response(JSON.stringify({ok:true,generation:3,stored:1}));},{extractImpl:async input=>({items:[{subjectId:A,subject:'测试用户',kind:'fact',slot:'study_language',content:'正在学习Rust',importance:.8,confidence:.95,sourceIds:[S],observedAt:1}]})});
 try{
  const observations=source('我正在学习Rust，原话保留\n第二行'),state=await f.bridge.recallTurn(KEY,observations,'write-1');
  assert.equal(f.bridge.scheduleExtract(KEY,observations,'RESPOND: 好的','write-1',state),true);await f.bridge.drain();
  const save=calls.find(x=>x.route==='/remember');assert.ok(save);
  assert.equal(save.body.requestId,'write-1');assert.equal(save.body.expectedGeneration,3);
  assert.equal(save.body.items.length,1);assert.equal(save.body.sourceRecords.length,1);
  assert.equal(save.body.sourceRecords[0].text,observations[0].sourceText);
  assert.equal(save.body.sourceRecords[0].sourceId,S);assert.equal(save.body.sourceRecords[0].subjectId,A);
 }finally{await f.close();}
});

test('V3-compatible settings preserve fact/write semantics without narrating record dates',async()=>{
 let saved;const legacy={...cfg,memory:{...cfg.memory,retrieval:undefined}};
 const f=await fixture(async(url,init)=>{if(String(url).endsWith('/remember'))saved=JSON.parse(init.body);const items=String(url).endsWith('/recall')?[{id:'old',subjectId:A,subject:'测试用户',kind:'fact',content:'正在学习Rust',when:'今天'}]:[];return new Response(JSON.stringify({ok:true,generation:2,items}));},{config:legacy,extractImpl:async input=>({items:[{subjectId:A,subject:'测试用户',kind:'fact',content:'正在学习Rust',importance:.7,confidence:.9,sourceIds:[input.observations[0].sourceId],observedAt:Date.now()}]})});
 try{
  const observations=source(),state=await f.bridge.recallTurn(KEY,observations,'legacy');
  assert.match(state.text,/正在学习Rust/);assert.doesNotMatch(state.text,/今天|观察时间/);assert.equal(state.plan.action,'legacy');
  f.bridge.scheduleExtract(KEY,observations,'RESPOND: 嗨','legacy',state);await f.bridge.drain();
  assert.ok(saved);assert.equal('sourceRecords' in saved,false);
 }finally{await f.close();}
});

test('malformed, rejected and unavailable APIs fail open and cannot admit a stale write',async()=>{
 for(const response of [new Response('bad-json',{status:200}),new Response('{}',{status:403}),new Response('{}',{status:503})]){
  const f=await fixture(async()=>response);
  try{const observations=source(),state=await f.bridge.recallTurn(KEY,observations,'fail-'+response.status+'-'+Date.now());assert.equal(state.generation,null);assert.equal(f.bridge.scheduleExtract(KEY,observations,'RESPOND: okay','failed',state),false);}finally{await f.close();}
 }
 const f=await fixture(async(url,init)=>{if(String(url).endsWith('/remember'))return new Response(JSON.stringify({ok:false,stale:true,generation:4}));return new Response(JSON.stringify({ok:true,generation:3,plan:{enabled:true,action:'recall',intent:'explicit_recall',limit:5,candidateLimit:12},items:[],evidence:[]}));},{extractImpl:async input=>({items:[{subjectId:A,subject:'测试用户',kind:'fact',slot:'study_language',content:'正在学习Rust',importance:.8,confidence:.95,sourceIds:[S],observedAt:1}]})});
 try{const observations=source(),state=await f.bridge.recallTurn(KEY,observations,'stale');f.bridge.scheduleExtract(KEY,observations,'RESPOND: 好','stale',state);await f.bridge.drain();assert.equal(state.generation,3);}finally{await f.close();}
});


test('source excerpts stay valid Unicode when the prompt budget ends inside an emoji',async()=>{
 const raw='我正在学 Rust🙂🙂🙂';
 const f=await fixture(async()=>new Response(JSON.stringify({ok:true,generation:1,plan:{action:'recall',intent:'source_lookup',expandEvidence:true,evidenceLimit:1,evidenceChars:12},items:[{id:'fact-emoji',subjectId:A,subject:'测试用户',kind:'fact',content:'正在学习Rust',status:'current'}],evidence:[{memoryId:'fact-emoji',subjectId:A,sourceId:S,text:raw,truncated:false}]})));
 try{const state=await f.bridge.recallTurn(KEY,source('原话是什么？'),'unicode-context');assert.equal(state.text.isWellFormed(),true);assert.match(state.text,/节选/);assert.match(state.text,/🙂/);}finally{await f.close();}
});


test('validated topic reference and episode expansion constrain the meaning without fixed replies',async()=>{
 const f=await fixture(async()=>new Response(JSON.stringify({ok:true,generation:1,plan:{action:'recall',contextResolved:true,expandEpisodes:true,limit:5},items:[{id:'project',subjectId:A,subject:'测试用户',kind:'event',content:'星河项目已经完成开发',status:'current'}]})));
 try{const state=await f.bridge.recallTurn(KEY,source('那后来呢？'),'topic-context');assert.match(state.replyBoundary,/上一话题确认/);assert.equal(state.answerContract.mode,'summarize_events');assert.match(state.text,/星河项目已经完成开发/);}finally{await f.close();}
});

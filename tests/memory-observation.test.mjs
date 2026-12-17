import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ACCOUNT='a'.repeat(64),SUBJECT='b'.repeat(64),CHAT='wechat:private:99234102';
const cfg={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:false},wormhole:{enabled:false,limit:2},
 retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05,explicitMinRerankScore:.005},
 port:5032,timeZone:'Europe/London',timeoutMs:250,extractTimeoutMs:1500,minCharsToExtract:8,chats:{[CHAT]:true}},
 wechat:{whitelist:{private:['99234102'],groups:[]}}};

async function makeBridge(response,{wormholeEnabled=false,memory={},defaultLogger=false}={}){
 const parent=os.tmpdir();await fs.mkdir(parent,{recursive:true});const root=await fs.mkdtemp(path.join(parent,'render-observation-'));
 await fs.mkdir(path.join(root,'state'),{recursive:true});await fs.writeFile(path.join(root,'state/memory-token.txt'),'test-token');
 const calls=[];const bridge=createMemoryBridge({root,accountScope:ACCOUNT,config:{...cfg,memory:{...cfg.memory,...memory,retrieval:{...cfg.memory.retrieval,...memory.retrieval},wormhole:{enabled:wormholeEnabled,limit:2}}},isAllowed:()=>true,...(defaultLogger?{}:{log:{debug(){}}}),
  fetchImpl:async(url,init)=>{calls.push({url:String(url),body:JSON.parse(init.body)});return new Response(JSON.stringify(typeof response==='function'?response():response));}});
 return {bridge,calls,close:async()=>{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}};
}
const fact=(id,src,content)=>({id,src,subjectId:SUBJECT,subject:'测试用户',kind:'fact',slot:'work',content,status:'current',claimState:'current',hasEvidence:true});

test('Node reports only IDs actually rendered, same text length, and leaves all diagnostics out of the prompt',async()=>{
 const ids=['memory-a','memory-b','memory-c','memory-d','memory-e','memory-f'];
 const response={ok:true,generation:7,plan:{action:'recall',intent:'direct_recall'},abstain:false,
  items:ids.map((id,i)=>fact(id,'untrusted-or-missing-source','我参与了第'+(i+1)+'个项目。'))};
 const originalResponse=JSON.stringify(response);
 const f=await makeBridge(response);
 try{
  const state=await f.bridge.recallTurn(CHAT,[{subjectId:SUBJECT,sourceId:'c'.repeat(64),subject:'测试用户',text:'我参与了这些项目。',sourceText:'我参与了这些项目。',at:Date.now()}],'source-audit');
  assert.equal(state.diagnostics.stage,'context');assert.equal(state.diagnostics.countMode,'overlapping_signals');
  assert.deepEqual(state.diagnostics.injectedIds,state.contextItemIds);
  assert.equal(state.diagnostics.contextChars,state.text.length);assert.ok(state.diagnostics.contextChars<=cfg.memory.maxContextChars);
  assert.ok(state.diagnostics.injectedIds.length<=cfg.memory.retrieval.contextLimit);
  assert.ok(state.diagnostics.counts.unknown>0);assert.equal(state.diagnostics.counts.association,0);
  const promptFacing=state.text+'\n'+state.replyBoundary;
  assert.doesNotMatch(promptFacing,/overlapping_signals|injectedIds|contextChars|retrievalSources/);
  assert.equal(f.calls.length,1);assert.deepEqual(state.items.map(x=>x.id),state.diagnostics.injectedIds);
  assert.equal(JSON.stringify(response),originalResponse,'diagnostic tagging must not mutate the API response object');
 }finally{await f.close();}
});

test('baseline and associated context obey the same global K; association never silently changes the budget',async()=>{
 const baseItems=[fact('seed','fts','星河项目10月20日初审没有通过'),fact('noise-a','dense','用户了解了项目进度'),fact('noise-b','unknown','已有项目基础信息'),fact('noise-c','unknown','项目安排日期'),fact('noise-d','unknown','复核计划')];
 const response={ok:true,generation:9,plan:{action:'recall',intent:'explicit_recall'},abstain:false,items:[...baseItems,fact('neighbor','association','星河项目10月24日复审通过')],associationLinks:[
  {seedId:'seed',memoryId:'neighbor',subjectId:SUBJECT,anchor:'星河项目',linkType:'shared_topic',relation:'after',timeBasis:'event',seedEventStart:'2026-10-20',eventStart:'2026-10-24',axes:{time:{basis:'event',score:.9}}}]};
 const off=await makeBridge({...response,items:baseItems,associationLinks:[]},{wormholeEnabled:false});
 const f=await makeBridge(response,{wormholeEnabled:true});
 try{
  const input=[{subjectId:SUBJECT,sourceId:'d'.repeat(64),subject:'测试用户',text:'星河项目后来怎样？',sourceText:'星河项目后来怎样？',at:Date.now()}];
  const baseline=await off.bridge.recallTurn(CHAT,input,'same-budget-baseline');
  const state=await f.bridge.recallTurn(CHAT,input,'same-budget-association');
  assert.equal(baseline.diagnostics.injectedIds.length,5);
  assert.equal(state.diagnostics.injectedIds.length,5,'same global contextLimit stays fixed after expansion');
  assert.equal(baseline.contextItemIds.length,state.contextItemIds.length);
  assert.deepEqual(state.associationItemIds,['neighbor']);
  assert.deepEqual(state.diagnostics.injectedIds,state.contextItemIds,'diagnostic IDs follow actual rendered order, not raw API order');
  assert.equal(state.diagnostics.contextChars,state.text.length);
  assert.ok(Object.values(state.diagnostics.counts).some(n=>n>0),'rendered source classifications should be observable');
  assert.ok(state.diagnostics.counts.association>=1,JSON.stringify(state.diagnostics.counts));
 }finally{await f.close();await off.close();}
});



const observation=text=>[{subjectId:SUBJECT,sourceId:'e'.repeat(64),subject:'测试用户',text,sourceText:text,at:Date.now()}];
test('continuity counts only when its text is actually appended',async()=>{
 for(const maxContextChars of [1800,100]){
  let second=false;const prior=fact('prior','fts','喜欢无糖咖啡');
  const f=await makeBridge(()=>second?{ok:true,generation:3,plan:{action:'recall',intent:'explicit_recall'},items:[],abstain:true,continuityItems:[prior]}:{ok:true,generation:3,plan:{action:'recall',intent:'profile'},items:[prior]},{memory:{maxContextChars}});
  try{await f.bridge.recallTurn(CHAT,observation('我喜欢什么？'),'first');second=true;const state=await f.bridge.recallTurn(CHAT,observation('我上次说的餐厅叫什么？'),'second');assert.deepEqual(state.contextItemIds,[]);assert.deepEqual(state.diagnostics.injectedIds,maxContextChars===1800?['prior']:[]);assert.equal(state.diagnostics.contextChars,state.text.length);assert.equal(state.diagnostics.counts.fts,maxContextChars===1800?1:0);}finally{await f.close();}
 }
});
test('clock text has measured characters but no memory sources or IDs',async()=>{
 const f=await makeBridge({ok:true,generation:1,plan:{action:'clock',intent:'current_time'},items:[],currentTime:{currentUtc:'2026-10-28T12:00:00Z',timeZone:'Europe/London'}});
 try{const state=await f.bridge.recallTurn(CHAT,observation('现在几点？'),'clock');assert.ok(state.text.length>0);assert.equal(state.diagnostics.contextChars,state.text.length);assert.deepEqual(state.diagnostics.injectedIds,[]);assert.equal(Object.values(state.diagnostics.counts).reduce((a,b)=>a+b,0),0);}finally{await f.close();}
});
test('legacy observation does not change the old returned item list while measuring truncation honestly',async()=>{
 const rows=[fact('one','fts','第一条记录：'+'甲'.repeat(45)),fact('two','dense','第二条记录：'+'乙'.repeat(45)),fact('three','unknown','第三条记录：'+'丙'.repeat(45))];
 const f=await makeBridge({ok:true,generation:1,items:rows},{memory:{retrieval:{enabled:false},maxContextChars:130}});
 try{const state=await f.bridge.recallTurn(CHAT,observation('之前的记录是什么？'),'legacy');assert.deepEqual(state.items.map(x=>x.id),['one','two','three']);assert.deepEqual(state.diagnostics.injectedIds,['one']);assert.equal(state.diagnostics.contextChars,state.text.length);assert.doesNotMatch(state.text,/第二条|第三条/);}finally{await f.close();}
});
test('known overlapping sources are counted once per ID and invalid source data becomes unknown',async()=>{
 const rows=[fact('known',['dense','fts','not-a-source'],'现在学习 Rust 编程'),fact('missing',undefined,'现在学习 Go 编程')];
 const f=await makeBridge({ok:true,generation:1,plan:{action:'recall'},items:rows});
 try{const state=await f.bridge.recallTurn(CHAT,observation('我学什么？'),'sources');assert.deepEqual(state.diagnostics.injectedIds,['known','missing']);assert.equal(state.diagnostics.counts.dense,1);assert.equal(state.diagnostics.counts.fts,1);assert.equal(state.diagnostics.counts.unknown,1);assert.equal(state.items[1].src,'unknown');assert.doesNotMatch(state.text+'\n'+state.replyBoundary,/not-a-source|overlapping_signals|injectedIds|contextChars/);}finally{await f.close();}
});
test('appended emotional history adds its signal without double-counting the memory ID',async()=>{
 const row=fact('event','dense','星河项目已经完成开发');const response={ok:true,generation:1,plan:{action:'recall'},items:[row],emotionHistory:[{memoryId:'event',subjectId:SUBJECT,emotions:[{label:'excited',observedAt:1793000000000},{label:'calm',observedAt:1793001000000}]}]};
 const f=await makeBridge(response,{memory:{emotion:{enabled:true}}});
 try{const state=await f.bridge.recallTurn(CHAT,observation('以前星河项目的心情怎么样？'),'emotion');assert.match(state.text,/情绪片段/);assert.deepEqual(state.diagnostics.injectedIds,['event']);assert.equal(state.diagnostics.counts.dense,1);assert.equal(state.diagnostics.counts.emotion,1);assert.equal(state.diagnostics.contextChars,state.text.length);}finally{await f.close();}
});


test('default library use keeps stdout clean while diagnostics remain in the return object',async()=>{
 let calls=0;const original=console.debug;console.debug=()=>{calls++;};
 const f=await makeBridge({ok:true,generation:1,plan:{action:'recall'},items:[fact('one','fts','用户正在学习 Rust')]},{defaultLogger:true});
 try{const state=await f.bridge.recallTurn(CHAT,observation('我学什么？'),'quiet');assert.equal(calls,0);assert.equal(state.diagnostics.counts.fts,1);}finally{await f.close();console.debug=original;}
});

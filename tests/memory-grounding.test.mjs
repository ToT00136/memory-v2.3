import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {classifyMemoryGrounding,memoryGroundingCue} from '../platform/packages/dsh-social-bridge-plugin/memory-grounding.mjs';
import {createMemoryBridge} from '../platform/packages/dsh-social-bridge-plugin/memory-bridge.mjs';
import {createConversationDirector} from '../platform/packages/dsh-social-bridge-plugin/conversation-director.mjs';

const A='a'.repeat(64), B='b'.repeat(64), S='c'.repeat(64), KEY='wechat:group:123';
test('explicit self update is not treated as an accusation or reason to apologize',()=>{
 const c=memoryGroundingCue([{subjectId:A,at:2,text:'更正一下我的计划：最近换了，现在学 Rust'}]);
 assert.equal(c.kind,'self_update');assert.match(c.text,/不表示你先前说错/);assert.match(c.text,/不道歉/);
});
test('natural update aliases and latest same-second focus reach the director',()=>{
 for(const text of ['更新一下：我现在改学 Go 了。','最近改上夜班了，白天睡觉。','我换到另一个项目了']){
  assert.equal(classifyMemoryGrounding([{subjectId:A,at:2,text}]).kind,'self_update',text);
 }
 const d=createConversationDirector({accountScope:'d'.repeat(64),now:()=>100});
 const s=d.beginTurn({chatKey:KEY,batchId:'same-second-v41',observations:[{subjectId:B,sourceId:B,text:'你刚才说错了',at:2},{subjectId:A,sourceId:S,text:'我现在改学 Go 了',at:2}]});
 assert.equal(s.plan.primarySubjectId,A);assert.match(s.text,/不表示你先前说错/);assert.doesNotMatch(s.text,/确认时只承认那一处/);d.dispose();
});
test('directly attributed assistant error cue is distinguishable',()=>{
 const c=memoryGroundingCue([{subjectId:A,at:2,text:'你刚才记错了，我不是学 Rust'}]);
 assert.equal(c.kind,'assistant_correction');assert.match(c.text,/核对可见上下文/);
});
test('misaccusation with no grounded error does not authorize accepting invented history',()=>{
 assert.match(memoryGroundingCue([{subjectId:A,at:2,text:'你之前说错了，我从没讲过三年'}]).text,/无法核实/);
});
test('quoted, blockquoted and code examples are not classification cues',()=>{
 for(const text of ['他说“你刚才说错”，我只是在转述','> 你刚才记错了\n普通闲聊','`更正一下我的计划` 只是代码'])
   assert.equal(classifyMemoryGrounding([{subjectId:A,at:2,text}]).kind,'ordinary');
});
test('questions about current learning do not count as self updates',()=>{
 assert.equal(classifyMemoryGrounding([{subjectId:A,at:2,text:'我现在学什么比较好？'}]).kind,'ordinary');
});
test('generic statement about own mistake is not assistant-error attribution',()=>{
 assert.equal(classifyMemoryGrounding([{subjectId:A,at:2,text:'我刚才说错了'}]).kind,'ordinary');
});
test('latest input wins equal timestamps and stays tied to its member',()=>{
 const c=classifyMemoryGrounding([{subjectId:B,at:2,text:'你刚才说错了'},{subjectId:A,at:2,text:'最近换了，我不学 Rust 了，现在转 Python'}]);
 assert.deepEqual(c,{kind:'self_update',subjectId:A});
});
test('explicit durations stay explicit; observation date cannot imply onset',()=>{
 const cue=memoryGroundingCue([{subjectId:A,at:2,text:'我从去年九月开始一直学 Rust，到现在两年了'}]);
 assert.equal(cue.kind,'ordinary');assert.doesNotMatch(cue.text,/早就|一直学|两年/);
});
test('ordinary empty greeting does not get invented memory-context boilerplate',async()=>{
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'ground-empty-'));
 try {await fs.mkdir(path.join(root,'state'),{recursive:true});await fs.writeFile(path.join(root,'state/memory-token.txt'),'x');
  const cfg={memory:{enabled:true,port:5032,retrieval:{enabled:true,candidateLimit:4,implicitLimit:2,explicitLimit:4,evidenceLimit:1,evidenceChars:200,minRerankScore:.01},timeoutMs:500,minCharsToExtract:8,chats:{[KEY]:true}},wechat:{whitelist:{groups:['123'],private:[]}}};
  const bridge=createMemoryBridge({root,accountScope:'d'.repeat(64),config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>new Response(JSON.stringify({ok:true,generation:1,plan:{action:'skip',intent:'ordinary'},items:[],evidence:[]}))});
  try {const s=await bridge.recallTurn(KEY,[{subjectId:A,sourceId:S,text:'晚上好',at:2}],'empty-1');assert.equal(s.text,'');} finally {bridge.dispose();}
 } finally {await fs.rm(root,{recursive:true,force:true});}
});
test('director applies correction cue from attributed observations without memory service',()=>{
 const d=createConversationDirector({accountScope:'d'.repeat(64),now:()=>100});
 const s=d.beginTurn({chatKey:KEY,batchId:'director-1',observations:[{subjectId:A,sourceId:S,text:'你刚才记错了',at:2}]});
 assert.match(s.text,/核对可见上下文/);d.dispose();
});
test('V4 ordinary recall hides observation labels while explicit history labels them as records',async()=>{
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'ground-time-'));
 try {await fs.mkdir(path.join(root,'state'),{recursive:true});await fs.writeFile(path.join(root,'state/memory-token.txt'),'x');
  const cfg={memory:{enabled:true,port:5032,retrieval:{enabled:true,candidateLimit:4,implicitLimit:2,explicitLimit:4,evidenceLimit:1,evidenceChars:200,minRerankScore:.01},timeoutMs:500,minCharsToExtract:8,maxContextChars:1800,chats:{[KEY]:true}},wechat:{whitelist:{groups:['123'],private:[]}}};
  const bridge=createMemoryBridge({root,accountScope:'d'.repeat(64),config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(_url,init)=>{const q=JSON.parse(init.body);return new Response(JSON.stringify({ok:true,generation:1,plan:{action:'recall',intent:q.query.includes('历史')?'explicit_historical':'ordinary',includeSuperseded:q.query.includes('历史')},items:[{id:'m1',subjectId:A,subject:'用户',kind:'event',status:'current',content:'计划于下周开始学习 Python',observedAt:Date.now()-86400000}],evidence:[]}));}});
  try {const ordinary=await bridge.recallTurn(KEY,[{subjectId:A,sourceId:S,text:'最近计划是什么？',at:2}],'time-ordinary');assert.doesNotMatch(ordinary.text,/观察\/记录时间/);assert.match(ordinary.text,/计划于下周开始学习 Python/);
   const historical=await bridge.recallTurn(KEY,[{subjectId:A,sourceId:S,text:'历史状态是什么？',at:2}],'time-history');assert.doesNotMatch(historical.text,/观察\/记录时间：/);assert.match(historical.text,/计划于下周开始学习 Python/);
   const whenSaid=await bridge.recallTurn(KEY,[{subjectId:A,sourceId:S,text:'我哪天说过这个计划？',at:2}],'time-source');assert.match(whenSaid.text,/观察\/记录时间：/);assert.match(whenSaid.text,/非事件起始时间/);
  } finally {bridge.dispose();}
 } finally {await fs.rm(root,{recursive:true,force:true});}
});
test('grounding suffix reserves space without cutting a rendered fact',async()=>{
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'ground-budget-'));
 try {await fs.mkdir(path.join(root,'state'),{recursive:true});await fs.writeFile(path.join(root,'state/memory-token.txt'),'x');
  const cfg={memory:{enabled:true,port:5032,retrieval:{enabled:true,candidateLimit:4,implicitLimit:2,explicitLimit:4,evidenceLimit:1,evidenceChars:200,minRerankScore:.01},timeoutMs:500,minCharsToExtract:8,maxContextChars:420,chats:{[KEY]:true}},wechat:{whitelist:{groups:['123'],private:[]}}};
  const content='事实内容完整保留用于本轮参考';
  const bridge=createMemoryBridge({root,accountScope:'d'.repeat(64),config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>new Response(JSON.stringify({ok:true,generation:1,plan:{action:'recall',intent:'ordinary'},items:[{id:'m1',subjectId:A,subject:'用户',kind:'profile',status:'current',content,observedAt:1}],evidence:[]}))});
  try {const state=await bridge.recallTurn(KEY,[{subjectId:A,sourceId:S,text:'更正一下我的计划：现在学 Python',at:2}],'budget-1');assert.ok(state.text.length<=420);assert.ok(state.text.includes(content));assert.ok(state.text.includes('不表示你先前说错'));
   cfg.memory.maxContextChars=100;const tiny=await bridge.recallTurn(KEY,[{subjectId:A,sourceId:S,text:'更新一下我的计划：我改学 Go 了',at:2}],'budget-tiny');assert.ok(tiny.text.length<=100);}
  finally {bridge.dispose();}
 } finally {await fs.rm(root,{recursive:true,force:true});}
});
test('latest member controls mixed observations and bridge wrapper carries it',async()=>{
 const observations=[{subjectId:B,sourceId:B,text:'你刚才说错了',at:1},{subjectId:A,sourceId:S,text:'最近换了，我现在学 Python',at:2}];
 assert.deepEqual(classifyMemoryGrounding(observations),{kind:'self_update',subjectId:A});
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'ground-v41-'));
 try {
  await fs.mkdir(path.join(root,'state'),{recursive:true}); await fs.writeFile(path.join(root,'state/memory-token.txt'),'x');
  const cfg={memory:{enabled:true,port:5032,retrieval:{enabled:true,candidateLimit:4,implicitLimit:2,explicitLimit:4,evidenceLimit:1,evidenceChars:200,minRerankScore:.01},timeoutMs:500,minCharsToExtract:8,chats:{[KEY]:true}},wechat:{whitelist:{groups:['123'],private:[]}}};
  const bridge=createMemoryBridge({root,accountScope:'d'.repeat(64),config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>new Response(JSON.stringify({ok:true,generation:1,plan:{action:'skip',intent:'ordinary'},items:[],evidence:[]}))});
  try { const state=await bridge.recallTurn(KEY,observations,'ground-1'); assert.equal(state.grounding.kind,'self_update'); assert.equal(state.grounding.subjectId,A); assert.match(state.text,/不表示你先前说错/); }
  finally {bridge.dispose();}
 } finally {await fs.rm(root,{recursive:true,force:true});}
});

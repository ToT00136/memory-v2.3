import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {createMemoryBridge} from '../platform/packages/dsh-social-bridge-plugin/memory-bridge.mjs';
import {memoryObservations} from '../platform/packages/dsh-social-bridge-plugin/memory-source.mjs';
import {memoryEnabled,validateMemorySettings} from '../platform/packages/dsh-social-bridge-plugin/memory-policy.mjs';
const A='a'.repeat(64),B='b'.repeat(64),key='wechat:group:123456',privateKey='wechat:private:123456';
const enabledConfig={memory:{enabled:true,recallLimit:8,maxContextChars:240,timeoutMs:250,extractTimeoutMs:1500,minCharsToExtract:8,chats:{[key]:true}},wechat:{whitelist:{groups:['123456'],private:['123456']}}};
async function fixture({fetchImpl,extractImpl,config=enabledConfig,isAllowed=()=>true}={}){
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'memory-bridge-'));await fs.mkdir(path.join(root,'state'),{recursive:true});
 await fs.writeFile(path.join(root,'state','memory-service.json'),JSON.stringify({base_url:'http://127.0.0.1:8765/',token:'test'}));await fs.writeFile(path.join(root,'state','memory-token.txt'),'test-token');
 const bridge=createMemoryBridge({root,accountScope:'c'.repeat(64),config,provider:'mock',model:'mock',isAllowed,log:{debug(){}},fetchImpl:fetchImpl??(async(url,init)=>new Response(JSON.stringify({generation:1,items:[]}))),extractImpl});return {root,bridge,cleanup:()=>fs.rm(root,{recursive:true,force:true})};
}
const obs=(id=A,text='我正在学 Rust',sourceId='d'.repeat(64))=>[{subjectId:id,subject:'小明',sourceId,text,at:1000}];

test('memory switch defaults disabled; whitelist and chat boundary are enforced',()=>{
 assert.equal(memoryEnabled({},key),false);assert.equal(memoryEnabled({memory:{enabled:true},wechat:enabledConfig.wechat},'wechat:group:999'),false);
 assert.equal(memoryEnabled(enabledConfig,key),true);assert.equal(memoryEnabled(enabledConfig,privateKey),false);
 assert.throws(()=>validateMemorySettings({enabled:'true'}));
});
test('raw observations exclude self, forwarded, quote, pat and non-text content',()=>{
 const rows=[{sender_key:A,sender_id:'1',sender_name:'小明',message_id:'1',text:'我正在学习 Rust 编程',timestamp:1000},{sender_key:B,sender_id:'2',sender_name:'小红',message_id:'2',text:'我喜欢咖啡和手冲',self_id:'2'},{sender_key:A,sender_id:'1',message_id:'3',text:'被转发',forwardedRecord:true},{sender_key:A,sender_id:'1',message_id:'4',text:'引用内容',interaction:'quote'},{sender_key:A,sender_id:'1',message_id:'7',text:'这是一段引用回复内容',quoteReply:{text:'引用'}},{sender_key:A,sender_id:'1',message_id:'5',text:'拍了拍你',interaction:'pat'},{sender_key:A,sender_id:'1',message_id:'6',text:'[图片]',kind:'image'}];
 const result=memoryObservations(key,rows);assert.equal(result.length,1);assert.equal(result[0].subjectId,A);assert.equal(memoryObservations(privateKey,[{sender_id:'123456',id:'p1',text:'我在学习Rust语言',timestamp:1000}]).length,1);
});
test('recall scopes candidates to current subjects, names and IDs, and truncates context',async()=>{
 let body;const f=await fixture({config:{...enabledConfig,memory:{...enabledConfig.memory,maxContextChars:130}},fetchImpl:async(url,init)=>{body=JSON.parse(init.body);return new Response(JSON.stringify({generation:7,items:[{subjectId:A,subject:'小明',content:'在学习Rust语言，长期持续。'},{subjectId:B,subject:'小红',content:'偏爱咖啡，不能串到小明身上。'}]}));}});
 try{const state=await f.bridge.recallTurn(key,obs(A), 'b1');assert.equal(body.accountScope,'c'.repeat(64));assert.deepEqual(body.subjectIds,[A]);assert.match(state.text,/小明/);assert.doesNotMatch(state.text,/小红|咖啡/);assert.ok(state.text.length<=130);assert.equal(state.generation,7);}finally{await f.cleanup();}
});
test('recall failures fail open and queued extraction uses validated source evidence and expected generation',async()=>{
 const calls=[];const f=await fixture({fetchImpl:async(url,init)=>{calls.push({url:String(url),body:JSON.parse(init.body)});return new Response(JSON.stringify({generation:3,items:[{id:'fact-1',subjectId:A,subject:'小明',content:'这是一个足够长度的旧事实记录'}]}));},extractImpl:async input=>({items:[{subjectId:A,subject:'小明',kind:'preference',content:'我更喜欢简短清晰的回答',importance:.7,confidence:.95,sourceIds:['d'.repeat(64)],supersedes:'fact-1',slot:'reply-style',observedAt:1000},{subjectId:B,subject:'小红',kind:'fact',content:'误串主体',importance:4,confidence:.9,sourceIds:['d'.repeat(64)]},{subjectId:A,subject:'小明',kind:'fact',content:'无来源',importance:4,confidence:.9,sourceIds:['forged']} ]})});
 try{const state=await f.bridge.recallTurn(key,obs(A),'b2');assert.equal(f.bridge.scheduleExtract(key,obs(A),'这条助手回复不得成为事实','b2',state),true);assert.equal(f.bridge.scheduleExtract(key,obs(A),'duplicate','b2',state),true);await f.bridge.drain();const remember=calls.find(x=>x.url.endsWith('/remember'));assert.ok(remember);assert.equal(remember.body.requestId,'b2');assert.equal(remember.body.expectedGeneration,3);assert.equal(remember.body.items.length,1);assert.equal(remember.body.items[0].supersedes,undefined,'no explicit correction cue means old memory is not superseded');assert.equal(remember.body.items[0].importance,.7);assert.equal(remember.url,'http://127.0.0.1:5032/remember');}finally{f.bridge.dispose();await f.cleanup();}
});
test('disabled config and rejected account skip recall and extraction',async()=>{
 let calls=0;const f=await fixture({config:{...enabledConfig,memory:{enabled:false}},isAllowed:()=>false,fetchImpl:async()=>{calls++;return new Response('{}');}});
 try{const s=await f.bridge.recallTurn(key,obs(),'x');assert.equal(s.generation,null);assert.equal(f.bridge.scheduleExtract(key,obs(),'answer','x',{generation:1,subjectIds:[A]}),false);assert.equal(calls,0);}finally{f.bridge.dispose();await f.cleanup();}
});
test('disposing cancels queued background extraction',async()=>{
 let extract=0;const f=await fixture({extractImpl:async()=>{extract++;return {items:[]};}});
 try{const state=await f.bridge.recallTurn(key,obs(),'b');f.bridge.scheduleExtract(key,obs(),'assistant text','b',state);f.bridge.dispose();await f.bridge.drain();assert.equal(extract,0);}finally{await f.cleanup();}
});
test('default config is asynchronously loaded from root/config/wechatagent.json and uses /recall on loopback',async()=>{
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'memory-config-'));await fs.mkdir(path.join(root,'state'),{recursive:true});await fs.mkdir(path.join(root,'config'),{recursive:true});
 const cfg={memory:{enabled:true,port:5032,recallLimit:8,embedding:{backend:'onnx',modelDir:'D:/model',vendorDir:'D:/vendor'},python:'python',chats:{}},wechat:{whitelist:{groups:['123456'],private:[]}}};
 await fs.writeFile(path.join(root,'config','wechatagent.json'),'\uFEFF'+JSON.stringify(cfg));await fs.writeFile(path.join(root,'state','memory-token.txt'),'local-secret');let requested;
 const bridge=createMemoryBridge({root,accountScope:'c'.repeat(64),isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{requested={url:String(url),body:JSON.parse(init.body),auth:init.headers.Authorization};return new Response(JSON.stringify({generation:0,items:[]}));}});
 try{const state=await bridge.recallTurn(key,obs(),'configured');assert.equal(state.generation,0);assert.equal(requested.url,'http://127.0.0.1:5032/recall');assert.equal(requested.body.limit,8);assert.equal(requested.auth,'Bearer local-secret');}finally{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}
});
test('memory policy accepts embedding/runtime fields and rejects port conflict or recallLimit above 12',()=>{
 const cfg={memory:{enabled:true,recallLimit:8,chats:{}},wechat:{whitelist:{groups:['123456'],private:[]}}};assert.equal(memoryEnabled(cfg,key),true);assert.doesNotThrow(()=>validateMemorySettings({...cfg.memory,embedding:{backend:'onnx',modelDir:'m',vendorDir:'v'},python:'python'},cfg));assert.throws(()=>validateMemorySettings({...cfg.memory,port:5031},{...cfg,ports:{weflow:5031}}));assert.throws(()=>validateMemorySettings({...cfg.memory,recallLimit:13},cfg));
});
test('recall timeout fails open',async()=>{
 const f=await fixture({config:{...enabledConfig,memory:{...enabledConfig.memory,timeoutMs:50}},fetchImpl:async(url,init)=>new Promise((_,reject)=>init.signal.addEventListener('abort',()=>reject(new Error('timeout')),{once:true}))});
 try{const t=Date.now(),state=await f.bridge.recallTurn(key,obs(),'timeout');assert.equal(state.generation,null);assert.ok(Date.now()-t<500);}finally{f.bridge.dispose();await f.cleanup();}
});

test('OneBot seconds become milliseconds; short questions can recall without triggering extraction',()=>{
 const at=Date.now(),rows=[{sender_id:'123456',self_id:'999',message_id:'short',text:'学啥',timestamp:at/1000}];
 const result=memoryObservations(privateKey,rows);assert.equal(result.length,1);assert.equal(result[0].at,at);
 assert.equal(memoryObservations(privateKey,[{...rows[0],timestamp:(at+120000)/1000}]).length,0);
});

test('utility LLM uses attributed data and tools:[], not normal DSH history',async()=>{
 let call,saved;
 const f=await fixture({fetchImpl:async(url,init)=>{if(String(url).endsWith('/remember'))saved=JSON.parse(init.body);return new Response(JSON.stringify({ok:true,generation:0,items:[]}));}});
 f.bridge.dispose();
 class Assembler{constructor(){this.text='';this.finish={kind:'stop'};}push(c){if(c.type==='text-delta')this.text+=c.text;}blocks(){return [{type:'text',text:this.text}];}}
 const bridge=createMemoryBridge({root:f.root,accountScope:'c'.repeat(64),config:enabledConfig,isAllowed:()=>true,provider:'actual-provider-shape',model:'actual-model-shape',log:{debug(){}},
  ctx:{get(name){assert.equal(name,'llm');return {async *stream(options){call=options;yield{type:'text-delta',text:JSON.stringify({items:[{subjectId:A,subject:'小明',kind:'fact',content:'正在学习Rust编程语言',importance:.8,confidence:.95,sourceIds:['d'.repeat(64)],observedAt:9999999999999}]})};}};}},
  createUserMessage:value=>value,BlockAssembler:Assembler,fetchImpl:async(url,init)=>{if(String(url).endsWith('/remember'))saved=JSON.parse(init.body);return new Response(JSON.stringify({ok:true,generation:0,items:[]}));}});
 try{const state=await bridge.recallTurn(key,obs(),'utility');bridge.scheduleExtract(key,obs(),'RESPOND: 好的','utility',state);await bridge.drain();assert.deepEqual(call.tools,[]);assert.equal(call.messages[0].content[0].type,'text');assert.equal(call.messages[0].source.kind,'wechat-memory-extraction');assert.equal(saved.items[0].observedAt,1000,'model must not invent observation timestamp');}finally{bridge.dispose();await f.cleanup();}
});

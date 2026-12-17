import test,{after} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import net from 'node:net';
import {spawnPython} from './python-runtime.mjs';
import {pathToFileURL} from 'node:url';
const BASE=path.resolve(import.meta.dirname,'..');
const SCRIPTS=path.join(BASE,'platform/scripts');
const PLUGIN=path.join(BASE,'platform/packages/dsh-social-bridge-plugin');
const {createMemoryBridge}=await import(pathToFileURL(path.join(PLUGIN,'memory-bridge.mjs')));
const {memoryObservations}=await import(pathToFileURL(path.join(PLUGIN,'memory-source.mjs')));
const {validateConfig}=await import(pathToFileURL(path.join(SCRIPTS,'project-config.mjs')));
const {parseSocialDecision,resolveSocialDecision}=await import(pathToFileURL(path.join(BASE,'platform/components/qq-bridge/src/core/decision-format.js')));
const {naturalConversationInstructions,NATURAL_CHAT_POLICY}=await import(pathToFileURL(path.join(PLUGIN,'conversation-style.mjs')));
// The repository does not ship an owner's private persona or work directories.
// Keep the real byte-preservation assertion against this isolated role card.
const FIXTURE_ROOT=await fs.mkdtemp(path.join(os.tmpdir(),'cmwm-integration-'));
after(()=>fs.rm(FIXTURE_ROOT,{recursive:true,force:true}));
const ROLE_FILE=path.join(FIXTURE_ROOT,'roles','合成助手.md');
await fs.mkdir(path.dirname(ROLE_FILE),{recursive:true});
await fs.writeFile(ROLE_FILE,'# 合成助手\n仅用于离线集成测试的人格卡。\n','utf8');
const ROLE_BEFORE=await fs.readFile(ROLE_FILE);
const A='a'.repeat(64), S1='b'.repeat(64), S2='c'.repeat(64), key='wechat:group:101';

test('real HTTP + CPU embedding + JS bridge contract and isolation',async t=>{
 const listener=net.createServer();await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));const port=listener.address().port;await new Promise(resolve=>listener.close(resolve));
 const root=FIXTURE_ROOT;
 await fs.mkdir(path.join(root,'config'),{recursive:true});await fs.mkdir(path.join(root,'state/weflow'),{recursive:true});
 const config={persona:{default:'合成助手',chats:{}},wechat:{whitelist:{groups:[101,102],private:[301]}},memory:{enabled:true,port,recallLimit:8,timeoutMs:1000,extractTimeoutMs:15000,maxContextChars:1800,minCharsToExtract:8,chats:{},embedding:{backend:'onnx',modelDir:path.join(BASE,'models/bge-small-zh-v1.5'),vendorDir:path.join(BASE,'runtime/vendor313')}}};
 await fs.writeFile(path.join(root,'config/wechatagent.json'),JSON.stringify(config));
 await fs.writeFile(path.join(root,'state/weflow/active-account.json'),JSON.stringify({id:A,legacyId:''}));
 const child=spawnPython([path.join(SCRIPTS,'memory-api.py'),'--root',root,'--port',String(port)],{windowsHide:true,stdio:['ignore','pipe','pipe']});
 let errors='',launchError;child.stderr.on('data',chunk=>{errors+=chunk});
 child.on('error',error=>{launchError=error;});
 const closed=new Promise(resolve=>child.once('close',resolve));
 t.after(async()=>{if(child.exitCode===null&&!launchError)child.kill();await closed;});
 let token,health;
 for(let i=0;i<150;i++){
  if(launchError)throw launchError;
  if(child.exitCode!==null)throw Error('isolated API exited: '+errors);
  try{token=(await fs.readFile(path.join(root,'state/memory-token.txt'),'utf8')).trim();const res=await fetch(`http://127.0.0.1:${port}/health`,{headers:{Authorization:'Bearer '+token}});health=await res.json();if(health.ok)break;}catch{}
  await new Promise(resolve=>setTimeout(resolve,100));
 }
 assert.equal(health?.ok,true,errors);assert.equal(health.embedding.backend,'onnx-cpu',JSON.stringify(health.embedding));
 const api=async(route,data)=>{const res=await fetch(`http://127.0.0.1:${port}${route}`,{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify(data)});return {status:res.status,data:await res.json()};};
 const obs=memoryObservations(key,[{sender_key:S1,sender_id:'201',self_id:'999',sender_name:'同名群友',message_id:'message-1',text:'我最近正在学习Rust编程语言，也喜欢简短直接的回答',timestamp:Date.now()/1000}]);
 assert.equal(obs.length,1);assert.ok(Math.abs(obs[0].at-Date.now())<5000,'OneBot seconds were not converted to milliseconds');
 const logs=[];
 const bridge=createMemoryBridge({root,accountScope:A,isAllowed:()=>true,log:{debug:(...x)=>logs.push(x),warn:(...x)=>logs.push(x)},extractImpl:async p=>({items:[
  {subjectId:S1,subject:'同名群友',kind:'fact',content:'正在学习Rust编程语言',importance:0.8,confidence:1,sourceIds:[p.observations[0].sourceId]},
  {subjectId:S1,subject:'同名群友',kind:'preference',content:'喜欢简短直接的回答',importance:0.7,confidence:1,sourceIds:[p.observations[0].sourceId]}
 ]})});t.after(()=>bridge.dispose());
 const initial=await bridge.recallTurn(key,obs,'batch-1');assert.equal(initial.generation,0,JSON.stringify(logs));
 bridge.scheduleExtract(key,obs,'RESPOND: 记住啦','batch-1',initial);await bridge.drain();
 const stats=await api('/stats',{accountScope:A,chatKey:key});assert.equal(stats.status,200);assert.equal(stats.data.active,2,JSON.stringify({stats,logs}));
 const recalled=await api('/recall',{accountScope:A,chatKey:key,subjectIds:[S1],query:'我之前在学哪种编程语言',limit:8});
 assert.equal(recalled.status,200);assert.ok(recalled.data.items.some(x=>x.content.includes('Rust')),JSON.stringify(recalled));
 assert.ok(recalled.data.items.every(x=>x.when==='今天'),JSON.stringify(recalled));
 const recallText=await bridge.recallTurn(key,[{...obs[0],text:'我之前在学哪种编程语言来着',sourceId:'e'.repeat(64)}],'batch-2');assert.match(recallText.text,/Rust/,JSON.stringify({recallText,logs}));assert.doesNotMatch(recallText.text,/观察时间|记录时间/);
 const otherMember=await api('/recall',{accountScope:A,chatKey:key,subjectIds:[S2],query:'Rust',limit:8});assert.deepEqual(otherMember.data.items,[]);
 const otherChat=await api('/recall',{accountScope:A,chatKey:'wechat:group:102',subjectIds:[S1],query:'Rust',limit:8});assert.deepEqual(otherChat.data.items,[]);
 const otherAccount=await api('/recall',{accountScope:'d'.repeat(64),chatKey:key,subjectIds:[S1],query:'Rust',limit:8});assert.equal(otherAccount.status,403);
 const wrongKind=await api('/recall',{accountScope:A,chatKey:'wechat:private:101',subjectIds:[S1],query:'Rust',limit:8});assert.equal(wrongKind.status,403);
 const rememberedId=recalled.data.items.find(x=>x.content.includes('Rust')).id;
 const forgotten=await api('/forget',{accountScope:A,chatKey:key,memoryId:rememberedId});assert.equal(forgotten.status,200);
 bridge.scheduleExtract(key,obs,'RESPOND: 旧任务','batch-old-generation',initial);await bridge.drain();
 const after=await api('/stats',{accountScope:A,chatKey:key});assert.equal(after.data.active,1,'old extraction resurrected forgotten memory');
 await fs.mkdir(path.join(root,'artifacts'),{recursive:true});
 await fs.writeFile(path.join(root,'artifacts/integration-result.json'),JSON.stringify({ok:true,backend:health.embedding,storedFacts:2,isolations:['account','chat','member','group/private'],generationFence:true,roleCardUntouched:true,liveWeChatTest:false},null,2));
});

test('persona bytes unchanged, output protocol unchanged, formatting retry has no new evidence',async()=>{
 const staged=await fs.readFile(ROLE_FILE);assert.deepEqual(staged,ROLE_BEFORE);
 assert.equal(parseSocialDecision('SILENT').decision,'SILENT');assert.equal(parseSocialDecision('RESPOND: 你好').text,'你好');
 let got,prompt;
 const output=await resolveSocialDecision({rawOutput:'我们周末可以聊两句。',key,metadata:{batchId:'a'.repeat(64),memoryObservations:[{text:'must not repeat'}]},decide:async(_key,value,metadata)=>{got=metadata;prompt=value;return 'RESPOND: 我们周末可以聊两句。';}});
 assert.equal(output.result.text,'我们周末可以聊两句。');assert.deepEqual(got.memoryObservations,[]);assert.match(prompt,/只缺少协议前缀/);assert.match(prompt,/不要改写正文/);assert.match(prompt,/RESPOND: <原正文>；SILENT/);
 let calls=0;
 const invalid=await resolveSocialDecision({rawOutput:'普通正文',key,metadata:{batchId:'b'.repeat(64)},decide:async()=>{calls++;return '思考过程：泄露内部推理\n普通正文';}});
 assert.equal(calls,1);assert.equal(invalid.result.decision,'INVALID');assert.equal(invalid.result.text,'');
 assert.equal(parseSocialDecision('普通正文').decision,'INVALID');
 let toolPrompt;
 await resolveSocialDecision({rawOutput:'<tool_call>{"name":"secret"}</tool_call>',key,metadata:{},decide:async(_key,value)=>{toolPrompt=value;return 'RESPOND: 好的';}});
 assert.doesNotMatch(toolPrompt,/只缺少协议前缀/);
});

test('actual project config validates memory settings without changing old ports',async()=>{
 const cfg=JSON.parse(await fs.readFile(path.join(BASE,'platform/config/wechatagent.example.json'),'utf8'));
 assert.doesNotThrow(()=>validateConfig(cfg));const names=Object.keys(cfg.ports);assert.equal(names.length,4);
 const invalid=structuredClone(cfg);invalid.memory.port=Object.values(invalid.ports)[0];assert.throws(()=>validateConfig(invalid));
});

test('natural chat guidance is separate from persona and does not weaken task completeness or identity honesty',()=>{
 const social=naturalConversationInstructions(),assistant=naturalConversationInstructions({workMode:'assistant'});
 assert.equal(NATURAL_CHAT_POLICY,'natural-contextual-conversation-v3.1');assert.match(social,/不要机械复述/);assert.match(social,/不改变聊天白名单/);assert.match(social,/保留现有角色的身份/);assert.match(social,/不等于冒充真人/);assert.match(assistant,/复杂任务可用清晰结构/);assert.match(assistant,/省掉关键内容/);
});

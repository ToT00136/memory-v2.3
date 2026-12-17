import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
const BASE=path.resolve(import.meta.dirname,'..');
const {createMemoryBridge}=await import(pathToFileURL(path.join(BASE,'platform/packages/dsh-social-bridge-plugin/memory-bridge.mjs')));
const {SocialEngine}=await import(pathToFileURL(path.join(BASE,'platform/components/qq-bridge/src/core/social-engine.js')));
const {MessageBuffer}=await import(pathToFileURL(path.join(BASE,'platform/components/qq-bridge/src/core/message-buffer.js')));
const SENDER='a'.repeat(64),ACCOUNT='b'.repeat(64),KEY='wechat:private:301';
async function runFakeTurn(output){
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'nonatomic-native-'));await fs.mkdir(path.join(root,'config'),{recursive:true});await fs.mkdir(path.join(root,'state'),{recursive:true});
 await fs.writeFile(path.join(root,'config/wechatagent.json'),JSON.stringify({memory:{enabled:true,recallLimit:8,timeoutMs:80,extractTimeoutMs:1500,chats:{}},wechat:{whitelist:{groups:[],private:[301]}}}));
 await fs.writeFile(path.join(root,'state/memory-token.txt'),'isolated-test-token');let recallRequests=0,sent=[];
 const memory=createMemoryBridge({root,accountScope:ACCOUNT,isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>{recallRequests++;throw new Error('fake memory service unavailable');}});
 const buffer=new MessageBuffer(path.join(root,'state/messages.json'));
 const engine=new SocialEngine({buffer,batchMs:0,minIntervalMs:1,privateMinIntervalMs:1,
   decide:async(key,prompt,metadata)=>{assert.equal(key,KEY);const observations=[{subjectId:SENDER,sourceId:'c'.repeat(64),subject:'测试用户',text:'我最近学习Rust编程',at:Date.now()}];const state=await memory.recallTurn(key,observations,metadata.batchId);assert.equal(state.generation,null);return output;},
   send:async(message,text)=>{sent.push({message,text});return {delivered:'confirmed'};},
   roleFor:()=> '大肥鱼',stickerChoicesFor:async()=>[],searchPolicyFor:()=>({enabled:false}),log:()=>{}});
 const message={platform:'wechat',kind:'private',conversation_id:'301',sender_id:'301',self_id:'999',sender_name:'测试用户',conversation_name:'隔离测试',message_id:'msg-'+output,text:'我最近学习Rust编程',timestamp:Date.now()/1000};
 try{
  engine.receive(message);
  for(let i=0;i<200&&(engine.running.has(KEY)||engine.timers.has(KEY)||sent.length===0&&output.startsWith('RESPOND:'));i++)await new Promise(resolve=>setTimeout(resolve,5));
  assert.equal(recallRequests,1,'only isolated mocked fetch should run');
  assert.deepEqual(sent.map(item=>item.text),output.startsWith('RESPOND:')?[output.slice('RESPOND:'.length).trim()]:[]);
  return {sent,recallRequests};
 }finally{engine.stop();memory.dispose();await fs.rm(root,{recursive:true,force:true});}
}
test('memory recall outage leaves RESPOND delivery unchanged through SocialEngine with fake DSH and send',async()=>{
 const result=await runFakeTurn('RESPOND: 记忆服务暂时不可用，我仍然正常回复。');assert.equal(result.sent.length,1);assert.equal(result.sent[0].text,'记忆服务暂时不可用，我仍然正常回复。');
});
test('memory recall outage leaves SILENT unchanged through SocialEngine with fake DSH and send',async()=>{
 const result=await runFakeTurn('SILENT');assert.deepEqual(result.sent,[]);assert.equal(result.recallRequests,1);
});

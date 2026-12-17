import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {createMemoryBridge} from '../platform/packages/dsh-social-bridge-plugin/memory-bridge.mjs';
const A='a'.repeat(64),B='b'.repeat(64),ACCOUNT='c'.repeat(64),SOURCE='d'.repeat(64),CHAT='wechat:private:99000001',OTHER='wechat:private:99000002';
const fact={id:'night',subjectId:A,subject:'test',kind:'fact',status:'current',content:'最近改上夜班，白天睡觉',archived:false};
const obs=(who,text)=>[{subjectId:who,sourceId:SOURCE,subject:'test',text,at:Date.now()}];
async function fixture(run){
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'continuity-'));
 await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state/memory-token.txt'),'synthetic');
 const calls=[];let reply={ok:true,generation:0,items:[fact],plan:{action:'recall',intent:'explicit_recall'}};
 const cfg={wechat:{whitelist:{private:[99000001,99000002],groups:[]}},memory:{enabled:true,port:5032,retrieval:{enabled:true},maxContextChars:1800}};
 const bridge=createMemoryBridge({root,accountScope:ACCOUNT,config:cfg,isAllowed:()=>true,fetchImpl:async(_url,init)=>{calls.push(JSON.parse(init.body));return new Response(JSON.stringify(reply));},log:{debug(){}}});
 try{await run({bridge,calls,cfg,setReply:r=>reply=r});}finally{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}
}
const miss=(extra={})=>({ok:true,generation:0,items:[],plan:{action:'recall',intent:'explicit_recall'},abstain:true,continuityItems:[fact],...extra});
test('previous evidence is sent by ID and separately rendered only after server revalidation',async()=>fixture(async({bridge,calls,setReply})=>{
 await bridge.recallTurn(CHAT,obs(A,'我最近作息怎么变了？'),'first');setReply(miss());
 const r=await bridge.recallTurn(CHAT,obs(A,'我家宠物叫什么名字？'),'next');
 assert.deepEqual(calls.at(-1).continuityIds,['night']);assert.equal(calls.at(-1).continuityGeneration,0);
 assert.match(r.text,/没有足够依据/);assert.match(r.text,/不影响其他已经确认/);assert.match(r.text,/最近改上夜班/);assert.deepEqual(r.items,[]);
}));

test('an ordinary topic change retains verified prior evidence without inventing a current answer',async()=>fixture(async({bridge,calls,setReply})=>{
 await bridge.recallTurn(CHAT,obs(A,'我最近作息怎么变了？'),'previous');setReply(miss({abstain:false,plan:{action:'recall',intent:'ordinary'}}));
 const state=await bridge.recallTurn(CHAT,obs(A,'今天想换个轻松话题'),'topic-change');
 assert.deepEqual(calls.at(-1).continuityIds,['night']);assert.match(state.text,/最近改上夜班/);assert.deepEqual(state.items,[]);
}));
test('continuity cannot cross member or chat and backend-invented IDs are ignored',async()=>fixture(async({bridge,calls,setReply})=>{
 await bridge.recallTurn(CHAT,obs(A,'作息'),'first');setReply(miss());
 for(const [chat,who]of [[CHAT,B],[OTHER,A]]){const r=await bridge.recallTurn(chat,obs(who,'我家宠物叫什么名字？'),'foreign');assert.equal(calls.at(-1).continuityIds,undefined);assert.doesNotMatch(r.text,/最近改上夜班/);}
 setReply(miss({continuityItems:[{...fact,id:'foreign-id'}]}));const r=await bridge.recallTurn(CHAT,obs(A,'宠物名字？'),'bad-id');assert.doesNotMatch(r.text,/最近改上夜班/);
}));
test('forgotten generation and corrected IDs cannot reuse local evidence text',async()=>fixture(async({bridge,calls,setReply})=>{
 await bridge.recallTurn(CHAT,obs(A,'作息'),'first');setReply(miss({continuityItems:[]}));
 assert.doesNotMatch((await bridge.recallTurn(CHAT,obs(A,'宠物名字？'),'corrected')).text,/最近改上夜班/);
 setReply(miss({generation:1}));assert.doesNotMatch((await bridge.recallTurn(CHAT,obs(A,'宠物名字？'),'forgot')).text,/最近改上夜班/);
 await bridge.recallTurn(CHAT,obs(A,'宠物名字？'),'after-forget');assert.equal(calls.at(-1).continuityIds,undefined);
}));
test('continuity expires after five minutes and respects total context budget',async()=>fixture(async({bridge,calls,cfg,setReply})=>{
 const clock=Date.now;let at=clock();Date.now=()=>at;
 try{await bridge.recallTurn(CHAT,obs(A,'作息'),'first');setReply(miss());cfg.memory.maxContextChars=100;
  const tiny=await bridge.recallTurn(CHAT,obs(A,'宠物名字？'),'tiny');assert.ok(tiny.text.length<=100);assert.doesNotMatch(tiny.text,/最近改上夜班/);
  at+=300001;await bridge.recallTurn(CHAT,obs(A,'宠物名字？'),'expired');assert.equal(calls.at(-1).continuityIds,undefined);
 }finally{Date.now=clock;}
}));

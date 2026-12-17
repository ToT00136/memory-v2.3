import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
const ROOT=path.resolve(import.meta.dirname,'..');
const config={memory:{enabled:true,emotion:{enabled:false},wormhole:{enabled:false,limit:2},journal:{enabled:false},retrieval:{enabled:true,contextLimit:5,evidenceLimit:0,evidenceChars:0},arbiter:{enabled:false},timeoutMs:1500},wechat:{whitelist:{private:[99123401],groups:[]}}};

test('real Handler feeds all three shadow views without changing recall, prompt or API calls',async()=>{
 const child=spawnPython(['-B',path.join(ROOT,'tests/working-memory-store-fixture.py')],{windowsHide:true,stdio:['pipe','pipe','pipe']});
 const rl=createInterface({input:child.stdout}),pending=[],queue=[];let stderr='';child.stderr.setEncoding('utf8').on('data',x=>stderr+=x);rl.on('line',x=>{const f=pending.shift();f?f(x):queue.push(x);});
 const read=()=>queue.length?Promise.resolve(queue.shift()):new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('fixture timeout '+stderr)),10000);pending.push(x=>{clearTimeout(timer);resolve(x);});});
 const send=async x=>{child.stdin.write(JSON.stringify(x)+'\n');return JSON.parse(await read());};const ready=JSON.parse(await read()),account=ready.account,subject=ready.members[0],chat=ready.chats[0],bridges=[];
 try{
  const source='e'.repeat(64),observedAt=1792497600000,content='星河项目在2026-10-20完成复审。',raw=content+'那时我非常兴奋。';
  const saved=await send({op:'http',route:'/remember',request:{accountScope:account,chatKey:chat,requestId:'shadow-event',expectedGeneration:0,items:[{subjectId:subject,subject:'测试成员',kind:'event',slot:'project_stage',topicKey:'星河项目',content,claimText:content,sourceIds:[source],emotion:{label:'excited',valence:.72,arousal:.88,dominance:.67,intensity:.96,confidence:.9,evidenceText:'我非常兴奋',sourceId:source,current:false}}],sourceRecords:[{subjectId:subject,sourceId:source,text:raw,observedAt}]}});assert.equal(saved.status,200,JSON.stringify(saved));
  const calls=[[],[]];for(let i=0;i<2;i++)bridges.push(createMemoryBridge({root:ready.root,accountScope:account,config,isAllowed:()=>true,log:{debug(){}},residency:{enabled:true,shadowChannels:i===1,now:()=>1793232000000},fetchImpl:async(url,init)=>{const route=new URL(url).pathname,body=JSON.parse(init.body);const r=await send({op:'http',route,request:body});calls[i].push({route,body,returnedIds:r.body.items?.map(x=>x.id),nativeCalls:r.storeRecallCalls,revalidations:r.nativeRevalidateCount});return new Response(JSON.stringify(r.body),{status:r.status});}}));
  assert.equal('shadowSnapshot' in bridges[0],false);assert.equal(typeof bridges[1].shadowSnapshot,'function');
  const input=[{subjectId:subject,subject:'测试成员',sourceId:'f'.repeat(64),text:'星河项目的经过如何？',sourceText:'星河项目的经过如何？',at:1793232000000}];
  // Keep the original nonmatching wording as a negative control: shadow mode
  // cannot manufacture missing candidates or improve the retriever by itself.
  const emptyOff=await bridges[0].recallTurn(chat,input,'negative'),emptyOn=await bridges[1].recallTurn(chat,input,'negative');assert.equal(emptyOn.contextItemIds.length,0);assert.equal(emptyOff.contextItemIds.length,0);assert.deepEqual(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).channels.fact,[]);
  const literal=input.map(x=>({...x,text:'星河项目',sourceText:'星河项目'}));const off=await bridges[0].recallTurn(chat,literal,'paired'),on=await bridges[1].recallTurn(chat,literal,'paired');
  assert.ok(on.contextItemIds.length>0);for(const field of ['text','replyBoundary','items','contextItemIds','diagnostics','plan','generation','workingPlan'])assert.deepEqual(on[field],off[field],field);assert.deepEqual(calls[1],calls[0]);assert.ok(on.residency.fullRecallCalls>0);assert.equal(on.residency.hit,false);
  const snapshot=bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject});assert.equal(snapshot.rendered,false);assert.equal(snapshot.channels.fact.length,1);assert.equal(snapshot.channels.gist.length,1);assert.equal(snapshot.channels.affect.length,1);assert.equal(snapshot.channels.affect[0].current,false);assert.equal(snapshot.channels.affect[0].emotionObservedAt,observedAt);assert.equal(snapshot.channels.fact[0].eventStart,'2026-10-20');assert.deepEqual(snapshot.selection.memoryIds,on.contextItemIds);assert.doesNotMatch(on.text+on.replyBoundary,/shadow_only|extractive_fact_reference|user_rehearsal|strength|halfLife/);
  assert.deepEqual(bridges[1].shadowSnapshot({chatKey:chat,subjectId:ready.members[1]}).channels.fact,[]);assert.deepEqual(bridges[1].shadowSnapshot({chatKey:ready.chats[2],subjectId:subject}).channels.fact,[]);
  const count=calls[1].length;await bridges[1].recallTurn(chat,[{...literal[0],sourceId:'invalid'}],'invalid-source');assert.equal(calls[1].length,count);assert.deepEqual(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).selection.memoryIds,[]);
  await bridges[1].recallTurn(chat,literal,'fresh-again');assert.ok(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).selection.memoryIds.length);
  await bridges[1].recallTurn(chat,[literal[0],{...literal[0],subjectId:ready.members[1],sourceId:'a'.repeat(64)}],'multi-member');assert.deepEqual(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).selection.memoryIds,[]);
  const taskInput=literal.map(x=>({...x,sourceId:'b'.repeat(64),text:'帮我写一个 Python 求和函数。',sourceText:'帮我写一个 Python 求和函数。'}));
  const task=await bridges[1].recallTurn(chat,taskInput,'no-relevant-memory-task');assert.equal(task.answerContract.mode,'task');assert.equal(task.abstain,false);assert.deepEqual(task.items,[]);assert.deepEqual(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).selection.memoryIds,[]);
  await bridges[1].recallTurn(chat,literal,'before-source-revoke');assert.ok(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).selection.memoryIds.length);
  const revoked=await send({op:'revoke_source',account,chat,subjectId:subject,sourceId:source});assert.equal(revoked.ok,true);assert.equal(revoked.simulated,true);assert.equal(revoked.remainingSourceRecords,0);assert.ok(revoked.sourceRecordTombstones>0);
  const afterRevoke=await bridges[1].recallTurn(chat,literal,'after-source-revoke');assert.deepEqual(afterRevoke.contextItemIds,[]);assert.deepEqual(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject}).selection.memoryIds,[]);assert.doesNotMatch(JSON.stringify(bridges[1].shadowSnapshot({chatKey:chat,subjectId:subject})),/那时我非常兴奋|完成复审/);
 }finally{for(const bridge of bridges)bridge.dispose();try{await send({op:'stop'});}finally{child.stdin.end();if(child.exitCode===null)await new Promise(resolve=>child.once('exit',resolve));rl.close();}assert.equal(stderr,'');}
});

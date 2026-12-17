import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const HERE=path.dirname(fileURLToPath(import.meta.url));
const ROOT=path.resolve(HERE,'..');
const FIXTURE=path.join(HERE,'working-memory-store-fixture.py');
const CFG={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:false},wormhole:{enabled:false,limit:2},
 retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05},
 port:5032,timeZone:'Europe/London',timeoutMs:250,extractTimeoutMs:1500,minCharsToExtract:8,
 chats:{'wechat:private:99123401':true,'wechat:private:99123402':true,'wechat:group:99123403':true}},
 wechat:{whitelist:{private:['99123401','99123402'],groups:['99123403']}}};

async function launchFixture(){
 const child=spawnPython(['-B',FIXTURE],{stdio:['pipe','pipe','pipe']});
 const rl=createInterface({input:child.stdout});const lines=[];const waiters=[];let stderr='';
 child.stderr.setEncoding('utf8').on('data',x=>stderr+=x);
 rl.on('line',line=>{const waiter=waiters.shift();if(waiter)waiter.resolve(line);else lines.push(line);});
 const line=label=>lines.length?Promise.resolve(lines.shift()):new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(new Error('fixture response timeout for '+label+'; stderr='+stderr)),10000);
  waiters.push({resolve:x=>{clearTimeout(timer);resolve(x);}});
 });
 const send=async command=>{child.stdin.write(JSON.stringify(command)+'\n');return JSON.parse(await line(command.op==='http'?command.route:command.op));};
 const ready=JSON.parse(await line('ready'));assert.equal(ready.ready,true);
 return {child,ready,send,close:async()=>{try{await send({op:'stop'});}catch{}child.stdin.end();await new Promise(resolve=>child.once('exit',resolve));rl.close();}};
}

const sourceId=(n)=>String(n).padStart(64,'0');
async function seed(fx){
 const {account,chats:[chat],members:[subject]}=fx.ready;
 const memoryIds={};
 const rows=[
  {content:'用户的兴趣爱好是游泳',quote:'我喜欢游泳，这是我的兴趣爱好。',slot:'hobby',source:sourceId(1)},
  {content:'用户平时的饮食口味偏清淡',quote:'我平时口味偏清淡。',slot:'diet_preference',source:sourceId(2)},
 ];
 for(let i=0;i<rows.length;i++){
  const row=rows[i];const result=await fx.send({op:'http',route:'/remember',request:{accountScope:account,chatKey:chat,
   requestId:'replay-seed-'+i,expectedGeneration:0,subjectIds:[subject],
   items:[{subjectId:subject,subject:'用户',kind:'preference',slot:row.slot,content:row.content,claimText:row.quote,sourceIds:[row.source]}],
   sourceRecords:[{sourceId:row.source,subjectId:subject,text:row.quote,observedAt:1761609600000,originalLength:row.quote.length}]}});
  assert.equal(result.status,200,JSON.stringify(result.body));
  memoryIds[row.slot]=result.body.memoryIds[0];
 }
 return memoryIds;
}

function bridgeFor(fx,{enabled,clock,apiCalls,nativeRecallCalls}){
 const {account}=fx.ready;
 const residency=enabled?{enabled:true,now:()=>clock.value,validate:async request=>{
  const answer=await fx.send({op:'http',route:'/working-set',request});apiCalls.push('validate');return answer.body;
 }}:undefined;
 return createMemoryBridge({root:fx.ready.root,accountScope:account,config:CFG,isAllowed:()=>true,log:{debug(){}},
  ...(residency?{residency}:{}),fetchImpl:async(url,init)=>{
   const route=new URL(String(url)).pathname;const response=await fx.send({op:'http',route,request:JSON.parse(init.body)});
   apiCalls.push(route);nativeRecallCalls.push(...(response.storeRecallCalls??[]));
   return new Response(JSON.stringify(response.body),{status:response.status,headers:{'content-type':'application/json'}});
  }});
}

const turns=[
 ['hobby-1','你还记得我的兴趣爱好吗？','hobby'],
 ['hobby-2','你还记得我的兴趣爱好吗？','hobby'],
 ['off-topic-1','今天想聊聊旅行计划。',null],
 ['diet-1','你还记得我的口味吗？','diet_preference'],
 ['diet-2','你还记得我的口味吗？','diet_preference'],
 ['off-topic-2','最近在看一部新电影。',null],
 ['hobby-3','你还记得我的兴趣爱好吗？','hobby'],
 ['other-member','你还记得我的兴趣爱好吗？',null,'member'],
 ['other-chat','你还记得我的口味吗？',null,'chat'],
 ['group-scope','你还记得我的兴趣爱好吗？',null,'group'],
 ['diet-3','你还记得我的口味吗？','diet_preference'],
 ['off-topic-3','图书馆附近有什么好吃的？',null],
];

async function replay(enabled){
 const started=performance.now();
 const fx=await launchFixture();await seed(fx);const {chats,members}=fx.ready;
 let clock=1761609600000;const apiCalls=[],nativeRecallCalls=[];
 const bridge=bridgeFor(fx,{enabled,clock:{get value(){return clock;}},apiCalls,nativeRecallCalls});
 const outputs=[];
 try{
  for(let index=0;index<turns.length;index++){
   const [id,text,expectedSlot,scope='default']=turns[index];clock+=30000;
   const chat=scope==='chat'?chats[1]:scope==='group'?chats[2]:chats[0];
   const subject=scope==='member'?members[1]:members[0];
   const observation={subjectId:subject,sourceId:sourceId(100+index),subject:'用户',text,sourceText:text,at:clock};
   const state=await bridge.recallTurn(chat,[observation],id);
   const matching=state.items.filter(x=>x.subjectId===subject&&x.slot===expectedSlot);
   if(expectedSlot)assert.ok(matching.length>0,`${enabled?'resident':'baseline'} ${id}: expected ${expectedSlot}; ids=${state.items.map(x=>x.id)} text=${state.text}`);
   else assert.equal(state.contextItemIds.length,0,`${id} must not inject another member/chat/topic fact`);
   assert.ok(state.text.length<=1800,`${id} exceeded the fixed prompt budget`);
   assert.ok(state.contextItemIds.length<=5,`${id} exceeded the fixed item budget`);
   assert.equal(new Set(state.contextItemIds).size,state.contextItemIds.length,`${id} injected duplicate IDs`);
   assert.doesNotMatch(state.text,/residency|activity|halfLife|lease|validationCalls|residentPlan/);
   outputs.push({id,expectedSlot,ids:state.contextItemIds,facts:state.items.filter(x=>state.contextItemIds.includes(x.id)).map(x=>({content:x.content,status:x.status,subjectId:x.subjectId,slot:x.slot})),text:state.text,
    chars:state.diagnostics.contextChars,residency:state.residency??null});
  }
  return {outputs,apiCalls,nativeRecallCalls,contextCharsTotal:outputs.reduce((n,x)=>n+x.chars,0),elapsedMs:performance.now()-started};
 }finally{bridge.dispose();await fx.close();}
}

test('real scoped recall replay keeps evidence quality while resident validation reduces repeated full retrieval',async()=>{
 const baseline=await replay(false);const resident=await replay(true);
 for(let i=0;i<turns.length;i++){
  const a=baseline.outputs[i],b=resident.outputs[i];
  const canonical=facts=>facts.map(({content,status,subjectId,slot})=>({content,status,subjectId,slot}))
   .sort((x,y)=>JSON.stringify(x).localeCompare(JSON.stringify(y)));
  assert.deepEqual(canonical(a.facts),canonical(b.facts),`injected fact parity (content/status/subject/slot) on ${a.id}`);
  if(a.expectedSlot)assert.ok(a.facts.some(x=>x.slot===a.expectedSlot),`baseline misses ${a.id}`);
  assert.ok(a.chars<=1800&&b.chars<=1800);
 }
 const baselineRecall=baseline.apiCalls.filter(x=>x==='/recall').length;
 const residentRecall=resident.apiCalls.filter(x=>x==='/recall').length;
 assert.ok(residentRecall<baselineRecall,`resident must reduce /recall calls (${residentRecall} vs ${baselineRecall})`);
 assert.ok(resident.apiCalls.filter(x=>x==='validate').length>0,'resident use must go through native scoped revalidation');
 assert.ok(resident.nativeRecallCalls.length<=baseline.nativeRecallCalls.length,'resident path must not increase native Store.recall calls');
 console.log(JSON.stringify({baseline:{turns:baseline.outputs.length,apiRecallCalls:baselineRecall,nativeStoreRecallCalls:baseline.nativeRecallCalls.length,
  validationCalls:baseline.apiCalls.filter(x=>x==='validate').length,totalContextChars:baseline.contextCharsTotal,elapsedMs:baseline.elapsedMs},
  resident:{turns:resident.outputs.length,apiRecallCalls:residentRecall,nativeStoreRecallCalls:resident.nativeRecallCalls.length,
   validationCalls:resident.apiCalls.filter(x=>x==='validate').length,totalContextChars:resident.contextCharsTotal,elapsedMs:resident.elapsedMs},
  factParity:'content,status,subjectId,slot',scopeChecks:3,contextLimit:1800,maxItems:5},null,2));
});

test('real correction and forget invalidate resident IDs through native revalidation',async()=>{
 const fx=await launchFixture();const ids=await seed(fx);const {account,chats:[chat],members:[subject]}=fx.ready;
 let clock=1761609600000;const apiCalls=[],nativeRecallCalls=[];
 const bridge=bridgeFor(fx,{enabled:true,clock:{get value(){return clock;}},apiCalls,nativeRecallCalls});
 const ask=(text,source,id)=>bridge.recallTurn(chat,[{subjectId:subject,sourceId:sourceId(source),subject:'用户',text,sourceText:text,at:++clock}],id);
 const request=(route,body)=>fx.send({op:'http',route,request:{accountScope:account,chatKey:chat,...body}});
 try{
 const first=await ask('你还记得我的兴趣爱好吗？',200,'seed-resident');
  assert.ok(first.items.some(x=>x.id===ids.hobby));
  const correction=await request('/remember',{requestId:'real-correction',expectedGeneration:0,
   items:[{subjectId:subject,subject:'用户',kind:'preference',slot:'hobby',content:'用户的兴趣爱好是阅读',claimText:'我现在更喜欢阅读，这是我的兴趣爱好。',sourceIds:[sourceId(3)],supersedes:ids.hobby}],
   sourceRecords:[{sourceId:sourceId(3),subjectId:subject,text:'我现在更喜欢阅读，这是我的兴趣爱好。',observedAt:1761609600000,originalLength:18}]});
  assert.equal(correction.status,200,JSON.stringify(correction.body));
  const oldValidation=await fx.send({op:'validate',request:{accountScope:account,chatKey:chat,subjectIds:[subject],memoryIds:[ids.hobby],expectedGeneration:correction.body.generation}});
  assert.deepEqual(oldValidation.body.items,[],'superseded source ID must fail native revalidation');
  const corrected=await ask('你还记得我的兴趣爱好吗？',201,'after-correction');
  assert.ok(corrected.items.some(x=>x.content==='用户的兴趣爱好是阅读'));
  assert.ok(!corrected.contextItemIds.includes(ids.hobby));
  const newId=correction.body.memoryIds[0];
  const deleted=await request('/forget',{memoryId:newId});assert.equal(deleted.status,200,JSON.stringify(deleted.body));
  const deletedValidation=await fx.send({op:'validate',request:{accountScope:account,chatKey:chat,subjectIds:[subject],memoryIds:[newId],expectedGeneration:deleted.body.generation}});
  assert.deepEqual(deletedValidation.body.items,[],'forgotten ID must fail native revalidation');
  const afterForget=await ask('你还记得我的兴趣爱好吗？',202,'after-forget');
  assert.ok(!afterForget.contextItemIds.includes(newId));
  assert.ok(!afterForget.text.includes('游泳')&&!afterForget.text.includes('阅读'));
  assert.ok(apiCalls.includes('validate'),'resident candidates are checked with the native validator');
  assert.ok(nativeRecallCalls.length>0,'invalid resident entries fall back through the real /recall handler');
 }finally{bridge.dispose();await fx.close();}
});


test('coverage HTTP handler is opt-in, rejects unsupported scope/need and preserves legacy shape',async()=>{
 const fx=await launchFixture();await seed(fx);const {account,chats:[chat],members:[subject,other]}=fx.ready;const body={accountScope:account,chatKey:chat,subjectIds:[subject],expectedGeneration:0};
 try{
  const call=request=>fx.send({op:'http',route:'/working-set',request:{...body,...request}});
  const fresh=await call({coverageMode:'resident_profile_v1',needKey:'diet_preference'});assert.equal(fresh.status,200);assert.equal(fresh.body.coverage.complete,true);assert.equal(fresh.body.coverage.cardinality,1);assert.equal(fresh.body.items[0].slot,'diet_preference');assert.equal(fresh.body.budgetExhausted,false);
  const legacy=await call({selectors:[{subjectId:subject,kind:'preference',slot:'diet_preference'}]});assert.equal(legacy.status,200);assert.equal('coverage' in legacy.body,false);
  for(const request of [{coverageMode:'invalid',needKey:'diet_preference'},{coverageMode:'resident_profile_v1',needKey:'unknown'},{coverageMode:'resident_profile_v1',needKey:'diet_preference',subjectIds:[subject,other]}]){const rejected=await call(request);assert.equal(rejected.status,400);assert.equal(rejected.body.ok,false);}
 }finally{await fx.close();}
});

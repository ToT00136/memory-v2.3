import {fileURLToPath} from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const A='a'.repeat(64),S='b'.repeat(64),SRC='c'.repeat(64),CHAT='wechat:private:600036',NOW=Date.now()-1000;
const scope={accountScope:A,chatKey:CHAT,perspective:'self'};
const observations=[{subjectId:S,subject:'synthetic person',sourceId:SRC,text:'synthetic mountain walk?',sourceText:'synthetic mountain walk?',at:NOW}];

async function fixture(t){
 const child=spawnPython(['-B',fileURLToPath(new URL('./reflection-store-fixture.py',import.meta.url))],{stdio:['pipe','pipe','pipe']});
 const lines=createInterface({input:child.stdout});let pending=null,stderr='';
 child.stderr.on('data',chunk=>stderr+=chunk);
 lines.on('line',line=>{const request=pending;pending=null;try{request?.resolve(JSON.parse(line));}catch(error){request?.reject(error);}});
 child.on('error',error=>pending?.reject(error));
 child.on('exit',()=>pending?.reject(Error('RAM fixture exited: '+stderr)));
 const send=async(route,body={})=>{
  assert.equal(pending,null,'stdio fixture calls must be serialized');
  const response=await new Promise((resolve,reject)=>{pending={resolve,reject};child.stdin.write(JSON.stringify({route,body})+'\n');});
  assert.equal(response.fixtureError,undefined,JSON.stringify(response));return response;
 };
 t.after(async()=>{child.stdin.end();await new Promise(resolve=>child.exitCode!==null?resolve():child.once('exit',resolve));lines.close();assert.equal(stderr,'');});
 return send;
}

for(const backend of ['rules','fake-model'])test('actual Python '+backend+' generate/store/admit/recall/correct/revoke reaches Node context without becoming facts', {timeout:15000},async t=>{
 const send=await fixture(t);
 if(backend==='fake-model')await send('/fixture/use-fake-model',{
  backend:'model',vendor:'synthetic-fake',purpose:'Review synthetic evidence use',
  dataSent:{scope:{...scope,subjectId:S},fields:['memoryId','sourceIds','content']},
  budget:{maxCalls:1,maxChars:10000,maxTokens:10000,maxCost:'0.10',maxInputChars:8000,maxOutputChars:400,maxOutputTokens:200,maxCallCost:'0.10',currency:'USD'}
 });
 const seed=await send('/remember',{...scope,requestId:'reflection-e2e-seed',expectedGeneration:0,
  items:[{subjectId:S,subject:'synthetic person',kind:'event',content:'synthetic mountain walk',sourceIds:[SRC],importance:.8,confidence:.9}],
  sourceRecords:[{subjectId:S,sourceId:SRC,text:'synthetic mountain walk',role:'user',observedAt:NOW}]});
 assert.equal(seed.stored,1);const mid=seed.memoryIds[0];
 const generated=await send('/reflection/generate',{...scope,subjectId:S,memoryIds:[mid],expectedGeneration:0});
 const record=generated.reflection;assert.equal(record.status,'candidate');assert.equal(record.evidence,false);
 if(backend==='fake-model')assert.equal(record.uncertainty,'model_inference_unverified');
 assert.deepEqual(record.provenance.memoryIds,[mid]);assert.deepEqual(record.provenance.sourceIds,[SRC]);
 const calls=[];
 const config={memory:{enabled:true,journal:{enabled:false},retrieval:{enabled:true,evidenceLimit:0,evidenceChars:0},arbiter:{enabled:false},growth:{enabled:false}},wechat:{whitelist:{private:['600036']}}};
 const bridge=createMemoryBridge({accountScope:A,config,log:{debug(){}},extractImpl:async()=>{throw Error('question must not enter writer');},authorityTransport:async(route,body)=>{calls.push({route,body});return send(route,body);}});
 t.after(()=>bridge.dispose());
 const ask=batch=>bridge.recallTurn(CHAT,observations,batch);
 const before=await ask('before-admission');assert.deepEqual(before.items.map(x=>x.id),[mid]);assert.equal(before.reflection,undefined);assert.doesNotMatch(before.text,/自反思/);
 await send('/reflection/admit',{...scope,reflectionId:record.id,expectedGeneration:0});
 const admitted=await ask('after-admission');assert.match(admitted.text,/自反思指导/);assert.match(admitted.text,/Before reusing/);
 if(backend==='fake-model')assert.match(admitted.text,/模型推断，未经核实；仅作候选，不能更改核心身份、成为事实或执行永久删除/);
 assert.deepEqual(admitted.reflection.items.map(x=>x.id),[record.id]);assert.deepEqual(admitted.items.map(x=>x.id),[mid]);
 assert.deepEqual(admitted.diagnostics.injectedIds,[mid]);assert.deepEqual(admitted.evidence,[]);assert.equal(admitted.growth,undefined);
 assert.equal(bridge.scheduleExtract(CHAT,observations,'synthetic answer','after-admission',admitted),false);
 const corrected=await send('/reflection/correct',{...scope,reflectionId:record.id,content:'Review current source roles before responding.',expectedGeneration:0});
 assert.equal(corrected.reflection.status,'candidate');assert.equal(corrected.reflection.supersedes,record.id);
 await bridge.revalidateReflections(CHAT,admitted);assert.doesNotMatch(admitted.text,/自反思|Before reusing/);assert.deepEqual(admitted.reflection.items,[]);
 const awaitingAdmission=await ask('replacement-candidate');assert.equal(awaitingAdmission.reflection,undefined);
 await send('/reflection/admit',{...scope,reflectionId:corrected.reflection.id,expectedGeneration:corrected.generation});
 const replacement=await ask('replacement-admitted');assert.match(replacement.text,/Review current source roles/);assert.doesNotMatch(replacement.text,/Before reusing/);
 if(backend==='fake-model')assert.match(replacement.text,/模型推断，未经核实/);
 const revoked=await send('/reflection/revoke',{...scope,reflectionId:corrected.reflection.id,expectedGeneration:corrected.generation});
 assert.equal(revoked.revoked,true);
 await bridge.revalidateReflections(CHAT,replacement);assert.doesNotMatch(replacement.text,/自反思|Review current source/);
 const after=await ask('after-revocation');assert.equal(after.reflection,undefined);assert.deepEqual(after.items.map(x=>x.id),[mid]);
 const persisted=await send('/fixture/inspect');assert.equal(persisted.factCount,1);assert.equal(persisted.sourceRecordCount,1);assert.deepEqual(persisted.reflectionStatuses.sort(),['revoked','superseded']);
 assert.equal(persisted.backendCalls,backend==='fake-model'?1:0);
 assert.ok(calls.some(x=>x.route==='/reflection/revalidate'));assert.equal(calls.some(x=>/growth|remember|writes\//.test(x.route)),false);
});

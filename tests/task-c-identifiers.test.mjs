import {fileURLToPath} from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import {makeExtractionContract} from '../core/memory/FactExtraction.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {memoryEnabled,validateMemorySettings} from '../core/memory/MemoryPolicy.mjs';
import {sourceRevokeRequest,sourceStatusRequest} from '../core/memory/SourceRevocation.mjs';

const A='a'.repeat(64),P='b'.repeat(64),S='c'.repeat(64),AT=1700000000000;
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
const original='我正在学习 Rust 编程，请记住。';

async function fixture(t,chatKey){
 const child=spawnPython(['-B',fileURLToPath(new URL('./task_c_identifier_fixture.py',import.meta.url))],{stdio:['pipe','pipe','pipe']});
 const lines=createInterface({input:child.stdout});let pending=null,stderr='';
 child.stderr.on('data',data=>stderr+=data);
 lines.on('line',line=>{const task=pending;pending=null;try{task?.resolve(JSON.parse(line));}catch(error){task?.reject(error);}});
 child.on('error',error=>pending?.reject(error));
 child.on('exit',()=>pending?.reject(Error('identifier fixture exited: '+stderr)));
 const send=async(route,body={})=>{
  assert.equal(pending,null,'stdio fixture requests must be serialized');
  const result=await new Promise((resolve,reject)=>{pending={resolve,reject};child.stdin.write(JSON.stringify({route,body})+'\n');});
  assert.equal(result.fixtureError,undefined,JSON.stringify(result));return result;
 };
 t.after(async()=>{child.stdin.end();await new Promise(resolve=>child.exitCode!==null?resolve():child.once('exit',resolve));lines.close();assert.equal(stderr,'');});
 await send('/fixture/scope',{accountScope:A,chatKey});
 return send;
}

test('hex source IDs canonicalize in extraction aliases while legacy IDs stay opaque',()=>{
 const observation={subjectId:P,sourceId:S.toUpperCase(),subject:'Synthetic',text:original,at:AT,role:'user'};
 const contract=makeExtractionContract({observations:[observation]});
 for(const source of ['s1',S,S.toUpperCase()]){
  const rebound=contract.rebind([{subjectId:'p1',kind:'fact',sourceIds:[source]}]);
  assert.equal(rebound.invalid,0);assert.deepEqual(rebound.items[0].sourceIds,[S]);
  assert.equal(rebound.items[0].sourceReferences[0].sourceId,S);
 }
 const opaque='9223372036854775807';
 const legacy=makeExtractionContract({observations:[{...observation,sourceId:opaque}]});
 assert.deepEqual(legacy.rebind([{subjectId:'p1',sourceIds:['s1']}]).items[0].sourceIds,[opaque]);
 const mixed=makeExtractionContract({observations:[{...observation,sourceId:'Legacy-ID'}]});
 assert.equal(mixed.rebind([{subjectId:'p1',sourceIds:['legacy-id']}]).invalid,1);
});

test('case variants cannot hide conflicting source metadata from extraction',()=>{
 const observation={subjectId:P,sourceId:S,subject:'Synthetic',text:original,at:AT,role:'user'};
 const contract=makeExtractionContract({observations:[observation,{...observation,sourceId:S.toUpperCase(),text:'不同的原话'}]});
 assert.deepEqual(contract.rebind([{subjectId:'p1',sourceIds:['s2']}]),{items:[],invalid:1});
 const same=makeExtractionContract({observations:[observation,{...observation,subjectId:P.toUpperCase(),sourceId:S.toUpperCase()}]});
 assert.equal(same.rebind([{subjectId:P.toUpperCase(),sourceIds:[S.toUpperCase()]}]).invalid,0);
});

test('transport strings and BigInts preserve adjacent huge message IDs without collisions',()=>{
 const key='wechat:group:9223372036854775807',ids=['9007199254740992','9007199254740993','9223372036854775806','9223372036854775807','-9223372036854775808'];
 const rows=ids.map(message_id=>({sender_id:'9223372036854775807',sender_key:P,text:original,timestamp:AT,message_id}));
 const observations=memoryObservations(key,rows);
 assert.equal(observations.length,ids.length);
 assert.equal(new Set(observations.map(o=>o.sourceId)).size,ids.length);
 for(let i=0;i<ids.length;i++)assert.equal(observations[i].sourceId,hash(key+'\0'+P+'\0'+ids[i]));
 const [big]=memoryObservations(key,[{...rows[0],sender_id:9223372036854775807n,message_id:9223372036854775807n}]);
 assert.equal(big.sourceId,observations[3].sourceId);
});

test('unsafe numeric transport IDs are rejected before identity hashing',()=>{
 const row={sender_id:'123',message_id:'1',text:original,timestamp:AT},key='wechat:private:123';
 assert.equal(memoryObservations(key,[{...row,message_id:Number('9007199254740993')}]).length,0);
 assert.equal(memoryObservations('wechat:group:123',[{...row,sender_key:P,sender_id:Number('9223372036854775807')}]).length,0);
 assert.equal(memoryObservations(key,[{...row,message_id:Number.MAX_SAFE_INTEGER}]).length,1);
});

test('large chat IDs use the same string scope in settings and source management',()=>{
 const key='wechat:private:9223372036854775807',messageId='9223372036854775806';
 const config={memory:{enabled:true,chats:{[key]:true}},wechat:{whitelist:{private:['9223372036854775807']}}};
 validateMemorySettings(config.memory,config);assert.equal(memoryEnabled(config,key),true);
 assert.equal(memoryEnabled({...config,wechat:{whitelist:{private:[Number('9223372036854775807')]}}},key),false);
 const request=sourceRevokeRequest({conversationKey:key,subjectId:P.toUpperCase(),messageId,expectedGeneration:0});
 assert.equal(request.messageId,messageId);assert.equal(request.sourceId,hash(key+'\0'+P+'\0'+messageId));
 assert.deepEqual(sourceStatusRequest({conversationKey:key,observations:[{subjectId:P.toUpperCase(),sourceId:S.toUpperCase()}]}).observations,[{subjectId:P,sourceId:S}]);
});

for(const journal of [false,true])test(`actual JS bridge to Python ${journal?'journal recovery and ':''}store preserves huge string IDs and canonical sources`,{timeout:15000},async t=>{
 const sender='9223372036854775807',messageId='9223372036854775806',chatKey='wechat:private:'+sender;
 const send=await fixture(t,chatKey),[observation]=memoryObservations(chatKey,[{sender_id:sender,message_id:messageId,text:original,timestamp:AT}],{includeSourceText:true});
 assert.ok(observation);assert.equal(observation.subjectId,hash('private\0'+chatKey+'\0'+sender));
 assert.equal(observation.sourceId,hash(chatKey+'\0'+observation.subjectId+'\0'+messageId));
 const scope={accountScope:A,chatKey},calls=[];
 const config={memory:{enabled:true,journal:{enabled:journal},retrieval:{enabled:true},arbiter:{enabled:false},reranker:{enabled:false}},wechat:{whitelist:{private:[sender],groups:[]}}};
 const make=busy=>createMemoryBridge({accountScope:A,config,foregroundBusy:()=>busy,log:{debug(){}},
  authorityTransport:async(route,body)=>{calls.push({route,body});return send(route,body);},extractImpl:async input=>{
   assert.equal(input.chatKey,chatKey);assert.equal(input.batchId,messageId);
   assert.equal(input.observations[0].sourceId,observation.sourceId);
   return {items:[{subjectId:observation.subjectId.toUpperCase(),subject:'Synthetic',kind:'fact',slot:'study_language',content:'用户正在学习 Rust 编程',claimText:'我正在学习 Rust 编程',importance:.7,confidence:.9,sourceIds:[observation.sourceId.toUpperCase()]}]};
  }});
 let first=make(journal);t.after(()=>first?.dispose());
 const input=[{...observation,sourceId:observation.sourceId.toUpperCase()}];
 const state=await first.recallTurn(chatKey,input,messageId);
 assert.equal(state.generation,0);
 if(journal){
  assert.equal(state.writeAdmission?.status,'pending');
  const pending=await send('/fixture/rows');
  assert.equal(pending.jobs[0].request_id,messageId);assert.equal(pending.jobs[0].request_type,'text');
  const task=JSON.parse(pending.jobs[0].payload);
  assert.equal(task.observations[0].sourceId,observation.sourceId);
  assert.equal(task.observations[0].subjectId,observation.subjectId);
  first.dispose();first=make(false);
 }else assert.equal(first.scheduleExtract(chatKey,input,'',messageId,state),true);
 assert.equal(await first.drain(),true);
 const rows=await send('/fixture/rows');
 assert.equal(rows.sources.length,1);assert.equal(rows.sources[0].chat,chatKey);
 assert.equal(rows.sources[0].source_id,observation.sourceId);assert.equal(rows.sources[0].source_type,'text');
 assert.equal(rows.records.length,1);assert.equal(rows.records[0].original_text,original);
 const saved=calls.find(call=>call.route==='/remember');assert.ok(saved);
 assert.equal(saved.body.requestId,messageId);assert.deepEqual(saved.body.items[0].sourceIds,[observation.sourceId]);
 assert.equal(saved.body.sourceRecords[0].sourceId,observation.sourceId);
 if(journal)assert.equal((await send('/writes/status',{...scope,requestId:messageId})).status,'stored');
 const evidence=await send('/evidence',{...scope,subjectIds:[observation.subjectId],memoryIds:[(await send('/recall',{...scope,subjectIds:[observation.subjectId],query:'Rust',limit:5})).items[0].id],expectedGeneration:0,maxChars:1200});
 assert.equal(evidence.items[0].sourceId,observation.sourceId);
 assert.equal(evidence.items[0].text,original);
 const revoked=await first.revokeSource(chatKey,{subjectId:observation.subjectId.toUpperCase(),sourceId:observation.sourceId.toUpperCase(),expectedGeneration:0});
 assert.equal(revoked.sourceRevoked,true);
 assert.deepEqual((await first.sourceStatus(chatKey,input)).revokedSourceIds,[observation.sourceId]);
 assert.equal((await send('/fixture/rows')).sources.length,0);
});

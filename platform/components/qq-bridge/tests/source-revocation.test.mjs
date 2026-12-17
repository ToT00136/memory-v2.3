import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {MessageBuffer,recordSourceRevocation,rawMessageSource,replyDeliveryParts} from '../src/core/message-buffer.js';
import {SocialEngine} from '../src/core/social-engine.js';
import {MediaOutbox} from '../src/core/media-outbox.js';
import {DshPluginClient} from '../src/dsh/plugin-client.js';

const key='wechat:group:9001',subjectId='a'.repeat(64),otherSubject='b'.repeat(64);
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
const message=(overrides={})=>({platform:'wechat',kind:'group',conversation_id:'9001',sender_id:'9002',sender_key:subjectId,sender_name:'Synthetic member',self_id:'9999',message_id:'message-A',text:'Synthetic source detail',timestamp:Math.floor(Date.now()/1000),images:[],...overrides});
const fixtures=path.resolve(import.meta.dirname,'../../../../..','runtime/test-data/node-fixtures');
fs.mkdirSync(fixtures,{recursive:true});
function fixture(){const directory=fs.mkdtempSync(path.join(fixtures,'revoke-'));const file=path.join(directory,'synthetic-messages.json');return {file,buffer:new MessageBuffer(file)};}
function defer(){let resolve;const promise=new Promise(done=>{resolve=done;});return {promise,resolve};}
async function until(predicate){const deadline=Date.now()+3000;while(!predicate()){if(Date.now()>deadline)throw Error('synthetic wait timed out');await new Promise(done=>setTimeout(done,5));}}
function engineFor(buffer,options={}){return new SocialEngine({buffer,decide:async()=> 'RESPOND: Synthetic reply',send:async()=>({delivered:'database-confirmed'}),stickerPolicyFor:()=>({enabled:false,labelCache:false}),minIntervalMs:0,privateMinIntervalMs:0,batchMs:100000,...options});}
const requestFor=(row=message())=>({conversationKey:key,subjectId:rawMessageSource(key,row).subjectId,messageId:row.message_id,expectedGeneration:0});

test('ledger purges exact raw source and all derived queues, preserving neighboring sources',()=>{
  const {file,buffer}=fixture(),row=message(),source=rawMessageSource(key,row);
  buffer.append(row);buffer.append(message({message_id:'message-B'}));buffer.append(message({sender_key:otherSubject,sender_id:'9003'}));
  buffer.append(message({conversation_id:'9004'}));
  buffer.pendingRequests.set(key,{prompt:'Synthetic cached source detail'});
  buffer.pendingReplies.set(key,{result:{text:'Synthetic cached reply'}});
  buffer.mediaReplies.set('c'.repeat(64),{key});buffer.contextNotices.set(key,{text:'Synthetic cached notice'});
  recordSourceRevocation(file,{conversationKey:key,...source});buffer.syncRevocations();
  assert.equal(buffer.recent(key).length,2);assert.equal(buffer.recent('wechat:group:9004').length,1);
  for(const cache of [buffer.pendingRequests,buffer.pendingReplies,buffer.contextNotices])assert.equal(cache.has(key),false);
  assert.equal(buffer.mediaReplies.size,0);
  assert.equal(JSON.parse(fs.readFileSync(file,'utf8')).chats[key].length,2);
  const ledger=fs.readFileSync(file+'.revocations.json','utf8');assert.equal(ledger.includes(row.text),false);assert.equal(ledger.includes(row.message_id),false);
});

test('absent source tombstone survives restart, duplicate events, and getter-before-sync',()=>{
  const {file,buffer}=fixture(),row=message(),entry={conversationKey:key,...rawMessageSource(key,row)};
  recordSourceRevocation(file,entry);recordSourceRevocation(file,entry);
  assert.equal(buffer.isRevoked(key,rawMessageSource(key,row)),true);buffer.syncRevocations();
  assert.equal(buffer.append(row),null);
  const restored=new MessageBuffer(file);assert.equal(restored.append({...row,text:'Changed duplicate payload'}),null);
  assert.equal(JSON.parse(fs.readFileSync(file+'.revocations.json','utf8')).entries.length,1);
  assert.equal(restored.recent(key).length,0);
});

test('raw identity covers non-extractable quote/pat/image messages and private canonical scope',()=>{
  const {file,buffer}=fixture();const row=message({interaction:'pat',text:'[图片]',images:[{id:'d'.repeat(64)}]});
  buffer.append(row);recordSourceRevocation(file,{conversationKey:key,...rawMessageSource(key,row)});buffer.syncRevocations();assert.equal(buffer.recent(key).length,0);
  const privateKey='wechat:private:7001',privateRow=message({kind:'private',conversation_id:'7001',sender_id:'7001'}),subject=hash('private\0'+privateKey+'\0'+'7001');
  assert.deepEqual(rawMessageSource(privateKey,privateRow),{subjectId:subject,sourceId:hash(privateKey+'\0'+subject+'\0'+privateRow.message_id)});
  assert.equal(rawMessageSource(privateKey,{...privateRow,sender_id:'7002'}),null);
});

test('corrupt revocation ledger fails closed',()=>{
  const {file}=fixture();fs.writeFileSync(file+'.revocations.json',JSON.stringify({version:1,entries:[{conversationKey:key,subjectId:'bad',sourceId:'bad'}]}));
  assert.throws(()=>new MessageBuffer(file),/invalid source revocation/);
});

test('revoke during a model call discards late result and blocks duplicate ingress',async t=>{
  const {file,buffer}=fixture(),waiting=defer(),started=defer(),sends=[];
  const engine=engineFor(buffer,{decide:async()=>{started.resolve();return waiting.promise;},send:async(_,text)=>{sends.push(text);return {};},revokeSource:async()=>({ok:true,generation:1,sourceRevoked:true})});t.after(()=>engine.stop());
  engine.receive(message({direct_mention:true,segments:[{type:'at',data:{qq:'9999'}}]}));await started.promise;
  assert.equal(buffer.pendingRequests.has(key),true);await engine.revokeSource(requestFor());waiting.resolve('RESPOND: Synthetic revoked detail');
  await until(()=>!engine.running.has(key));assert.equal(sends.length,0);assert.equal(buffer.recent(key).length,0);assert.equal(buffer.pendingRequests.size,0);assert.equal(buffer.pendingReplies.size,0);
  engine.receive(message());assert.equal(buffer.recent(key).length,0);
  assert.equal(new MessageBuffer(file).recent(key).length,0);
});

test('stale management generation preserves raw source while canceling the old in-flight result',async t=>{
  const {buffer}=fixture(),waiting=defer(),started=defer(),sends=[];
  const engine=engineFor(buffer,{decide:async()=>{started.resolve();return waiting.promise;},send:async(_,text)=>sends.push(text),revokeSource:async()=>({ok:false,stale:true,generation:2})});t.after(()=>engine.stop());
  engine.receive(message({segments:[{type:'at',data:{qq:'9999'}}]}));await started.promise;
  assert.deepEqual(await engine.revokeSource(requestFor()),{ok:false,stale:true,generation:2});waiting.resolve('RESPOND: Stale result');
  await until(()=>!engine.running.has(key));assert.equal(buffer.recent(key).filter(row=>!row.outgoing).length,1);assert.equal(sends.length,0);assert.equal(buffer.isRevoked(key,rawMessageSource(key,message())),false);
});

test('external native ledger cancels a late model result and physically purges on next sync',async t=>{
  const {file,buffer}=fixture(),waiting=defer(),started=defer(),sends=[];
  const engine=engineFor(buffer,{decide:async()=>{started.resolve();return waiting.promise;},send:async(_,text)=>sends.push(text)});t.after(()=>engine.stop());
  engine.receive(message({segments:[{type:'at',data:{qq:'9999'}}]}));await started.promise;
  recordSourceRevocation(file,{conversationKey:key,...rawMessageSource(key,message())});waiting.resolve('RESPOND: Revoked output');
  await until(()=>!engine.running.has(key));buffer.syncRevocations();assert.equal(sends.length,0);assert.equal(JSON.parse(fs.readFileSync(file,'utf8')).chats[key].length,0);
});

test('source status blocks tombstoned late ingress and rejects unavailable status',async t=>{
  const {buffer}=fixture(),source=rawMessageSource(key,message());let ready=true;
  const engine=engineFor(buffer,{sourceStatus:async()=>ready?{ok:true,generation:1,revokedSourceIds:[source.sourceId]}:Promise.reject(Error('synthetic unavailable'))});t.after(()=>engine.stop());
  await engine.receive(message());assert.equal(buffer.recent(key).length,0);
  ready=false;await engine.receive(message({message_id:'message-new'}));assert.equal(buffer.recent(key).length,0);
});

test('late first text receipt cannot recreate outbox or send second part after revoke',async t=>{
  const {buffer}=fixture(),waiting=defer(),started=defer(),sends=[],row=buffer.append(message({direct_mention:true}));
  const result={decision:'RESPOND',text:'Synthetic first\\n\\nSynthetic second',textParts:['Synthetic first','Synthetic second']},deliveryId=hash('two-parts');
  const item={deliveryId,throughId:row.id,message:row,result,sourceRevision:buffer.sourceRevision(key),sending:true,parts:replyDeliveryParts(result,deliveryId)};
  buffer.rememberReply(key,item);
  const engine=engineFor(buffer,{batchMs:0,send:async(_,text)=>{sends.push(text);started.resolve();return waiting.promise;},revokeSource:async()=>({ok:true,generation:1})});t.after(()=>engine.stop());
  engine.replay(key);await Promise.race([started.promise,new Promise((_,reject)=>setTimeout(()=>reject(Error('first part not sent')),3000))]);
  await engine.revokeSource(requestFor());waiting.resolve({delivered:'database-confirmed'});await until(()=>!engine.running.has(key));
  assert.equal(sends.length,1);assert.equal(buffer.pendingReplies.size,0);assert.equal(buffer.recent(key).length,0);
});

test('media lane ignores late native completion after revocation',async t=>{
  const {file,buffer}=fixture(),waiting=defer(),started=defer(),row=message();buffer.append(row);
  const media=new MediaOutbox({buffer,send:async()=>{started.resolve();return waiting.promise;},policy:async()=>({enabled:true}),quota:()=>0,noteOutgoing:()=>{},retry:{mediaDeadlineMs:45000,mediaCallTimeoutMs:10000,maxBusyRetries:2,maxReceiptChecks:2,receiptDelayMs:5,busyDelayMs:5},log:()=>{}});t.after(()=>media.stop());
  media.enqueue(key,{message:row,sourceRevision:buffer.sourceRevision(key)},{deliveryId:'d'.repeat(64),stickerId:'e'.repeat(64),state:'queued'});await started.promise;
  recordSourceRevocation(file,{conversationKey:key,...rawMessageSource(key,row)});buffer.syncRevocations();waiting.resolve({delivered:'database-confirmed'});await until(()=>!media.running.has(key));
  assert.equal(buffer.mediaReplies.size,0);assert.equal(buffer.recent(key).length,0);
});

test('bearer client uses explicit management route, canonical subject, and no caller owner fields',async t=>{
  const originalFetch=globalThis.fetch,calls=[];t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async(url,options)=>{calls.push({url,options,body:JSON.parse(options.body)});return new Response(JSON.stringify({ok:true,generation:3,revokedSourceIds:[]}),{status:200});};
  const client=new DshPluginClient({token:'synthetic-test-token'});
  await client.revokeSource({...requestFor(),subjectId:subjectId.toUpperCase(),owner:true,accountScope:'forged'});
  assert.equal(calls[0].url,'http://127.0.0.1:11230/memory/revoke-source');assert.equal(calls[0].options.headers.authorization,'Bearer synthetic-test-token');
  assert.deepEqual(calls[0].body,requestFor());
  const observations=Array.from({length:41},(_,i)=>({subjectId,sourceId:hash('synthetic-'+i)}));await client.sourceStatus(key,observations);
  assert.deepEqual(calls.slice(1).map(call=>call.body.observations.length),[20,20,1]);
  assert.equal(calls.slice(1).every(call=>call.options.headers.authorization==='Bearer synthetic-test-token'),true);
});

test('source status rejects a revoked ID outside the requested batch',async t=>{
  const originalFetch=globalThis.fetch;t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async()=>new Response(JSON.stringify({ok:true,generation:1,revokedSourceIds:['f'.repeat(64)]}),{status:200});
  await assert.rejects(new DshPluginClient({token:'synthetic-test-token'}).sourceStatus(key,[rawMessageSource(key,message())]),/SOURCE_STATUS_UNAVAILABLE/);
});

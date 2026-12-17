import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {setTimeout as tick} from 'node:timers/promises';
import {Worker} from 'node:worker_threads';
import {spawn,spawnSync} from 'node:child_process';
import {pathToFileURL} from 'node:url';
import {ReceiptCorrelation, ReceiptCorrelationWorker, receiptScope, deliveryEvidence,completeReceiptChain} from '../platform/components/qq-bridge/src/core/receipt-correlation.js';
import {SocialEngine} from '../platform/components/qq-bridge/src/core/social-engine.js';
import {MessageBuffer} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {DshPluginClient} from '../platform/components/qq-bridge/src/dsh/plugin-client.js';
import {receiptWindowFromRef,hostReceiptProof} from '../platform/packages/dsh-social-bridge-plugin/receipt-correlation-contract.mjs';

const base=path.resolve(import.meta.dirname,'../runtime/test-data');
const shutdowns=new Map();
const H=n=>n.toString(16).padStart(64,'0');
const verified=n=>({accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id',message_id:String(n)}}});
const FIXTURE_KEY='wechat:private:123',scope=receiptScope(FIXTURE_KEY,{self_id:'101'});let currentRoot;
function temp(t){fs.mkdirSync(base,{recursive:true});const root=fs.mkdtempSync(path.join(base,'receipt-correlation-'));currentRoot=root;t.after(async()=>{await shutdowns.get(root)?.();assert.ok(path.resolve(root).startsWith(base+path.sep));fs.rmSync(root,{recursive:true,force:true});});return root;}
function batch(extra={}){
  const id=crypto.randomUUID(),input={batchId:H(3),windowStartedAt:Date.now(),...scope,rowIds:[id],throughId:id,parts:[{deliveryId:H(6),kind:'text'}],...extra};
  const keys=[FIXTURE_KEY,'wechat:private:456','wechat:group:room_123@chatroom'];
  const key=keys.find(key=>receiptScope(key,{self_id:'101'}).chatRef===input.chatRef)??FIXTURE_KEY;
  const self=['101','wxid_456'].find(self_id=>receiptScope(key,{self_id}).accountRef===input.accountRef)??'101';
  const [platform,kind,conversation_id]=key.split(':'),row={id:input.rowIds[0],platform,kind,conversation_id,self_id:self,sender_id:kind==='private'?conversation_id:'member',message_id:id,text:Array.isArray(extra.sources)&&!extra.sources.length?'':'fixture source',timestamp:input.windowStartedAt/1000,outgoing:false,processed:false};
  input.sources=Object.hasOwn(extra,'sources')?extra.sources:memoryObservations(key,[row]).map(({sourceId,subjectId})=>({sourceId,subjectId}));
  const file=path.join(currentRoot,'state','social-messages.json');fs.mkdirSync(path.dirname(file),{recursive:true});
  const data=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{version:1,chats:{}};data.chats[key]??=[];data.chats[key].push(row);fs.writeFileSync(file,JSON.stringify(data));
  return input;
}
function files(store){return fs.existsSync(store.file)?Object.keys(JSON.parse(fs.readFileSync(store.file,'utf8')).batches):[];}
function read(store,batchId=H(3)){return store.read({batchId,...scope});}
async function waitFor(predicate){const end=Date.now()+3500;while(!predicate()){if(Date.now()>end)assert.fail('synthetic engine did not settle');await tick(5);}}
async function oldWritePath({evidence=false,recovery=false}={}){
  const file=path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js'),url=pathToFileURL(file);
  let source=fs.readFileSync(file,'utf8').replace(/from '(\.[^']+)'/g,(_,name)=>`from '${new URL(name,url).href}'`).replace("const ROOT = path.resolve(import.meta.dirname, '../../../../..');",'const ROOT='+JSON.stringify(path.resolve(import.meta.dirname,'..'))+';');
  if(evidence){
    const candidate=/      const candidate=[^\n]+\n      const evidence=\{state:candidate\.state,receiptKind:candidate\.receiptKind,transportMessageLocalId:candidate\.transportMessageLocalId\};/;
    assert.match(source,candidate,'the mutation must replace exactly the current evidence projection');
    source=source.replace(candidate,"      const evidence=projectedEvidence??(delivery!==undefined?deliveryEvidence(delivery):{state:states.has(state)&&state!=='confirmed'?state:'unknown',receiptKind:null,transportMessageLocalId:null});").replace('    for(const [id,value]of Object.entries(ledger.batches))validateRecord(value,id);\n','');
  }
  if(recovery)source=source.replace('    this.#recoverPublishedLock();\n','');
  return (await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'))).ReceiptCorrelation;
}

test('default/explicit disable perform no file IO and reject read/replay without deleting retained files',t=>{
  const root=temp(t),store=new ReceiptCorrelation({root});
  assert.equal(store.enabled,false);assert.equal(store.recordBatch(batch()).status,'disabled');assert.equal(read(store).status,'disabled');assert.equal(fs.existsSync(store.directory),false);
  const enabled=new ReceiptCorrelation({enabled:true,root});assert.equal(enabled.recordBatch(batch()).recorded,true);const before=fs.readFileSync(enabled.file,'utf8');
  enabled.disable();assert.equal(enabled.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(99)}).status,'disabled');assert.equal(read(enabled).status,'disabled');
  assert.equal(fs.readFileSync(enabled.file,'utf8'),before);
  const invalidRoot=new ReceiptCorrelation({enabled:false,root:{credentials:'not a path'}});assert.equal(invalidRoot.recordBatch(batch()).status,'disabled');
});

test('only explicit ID/state allowlist reaches disk, never original objects or arbitrary receipt strings',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)}),input=batch({text:'BODY_SECRET',prompt:'PROMPT_SECRET',token:'CREDENTIAL_SECRET',sessionId:'arbitrary body',turnId:'made-up-turn'});
  input.sources[0].sourceText='SOURCE_SECRET';input.parts[0].text='REPLY_SECRET';input.parts[0].credentials='KEY_SECRET';
  input.toJSON=()=>{throw Error('raw input must not be serialized');};
  assert.equal(store.recordBatch(input).recorded,true);
  const delivery={accepted:true,response:{data:{message_id:'Bearer CREDENTIAL_SECRET',receipt:'wechat-server-id',text:'BODY_SECRET'}},delivered:'database-confirmed',toJSON(){throw Error('raw delivery must not be serialized');}};
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery}).record.parts[0].state,'accepted');
  const raw=fs.readFileSync(store.file,'utf8');
  for(const secret of ['BODY_SECRET','PROMPT_SECRET','CREDENTIAL_SECRET','SOURCE_SECRET','REPLY_SECRET','KEY_SECRET','arbitrary body','made-up-turn'])assert.equal(raw.includes(secret),false,secret);
  const record=JSON.parse(raw).batches[H(3)];assert.equal(record.sessionId,null);assert.equal(record.turnId,null);assert.equal(record.linkStatus,'unknown');
  assert.equal(Object.hasOwn(record,'text'),false);assert.equal(Object.hasOwn(record.parts[0],'response'),false);
});

test('accepted, missing results, and unchecked confirmed booleans do not become verified receipts',()=>{
  for(const input of [undefined,null,{}, {confirmed:true}, {delivered:'confirmed'}, {accepted:true}])assert.notEqual(deliveryEvidence(input).state,'confirmed');
  assert.equal(deliveryEvidence(verified(77)).state,'confirmed');
  assert.equal(deliveryEvidence({data:{receipt:'wechat-server-id',message_id:'78',media_type:'wechat-sticker'}}).state,'confirmed');
});

test('split parts and repeated receipts remain one association; conflicts invalidate every affected part',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)}),input=batch({parts:[{deliveryId:H(6),kind:'text'},{deliveryId:H(7),kind:'sticker'}]});
  assert.equal(store.recordBatch(input).recorded,true);assert.equal(store.recordBatch(input).status,'duplicate');
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(71)}).record.deliveryState,'partial');
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(71)}).record.parts.length,2);
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(7),delivery:verified(72)}).record.deliveryState,'confirmed');
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(7),delivery:verified(71)}).code,'receipt_conflict');
  assert.equal(read(store).record.deliveryState,'unknown');assert.ok(read(store).record.parts.every(part=>part.state==='unknown'));
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(73)}).status,'unknown');
  assert.equal(store.recordBatch({...input,sources:[{subjectId:H(4),sourceId:H(8)}]}).code,'association_conflict');
  assert.equal(read(store).record.conflict,true);
});

test('one delivery ID or local receipt cannot silently authorize two different batch associations',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)}),first=batch();store.recordBatch(first);
  store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(71)});
  const second=batch({batchId:H(9),parts:[{deliveryId:H(8),kind:'text'}]});store.recordBatch(second);
  assert.equal(store.recordPart({batchId:H(9),...scope,deliveryId:H(8),delivery:verified(71)}).code,'receipt_conflict');
  assert.equal(read(store).record.deliveryState,'unknown');assert.equal(read(store,H(9)).record.deliveryState,'unknown');
  const duplicate=batch({batchId:H(10)});assert.equal(store.recordBatch(duplicate).code,'association_conflict');
  assert.equal(read(store,H(10)).record.deliveryState,'unknown');
  assert.equal(store.findByDelivery({...scope,deliveryId:H(6)}).status,'unknown');
});

test('scope, absent associations, invalid IDs and no-reply remain unknown without fabricated silent/turn',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)});
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(22)}).status,'unknown');
  const input=batch({parts:[],sources:[]});assert.equal(store.recordBatch(input).record.deliveryState,'unknown');
  assert.equal(read(store).record.decision,'unknown');assert.equal(read(store).record.turnId,null);
  assert.equal(store.read({batchId:H(3),...scope,chatRef:H(9)}).status,'unknown');
  assert.equal(store.recordBatch({...input,batchId:'../../escape'}).recorded,false);
  assert.equal(store.recordBatch({...input,batchId:H(10),rowIds:['body in id field'],throughId:null}).recorded,false);
  assert.equal(store.recordBatch({...input,batchId:H(11),rowIds:[],throughId:null}).recorded,false);
  assert.equal(store.recordBatch({...input,batchId:H(12),throughId:'not-a-boundary'}).recorded,false);
  assert.equal(files(store).length,1);
});

test('30-day retention is fixed at creation, retries do not extend it; disabled access does not prune',t=>{
  let now=1_000_000;const root=temp(t),store=new ReceiptCorrelation({enabled:true,root,now:()=>now}),input=batch({windowStartedAt:now});store.recordBatch(input);
  const expires=read(store).record.expiresAt;now+=20*86400000;store.recordBatch(input);store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(80)});assert.equal(read(store).record.expiresAt,expires);
  store.disable();now=expires+1;assert.equal(read(store).status,'disabled');assert.equal(files(store).length,1);
  const restarted=new ReceiptCorrelation({enabled:true,root,now:()=>now});assert.equal(read(restarted).status,'unknown');assert.equal(files(restarted).length,0);
});

test('corrupt records and write failures are not overwritten or reported as recorded',t=>{
  const root=temp(t),store=new ReceiptCorrelation({enabled:true,root});fs.mkdirSync(store.directory,{recursive:true});const file=store.file;fs.writeFileSync(file,'CORRUPT_BODY');
  assert.equal(store.recordBatch(batch()).recorded,false);assert.equal(read(store).recorded,false);assert.equal(fs.readFileSync(file,'utf8'),'CORRUPT_BODY');
  assert.equal(JSON.stringify(store.status).includes('CORRUPT_BODY'),false);
});

async function runEngine(t,{enabled=false,output='RESPOND: first reply\n\nsecond reply',results=[verified(101),verified(102)],blockStorage=false,sticker=false,decisionError=null,stickerResult={data:{receipt:'wechat-server-id',message_id:'103',media_type:'wechat-sticker'}}}={}){
  const root=temp(t),buffer=new MessageBuffer(path.join(root,'state','social-messages.json')),sent=[],prompts=[],metadatas=[],logs=[];
  if(blockStorage){fs.mkdirSync(path.join(root,'state'),{recursive:true});fs.writeFileSync(path.join(root,'state','receipt-correlation'),'BLOCK');}
  const engine=new SocialEngine({buffer,log:line=>logs.push(line),receiptCorrelation:{enabled,root},privateMinIntervalMs:0,minIntervalMs:0,batchMs:1,maxPerMinute:10,maxPerTenMinutes:20,deliveryRetry:{busyDelayMs:1,busyTimeoutMs:1000,maxBusyRetries:2},
    stickerPolicyFor:()=>({enabled:sticker,labelCache:true}),stickerChoicesFor:async()=>sticker?[{id:H(88),description:'test',tags:[]}]:[],
    decide:async(key,prompt,metadata)=>{prompts.push(prompt);metadatas.push(metadata);if(decisionError)throw decisionError;metadata.onReceiptCorrelation?.({batchId:metadata.batchId,sessionId:'01234567-89ab-cdef-0123-456789abcdef'});return output;},
    send:async(message,text,options)=>{sent.push({text,deliveryId:options.deliveryId});const result=results[sent.length-1];if(result instanceof Error)throw result;return result;},
    sendSticker:async(message,id,options)=>{sent.push({stickerId:id,deliveryId:options.deliveryId});return stickerResult;}});
  shutdowns.set(root,async()=>{engine.stop();await engine.receiptCorrelation.disable();});
  const message={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'message-1',sender_name:'BODY_NAME',text:'USER_BODY_SECRET',timestamp:Date.now()/1000};
  engine.receive(message);
  await waitFor(()=>!engine.running.size&&!engine.timers.size&&!engine.media.running.size&&!engine.media.timers.size&&!buffer.mediaReplies.size&&!buffer.unread('wechat:private:123',300).length);
  await engine.receiptCorrelation.flush();
  return {root,buffer,engine,sent,prompts,metadatas,message,logs};
}

test('actual SocialEngine defaults off and opt-in preserves sends/prompt; pending cleanup retains scoped replay',async t=>{
  const off=await runEngine(t),on=await runEngine(t,{enabled:true});
  assert.deepEqual(on.sent.map(item=>item.text),off.sent.map(item=>item.text));assert.deepEqual(on.prompts,off.prompts);
  assert.equal(fs.existsSync(off.engine.receiptCorrelation.directory),false);assert.equal(off.metadatas[0].onReceiptCorrelation,undefined);
  assert.equal(on.buffer.pendingReplies.size,0);assert.equal(on.buffer.pendingRequests.size,0);
  const restarted=new ReceiptCorrelation({enabled:true,root:on.root}),lookup={...receiptScope('wechat:private:123',on.message),deliveryId:on.sent[1].deliveryId};
  const saved=restarted.findByDelivery(lookup);assert.equal(saved.recorded,true);assert.equal(saved.record.parts.length,2);assert.equal(saved.record.deliveryState,'confirmed');
  assert.equal(saved.record.sources.length,1);assert.equal(saved.record.rowIds.length,1);assert.equal(saved.record.sessionId,'01234567-89ab-cdef-0123-456789abcdef');assert.equal(saved.record.turnId,null);assert.equal(saved.record.linkStatus,'unknown');
  const before=on.sent.length;restarted.findByDelivery(lookup);assert.equal(on.sent.length,before);
  const raw=fs.readFileSync(restarted.file,'utf8');assert.equal(raw.includes('USER_BODY_SECRET'),false);assert.equal(raw.includes('BODY_NAME'),false);assert.equal(raw.includes('first reply'),false);
});

test('recording failure leaves actual SocialEngine send behavior intact and never advertises persistence',async t=>{
  const normal=await runEngine(t),broken=await runEngine(t,{enabled:true,blockStorage:true});
  assert.deepEqual(broken.sent.map(item=>item.text),normal.sent.map(item=>item.text));assert.equal(broken.buffer.pendingReplies.size,0);
  assert.equal(broken.engine.receiptCorrelation.status.recorded,false);assert.equal(broken.engine.receiptCorrelation.status.status,'error');
  assert.equal(broken.engine.receiptState('wechat:private:123')?.deliveryState,'unknown');
  assert.equal(fs.readFileSync(path.join(broken.root,'state','receipt-correlation'),'utf8'),'BLOCK');
  assert.equal(broken.logs.join('\n').includes('USER_BODY_SECRET'),false);assert.equal(broken.logs.join('\n').includes(broken.root),false);
});

test('actual engine accepted-only, explicit rejection and timeout do not forge receipts or retry behavior',async t=>{
  const accepted=await runEngine(t,{enabled:true,output:'RESPOND: one',results:[{accepted:true}]});
  const lookup=ctx=>({batchId:ctx.metadatas[0].batchId,...receiptScope('wechat:private:123',ctx.message)});
  assert.equal((await accepted.engine.receiptCorrelation.read(lookup(accepted))).record.parts[0].state,'accepted');
  assert.equal((await accepted.engine.receiptCorrelation.read(lookup(accepted))).record.deliveryState,'unknown');
  for(const [code,state] of [['NATIVE_SEND_REJECTED','failed'],['TEXT_DELIVERY_TIMEOUT','unconfirmed']]){
    const ctx=await runEngine(t,{enabled:true,results:[Object.assign(Error('synthetic'),{code})]});
    assert.equal(ctx.sent.length,1);const record=(await ctx.engine.receiptCorrelation.read(lookup(ctx))).record;
    assert.equal(record.parts[0].state,state);assert.equal(record.parts[1].state,'cancelled');assert.notEqual(record.deliveryState,'confirmed');
  }
});

test('actual MediaOutbox records its own sticker receipt after text pending is cleared',async t=>{
  const ctx=await runEngine(t,{enabled:true,sticker:true,output:'RESPOND: caption\n[STICKER:S1]',results:[verified(101)]});
  assert.equal(ctx.sent.length,2);assert.equal(ctx.buffer.pendingReplies.size,0);
  const result=await ctx.engine.receiptCorrelation.findByDelivery({deliveryId:ctx.sent[1].deliveryId,...receiptScope('wechat:private:123',ctx.message)});
  assert.equal(result.record.parts[1].kind,'sticker');assert.equal(result.record.parts[1].state,'confirmed');assert.equal(result.record.deliveryState,'confirmed');assert.equal(result.captureState,'current');
});

test('actual engine no-output decision is recorded unknown, never inferred as silent completion',async t=>{
  const ctx=await runEngine(t,{enabled:true,output:'SILENT'});assert.equal(ctx.sent.length,0);
  const result=await ctx.engine.receiptCorrelation.read({batchId:ctx.metadatas[0].batchId,...receiptScope('wechat:private:123',ctx.message)});
  assert.equal(result.record.decision,'unknown');assert.equal(result.record.deliveryState,'unknown');
});

test('internal DSH session observer preserves string response and exact wire body, observer failure is isolated',async t=>{
  const old=globalThis.fetch,calls=[];t.after(()=>{globalThis.fetch=old;});
  globalThis.fetch=async(url,options)=>{calls.push(JSON.parse(options.body));return new Response(JSON.stringify({text:'RESPOND: unchanged',sessionId:'01234567-89ab-cdef-0123-456789abcdef',turnId:'not-exposed',credentials:'SECRET'}),{status:200});};
  const client=new DshPluginClient({token:'synthetic-test-token'}),events=[];
  assert.equal(await client.followup('wechat:private:123','question',{batchId:H(42)}),'RESPOND: unchanged');
  assert.equal(await client.followup('wechat:private:123','question',{batchId:H(42),onReceiptCorrelation:event=>events.push(event)}),'RESPOND: unchanged');
  assert.deepEqual(calls[0],calls[1]);assert.deepEqual(events,[{batchId:H(42),sessionId:'01234567-89ab-cdef-0123-456789abcdef'}]);
  assert.equal(await client.followup('wechat:private:123','question',{batchId:H(42),onReceiptCorrelation:()=>{throw Error('synthetic');}}),'RESPOND: unchanged');
});

test('boot opt-in is explicit and default recorder path is the isolated project, not text delivery storage',()=>{
  const boot=fs.readFileSync(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/social-bridge.js'),'utf8');
  assert.match(boot,/receiptCorrelation:\{enabled:config\.receipt_correlation\?\.enabled===true\}/);
  assert.doesNotMatch(boot,/JSON\.stringify\(view\)/,'long-lived generic logs must not duplicate complete association IDs');
  const store=new ReceiptCorrelation();assert.equal(store.enabled,false);assert.equal(store.directory,path.resolve(import.meta.dirname,'../state/receipt-correlation'));
});


test('restart reads a published commit but unfinished/failed writes remain unknown without auto repair',t=>{
  const root=temp(t),store=new ReceiptCorrelation({enabled:true,root}),input=batch();store.recordBatch(input);
  const ledger=JSON.parse(fs.readFileSync(store.file,'utf8')),lock=store.file+'.lock';
  fs.writeFileSync(lock,JSON.stringify({version:1,commitId:ledger.commitId,state:'writing'}));
  const committed=new ReceiptCorrelation({enabled:true,root});assert.equal(read(committed).recorded,true);
  assert.equal(committed.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(91)}).code,'write_locked');
  assert.equal(fs.existsSync(lock),true);fs.unlinkSync(lock);
  const oldRename=fs.renameSync,original=fs.readFileSync(store.file,'utf8');
  try{fs.renameSync=()=>{throw Object.assign(Error('SECRET_PATH_OR_BODY'),{code:'EIO'});};
    assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(92)}).recorded,false);
  }finally{fs.renameSync=oldRename;}
  assert.equal(fs.readFileSync(store.file,'utf8'),original);assert.equal(fs.existsSync(lock),true);
  const interrupted=new ReceiptCorrelation({enabled:true,root});assert.equal(read(interrupted).code,'recovery_required');
  assert.equal(JSON.stringify(interrupted.status).includes('SECRET_PATH_OR_BODY'),false);
  interrupted.disable();assert.equal(read(interrupted).status,'disabled');assert.equal(fs.existsSync(lock),true);
});

test('non-numeric transport IDs are hashed, never written as names; parent symlinks cannot redirect capture',t=>{
  const root=temp(t),value=receiptScope('wechat:group:room_123@chatroom',{self_id:'wxid_456'});
  assert.match(value.accountRef,/^[a-f0-9]{64}$/);assert.match(value.chatRef,/^[a-f0-9]{64}$/);
  const store=new ReceiptCorrelation({enabled:true,root});assert.equal(store.recordBatch(batch(value)).recorded,true);
  const raw=fs.readFileSync(store.file,'utf8');assert.equal(raw.includes('room_123@chatroom'),false);assert.equal(raw.includes('wxid_456'),false);
  const linkedRoot=temp(t),target=temp(t);fs.symlinkSync(target,path.join(linkedRoot,'state'),process.platform==='win32'?'junction':'dir');
  const redirected=new ReceiptCorrelation({enabled:true,root:linkedRoot});assert.equal(redirected.recordBatch(batch()).recorded,false);
  assert.equal(fs.existsSync(path.join(target,'receipt-correlation')),false);
});


test('input association survives admitted host failure without claiming a reply or silent result',async t=>{
  const ctx=await runEngine(t,{enabled:true,decisionError:Object.assign(Error('synthetic host failure'),{admitted:true})});
  assert.equal(ctx.sent.length,0);const record=(await ctx.engine.receiptCorrelation.read({batchId:ctx.metadatas[0].batchId,...receiptScope('wechat:private:123',ctx.message)})).record;
  assert.equal(record.parts.length,0);assert.equal(record.decision,'unknown');assert.equal(record.sessionId,null);assert.equal(record.turnId,null);
});

test('busy retry keeps original delivery identity and sends identically with recording disabled/enabled',async t=>{
  const execute=enabled=>runEngine(t,{enabled,results:[Object.assign(Error('synthetic busy'),{code:'SENDER_BUSY'}),verified(101),verified(102)]});
  const off=await execute(false),on=await execute(true);
  assert.deepEqual(on.sent.map(item=>item.text),off.sent.map(item=>item.text));assert.equal(on.sent.length,3);
  assert.equal(on.sent[0].deliveryId,on.sent[1].deliveryId);
  const record=(await on.engine.receiptCorrelation.findByDelivery({deliveryId:on.sent[0].deliveryId,...receiptScope('wechat:private:123',on.message)})).record;
  assert.equal(record.parts.length,2);assert.equal(record.deliveryState,'confirmed');
});

test('accepted-only async sticker never confirms the batch and explicit disable stops background capture',async t=>{
  const ctx=await runEngine(t,{enabled:true,sticker:true,output:'RESPOND: caption\n[STICKER:S1]',results:[verified(101)],stickerResult:{accepted:true}});
  const lookup={deliveryId:ctx.sent[1].deliveryId,...receiptScope('wechat:private:123',ctx.message)};
  const record=(await ctx.engine.receiptCorrelation.findByDelivery(lookup)).record;assert.notEqual(record.parts[1].state,'confirmed');assert.equal(record.deliveryState,'partial');
  const before=fs.readFileSync(ctx.engine.receiptCorrelation.file,'utf8');await ctx.engine.receiptCorrelation.disable();
  ctx.engine.media.capture({key:'wechat:private:123',message:ctx.message,receiptCorrelationBatchId:record.batchId,part:{deliveryId:ctx.sent[1].deliveryId}},{delivery:verified(333)});
  assert.equal(fs.readFileSync(ctx.engine.receiptCorrelation.file,'utf8'),before);assert.equal((await ctx.engine.receiptCorrelation.findByDelivery(lookup)).status,'disabled');
});

test('runtime worker receives only projected IDs and status; missing acknowledgement is never recorded:true',async t=>{
  const root=temp(t),store=new ReceiptCorrelationWorker({enabled:true,root});shutdowns.set(root,()=>store.disable());
  const input=batch({prompt:'WORKER_PROMPT_SECRET',credentials:'WORKER_TOKEN_SECRET'});input.parts[0].text='WORKER_REPLY_SECRET';input.toJSON=()=>{throw Error('not cloneable');};
  const pending=store.recordBatch(input);assert.equal(store.status.recorded,false);assert.equal(store.status.status,'pending');assert.equal((await pending).recorded,true);
  const delivery=verified(501);delivery.prompt='WORKER_PROMPT_SECRET';delivery.toJSON=()=>{throw Error('not cloneable');};
  assert.equal((await store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery})).record.deliveryState,'confirmed');
  const raw=fs.readFileSync(store.file,'utf8');for(const secret of ['WORKER_PROMPT_SECRET','WORKER_TOKEN_SECRET','WORKER_REPLY_SECRET'])assert.equal(raw.includes(secret),false);
  await store.disable();assert.equal((await store.read({batchId:H(3),...scope})).status,'disabled');
});

test('bounded worker queue reports a capture gap and persists unknown instead of hiding a lost event',async t=>{
  const root=temp(t),store=new ReceiptCorrelationWorker({enabled:true,root});shutdowns.set(root,()=>store.disable());
  await store.recordBatch(batch());await store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(502)});
  const results=await Promise.all(Array.from({length:90},()=>store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'sending'})));
  assert.ok(results.some(result=>result.code==='capture_queue_full'));assert.equal(store.status.recorded,false);
  await store.flush();assert.equal((await store.read({batchId:H(3),...scope})).code,'capture_incomplete');
  await store.disable();const restarted=new ReceiptCorrelation({enabled:true,root});
  assert.equal(read(restarted).record.deliveryState,'unknown');assert.equal(read(restarted).record.conflict,true);
});

test('worker crash resolves unacknowledged captures as unrecorded; explicit disable terminates queued work',async t=>{
  let worker;
  const root=temp(t),store=new ReceiptCorrelationWorker({enabled:true,root,workerFactory:()=>worker=new Worker('setInterval(()=>{},1000)',{eval:true})});
  shutdowns.set(root,()=>store.disable());const pending=store.recordBatch(batch());assert.equal(store.status.recorded,false);
  await worker.terminate();const result=await pending;assert.equal(result.recorded,false);assert.equal(result.code,'worker_unavailable');assert.equal(fs.existsSync(store.file),false);
  const other=temp(t),disabled=new ReceiptCorrelationWorker({enabled:true,root:other,workerFactory:()=>new Worker('setInterval(()=>{},1000)',{eval:true})});
  shutdowns.set(other,()=>disabled.disable());const queued=disabled.recordBatch(batch());await disabled.disable();
  assert.equal((await queued).status,'disabled');assert.equal(fs.existsSync(disabled.file),false);await tick(20);assert.equal(fs.existsSync(disabled.file),false);
});

test('pending cleanup before worker acknowledgement does not advertise a persisted association',async t=>{
  const root=temp(t),buffer=new MessageBuffer(path.join(root,'state','social-messages.json'));
  const engine=new SocialEngine({buffer,receiptCorrelation:{enabled:true,root,workerFactory:()=>new Worker('setInterval(()=>{},1000)',{eval:true})},
    decide:async()=> 'RESPOND: sent',send:async()=>verified(700),stickerPolicyFor:()=>({enabled:false}),privateMinIntervalMs:0,maxPerMinute:10,maxPerTenMinutes:20});
  shutdowns.set(root,async()=>{engine.stop();await engine.receiptCorrelation.disable();});
  engine.receive({platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'input-7',text:'synthetic source',timestamp:Date.now()/1000});
  await waitFor(()=>!engine.running.size&&!buffer.unread('wechat:private:123',300).length);
  assert.equal(buffer.pendingReplies.size,0);assert.equal(engine.receiptCorrelation.status.recorded,false);assert.equal(engine.receiptCorrelation.status.status,'pending');assert.equal(fs.existsSync(engine.receiptCorrelation.file),false);
  await engine.receiptCorrelation.disable();assert.equal(fs.existsSync(engine.receiptCorrelation.file),false);
});

test('forced process exit reports pending, never crash-zero-loss or a forged confirmation',t=>{
  const root=temp(t),module=pathToFileURL(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js')).href;
  const script=`import {ReceiptCorrelationWorker} from ${JSON.stringify(module)}; const store=new ReceiptCorrelationWorker({enabled:true,root:${JSON.stringify(root)}});store.recordBatch(${JSON.stringify(batch())});process.stdout.write(JSON.stringify(store.status));process.exit(0);`;
  const child=spawnSync(process.execPath,['--input-type=module','-e',script],{cwd:root,encoding:'utf8',timeout:5000});
  assert.equal(child.status,0,child.stderr);assert.deepEqual(JSON.parse(child.stdout),{recorded:false,status:'pending',code:null});
  const recovered=new ReceiptCorrelation({enabled:true,root}),result=read(recovered);assert.notEqual(result.record?.deliveryState,'confirmed');recovered.disable();
});

test('retention cleanup CAS cannot overwrite a newly committed batch',t=>{
  let now=1_000_000;const root=temp(t),first=new ReceiptCorrelation({enabled:true,root,now:()=>now}),second=new ReceiptCorrelation({enabled:true,root,now:()=>now});
  first.recordBatch(batch({windowStartedAt:now}));now+=30*86400000+1;const oldOpen=fs.openSync;let intercept=true;
  try{fs.openSync=(file,...args)=>{if(intercept&&String(file)===first.file+'.lock'){intercept=false;assert.equal(second.recordBatch(batch({windowStartedAt:now,batchId:H(55),parts:[{deliveryId:H(56),kind:'text'}]})).recorded,true);}return oldOpen(file,...args);};
    assert.equal(first.pruneExpired().code,'write_locked');
  }finally{fs.openSync=oldOpen;}
  assert.equal(read(second,H(55)).recorded,true);assert.equal(read(second).status,'unknown');
  first.disable();second.disable();
});

test('restart never upgrades an old confirmed snapshot when an in-memory loss flag could have disappeared',async t=>{
  const root=temp(t),disk=new ReceiptCorrelation({enabled:true,root});disk.recordBatch(batch());disk.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(901)});disk.disable();
  const restarted=new ReceiptCorrelationWorker({enabled:true,root});shutdowns.set(root,()=>restarted.disable());
  const old=await restarted.read({batchId:H(3),...scope});assert.equal(old.recorded,true);assert.equal(old.lastCommittedDeliveryState,'confirmed');
  assert.equal(old.captureState,'unknown');assert.equal(old.record.deliveryState,'unknown');assert.equal(old.record.parts[0].state,'unknown');assert.equal(old.authority,'historical_snapshot_only');
  await restarted.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(901)});
  const fresh=await restarted.read({batchId:H(3),...scope});assert.equal(fresh.captureState,'current');assert.equal(fresh.record.deliveryState,'confirmed');
  assert.equal(fresh.record.turnId,null);assert.equal(fresh.record.linkStatus,'unknown');
});

test('direct ledger evidence entry projects its own allowlist, independent of the worker',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)});store.recordBatch(batch());
  const evidence={state:'confirmed',receiptKind:'wechat-server-id',transportMessageLocalId:'901',text:'DIRECT_BODY_SECRET',prompt:'DIRECT_PROMPT_SECRET',credentials:'DIRECT_TOKEN_SECRET',toJSON(){throw Error('raw evidence serialization');}};
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),evidence}).recorded,true);
  const raw=fs.readFileSync(store.file,'utf8');for(const secret of ['DIRECT_BODY_SECRET','DIRECT_PROMPT_SECRET','DIRECT_TOKEN_SECRET'])assert.equal(raw.includes(secret),false);
  assert.deepEqual(Object.keys(read(store).record.parts[0]).sort(),['deliveryId','index','kind','receiptKind','state','transportMessageLocalId']);store.disable();
});

test('cross-chat reuse of an undocumented account local-ID namespace remains ambiguous',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)});store.recordBatch(batch());store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(902)});
  const otherScope=receiptScope('wechat:private:456',{self_id:'101'});store.recordBatch(batch({...otherScope,batchId:H(23),parts:[{deliveryId:H(24),kind:'text'}]}));
  assert.equal(store.recordPart({batchId:H(23),...otherScope,deliveryId:H(24),delivery:verified(902)}).code,'receipt_conflict');
  assert.equal(read(store).record.deliveryState,'unknown');assert.equal(store.read({batchId:H(23),...otherScope}).record.deliveryState,'unknown');store.disable();
});

test('deleted expired batch cannot gain a new trusted retention period by replaying its old window',t=>{
  let now=1_000_000;const store=new ReceiptCorrelation({enabled:true,root:temp(t),now:()=>now}),old=batch({windowStartedAt:now});store.recordBatch(old);now+=30*86400000+1;
  store.pruneExpired();assert.equal(read(store).status,'unknown');assert.equal(store.recordBatch(old).code,'expired_window');assert.equal(files(store).length,0);
  const fresh=batch({batchId:H(51),windowStartedAt:now,parts:[{deliveryId:H(52),kind:'text'}]});assert.equal(store.recordBatch(fresh).recorded,true);store.disable();
});

test('published-commit crash lock is reclaimed only after its writer process is proven dead',async t=>{
  const root=temp(t),module=pathToFileURL(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js')).href;
  const script=`import fs from 'node:fs';import {ReceiptCorrelation} from ${JSON.stringify(module)};const store=new ReceiptCorrelation({enabled:true,root:${JSON.stringify(root)}});const unlink=fs.unlinkSync;fs.unlinkSync=(file,...args)=>{if(file===store.file+'.lock')process.exit(0);return unlink(file,...args);};store.recordBatch(${JSON.stringify(batch())});process.exit(9);`;
  const child=spawnSync(process.execPath,['--input-type=module','-e',script],{cwd:root,encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  const Old=await oldWritePath({recovery:true}),old=new Old({enabled:true,root});assert.equal(old.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(903)}).code,'write_locked');old.disable();
  const store=new ReceiptCorrelation({enabled:true,root});assert.equal(fs.existsSync(store.file+'.lock'),true);assert.equal(read(store).recorded,true);
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(903)}).recorded,true);assert.equal(fs.existsSync(store.file+'.lock'),false);
  const ledger=JSON.parse(fs.readFileSync(store.file,'utf8'));fs.writeFileSync(store.file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId:ledger.commitId,state:'writing'}));
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'}).code,'write_locked');assert.equal(fs.existsSync(store.file+'.lock'),true);store.disable();
});

test('controlled old evidence assignment reproduces the leak; current bottom-level projection blocks it',async t=>{
  const root=temp(t),Old=await oldWritePath({evidence:true}),old=new Old({enabled:true,root});old.recordBatch(batch());
  const evidence={state:'unknown',receiptKind:null,transportMessageLocalId:null,text:'SYNTHETIC_OLD_ASSIGNMENT_SENTINEL'};
  assert.equal(old.recordPart({batchId:H(3),...scope,deliveryId:H(6),evidence}).recorded,true);assert.equal(fs.readFileSync(old.file,'utf8').includes(evidence.text),true);old.disable();
  const fixed=new ReceiptCorrelation({enabled:true,root:temp(t)});fixed.recordBatch(batch());assert.equal(fixed.recordPart({batchId:H(3),...scope,deliveryId:H(6),evidence}).recorded,true);assert.equal(fs.readFileSync(fixed.file,'utf8').includes(evidence.text),false);fixed.disable();
});

test('legacy ID-only records upgrade as unknown without changing their original expiry',t=>{
  let now=1_000_000;const store=new ReceiptCorrelation({enabled:true,root:temp(t),now:()=>now});store.recordBatch(batch({windowStartedAt:now}));store.disable();
  const ledger=JSON.parse(fs.readFileSync(store.file,'utf8')),legacy=ledger.batches[H(3)],expiry=legacy.expiresAt;legacy.version=1;delete legacy.windowId;delete legacy.windowStartedAt;delete legacy.hostProof;fs.writeFileSync(store.file,JSON.stringify(ledger));
  now+=100;const reopened=new ReceiptCorrelation({enabled:true,root:path.resolve(store.directory,'../..'),now:()=>now}),result=read(reopened);assert.equal(result.record.version,2);assert.equal(result.record.linkStatus,'unknown');assert.equal(result.record.turnId,null);assert.equal(result.record.expiresAt,expiry);assert.equal(result.record.hostProof,null);reopened.disable();
});

test('integrity: cancelled and failed native turns never complete even with acknowledged late delivery receipts',async t=>{
  for(const status of ['cancelled','failed']){
    const root=temp(t),store=new ReceiptCorrelationWorker({enabled:true,root});shutdowns.set(root,()=>store.disable());const input=batch();
    const window=receiptWindowFromRef(input.chatRef,input),proof=hostReceiptProof({window,sessionId:'social-real',turnId:'actual-'+status,batchId:input.batchId,status,admitted:true,final:false});
    assert.equal((await store.recordBatch({...input,receiptWindow:window,requestBatchId:input.batchId,hostProof:proof})).recorded,true);
    assert.equal((await store.recordPart({batchId:input.batchId,...scope,deliveryId:H(6),delivery:verified(980)})).recorded,true);
    const result=await store.read({batchId:input.batchId,...scope});assert.notEqual(result.receiptChainState,'complete');assert.notEqual(result.receiptChainState,'historical_complete');
  }
});

test('integrity: explicitly unconfirmed sticker evidence cannot become confirmed from positive sibling fields',()=>{
  const delivery={accepted:true,delivered:'unconfirmed',data:{receipt:'wechat-server-id',message_id:'981',media_type:'wechat-sticker'}};
  const result=deliveryEvidence(delivery);assert.notEqual(result.state,'confirmed');assert.equal(result.receiptKind,null);assert.equal(result.transportMessageLocalId,null);
});

test('integrity: terminal-state Cartesian matrix covers all decision/part/link/conflict combinations',t=>{
  const patterns=[[],['confirmed'],['confirmed','confirmed'],['confirmed','accepted'],['confirmed','unconfirmed'],['confirmed','unknown'],['confirmed','failed'],['confirmed','cancelled']];let count=0;
  for(const status of ['completed','failed','cancelled','unknown','pending','running',null])for(const finalStatus of ['verified','unknown',null])for(const decision of ['reply','silent','unknown',null])for(const pattern of patterns)for(const linkStatus of ['known','unknown'])for(const conflict of [false,true])for(const version of [1,2]){
    const all=pattern.length>0&&pattern.every(state=>state==='confirmed'),deliveryState=!pattern.length?(decision==='silent'?'not_required':'unknown'):all?'confirmed':pattern.includes('confirmed')?'partial':'unknown';
    const record={conflict,linkStatus,hostProof:status===null?null:{version,status,finalStatus,decision},decision:decision==='silent'?'silent':pattern.length?'reply':'unknown',parts:pattern.map(state=>({state})),deliveryState};
    const expected=!conflict&&linkStatus==='known'&&version===2&&status==='completed'&&finalStatus==='verified'&&(decision==='reply'&&all||decision==='silent'&&!pattern.length);
    assert.equal(completeReceiptChain(record),expected,JSON.stringify({status,finalStatus,decision,pattern,linkStatus,conflict,version}));count++;
  }
  assert.equal(count,5376);t.diagnostic('terminal-state combinations checked: '+count);
});

test('integrity: worker late receipts complete only a successful verified host turn and every required part',async t=>{
  for(const status of ['completed','failed','cancelled']){
    const root=temp(t),store=new ReceiptCorrelationWorker({enabled:true,root});shutdowns.set(root,()=>store.disable());
    const input=batch({parts:[{deliveryId:H(6),kind:'text'},{deliveryId:H(7),kind:'sticker'}]}),window=receiptWindowFromRef(input.chatRef,input);
    const proof=hostReceiptProof({window,sessionId:'social-real',turnId:'late-'+status,batchId:input.batchId,status,admitted:true,final:status==='completed',decision:'reply'});
    await store.recordBatch({...input,requestBatchId:input.batchId,hostProof:proof});await store.recordPart({batchId:input.batchId,...scope,deliveryId:H(6),delivery:verified(990)});
    assert.equal((await store.read({batchId:input.batchId,...scope})).receiptChainState,'incomplete');
    await store.recordPart({batchId:input.batchId,...scope,deliveryId:H(7),delivery:{delivered:'unconfirmed',data:{receipt:'wechat-server-id',message_id:'991',media_type:'wechat-sticker'}}});
    assert.notEqual((await store.read({batchId:input.batchId,...scope})).receiptChainState,'complete');
    await store.recordPart({batchId:input.batchId,...scope,deliveryId:H(7),delivery:{data:{receipt:'wechat-server-id',message_id:'991',media_type:'wechat-sticker'}}});
    assert.equal((await store.read({batchId:input.batchId,...scope})).receiptChainState,status==='completed'?'complete':'incomplete');
    await store.recordPart({batchId:input.batchId,...scope,deliveryId:H(7),delivery:{delivered:'unconfirmed'}});const latest=await store.read({batchId:input.batchId,...scope});
    assert.notEqual(latest.receiptChainState,'complete');assert.equal(latest.captureState,'unknown');assert.equal(latest.lastCommittedDeliveryState,'confirmed');
    if(status!=='completed')assert.equal(latest.receiptChainState,'incomplete');
  }
});

test('integrity: conflicting receipt boundary matrix is conservative at every supported envelope level',t=>{
  const sticker={status:'ok',retcode:0,data:{receipt:'wechat-server-id',message_id:'992',media_type:'wechat-sticker'}},text=verified(993);
  const cases=[
    ['text-positive',text,'confirmed'],['sticker-positive',sticker,'confirmed'],
    ['top-unconfirmed',{...sticker,delivered:'unconfirmed'},'unconfirmed'],
    ['nested-unconfirmed',{...text,response:{data:{...text.response.data,delivered:'unconfirmed'}}},'unconfirmed'],
    ['response-unconfirmed',{...text,response:{...text.response,delivered:'unconfirmed'}},'unconfirmed'],
    ['state-unconfirmed',{...sticker,state:'unconfirmed'},'unconfirmed'],
    ['accepted-false',{...sticker,accepted:false},'unknown'],['attempted-false',{...sticker,attempted:false},'unknown'],
    ['rejected',{...sticker,rejected:true},'unknown'],['nested-rejected',{...sticker,data:{...sticker.data,rejected:true}},'unknown'],
    ['cancelled',{...sticker,cancelled:true},'unknown'],['failed',{...sticker,failed:true},'unknown'],
    ['response-error',{...text,response:{...text.response,retcode:500}},'unknown'],['nested-error',{...sticker,data:{...sticker.data,retcode:500}},'unknown'],
    ['status-error',{...sticker,status:'failed'},'unknown'],['nested-status',{...sticker,data:{...sticker.data,status:'failed'}},'unknown'],
    ['unknown-delivered',{...sticker,delivered:'confirmed'},'unknown'],['null-delivered',{...sticker,delivered:null},'unknown'],
    ['unknown-state',{...sticker,state:'accepted'},'unknown'],
    ['conflicting-envelopes',{...text,data:{receipt:'wechat-server-id',message_id:'999',media_type:'wechat-sticker'}},'unknown'],
    ['missing-id',{accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id'}}},'accepted'],
    ['zero-id',{accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id',message_id:0}}},'accepted'],
    ['no-receipt',{accepted:true,delivered:'database-confirmed',response:{data:{message_id:'993'}}},'accepted'],
    ['accepted-only',{accepted:true},'accepted'],['empty',{},'unknown'],['null',null,'unknown']
  ];
  for(const [name,input,expected]of cases){const result=deliveryEvidence(input);assert.equal(result.state,expected,name);if(expected!=='confirmed'){assert.equal(result.receiptKind,null,name);assert.equal(result.transportMessageLocalId,null,name);}}
  t.diagnostic('receipt envelope combinations checked: '+cases.length);
});

test('integrity: normalized worker evidence cannot override raw contradictory delivery',t=>{
  const store=new ReceiptCorrelation({enabled:true,root:temp(t)});store.recordBatch(batch());
  const evidence={state:'confirmed',receiptKind:'wechat-server-id',transportMessageLocalId:'994'};
  const result=store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:{delivered:'unconfirmed',data:{receipt:'wechat-server-id',message_id:'994',media_type:'wechat-sticker'}},evidence});
  assert.equal(result.record.parts[0].state,'unconfirmed');assert.equal(result.record.deliveryState,'unknown');
  assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),evidence:{...evidence,delivered:'unconfirmed'}}).recorded,false);assert.notEqual(read(store).record.parts[0].state,'confirmed');store.disable();
});

test('integrity: legacy v1 decisions are retained as ID history, never inherited as verified final decisions',async t=>{
  const root=temp(t),store=new ReceiptCorrelation({enabled:true,root}),input=batch({parts:[]}),window=receiptWindowFromRef(input.chatRef,input),proof=hostReceiptProof({window,sessionId:'social-real',turnId:'legacy-silent',batchId:input.batchId,status:'completed',admitted:true,final:true,decision:'silent'});
  store.recordBatch({...input,requestBatchId:input.batchId,hostProof:proof});store.disable();const ledger=JSON.parse(fs.readFileSync(store.file,'utf8')),record=ledger.batches[input.batchId],expiry=record.expiresAt;record.hostProof.version=1;fs.writeFileSync(store.file,JSON.stringify(ledger));
  const worker=new ReceiptCorrelationWorker({enabled:true,root});shutdowns.set(root,()=>worker.disable());const result=await worker.read({batchId:input.batchId,...scope});
  assert.equal(result.record.turnId,'legacy-silent');assert.equal(result.record.expiresAt,expiry);assert.equal(result.record.hostProof.finalStatus,'unknown');assert.equal(result.record.decision,'unknown');assert.equal(result.receiptChainState,'incomplete');
});


test('recovery R3: a dead legacy recovery owner cannot permanently block later persistence',t=>{
  const root=temp(t),store=new ReceiptCorrelation({enabled:true,root});store.recordBatch(batch());store.disable();
  const module=pathToFileURL(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js')).href;
  const child=spawnSync(process.execPath,['--input-type=module','-e',`import fs from 'node:fs';const file=${JSON.stringify(store.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));fs.writeFileSync(file+'.recover',JSON.stringify({version:1,ownerPid:process.pid,commitId,state:'recovering'}));process.exit(0);`],{cwd:root,encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);
  const reopened=new ReceiptCorrelation({enabled:true,root});const result=reopened.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(9301)});
  assert.equal(result.recorded,true,JSON.stringify(result));assert.equal(fs.existsSync(store.file+'.recover'),false);assert.equal(fs.existsSync(store.file+'.lock'),false);reopened.disable();
});


function abandonedRecovery(t,{guard=true,lock=true}={}){
  const root=temp(t),store=new ReceiptCorrelation({enabled:true,root});assert.equal(store.recordBatch(batch()).recorded,true);store.disable();
  const script=`import fs from 'node:fs';const file=${JSON.stringify(store.file)},commitId=JSON.parse(fs.readFileSync(file)).commitId;${lock?"fs.writeFileSync(file+'.lock',JSON.stringify({version:2,ownerPid:process.pid,commitId,state:'writing'}));":''}${guard?"fs.writeFileSync(file+'.recover',JSON.stringify({version:1,ownerPid:process.pid,commitId,state:'recovering'}));":''}process.exit(0);`;
  const child=spawnSync(process.execPath,['--input-type=module','-e',script],{cwd:root,encoding:'utf8',timeout:5000});assert.equal(child.status,0,child.stderr);return {root,file:store.file};
}
const receiptModule=pathToFileURL(path.resolve(import.meta.dirname,'../platform/components/qq-bridge/src/core/receipt-correlation.js')).href;
for(const phase of ['choosing-published','before-ticket-rename','ticket-published','before-legacy-unlink','legacy-unlinked','before-lock-unlink','lock-unlinked','before-ticket-cleanup']){
  test('recovery R3: interrupted recovery resumes after '+phase+' without another guard level',t=>{
    const {root,file}=abandonedRecovery(t);
    const script=`import fs from 'node:fs';import {ReceiptCorrelation} from ${JSON.stringify(receiptModule)};const phase=${JSON.stringify(phase)},file=${JSON.stringify(file)},open=fs.openSync,rename=fs.renameSync,unlink=fs.unlinkSync;
fs.openSync=(name,...args)=>{const fd=open(name,...args);if(phase==='choosing-published'&&String(name).includes('choosing.'))process.exit(73);return fd;};
fs.renameSync=(from,to,...args)=>{if(phase==='before-ticket-rename'&&String(from).includes('choosing.'))process.exit(73);const result=rename(from,to,...args);if(phase==='ticket-published'&&String(to).includes('ticket.'))process.exit(73);return result;};
fs.unlinkSync=(name,...args)=>{const value=String(name);if(phase==='before-legacy-unlink'&&value===file+'.recover'||phase==='before-lock-unlink'&&value===file+'.lock'||phase==='before-ticket-cleanup'&&value.includes('ticket.'))process.exit(73);const result=unlink(name,...args);if(phase==='legacy-unlinked'&&value===file+'.recover'||phase==='lock-unlinked'&&value===file+'.lock')process.exit(73);return result;};
const store=new ReceiptCorrelation({enabled:true,root:${JSON.stringify(root)}});store.recordPart(${JSON.stringify({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'})});process.exit(9);`;
    const child=spawnSync(process.execPath,['--input-type=module','-e',script],{cwd:root,encoding:'utf8',timeout:5000});assert.equal(child.status,73,child.stderr);
    for(let restart=0;restart<3;restart++){
      const store=new ReceiptCorrelation({enabled:true,root}),result=store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'});assert.equal(result.recorded,true,JSON.stringify({phase,restart,result}));store.disable();
      assert.equal(fs.existsSync(file+'.recover'),false);assert.equal(fs.existsSync(file+'.lock'),false);assert.deepEqual(fs.readdirSync(file+'.recovery'),[]);
      assert.equal(fs.readdirSync(path.dirname(file)).some(name=>name.includes('.recover.recover')),false);
    }
  });
}

test('recovery R3: orphan legacy guard after lock removal is also recoverable',t=>{
  const {root,file}=abandonedRecovery(t,{lock:false}),store=new ReceiptCorrelation({enabled:true,root});assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'}).recorded,true);assert.equal(fs.existsSync(file+'.recover'),false);store.disable();
});

test('recovery R3: a live legacy recovery owner is not replaced or unlinked',t=>{
  const {root,file}=abandonedRecovery(t,{guard:false}),guard={version:1,ownerPid:process.pid,commitId:JSON.parse(fs.readFileSync(file)).commitId,state:'recovering'};fs.writeFileSync(file+'.recover',JSON.stringify(guard));
  const before=fs.readFileSync(file+'.lock','utf8'),store=new ReceiptCorrelation({enabled:true,root}),result=store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'});
  assert.equal(result.code,'write_locked');assert.deepEqual(JSON.parse(fs.readFileSync(file+'.recover')),guard);assert.equal(fs.readFileSync(file+'.lock','utf8'),before);store.disable();
});

function startReceiptChild(root,script,{ipc=false}={}){
  const child=spawn(process.execPath,['--input-type=module','-e',script],{cwd:root,stdio:ipc?['ignore','pipe','pipe','ipc']:['ignore','pipe','pipe']});let stdout='',stderr='';child.stdout.on('data',data=>stdout+=data);child.stderr.on('data',data=>stderr+=data);
  const done=new Promise((resolve,reject)=>{child.once('error',reject);child.once('close',(code,signal)=>resolve({code,signal,stdout,stderr}));});return {child,done};
}

test('recovery R3: an actual live bakery recovery winner is preserved while another process attempts recovery',async t=>{
  const {root,file}=abandonedRecovery(t),script=`import fs from 'node:fs';import {ReceiptCorrelation} from ${JSON.stringify(receiptModule)};const file=${JSON.stringify(file)},unlink=fs.unlinkSync;fs.unlinkSync=(name,...args)=>{if(name===file+'.lock'){process.send('holding');Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,10000);}return unlink(name,...args);};const store=new ReceiptCorrelation({enabled:true,root:${JSON.stringify(root)}});store.recordPart(${JSON.stringify({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'})});process.exit(0);`;
  const running=startReceiptChild(root,script,{ipc:true});t.after(async()=>{running.child.kill();await running.done;});
  await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('child never entered recovery')),4000);running.child.once('message',()=>{clearTimeout(timer);resolve();});running.child.once('error',reject);});
  const before=fs.readFileSync(file+'.lock','utf8'),markers=fs.readdirSync(file+'.recovery');assert.equal(markers.filter(name=>name.startsWith('ticket.')).length,1);
  const other=new ReceiptCorrelation({enabled:true,root}),result=other.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'});assert.equal(result.code,'write_locked');assert.equal(fs.readFileSync(file+'.lock','utf8'),before);assert.deepEqual(fs.readdirSync(file+'.recovery'),markers);other.disable();
  running.child.kill();await running.done;
  const resumed=new ReceiptCorrelation({enabled:true,root});assert.equal(resumed.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'}).recorded,true);assert.deepEqual(fs.readdirSync(file+'.recovery'),[]);resumed.disable();
});

test('recovery R3: concurrent process recovery preserves all acknowledged commits and leaves finite empty arbitration state',async t=>{
  const {root,file}=abandonedRecovery(t),running=[];
  for(let index=0;index<4;index++){
    const input=batch({batchId:H(9400+index),parts:[{deliveryId:H(9500+index),kind:'text'}]});
    const script=`import fs from 'node:fs';for(const name of ['openSync','writeFileSync','fsyncSync','renameSync','unlinkSync']){const original=fs[name];fs[name]=(...args)=>{try{return original(...args);}catch(error){process.stderr.write(name+':'+error.code+'\\n');throw error;}};}import {ReceiptCorrelation} from ${JSON.stringify(receiptModule)};import {setTimeout as wait} from 'node:timers/promises';const store=new ReceiptCorrelation({enabled:true,root:${JSON.stringify(root)}});let result;for(let attempt=0;attempt<500;attempt++){result=store.recordBatch(${JSON.stringify(input)});if(result.recorded)break;await wait(10);}store.disable();process.stdout.write(JSON.stringify({result,...(!result.recorded?{files:(await import('node:fs')).readdirSync(${JSON.stringify(path.dirname(file))}),ledger:JSON.parse((await import('node:fs')).readFileSync(${JSON.stringify(file)})),lock:(await import('node:fs')).existsSync(${JSON.stringify(file+'.lock')})?(await import('node:fs')).readFileSync(${JSON.stringify(file+'.lock')},'utf8'):null,guard:(await import('node:fs')).existsSync(${JSON.stringify(file+'.recover')})?(await import('node:fs')).readFileSync(${JSON.stringify(file+'.recover')},'utf8'):null}: {})}));process.exit(result.recorded?0:7);`;
    const run=startReceiptChild(root,script);running.push(run);t.after(async()=>{run.child.kill();await run.done;});
  }
  for(const run of running){const result=await run.done;assert.equal(result.code,0,JSON.stringify(result));assert.equal(JSON.parse(result.stdout).result.recorded,true);}
  const store=new ReceiptCorrelation({enabled:true,root});for(let index=0;index<4;index++)assert.equal(read(store,H(9400+index)).recorded,true);store.disable();
  assert.deepEqual(fs.readdirSync(file+'.recovery'),[]);assert.equal(fs.existsSync(file+'.recover'),false);assert.equal(fs.existsSync(file+'.lock'),false);
});

test('recovery R3: choosing-to-ticket transition cannot disappear between arbitration scans',t=>{
  const {root,file}=abandonedRecovery(t),directory=file+'.recovery';fs.mkdirSync(directory);const id='00000000-0000-4000-8000-000000000001',choosing=path.join(directory,`choosing.${process.pid}.${id}`),ticket=path.join(directory,`ticket.1.${process.pid}.${id}`);fs.closeSync(fs.openSync(choosing,'wx'));
  const readdir=fs.readdirSync;let reads=0;
  try{fs.readdirSync=(name,...args)=>{if(String(name)===directory&&++reads===2){fs.renameSync(choosing,ticket);}return readdir(name,...args);};
    const store=new ReceiptCorrelation({enabled:true,root}),result=store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'});assert.equal(result.code,'write_locked');assert.equal(fs.existsSync(ticket),true);assert.equal(fs.existsSync(file+'.lock'),true);store.disable();
  }finally{fs.readdirSync=readdir;}
});


test('recovery R3: recovery can itself crash twice before a third process completes it',t=>{
  const {root,file}=abandonedRecovery(t);
  for(const phase of ['choosing','lock']){
    const script=`import fs from 'node:fs';import {ReceiptCorrelation} from ${JSON.stringify(receiptModule)};const file=${JSON.stringify(file)},rename=fs.renameSync,unlink=fs.unlinkSync;fs.renameSync=(from,to,...args)=>{if(${JSON.stringify(phase)}==='choosing'&&String(from).includes('choosing.'))process.exit(73);return rename(from,to,...args);};fs.unlinkSync=(name,...args)=>{if(${JSON.stringify(phase)}==='lock'&&name===file+'.lock')process.exit(73);return unlink(name,...args);};const store=new ReceiptCorrelation({enabled:true,root:${JSON.stringify(root)}});store.recordPart(${JSON.stringify({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'})});process.exit(9);`;
    const child=spawnSync(process.execPath,['--input-type=module','-e',script],{cwd:root,encoding:'utf8',timeout:5000});assert.equal(child.status,73,child.stderr);
  }
  const store=new ReceiptCorrelation({enabled:true,root}),result=store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'});assert.equal(result.recorded,true);assert.deepEqual(fs.readdirSync(file+'.recovery'),[]);store.disable();
});

test('recovery R3: transient Windows replacement contention retries the same commit, not the send',t=>{
  if(process.platform!=='win32'){t.diagnostic('Windows contention path not applicable on this platform');return;}
  const root=temp(t),store=new ReceiptCorrelation({enabled:true,root});store.recordBatch(batch());const rename=fs.renameSync;let denied=0;
  try{fs.renameSync=(from,to,...args)=>{if(to===store.file&&denied++===0)throw Object.assign(Error('synthetic file-sharing contention'),{code:'EPERM'});return rename(from,to,...args);};assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),delivery:verified(9302)}).recorded,true);}
  finally{fs.renameSync=rename;}
  assert.equal(denied,2);assert.equal(read(store).record.parts[0].transportMessageLocalId,'9302');assert.equal(fs.existsSync(store.file+'.lock'),false);store.disable();
});


test('recovery R3: more than 256 dead markers are cleaned before the live-contender limit is applied',t=>{
  const {root,file}=abandonedRecovery(t),directory=file+'.recovery';fs.mkdirSync(directory);
  const dead=JSON.parse(fs.readFileSync(file+'.lock')).ownerPid;
  for(let index=0;index<300;index++)fs.closeSync(fs.openSync(path.join(directory,`choosing.${dead}.${crypto.randomUUID()}`),'wx'));
  const store=new ReceiptCorrelation({enabled:true,root}),result=store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'});assert.equal(result.recorded,true,JSON.stringify(result));assert.deepEqual(fs.readdirSync(directory),[]);store.disable();
});

test('recovery R3: marker unlink contention and a subsequently repaired IO failure do not strand the same process',t=>{
  const {root,file}=abandonedRecovery(t),unlink=fs.unlinkSync;let failed=false;
  const store=new ReceiptCorrelation({enabled:true,root});
  try{fs.unlinkSync=(name,...args)=>{if(String(name).includes('ticket.')&&!failed){failed=true;throw Object.assign(Error('synthetic unavailable marker cleanup'),{code:'EIO'});}return unlink(name,...args);};
    assert.equal(store.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'}).recorded,false);
  }finally{fs.unlinkSync=unlink;}
  assert.equal(failed,true);assert.equal(fs.readdirSync(file+'.recovery').length,1);
  // A new instance in the same module can clean only a locally recorded inactive
  // nonce. It cannot apply this privilege to another live process/thread's marker.
  const reopened=new ReceiptCorrelation({enabled:true,root});assert.equal(reopened.recordPart({batchId:H(3),...scope,deliveryId:H(6),state:'unknown'}).recorded,true);assert.deepEqual(fs.readdirSync(file+'.recovery'),[]);store.disable();reopened.disable();
});

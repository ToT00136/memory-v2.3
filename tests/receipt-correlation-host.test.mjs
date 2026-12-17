import {after} from 'node:test';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import {consumeSourceGeneration} from '../core/memory/SourceRevocation.mjs';
import crypto from 'node:crypto';
import vm from 'node:vm';
import {setTimeout as tick} from 'node:timers/promises';
import {receiptWindow,requestReceiptWindow,receiptWindowMatchesRows,hostReceiptProof,finalReceiptDecision,receiptResponse,recoveredHostReceiptProof,hasFinalReplyEvidence,transientReceiptProof} from '../platform/packages/dsh-social-bridge-plugin/receipt-correlation-contract.mjs';
import {nativeReplyEnvelope} from '../platform/packages/dsh-social-bridge-plugin/native-reply-envelope.mjs';
import {withSocialProtocol} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';
import {SocialEngine} from '../platform/components/qq-bridge/src/core/social-engine.js';
import {MessageBuffer} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {DshPluginClient} from '../platform/components/qq-bridge/src/dsh/plugin-client.js';
import {ReceiptCorrelation,receiptScope,readStoredReceiptEvidence,readReceiptSourceWindow} from '../platform/components/qq-bridge/src/core/receipt-correlation.js';

const ROOT=path.resolve(import.meta.dirname,'..'),KEY='wechat:private:123',SID='social-'+ 'a'.repeat(32),H=n=>n.toString(16).padStart(64,'0');
const hostFixtureRoots=new Set(),rowRoots=new Map();
after(()=>{const base=os.tmpdir();for(const root of hostFixtureRoots){assert.ok(root.startsWith(base+path.sep));fs.rmSync(root,{recursive:true,force:true});}});
function fixtureRoot(body){return rowRoots.get(body?.historyExcludeIds?.[0]);}

const source=fs.readFileSync(path.join(ROOT,'platform/packages/dsh-social-bridge-plugin/native-context.mjs'),'utf8');
function endOf(text,open){let depth=0,quote='',line=false,block=false,escape=false;for(let i=open;i<text.length;i++){const c=text[i],n=text[i+1];if(line){if(c==='\n')line=false;continue;}if(block){if(c==='*'&&n==='/'){block=false;i++;}continue;}if(quote){if(escape){escape=false;continue;}if(c==='\\'){escape=true;continue;}if(c===quote)quote='';continue;}if(c==='/'&&n==='/'){line=true;i++;continue;}if(c==='/'&&n==='*'){block=true;i++;continue;}if(c==='"'||c==="'"||c==='`'){quote=c;continue;}if(c==='{')depth++;if(c==='}'&&--depth===0)return i+1;}throw Error('unterminated callback');}
function callback(){const start=source.indexOf("ctx.on('session/event'"),arrow=source.indexOf('=>',start),open=source.indexOf('{',arrow);return source.slice(source.indexOf(',',start)+1,endOf(source,open)).trim();}
function nativeRequestSource(){const start=source.indexOf('async function nativeRequest('),open=source.indexOf(') {',start)+2;return source.slice(start,endOf(source,open));}
function host({body,events=[],profiles={},fresh=false,replyText='RESPOND: answer',replyReason='completed',turnName='fresh-host-turn',root=fixtureRoot(body),receiptEnabled=true,extensionResults=null}={}){
  profiles[KEY]??={workMode:'social',digest:'same-persona',cache:{}};
  const window=receiptEnabled?requestReceiptWindow(body,KEY,[...Object.values(profiles[KEY].cache).map(entry=>entry.output.receiptCorrelation).filter(Boolean),...events]):null,outputs=[];
  const item={batchId:body.batchId,receiptWindow:window??undefined,memoryObservations:body.memoryObservations??[],timer:null,resolve:value=>outputs.push(value)};
  const pending=new Map(fresh?[]:[[SID,item]]),turns=new Map(),session={id:SID,snapshotEvents:()=>events};let agent;
  const textStart=source.indexOf('function assistantReplyText('),textOpen=source.indexOf('{',textStart);
  const assistantReplyText=vm.runInNewContext('('+source.slice(textStart,endOf(source,textOpen))+')');
  const env={keyFor:()=>KEY,profiles,pending,turns,staged:new Set(),config:receiptEnabled?{receiptCorrelation:{enabled:true}}:{},clearTimeout,setTimeout,assistantReplyText,
    assistantNotifications:{observe(){}},assistantTasks:{progress(){}},log:{warn(){}},saveQuietly(){},nativeReplyEnvelope,
    hostReceiptProof,finalReceiptDecision,hasFinalReplyEvidence,transientReceiptProof,conversationDirector:{finishTurn(){}},memoryBridge:{scheduleExtract(){},assertSourcesCurrent:async()=>({ok:true,notApplicable:true,generation:0,revokedSourceIds:[]})},
    consumeSourceGeneration:(key,status)=>consumeSourceGeneration({profiles,mappings:{},key},status),
    readReceiptSourceWindow,
    requestReceiptWindow,receiptResponse,readStoredReceiptEvidence,AbortController,KEY:/^(?:wechat|qq):(?:private|group):.{1,256}$/,
    root,readWorkMode:()=> 'social',mappings:{},serialize:async(key,fn)=>fn(),configure:async()=>({sid:SID,agent}),admittedBatch:()=>null,
    createWebReaderTurn:()=>({controller:new AbortController(),urls:[]}),memberMemory:{openTurn:()=>({})},admittedSearch:()=>null,createModelSearchTurn:()=>({}),
    imageBlocks:async()=>[],provider:null,model:null,extensions:async()=>extensionResults?{runtime:{instructions:()=>'',hooks:async name=>name==='after-response'?extensionResults:[]}}:null,createUserMessage:value=>value,withSocialProtocol,
    offloadCompletedSessionImages(){},retireSearchContext(){},syncInstructionSlot(){},retireTurnContext(){},contextStatus(){},boundedTask:fn=>fn(),ctx:{sessions:{flush:async()=>{}}},
    taskFault:(code,status)=>Object.assign(Error(code),{status})};
  const context=vm.createContext(env),observe=vm.runInContext('('+callback()+')',context),request=vm.runInContext('('+nativeRequestSource()+')',context);
  const emit=(type,data)=>{const event={type,data,seq:events.length+1};events.push(event);observe(session,event);};
  agent={session,followup:message=>{emit('turn/start',{turn:turnName});emit('user/message',{turn:turnName,source:message.source});emit('assistant/message',{turn:turnName,message:{role:'assistant',content:[{type:'text',text:replyText}]}});emit('turn/end',{turn:turnName,reason:{kind:replyReason}});}};
  return {window,item,outputs,profiles,events,emit,request};
}
function bodyFor(extra={}){
  const base=os.tmpdir();fs.mkdirSync(base,{recursive:true});const root=fs.mkdtempSync(path.join(base,'receipt-host-source-'));hostFixtureRoots.add(root);
  const buffer=new MessageBuffer(path.join(root,'state','social-messages.json')),row=buffer.append({platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:crypto.randomUUID(),text:'original source',timestamp:Date.now()/1000});rowRoots.set(row.id,root);
  const refs=memoryObservations(KEY,[row]),window=receiptWindow(KEY,{rowIds:[row.id],throughId:row.id,sources:refs,windowStartedAt:Math.floor(row.timestamp*1000)});
  return {conversationKey:KEY,message:'original source',batchId:H(3),historyExcludeIds:[row.id],memoryObservations:refs,receiptCorrelation:{...window,accountRef:receiptScope(KEY,row).accountRef},...extra};
}
function finish(h,text='RESPOND: answer',turn='actual-turn-1',reason='completed'){
  h.emit('turn/start',{turn});h.emit('user/message',{turn,source:{socialBatchId:h.item.batchId,...(h.window?{receiptWindow:h.window}:{})}});
  h.emit('assistant/message',{turn,message:{role:'assistant',content:[{type:'text',text}]}});h.emit('turn/end',{turn,reason:{kind:reason}});return h.outputs.at(-1);
}
function temporary(t){const base=os.tmpdir();fs.mkdirSync(base,{recursive:true});const root=fs.mkdtempSync(path.join(base,'receipt-host-')),closers=[];t.after(async()=>{for(const close of closers.reverse())await close();assert.ok(root.startsWith(base+path.sep));fs.rmSync(root,{recursive:true,force:true});});return {root,closers};}
async function waitFor(fn){const end=Date.now()+5000;while(!fn()){if(Date.now()>end)assert.fail('receipt audit did not settle');await tick(5);}}

test('actual admitted native turn/end supplies authoritative IDs; off leaves the response projection unchanged',()=>{
  const body=bodyFor(),h=host({body}),output=finish(h);
  assert.equal(output.receiptCorrelation.turnId,'actual-turn-1');assert.equal(output.receiptCorrelation.sessionId,SID);assert.equal(output.receiptCorrelation.requestBatchId,body.batchId);assert.equal(output.receiptCorrelation.windowId,body.receiptCorrelation.windowId);assert.equal(output.receiptCorrelation.status,'completed');
  const offBody={...body};delete offBody.receiptCorrelation;const off=finish(host({body:offBody}));assert.equal(Object.hasOwn(off,'receiptCorrelation'),false);
  const expected={...output};delete expected.receiptCorrelation;assert.deepEqual(JSON.parse(JSON.stringify(off)),JSON.parse(JSON.stringify(expected)));
});

test('fresh nativeRequest executes source admission and actual turn callback without a server or model',async()=>{
  const body=bodyFor(),h=host({body,fresh:true});const output=await h.request('/followup',body);assert.equal(output.receiptCorrelation.status,'completed');assert.equal(output.receiptCorrelation.turnId,'fresh-host-turn');
});

test('host default-off ignores an opt-in request and does not return/persist correlation metadata',async()=>{
  const body=bodyFor(),h=host({body,fresh:true,receiptEnabled:false});const output=await h.request('/followup',body);assert.equal(Object.hasOwn(output,'receiptCorrelation'),false);assert.equal(JSON.stringify(h.profiles).includes('receiptCorrelation'),false);assert.equal(h.events.some(event=>event.data?.source?.receiptWindow),false);
});

test('missing admission or mismatched turn cannot manufacture authoritative completion',()=>{
  const h=host({body:bodyFor()});h.emit('turn/start',{turn:'actual'});h.emit('assistant/message',{turn:'actual',message:{role:'assistant',content:[{type:'text',text:'RESPOND: answer'}]}});h.emit('turn/end',{turn:'other',reason:{kind:'completed'}});assert.equal(h.outputs.length,0);
  h.emit('turn/end',{turn:'actual',reason:{kind:'completed'}});assert.equal(h.outputs[0].receiptCorrelation.status,'unknown');
  const cancelled=finish(host({body:bodyFor()}),'RESPOND: not sent','cancelled-turn','cancelled');assert.equal(cancelled.receiptCorrelation.status,'cancelled');assert.equal(cancelled.receiptCorrelation.decision,'unknown');
});

test('pre-tool or nontext SILENT is not an explicit completed no-send decision',async()=>{
  const body=bodyFor(),h=host({body}),turn='tool-turn';h.emit('turn/start',{turn});h.emit('user/message',{turn,source:{socialBatchId:body.batchId,receiptWindow:h.window}});
  h.emit('assistant/message',{turn,message:{role:'assistant',content:[{type:'text',text:'SILENT'}]}});h.emit('tool/call',{turn,name:'synthetic'});h.emit('turn/end',{turn,reason:{kind:'completed'}});
  assert.equal(h.outputs[0].receiptCorrelation.finalStatus,'unknown');assert.equal(h.outputs[0].receiptCorrelation.decision,'unknown');assert.equal((await h.request('/followup',body)).receiptCorrelation.decision,'unknown');
});

test('actual nativeRequest cache path validates window and strips opt-in metadata for off callers',async()=>{
  const body=bodyFor(),h=host({body});finish(h);const cached=await h.request('/followup',body);assert.equal(cached.cached,true);assert.equal(cached.receiptCorrelation.turnId,'actual-turn-1');
  const off={...body};delete off.receiptCorrelation;const result=await h.request('/followup',off);assert.equal(Object.hasOwn(result,'receiptCorrelation'),false);assert.equal(result.text,cached.text);
  const wrong={...body,receiptCorrelation:{...body.receiptCorrelation,windowId:H(90)}};assert.equal(Object.hasOwn(await h.request('/followup',wrong),'receiptCorrelation'),false);
  delete h.profiles[KEY].cache[body.batchId].output.receiptCorrelation;
  assert.equal((await h.request('/followup',body)).receiptCorrelation.turnId,'actual-turn-1');
  for(const event of h.events)if(event.type==='user/message')delete event.data.source.receiptWindow;
  assert.equal((await h.request('/followup',body)).receiptCorrelation.status,'unknown');
});

test('event recovery requires the original admitted window and real completed turn, not batch-shaped IDs',()=>{
  const body=bodyFor(),h=host({body});finish(h);
  const recovered=recoveredHostReceiptProof({events:h.events,window:h.window,sessionId:SID,batchId:body.batchId});assert.equal(recovered.turnId,'actual-turn-1');assert.equal(recovered.status,'completed');
  const missing=h.events.map(event=>event.type==='user/message'?{...event,data:{...event.data,source:{socialBatchId:body.batchId}}}:event);
  assert.equal(recoveredHostReceiptProof({events:missing,window:h.window,sessionId:SID,batchId:body.batchId}).status,'unknown');
  assert.equal(recoveredHostReceiptProof({events:h.events,window:h.window,sessionId:SID,batchId:H(91)}).status,'unknown');
});

test('format retry can reuse only an already admitted window and expired windows never get a fresh clock',()=>{
  const body=bodyFor(),h=host({body});finish(h);
  const repair={...body,batchId:H(92),memoryObservations:[]};assert.equal(requestReceiptWindow(repair,KEY,h.events).windowId,h.window.windowId);assert.equal(requestReceiptWindow(repair,KEY,[]),null);
  assert.equal(requestReceiptWindow(body,'wechat:private:456',h.events),null);
  assert.equal(requestReceiptWindow(body,KEY,h.events,body.receiptCorrelation.windowStartedAt+30*86400000+1),null);
});

async function integrated(t,{output='RESPOND: first\n\nsecond',repair=false,sticker=false,acceptedOnly=false,hostFailure=false,imageFallback=false}={}){
  const {root,closers}=temporary(t),buffer=new MessageBuffer(path.join(root,'state','social-messages.json')),views=[],requests=[],events=[],profiles={},sent=[],logs=[];
  const oldFetch=globalThis.fetch;t.after(()=>{globalThis.fetch=oldFetch;});
  globalThis.fetch=async(url,options)=>{const body=JSON.parse(options.body);requests.push(body);if(imageFallback&&requests.length===1)return new Response(JSON.stringify({error:'agent_unavailable',detail:'IMAGE_READER_NOT_READY'}),{status:502});const text=repair&&requests.length===1?'SILENT: malformed':output;const h=host({body,events,profiles,fresh:true,root,replyText:text,replyReason:hostFailure?'failed':'completed',turnName:'host-turn-'+requests.length});assert.ok(h.window,'actual request has a validated ID-only window');const value=await h.request('/followup',body);return new Response(JSON.stringify(value),{status:200});};
  const client=new DshPluginClient({token:'synthetic-token'});
  const engine=new SocialEngine({buffer,log:line=>logs.push(line),receiptCorrelation:{enabled:true,root},onReceiptState:view=>views.push(view),privateMinIntervalMs:0,maxPerMinute:10,maxPerTenMinutes:20,
    stickerPolicyFor:()=>({enabled:sticker,labelCache:true}),stickerChoicesFor:async()=>sticker?[{id:H(88),description:'test sticker',tags:[]}]:[],decide:(key,prompt,metadata)=>client.followup(key,prompt,metadata),
    send:async(message,text,options)=>{sent.push({text,id:options.deliveryId});return acceptedOnly?{accepted:true}:{accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id',message_id:String(1000+sent.length)}}};},
    sendSticker:async(message,id,options)=>{sent.push({stickerId:id,id:options.deliveryId});return {data:{receipt:'wechat-server-id',media_type:'wechat-sticker',message_id:String(1000+sent.length)}};}});
  closers.push(async()=>{engine.stop();await engine.receiptCorrelation.disable();});
  const message={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'input-one',text:'USER_SOURCE_BODY_SECRET',timestamp:Date.now()/1000,...(imageFallback?{images:[{id:H(87),kind:'image'}]}:{})};engine.receive(message);
  await waitFor(()=>!engine.running.size&&!engine.media.running.size&&!buffer.mediaReplies.size&&!buffer.unread(KEY,300).length&&views.some(view=>view.receiptChainState===(acceptedOnly||hostFailure?'incomplete':'complete'))).catch(error=>{t.diagnostic(JSON.stringify({views,logs,sent:sent.length,running:engine.running.size,unread:buffer.unread(KEY,300).length,proofs:requests.map(body=>({windowId:body.receiptCorrelation?.windowId,batchId:body.batchId})),capture:engine.receiptCorrelation.status}));throw error;});
  fs.copyFileSync(buffer.file,path.join(root,'messages.json')); // legacy fixture view; authority remains the fixed source buffer
  return {root,closers,buffer,engine,views,requests,sent,message,profiles,events};
}

test('full actual host/client/engine/worker chain has a runtime consumer and survives pending cleanup/restart without send',async t=>{
  const ctx=await integrated(t);assert.equal(ctx.sent.length,2);assert.equal(ctx.buffer.pendingReplies.size,0);
  const view=ctx.engine.receiptState(KEY);assert.equal(view.turnId,'host-turn-1');assert.equal(view.linkStatus,'known');assert.equal(view.receiptChainState,'complete');assert.equal(view.deliveryState,'confirmed');assert.equal(view.authority,'receipt_association_only');
  const raw=fs.readFileSync(ctx.engine.receiptCorrelation.file,'utf8');for(const secret of ['USER_SOURCE_BODY_SECRET','synthetic-token','first','second'])assert.equal(raw.includes(secret),false);
  const record=JSON.parse(raw).batches[view.batchId];assert.equal(record.sources.length,1);assert.equal(record.windowId,ctx.requests[0].receiptCorrelation.windowId);assert.equal(record.hostProof.turnId,'host-turn-1');
  const input=ctx.buffer.recent(KEY,300).find(row=>!row.outgoing),subject=crypto.createHash('sha256').update('private\0'+KEY+'\0'+input.sender_id).digest('hex'),sourceId=crypto.createHash('sha256').update(KEY+'\0'+subject+'\0'+input.message_id).digest('hex');
  assert.equal(record.rowIds[0],input.id);assert.equal(record.throughId,input.id);assert.deepEqual(record.sources,[{sourceId,subjectId:subject}]);
  ctx.engine.stop();await ctx.engine.receiptCorrelation.disable();let sends=0;const restored=[];
  const restarted=new SocialEngine({buffer:new MessageBuffer(path.join(ctx.root,'state','social-messages.json')),receiptCorrelation:{enabled:true,root:ctx.root},onReceiptState:value=>restored.push(value),decide:async()=>{throw Error('no generation on recovery');},send:async()=>{sends++;throw Error('no send on recovery');}});
  ctx.closers.push(async()=>{restarted.stop();await restarted.receiptCorrelation.disable();});await restarted.receiptRecovery;
  assert.equal(sends,0);const historic=restarted.receiptState(KEY);assert.equal(historic.turnId,'host-turn-1');assert.equal(historic.receiptChainState,'historical_complete');assert.equal(historic.lastCommittedDeliveryState,'confirmed');assert.equal(historic.captureState,'unknown');assert.equal(historic.cause,'recovered');
  await restarted.receiptCorrelation.disable();assert.equal(restarted.receiptState(KEY),null);
});

test('explicit host SILENT completes the no-send chain; absence alone remains unknown',async t=>{
  const ctx=await integrated(t,{output:'SILENT'});assert.equal(ctx.sent.length,0);const view=ctx.engine.receiptState(KEY);assert.equal(view.receiptChainState,'complete');assert.equal(view.deliveryState,'not_required');assert.equal(view.turnId,'host-turn-1');
});

test('format-repair batch alias binds its actual second host turn to the original source window',async t=>{
  const ctx=await integrated(t,{repair:true});assert.equal(ctx.requests.length,2);assert.notEqual(ctx.requests[0].batchId,ctx.requests[1].batchId);assert.equal(ctx.requests[1].memoryObservations.length,0);
  const view=ctx.engine.receiptState(KEY);assert.equal(view.batchId,ctx.requests[0].batchId);assert.equal(view.requestBatchId,ctx.requests[1].batchId);assert.equal(view.turnId,'host-turn-2');assert.equal(ctx.requests[0].receiptCorrelation.windowId,ctx.requests[1].receiptCorrelation.windowId);assert.equal(view.receiptChainState,'complete');
});

test('actual native host proof joins asynchronous sticker receipt after text pending cleanup',async t=>{
  const ctx=await integrated(t,{sticker:true,output:'RESPOND: caption\n[STICKER:S1]'});assert.equal(ctx.sent.length,2);assert.equal(ctx.buffer.pendingReplies.size,0);assert.equal(ctx.buffer.mediaReplies.size,0);
  const view=ctx.engine.receiptState(KEY);assert.equal(view.turnId,'host-turn-1');assert.equal(view.receiptChainState,'complete');assert.equal(view.deliveryState,'confirmed');assert.equal(view.cause,'media_finished');
});

test('completed native turn plus accepted-only adapter results never completes the receipt chain',async t=>{
  const ctx=await integrated(t,{acceptedOnly:true});assert.equal(ctx.sent.length,2);const view=ctx.engine.receiptState(KEY);assert.equal(view.linkStatus,'known');assert.equal(view.turnId,'host-turn-1');assert.equal(view.receiptChainState,'incomplete');assert.notEqual(view.deliveryState,'confirmed');
});

test('real failed native turn is retained as failed host evidence without sending or inventing silence',async t=>{
  const ctx=await integrated(t,{hostFailure:true});assert.equal(ctx.sent.length,0);const view=ctx.engine.receiptState(KEY);assert.equal(view.turnId,'host-turn-1');assert.equal(view.linkStatus,'known');assert.equal(view.receiptChainState,'incomplete');assert.equal(view.hostState,'failed');
  const record=JSON.parse(fs.readFileSync(ctx.engine.receiptCorrelation.file,'utf8')).batches[view.batchId];assert.equal(record.hostProof.status,'failed');assert.equal(record.decision,'unknown');assert.equal(record.deliveryState,'unknown');
});

test('actual client image fallback keeps the original input window but records the real admitted request and turn',async t=>{
  const ctx=await integrated(t,{imageFallback:true});assert.equal(ctx.requests.length,2);assert.notEqual(ctx.requests[0].batchId,ctx.requests[1].batchId);assert.equal(ctx.requests[1].images.length,0);
  const view=ctx.engine.receiptState(KEY);assert.equal(view.batchId,ctx.requests[0].batchId);assert.equal(view.requestBatchId,ctx.requests[1].batchId);assert.equal(view.turnId,'host-turn-2');assert.equal(view.receiptChainState,'complete');assert.equal(ctx.requests[0].receiptCorrelation.windowId,ctx.requests[1].receiptCorrelation.windowId);
});

test('host metadata is not retained in profile/session history; cold cache recovery reads only the 30-day ledger',async t=>{
  const ctx=await integrated(t),encoded=JSON.stringify(ctx.profiles);assert.equal(encoded.includes('receiptCorrelation'),false);assert.equal(ctx.events.some(event=>event.data?.source?.receiptWindow),false);
  const bufferText=fs.readFileSync(path.join(ctx.root,'messages.json'),'utf8');assert.equal(bufferText.includes('receiptCorrelation'),false);
  const file=ctx.engine.receiptCorrelation.file,before=fs.readFileSync(file,'utf8'),coldProfiles=JSON.parse(encoded),body=ctx.requests[0];
  const cold=host({body,profiles:coldProfiles,events:[],fresh:true,root:ctx.root});const output=await cold.request('/followup',body);
  assert.equal(output.cached,true);assert.equal(output.receiptCorrelation.turnId,'host-turn-1');assert.equal(output.receiptCorrelation.windowId,body.receiptCorrelation.windowId);assert.equal(cold.events.length,0);assert.equal(fs.readFileSync(file,'utf8'),before);
  const denied={...body,receiptCorrelation:{...body.receiptCorrelation,accountRef:H(99)}};const wrong=host({body:denied,profiles:JSON.parse(encoded),events:[],fresh:true,root:ctx.root});assert.equal((await wrong.request('/followup',denied)).receiptCorrelation.status,'unknown');
});

test('readonly proof lookup rejects a ledger replaced between its snapshot and lock check',async t=>{
  const ctx=await integrated(t),view=ctx.engine.receiptState(KEY),file=ctx.engine.receiptCorrelation.file,read=fs.promises.readFile;let first=true;
  try{fs.promises.readFile=async(target,...args)=>{const value=await read(target,...args);if(first&&String(target)===file){first=false;const store=new ReceiptCorrelation({enabled:true,root:ctx.root});const record=JSON.parse(value).batches[view.batchId];store.recordPart({batchId:view.batchId,...receiptScope(KEY,ctx.message),deliveryId:record.parts[0].deliveryId,delivery:{accepted:true,delivered:'database-confirmed',response:{data:{receipt:'wechat-server-id',message_id:'9999'}}}});store.disable();}return value;};
    const proofs=await readStoredReceiptEvidence({root:ctx.root,...receiptScope(KEY,ctx.message),accountRef:receiptScope(KEY,ctx.message).accountRef,chatKey:KEY,windowId:view.windowId});assert.deepEqual(proofs,[]);
  }finally{fs.promises.readFile=read;}
});

test('runtime audit cache stops exposing expired association IDs without touching the sender',async t=>{
  const ctx=await integrated(t),sent=ctx.sent.length;assert.equal(ctx.engine.receiptState(KEY).receiptChainState,'complete');ctx.engine.receiptViews.get(KEY).expiresAt=Date.now()-1;
  assert.equal(ctx.engine.receiptState(KEY),null);assert.equal(ctx.sent.length,sent);
});

test('integrity: response text cannot replace the decision sealed by the native final event',()=>{
  const body=bodyFor(),h=host({body}),output=finish(h,'RESPOND: sealed reply');
  const changed=receiptResponse({...output,text:'SILENT',receiptCorrelation:output.receiptCorrelation},{window:h.window,sessionId:SID,batchId:body.batchId,events:h.events});
  assert.equal(changed.receiptCorrelation.decision,'unknown');assert.equal(changed.receiptCorrelation.finalStatus,'unknown');
});

test('integrity: actual after-response extensions cannot create a verified decision or silently replace content',async()=>{
  for(const [nativeText,extensionText]of [['RESPOND: sealed reply','SILENT'],['SILENT','RESPOND: extension reply'],['RESPOND: original','RESPOND: changed']]){
    const body=bodyFor(),h=host({body,fresh:true,replyText:nativeText,extensionResults:[{text:extensionText}]});const output=await h.request('/followup',body);
    assert.equal(output.text,extensionText,'the recorder must not alter legacy extension output');
    assert.equal(output.receiptCorrelation.decision,'unknown');assert.equal(output.receiptCorrelation.finalStatus,'unknown');
    const cached=await h.request('/followup',body);assert.equal(cached.cached,true);assert.equal(cached.receiptCorrelation.decision,'unknown');assert.equal(cached.receiptCorrelation.finalStatus,'unknown');
  }
});

test('integrity: unchanged extension output preserves the original verified decision',async()=>{
  const body=bodyFor(),h=host({body,fresh:true,replyText:'RESPOND: same text',extensionResults:[{text:'RESPOND: same text'}]});const output=await h.request('/followup',body);
  assert.equal(output.receiptCorrelation.version,2);assert.equal(output.receiptCorrelation.status,'completed');assert.equal(output.receiptCorrelation.finalStatus,'verified');assert.equal(output.receiptCorrelation.decision,'reply');
});

test('integrity: recovered decisions come from final events and reject changed cached body text',()=>{
  const body=bodyFor(),h=host({body});finish(h,'RESPOND: original event text');
  const changed=receiptResponse({text:'RESPOND: rewritten cache text',sessionId:SID},{window:h.window,sessionId:SID,batchId:body.batchId,events:h.events});assert.equal(changed.receiptCorrelation.decision,'unknown');assert.equal(changed.receiptCorrelation.finalStatus,'unknown');
  const same=receiptResponse({text:'RESPOND: original event text',sessionId:SID},{window:h.window,sessionId:SID,batchId:body.batchId,events:h.events});assert.equal(same.receiptCorrelation.decision,'reply');assert.equal(same.receiptCorrelation.finalStatus,'verified');
});


test('retention R3: actual nativeRequest cannot reseal the same source rows with a refreshed request clock',async t=>{
  const ctx=await integrated(t),original=ctx.requests[0],changed={...original,receiptCorrelation:{...original.receiptCorrelation,windowStartedAt:original.receiptCorrelation.windowStartedAt+1}};
  const window=receiptWindow(KEY,changed.receiptCorrelation);changed.receiptCorrelation={...window,accountRef:original.receiptCorrelation.accountRef};
  const h=host({body:original,profiles:{},events:[],fresh:true,root:ctx.root});const output=await h.request('/followup',changed);
  assert.notEqual(output.receiptCorrelation?.finalStatus,'verified','a recomputed hash is not evidence for a new original clock');
});


test('retention R3: expired source rows, duplicate message redelivery and cache recovery cannot renew a window; a genuinely new row can',async t=>{
  const {root}=temporary(t),buffer=new MessageBuffer(path.join(root,'state','social-messages.json')),old=Date.now()-31*86400000;
  const message={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:'original',text:'original source',timestamp:old/1000};
  const row=buffer.append(message),duplicate=buffer.append({...message,timestamp:Date.now()/1000});assert.equal(duplicate.id,row.id);assert.equal(duplicate.timestamp,row.timestamp);
  const base=bodyFor(),candidate=receiptWindow(KEY,{rowIds:[row.id],throughId:row.id,sources:base.memoryObservations,windowStartedAt:Date.now()});
  const changed={...base,historyExcludeIds:[row.id],receiptCorrelation:{...candidate,accountRef:receiptScope(KEY,message).accountRef}};
  const h=host({body:changed,root,fresh:true}),rejected=await h.request('/followup',changed);assert.notEqual(rejected.receiptCorrelation?.finalStatus,'verified');assert.equal(h.events.some(event=>event.data?.source?.receiptWindow),false);
  const cached=await h.request('/followup',changed);assert.equal(cached.cached,true);assert.notEqual(cached.receiptCorrelation?.finalStatus,'verified');
  const next=buffer.append({...message,message_id:'genuinely-new',text:'new input',timestamp:Date.now()/1000});assert.notEqual(next.id,row.id);
  const nextRefs=memoryObservations(KEY,[next]),nextWindow=receiptWindow(KEY,{rowIds:[next.id],throughId:next.id,sources:nextRefs,windowStartedAt:Math.floor(next.timestamp*1000)}),nextBody={...base,memoryObservations:nextRefs,batchId:H(93),historyExcludeIds:[next.id],receiptCorrelation:{...nextWindow,accountRef:changed.receiptCorrelation.accountRef}};
  const accepted=await host({body:nextBody,root,fresh:true}).request('/followup',nextBody);assert.equal(accepted.receiptCorrelation.finalStatus,'verified');assert.equal(accepted.receiptCorrelation.windowStartedAt,nextWindow.windowStartedAt);
});

test('retention R3: persisted-source reader enforces original clock, chat, row order and non-outgoing identity without writing',async t=>{
  const {root}=temporary(t),directory=path.join(root,'state');fs.mkdirSync(directory,{recursive:true});const file=path.join(directory,'social-messages.json'),now=Date.now(),ids=[crypto.randomUUID(),crypto.randomUUID()];
  const rows=ids.map((id,index)=>({id,platform:'wechat',kind:'private',conversation_id:'123',outgoing:false,timestamp:(now+index)/1000})),window=receiptWindow(KEY,{rowIds:ids,throughId:ids.at(-1),sources:[],windowStartedAt:now});
  // BOM is an actual UTF-8 marker, not six literal backslash characters.
  fs.writeFileSync(file,String.fromCharCode(0xFEFF)+JSON.stringify({version:1,chats:{[KEY]:rows}}));const original=fs.readFileSync(file);
  assert.equal(await readReceiptSourceWindow({root,chatKey:KEY,window,now}),true);assert.deepEqual(fs.readFileSync(file),original);
  for(const invalid of [[],[...rows,rows[0]],[rows[1],rows[0]],[{...rows[0],outgoing:true},rows[1]],[{...rows[0],timestamp:rows[0].timestamp-1},rows[1]],[{...rows[0],conversation_id:'456'},rows[1]]]){
    fs.writeFileSync(file,JSON.stringify({version:1,chats:{[KEY]:invalid}}));assert.equal(await readReceiptSourceWindow({root,chatKey:KEY,window,now}),false);
  }
  fs.writeFileSync(file,JSON.stringify({version:1,chats:{[KEY]:rows}}));assert.equal(await readReceiptSourceWindow({root,chatKey:'wechat:private:456',window,now}),false);
  assert.equal(await readReceiptSourceWindow({root,chatKey:KEY,window,now:now+30*86400000}),false);assert.equal(await readReceiptSourceWindow({root,chatKey:KEY,window,file:path.join(root,'..','outside.json'),now}),false);
});

test('retention R3: missing or evicted source evidence cannot be replaced by an old cached proof',async t=>{
  const ctx=await integrated(t),body=ctx.requests[0],cachedProfiles=JSON.parse(JSON.stringify(ctx.profiles));
  fs.writeFileSync(path.join(ctx.root,'state','social-messages.json'),JSON.stringify({version:1,chats:{[KEY]:[]}}));
  const h=host({body,profiles:cachedProfiles,events:[],fresh:true,root:ctx.root}),output=await h.request('/followup',body);assert.equal(output.cached,true);assert.notEqual(output.receiptCorrelation?.finalStatus,'verified');assert.equal(h.events.length,0);
});


test('R5 cached audit: source eviction invalidates current authority without waiting for TTL',async t=>{
  const ctx=await integrated(t);assert.equal(ctx.engine.receiptState(KEY).receiptChainState,'complete');
  const source=path.join(ctx.root,'state/social-messages.json'),saved=JSON.parse(fs.readFileSync(source));saved.chats[KEY]=saved.chats[KEY].filter(row=>row.outgoing);fs.writeFileSync(source,JSON.stringify(saved));
  const view=ctx.engine.receiptState(KEY);assert.notEqual(view.captureState,'current');assert.notEqual(view.receiptChainState,'complete');assert.equal(view.sourceState,'historical');
});


test('R5 native response authority: source removed after native final evidence cannot leave a verified response or cache proof',async()=>{
  const body=bodyFor(),root=fixtureRoot(body),file=path.join(root,'state/social-messages.json');let removed=false;
  const hooks=[{get text(){if(!removed){removed=true;fs.writeFileSync(file,JSON.stringify({version:1,chats:{[KEY]:[]}}));}return 'RESPOND: same';}}];
  const h=host({body,root,fresh:true,replyText:'RESPOND: same',extensionResults:hooks}),output=await h.request('/followup',body);
  assert.equal(output.text,'RESPOND: same');assert.notEqual(output.receiptCorrelation?.finalStatus,'verified');assert.equal(removed,true);assert.notEqual((await h.request('/followup',body)).receiptCorrelation?.finalStatus,'verified');
});

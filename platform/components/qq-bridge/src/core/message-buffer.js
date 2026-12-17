import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { buildConversationKey } from './conversation-key.js';
import { normalizeForwardedRecord, normalizeQuoteReply } from './wechat-events.js';

const HEX=/^[a-f0-9]{64}$/;
const CHAT=/^wechat:(private|group):([1-9]\d{0,15})$/;
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
function revocationEntry(entry){
  if(!entry||typeof entry.conversationKey!=='string'||!CHAT.test(entry.conversationKey)||
    !HEX.test(entry.subjectId??'')||!HEX.test(entry.sourceId??''))throw Error('invalid source revocation');
  return {conversationKey:entry.conversationKey,subjectId:entry.subjectId,sourceId:entry.sourceId};
}
function readRevocations(file){
  if(!fs.existsSync(file))return [];
  const data=JSON.parse(fs.readFileSync(file,'utf8'));
  if(data?.version!==1||!Array.isArray(data.entries))throw Error('invalid source revocation ledger');
  return data.entries.map(revocationEntry);
}
/** Called only after an authenticated authoritative revoke succeeds. No chat text is stored. */
export function recordSourceRevocation(bufferFile,entry){
  const target=revocationEntry(entry),file=bufferFile+'.revocations.json',entries=readRevocations(file);
  if(entries.some(item=>item.conversationKey===target.conversationKey&&item.subjectId===target.subjectId&&item.sourceId===target.sourceId))return;
  entries.push(target);fs.mkdirSync(path.dirname(file),{recursive:true});
  const temp=file+'.'+process.pid+'.'+crypto.randomUUID()+'.tmp';
  fs.writeFileSync(temp,JSON.stringify({version:1,entries}),{mode:0o600});
  fs.renameSync(temp,file);
}
/** Identity applies to all incoming raw rows, including rows ineligible for memory extraction. */
export function rawMessageSource(key,row){
  const chat=CHAT.exec(key??'');
  if(!chat||!row||row.outgoing)return null;
  const sender=String(row.sender_id??''),messageId=String(row.message_id??'');
  if(!sender||sender===String(row.self_id??'')||!messageId)return null;
  const subjectId=chat[1]==='group'?String(row.sender_key??'').toLowerCase():sender===chat[2]?hash('private\0'+key+'\0'+sender):'';
  return HEX.test(subjectId)?{subjectId,sourceId:hash(key+'\0'+subjectId+'\0'+messageId)}:null;
}

export function replyDeliveryParts(result,deliveryId) {
  const parts=result.decision==='RESPOND'?(result.textParts??[result.text]).map(text=>({text})):[];
  if(result.stickerId)parts.push({stickerId:result.stickerId});
  return parts.map((part,index)=>({...part,deliveryId:index===0?deliveryId:crypto.createHash('sha256').update(deliveryId+(part.stickerId?'\0sticker':'\0text-2')).digest('hex'),state:'queued'}));
}
function validReplyParts(item){
  if(item.parts===undefined)return true;
  const expected=replyDeliveryParts(item.result,item.deliveryId);
  return Array.isArray(item.parts)&&item.parts.length===expected.length&&item.parts.length<=3&&item.parts.every((part,index)=>{
    const target=expected[index];
    return part&&part.text===target.text&&part.stickerId===target.stickerId&&part.deliveryId===target.deliveryId&&
      ['queued','sending','submitted','confirmed','unconfirmed','failed','cancelled','expired'].includes(part.state)&&
      ['busyAttempts','receiptChecks'].every(name=>part[name]===undefined||Number.isSafeInteger(part[name])&&part[name]>=0&&part[name]<=10)&&
      ['retryAt','busyDeadline'].every(name=>part[name]===undefined||Number.isSafeInteger(part[name])&&part[name]>=0);
  })&&(item.deliveryNotice===undefined||typeof item.deliveryNotice==='string'&&item.deliveryNotice.length<=1000);
}
function validPendingRequest(item){
  return item&&Array.isArray(item.rowIds)&&item.rowIds.length>0&&item.rowIds.length<=20&&item.rowIds.every(id=>typeof id==='string'&&id.length>0&&id.length<=100)&&item.throughId===item.rowIds.at(-1)&&
    /^[a-f0-9]{64}$/.test(item.signature??'')&&typeof item.prompt==='string'&&item.prompt.length>0&&item.prompt.length<=18000&&
    item.metadata&&/^[a-f0-9]{64}$/.test(item.metadata.batchId??'')&&JSON.stringify(item.metadata.historyExcludeIds)===JSON.stringify(item.rowIds)&&
    [item.stickerRefs,item.annotationRefs].every(refs=>refs&&typeof refs==='object'&&!Array.isArray(refs)&&Object.keys(refs).length<=4&&Object.values(refs).every(id=>/^[a-f0-9]{64}$/.test(id)))&&Array.isArray(item.stickerChoices)&&item.stickerChoices.length<=3&&JSON.stringify(item).length<=100000;
}

/** Small persistent recent-message buffer. Corrupt files fail closed and are never overwritten. */
export class MessageBuffer {
  constructor(file, { maxPerChat = 300 } = {}) {
    this.file = file;
    this.maxPerChat = Math.min(1000, Math.max(10, Number(maxPerChat) || 300));
    this.chats = new Map();
    this.pendingReplies=new Map();
    this.mediaReplies=new Map();
    this.contextNotices=new Map();
    this.pendingRequests=new Map();
    this.sourceRevocations=new Map();
    this.revocationsDirty=false;
    if (fs.existsSync(file)) {
      const saved = JSON.parse(fs.readFileSync(file, 'utf8'));
      if (saved.version !== 1 || !saved.chats || typeof saved.chats !== 'object') throw new Error('invalid message buffer');
      for (const [key, rows] of Object.entries(saved.chats)) {
        if (!Array.isArray(rows)) throw new Error(`invalid message buffer chat ${key}`);
        this.chats.set(key, rows.slice(-this.maxPerChat).map((row) => ({ ...row, id: row.id ?? crypto.randomUUID() })));
      }
      for(const [key,item] of Object.entries(saved.pendingReplies??{})){
        if(!item||!/^[a-f0-9]{64}$/.test(item.deliveryId??'')||typeof item.throughId!=='string'||
          !['RESPOND','STICKER'].includes(item.result?.decision)||
          item.result.decision==='RESPOND'&&(typeof item.result.text!=='string'||!item.result.text.trim()||item.result.text.length>(item.message?.work_mode==='assistant'?12000:1200))||
          item.result.textParts!==undefined&&(!Array.isArray(item.result.textParts)||item.result.textParts.length!==2||item.result.textParts.some(part=>typeof part!=='string'||!part.trim())||item.result.textParts.join('\n\n')!==item.result.text)||
          item.result.decision==='STICKER'&&!/^[a-f0-9]{64}$/.test(item.result.stickerId??'')||!item.message||
          item.result.stickerId!==undefined&&!/^[a-f0-9]{64}$/.test(item.result.stickerId)||!validReplyParts(item)||
          buildConversationKey(item.message.platform,item.message.kind,item.message.conversation_id)!==key)throw Error('invalid reply outbox');
        this.pendingReplies.set(key,item);
      }
      for(const [key,item] of Object.entries(saved.contextNotices??{})){
        if(!item||typeof item.id!=='string'||typeof item.text!=='string'||item.text.length>1000)throw Error('invalid context notice');
        this.contextNotices.set(key,item);
      }
      for(const [key,item]of Object.entries(saved.pendingRequests??{})){
        if(!this.chats.has(key)||!validPendingRequest(item))throw Error('invalid pending model request');
        this.pendingRequests.set(key,item);
      }
      for(const [id,item] of Object.entries(saved.mediaReplies??{})){
        if(!/^[a-f0-9]{64}$/.test(id)||item?.part?.deliveryId!==id||!/^[a-f0-9]{64}$/.test(item.part.stickerId??'')||
          !['queued','sending','submitted'].includes(item.part.state)||!item.message||
          buildConversationKey(item.message.platform,item.message.kind,item.message.conversation_id)!==item.key||
          !['createdAt','expiresAt'].every(name=>Number.isSafeInteger(item[name])&&item[name]>=0)||item.expiresAt<item.createdAt||item.expiresAt-item.createdAt>60000||
          ['busyAttempts','receiptChecks'].some(name=>item.part[name]!==undefined&&(!Number.isSafeInteger(item.part[name])||item.part[name]<0||item.part[name]>10)))throw Error('invalid media outbox');
        this.mediaReplies.set(id,item);
      }
      if(this.mediaReplies.size>64)throw Error('media outbox limit');
      if(saved.sourceRevocations!==undefined&&!Array.isArray(saved.sourceRevocations))throw Error('invalid source revocations');
      for(const entry of saved.sourceRevocations??[])this.#applyRevocation(revocationEntry(entry),false);
    }
    const changed=this.refreshRevocations();
    for(const key of this.sourceRevocations.keys()){
      const revision=this.sourceRevision(key);
      for(const cache of [this.pendingRequests,this.pendingReplies])if(cache.has(key)&&cache.get(key).sourceRevision!==revision)cache.delete(key);
      for(const [id,item]of this.mediaReplies)if(item.key===key&&item.sourceRevision!==revision)this.mediaReplies.delete(id);
    }
    if(changed)this.#save();
  }

  #applyRevocation(entry,invalidate=true){
    const {conversationKey:key,subjectId,sourceId}=entry;
    const entries=this.sourceRevocations.get(key)??new Map();
    if(entries.get(sourceId)===subjectId)return false;
    if(entries.has(sourceId))throw Error('conflicting source revocation');
    entries.set(sourceId,subjectId);this.sourceRevocations.set(key,entries);
    const oldRows=this.chats.get(key)??[];
    const rows=oldRows.filter(row=>{
      const source=rawMessageSource(key,row);return !source||source.subjectId!==subjectId||source.sourceId!==sourceId;
    });this.chats.set(key,rows);
    if(invalidate||rows.length!==oldRows.length)this.revocationsDirty=true;
    // Prompts and queued replies can contain the source as context; discard the whole cache.
    if(invalidate)this.invalidateSourceCaches(key,false);
    return true;
  }
  refreshRevocations(){
    let changed=false;for(const entry of readRevocations(this.file+'.revocations.json'))changed=this.#applyRevocation(entry)||changed;
    return changed;
  }
  syncRevocations(){this.refreshRevocations();if(this.revocationsDirty)this.#save();}
  invalidateSourceCaches(key,save=true){
    this.pendingRequests.delete(key);this.pendingReplies.delete(key);this.contextNotices.delete(key);
    for(const [id,item]of this.mediaReplies)if(item.key===key)this.mediaReplies.delete(id);
    if(save)this.#save();
  }
  revokeSource(entry){this.#applyRevocation(revocationEntry(entry));this.#save();}
  sourceRevision(key){this.refreshRevocations();return hash(JSON.stringify([...(this.sourceRevocations.get(key)??[])].sort()));}
  isRevoked(key,source){this.refreshRevocations();return !!source&&this.sourceRevocations.get(key)?.get(source.sourceId)===source.subjectId;}
  acceptsRevision(key,revision){return revision===this.sourceRevision(key);}
  #stale(key,item){return item.sourceRevision!==undefined&&!this.acceptsRevision(key,item.sourceRevision);}

  append(message, { outgoing = false } = {}) {
    const key = buildConversationKey(message.platform, message.kind, message.conversation_id);
    this.refreshRevocations();
    if(!outgoing&&this.isRevoked(key,rawMessageSource(key,message)))return null;
    if(!outgoing){const existing=this.findIncoming(message);if(existing)return existing;}
    const row = { id: crypto.randomUUID(), platform: message.platform, kind: message.kind,
      conversation_id: String(message.conversation_id), sender_id: String(message.sender_id ?? ''),
      conversation_name: String(message.conversation_name ?? message.conversation_id),
      sender_name: String(message.sender_name ?? ''), message_id: String(message.message_id ?? ''),
      ...(!outgoing&&message.kind==='group'&&/^[a-f0-9]{64}$/.test(message.sender_key??'')?{sender_key:message.sender_key}:{}),
      ...(typeof message.sender_wxid==='string'?{sender_wxid:message.sender_wxid}:{}),
      self_id:String(message.self_id??''),...(message.work_mode?{work_mode:message.work_mode}:{}),
      text: String(message.text ?? '').slice(0, 4000), timestamp: Number(message.timestamp) || Date.now() / 1000,
      images: outgoing ? [] : (message.images ?? []).filter(image => /^[a-f0-9]{64}$/.test(image?.id ?? '')).slice(0,4),
      files:outgoing?[]:(message.files??[]).filter(file=>/^[a-f0-9]{64}$/.test(file?.id??'')&&typeof file.name==='string'&&file.name.length<=180&&Number.isSafeInteger(file.size)&&file.size>=0&&file.size<=50*1024*1024).slice(0,3),
      direct_mention: Boolean(message.direct_mention), outgoing, processed: outgoing };
    if(!outgoing && message.interaction==='pat')row.interaction='pat';
    const record=!outgoing && normalizeForwardedRecord(message.forwardedRecord);
    if(record)row.forwardedRecord=record;
    const quoteReply=!outgoing && normalizeQuoteReply(message.quoteReply);
    if(quoteReply)row.quoteReply=quoteReply;
    const rows = this.chats.get(key) ?? [];
    rows.push(row);
    if (rows.length > this.maxPerChat) rows.splice(0, rows.length - this.maxPerChat);
    this.chats.set(key, rows);
    this.#save();
    return row;
  }

  findIncoming(message){
    this.refreshRevocations();
    if(!message.message_id)return null;
    const key=buildConversationKey(message.platform,message.kind,message.conversation_id);
    return (this.chats.get(key)??[]).find(row=>!row.outgoing&&row.message_id===String(message.message_id)&&
      row.sender_id===String(message.sender_id??'')&&row.text===String(message.text??'').slice(0,4000))??null;
  }
  rememberReply(key,item){
    this.refreshRevocations();if(this.#stale(key,item))return false;
    const message=item.message;
    this.pendingRequests.delete(key);
    this.pendingReplies.set(key,{...item,message:{platform:message.platform,kind:message.kind,conversation_id:String(message.conversation_id),
      conversation_name:String(message.conversation_name??''),self_id:String(message.self_id??''),sender_id:String(message.sender_id??''),sender_name:String(message.sender_name??''),...(message.work_mode?{work_mode:message.work_mode}:{})}});
    this.#save();
  }
  forgetReply(key){this.pendingReplies.delete(key);this.#save();}
  rememberRequest(key,item){this.refreshRevocations();if(this.#stale(key,item))return false;if(!validPendingRequest(item))throw Error('invalid pending model request');this.pendingRequests.set(key,structuredClone(item));this.#save();}
  forgetRequest(key){this.pendingRequests.delete(key);this.#save();}
  saveMedia(){this.#save();}
  setContextNotice(key,item){this.contextNotices.set(key,item);this.#save();}
  recordReplyPart(key,item,outgoing){
    this.refreshRevocations();if(this.#stale(key,item))return false;
    const rows=this.chats.get(key)??[];
    const existing=rows.find(row=>row.outgoing&&row.delivery_id===item.deliveryId);
    if(outgoing&&existing?.delivery_status==='unconfirmed'&&outgoing.delivery_status==='confirmed'){
      existing.delivery_status='confirmed';existing.text=String(outgoing.text).slice(0,4000);
    }
    if(outgoing&&!existing){
      rows.push({id:crypto.randomUUID(),platform:outgoing.platform,kind:outgoing.kind,conversation_id:String(outgoing.conversation_id),
        conversation_name:String(outgoing.conversation_name??''),sender_id:String(outgoing.sender_id??''),sender_name:'AI',
        message_id:'out-'+item.deliveryId,text:String(outgoing.text).slice(0,4000),timestamp:outgoing.timestamp,
        images:[],direct_mention:false,outgoing:true,processed:true,delivery_id:item.deliveryId,delivery_status:outgoing.delivery_status,proactive:outgoing.proactive===true,...(outgoing.work_mode?{work_mode:outgoing.work_mode}:{}),
        ...(/^[a-f0-9]{64}$/.test(outgoing.sticker_id??'')?{sticker_id:outgoing.sticker_id}:{})});
    }
    if(rows.length>this.maxPerChat)rows.splice(0,rows.length-this.maxPerChat);
    this.chats.set(key,rows);this.#save();
  }
  completeReply(key,item,outgoing){
    this.refreshRevocations();if(this.#stale(key,item))return false;
    if(outgoing)this.recordReplyPart(key,item,outgoing);
    const rows=this.chats.get(key)??[];
    const through=rows.find(row=>row.id===item.throughId);if(through)for(const row of rows){if((row.work_mode??'social')===(through.work_mode??'social'))row.processed=true;if(row.id===item.throughId)break;}
    if(rows.length>this.maxPerChat)rows.splice(0,rows.length-this.maxPerChat);
    this.chats.set(key,rows);this.pendingReplies.delete(key);
    if(item.noticeId&&this.contextNotices.get(key)?.id===item.noticeId)this.contextNotices.delete(key);
    this.#save();
  }

  recent(key, limit = 50) { this.refreshRevocations();return (this.chats.get(key) ?? []).slice(-Math.min(this.maxPerChat, Math.max(1, Number(limit) || 50))); }
  keys() { this.refreshRevocations();return [...this.chats.keys()]; }
  unread(key, limit = 50) { return this.recent(key, this.maxPerChat).filter((row) => !row.processed).slice(0, limit); }
  markProcessed(key, throughId = null, noticeId = null) {
    const rows = this.chats.get(key) ?? [];
    if (throughId && !rows.some((row) => row.id === throughId)) return;
    const through=throughId?rows.find(row=>row.id===throughId):null;
    for (const row of rows) {
      if(!through||(row.work_mode??'social')===(through.work_mode??'social'))row.processed = true;
      if (throughId && row.id === throughId) break;
    }
    if(noticeId&&this.contextNotices.get(key)?.id===noticeId)this.contextNotices.delete(key);
    this.pendingRequests.delete(key);
    this.#save();
  }

  #save() {
    this.refreshRevocations();
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    const chats = Object.fromEntries(this.chats);
    const temp = `${this.file}.${process.pid}.tmp`;
    const sourceRevocations=[...this.sourceRevocations].flatMap(([conversationKey,entries])=>[...entries].map(([sourceId,subjectId])=>({conversationKey,subjectId,sourceId})));
    fs.writeFileSync(temp, JSON.stringify({ version: 1, chats,sourceRevocations,pendingReplies:Object.fromEntries(this.pendingReplies),mediaReplies:Object.fromEntries(this.mediaReplies),contextNotices:Object.fromEntries(this.contextNotices),pendingRequests:Object.fromEntries(this.pendingRequests) }), { mode: 0o600 });
    const deadline=process.hrtime.bigint()+100_000_000n;
    for(;;)try{fs.renameSync(temp,this.file);break;}catch(error){
      // Same atomic write, no message resend or new locking protocol. Preserve
      // the old path unless the existing receipt reader is explicitly active.
      let active=false;try{active=this.receiptReadGuard?.()===true;}catch{}
      if(!active||process.platform!=='win32'||!['EPERM','EACCES','EBUSY'].includes(error.code)||process.hrtime.bigint()>=deadline)throw error;
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,1);
    }
    this.revocationsDirty=false;
  }
}

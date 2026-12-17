import {EventEmitter} from 'node:events';
import {memoryObservations} from '../../../../../core/memory/SourceEvidence.mjs';
import {receiptWindowFromRef,validateHostReceiptProof,hostReceiptId,receiptWindowMatchesRows} from '../../../../packages/dsh-social-bridge-plugin/receipt-correlation-contract.mjs';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {Worker, isMainThread, parentPort, workerData, threadId} from 'node:worker_threads';

const ROOT = path.resolve(import.meta.dirname, '../../../../..');
const RETENTION = 30 * 24 * 60 * 60 * 1000;
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) ? value : null;
const uuid = value => typeof value === 'string' && /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(value) ? value : null;
const opaque = value => uuid(value) ?? (typeof value === 'string' && /^[a-f0-9]{24,64}$/i.test(value) ? value : null);
const messageId = value => (typeof value === 'string' || Number.isSafeInteger(value)) && /^[1-9][0-9]{0,19}$/.test(String(value)) ? String(value) : null;
const digest = value => crypto.createHash('sha256').update(value).digest('hex');
const ownerId=!isMainThread&&workerData?.kind==='receipt-correlation-v1'&&uuid(workerData.ownerId)?workerData.ownerId:crypto.randomUUID();
const workerLifetimes=new Map(),nativeOn=EventEmitter.prototype.on,nativeTerminate=Worker.prototype.terminate,nativeThreadId=Object.getOwnPropertyDescriptor(Worker.prototype,'threadId').get;
function refreshOwners(entries){
  if(!Array.isArray(entries)||entries.length>256||entries.some(entry=>!uuid(entry?.ownerId)||entry.pid!==process.pid||!(entry.life instanceof SharedArrayBuffer)||entry.life.byteLength!==8))return false;
  knownOwners.clear();for(const entry of entries)knownOwners.set(entry.ownerId,entry);return true;
}
const knownOwners=new Map((!isMainThread&&Array.isArray(workerData?.knownOwners)?workerData.knownOwners:[]).filter(entry=>uuid(entry.ownerId)&&entry.life instanceof SharedArrayBuffer).map(entry=>[entry.ownerId,entry]));
// Bind the genuine executing thread before it can create an ownership artifact.
// Only the parent may later mark this shared slot terminal.
if(!isMainThread&&knownOwners.get(ownerId)?.pid===process.pid){
  const life=new Int32Array(knownOwners.get(ownerId).life);Atomics.compareExchange(life,1,0,threadId);
}
const publishedResidue=new Map(),activeWrites=new Set();
let internalWorkerDispatch=false;
function validatedIntent(intent){
  const keys=intent?.version===3?['commitId','ownerId','ownerPid','ownerThreadId','state','version']:intent?.version===2?['commitId','ownerPid','state','version']:['commitId','state','version'];
  if(!intent||![1,2,3].includes(intent.version)||!uuid(intent.commitId)||intent.state!=='writing'||JSON.stringify(Object.keys(intent).sort())!==JSON.stringify(keys)||intent.version>=2&&(!Number.isSafeInteger(intent.ownerPid)||intent.ownerPid<1||intent.ownerPid>2147483647)||intent.version===3&&(!uuid(intent.ownerId)||!Number.isSafeInteger(intent.ownerThreadId)||intent.ownerThreadId<0))throw Error('invalid_record');
  return intent;
}
function referencedOwners(file){
  try{
    const refs=new Set(),lock=file+'.lock',directory=file+'.recovery';
    if(fs.existsSync(path.dirname(file))){const directory=fs.lstatSync(path.dirname(file));if(!directory.isDirectory()||directory.isSymbolicLink())return null;}
    if(fs.existsSync(lock)){const stat=fs.lstatSync(lock);if(!stat.isFile()||stat.isSymbolicLink()||stat.size>512)return null;const intent=validatedIntent(JSON.parse(fs.readFileSync(lock,'utf8')));if(intent.version===3)refs.add(intent.ownerId);}
    if(fs.existsSync(directory)){const stat=fs.lstatSync(directory);if(!stat.isDirectory()||stat.isSymbolicLink())return null;}
    if(fs.existsSync(directory))for(const name of fs.readdirSync(directory)){
      const parts=name.split('.'),expected=parts[0]==='choosing'?4:parts[0]==='ticket'?5:0;
      if(parts.length===expected&&uuid(parts.at(-2)))refs.add(parts.at(-2));
      else if(!((parts[0]==='choosing'&&parts.length===3)||(parts[0]==='ticket'&&parts.length===4)))return null;
    }
    return [...refs];
  }catch{return null;}
}
const recoveryResidue = new Set(); // only markers whose local owner already left its critical section
const states = new Set(['queued', 'sending', 'accepted', 'unknown', 'unconfirmed', 'not_submitted', 'failed', 'cancelled', 'expired', 'confirmed']);

export function receiptScope(key, message) {
  const account = typeof message?.self_id === 'string' || Number.isSafeInteger(message?.self_id) ? String(message.self_id) : '';
  return {
    accountRef: /^[a-zA-Z0-9_@.-]{1,128}$/.test(account) ? digest('account\0' + account) : null,
    chatRef: typeof key === 'string' && /^wechat:(?:private|group):[a-zA-Z0-9_@.-]{1,128}$/.test(key) ? digest('chat\0' + key) : null,
  };
}

// This projection never serializes the adapter result, its errors, or its body.
export function deliveryEvidence(delivery) {
  const none=state=>({state,receiptKind:null,transportMessageLocalId:null});
  const response=delivery?.response,dataCandidates=[response?.data,delivery?.data].filter(value=>value&&typeof value==='object');
  const packets=[delivery,response,...dataCandidates].filter(value=>value&&typeof value==='object');
  const reported=packets.map(value=>value.delivered).filter(value=>value!==undefined);
  if(reported.includes('unconfirmed')||packets.some(value=>value.state==='unconfirmed'))return none('unconfirmed');
  if(reported.some(value=>value!=='database-confirmed'))return none('unknown');
  if(packets.some(value=>value.accepted===false||value.attempted===false||value.rejected===true||value.cancelled===true||value.failed===true||
     value.status!==undefined&&value.status!=='ok'||value.retcode!==undefined&&value.retcode!==0||value.state!==undefined&&value.state!=='confirmed'))return none('unknown');
  if(dataCandidates.length===2&&['receipt','message_id','media_type'].some(key=>dataCandidates[0][key]!==undefined&&dataCandidates[1][key]!==undefined&&String(dataCandidates[0][key])!==String(dataCandidates[1][key])))return none('unknown');
  const data = delivery?.response?.data ?? delivery?.data;
  const id = messageId(data?.message_id);
  const verified = data?.receipt === 'wechat-server-id' && id &&
    (delivery?.delivered === 'database-confirmed' || data?.media_type === 'wechat-sticker');
  if (verified) return {state:'confirmed', receiptKind:'wechat-server-id', transportMessageLocalId:id};
  if (delivery?.accepted === true) return {state:'accepted', receiptKind:null, transportMessageLocalId:null};
  return {state:'unknown', receiptKind:null, transportMessageLocalId:null};
}

function aggregate(parts,decision='unknown') {
  if (!parts.length) return decision==='silent'?'not_required':'unknown';
  if (parts.every(part => part.state === 'confirmed')) return 'confirmed';
  if (parts.some(part => part.state === 'confirmed')) return 'partial';
  return 'unknown';
}

export function completeReceiptChain(record){
  // Ledger validation already binds IDs/scope; this gate additionally requires
  // a successful, verified host terminal decision before claiming completion.
  const proof=record?.hostProof,parts=record?.parts;
  if(record?.conflict||record?.linkStatus!=='known'||proof?.version!==2||proof.status!=='completed'||proof.finalStatus!=='verified'||!Array.isArray(parts))return false;
  if(proof.decision==='silent')return record.decision==='silent'&&parts.length===0&&record.deliveryState==='not_required';
  return proof.decision==='reply'&&record.decision==='reply'&&parts.length>0&&record.deliveryState==='confirmed'&&parts.every(part=>part.state==='confirmed');
}

function projectBatch(input, now, previousWindowStartedAt) {
  const sources=Array.isArray(input.sources)?input.sources:[],rows=Array.isArray(input.rowIds)?input.rowIds:[],parts=Array.isArray(input.parts)?input.parts:[];
  if(!hex(input.batchId)||!hex(input.accountRef)||!hex(input.chatRef))throw Error('missing_scope_or_batch');
  const windowStartedAt=input.windowStartedAt??input.receiptWindow?.windowStartedAt??previousWindowStartedAt;
  if(Number.isSafeInteger(windowStartedAt)&&now>=windowStartedAt+RETENTION)throw Error('expired_window');
  const window=receiptWindowFromRef(input.chatRef,{rowIds:rows,throughId:input.throughId,sources,windowStartedAt},now);
  if(!window||parts.length>3||input.receiptWindow&&input.receiptWindow.windowId!==window.windowId)throw Error('invalid_record');
  const cleanParts=parts.map((part,index)=>({deliveryId:hex(part?.deliveryId),index,kind:part?.kind==='sticker'?'sticker':part?.kind==='text'?'text':null,state:'queued',receiptKind:null,transportMessageLocalId:null}));
  if(cleanParts.some(part=>!part.deliveryId||!part.kind)||new Set(cleanParts.map(part=>part.deliveryId)).size!==parts.length)throw Error('invalid_record');
  const requestBatchId=hex(input.requestBatchId??input.hostProof?.requestBatchId);
  const proof=validateHostReceiptProof(input.hostProof,{window,batchId:requestBatchId});
  if(parts.length&&proof?.decision==='silent')throw Error('association_conflict');
  const decision=parts.length?'reply':proof?.status==='completed'&&proof.decision==='silent'?'silent':'unknown';
  return {version:2,batchId:input.batchId,accountRef:input.accountRef,chatRef:input.chatRef,rowIds:window.rowIds,throughId:window.throughId,sources:window.sources,
    windowId:window.windowId,windowStartedAt,requestBatchId,sessionId:proof?.sessionId??hostReceiptId(input.sessionId),turnId:proof?.turnId??null,hostProof:proof,
    linkStatus:proof&&(proof.status!=='completed'||proof.finalStatus==='verified')?'known':'unknown',decision,parts:cleanParts,deliveryState:aggregate(cleanParts,decision),conflict:false,
    createdAt:now,updatedAt:now,expiresAt:Math.min(now,windowStartedAt)+RETENTION};
}

function upgradeRecord(value){
  if(value?.version===2&&value.hostProof?.version===1){
    const keys=['decision','finalStatus','requestBatchId','sessionId','status','turnId','version','windowId','windowStartedAt'].sort();
    if(JSON.stringify(Object.keys(value.hostProof).sort())!==JSON.stringify(keys))throw Error('invalid_record');
    const decision=value.parts?.length?'reply':'unknown',hostProof={...value.hostProof,version:2,finalStatus:'unknown',decision:'unknown'};
    return {...value,hostProof,decision,linkStatus:value.conflict?'unknown':hostProof.status==='completed'?'unknown':value.linkStatus,deliveryState:value.conflict?'unknown':aggregate(value.parts,decision)};
  }
  if(value?.version!==1||'windowId' in value)return value;
  const oldKeys=['version','batchId','accountRef','chatRef','rowIds','throughId','sources','requestBatchId','sessionId','turnId','linkStatus','decision','parts','deliveryState','conflict','createdAt','updatedAt','expiresAt'].sort();
  if(JSON.stringify(Object.keys(value).sort())!==JSON.stringify(oldKeys)||value.turnId!==null||value.linkStatus!=='unknown')throw Error('invalid_record');
  const window=receiptWindowFromRef(value.chatRef,{rowIds:value.rowIds,throughId:value.throughId,sources:value.sources,windowStartedAt:value.createdAt},value.createdAt);
  if(!window)throw Error('invalid_record');
  return {...value,version:2,windowId:window.windowId,windowStartedAt:value.createdAt,hostProof:null};
}

function validateRecord(value,batchId){
  if(!value||value.version!==2||value.batchId!==batchId||!['known','unknown'].includes(value.linkStatus)||!['reply','silent','unknown'].includes(value.decision)||typeof value.conflict!=='boolean'||
     !['createdAt','updatedAt','expiresAt','windowStartedAt'].every(key=>Number.isSafeInteger(value[key])&&value[key]>0)||value.expiresAt!==Math.min(value.createdAt,value.windowStartedAt)+RETENTION||value.updatedAt<value.createdAt||value.updatedAt>value.expiresAt)throw Error('invalid_record');
  const shape=projectBatch(value,value.createdAt);
  if(JSON.stringify(Object.keys(value).sort())!==JSON.stringify(Object.keys(shape).sort()))throw Error('invalid_record');
  for(const key of ['rowIds','throughId','sources','windowId','windowStartedAt','sessionId','turnId','requestBatchId','hostProof','decision'])if(JSON.stringify(value[key])!==JSON.stringify(shape[key]))throw Error('invalid_record');
  if(value.linkStatus!==(value.conflict?'unknown':shape.linkStatus)||value.parts.length!==shape.parts.length)throw Error('invalid_record');
  value.parts.forEach((part,index)=>{const base=shape.parts[index];
    if(JSON.stringify(Object.keys(part).sort())!==JSON.stringify(Object.keys(base).sort())||part.deliveryId!==base.deliveryId||part.index!==index||part.kind!==base.kind||!states.has(part.state)||
       (part.state==='confirmed'?part.receiptKind!=='wechat-server-id'||!messageId(part.transportMessageLocalId):part.receiptKind!==null||part.transportMessageLocalId!==null))throw Error('invalid_record');
  });
  if(value.deliveryState!==(value.conflict?'unknown':aggregate(value.parts,value.decision))||value.conflict&&value.parts.some(part=>part.state!=='unknown'))throw Error('invalid_record');
  return value;
}

function readJson(file,limit){
  const stat=fs.lstatSync(file);if(!stat.isFile()||stat.isSymbolicLink()||stat.size>limit)throw Error('invalid_record');
  return JSON.parse(fs.readFileSync(file,'utf8').replace(/^\uFEFF/,''));
}
function checkedRoot(root){
  if(typeof root!=='string'||!path.isAbsolute(root))throw Error('invalid_record');
  for(const folder of [root,path.join(root,'state'),path.join(root,'state','receipt-correlation')])if(fs.existsSync(folder)){
    const stat=fs.lstatSync(folder);if(!stat.isDirectory()||stat.isSymbolicLink())throw Error('invalid_record');
  }
}
function sourceSignature(root,record,now){
    let saved;
    try{checkedRoot(root);saved=readJson(path.join(root,'state','social-messages.json'),16*1024*1024);}
    catch{throw Error('source_unavailable');}
    if(saved?.version!==1||!saved.chats||typeof saved.chats!=='object'||Array.isArray(saved.chats))throw Error('source_unavailable');
    const keys=Object.keys(saved.chats).filter(key=>receiptScope(key,{self_id:'scope-check'}).chatRef===record.chatRef);
    if(keys.length!==1)throw Error('source_mismatch');
    const key=keys[0],rows=saved.chats[key];
    if(!receiptWindowMatchesRows(key,{rowIds:record.rowIds,throughId:record.throughId,sources:record.sources,windowStartedAt:record.windowStartedAt,windowId:record.windowId},rows,now))throw Error('source_mismatch');
    const selected=record.rowIds.map(id=>rows.find(row=>row.id===id));
    if(selected.some(row=>receiptScope(key,row).accountRef!==record.accountRef))throw Error('source_mismatch');
    // Explicit row timestamps were checked above: SourceEvidence's fallback to
    // Date.now() is never reached and cannot create a new original source clock.
    const refs=memoryObservations(key,selected).map(({sourceId,subjectId})=>({sourceId,subjectId}));
    if(JSON.stringify(refs)!==JSON.stringify(record.sources))throw Error('source_mismatch');
    // Ignore processing flags/unrelated appended rows; bind all source inputs,
    // not just the caller's hash. This digest is transient and never persisted.
    return digest(JSON.stringify([key,selected.map(({processed,...row})=>row)]));
}

/** Authority is as-of the atomic source read, fenced by one unchanged ledger
 * commit+record across that read. It is not a lease on future source existence. */
export function receiptSourceFence({root,record,batchId=record?.batchId,accountRef=record?.accountRef,chatRef=record?.chatRef,windowId=record?.windowId,sourceRecordVersion,now=Date.now()}={}){
  let unavailable={sourceState:'unknown',sourceVersion:null,sourceRecordVersion:null,sourceCommitId:null,sourceCheckedAt:null,authority:'no_current_source_authority'};
  try{
    checkedRoot(root);if(!hex(batchId)||!hex(accountRef)||!hex(chatRef)||!hex(windowId))return unavailable;
    const file=path.join(root,'state','receipt-correlation','associations.json'),first=readJson(file,16*1024*1024);
    if(first.version!==1||!uuid(first.commitId)||!first.batches)return unavailable;
    const current=validateRecord(upgradeRecord(first.batches[batchId]),batchId);
    const version=digest(JSON.stringify(current));
    if(current.accountRef!==accountRef||current.chatRef!==chatRef||current.windowId!==windowId)return unavailable;
    unavailable={...unavailable,sourceState:'historical',authority:'historical_snapshot_only'};
    if(current.expiresAt<=now||current.conflict||record&&JSON.stringify(current)!==JSON.stringify(record)||sourceRecordVersion&&sourceRecordVersion!==version)return unavailable;
    const checkLock=()=>{try{if(validatedIntent(readJson(file+'.lock',512)).commitId!==first.commitId)throw Error('write_locked');}catch(error){if(error.code!=='ENOENT')throw error;}};
    checkLock();const sourceVersion=sourceSignature(root,current,now),sourceCheckedAt=Date.now();
    const second=readJson(file,16*1024*1024);
    if(second.commitId!==first.commitId||JSON.stringify(second.batches?.[batchId])!==JSON.stringify(first.batches[batchId]))return unavailable;
    checkLock();
    return {sourceState:'current',sourceVersion,sourceRecordVersion:version,sourceCommitId:first.commitId,sourceCheckedAt,authority:'source_bound_snapshot'};
  }catch{return unavailable;}
}

/** One atomic ID-only ledger. It never sends, retries, or supplies prompt facts. */
export class ReceiptCorrelation {
  #enabled;
  #status;
  #timer;
  constructor({enabled=false, root=ROOT, now=()=>Date.now()}={}) {
    this.#enabled=enabled===true;
    this.root=typeof root==='string'&&path.isAbsolute(root)?path.resolve(root):null;
    this.directory=this.root?path.join(this.root,'state','receipt-correlation'):null;
    this.file=this.directory?path.join(this.directory,'associations.json'):null;
    this.now=now;
    this.#status={recorded:false,status:this.#enabled?'idle':'disabled',code:null};
    if(this.#enabled)this.pruneExpired();
  }
  get enabled(){return this.#enabled;}
  get status(){return {...this.#status};}
  disable(){this.#enabled=false;clearTimeout(this.#timer);this.#status={recorded:false,status:'disabled',code:null};}
  #run(action){
    if(!this.#enabled)return {recorded:false,status:'disabled',code:null};
    try{
      if(!this.directory)throw Error('storage_unavailable');
      const result=action();this.#status={recorded:result.recorded===true,status:result.status,code:result.code??null};return result.record&&!internalWorkerDispatch?{...result,...receiptSourceFence({root:this.root,record:result.record,now:this.now()})}:result;
    }catch(error){
      const code=['invalid_record','missing_scope_or_batch','association_conflict','receipt_conflict','write_locked','recovery_required','expired_window','source_unavailable','source_mismatch','source_changed'].includes(error?.message)?error.message:'storage_unavailable';
      return this.#status={recorded:false,status:'error',code};
    }
  }
  #checkPath(){
    for(const folder of [this.root,path.join(this.root,'state'),this.directory]){
      if(fs.existsSync(folder)&&(!fs.lstatSync(folder).isDirectory()||fs.lstatSync(folder).isSymbolicLink()))throw Error('invalid_record');
    }
  }
  #readJson(file,limit){
    if(!fs.lstatSync(file).isFile()||fs.lstatSync(file).isSymbolicLink()||fs.statSync(file).size>limit)throw Error('invalid_record');
    return JSON.parse(fs.readFileSync(file,'utf8').replace(/^\uFEFF/,''));
  }
  #load(){
    this.#checkPath();
    let ledger={version:1,commitId:null,batches:{}};
    if(fs.existsSync(this.file)){
      ledger=this.#readJson(this.file,16*1024*1024);
      if(!ledger||ledger.version!==1||!uuid(ledger.commitId)||!ledger.batches||Array.isArray(ledger.batches)||typeof ledger.batches!=='object'||JSON.stringify(Object.keys(ledger).sort())!==JSON.stringify(['batches','commitId','version']))throw Error('invalid_record');
      for(const [id,value]of Object.entries(ledger.batches)){if(!hex(id))throw Error('invalid_record');ledger.batches[id]=validateRecord(upgradeRecord(value),id);}
    }
    const lock=this.file+'.lock';
    if(fs.existsSync(lock)){
      const intent=this.#readJson(lock,512);
      this.#validateIntent(intent);
      // A published matching commit is readable after a crash. An unfinished
      // intent is not repaired or replayed automatically, even after restart.
      if(intent.commitId!==ledger.commitId)throw Error('recovery_required');
    }
    return ledger;
  }
  #validateIntent(intent){return validatedIntent(intent);}
  #ownerDead(pid,token=null,ownerThreadId=null){
    try{process.kill(pid,0);}catch(error){if(error.code==='ESRCH')return true;return false;}
    const key=process.platform==='win32'?path.resolve(this.root).toLowerCase():path.resolve(this.root);
    const entry=knownOwners.get(token)??workerLifetimes.get(key)?.get(token);if(!entry||entry.pid!==pid)return false;
    const life=new Int32Array(entry.life);
    return Atomics.load(life,0)===2&&Atomics.load(life,1)>0&&(ownerThreadId===null||ownerThreadId===Atomics.load(life,1));
  }
  #canReclaim(intent){
    return this.#ownerDead(intent.ownerPid,intent.ownerId,intent.ownerThreadId)||intent.version===3&&intent.ownerId===ownerId&&intent.ownerThreadId===threadId&&!activeWrites.has(this.file)&&publishedResidue.get(this.file)===intent.commitId;
  }
  #rename(source,destination){
    // Local Windows readers can transiently deny replacement. Retry only those
    // OS contention errors, bounded by monotonic time; other failures stay hard.
    const deadline=process.hrtime.bigint()+100_000_000n,waitWord=new Int32Array(new SharedArrayBuffer(4));
    for(;;)try{return fs.renameSync(source,destination);}catch(error){
      if(process.platform!=='win32'||!['EPERM','EACCES','EBUSY'].includes(error.code)||process.hrtime.bigint()>=deadline)throw error;
      Atomics.wait(waitWord,0,0,1);
    }
  }
  #unlinkMarker(file){
    const deadline=process.hrtime.bigint()+100_000_000n,waitWord=new Int32Array(new SharedArrayBuffer(4));
    for(;;)try{return fs.unlinkSync(file);}catch(error){
      if(error.code==='ENOENT')return;
      if(process.platform!=='win32'||!['EPERM','EACCES','EBUSY'].includes(error.code)||process.hrtime.bigint()>=deadline)throw error;
      Atomics.wait(waitWord,0,0,1);
    }
  }
  #withRecoveryGuard(action){
    // A finite bakery namespace, not a chain of guards for abandoned guards.
    // Every marker has a unique, never-reused pathname. Only a proven dead PID's
    // own marker may be removed, so competing cleaners cannot delete a new owner.
    const directory=this.file+'.recovery',nonce=crypto.randomUUID();
    try{fs.mkdirSync(directory,{mode:0o700});}catch(error){if(error.code!=='EEXIST')throw error;}
    const stat=fs.lstatSync(directory);if(!stat.isDirectory()||stat.isSymbolicLink())throw Error('invalid_record');
    for(const file of recoveryResidue)if(path.dirname(file)===directory){this.#unlinkMarker(file);recoveryResidue.delete(file);}
    const choosing=path.join(directory,`choosing.${process.pid}.${ownerId}.${nonce}`),owned=new Set();let ticket;
    const scan=kind=>{
      const names=fs.readdirSync(directory);
      const entries=[];
      for(const name of names){
        const fields=name.split('.'),kindName=fields[0],legacy=kindName==='choosing'?fields.length===3:kindName==='ticket'?fields.length===4:false;
        if(!['choosing','ticket'].includes(kindName)||!legacy&&fields.length!==(kindName==='choosing'?4:5))throw Error('recovery_required');
        const number=kindName==='ticket'?Number(fields[1]):null,pid=Number(fields[kindName==='ticket'?2:1]),id=fields.at(-1),token=legacy?null:fields.at(-2);
        if(!uuid(id)||token!==null&&!uuid(token)||!Number.isSafeInteger(pid)||pid<1||pid>2147483647||number!==null&&(!Number.isSafeInteger(number)||number<1||number>=Number.MAX_SAFE_INTEGER))throw Error('recovery_required');
        if(kindName!==kind)continue;
        const file=path.join(directory,name);
        try{const entry=fs.lstatSync(file);if(!entry.isFile()||entry.isSymbolicLink()||entry.size!==0)throw Error('invalid_record');
          if(this.#ownerDead(pid,token)){this.#unlinkMarker(file);continue;}
        }catch(error){if(error.code==='ENOENT')continue;throw error;}
        entries.push({number,id,file});
      }
      if(entries.length>64)throw Error('write_locked');
      return entries;
    };
    try{
      const choosingFd=fs.openSync(choosing,'wx',0o600);owned.add(choosing);fs.closeSync(choosingFd);
      const number=1+Math.max(0,...scan('ticket').map(entry=>entry.number));
      ticket=path.join(directory,`ticket.${number}.${process.pid}.${ownerId}.${nonce}`);this.#rename(choosing,ticket);owned.delete(choosing);owned.add(ticket);
      // State transition is choosing -> ticket. Scanning in the opposite order
      // could miss a contender that renames between the two directory reads.
      const deadline=process.hrtime.bigint()+100_000_000n,waitWord=new Int32Array(new SharedArrayBuffer(4));
      for(;;){
        const selecting=scan('choosing').some(entry=>entry.id!==nonce);
        const preceding=scan('ticket').some(entry=>entry.id!==nonce&&(entry.number<number||entry.number===number&&entry.id<nonce));
        if(!selecting&&!preceding)return action();
        if(process.hrtime.bigint()>=deadline)throw Error('write_locked');
        // This bounded wait is lock contention in the IO worker, not simulated
        // reasoning or recall latency. A live owner is never timed out/unlinked.
        Atomics.wait(waitWord,0,0,1);
      }
    }finally{
      let failure;
      for(const file of owned)try{this.#unlinkMarker(file);recoveryResidue.delete(file);}catch(error){recoveryResidue.add(file);failure??=error;}
      if(failure)throw failure;
    }
  }
  #recoverPublishedLock(){
    const lock=this.file+'.lock',guard=this.file+'.recover';
    const directory=this.file+'.recovery';
    if(!fs.existsSync(lock)&&!fs.existsSync(guard)){
      if(!fs.existsSync(directory))return;
      const stat=fs.lstatSync(directory);if(!stat.isDirectory()||stat.isSymbolicLink())throw Error('invalid_record');
      if(!fs.readdirSync(directory).length)return;
    }
    this.#withRecoveryGuard(()=>{
      let recovery=null,intent=null;
      if(fs.existsSync(guard)){
        recovery=this.#readJson(guard,512);
        if(recovery?.version!==1||recovery.state!=='recovering'||!uuid(recovery.commitId)||!Number.isSafeInteger(recovery.ownerPid)||recovery.ownerPid<1||recovery.ownerPid>2147483647||JSON.stringify(Object.keys(recovery).sort())!==JSON.stringify(['commitId','ownerPid','state','version']))throw Error('recovery_required');
        if(!this.#ownerDead(recovery.ownerPid))throw Error('write_locked');
      }
      if(fs.existsSync(lock)){
        intent=this.#readJson(lock,512);this.#validateIntent(intent);
        if(intent.version===1||!this.#canReclaim(intent))throw Error('write_locked');
      }
      if(!recovery&&!intent)return;
      const ledger=this.#readJson(this.file,16*1024*1024);
      if(recovery&&recovery.commitId!==ledger.commitId||intent&&intent.commitId!==ledger.commitId)throw Error('recovery_required');
      // New writers never reuse the legacy .recover pathname. Its removal is
      // serialized with all upgraded recoverers by the finite ticket namespace.
      if(recovery){
        if(JSON.stringify(this.#readJson(guard,512))!==JSON.stringify(recovery)||!this.#ownerDead(recovery.ownerPid))throw Error('recovery_required');
        fs.unlinkSync(guard);
      }
      if(intent){
        if(JSON.stringify(this.#readJson(lock,512))!==JSON.stringify(intent)||this.#readJson(this.file,16*1024*1024).commitId!==intent.commitId||!this.#canReclaim(intent))throw Error('recovery_required');
        this.#unlinkMarker(lock);publishedResidue.delete(this.file);
      }
    });
  }
  #schedule(ledger){
    const deadlines=Object.values(ledger.batches).map(record=>record.expiresAt);
    if(!this.#enabled||!deadlines.length){clearTimeout(this.#timer);this.#timer=null;return false;}
    let next;try{next=setTimeout(()=>{if(this.#timer!==next)return;this.#timer=null;this.pruneExpired();},Math.max(1,Math.min(86400000,deadlines.reduce((a,b)=>Math.min(a,b),Infinity)-this.now())));}catch{return !!this.#timer;}
    const previous=this.#timer;this.#timer=next;
    try{clearTimeout(previous);}catch{}
    try{this.#timer.unref?.();}catch{}
    return true;
  }
  #save(ledger,sourceGuard){
    for(const [id,value]of Object.entries(ledger.batches))validateRecord(value,id);
    this.#checkPath();fs.mkdirSync(this.directory,{recursive:true});this.#checkPath();
    const lock=this.file+'.lock',commitId=crypto.randomUUID(),temp=this.file+'.'+commitId+'.tmp';
    this.#recoverPublishedLock();
    let fd,lockFd,published=false,ownsWrite=false;
    try{
      try{lockFd=fs.openSync(lock,'wx',0o600);}catch(error){if(error.code==='EEXIST')throw Error('write_locked');throw error;}
      activeWrites.add(this.file);ownsWrite=true;
      const currentCommit=fs.existsSync(this.file)?this.#readJson(this.file,16*1024*1024).commitId:null;
      if(currentCommit!==ledger.commitId){fs.closeSync(lockFd);lockFd=undefined;fs.unlinkSync(lock);throw Error('write_locked');}
      fs.writeFileSync(lockFd,JSON.stringify({version:3,commitId,ownerPid:process.pid,ownerId,ownerThreadId:threadId,state:'writing'}));fs.fsyncSync(lockFd);fs.closeSync(lockFd);lockFd=undefined;
      ledger.commitId=commitId;
      const encoded=JSON.stringify(ledger);if(Buffer.byteLength(encoded)>16*1024*1024)throw Error('storage_unavailable');
      fd=fs.openSync(temp,'wx',0o600);fs.writeFileSync(fd,encoded);fs.fsyncSync(fd);fs.closeSync(fd);fd=undefined;
      if(sourceGuard){
        let valid=false;try{valid=sourceGuard();}catch{}
        if(!valid){
          const intent=this.#readJson(lock,512);this.#validateIntent(intent);
          if(intent.ownerId!==ownerId||intent.commitId!==commitId)throw Error('recovery_required');
          this.#unlinkMarker(lock);throw Error('source_changed');
        }
      }
      this.#rename(temp,this.file);published=true;publishedResidue.set(this.file,commitId);this.#unlinkMarker(lock);publishedResidue.delete(this.file);
    }finally{
      if(ownsWrite)activeWrites.delete(this.file);
      if(fd!==undefined)fs.closeSync(fd);if(lockFd!==undefined)fs.closeSync(lockFd);
      if(fs.existsSync(temp))fs.unlinkSync(temp);
      // An unsuccessful write deliberately leaves its ID-only intent. Readers
      // fail closed; operators must inspect it, never infer delivery from it.
      if(published)this.#schedule(ledger);
    }
  }
  #access(action){
    const ledger=this.#load(),now=this.now();let pruned=false;
    for(const [id,record]of Object.entries(ledger.batches))if(record.expiresAt<=now){delete ledger.batches[id];pruned=true;}
    const {result,changed=false,sourceGuard}=action(ledger,now);
    if(pruned||changed)this.#save(ledger,sourceGuard);else this.#schedule(ledger);
    return result;
  }
  pruneExpired(){return this.#run(()=>this.#access(()=>({result:{recorded:false,status:'idle'}})));}
  recordBatch(input){
    return this.#run(()=>this.#access((ledger,now)=>{
      const previous=ledger.batches[hex(input.batchId)],fresh=projectBatch(input,now,previous?.windowStartedAt);
      if(previous?.conflict)return {result:{recorded:false,status:'unknown',code:'association_conflict'}};
      const source=this.#sourceSnapshot(fresh,now),sourceGuard=()=>this.#sourceSnapshot(fresh,this.now())===source;
      if(previous){
        const fields=['accountRef','chatRef','rowIds','throughId','sources','windowId','windowStartedAt'];
        const same=fields.every(key=>JSON.stringify(previous[key])===JSON.stringify(fresh[key]))&&
          ['sessionId','requestBatchId'].every(key=>!previous[key]||!fresh[key]||previous[key]===fresh[key])&&
          (!previous.parts.length||!fresh.parts.length||JSON.stringify(previous.parts.map(({deliveryId,index,kind})=>({deliveryId,index,kind})))===JSON.stringify(fresh.parts.map(({deliveryId,index,kind})=>({deliveryId,index,kind}))));
        if(!same){this.#conflict(previous,now);return {result:{recorded:false,status:'error',code:'association_conflict'},changed:true,sourceGuard};}
        let changed=false;
        if(!previous.conflict){
          if(fresh.hostProof){if(previous.hostProof&&JSON.stringify(previous.hostProof)!==JSON.stringify(fresh.hostProof)){this.#conflict(previous,now);return {result:{recorded:false,status:'error',code:'association_conflict'},changed:true,sourceGuard};}previous.hostProof=fresh.hostProof;previous.turnId=fresh.turnId;previous.linkStatus=fresh.linkStatus;if(fresh.decision==='silent')previous.decision='silent';changed=true;}
          for(const key of ['sessionId','requestBatchId'])if(!previous[key]&&fresh[key]){previous[key]=fresh[key];changed=true;}
          if(!previous.parts.length&&fresh.parts.length){
            previous.parts=fresh.parts;previous.decision='reply';changed=true;
            for(const other of Object.values(ledger.batches))if(other!==previous&&other.parts.some(part=>fresh.parts.some(candidate=>candidate.deliveryId===part.deliveryId))){this.#conflict(other,now);this.#conflict(previous,now);}
          }
        }
        if(changed){previous.deliveryState=previous.conflict?'unknown':aggregate(previous.parts,previous.decision);}
        if(changed)previous.updatedAt=Math.max(previous.createdAt,now);
        return {result:previous.conflict?{recorded:false,status:'unknown',code:'association_conflict'}:{recorded:true,status:changed?'recorded':'duplicate',record:previous},changed,sourceGuard};
      }
      ledger.batches[fresh.batchId]=fresh;
      let conflict=false;
      for(const other of Object.values(ledger.batches))if(other!==fresh&&other.parts.some(part=>fresh.parts.some(candidate=>candidate.deliveryId===part.deliveryId))){this.#conflict(other,now);this.#conflict(fresh,now);conflict=true;}
      return {result:conflict?{recorded:false,status:'error',code:'association_conflict'}:{recorded:true,status:'recorded',record:fresh},changed:true,sourceGuard};
    }));
  }
  #sourceSnapshot(record,now){return sourceSignature(this.root,record,now);}
  #conflict(record,now){
    record.conflict=true;record.linkStatus='unknown';record.deliveryState='unknown';record.updatedAt=Math.max(record.createdAt,now);
    for(const part of record.parts)Object.assign(part,{state:'unknown',receiptKind:null,transportMessageLocalId:null});
  }
  recordPart({batchId,accountRef,chatRef,deliveryId,state,delivery,evidence:projectedEvidence}={}){
    return this.#run(()=>this.#access((ledger,now)=>{
      if(!hex(accountRef)||!hex(chatRef)||!hex(deliveryId))throw Error('missing_scope_or_batch');
      if(!hex(batchId)){
        const matches=Object.values(ledger.batches).filter(item=>item.accountRef===accountRef&&item.chatRef===chatRef&&item.parts.some(part=>part.deliveryId===deliveryId));
        if(matches.length!==1)return {result:{recorded:false,status:'unknown',code:matches.length?'association_conflict':'missing_association'}};
        batchId=matches[0].batchId;
      }
      const record=ledger.batches[batchId];
      if(!record||record.accountRef!==accountRef||record.chatRef!==chatRef)return {result:{recorded:false,status:'unknown',code:'missing_association'}};
      const part=record.parts.find(item=>item.deliveryId===deliveryId);if(!part)return {result:{recorded:false,status:'unknown',code:'missing_part'}};
      if(record.conflict)return {result:{recorded:false,status:'unknown',code:'association_conflict'}};
      if(projectedEvidence&&['delivered','accepted','attempted','rejected','response','data','status','retcode'].some(key=>Object.hasOwn(projectedEvidence,key)))throw Error('invalid_record');
      const candidate=delivery!==undefined?deliveryEvidence(delivery):projectedEvidence??{state:states.has(state)&&state!=='confirmed'?state:'unknown',receiptKind:null,transportMessageLocalId:null};
      const evidence={state:candidate.state,receiptKind:candidate.receiptKind,transportMessageLocalId:candidate.transportMessageLocalId};
      if(!states.has(evidence.state)||(evidence.state==='confirmed'?(evidence.receiptKind!=='wechat-server-id'||!messageId(evidence.transportMessageLocalId)):(evidence.receiptKind!==null||evidence.transportMessageLocalId!==null)))throw Error('invalid_record');
      if(evidence.state==='confirmed'){
        let conflict=part.state==='confirmed'&&part.transportMessageLocalId!==evidence.transportMessageLocalId;
        // Until the upstream namespace is proven, cross-chat local-ID reuse
        // within one account is ambiguous and never authorizes two deliveries.
        for(const other of Object.values(ledger.batches))if(other.accountRef===accountRef&&other.parts.some(item=>item.transportMessageLocalId===evidence.transportMessageLocalId&&item.deliveryId!==deliveryId)){this.#conflict(other,now);conflict=true;}
        if(conflict){this.#conflict(record,now);return {result:{recorded:false,status:'error',code:'receipt_conflict'},changed:true};}
      }
      if(part.state!=='confirmed'||evidence.state==='confirmed')Object.assign(part,evidence);
      record.deliveryState=aggregate(record.parts,record.decision);record.updatedAt=Math.max(record.createdAt,now);
      return {result:{recorded:true,status:'recorded',record},changed:true};
    }));
  }
  read({batchId,accountRef,chatRef}={}){
    return this.#run(()=>this.#access(ledger=>{
      if(!hex(batchId)||!hex(accountRef)||!hex(chatRef))throw Error('missing_scope_or_batch');
      const record=ledger.batches[batchId];
      return {result:record&&record.accountRef===accountRef&&record.chatRef===chatRef?{recorded:true,status:'read',record}:{recorded:false,status:'unknown',code:'missing_association'}};
    }));
  }
  findByDelivery({deliveryId,accountRef,chatRef}={}){
    return this.#run(()=>this.#access(ledger=>{
      if(!hex(deliveryId)||!hex(accountRef)||!hex(chatRef))throw Error('missing_scope_or_batch');
      const matches=Object.values(ledger.batches).filter(record=>record.accountRef===accountRef&&record.chatRef===chatRef&&record.parts.some(part=>part.deliveryId===deliveryId));
      return {result:matches.length===1?{recorded:true,status:'read',record:matches[0]}:{recorded:false,status:'unknown',code:matches.length?'association_conflict':'missing_association'}};
    }));
  }
  latest({accountRef,chatRef}={}){
    return this.#run(()=>this.#access(ledger=>{
      if(!hex(accountRef)||!hex(chatRef))throw Error('missing_scope_or_batch');
      const record=Object.values(ledger.batches).filter(item=>item.accountRef===accountRef&&item.chatRef===chatRef).sort((a,b)=>b.updatedAt-a.updatedAt||b.createdAt-a.createdAt||a.batchId.localeCompare(b.batchId))[0];
      return {result:record?{recorded:true,status:'read',record}:{recorded:false,status:'unknown',code:'missing_association'}};
    }));
  }
  invalidateAll(){
    return this.#run(()=>this.#access((ledger,now)=>{
      for(const record of Object.values(ledger.batches))this.#conflict(record,now);
      return {result:{recorded:false,status:'unknown',code:'capture_incomplete'},changed:Object.keys(ledger.batches).length>0};
    }));
  }
}

/** Foreground facade: only bounded ID projections cross the worker boundary. */
export class ReceiptCorrelationWorker {
  #enabled;
  #worker;
  #ownedWorker;
  #exitPromise;
  #registry;
  #pending=new Map();
  #sequence=0;
  #status;
  #stopping;
  #incomplete=false;
  #currentReceipts=new Map();
  #currentWindows=new Set();
  constructor({enabled=false,root=ROOT,workerFactory=options=>new Worker(new URL(import.meta.url),options)}={}){
    this.#enabled=enabled===true;
    this.directory=typeof root==='string'&&path.isAbsolute(root)?path.join(path.resolve(root),'state','receipt-correlation'):null;
    this.file=this.directory?path.join(this.directory,'associations.json'):null;
    this.#status={recorded:false,status:this.#enabled?'pending':'disabled',code:null};
    if(!this.#enabled)return;
    try{
      if(!this.directory)throw Error('invalid_record');
      const key=process.platform==='win32'?path.resolve(root).toLowerCase():path.resolve(root),registry=workerLifetimes.get(key)??new Map();workerLifetimes.set(key,registry);this.#registry=registry;
      if(registry.size>=256){
        const referenced=referencedOwners(this.file);
        if(referenced)for(const [id,owner]of registry)if(Atomics.load(new Int32Array(owner.life),0)===2&&!referenced.includes(id))registry.delete(id);
        if(registry.size>=256)throw Error('worker_unavailable');
      }
      const token=crypto.randomUUID(),life=new SharedArrayBuffer(8),entry={ownerId:token,pid:process.pid,life};registry.set(token,entry);
      try{this.#worker=workerFactory({workerData:{kind:'receipt-correlation-v1',root,ownerId:token,knownOwners:[...registry.values()]},execArgv:[]});}
      catch(error){registry.delete(token);throw error;}
      if(!(this.#worker instanceof Worker)){registry.delete(token);throw Error('worker_unavailable');}
      this.#ownedWorker=this.#worker;
      // Install the terminal observer using the captured native emitter method,
      // before any factory-overridable listener registration or other setup.
      let finish;
      this.#exitPromise=new Promise(resolve=>{
        finish=()=>{Atomics.store(new Int32Array(life),0,2);this.#ownedWorker=undefined;this.#unavailable();resolve();};
        nativeOn.call(this.#ownedWorker,'exit',finish);
      });
      nativeOn.call(this.#ownedWorker,'error',()=>this.#unavailable());
      const actualThread=nativeThreadId.call(this.#ownedWorker);
      if(actualThread<1){
        // The final event may already have happened in a factory-returned
        // stopped instance. Native terminate fulfillment is positive terminal
        // evidence, not a timeout/PID guess; retain its token until safe GC.
        this.#stopping=this.#exitPromise;
        try{Promise.resolve(nativeTerminate.call(this.#ownedWorker)).then(finish,()=>{});}catch{}
        throw Error('worker_unavailable');
      }
      Atomics.store(new Int32Array(life),1,actualThread);Atomics.store(new Int32Array(life),0,1);
      this.#worker.unref();
      this.#worker.on('message',message=>{
        if(message.kind==='owners'){
          if(Array.isArray(message.referenced))for(const [id,owner]of registry)if(Atomics.load(new Int32Array(owner.life),0)===2&&!message.referenced.includes(id))registry.delete(id);
          return;
        }
        if(message.kind==='ready'){if(!this.#pending.size)this.#status=message.status;return;}
        const entry=this.#pending.get(message.id);if(!entry)return;this.#pending.delete(message.id);
        if(message.result?.record)message.result={...message.result,...receiptSourceFence({root:path.resolve(this.directory,'../..'),record:message.result.record})};
        if(entry.method==='recordBatch'&&entry.payload?.hostProof&&message.result.recorded===true&&message.result.record?.linkStatus==='known'){
          this.#currentWindows.add(entry.payload.batchId);while(this.#currentWindows.size>2048)this.#currentWindows.delete(this.#currentWindows.values().next().value);
        }
        if(entry.method==='recordPart'&&entry.payload?.deliveryId){
          const current=this.#currentReceipts.get(entry.payload.deliveryId);
          if(current?.sequence===message.id)current.verified=message.result.recorded===true&&entry.payload.evidence?.state==='confirmed'&&message.result.record?.parts.some(part=>part.deliveryId===entry.payload.deliveryId&&part.state==='confirmed')===true;
        }
        if(entry.method!=='flush'&&this.#enabled)this.#status={recorded:message.result.recorded===true,status:message.result.status,code:message.result.code??null};
        entry.resolve(['read','findByDelivery','latest'].includes(entry.method)?this.#readView(message.result):message.result);
        if(!this.#pending.size)this.#worker?.unref();
      });
      this.#worker.on('error',()=>this.#unavailable());
    }catch{
      this.#status={recorded:false,status:'error',code:'worker_unavailable'};this.#worker=undefined;
      if(this.#ownedWorker){
        this.#stopping=this.#exitPromise;
        try{Promise.resolve(nativeTerminate.call(this.#ownedWorker)).catch(()=>{});}catch{}
      }
    }
  }
  get enabled(){return this.#enabled;}
  get status(){return this.#enabled&&this.#incomplete?{recorded:false,status:'error',code:'capture_incomplete'}:{...this.#status};}
  #readView(result){
    if(!result.record)return result;
    const original=result.record;
    const source=receiptSourceFence({root:path.resolve(this.directory,'../..'),record:original});result={...result,...source};
    const current=source.sourceState==='current'&&!original.conflict&&(original.parts.length>0&&original.parts.every(part=>part.state==='confirmed'&&this.#currentReceipts.get(part.deliveryId)?.verified===true)||original.decision==='silent'&&original.linkStatus==='known'&&this.#currentWindows.has(original.batchId));
    const chain=completeReceiptChain(original)?'complete':'incomplete';
    if(current)return {...result,captureState:'current',receiptChainState:chain,authority:'receipt_observation_only'};
    // A restart cannot know about events lost before acknowledgement. Keep
    // the durable snapshot auditable without presenting it as current proof.
    const parts=original.parts.map(part=>part.state==='confirmed'&&this.#currentReceipts.get(part.deliveryId)?.verified!==true?{...part,state:'unknown',receiptKind:null,transportMessageLocalId:null}:part);
    return {...result,captureState:'unknown',receiptChainState:chain==='complete'?'historical_complete':'incomplete',authority:'historical_snapshot_only',lastCommittedDeliveryState:original.deliveryState,
      record:{...original,parts,deliveryState:aggregate(parts)}};
  }
  #unavailable(){
    this.#worker=undefined;
    this.#currentReceipts.clear();
    this.#currentWindows.clear();
    const result={recorded:false,status:this.#enabled?'error':'disabled',code:this.#enabled?'worker_unavailable':null};
    this.#status=result;for(const entry of this.#pending.values())entry.resolve(result);this.#pending.clear();
  }
  #request(method,payload){
    if(!this.#enabled)return Promise.resolve({recorded:false,status:'disabled',code:null});
    if(!this.#worker)return Promise.resolve(this.#status={recorded:false,status:'error',code:'worker_unavailable'});
    if(this.#incomplete&&(method==='recordBatch'||method==='recordPart'))return Promise.resolve({recorded:false,status:'unknown',code:'capture_incomplete'});
    if(this.#pending.size>=64){
      if(method==='recordBatch'||method==='recordPart'){
        this.#incomplete=true;
        const id=++this.#sequence;this.#pending.set(id,{resolve:()=>{},method:'invalidateAll'});
        try{this.#worker.ref();this.#worker.postMessage({id,method:'invalidateAll',payload:null,knownOwners:[...this.#registry.values()]});}catch{this.#pending.delete(id);}
      }
      return Promise.resolve(this.#status={recorded:false,status:'error',code:'capture_queue_full'});
    }
    return new Promise(resolve=>{
      const id=++this.#sequence;this.#pending.set(id,{resolve,method,payload});
      if(method==='recordPart'&&payload?.deliveryId){
        this.#currentReceipts.delete(payload.deliveryId);this.#currentReceipts.set(payload.deliveryId,{sequence:id,verified:false});
        while(this.#currentReceipts.size>2048)this.#currentReceipts.delete(this.#currentReceipts.keys().next().value);
      }
      if(method!=='flush')this.#status={recorded:false,status:'pending',code:null};
      try{this.#worker.ref();this.#worker.postMessage({id,method,payload,knownOwners:[...this.#registry.values()]});}catch{this.#pending.delete(id);resolve(this.#status={recorded:false,status:'error',code:'worker_unavailable'});}
    });
  }
  recordBatch(input){
    if(!this.#enabled)return this.#request('recordBatch',null);
    try{return this.#request('recordBatch',projectBatch(input,Date.now()));}
    catch(error){return Promise.resolve(this.#status={recorded:false,status:'unknown',code:error?.message==='expired_window'?'expired_window':'invalid_record'});}
  }
  recordPart(input={}){
    if(!this.#enabled)return this.#request('recordPart',null);
    try{
      const evidence=input.delivery!==undefined?deliveryEvidence(input.delivery):{state:states.has(input.state)&&input.state!=='confirmed'?input.state:'unknown',receiptKind:null,transportMessageLocalId:null};
      return this.#request('recordPart',{batchId:hex(input.batchId),accountRef:hex(input.accountRef),chatRef:hex(input.chatRef),deliveryId:hex(input.deliveryId),evidence});
    }catch{return Promise.resolve(this.#status={recorded:false,status:'error',code:'invalid_record'});}
  }
  read(input={}){return this.#enabled&&this.#incomplete?Promise.resolve({recorded:false,status:'unknown',code:'capture_incomplete'}):this.#request('read',{batchId:hex(input.batchId),accountRef:hex(input.accountRef),chatRef:hex(input.chatRef)});}
  findByDelivery(input={}){return this.#enabled&&this.#incomplete?Promise.resolve({recorded:false,status:'unknown',code:'capture_incomplete'}):this.#request('findByDelivery',{deliveryId:hex(input.deliveryId),accountRef:hex(input.accountRef),chatRef:hex(input.chatRef)});}
  latest(input={}){return this.#enabled&&this.#incomplete?Promise.resolve({recorded:false,status:'unknown',code:'capture_incomplete'}):this.#request('latest',{accountRef:hex(input.accountRef),chatRef:hex(input.chatRef)});}
  flush(){return this.#request('flush',null);}
  disable(){
    this.#enabled=false;this.#status={recorded:false,status:'disabled',code:null};
    this.#currentReceipts.clear();this.#currentWindows.clear();
    for(const entry of this.#pending.values())entry.resolve(this.#status);this.#pending.clear();this.#worker=undefined;
    if(this.#stopping)return this.#stopping;
    this.#stopping=this.#exitPromise??Promise.resolve();
    if(this.#ownedWorker)try{Promise.resolve(nativeTerminate.call(this.#ownedWorker)).catch(()=>{});}catch{}
    return this.#stopping;
  }
}

/** Read the existing source buffer, not a caller-supplied replacement clock. */
export async function readReceiptSourceWindow({root,chatKey,window,accountRef,now=Date.now(),file}={}){
  if(typeof root!=='string'||!path.isAbsolute(root)||!window)return false;
  const source=file??path.join(root,'state','social-messages.json');
  if(!path.isAbsolute(source)||!path.resolve(source).startsWith(path.resolve(root)+path.sep))return false;
  try{
    let parent=path.dirname(source);
    while(parent!==path.dirname(root)){
      const stat=await fs.promises.lstat(parent);if(!stat.isDirectory()||stat.isSymbolicLink())return false;
      if(path.resolve(parent)===path.resolve(root))break;
      parent=path.dirname(parent);
    }
    const stat=await fs.promises.lstat(source);if(!stat.isFile()||stat.isSymbolicLink()||stat.size>16*1024*1024)return false;
    const saved=JSON.parse((await fs.promises.readFile(source,{encoding:'utf8',signal:AbortSignal.timeout(100)})).replace(/^\uFEFF/,''));
    if(saved?.version!==1||!receiptWindowMatchesRows(chatKey,window,saved.chats?.[chatKey],now))return false;
    if(accountRef){sourceSignature(root,{...window,accountRef,chatRef:digest('chat\0'+chatKey)},now);}
    return true;
  }catch{return false;}
}

/** Optional host recovery reader: no writes, pruning, worker or send path. */
export async function readStoredReceiptEvidence({root,accountRef,chatKey,windowId,now=Date.now()}={}){
  if(typeof root!=='string'||!path.isAbsolute(root)||!hex(accountRef)||!hex(windowId)||typeof chatKey!=='string')return [];
  const directory=path.join(root,'state','receipt-correlation'),file=path.join(directory,'associations.json');
  try{
    for(const folder of [root,path.join(root,'state'),directory]){const stat=await fs.promises.lstat(folder);if(!stat.isDirectory()||stat.isSymbolicLink())return [];}
    const stat=await fs.promises.lstat(file);if(!stat.isFile()||stat.isSymbolicLink()||stat.size>16*1024*1024)return [];
    const ledger=JSON.parse(await fs.promises.readFile(file,{encoding:'utf8',signal:AbortSignal.timeout(100)}));
    if(ledger?.version!==1||!uuid(ledger.commitId)||!ledger.batches||typeof ledger.batches!=='object'||Array.isArray(ledger.batches))return [];
    try{const lock=JSON.parse(await fs.promises.readFile(file+'.lock',{encoding:'utf8',signal:AbortSignal.timeout(100)}));validatedIntent(lock);if(lock.commitId!==ledger.commitId)return [];}catch(error){if(error.code!=='ENOENT')return [];}
    const chatRef=digest('chat\0'+chatKey),proofs=[];
    for(const [id,input]of Object.entries(ledger.batches)){
      const record=validateRecord(upgradeRecord(input),id);
      if(record.accountRef!==accountRef||record.chatRef!==chatRef||record.windowId!==windowId||record.expiresAt<=now||record.conflict||!record.hostProof)continue;
      if(receiptSourceFence({root,record,now}).sourceState!=='current')continue;
      proofs.push({...record.hostProof});if(proofs.length>=32)break;
    }
    const again=JSON.parse(await fs.promises.readFile(file,{encoding:'utf8',signal:AbortSignal.timeout(100)}));
    if(again.commitId!==ledger.commitId)return [];
    try{const lock=JSON.parse(await fs.promises.readFile(file+'.lock',{encoding:'utf8',signal:AbortSignal.timeout(100)}));validatedIntent(lock);if(lock.commitId!==again.commitId)return [];}catch(error){if(error.code!=='ENOENT')return [];}
    return proofs;
  }catch{return [];}
}

if(!isMainThread&&workerData?.kind==='receipt-correlation-v1'){
  const store=new ReceiptCorrelation({enabled:true,root:workerData.root});
  parentPort.postMessage({kind:'ready',status:store.status});
  parentPort.postMessage({kind:'owners',referenced:referencedOwners(store.file)});
  parentPort.on('message',({id,method,payload,knownOwners:owners})=>{
    let result;
    if(!refreshOwners(owners)){parentPort.postMessage({id,result:{recorded:false,status:'error',code:'worker_unavailable'}});return;}
    try{internalWorkerDispatch=true;result=method==='flush'?{recorded:false,status:'flushed',code:null}:['recordBatch','recordPart','read','findByDelivery','latest','invalidateAll'].includes(method)?store[method](payload):{recorded:false,status:'error',code:'invalid_record'};}
    catch{result={recorded:false,status:'error',code:'storage_unavailable'};}
    finally{internalWorkerDispatch=false;}
    parentPort.postMessage({id,result});
    parentPort.postMessage({kind:'owners',referenced:referencedOwners(store.file)});
  });
}

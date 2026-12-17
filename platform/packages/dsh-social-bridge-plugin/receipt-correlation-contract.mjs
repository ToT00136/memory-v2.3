import crypto from 'node:crypto';
import {nativeReplyEnvelope} from './native-reply-envelope.mjs';

export const RECEIPT_RETENTION_MS=30*24*60*60*1000;
const hex=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value)?value:null;
const uuid=value=>typeof value==='string'&&/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(value)?value:null;
export const hostReceiptId=value=>typeof value==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(value)?value:null;
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
const sealedOutputs=new WeakMap();
const recoveredTexts=new WeakMap();

export function receiptWindow(chatKey,{rowIds,throughId,sources,windowStartedAt}={},now=Date.now()){
  if(typeof chatKey!=='string'||!/^(?:wechat|qq):(?:private|group):.{1,256}$/.test(chatKey))return null;
  return receiptWindowFromRef(hash('chat\0'+chatKey),{rowIds,throughId,sources,windowStartedAt},now);
}

export function receiptWindowFromRef(chatRef,{rowIds,throughId,sources,windowStartedAt}={},now=Date.now()){
  if(!hex(chatRef)||!Array.isArray(rowIds)||rowIds.length<1||rowIds.length>20||rowIds.some(id=>!uuid(id))||new Set(rowIds).size!==rowIds.length||throughId!==rowIds.at(-1)||!Array.isArray(sources)||sources.length>20||!Number.isSafeInteger(windowStartedAt)||windowStartedAt<=0||windowStartedAt>now+60000||now>=windowStartedAt+RECEIPT_RETENTION_MS)return null;
  const refs=sources.map(item=>({sourceId:hex(item?.sourceId),subjectId:hex(item?.subjectId)}));
  if(refs.some(item=>!item.sourceId||!item.subjectId)||new Set(refs.map(item=>item.subjectId+'\0'+item.sourceId)).size!==refs.length)return null;
  const ids=[...rowIds];
  const windowId=hash(JSON.stringify([1,chatRef,ids,throughId,refs,windowStartedAt]));
  return {version:1,windowId,rowIds:ids,throughId,sources:refs,windowStartedAt};
}

export function requestReceiptWindow(body,chatKey,events=[],now=Date.now()){
  const input=body?.receiptCorrelation;if(!input||input.version!==1)return null;
  const value=receiptWindow(chatKey,input,now);
  if(!value||value.windowId!==input.windowId||JSON.stringify(value.rowIds)!==JSON.stringify(body.historyExcludeIds))return null;
  const refs=Array.isArray(body.memoryObservations)?body.memoryObservations.map(item=>({sourceId:hex(item?.sourceId),subjectId:hex(item?.subjectId)})):[];
  if(JSON.stringify(value.sources)===JSON.stringify(refs))return value;
  // A formatting retry intentionally has no new memory observations. It may
  // reference only a window already admitted into this actual host session.
  const anchored=events.some(event=>event.windowId===value.windowId&&event.windowStartedAt===value.windowStartedAt||event.type==='user/message'&&event.data?.source?.receiptWindow?.windowId===value.windowId&&JSON.stringify(event.data.source.receiptWindow)===JSON.stringify(value));
  return anchored?value:null;
}

// The request hash proves shape, not the original clock. The local persisted
// input rows are the authority for that clock; no new timestamp is invented.
export function receiptWindowMatchesRows(chatKey,window,rows,now=Date.now()){
  if(!window||!Array.isArray(rows)||rows.length>1000)return false;
  const value=receiptWindow(chatKey,window,now);if(!value||value.windowId!==window.windowId)return false;
  const [platform,kind,...rest]=chatKey.split(':'),conversation=rest.join(':');let previous=-1;
  const timestamps=[];
  for(const id of window.rowIds){
    const matches=rows.map((row,index)=>({row,index})).filter(item=>item.row?.id===id);
    if(matches.length!==1)return false;
    const {row,index}=matches[0];
    if(index<=previous||row.outgoing!==false||row.platform!==platform||row.kind!==kind||String(row.conversation_id)!==conversation||!Number.isFinite(row.timestamp)||row.timestamp<=0)return false;
    previous=index;timestamps.push(row.timestamp*1000);
  }
  return Math.floor(Math.min(...timestamps))===window.windowStartedAt;
}

export function hostReceiptProof({window,sessionId,turnId,batchId,status,admitted=false,decision='unknown',final=false}={}){
  if(!window)return null;
  const session=hostReceiptId(sessionId),turn=hostReceiptId(turnId),batch=hex(batchId);
  const outcome=admitted&&session&&turn&&batch&&['completed','failed','cancelled'].includes(status)?status:'unknown';
  return {version:2,windowId:window.windowId,windowStartedAt:window.windowStartedAt,sessionId:session,turnId:turn,requestBatchId:batch,
    status:outcome,finalStatus:outcome==='completed'&&final===true?'verified':'unknown',decision:outcome==='completed'&&final===true&&['reply','silent'].includes(decision)?decision:'unknown'};
}

export function finalReceiptDecision(text){
  if(typeof text!=='string')return 'unknown';
  return /^\s*\[?SILENT\]?\s*$/i.test(text)?'silent':/^\s*(?:RESPOND|回复)\s*[:：]/i.test(text)?'reply':'unknown';
}

export function hasFinalReplyEvidence(message,afterTools){
  if(afterTools!==true||!message||message.role!=='assistant'||message.toolCalls?.length||!Array.isArray(message.content))return false;
  if(message.content.some(block=>['tool-call','tool_call','tool_use'].includes(block?.type)))return false;
  return message.content.some(block=>block?.type==='text'&&typeof block.text==='string'&&block.text.trim());
}

export function validateHostReceiptProof(input,{window,batchId,sessionId}={}){
  if(!window||!input||input.version!==2||input.windowId!==window.windowId||input.windowStartedAt!==window.windowStartedAt||input.requestBatchId!==batchId||sessionId&&input.sessionId!==sessionId)return null;
  const proof=hostReceiptProof({window,sessionId:input.sessionId,turnId:input.turnId,batchId:input.requestBatchId,status:input.status,admitted:true,decision:input.decision,final:input.finalStatus==='verified'});
  return proof.status==='unknown'?null:proof;
}

export function recoveredHostReceiptProof({events,window,sessionId,batchId}={}){
  if(!window||!Array.isArray(events))return null;
  const admitted=events.findLast(event=>event.type==='user/message'&&event.data?.source?.socialBatchId===batchId&&JSON.stringify(event.data.source.receiptWindow)===JSON.stringify(window));
  if(!admitted)return hostReceiptProof({window,sessionId,batchId});
  const start=events.findLast(event=>event.type==='turn/start'&&event.seq<=admitted.seq);
  const turn=start?.data?.turn;
  const end=events.find(event=>event.type==='turn/end'&&event.seq>admitted.seq&&event.data?.turn===turn);
  if(!end||events.some(event=>event.type==='turn/start'&&event.seq>admitted.seq&&event.seq<end.seq))return hostReceiptProof({window,sessionId,batchId});
  const kind=end.data.reason?.kind,status=kind==='completed'?'completed':kind==='cancelled'?'cancelled':'failed';
  const final=events.findLast(event=>event.type==='assistant/message'&&event.data?.turn===turn&&event.seq<end.seq);
  const tool=events.findLast(event=>event.type==='tool/call'&&event.data?.turn===turn&&event.seq<end.seq);
  const eligible=status==='completed'&&hasFinalReplyEvidence(final?.data?.message,!!final&&final.seq>(tool?.seq??-1));
  const nativeText=nativeReplyEnvelope({message:final?.data?.message,completed:eligible})?.text??(Array.isArray(final?.data?.message?.content)?final.data.message.content.filter(block=>block?.type==='text'&&typeof block.text==='string').map(block=>block.text).join(''):'');
  const proof=hostReceiptProof({window,sessionId,turnId:turn,batchId,status,admitted:true,final:eligible,decision:eligible?finalReceiptDecision(nativeText):'unknown'});
  if(eligible)recoveredTexts.set(proof,nativeText);
  return proof;
}

export function receiptResponse(output,{window,sessionId,batchId,events=[]}={}){
  const result={...output};
  if(!window){delete result.receiptCorrelation;return result;}
  const proof=validateHostReceiptProof(output.receiptCorrelation,{window,batchId,sessionId})??events.map(item=>validateHostReceiptProof(item,{window,batchId,sessionId})).find(Boolean)??recoveredHostReceiptProof({events,window,sessionId,batchId})??hostReceiptProof({window,sessionId,batchId});
  const boundText=sealedOutputs.get(output)??recoveredTexts.get(proof);
  const changed=boundText!==undefined&&boundText!==result.text;
  const disagrees=proof.status==='completed'&&proof.finalStatus==='verified'&&finalReceiptDecision(result.text)!==proof.decision;
  result.receiptCorrelation=changed||disagrees?{...proof,finalStatus:'unknown',decision:'unknown'}:{...proof};
  return result;
}

export function transientReceiptProof(output,proof){
  // Existing profile caches serialize output.text. Correlation metadata must
  // not inherit that unrelated cache/session retention policy.
  sealedOutputs.set(output,output.text);
  Object.defineProperty(output,'receiptCorrelation',{enumerable:false,configurable:true,get:()=>Date.now()<proof.windowStartedAt+RECEIPT_RETENTION_MS?proof:undefined});
  return output;
}

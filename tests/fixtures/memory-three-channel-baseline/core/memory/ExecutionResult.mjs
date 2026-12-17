// Only local executor boundaries call these adapters. No model text is parsed.
import crypto from 'node:crypto';
const completions=new WeakSet();
export const isExecutorCompletion=event=>!!event&&typeof event==='object'&&completions.has(event);
export function withExecutionContext(event,{batchId,turnId}={}){
 if(!isExecutorCompletion(event))return null;
 const bound=Object.freeze({...event,batchId,turnId});completions.add(bound);return bound;
}
export const EXECUTION_ADAPTER='local-tool-boundary-v2';
export const evidenceKey=value=>crypto.createHash('sha256').update(String(value)).digest('hex');
const outcome=(state,reason,scope)=>({outcome:state,reason,scope});

export function fileExecutionResult(name,result,{aborted=false,error=false}={}){
  if(aborted)return outcome('cancelled','aborted','file_copy');
  if(error)return outcome('failure','executor_error','file_copy');
  if(name==='wechat_file_receive'){
    if(result?.status==='ready'&&typeof result.path==='string'&&result.path&&Number.isSafeInteger(result.size)&&result.size>=0&&typeof result.id==='string'&&/^[a-f0-9]{64}$/.test(result.id))return outcome('success','completed','file_copy');
    if(result?.status==='failed')return outcome('failure','executor_error','file_copy');
    if(['pending','downloading','not_ready','waiting'].includes(result?.status))return outcome('accepted','not_ready','file_copy');
    return outcome('unknown','unrecognized','file_copy');
  }
  // A queue acknowledgment or a receipt is observable, but cannot establish
  // file reading/sending competence. Status polling has no task attribution.
  if(['queued','submitting','submitted'].includes(result?.state))return outcome('accepted','queued','file_delivery');
  if(result?.state==='confirmed'&&result.receipt?.type==='wechat-file'&&result.receipt.serverConfirmed===true&&typeof result.receipt.messageId==='string'&&result.receipt.messageId)return outcome('receipt','server_receipt','file_delivery');
  if(result?.state==='cancelled')return outcome('cancelled','aborted','file_delivery');
  if(result?.state==='failed')return outcome('failure','executor_error','file_delivery');
  return outcome('unknown','unconfirmed','file_delivery');
}

export function webExecutionResult(result,{aborted=false,error=false,quotes=false}={}){
  if(aborted)return outcome('cancelled','aborted','page_text');
  if(error)return outcome('failure','executor_error','page_text');
  if(quotes)return outcome('unknown','unsupported_quotes','price_quotes');
  const scope=result?.scope==='video_page_text'?'video_page_text':'page_text';
  if(typeof result?.text!=='string'||!result.text.trim())return outcome('unknown','empty',scope);
  if(result.truncated===true)return outcome('partial','truncated',scope);
  return outcome('success','completed',scope);
}

// Hash identifiers before crossing into memory. Never persist URL, filename,
// path, page body, error message, SDK args, or tool output text.
export function executionReporter(onExecution,{toolName,capability,resource,callId}={}){
  const resourceKey=evidenceKey(resource??'');
  let executionId;
  try{executionId=onExecution({phase:'start',toolName,capability,resourceKey,adapter:EXECUTION_ADAPTER,...(typeof callId==='string'&&callId?{callId}:{})});}catch{}
  let finished=false;
  return result=>{
    if(finished)return;finished=true;
    const event=Object.freeze({phase:'finish',executionId,capability,outcome:result.outcome,adapter:EXECUTION_ADAPTER,result:Object.freeze({version:2,reason:result.reason,scope:result.scope,resourceKey})});
    completions.add(event);
    try{Promise.resolve(onExecution(event)).catch(()=>{});}catch{}
  };
}

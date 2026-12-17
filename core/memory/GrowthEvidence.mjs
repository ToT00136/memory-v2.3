import path from 'node:path';
import {EXECUTION_ADAPTER,evidenceKey,isExecutorCompletion} from './ExecutionResult.mjs';
import fs from 'node:fs';
import crypto from 'node:crypto';
import {spawn} from 'node:child_process';
const MODULE_ROOT=path.resolve(import.meta.dirname,'../..');
const H=value=>crypto.createHash('sha256').update(String(value)).digest('hex');
const HEX=/^[a-f0-9]{64}$/;
const isHexId=value=>typeof value==='string'&&HEX.test(value);
export function createGrowthEvidence({root,accountScope,provider,model,enabled=()=>false,allowed=()=>false,python,logicalId:configuredLogicalId,runImpl,executionAuthority}={}){
  const logicalId=isHexId(configuredLogicalId??'')?configuredLogicalId:H((typeof accountScope==='string'?accountScope:'')+'\0assistant'),modelKey=H(JSON.stringify([String(provider??''),String(model??'')])),executorId=H(crypto.randomUUID());
  const database=path.join(root??'.','state','memory','memory.sqlite3');let queue=Promise.resolve(),disposed=false,pending=0;const calls=new Map(),finished=new Set(),jobs=new Set();
  const run=runImpl??((action,body)=>new Promise(resolve=>{
    if(!fs.existsSync(database)){resolve({ok:false,supported:false,error:'growth_database_missing',items:[]});return;}
    const binary=python??path.join(MODULE_ROOT,'runtime','python313','python.exe'),script=path.join(MODULE_ROOT,'core','memory','GrowthRuntime.py');
    let output='',done=false;const child=spawn(binary,['-X','utf8','-B',script,'--database',database,'--action',action],{stdio:['pipe','pipe','ignore'],windowsHide:true});
    const finish=result=>{if(done)return;done=true;clearTimeout(timer);resolve(result);};
    const timer=setTimeout(()=>{child.kill();finish({ok:false,error:'growth_timeout',items:[]});},2500);timer.unref?.();
    child.stdout.setEncoding('utf8');child.stdout.on('data',part=>{output+=part;if(output.length>64000){child.kill();finish({ok:false,error:'growth_result_limit',items:[]});}});
    child.on('error',()=>finish({ok:false,error:'growth_runtime_unavailable',items:[]}));child.on('close',()=>{try{finish(JSON.parse(output));}catch{finish({ok:false,error:'growth_invalid_result',items:[]});}});
    child.stdin.on('error',()=>{});
    try{const payload=JSON.stringify(body),token=fs.readFileSync(path.join(root,'state','memory-token.txt'),'utf8').trim();const authentication=crypto.createHmac('sha256',token).update('growth/producer/v1\0'+payload).digest('hex');child.stdin.end(JSON.stringify({payload,authentication}));}catch{child.kill();finish({ok:false,error:'growth_producer_unavailable',items:[]});}
  }));
  const can=key=>!disposed&&typeof key==='string'&&enabled()===true&&isHexId(accountScope)&&(configuredLogicalId===undefined||configuredLogicalId===''||isHexId(configuredLogicalId))&&allowed(key)===true;
  const envelope=(key,body)=>({...body,accountScope,chatKey:key,logicalId:isHexId(body.logicalId??'')?body.logicalId:logicalId});
  const task=(action,key,body)=>{
    if(!can(key))return Promise.resolve({ok:false,disabled:true,items:[]});
    if(!body||typeof body!=='object'||Array.isArray(body)||body.logicalId!==undefined&&!isHexId(body.logicalId)||['subjectIds','sourceIds'].some(field=>body[field]!==undefined&&(!Array.isArray(body[field])||body[field].some(id=>!isHexId(id)))))return Promise.resolve({ok:false,error:'growth_invalid_request',items:[]});
    if(pending>=64)return Promise.resolve({ok:false,error:'growth_queue_full',items:[]});
    const job={key,body};jobs.add(job);pending++;
    const next=queue.then(async()=>{
      if(!can(key)||!job.body)return {ok:false,disabled:true,items:[]};
      const result=await run(action,envelope(key,job.body));
      return can(key)&&job.body?result:{ok:false,stale:true,items:[]};
    }).catch(()=>({ok:false,error:'growth_unavailable',items:[]}));
    queue=next.finally(()=>{pending--;job.body=null;jobs.delete(job);});return next;
  };
  async function admit(key,observations,batchId,generation){
    // User facts already use Store/Journal. Ordinary turns do not create a
    // second durable chat log. Typed participation is persisted only when an
    // actual local execution starts below; never retain another raw excerpt.
    return {admitted:can(key)&&Array.isArray(observations)&&observations.every(o=>o&&isHexId(o.subjectId)&&isHexId(o.sourceId))&&isHexId(batchId)&&Number.isSafeInteger(generation)};
  }
  function callStarted(key,scope){
    if(!scope||typeof scope!=='object'||Array.isArray(scope)||!Array.isArray(scope.observations)||scope.observations.some(o=>!o||!isHexId(o.subjectId)||!isHexId(o.sourceId))||scope.influencedBy!==undefined&&(!Array.isArray(scope.influencedBy)||scope.influencedBy.some(id=>!isHexId(id)))||typeof executionAuthority?.attest!=='function'||scope.adapter!==EXECUTION_ADAPTER||!isHexId(scope.resourceKey)||!can(key)||!isHexId(scope.batchId)||['sessionId','turnId','callId'].some(field=>typeof scope[field]!=='string'||!scope[field]))return null;
    const participants=new Set((scope.observations??[]).map(o=>o.subjectId).filter(x=>isHexId(x??'')));if(participants.size!==1)return null;
    const id=H(JSON.stringify([scope.sessionId,scope.turnId,scope.callId]));if(calls.has(id)||finished.has(id))return null;
    for(const o of (scope.observations??[]).slice(0,20))if(isHexId(o.subjectId??'')&&isHexId(o.sourceId??'')&&Number.isSafeInteger(scope.generation))void task('ingest',key,{type:'user_turn',subjectIds:[o.subjectId],sourceIds:[o.sourceId],batchId:scope.batchId,observedAt:Number.isSafeInteger(o.at)?o.at:Date.now(),expectedGeneration:scope.generation});
    calls.set(id,{...scope,observations:(scope.observations??[]).map(o=>({subjectId:o.subjectId,sourceId:o.sourceId,at:o.at})),key,id,modelKey,executorId});while(calls.size>64)calls.delete(calls.keys().next().value);return id;
  }
  async function completed(key,event){
    if(typeof executionAuthority?.attest!=='function'||!isExecutorCompletion(event)||!can(key)||!event||!['web_page_text','file_receive'].includes(event.capability)||!['success','partial','failure','cancelled','accepted','planned','receipt','unknown'].includes(event.outcome))return {ok:false,ignored:true};
    const call=calls.get(event.executionId);if(!call||call.completing||call.key!==key||call.batchId!==event.batchId||call.turnId!==event.turnId)return {ok:false,ignored:true};
    if(call.adapter===EXECUTION_ADAPTER){
      const r=event.result;
      const combinations={success:'completed',partial:'truncated',failure:'executor_error',cancelled:'aborted'};
      if(event.adapter!==EXECUTION_ADAPTER||!r||r.version!==2||r.resourceKey!==call.resourceKey||!['file_copy','page_text','video_page_text','price_quotes'].includes(r.scope)||!['completed','truncated','executor_error','aborted','empty','not_ready','unrecognized','unsupported_quotes'].includes(r.reason)||combinations[event.outcome]&&r.reason!==combinations[event.outcome]||event.capability!==(call.toolId==='wechat_file_receive'?'file_receive':call.toolId==='web_reader_read'?'web_page_text':null))return {ok:false,ignored:true};
      if(event.capability==='file_receive'&&r.scope!=='file_copy'||event.capability==='web_page_text'&&r.scope==='file_copy')return {ok:false,ignored:true};
    }else return {ok:false,ignored:true};
    // Informational phases are returned to the caller but never become durable
    // execution evidence. A later terminal result can still close this call.
    if(['accepted','planned','receipt'].includes(event.outcome))return {ok:true,recorded:false,outcome:event.outcome};
    call.completing=true;finished.add(call.id);while(finished.size>256)finished.delete(finished.values().next().value);
    try{
    const result=call.adapter===EXECUTION_ADAPTER?{version:2,reason:event.result.reason,scope:event.result.scope,resourceKey:call.resourceKey,sessionKey:evidenceKey(call.sessionId),turnKey:evidenceKey(call.turnId),callKey:evidenceKey(call.callId)}:undefined;
    const bySubject=new Map();for(const o of call.observations??[])if(isHexId(o.subjectId??'')&&isHexId(o.sourceId??'')){if(!bySubject.has(o.subjectId))bySubject.set(o.subjectId,[]);bySubject.get(o.subjectId).push(o.sourceId);}
    const results=[];
    for(const [subjectId,sourceIds]of bySubject){
      const body=envelope(key,{type:'execution',subjectIds:[subjectId],sourceIds:[...new Set(sourceIds)],batchId:call.batchId,observedAt:Date.now(),expectedGeneration:call.generation,execution:{capability:event.capability,outcome:event.outcome,executorId,executionId:call.id,modelKey,toolId:H((call.toolId??event.capability)+'@'+(call.adapter??'local-tool-boundary-v1')),adapter:call.adapter??'local-tool-boundary-v1',...(result?{result}:{}),independent:!call.influencedBy?.length,influencedBy:(call.influencedBy??[]).filter(x=>isHexId(x)).slice(0,3)}});
      try{body.executionAttestation=await executionAuthority.attest(body);}catch{return {ok:false,error:'execution_attestation_unavailable'};}
      if(call.invalidated)return {ok:false,stale:true,items:[]};
      results.push(await task('ingest',key,body));
    }
    return results.at(-1)??{ok:false,ignored:true};
    }finally{calls.delete(call.id);}
  }
  const select=(key,body)=>task('select',key,{...body,modelKey,toolIds:['web_reader_read','wechat_file_receive'].flatMap(name=>[EXECUTION_ADAPTER].map(adapter=>H(name+'@'+adapter)))});
  const revalidate=(key,body)=>task('revalidate',key,{...body,modelKey,toolIds:['web_reader_read','wechat_file_receive'].flatMap(name=>[EXECUTION_ADAPTER].map(adapter=>H(name+'@'+adapter)))});
  function invalidate(key){
    for(const job of jobs)if(job.key===key)job.body=null;
    for(const [id,call] of calls)if(call.key===key){call.invalidated=true;call.observations=[];calls.delete(id);}
  }
  return {logicalId,modelKey,executorId,validateFacts:(key,body)=>task('facts_validate',key,body),assessFacts:(key,body)=>task('facts_assess',key,body),admit,callStarted,completed,select,revalidate,revoke:(key,body)=>task('revoke',key,body),inherit:(key,body)=>task('inherit',key,body),drain:()=>queue,invalidate,dispose(){disposed=true;for(const job of jobs)job.body=null;for(const call of calls.values()){call.invalidated=true;call.observations=[];}calls.clear();finished.clear();},get pending(){return pending;}};
}

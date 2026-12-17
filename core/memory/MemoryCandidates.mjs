/** Internal candidate selection and reference-only, single-call observations.
 * No ranking, authorization, persistence, model calls or prompt instructions.
 */
const SIGNALS=new Set(['dense','fts','rerank','emotion','association','temporal','unknown']);
const STATUS=new Set(['observed','unknown','not_attempted','failed','stale','skipped']);
const OUTCOMES=new Set(['completed','skipped','stale','failed','unknown']);
const ref=value=>typeof value==='string'&&value.length>0&&value.length<=160?value:null;
const natural=value=>Number.isSafeInteger(value)&&value>=0?value:null;
const label=value=>typeof value==='string'&&/^[a-z0-9_.:-]{1,64}$/.test(value)?value:null;
const version=value=>ref(value)??natural(value);
const freeze=value=>{if(value&&typeof value==='object'){for(const child of Object.values(value))freeze(child);Object.freeze(value);}return value;};
const bounded=(value,fallback,max)=>Number.isSafeInteger(value)&&value>=1?Math.min(value,max):fallback;
function references(value){
 if(!Array.isArray(value))return {status:'unknown',ids:null,truncated:false};
 const valid=value.map(ref).filter(Boolean),invalidCount=value.length-valid.length;
 return {status:invalidCount?'partial':'observed',ids:[...new Set(valid)].slice(0,16),truncated:value.length>16,...(invalidCount?{invalidCount}:{})};
}

function reference(item,origin){
 const row=item&&typeof item==='object'?item:{};
 const supplied=Array.isArray(row.sourceIds)?row.sourceIds:ref(row.sourceId)?[row.sourceId]:null;
 return {memoryId:ref(row.id)??ref(row.memoryId),subjectId:ref(row.subjectId),
  origin:row.retrievalSource==='association'?'association':origin,
  signals:[...new Set((Array.isArray(row.src)?row.src:[row.src]).filter(x=>SIGNALS.has(x)))],
  memoryIds:Array.isArray(row.memoryIds)?references(row.memoryIds).ids:null,
  memoryIdsStatus:references(row.memoryIds).status,memoryIdsTruncated:references(row.memoryIds).truncated,
  sources:references(supplied),
  versions:{memory:version(row.memoryVersion),claim:version(row.claimVersion),derived:origin==='growth'?version(row.version):null},
  evidence:{status:Array.isArray(row.evidence)?'observed':'unknown',eventIds:Array.isArray(row.evidence)?row.evidence.map(x=>ref(x?.eventId)).filter(Boolean).slice(0,16):null,truncated:Array.isArray(row.evidence)&&row.evidence.length>16}};
}

export function createMemoryCandidateRequest({requestId,scope={},onTrace,maxSteps=64,maxRefs=128}={}){
 const stepCap=bounded(maxSteps,64,64),refCap=bounded(maxRefs,128,128);
 const requestScope={accountScope:ref(scope.accountScope),chatKey:ref(scope.chatKey),subjectIds:[...new Set((Array.isArray(scope.subjectIds)?scope.subjectIds:[]).map(ref).filter(Boolean))].slice(0,24)};
 let steps=[],closed=false,truncated=Array.isArray(scope.subjectIds)&&scope.subjectIds.length>24,usedRefs=0;
 const assertOpen=()=>{if(closed)throw Error('MEMORY_CANDIDATE_REQUEST_CLOSED');};
 function observe(stage,{items,status='observed',reason,generation,counts,origin='recall'}={}){
  assertOpen();
  if(steps.length>=stepCap){truncated=true;return;}
  const rows=Array.isArray(items)?items:null,room=Math.max(0,refCap-usedRefs);
  const refs=rows===null?null:rows.slice(0,room).map(row=>reference(row,label(origin)??'unknown'));
  usedRefs+=refs?.length??0;
  const refsTruncated=rows!==null&&rows.length>room;if(refsTruncated||refs?.some(x=>x.sources.truncated||x.memoryIdsTruncated||x.evidence.truncated))truncated=true;
  const observedCounts={};
  for(const key of ['inputCount','selectedCount','rejectedCount','contextChars'])if(natural(counts?.[key])!==null)observedCounts[key]=counts[key];
  const reasons={};
  if(counts?.reasons&&typeof counts.reasons==='object')for(const [key,value]of Object.entries(counts.reasons).slice(0,16))if(label(key)&&natural(value)!==null)reasons[key]=value;
  steps.push({stage:label(stage)??'unknown',status:STATUS.has(status)?status:'unknown',origin:label(origin)??'unknown',reason:label(reason),
   generation:natural(generation),counts:observedCounts,reasons,references:refs,referencesObserved:rows!==null,refsTruncated});
 }
 function select({items,origin='recall',limit=12,accept=()=>true,identityKey}={}){
  assertOpen();const rows=Array.isArray(items)?items:[],selected=[],seen=new Set(),reasons={};
  // The caller supplies the existing gate/key/cap. Keep full filter-before-cap
  // traversal, object identity and order; no scores or authority are invented.
  const cap=Number.isSafeInteger(limit)&&limit>=0?limit:12;
  const reject=reason=>{reasons[reason]=(reasons[reason]??0)+1;};
  for(const row of rows){
   if(!accept(row)){reject('candidate_filter');continue;}
   if(typeof identityKey==='function'){const key=identityKey(row);if(seen.has(key)){reject('duplicate');continue;}seen.add(key);}
   if(selected.length>=cap){reject('candidate_limit');continue;}
   selected.push(row);
  }
  observe('candidates',{items:Array.isArray(items)?rows:undefined,origin,status:Array.isArray(items)?'observed':'unknown',counts:Array.isArray(items)?{inputCount:rows.length,selectedCount:selected.length,rejectedCount:rows.length-selected.length,reasons}:undefined});
  observe('selected',{items:Array.isArray(items)?selected:undefined,origin,status:Array.isArray(items)?'observed':'unknown',counts:Array.isArray(items)?{selectedCount:selected.length}:undefined});
  return selected;
 }
 function finish({outcome='completed',generation}={}){
  if(closed)return null;closed=true;
  const value=natural(generation);
  const snapshot=freeze({version:1,boundary:'memory_recall_call',requestRef:ref(requestId),scope:requestScope,
   generation:{status:value===null?'unknown':'observed',value},outcome:OUTCOMES.has(outcome)?outcome:'unknown',steps,
   traceTruncated:truncated,unobserved:['resolved_model','model_input','model_output','external_delivery']});
  steps=[];usedRefs=0;
  if(typeof onTrace==='function')try{const pending=onTrace(snapshot);if(pending&&typeof pending.then==='function')Promise.resolve(pending).catch(()=>{});}catch{}
  return snapshot;
 }
 return Object.freeze({select,observe,finish});
}

// Shape/canonicalization only. No bearer token, scope grant or database authority.
import crypto from 'node:crypto';
import {AUTHORITY} from '../../sdk/js/wire.generated.mjs';

export const EXECUTION_RULES=AUTHORITY.execution;
export const SOURCE_RULES=AUTHORITY.source;
const matches=(pattern,value)=>typeof value==='string'&&value.match(new RegExp(pattern))?.[0]===value;
export function canonicalHex(value,{fold=false}={}){
  if(typeof value!=='string'||!matches(AUTHORITY.hexPattern,fold?value.toLowerCase():value))throw Error('INVALID_CANONICAL_ID');
  return fold?value.toLowerCase():value;
}
export function wireInteger(value){
  if(!Number.isSafeInteger(value)||value<0||value>AUTHORITY.maxSafeInteger)throw Error('INVALID_WIRE_INTEGER');
  return Object.is(value,-0)?0:value;
}
const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const fields=(value,expected)=>object(value)&&Object.keys(value).length===expected.length&&expected.every(k=>Object.hasOwn(value,k));
function stable(value){
  if(typeof value==='number'&&!Number.isFinite(value))throw Error('NON_FINITE_JSON');
  if(Array.isArray(value))return value.map(stable);
  if(object(value))return Object.fromEntries(Object.keys(value).sort().map(key=>[key,stable(value[key])]));
  return value;
}
export const canonical=value=>JSON.stringify(stable(value));
export function sourceRevokeShape(body){
  if(!fields(body,SOURCE_RULES.revokeFields)||!matches(AUTHORITY.chatPattern,body.conversationKey))throw Error('INVALID_SOURCE_REQUEST');
  const subjectId=canonicalHex(body.subjectId,{fold:true}),messageId=body.messageId;
  if(typeof messageId!=='string'||!messageId.length||messageId.length>SOURCE_RULES.maxMessageIdUtf16||/[\u0000-\u001f\u007f]/u.test(messageId)||
    [...messageId].some(c=>c.codePointAt(0)>=0xd800&&c.codePointAt(0)<=0xdfff))throw Error('INVALID_MESSAGE_ID');
  const expectedGeneration=wireInteger(body.expectedGeneration),conversationKey=body.conversationKey;
  return {conversationKey,subjectId,messageId,expectedGeneration,
    sourceId:crypto.createHash('sha256').update(conversationKey+'\0'+subjectId+'\0'+messageId,'utf8').digest('hex')};
}
export function sourceStatusShape(body){
  if(!fields(body,SOURCE_RULES.statusFields)||!matches(AUTHORITY.chatPattern,body.conversationKey)||
    !Array.isArray(body.observations)||body.observations.length>SOURCE_RULES.maxObservations)throw Error('INVALID_SOURCE_STATUS');
  const observations=new Map();
  for(const row of body.observations){
    if(!object(row))throw Error('INVALID_SOURCE_REFERENCE');
    const subjectId=canonicalHex(row.subjectId,{fold:true}),sourceId=canonicalHex(row.sourceId,{fold:true});
    observations.set(subjectId+'\0'+sourceId,{subjectId,sourceId});
  }
  return {conversationKey:body.conversationKey,observations:[...observations.values()]};
}
export function validateExecution(data){
  const r=EXECUTION_RULES;
  if(!fields(data,[...r.baseFields,'result'])||data.adapter!==r.adapter||typeof data.capability!=='string'||!Object.hasOwn(r.tools,data.capability)||
    typeof data.independent!=='boolean'||!Array.isArray(data.influencedBy)||data.influencedBy.length>r.maxInfluences)throw Error('INVALID_EXECUTION');
  for(const name of r.identityFields)canonicalHex(data[name]);
  for(const value of data.influencedBy)canonicalHex(value);
  const result=data.result;
  if(!fields(result,r.resultFields)||result.version!==2)throw Error('INVALID_EXECUTION_RESULT');
  for(const name of r.contextFields)canonicalHex(result[name]);
  const toolId=crypto.createHash('sha256').update(r.tools[data.capability]+'@'+r.adapter).digest('hex');
  if(typeof result.scope!=='string'||typeof data.outcome!=='string'||typeof result.reason!=='string'||data.toolId!==toolId||!r.scopes[data.capability].includes(result.scope)||
    !Object.hasOwn(r.reasons,data.outcome)||!r.reasons[data.outcome].includes(result.reason)||
    data.capability==='file_receive'&&data.outcome==='partial'||
    result.scope==='price_quotes'&&(data.outcome!=='unknown'||result.reason!=='unsupported_quotes'))throw Error('INVALID_EXECUTION_MEANING');
  return data;
}
export function executionBindingShape(body){
  if(!object(body))throw Error('INVALID_EXECUTION_BINDING');
  const data=Object.fromEntries(EXECUTION_RULES.fields.map(k=>[k,body[k]]));
  for(const name of EXECUTION_RULES.idFields)data[name]=canonicalHex(data[name]);
  if(!matches(AUTHORITY.chatPattern,data.chatKey))throw Error('INVALID_EXECUTION_CONVERSATION');
  for(const [name,limit] of Object.entries(EXECUTION_RULES.arrayLimits)){
    if(!Array.isArray(data[name])||data[name].length<1||data[name].length>limit)throw Error('INVALID_EXECUTION_REFERENCES');
    data[name]=[...new Set(data[name].map(value=>canonicalHex(value)))].sort();
  }
  data.expectedGeneration=wireInteger(data.expectedGeneration);data.observedAt=wireInteger(data.observedAt);
  data.execution=validateExecution(data.execution);
  return JSON.parse(canonical(data));
}

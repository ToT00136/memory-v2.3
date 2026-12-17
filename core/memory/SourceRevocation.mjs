import crypto from 'node:crypto';

import {sourceRevokeShape,sourceStatusShape,SOURCE_RULES} from '../contracts/wire.mjs';
const fault=(code,status=400)=>Object.assign(Error(code),{code,status});
export function sourceRevokeRequest(body){
 try{return sourceRevokeShape(body);}catch{throw fault('SOURCE_REVOKE_INVALID_REQUEST');}
}
export function sourceStatusRequest(body){
 try{return sourceStatusShape(body);}catch{throw fault('SOURCE_STATUS_INVALID_REQUEST');}
}

export async function readSourceManagementRequest(req){
  const chunks=[];let bytes=0;
  for await(const chunk of req){bytes+=chunk.length;if(bytes>SOURCE_RULES.maxBodyBytes)throw fault('SOURCE_REQUEST_TOO_LARGE',413);chunks.push(chunk);}
  try{return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(chunks)));}catch{throw fault('SOURCE_REQUEST_INVALID_JSON');}
}

// Authentication belongs to the existing native HTTP boundary. This controller
// accepts only its already authenticated local caller and never an owner claim.
export function createSourceRevocationControl({bridge,isAllowed,invalidate,persistRevocation,observeGeneration=()=>{}}={}){
  const check=key=>{if(isAllowed?.(key)!==true)throw fault('SOURCE_CHAT_NOT_ALLOWED',403);};
  return {
    async revoke(body){
      const request=sourceRevokeRequest(body),key=request.conversationKey;check(key);
      // Fence already running/preparing work before the authoritative await.
      invalidate(key);
      const result=await bridge.revokeSource(key,{subjectId:request.subjectId,sourceId:request.sourceId,expectedGeneration:request.expectedGeneration});
      check(key);
      if(result?.stale===true&&result.ok===false)return result;
      if(result?.ok!==true||!(result.sourceRevoked===true||result.alreadyRevoked===true)||!Number.isSafeInteger(result.generation)||result.generation<0)throw fault('SOURCE_REVOKE_UNAVAILABLE',503);
      persistRevocation({conversationKey:key,subjectId:request.subjectId,sourceId:request.sourceId});
      invalidate(key);
      return {...result,sourceId:request.sourceId};
    },
    async status(body){
      const {conversationKey:key,observations}=sourceStatusRequest(body);check(key);
      const result=await bridge.sourceStatus(key,observations);check(key);observeGeneration(key,result);return result;
    }
  };
}

// Transport authentication proves possession of the existing local token only.
export function localTransportAuthenticated(token,header){
 if(typeof token!=='string'||!token||typeof header!=='string'||!/^Bearer /i.test(header))return false;
 const supplied=Buffer.from(String(header??'').replace(/^Bearer /i,'')),expected=Buffer.from(String(token));
 return supplied.length===expected.length&&crypto.timingSafeEqual(supplied,expected);
}
export function consumeSourceGeneration({profiles,mappings,slots={},key,invalidate,retire,persist},status){
 if(status?.ok!==true||!Number.isSafeInteger(status.generation)||status.generation<0)throw fault('SOURCE_STATUS_UNAVAILABLE',503);
 const profile=profiles[key]??={},prior=profile.sourceGeneration;
 if(status.notApplicable===true){
  if(prior!==undefined||(profile.sourceRevocationEpoch??0)>0||profile.sourceRevocation)throw fault('SOURCE_STATUS_UNAVAILABLE',503);
  return {retired:false,generation:0,notApplicable:true};
 }
 if(Number.isSafeInteger(prior)&&status.generation<prior)throw fault('SOURCE_GENERATION_REGRESSED',503);
 let retired=false;
 if((mappings[key]||slots[key])&&(!Number.isSafeInteger(prior)||prior!==status.generation)){
  invalidate(key);retire(key);retired=true;
 }
 profiles[key].sourceGeneration=status.generation;persist();return {retired,generation:status.generation};
}

import crypto from 'node:crypto';
import {canonicalHex,canonical,executionBindingShape,wireInteger,EXECUTION_RULES} from '../contracts/wire.mjs';
const isHexId=value=>{try{canonicalHex(value);return true;}catch{return false;}};
export const canonicalExecution=canonical;
export const executionBinding=executionBindingShape;
// Code-injected, separate producer secret. Never reads the local bearer token.
export function createExecutionAttester({secret,issuerId,accounts,now=Date.now}={}){
 if(!Buffer.isBuffer(secret)||secret.length<32||!isHexId(issuerId)||!Array.isArray(accounts)||!accounts.length||accounts.some(a=>!isHexId(a)))throw Error('EXPLICIT_EXECUTION_PRODUCER_CONFIGURATION_REQUIRED');
 const key=Buffer.from(secret),scopes=new Set(accounts);
 return Object.freeze({attest(body){
  let binding;
  try{binding=executionBinding(body);}catch{throw Error('EXECUTION_PRODUCER_SCOPE_DENIED');}
  if(!scopes.has(binding.accountScope))throw Error('EXECUTION_PRODUCER_SCOPE_DENIED');
  const receipt={version:1,issuerId,issuedAt:wireInteger(now()),nonce:crypto.randomBytes(32).toString('hex')};
  const signature=crypto.createHmac('sha256',key).update(EXECUTION_RULES.signaturePrefix+canonicalExecution({binding,receipt})).digest('hex');
  return {...receipt,signature};
 }});
}
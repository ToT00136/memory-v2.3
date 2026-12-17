// Trusted-code/transport provenance, never an HTTP-request owner assertion.
import crypto from 'node:crypto';
const trusted=new WeakSet(),HEX=/^[a-f0-9]{64}$/;
const hash=value=>crypto.createHash('sha256').update(JSON.stringify(value)).digest('hex');
const scopeIds=(account,chat,subjects)=>typeof account==='string'&&/^[a-f0-9]{64}$/i.test(account)&&typeof chat==='string'&&!!chat&&Array.isArray(subjects)&&subjects.length>0&&subjects.every(id=>typeof id==='string'&&/^[a-f0-9]{64}$/i.test(id));
export const physicalScopeBinding=(account,chat,subjects,need)=>{
 if(!scopeIds(account,chat,subjects)||typeof need!=='string'||!need)throw new TypeError('invalid resident scope');
 return hash(['resident_scope_v2',account,chat,[...new Set(subjects)].sort(),need]);
};
export const validBinding=value=>!!value&&typeof value==='object'&&!Array.isArray(value)&&value.version===2&&['study_language','diet_preference','hobby','reply_style'].includes(value.needKey)&&typeof value.managed==='boolean'&&['physicalScopeBinding','identityBinding','storeEpoch','revision'].every(k=>typeof value[k]==='string'&&HEX.test(value[k]));
export const trustedResidentResult=result=>!!result&&trusted.has(result);
export function markResidentResult(result){if(result&&typeof result==='object')trusted.add(result);return result;}
export function residentCopy(original,changes){const copy={...original,...changes};if(trusted.has(original))trusted.add(copy);return copy;}
export function admissionFor(result,account,chat,subjects,need){
 if(!trusted.has(result))return null;
 if(!scopeIds(account,chat,subjects)||typeof need!=='string'||!need)return null;
 const binding=result.residentBindings?.[need];
 return validBinding(binding)&&binding.needKey===need&&binding.physicalScopeBinding===physicalScopeBinding(account,chat,subjects,need)&&binding.identityBinding===result.readIdentity?Object.freeze({...binding}):null;
}
export function observationFor(result,account,chat,subjects){
 if(!trusted.has(result)||!scopeIds(account,chat,subjects)||subjects.length!==1)return null;
 const binding=result.observationBinding;
 return binding?.version===1&&binding.purpose==='shadow_observation'&&Number.isSafeInteger(binding.generation)&&binding.generation>=0&&binding.generation===result.generation&&
  ['physicalScopeBinding','identityBinding','storeEpoch','revision'].every(k=>typeof binding[k]==='string'&&HEX.test(binding[k]))&&
  binding.physicalScopeBinding===physicalScopeBinding(account,chat,subjects,'shadow_observation')&&binding.identityBinding===result.readIdentity?Object.freeze({...binding}):null;
}

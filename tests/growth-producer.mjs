// Independent synthetic host producer, matching growth_protocol_fixture.py.
// The memory transport token cannot sign execution evidence.
import crypto from 'node:crypto';
const secret=Buffer.from('round-two synthetic producer key!');
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
const canonical=value=>JSON.stringify(value,(_key,item)=>item&&typeof item==='object'&&!Array.isArray(item)?Object.fromEntries(Object.keys(item).sort().map(key=>[key,item[key]])):item);
export const executionAuthority={attest:async body=>{
 const binding=Object.fromEntries(['accountScope','chatKey','logicalId','subjectIds','sourceIds','batchId','expectedGeneration','observedAt','execution'].map(key=>[key,body[key]]));
 binding.subjectIds=[...new Set(binding.subjectIds)].sort();binding.sourceIds=[...new Set(binding.sourceIds)].sort();
 const receipt={version:1,issuerId:hash('round-two synthetic producer'),issuedAt:Date.now(),nonce:hash('nonce:'+body.execution.executionId)};
 const signature=crypto.createHmac('sha256',secret).update('execution/producer/v1\0'+canonical({binding,receipt})).digest('hex');
 return {...receipt,signature};
}};

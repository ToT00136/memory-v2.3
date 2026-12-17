import test from 'node:test';
import assert from 'node:assert/strict';
import {makeExtractionContract,stabilizeProfileKinds} from '../memory-extraction-contract.mjs';

const payload={batchId:'b',observations:[
 {subjectId:'a'.repeat(64),subject:'A source label',sourceId:'1'.repeat(64),text:'I prefer concise answers',at:10},
 {subjectId:'b'.repeat(64),subject:'B source label',sourceId:'2'.repeat(64),text:'I am learning Go',at:11}
],existingFacts:[]};
test('aliases bind model output back to immutable original identifiers and source display names',()=>{
 const c=makeExtractionContract(payload);assert.deepEqual(c.modelPayload.observations.map(x=>[x.subjectId,x.sourceId]),[['p1','s1'],['p2','s2']]);
 const got=c.rebind([{subjectId:'p1',subject:'invented',kind:'preference',content:'Concise answers',importance:.7,confidence:.9,sourceIds:['s1']}]);
 assert.equal(got.items[0].subjectId,'a'.repeat(64));assert.equal(got.items[0].subject,'A source label');assert.deepEqual(got.items[0].sourceIds,['1'.repeat(64)]);
});
test('stable profile kind drift is normalized only for a unique same-subject slot match',()=>{
 const input=[{subjectId:'a',kind:'fact',slot:'reply_style'},{subjectId:'b',kind:'fact',slot:'reply_style'},{subjectId:'a',kind:'fact',slot:'custom_event'}];
 const old=[{subjectId:'a',kind:'preference',slot:'reply_style'}];
 const result=stabilizeProfileKinds(input,old);assert.equal(result[0].kind,'preference');assert.equal(result[1].kind,'fact');assert.equal(result[2].kind,'fact');
});
test('unknown aliases, cross-subject sources and malformed source fields are rejected',()=>{
 const c=makeExtractionContract(payload);const r=c.rebind([
 {subjectId:'p9',sourceIds:['s1']},{subjectId:'p1',sourceIds:['s2']},{subjectId:'p1',sourceIds:'s1'}
 ]);assert.equal(r.items.length,0);assert.equal(r.invalid,3);
});
test('model payload uses opaque short aliases and does not mutate original observations',()=>{
 const before=structuredClone(payload),c=makeExtractionContract(payload);assert.ok(!JSON.stringify(c.modelPayload).includes('a'.repeat(64)));assert.deepEqual(payload,before);
});
test('rebind uses a captured source snapshot even if caller mutates observations later',()=>{
 const c=makeExtractionContract(payload);payload.observations[0].subject='changed';payload.observations[0].subjectId='changed';
 const r=c.rebind([{subjectId:'p1',sourceIds:['s1'],kind:'fact'}]);assert.equal(r.items[0].subject,'A source label');assert.equal(r.items[0].subjectId,'a'.repeat(64));
 payload.observations[0].subject='A source label';payload.observations[0].subjectId='a'.repeat(64);
});
test('a source identifier shared across different members cannot bind a proposal',()=>{
 const p={observations:[{subjectId:'a'.repeat(64),subject:'A',sourceId:'f'.repeat(64)},{subjectId:'b'.repeat(64),subject:'B',sourceId:'f'.repeat(64)}]};
 const c=makeExtractionContract(p);assert.equal(c.rebind([{subjectId:'p1',sourceIds:['s1']}]).items.length,0);
});
test('missing items field differs from explicit empty proposals',()=>{
 const c=makeExtractionContract(payload);assert.deepEqual(c.rebind(undefined),{items:[],invalid:1});assert.deepEqual(c.rebind([]),{items:[],invalid:0});
});

import {fileURLToPath} from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPythonSync} from './python-runtime.mjs';
import {makeExtractionContract,normalizeFactSlots} from '../core/memory/FactExtraction.mjs';
import {createMemoryArbiter} from '../core/memory/MemoryArbiter.mjs';

const account='a'.repeat(64),subject='b'.repeat(64),source='c'.repeat(64),at=1800000000000;
function arbiter(decisions){
 class Assembler {constructor(){this.text='';this.finish={kind:'stop'};}push(c){this.text+=c.text;}blocks(){return [{type:'text',text:this.text}];}}
 return createMemoryArbiter({ctx:{get(){return {async *stream(){yield {type:'text-delta',text:JSON.stringify({decisions})};}};}},BlockAssembler:Assembler,createUserMessage:x=>x,log:{debug(){}}});
}

for(const text of [
 '更正一下，我已经搬去柏林了。我不喜欢辣味。',
 '更正一下，我已经搬去柏林了，我不喜欢辣味。',
 '我不喜欢辣味。更正一下，我已经搬去柏林了。',
])test('a model cannot borrow another slot correction cue: '+text,async t=>{
 const arb=arbiter([{candidateId:'candidate-0',action:'supersede',supersedesId:'taste'}]);t.after(()=>arb.dispose());
 const result=await arb.arbitrate({observations:[{subjectId:subject,sourceId:source,text}],
  items:[{subjectId:subject,kind:'preference',slot:'diet_preference',content:'用户不喜欢辣味',sourceIds:[source]}],
  existingFacts:[{id:'taste',subjectId:subject,kind:'preference',slot:'diet_preference',content:'用户喜欢辣味'}]});
 assert.equal(result.items.length,1);
 assert.equal(result.items[0].supersedes,undefined);
});

test('a local correction remains valid beside an unrelated correction',async t=>{
 const arb=arbiter([{candidateId:'candidate-0',action:'supersede',supersedesId:'taste'}]);t.after(()=>arb.dispose());
 const result=await arb.arbitrate({observations:[{subjectId:subject,sourceId:source,text:'更正一下，我已经搬去柏林了。更正，我不喜欢辣味。'}],
  items:[{subjectId:subject,kind:'preference',slot:'diet_preference',content:'用户不喜欢辣味',sourceIds:[source]}],
  existingFacts:[{id:'taste',subjectId:subject,kind:'preference',slot:'diet_preference',content:'用户喜欢辣味'}]});
 assert.equal(result.items[0].supersedes,'taste');
});

test('an open-object correction cannot change the candidate predicate',async t=>{
 const arb=arbiter([{candidateId:'candidate-0',action:'supersede',supersedesId:'study'}]);t.after(()=>arb.dispose());
 const result=await arb.arbitrate({observations:[{subjectId:subject,sourceId:source,text:'不是Rust，是Go。'}],
  items:[{subjectId:subject,kind:'fact',slot:'study_language',content:'用户喜欢Go',sourceIds:[source]}],
  existingFacts:[{id:'study',subjectId:subject,kind:'fact',slot:'study_language',content:'用户学习Rust'}]});
 assert.equal(result.items[0].supersedes,undefined);
});

test('extraction aliases and arbitration cannot make a negated source a positive canonical fact',async t=>{
 const observation={subjectId:subject,subject:'用户',sourceId:source,text:'我不喜欢咖啡。',role:'user',at};
 const contract=makeExtractionContract({batchId:'v305',observations:[observation]});
 const rebound=contract.rebind([{subjectId:'p1',kind:'fact',slot:'food_preference',content:'用户喜欢咖啡',claimText:observation.text,sourceIds:['s1']}]);
 assert.equal(rebound.invalid,0);
 const arb=arbiter([]);t.after(()=>arb.dispose());
 const result=await arb.arbitrate({observations:[observation],items:normalizeFactSlots(rebound.items),existingFacts:[]});
 const body={accountScope:account,chatKey:'wechat:private:305',requestId:'v305',expectedGeneration:0,
  items:result.items,sourceRecords:[{subjectId:subject,sourceId:source,text:observation.text,role:'user',observedAt:at}]};
 const child=spawnPythonSync(['-B',fileURLToPath(new URL('./v305-canonical-fixture.py',import.meta.url)),JSON.stringify(body)],{
  encoding:'utf8',timeout:5000});
 assert.equal(child.status,0,child.stderr);assert.equal(child.stderr,'');
 const stored=JSON.parse(child.stdout);
 assert.equal(stored.result.stored,0);
 assert.equal(stored.result.rejected[0].reason,'source polarity mismatch');
 assert.deepEqual(stored.rows,[]);
});

import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryArbiter} from '../memory-arbiter.mjs';

const id=n=>String(n).padStart(64,'0');
function mockLLM(response,{fail=false}={}){
 const calls=[];
 class Assembler { constructor(){this.text='';this.finish={kind:'stop'};} push(c){if(c.type==='text-delta')this.text+=c.text;} blocks(){return [{type:'text',text:this.text}];} }
 const ctx={get(name){assert.equal(name,'llm');return {async *stream(opts){calls.push(opts);assert.deepEqual(opts.tools,[]);if(fail)throw Error('offline');yield {type:'text-delta',text:JSON.stringify(response)};}};}};
 return {ctx,calls,BlockAssembler:Assembler,createUserMessage:x=>x};
}
const candidate=(content,slot='study')=>({subjectId:id(1),subject:'群友',kind:'fact',slot,content,importance:.7,confidence:.9,sourceIds:[id(9)]});
const old=(content,slot='study')=>({id:'old-1',subjectId:id(1),subject:'群友',kind:'fact',slot,content});

test('parallel facts remain independent and need no model arbitration',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'omit_duplicate'}]});
 const arb=createMemoryArbiter(mock);
 const result=await arb.arbitrate({items:[candidate('正在学 Rust'),candidate('正在学 Go')],existingFacts:[old('学 Rust')]});
 assert.deepEqual(result.items.map(x=>x.content),['正在学 Rust','正在学 Go']); assert.equal(mock.calls.length,0);
});
test('an exact existing fact is confirmed at the store so recency and archive state can refresh',async()=>{
 const arb=createMemoryArbiter({});
 const result=await arb.arbitrate({items:[candidate('喜欢喝咖啡')],existingFacts:[old('喜欢喝 咖啡')]});
 assert.equal(result.items.length,1); assert.equal(result.decisions[0].action,'confirmed_duplicate');
});
test('same-batch exact duplicates are reduced to one candidate',async()=>{
 const arb=createMemoryArbiter({});
 const result=await arb.arbitrate({items:[candidate('喜欢喝咖啡'),candidate('喜欢喝 咖啡')]});
 assert.equal(result.items.length,1); assert.equal(result.decisions[0].action,'omit_duplicate');
});
test('model cannot discard an existing exact confirmation needed to refresh its store state',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'omit_duplicate'},{candidateId:'candidate-1',action:'keep'}]});
 const arb=createMemoryArbiter(mock);
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'更正，我改学 Go'}],items:[candidate('学 Rust'),candidate('改学 Go')],existingFacts:[old('学 Rust')]});
 assert.ok(result.items.some(x=>x.content==='学 Rust'));
 assert.ok(result.decisions.some(x=>x.action==='confirmed_duplicate'));
});
test('negation and time/entity changes are not deduped by similarity',async()=>{
 const arb=createMemoryArbiter({});
 const result=await arb.arbitrate({items:[candidate('不喜欢咖啡')],existingFacts:[old('喜欢咖啡')]});
 assert.equal(result.items.length,1);
});
test('model supersedes only same-subject slot with explicit correction cue',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'old-1'}]});
 const arb=createMemoryArbiter(mock);
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'更正一下，我改学 Go 了'}],items:[candidate('现在改学 Go')],existingFacts:[old('正在学 Rust')]});
 assert.equal(result.items[0].supersedes,'old-1'); assert.equal(mock.calls.length,1);
});
test('no explicit cue or identity mismatch cannot supersede old fact',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'old-1'}]});
 const arb=createMemoryArbiter(mock);
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'我在学 Go'}],items:[candidate('学 Go')],existingFacts:[old('学 Rust')]});
 assert.equal(result.items[0].supersedes,undefined);
});
test('correction from a different source message cannot supersede the candidate source',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'old-1'}]});
 const arb=createMemoryArbiter(mock);
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(8),text:'更正一下，我改学 Go 了'},{subjectId:id(1),sourceId:id(9),text:'另外我也学 Go'}],items:[candidate('学 Go')],existingFacts:[old('学 Rust')]});
 assert.equal(result.items[0].supersedes,undefined);
});
test('explicitly completed same-slot commitment can be superseded by an event',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'commitment-1'}]});
 const arb=createMemoryArbiter(mock);
 const previous={...old('需要归还图书','return_book'),id:'commitment-1',kind:'commitment'};
 const done={...candidate('图书已归还','return_book'),kind:'event'};
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'这本图书已经归还了'}],items:[done],existingFacts:[previous]});
 assert.equal(result.items[0].supersedes,'commitment-1');
});
test('commitment cannot be superseded by an event without explicit completion/cancellation',async()=>{
 const mock=mockLLM({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'commitment-1'}]});
 const arb=createMemoryArbiter(mock);
 const previous={...old('需要归还图书','return_book'),id:'commitment-1',kind:'commitment'};
 const planned={...candidate('准备归还图书','return_book'),kind:'event',supersedes:'commitment-1'};
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'我计划明天归还图书'}],items:[planned],existingFacts:[previous]});
 assert.equal(result.items[0].supersedes,undefined);
});
test('bad model decision and LLM failure preserve extracted and old facts',async()=>{
 const wrong=mockLLM({decisions:[{candidateId:'invented',action:'omit_duplicate'}]});
 const a=createMemoryArbiter(wrong); const first=await a.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'更正改成 Go'}],items:[candidate('学 Go')],existingFacts:[old('学 Rust')]});
 assert.equal(first.items.length,1); assert.equal(first.items[0].supersedes,undefined);
 const failing=mockLLM({}, {fail:true}); const b=createMemoryArbiter(failing); const second=await b.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'更正改成 Go'}],items:[candidate('学 Go')],existingFacts:[old('学 Rust')]});
 assert.equal(second.status,'fallback'); assert.equal(second.items.length,1); assert.equal(second.items[0].supersedes,undefined);
});
test('arbitrate strips unapproved supersedes even when the model fails',async()=>{
 const mock=mockLLM({}, {fail:true}),arb=createMemoryArbiter(mock);
 const input={...candidate('改学 Go'),supersedes:'old-1'};
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'更正，我改学 Go'}],items:[input],existingFacts:[old('学 Rust')]});
 assert.equal(result.items.length,1);assert.equal(result.items[0].supersedes,undefined);
});
test('arbiter timeout resolves from the dynamic policy value and fails open',async()=>{
 let configured=0;
 class Assembler {constructor(){this.finish={kind:'stop'};}push(){}blocks(){return [{type:'text',text:'{}'}];}}
 const ctx={get:()=>({async *stream({signal}){await new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(Error('aborted')),{once:true}));}})};
 const arb=createMemoryArbiter({ctx,createUserMessage:x=>x,BlockAssembler:Assembler,timeoutMs:()=>{configured++;return 10;},log:{debug(){}}});
 const result=await arb.arbitrate({observations:[{subjectId:id(1),sourceId:id(9),text:'更正，我改学 Go'}],items:[{...candidate('改学 Go'),supersedes:'old-1'}],existingFacts:[old('学 Rust')]});
 assert.equal(configured,1);assert.equal(result.status,'fallback');assert.equal(result.items[0].supersedes,undefined);
});

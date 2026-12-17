import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryArbiter} from '../core/memory/MemoryArbiter.mjs';

const sid='a'.repeat(64), src='b'.repeat(64), srcOther='c'.repeat(64);
const peerId='positive-fact', selectedId='negative-fact';
const selectedText='更正一下，现在明确按不喜欢辣味来记，之前说喜欢的那条作废。';
const current={id:selectedId,subjectId:sid,kind:'preference',slot:'diet_preference',content:'用户不喜欢辣味',status:'current',archived:false,claimState:'disputed',conflictIds:[peerId]};
const peer={id:peerId,subjectId:sid,kind:'preference',slot:'diet_preference',content:'用户喜欢辣味',status:'current',archived:false,claimState:'disputed',conflictIds:[selectedId]};
const observation=(sourceId,text,subjectId=sid)=>({sourceId,subjectId,text});
const candidate=(overrides={})=>({subjectId:sid,kind:'preference',slot:'diet_preference',content:'用户不喜欢辣味',claimText:'不喜欢辣味',sourceIds:[src],importance:.8,confidence:.95,...overrides});
function mock(response='{"decisions":[]}',fail=false){
 class Assembler{constructor(){this.text='';this.finish={kind:'stop'};}push(c){if(c.type==='text-delta')this.text+=c.text;}blocks(){return[{type:'text',text:this.text}];}}
 const calls=[];
 const ctx={get(){return{async *stream(opts){calls.push(opts);if(fail)throw Error('offline');yield{type:'text-delta',text:response};}};}};
 return{ctx,calls,BlockAssembler:Assembler,createUserMessage:x=>x};
}

test('source-selected unique exact disputed value supersedes its one opposite without an arbiter call',async()=>{
 const m=mock(),arb=createMemoryArbiter(m);
 const result=await arb.arbitrate({observations:[observation(src,selectedText)],items:[candidate()],existingFacts:[current,peer]});
 assert.equal(result.items.length,1);assert.equal(result.items[0].supersedes,peerId);
 assert.ok(result.decisions.some(d=>d.reason==='explicit_unique_disputed_value'));
 assert.equal(result.status,'rules');assert.equal(m.calls.length,0);
});

test('an unrelated extractor claimText cannot authorize superseding this candidate',async()=>{
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 const result=await arb.arbitrate({observations:[observation(src,'更正一下，我改学 Go。')],items:[candidate({claimText:'更正一下，我改学 Go'})],existingFacts:[current,peer]});
 assert.equal(result.items[0].supersedes,undefined);
});

test('sole old-statement retraction wrapper reuses the source-selected canonical value',async()=>{
 const wrapped=candidate({content:'用户明确不喜欢辣味，之前说喜欢辣味的说法作废',claimText:selectedText});
 const arb=createMemoryArbiter(mock());
 const result=await arb.arbitrate({observations:[observation(src,selectedText)],items:[wrapped],existingFacts:[current,peer]});
 assert.equal(result.status,'rules');
 assert.equal(result.items[0].content,current.content);
 assert.equal(result.items[0].supersedes,peerId);
});

test('wrapper canonicalization rejects extra facts and meaningful time qualifiers',async()=>{
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 const extra=candidate({content:'用户明确不喜欢辣味，之前说喜欢辣味的说法作废，而且不爱香菜',claimText:selectedText});
 const withExtra=await arb.arbitrate({observations:[observation(src,selectedText)],items:[extra],existingFacts:[current,peer]});
 assert.equal(withExtra.items[0].supersedes,undefined);
 const qualified=candidate({content:'用户明确现在不喜欢辣味，之前说喜欢辣味的说法作废',claimText:selectedText});
 const withTime=await arb.arbitrate({observations:[observation(src,selectedText)],items:[qualified],existingFacts:[current,peer]});
 assert.equal(withTime.items[0].supersedes,undefined);
});

test('correction language in another source cannot authorize this candidate',async()=>{
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 const result=await arb.arbitrate({observations:[observation(src,'我不喜欢辣味。'),observation(srcOther,'更正一下，我改学 Go。')],items:[candidate()],existingFacts:[current,peer]});
 assert.equal(result.items[0].supersedes,undefined);
});

test('correction language about another clause or slot does not supersede a taste fact',async()=>{
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 const result=await arb.arbitrate({observations:[observation(src,'更正一下，我已经搬去柏林了。我不喜欢辣味。')],items:[candidate()],existingFacts:[current,peer]});
 assert.equal(result.items[0].supersedes,undefined);
});

test('quoted, code, and blockquoted correction examples do not count as user correction',async()=>{
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 for(const text of ['示例：“更正一下，现在明确按不喜欢辣味来记，之前说喜欢的那条作废。”','`更正一下，现在明确按不喜欢辣味来记，之前说喜欢的那条作废。`','> 更正一下，现在明确按不喜欢辣味来记，之前说喜欢的那条作废。']){
  const result=await arb.arbitrate({observations:[observation(src,text)],items:[candidate()],existingFacts:[current,peer]});assert.equal(result.items[0].supersedes,undefined,text);
 }
});

test('multiple disputed peers and temporal qualifier mismatch remain unresolved',async()=>{
 const extra={...peer,id:'other-opposite'};
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 const ambiguous={...current,conflictIds:[peerId,extra.id]};
 const many=await arb.arbitrate({observations:[observation(src,selectedText)],items:[candidate()],existingFacts:[ambiguous,peer,extra]});
 assert.equal(many.items[0].supersedes,undefined);
 const timePeer={...peer,content:'用户以前喜欢辣味'};
 const time=await arb.arbitrate({observations:[observation(src,selectedText)],items:[candidate()],existingFacts:[current,timePeer]});
 assert.equal(time.items[0].supersedes,undefined);
});

test('subject, kind, and slot mismatch cannot produce deterministic replacement',async()=>{
 const arb=createMemoryArbiter({...mock('',true),log:{debug(){}}});
 const wrong=[{...peer,subjectId:'d'.repeat(64)},{...peer,kind:'fact'},{...peer,slot:'food'}];
 for(const p of wrong){const selected={...current,conflictIds:[p.id]};const result=await arb.arbitrate({observations:[observation(src,selectedText)],items:[candidate()],existingFacts:[selected,p]});assert.equal(result.items[0].supersedes,undefined);}
});

test('postposed rejected value authorizes a clear replacement with a stubbed decision',async()=>{
 const m=mock(JSON.stringify({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'rust'}]}));
 const arb=createMemoryArbiter(m);
 const result=await arb.arbitrate({observations:[observation(src,'我学的是Go，不是Rust。')],
  items:[candidate({kind:'fact',slot:'study_language',content:'用户学的是Go'})],
  existingFacts:[{id:'rust',subjectId:sid,kind:'fact',slot:'study_language',content:'用户学的是Rust'}]});
 assert.equal(result.items[0].supersedes,'rust');
 for(const text of ['我可能学的是Go，不是Rust。','朋友说，我学的是Go，不是Rust。','“我学的是Go，不是Rust。”']){
  const guarded=createMemoryArbiter(mock(JSON.stringify({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:'rust'}]})));
  const held=await guarded.arbitrate({observations:[observation(src,text)],items:[candidate({kind:'fact',slot:'study_language',content:'用户学的是Go'})],existingFacts:[{id:'rust',subjectId:sid,kind:'fact',slot:'study_language',content:'用户学的是Rust'}]});
  assert.equal(held.items[0].supersedes,undefined,text);
 }
 // Existing open-object forms are controls for the new postposed form.
 for(const [text,content,oldContent,slot] of [
  ['不是Rust，是我自己写的一个小脚本语言。','用户使用我自己写的一个小脚本语言','用户使用Rust','used_language'],
  ['我说的不是那家店，是公司楼下新开的面馆。','用户说的是公司楼下新开的面馆','用户说的是那家店','restaurant'],
 ]){
  const arb=createMemoryArbiter(mock(JSON.stringify({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:peerId}]})));
  const result=await arb.arbitrate({observations:[observation(src,text)],items:[candidate({content,slot})],existingFacts:[{...peer,content:oldContent,slot}]});
  assert.equal(result.items[0].supersedes,peerId);
 }
});

test('uncertain open object correction cannot supersede despite a stubbed decision',async()=>{
 const arb=createMemoryArbiter(mock(JSON.stringify({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:peerId}]})));
 const result=await arb.arbitrate({observations:[observation(src,'不是Rust，可能是我自己写的一个小脚本语言。')],
  items:[candidate({content:'用户使用我自己写的一个小脚本语言',slot:'used_language'})],
  existingFacts:[{...peer,content:'用户使用Rust',slot:'used_language'}]});
 assert.equal(result.items[0].supersedes,undefined);
});

for (const text of ['可能现在明确按不喜欢辣味来记。','现在明确按不喜欢辣味来记？']) test('deterministic selection rejects uncertain authority: '+text,async()=>{
 const m=mock(JSON.stringify({decisions:[{candidateId:'candidate-0',action:'supersede',supersedesId:peerId}]})),arb=createMemoryArbiter(m);
 const result=await arb.arbitrate({observations:[observation(src,text)],items:[candidate()],existingFacts:[current,peer]});
 assert.equal(result.items[0].supersedes,undefined);
 assert.equal(m.calls.length,1);
});

for(const fault of ['provider-error','timeout','malformed','partial','oversize','omit-selected']) test('mixed deterministic correction survives '+fault,async()=>{
 let signal;
 class Assembler {constructor(){this.text='';this.finish={kind:fault==='partial'?'length':'stop'};}push(c){this.text+=c.text;}blocks(){return [{type:'text',text:this.text}];}}
 const response=fault==='malformed'?'{':fault==='oversize'?'x'.repeat(12001):JSON.stringify({decisions:[{candidateId:'candidate-0',action:'omit_duplicate'}]});
 const ctx={get(){return {async *stream(options){signal=options.signal;
  if(fault==='provider-error')throw Error('synthetic provider failure');
  if(fault==='timeout')await new Promise((resolve,reject)=>{const timer=setTimeout(resolve,1000);signal.addEventListener('abort',()=>{clearTimeout(timer);reject(signal.reason);},{once:true});});
  yield {type:'text-delta',text:response};
 }};}};
 const arb=createMemoryArbiter({ctx,BlockAssembler:Assembler,createUserMessage:x=>x,timeoutMs:5,log:{debug(){}}});
 const other=candidate({content:'用户改学 Go',kind:'fact',slot:'study_language',supersedes:'rust'});
 const result=await arb.arbitrate({observations:[observation(src,selectedText)],items:[candidate(),other],existingFacts:[current,peer,{id:'rust',subjectId:sid,kind:'fact',slot:'study_language',content:'用户学 Rust'}]});
 assert.equal(result.status,fault==='omit-selected'?'model':'fallback');
 assert.equal(result.items.length,2);
 assert.equal(result.items[0].content,current.content);
 assert.equal(result.items[0].supersedes,peerId);
 assert.equal(result.items[1].supersedes,undefined);
 if(fault==='timeout')assert.equal(signal.aborted,true);
 arb.dispose();
});

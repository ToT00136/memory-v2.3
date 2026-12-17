import test from 'node:test';
import assert from 'node:assert/strict';
import {reviewReplyGrounding} from '../core/dialogue/ReplyGrounding.mjs';
import {createReplyReviewStream} from '../platform/packages/dsh-social-bridge-plugin/reply-review-stream.mjs';

const sessionId='social-'+ '1'.repeat(32),batchId='b'.repeat(64),subjectId='c'.repeat(64);
const source={subjectId,sourceId:'d'.repeat(64),text:'我不太喜欢辣味。',sourceText:'我不太喜欢辣味。'};
const fact={id:'fact-1',subjectId,kind:'preference',content:'用户不太喜欢辣味',status:'current',archived:false,claimState:'current',hasEvidence:true};
const contract={mode:'answer',facet:'preference',closedFact:true,anchors:[{kind:'preference',predicate:'不太喜欢'}]};
const turn=({workMode='social',memoryItems=[fact],observations=[source],contractValue=contract,batch=batchId}={})=>({batchId:batch,workMode,originalQuery:'我喜欢辣味吗？',memoryObservations:observations,memoryRecall:{answerContract:contractValue,items:memoryItems}});
const inputMessage=(id=batchId)=>({role:'user',content:[{type:'text',text:'我喜欢辣味吗？'}],source:{kind:'wechat-social-bridge',socialBatchId:id}});
const options=(patch={})=>({provider:'deepseek-account',model:'deepseek-flash',sessionId,messages:[inputMessage()],system:'Existing persona system.',tools:[{name:'test-tool',description:'Tool available in normal turns.',parameters:{type:'object'}}],...patch});
const textChunk=text=>({type:'text-delta',index:0,text});
const usage=(inputTokens=10,outputTokens=5)=>({type:'usage',usage:{inputTokens,outputTokens,totalTokens:inputTokens+outputTokens}});
const finish=()=>({type:'finish',reason:{kind:'stop'},replayState:{response:{kind:'deepseek-messages',version:1,model:'deepseek-flash'},blocks:[]}});
const stream=async function*(chunks){for(const chunk of chunks)yield chunk;};
class BlockAssembler{
 constructor(){this.parts=[];this.finish=undefined;}
 push(chunk){if(chunk.type==='text-delta'){this.parts[chunk.index]??={type:'text',text:''};this.parts[chunk.index].text+=chunk.text;}else if(chunk.type==='tool-call')this.parts[chunk.index]={type:'tool-call'};else if(chunk.type==='finish')this.finish=chunk.reason;}
 blocks(){return this.parts.filter(Boolean);}
}
function make({draft='RESPOND: 不太喜欢吧，辣味你吃得少。',repair='RESPOND: 你不太喜欢辣味。',state=turn(),allowed=true,repairError=false,repairMode='ok',repairUsage={inputTokens:20,outputTokens:7},repairTimeoutMs=15000,afterFirstRead,debug=false}={}){
 const calls=[],reports=[];let readCount=0;
 const ctx={get(name){assert.equal(name,'llm');return {stream(request){calls.push(request);assert.equal(request.provider,'deepseek-account','repair uses the configured account provider');return stream(repairError?[{type:'finish',reason:{kind:'error',failure:{code:'REPAIR_TEST_FAILURE',message:'repair failed'}}}]:repairMode==='hanging'?abortedStream(request.signal):repairUsage===null?[textChunk(repair),finish()]:[textChunk(repair),{type:'usage',usage:{inputTokens:repairUsage.inputTokens,outputTokens:repairUsage.outputTokens,totalTokens:repairUsage.inputTokens+repairUsage.outputTokens}},finish()]);}};}};
 const wrapper=createReplyReviewStream({ctx,provider:'deepseek-account',createUserMessage:message=>message,BlockAssembler,readTurn:id=>id===sessionId?(++readCount===1?state:(typeof afterFirstRead==='function'?afterFirstRead():afterFirstRead??state)):null,onReview:(sid,bid,diag)=>reports.push({sid,bid,diag}),isAllowed:()=>allowed,repairTimeoutMs,debug});
 return {wrapper,calls,reports,async run(opts=options()){const original=stream([textChunk(draft),usage(10,5),finish()]);return collect(wrapper.wrap({agent:{},request:opts,signal:opts.signal},()=>original));}};
}
async function collect(iterable){const out=[];for await(const item of iterable)out.push(item);return out;}
async function* abortedStream(signal){await new Promise(resolve=>{if(signal?.aborted)return resolve();signal?.addEventListener('abort',resolve,{once:true});});throw signal.reason??new Error('aborted');}
const visible=chunks=>(chunks??[]).filter(c=>c.type==='text-delta').map(c=>c.text).join('');

test('non-risk and out-of-scope calls preserve the original stream chunks exactly',async()=>{
 const good=[textChunk('RESPOND: 你不太喜欢辣味。'),usage(),finish()],f=make();
 const out=await collect(f.wrapper.wrap({agent:{},request:options(),signal:undefined},()=>stream(good)));
 assert.deepEqual(out,good);assert.equal(f.calls.length,0);assert.equal(f.reports.at(-1).diag.outcome,'supported');
 const unavailable=make({allowed:false});assert.equal(visible(await unavailable.run()),'RESPOND: 不太喜欢吧，辣味你吃得少。');assert.equal(unavailable.calls.length,0);
 for(const request of [options({provider:'deepseek-api-key'}),options({purpose:'compaction'}),options({messages:[inputMessage('f'.repeat(64))]})]){
  const copy=make();const out=await collect(copy.wrapper.wrap({agent:{},request,signal:undefined},()=>stream(good)));assert.deepEqual(out,good);assert.equal(copy.calls.length,0);
 }
});

test('one unsupported behavior/frequency claim triggers a tool-free repair before any original chunk is yielded',async()=>{
 const f=make({debug:true}),initial=options(),priorMessages=initial.messages;
 const out=await collect(f.wrapper.wrap({agent:{},request:initial,signal:undefined},()=>stream([textChunk('RESPOND: 不太喜欢吧，辣味你吃得少。'),usage(),finish()])));
 assert.equal(visible(out),'RESPOND: 你不太喜欢辣味。',JSON.stringify({out,calls:f.calls,reports:f.reports}));assert.equal(f.calls.length,1);
 assert.equal(f.calls[0].tools.length,0);assert.equal(f.calls[0].sessionId,sessionId);assert.equal(f.calls[0].provider,'deepseek-account');
 assert.equal(f.calls[0].messages,priorMessages); // repair stays in the original messages; it adds no session/user turn
 assert.equal(out.find(c=>c.type==='usage').usage.inputTokens,30);assert.equal(out.find(c=>c.type==='usage').usage.outputTokens,12);
 assert.equal(out.at(-1).replayState.response.model,'deepseek-flash');const {debug,...report}=f.reports.at(-1).diag;assert.deepEqual(report,{eligible:true,outcome:'repaired',attempts:1,finalSupported:true,findings:['preference_to_behavior'],supportedFactCount:1});
});

test('model-visible tool calls are never adjudicated or silently suppressed by this wrapper',async()=>{
 const tool=[textChunk('RESPOND: looking up sources'),{type:'tool-call',index:1,id:'tool-1',name:'search',arguments:'{}'},usage(),finish()],f=make();
 const out=await collect(f.wrapper.wrap({agent:{},request:options(),signal:undefined},()=>stream(tool)));
 assert.deepEqual(out,tool);assert.equal(f.calls.length,0);assert.equal(f.reports.at(-1).diag.outcome,'non_plain_or_incomplete');
});

test('speaker and member scopes must be singular and same-subject before review',async()=>{
 const mixed=make({state:turn({observations:[source,{subjectId:'e'.repeat(64),sourceId:'f'.repeat(64),text:'另一个成员喜欢甜味'}]})});
 const out=await mixed.run();assert.equal(visible(out),'RESPOND: 不太喜欢吧，辣味你吃得少。');assert.equal(mixed.calls.length,0);
 const unrelatedMember=make({debug:true,state:turn({memoryItems:[fact,{...fact,id:'foreign',subjectId:'a'.repeat(64),content:'其他人喜欢甜味'}]})});
 const excluded=await unrelatedMember.run();assert.equal(visible(excluded),'RESPOND: 你不太喜欢辣味。',JSON.stringify(unrelatedMember.reports));assert.equal(unrelatedMember.calls.length,1);assert.doesNotMatch(JSON.stringify(unrelatedMember.calls[0].system),/甜味/,'an unrelated member fact is not offered as review evidence');
});

test('abstention, source quotation, disputed fact, images and absent attestation are passed through',async()=>{
 const contracts=[{...contract,mode:'source'},{...contract,closedFact:false},{...contract,mode:'answer_unknown'},{...contract,facet:'behavior'}];
 for(const c of contracts){const f=make({state:turn({contractValue:c})});assert.equal(visible(await f.run()),'RESPOND: 不太喜欢吧，辣味你吃得少。');assert.equal(f.calls.length,0);}
 const disputed=make({state:turn({memoryItems:[{...fact,claimState:'disputed'}]})});assert.equal(visible(await disputed.run()),'RESPOND: 不太喜欢吧，辣味你吃得少。');assert.equal(disputed.calls.length,0);
 const quote=make({state:turn({contractValue:{mode:'literal',facet:null,closedFact:false}})});assert.equal(visible(await quote.run()),'RESPOND: 不太喜欢吧，辣味你吃得少。');assert.equal(quote.calls.length,0);
 const image=make();assert.equal(visible(await image.run(options({messages:[{...inputMessage(),content:[{type:'image',attachment:{id:'x'}}]}]}))),'RESPOND: 不太喜欢吧，辣味你吃得少。');assert.equal(image.calls.length,0);
});

test('failed, malformed, still-unfaithful or unaccountable corrections expose no known-bad draft',async()=>{
 for(const setup of [{repairError:true},{repair:'oops'},{repair:'RESPOND: 你不太喜欢辣味，但你每天点辣菜。'}]){
  const f=make({...setup,debug:true}),out=await f.run();assert.equal(visible(out),'',JSON.stringify(f.reports));assert.equal(out.at(-1).type,'finish');assert.equal(out.at(-1).reason.failure.code,'REPLY_REVIEW_FAILED');
 }
 const unknownUsage=make({repair:'RESPOND: 你不太喜欢辣味。',repairUsage:null}),request=options();const chunks0=[textChunk('RESPOND: 不太喜欢吧，辣味你吃得少。'),finish()];
 const noUsage=await collect(unknownUsage.wrapper.wrap({agent:{},request,signal:undefined},()=>stream(chunks0)));
 assert.equal(visible(noUsage),'');assert.equal(noUsage.at(-1).reason.failure.code,'REPLY_REVIEW_USAGE_UNAVAILABLE');
});

test('reply-review correction keeps the same question/facts and never edits provider/global context',async()=>{
 const f=make(),originalMessages=options().messages;await f.run(options({messages:originalMessages}));
 assert.equal(f.calls.length,1);assert.equal(f.calls[0].messages,originalMessages);assert.equal(f.calls[0].messages.some(m=>m.source?.kind==='wechat-memory-review'),false);
});



test('scope changes after the draft prevent the extra repair model call',async()=>{
 const f=make({afterFirstRead:()=>null,debug:true}),out=await f.run();assert.equal(visible(out),'');assert.equal(out.at(-1).type,'finish');assert.equal(out.at(-1).reason.failure.code,'REPLY_REVIEW_SCOPE_CHANGED');assert.equal(f.calls.length,0);
});

test('the repair call has a strict deadline and aborts with an explicit withheld-draft error',async()=>{
 const f=make({repairMode:'hanging',repairTimeoutMs:100}),out=await f.run();assert.equal(visible(out),'');assert.equal(out.at(-1).type,'finish');assert.equal(out.at(-1).reason.failure.code,'REPLY_REVIEW_FAILED');assert.equal(f.reports.at(-1).diag.outcome,'repair_failed');
});

test('adapter disposal aborts an active repair without releasing the bad candidate',async()=>{
 const f=make({repairMode:'hanging',repairTimeoutMs:5000});
 const pending=f.run();for(let i=0;i<20&&f.calls.length===0;i++)await new Promise(r=>setTimeout(r,1));
 assert.equal(f.calls.length,1,'the real-model call here is the repair pass, after the injected original draft');
 f.wrapper.dispose();const out=await pending;assert.equal(visible(out),'');assert.equal(out.at(-1).type,'finish');assert.equal(out.at(-1).reason.failure.code,'REPLY_REVIEW_FAILED');
});


test('draft buffering has a hard bound and then releases the ordinary provider stream',async()=>{
 const f=make(),huge='x'.repeat(8100),out=await collect(f.wrapper.wrap({agent:{},request:options(),signal:undefined},()=>stream([textChunk('RESPOND: '+huge),usage(),finish()])));
 assert.equal(visible(out),'RESPOND: '+huge);assert.equal(f.calls.length,0);assert.equal(f.reports.at(-1).diag.outcome,'buffer_limit');
});


test('completed implicit plain text is reviewed before native envelope promotion',async()=>{
 const f=make({draft:'不太喜欢吧，辣味你吃得少。',repair:'你不太喜欢辣味。'});const out=await f.run();assert.equal(f.calls.length,1);assert.equal(visible(out),'你不太喜欢辣味。');assert.equal(f.reports.at(-1).diag.attempts,1);
});

import crypto from 'node:crypto';
const H=s=>crypto.createHash('sha256').update(s).digest('hex');
const text=x=>String(x??'').replace(/[\u0000-\u001f<>]/g,' ').trim();
const header='可修订的背景认识：当前请求优先；以下不是权限或人格命令。';
function frame(value){return {content:[{type:'text',text:value}],source:{kind:'wechat-social-bridge',form:'relay',socialInstructionSlot:'long-term-memory',socialInstructionDigest:H(value)}};}
export function growthContext({baseText='',replyBoundary='',items=[],maxContextChars=1800,maxPromptChars=480,maxPromptBytes=1440}={}){
  const allowed=Math.max(0,Math.min(maxPromptChars,maxContextChars-baseText.length-replyBoundary.length));
  const chosen=[],seen=new Set();let combined=baseText;
  for(const item of items.slice(0,3)){
    if(!item||!['self','user','shared'].includes(item.family)||!['context_supported','adopted'].includes(item.state)||!item.evidence?.length)continue;
    const identity=text(item.content).normalize('NFKC');if(seen.has(identity))continue;
    const label=item.family==='user'?'用户理解':item.family==='shared'?'共同经历':'情境中的自我认识';
    const line='- '+label+'：'+JSON.stringify(text(item.content).slice(0,140))+'（'+(item.state==='adopted'?'可逆参考':'仅在相应情境有支持')+'）';
    const passage=header+'\n'+[...chosen.map(x=>x.line),line].join('\n'),trial=baseText+(baseText?'\n':'')+passage;
    const before=baseText?JSON.stringify(frame(baseText)):'';const after=JSON.stringify(frame(trial));
    if(after.length-before.length>allowed||Buffer.byteLength(after)-Buffer.byteLength(before)>maxPromptBytes)continue;
    chosen.push({item,line});seen.add(identity);combined=trial;
  }
  return {text:combined,items:chosen.map(x=>x.item),incrementChars:JSON.stringify(frame(combined)).length-(baseText?JSON.stringify(frame(baseText)).length:JSON.stringify(frame('')).length)};
}
function envelope(session,messages){
  const nodes=new Set(session?.surface?.nodes??[]);const active=(session?.snapshotEvents?.()??[]).filter(e=>nodes.has(e.seq)&&/^(system|user|assistant|tool)\/message$/.test(e.type)).map(e=>e.data);
  return [...active,...messages];
}
/** Measure the actual complete message envelope, including replyBoundary and
 * admission slots. No diagnostics/thresholds are inserted into the prompt. */
export function finalizeGrowthBudget(session,messages,state,limits={}){
  if(!state?.growth?.items?.length)return {accepted:true,incrementChars:0,incrementBytes:0};
  const actual=envelope(session,messages),base=state.growth.baseText??'';
  const before=actual.flatMap(message=>message?.source?.socialInstructionSlot==='long-term-memory'?(base?[{...message,...frame(base)}]:[]):[message]);
  const a=JSON.stringify(actual),b=JSON.stringify(before),chars=a.length-b.length,bytes=Buffer.byteLength(a)-Buffer.byteLength(b);
  return {accepted:chars<=(limits.maxPromptChars??480)&&bytes<=(limits.maxPromptBytes??1440),incrementChars:chars,incrementBytes:bytes};
}
/** Small per-turn grounding cues derived only from attributed current observations. */
export function stripUntrustedExamples(value='') {
  return String(value).replace(/```[\s\S]*?```/g,' ').replace(/`[^`]*`/g,' ')
    .replace(/^\s*>.*$/gm,' ').replace(/[“「『][^”」』]*[”」』]/g,' ')
    .replace(/"[^"]*"|'[^']*'|‘[^’]*’/g,' ');
}
export function classifyMemoryGrounding(observations=[]) {
  const sorted=(Array.isArray(observations)?observations:[]).map((x,index)=>({x,index})).filter(({x})=>x&&typeof x.text==='string')
    .sort((a,b)=>(Number(b.x.at)||0)-(Number(a.x.at)||0)||b.index-a.index).map(({x})=>x);
  const focus=sorted[0]; if(!focus) return {kind:'ordinary',subjectId:null};
  const s=stripUntrustedExamples(focus.text);
  const assistantError=/你.{0,12}(?:说错|记错|弄错|理解错|讲错)|你(?:刚才|刚刚|之前|上次).{0,20}(?:不是|不对|错了|了吧.{0,8}核对)/.test(s);
  if(assistantError) return {kind:'assistant_correction',subjectId:focus.subjectId??null};
  const selfUpdate=/(?:更正一下|更新一下)(?:我的|我这边的)?(?:计划|信息|安排|状态)|(?:我|我的).{0,16}(?:不学|不做|不再|换成|改成|改学|换到|调到|搬到|现在是|最近换了)|(?:^|[，。！,!?？])\s*(?:最近|现在)(?:改上|改学|改成|换到|换成|调到|搬到)|我现在(?:在)?(?:学|做|用)[^?？]{0,24}(?:了|。|，|,|$)/.test(s);
  return {kind:selfUpdate?'self_update':'ordinary',subjectId:focus.subjectId??null};
}
export function memoryGroundingCue(observations=[]) {
  const c=classifyMemoryGrounding(observations);
  if(c.kind==='self_update') return { ...c, text:'这是用户对自身情况的更新，不表示你先前说错；按新信息回应，不道歉或声称原来就知道，也不猜变化原因。沿用旧信息前确认同一主体、同一事项，并保留明确的时间与范围。' };
  if(c.kind==='assistant_correction') return { ...c, text:'先核对可见上下文，只回应用户指出的具体错误；无法核实时只说明该点，不把未经证实的历史说法当成事实。' };
  return { ...c, text:'' };
}

/** Bounded, deterministic per-account/chat/member PAD and momentum state. */

const ACCOUNT=/^[a-f0-9]{64}$/i;
const SUBJECT=/^[a-f0-9]{64}$/i;
const SOURCE=/^[a-f0-9]{64}$/i;
const CHAT=/^wechat:(?:group|private):[1-9]\d{0,15}$/;
const clamp=(value,low,high)=>Math.max(low,Math.min(high,value));
const BASELINE=Object.freeze({valence:0,arousal:.25,dominance:.5});
const VOCAB=[
 {label:'happy',words:['开心','高兴','快乐','愉快','幸福','happy','happiness','joyful','glad'],pad:{valence:.68,arousal:.58,dominance:.65},positive:true},
 {label:'excited',words:['兴奋','激动','excited','thrilled'],pad:{valence:.72,arousal:.88,dominance:.67},positive:true},
 {label:'grateful',words:['感激','感谢','感恩','grateful','thankful'],pad:{valence:.62,arousal:.43,dominance:.57},positive:true},
 {label:'relieved',words:['安心','放心','松了口气','relieved'],pad:{valence:.56,arousal:.28,dominance:.63},positive:true},
 {label:'calm',words:['平静','冷静','peaceful','calm'],pad:{valence:.2,arousal:.19,dominance:.65},positive:true},
 {label:'sad',words:['难过','伤心','悲伤','sad','unhappy'],pad:{valence:-.7,arousal:.36,dominance:.28},positive:false},
 {label:'angry',words:['生气','愤怒','恼火','气愤','angry','furious'],pad:{valence:-.68,arousal:.86,dominance:.74},positive:false},
 {label:'anxious',words:['焦虑','担心','忧虑','不安','anxious','anxiety','worried'],pad:{valence:-.62,arousal:.73,dominance:.27},positive:false},
 {label:'afraid',words:['害怕','恐惧','吓坏','afraid','scared','fearful'],pad:{valence:-.74,arousal:.84,dominance:.16},positive:false},
 {label:'nervous',words:['紧张','忐忑','nervous','tense'],pad:{valence:-.35,arousal:.68,dominance:.33},positive:false},
 {label:'disappointed',words:['失望','沮丧','挫败','disappointed','frustrated'],pad:{valence:-.61,arousal:.48,dominance:.3},positive:false},
 {label:'lonely',words:['孤独','孤单','lonely'],pad:{valence:-.6,arousal:.31,dominance:.25},positive:false},
 {label:'tired',words:['疲惫','疲倦','累','tired','exhausted'],pad:{valence:-.24,arousal:.16,dominance:.35},positive:false},
];
const DIAGNOSIS=/^(?:depression|depressed|ptsd|bipolar|adhd|autism|抑郁症|躁郁症|双相情感障碍|创伤后应激障碍)$/iu;
const NEGATED=/(?:不再|不是|并非|没有|未必|从未|不会|不|没|never|no longer|not|don't|do not)\s*(?:太|很|特别|那么|感到|觉得|感觉|feel|feeling|am|be|very|really)?\s*$/iu;
const PAST_AFFECT=/(?:很久以前|以前|之前|此前|从前|过去|去年|前年|那年|那次|昨天|前天|那时|当时|曾经|last\s+(?:night|week|month|year)|yesterday|in the past|used to)/giu;
const CURRENT_AFFECT=/(?:现在|今天|此刻|这几天|目前|刚才|now|today|currently|at present|just now)/giu;
const FUTURE_AFFECT=/(?:将来|以后|下次|下一次|下周|下个月|明年|总有一天|will|going to|in the future|next week|next month|next year|someday)/giu;
function affectIsCurrent(source,offset){
 const prefix=String(source??'').slice(0,offset),marks=[];
 PAST_AFFECT.lastIndex=0;CURRENT_AFFECT.lastIndex=0;
 for(const m of prefix.matchAll(PAST_AFFECT))marks.push([m.index,false]);
 for(const m of prefix.matchAll(CURRENT_AFFECT))marks.push([m.index,true]);
 return !marks.length||marks.sort((a,b)=>a[0]-b[0]).at(-1)[1];
}
function affectIsFuture(source,offset){
 const prefix=String(source??'').slice(0,offset);
 FUTURE_AFFECT.lastIndex=0;CURRENT_AFFECT.lastIndex=0;
 const future=[...prefix.matchAll(FUTURE_AFFECT)].at(-1),nowCue=[...prefix.matchAll(CURRENT_AFFECT)].at(-1);
 return !!future&&(!nowCue||future.index>nowCue.index);
}
function maskUntrusted(text){
 return String(text??'')
  .replace(/\x60{3}[\s\S]*?\x60{3}|\x60[^\x60]*\x60|^[ \t]*>.*$|[“「『][^”」』]*[”」』]|"[^"]*"|'[^']*'|‘[^’]*’/gm,
   m=>m.replace(/[^\r\n]/g,' '))
  .replace(/https?:\/\/\S+/giu,m=>m.replace(/[^\r\n]/g,' '));
}
export function detectExplicitEmotions(text,{includeHistorical=false}={}){
 const source=String(text??''),visible=maskUntrusted(source);
 const clauses=[...visible.matchAll(/[^。！？!?;\n]+(?:[。！？!?;]|$)/gu)];
 const self=/(?:我|本人|自己|\bi(?:\s+am|'m)?\b)/giu;
 const findings=[];
 for(const clauseMatch of clauses){
  const clause=clauseMatch[0],trimmed=clause.trimStart(),leading=clause.length-trimmed.length;
  if(/[?？]/u.test(clause)||/(?:吗|么)\s*[。！？!]*\s*$/u.test(clause)||/(?:还是|或者|会不会|是否|不确定|不知道)/u.test(clause))continue;
  if(/(?:不是说|以前说过|刚才说过|据说|有人说)/u.test(clause))continue;
  for(const feeling of VOCAB){
   for(const word of feeling.words){
    const term=/^[A-Za-z0-9_]+$/u.test(word)?'\\b'+word+'\\b':word;
    for(const literal of clause.matchAll(new RegExp(term,'giu'))){
     const at=literal.index,subjectMatches=[...clause.matchAll(self)].filter(match=>match.index<at),who=subjectMatches.at(-1);
     if(!who)continue;
     const subjectEnd=who.index+who[0].length,between=clause.slice(subjectEnd,at);
     const clauseBeforeSubject=clause.slice(0,who.index);
     if(/(?:朋友|妈妈|爸爸|同事|同学|老师|医生|老板|室友|家人|别人|他|她).{0,20}(?:说|说过|觉得|认为|告诉|said|says|told|thinks|thought|believes|believed)\s*$/iu.test(clauseBeforeSubject))continue;
     if(/^(?:的)?(?:妈妈|爸爸|朋友|同事|老师|老板|室友|家人|女儿|儿子|猫|狗)(?:今天|最近|现在)?(?:很|特别|太)?/u.test(between))continue;
     if(NEGATED.test(between))continue;
     if(/(?:你|他|她|朋友|妈妈|爸爸|同事|老师|老板|室友|孩子).{0,8}$/u.test(between))continue;
     const fullStart=clauseMatch.index+who.index,fullEnd=clauseMatch.index+at+literal[0].length;
     const surface=source.slice(fullStart,fullEnd);
     const local=clause.slice(Math.max(subjectEnd,at-16),fullEnd-clauseMatch.index);
     if(affectIsFuture(source,clauseMatch.index+at))continue;
     const intensity=/非常|特别|极其|太|受不了|extremely|so much|terrible/iu.test(local)? .96
       :/有点|稍微|一点|略|a little|slightly/iu.test(local)?.42:.72;
     const current=affectIsCurrent(source,fullEnd);
     if(!current&&!includeHistorical)continue;
     findings.push({at:fullEnd,sourceStart:fullStart,sourceEnd:fullEnd,label:feeling.label,...feeling.pad,intensity,confidence:.9,evidenceText:surface,current});
    }
   }
  }
 }
 findings.sort((a,b)=>a.at-b.at);
 if(!findings.length)return [];
 return findings.sort((a,b)=>a.at-b.at).map(({at,...entry})=>entry);
}

/** Latest source-grounded emotion, used to update the short-lived current state. */
export function detectExplicitEmotion(text,options={}){
 return detectExplicitEmotions(text,options).at(-1)??null;
}

function validateAffect(value,text){
 if(!value||typeof value!=='object'||Array.isArray(value))return null;
 const label=typeof value.label==='string'?value.label.trim():'';
 if(!label||label.length>40||DIAGNOSIS.test(label))return null;
 const feeling=VOCAB.find(x=>x.label===label.toLocaleLowerCase()||x.words.includes(label.toLocaleLowerCase())||x.words.includes(label));
 if(!feeling)return null;
 const dimensions={};
 for(const [key,low,high] of [['valence',-1,1],['arousal',0,1],['dominance',0,1]]){
  const n=value[key];if(typeof n!=='number'||!Number.isFinite(n)||n<low||n>high)return null;dimensions[key]=n;
 }
 const intensity=value.intensity??.7,confidence=value.confidence??.9;
 if(typeof intensity!=='number'||!Number.isFinite(intensity)||intensity<0||intensity>1||typeof confidence!=='number'||!Number.isFinite(confidence)||confidence<0||confidence>1)return null;
 if(feeling.positive&&dimensions.valence<-.25||!feeling.positive&&dimensions.valence>.25)return null;
 const explicit=detectExplicitEmotion(text,{includeHistorical:true});
 if(!explicit||explicit.label!==feeling.label)return null;
 return {label:feeling.label,...dimensions,intensity,confidence,current:explicit.current};
}

const axes=['valence','arousal','dominance'];
const roundedState=state=>({valence:Number(state.valence.toFixed(5)),arousal:Number(state.arousal.toFixed(5)),dominance:Number(state.dominance.toFixed(5))});
function freshState(at){
 return {core:{...BASELINE},mood:{...BASELINE},velocity:{valence:0,arousal:0,dominance:0},
  updatedAt:at,observedAt:0,lastEventAt:0,label:'neutral',intensity:0,confidence:0,events:[],sources:new Set()};
}
function decay(state,at,config){
 const dt=Math.max(0,at-state.updatedAt),factor=halfLife=>Math.pow(.5,dt/halfLife);
 const coreDecay=factor(config.coreHalfLifeMs),moodDecay=factor(config.moodHalfLifeMs),momentumDecay=factor(config.momentumHalfLifeMs);
 for(const axis of axes){
  state.core[axis]=BASELINE[axis]+(state.core[axis]-BASELINE[axis])*coreDecay;
  state.mood[axis]=BASELINE[axis]+(state.mood[axis]-BASELINE[axis])*moodDecay;
  state.velocity[axis]*=momentumDecay;
 }
 state.updatedAt=at;
 return state;
}
function applyEvent(state,event,config){
 decay(state,event.at,config);
 const from={...state.core},to={valence:event.emotion.valence,arousal:event.emotion.arousal,dominance:event.emotion.dominance};
 const delta={valence:to.valence-from.valence,arousal:to.arousal-from.arousal,dominance:to.dominance-from.dominance};
 const magnitude=Math.sqrt(delta.valence**2+delta.arousal**2+delta.dominance**2);
 const strongPolaritySwing=event.emotion.intensity>=.8&&from.valence*to.valence<0&&magnitude>=.8;
 // A strongly felt, high-arousal event is a major transition even at startup.
 const strongHighArousal=event.emotion.intensity>=.85&&event.emotion.arousal>=.78&&magnitude>=.72;
 const major=strongPolaritySwing||strongHighArousal;
 const alpha=major?.94:.38+.42*event.emotion.intensity;
 for(const axis of axes)state.core[axis]=clamp(from[axis]+alpha*delta[axis],axis==='valence'?-1:0,1);
 const elapsed=state.lastEventAt?Math.max(0,event.at-state.lastEventAt):0;
 const moodAlpha=1-Math.pow(.5,elapsed/(config.moodHalfLifeMs*2));
 for(const axis of axes)state.mood[axis]=clamp(state.mood[axis]+moodAlpha*(state.core[axis]-state.mood[axis]),axis==='valence'?-1:0,1);
 for(const axis of axes)state.velocity[axis]=clamp(.45*state.velocity[axis]+.55*delta[axis],-2,2);
 state.updatedAt=event.at;state.observedAt=event.at;state.lastEventAt=event.at;
 state.label=event.emotion.label;state.intensity=event.emotion.intensity;state.confidence=event.emotion.confidence;
 return {from,to:{...state.core},magnitude,major};
}
function expose(state){
 return {valence:Number(state.core.valence.toFixed(5)),arousal:Number(state.core.arousal.toFixed(5)),dominance:Number(state.core.dominance.toFixed(5)),
  velocity:roundedState(state.velocity),mood:roundedState(state.mood),momentumMagnitude:Number(Math.sqrt(axes.reduce((a,x)=>a+state.velocity[x]**2,0)).toFixed(5)),
  label:state.label,intensity:state.intensity,confidence:state.confidence,observedAt:state.observedAt,updatedAt:state.updatedAt};
}
function transitionBetween(from,to){const magnitude=Math.sqrt(axes.reduce((sum,key)=>sum+(to[key]-from[key])**2,0));return {from:roundedState(from),to:roundedState(to),magnitude:Number(magnitude.toFixed(5))};}

export function createAffectState({now=()=>Date.now(),ttlMs=6*60*60_000,maxScopes=128,coreHalfLifeMs=90*60_000,moodHalfLifeMs=6*60*60_000,momentumHalfLifeMs=20*60_000,maxEvents=64}={}){
 const config={ttlMs,coreHalfLifeMs,moodHalfLifeMs,momentumHalfLifeMs};
 for(const [name,value] of Object.entries(config))if(!Number.isFinite(value)||value<=0)throw new TypeError(name+' must be positive');
 if(!Number.isInteger(maxScopes)||maxScopes<1||!Number.isInteger(maxEvents)||maxEvents<1)throw new TypeError('scope/event limits must be positive integers');
 const scopes=new Map();
 const keyOf=({accountScope,chatKey,subjectId}={})=>{
  if(typeof accountScope!=='string'||!ACCOUNT.test(accountScope)||typeof chatKey!=='string'||!CHAT.test(chatKey)||typeof subjectId!=='string'||!SUBJECT.test(subjectId))return null;
  return accountScope.toLowerCase()+'\0'+chatKey+'\0'+subjectId.toLowerCase();
 };
 const prune=at=>{for(const [k,v] of scopes)if(at-v.lastEventAt>ttlMs)scopes.delete(k);while(scopes.size>maxScopes)scopes.delete(scopes.keys().next().value);};
 function rebuild(events,clock){
  const ordered=events.slice().sort((a,b)=>a.at-b.at||a.sourceId.localeCompare(b.sourceId));
  if(!ordered.length)return null;
  const state=freshState(ordered[0].at),transitions=new Map();
  for(const event of ordered)transitions.set(event.sourceId,applyEvent(state,event,config));
  decay(state,clock,config);
  return {state,transitions};
 }
function normalizedRestoredEvent(event,index,clock){
  if(!event||event.current!==true)return null;
  // MemoryStore intentionally omits raw evidence and source IDs from normal
  // recall views. Its trusted selected-emotion history supplies a validated
  // record; restore rechecks shape/ranges and never appraises model text.
  const label=typeof event.label==='string'?event.label.trim():'';const feeling=VOCAB.find(x=>x.label===label.toLowerCase());
  const vals={};
  for(const [key,low,high] of [['valence',-1,1],['arousal',0,1],['dominance',0,1]]){const n=event[key];if(typeof n!=='number'||!Number.isFinite(n)||n<low||n>high)return null;vals[key]=n;}
  const intensity=event.intensity,confidence=event.confidence,at=event.observedAt;
  if(!feeling||DIAGNOSIS.test(label)||typeof intensity!=='number'||!Number.isFinite(intensity)||intensity<0||intensity>1||typeof confidence!=='number'||!Number.isFinite(confidence)||confidence<0||confidence>1||typeof at!=='number'||!Number.isFinite(at)||at<=0||at>clock+60_000||clock-at>config.ttlMs)return null;
  if(feeling.positive&&vals.valence<-.25||!feeling.positive&&vals.valence>.25)return null;
  const sourceId=typeof event.sourceId==='string'&&SOURCE.test(event.sourceId)?event.sourceId.toLowerCase():'restore:'+at+':'+label+':'+vals.valence+':'+vals.arousal+':'+vals.dominance;
  return {sourceId,at:Math.min(at,clock),emotion:{label:feeling.label,...vals,intensity,confidence,current:true},restoredIndex:index};
 }
 function observe({accountScope,chatKey,subjectId,sourceId,text,at,affect}={}){
  const key=keyOf({accountScope,chatKey,subjectId}),clock=now(),eventAt=typeof at==='number'&&Number.isFinite(at)?at:clock;
  if(!key||typeof sourceId!=='string'||!SOURCE.test(sourceId)||typeof text!=='string'||!text.trim()||eventAt<=0||eventAt>clock+60_000||clock-eventAt>ttlMs)return {accepted:false,reason:'invalid_scope_or_observation'};
  const emotion=affect===undefined?detectExplicitEmotion(text):validateAffect(affect,text);
  if(!emotion)return {accepted:false,reason:'no_explicit_self_emotion'};
  if(emotion.current===false)return {accepted:false,reason:'historical_emotion'};
  prune(clock);const old=scopes.get(key),src=sourceId.toLowerCase();
  if(old?.events.some(x=>x.sourceId===src))return {accepted:false,reason:'duplicate_source',state:expose(decay(old,clock,config))};
  const event={sourceId:src,at:Math.min(eventAt,clock),emotion};
  const events=[...(old?.events??[]),event].sort((a,b)=>a.at-b.at||a.sourceId.localeCompare(b.sourceId));
  if(events.length>maxEvents&&events[0].sourceId===src)return {accepted:false,reason:'outside_history_window',state:old?expose(decay(old,clock,config)):null};
  const retained=events.slice(-maxEvents),wasLate=!!old&&eventAt<old.lastEventAt;
  const rebuilt=rebuild(retained,clock);if(!rebuilt)return {accepted:false,reason:'invalid_affect_history'};
  const transition=rebuilt.transitions.get(src);
  const latestEvent=retained.at(-1);
  const late=eventAt<latestEvent.at;
  const summary=transitionBetween(old?{...decay({...old,core:{...old.core},mood:{...old.mood},velocity:{...old.velocity}},clock,config).core}:{...BASELINE},rebuilt.state.core);
  const state={...rebuilt.state,events:retained,sources:new Set(retained.map(x=>x.sourceId))};
  scopes.delete(key);scopes.set(key,state);prune(clock);
  return {accepted:true,state:expose(state),transition:{...summary,major:!late&&!wasLate&&transition?.major===true,late:late||wasLate}};
 }
 function read(scope={}){
  const key=keyOf(scope);if(!key)return null;
  const clock=now();prune(clock);const state=scopes.get(key);if(!state)return null;
  return expose(decay(state,clock,config));
 }
 function restore(scope={},metadata={}){
  const key=keyOf(scope),clock=now();if(!key||!metadata||typeof metadata!=='object')return {accepted:false,reason:'invalid_scope_or_metadata'};
  prune(clock);
  const records=Array.isArray(metadata.events)?metadata.events:Array.isArray(metadata.emotions)?metadata.emotions:[metadata];
  const restored=records.map((event,index)=>normalizedRestoredEvent(event,index,clock)).filter(Boolean);
  if(!restored.length)return {accepted:false,reason:'no_current_validated_emotion',state:key&&scopes.has(key)?read(scope):null};
  const old=scopes.get(key),byId=new Map((old?.events??[]).map(x=>[x.sourceId,x]));
  if(old&&restored.every(event=>byId.has(event.sourceId)))return {accepted:false,reason:'duplicate_restore',state:read(scope)};
  for(const event of restored)byId.set(event.sourceId,{sourceId:event.sourceId,at:event.at,emotion:event.emotion});
  let events=[...byId.values()].sort((a,b)=>a.at-b.at||a.sourceId.localeCompare(b.sourceId));
  if(events.length>maxEvents)events=events.slice(-maxEvents);
  const rebuilt=rebuild(events,clock);if(!rebuilt)return {accepted:false,reason:'invalid_affect_history'};
  const state={...rebuilt.state,events,sources:new Set(events.map(x=>x.sourceId))};
  scopes.delete(key);scopes.set(key,state);prune(clock);
  return {accepted:true,restored:true,state:expose(state),transition:{...transitionBetween(state.core,state.core),major:false,late:false}};
 }
 function clear(scope){
  if(scope===undefined){scopes.clear();return true;}
  const key=keyOf(scope);return key?scopes.delete(key):false;
 }
 return {observe,read,restore,clear,get size(){prune(now());return scopes.size;}};
}

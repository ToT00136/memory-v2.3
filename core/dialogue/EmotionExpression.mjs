/**
 * Ephemeral role-response affect, distinct from the user's affect records.
 * This module steers expressive intensity only; it neither stores transcripts
 * nor rewrites generated replies or the persona card.
 */
const ACCOUNT = /^[a-f0-9]{64}$/i;
const SUBJECT = /^[a-f0-9]{64}$/i;
const SOURCE = /^[a-f0-9]{64}$/i;
const CHAT = /^wechat:(?:group|private):[1-9]\d{0,15}$/;
const ROLE_STANCES = new Set(['warmth','delight','concern','steadiness','relief','playful']);
const USER_TO_ROLE = new Map([
  ['happy','delight'], ['excited','delight'], ['grateful','warmth'],
  ['relieved','relief'], ['calm','steadiness'], ['sad','concern'],
  ['angry','steadiness'], ['anxious','concern'], ['afraid','concern'],
  ['nervous','concern'], ['disappointed','concern'], ['lonely','warmth'],
  ['tired','warmth'],
]);
const ROLE_POLARITY={warmth:.35,delight:1,concern:-1,steadiness:-.35,relief:1,playful:.65};
const EXPLICIT_TRANSITIONS = new Map([
  ['milestone','delight'], ['achievement','delight'],
  ['setback','concern'], ['difficulty','concern'],
  ['resolved','relief'], ['recovery','relief'], ['reassured','relief'],
  ['repaired','warmth'], ['playful','playful'],
]);
const TASK_INTENTS = new Set([
  'technical_task','continuation','direct_question','identity','repair','assistant',
  'closing','short_ack','source','provenance','literal','elicit','work',
]);
const clamp=(value,low=0,high=1)=>Math.max(low,Math.min(high,value));
const finite=value=>typeof value==='number'&&Number.isFinite(value);
const cleanLabel=value=>typeof value==='string'?value.trim().toLocaleLowerCase('en-US'):'';

function normaliseSignal(userAffect, transition) {
  const source=transition===undefined?'':cleanLabel(transition);
  const mappedTransition=EXPLICIT_TRANSITIONS.get(source);
  if(mappedTransition)return {stance:mappedTransition,source:'explicit_transition',intensity:.78,confidence:.8};
  if(!userAffect||typeof userAffect!=='object'||Array.isArray(userAffect))return null;
  const label=cleanLabel(userAffect.label);
  const stance=USER_TO_ROLE.get(label);
  if(!stance)return null;
  const intensity=finite(userAffect.intensity)?clamp(userAffect.intensity):.55;
  const confidence=finite(userAffect.confidence)?clamp(userAffect.confidence):.7;
  if(intensity<.35||confidence<.55)return null;
  return {stance,source:'explicit_user_affect',intensity,confidence,label};
}

function presentationIntensity(state, at, halfLifeMs) {
  if(!state)return 0;
  const elapsed=Math.max(0,at-state.updatedAt);
  return clamp(state.intensity*Math.pow(.5,elapsed/halfLifeMs));
}

function safeScope({accountScope,chatKey,subjectId}={}) {
  if(typeof accountScope!=='string'||!ACCOUNT.test(accountScope)||typeof chatKey!=='string'||!CHAT.test(chatKey)||typeof subjectId!=='string'||!SUBJECT.test(subjectId))return null;
  return `${accountScope.toLowerCase()}\0${chatKey}\0${subjectId.toLowerCase()}`;
}

function cueFor(stance, intensity) {
  const degree=intensity>=.75?'noticeable':intensity>=.48?'clear':'light';
  const style={
    warmth:'在回应里带一点温和的关注，落到对方刚说的具体处境；不固定说“我懂”，不宣称自己有相同经历。',
    delight:'让语气明显轻快、愿意分享这份高兴，回应用户报告的具体好消息；不添用户没说的经历或结果。',
    concern:'这件事值得认真对待，语气沉稳而关切；聚焦用户说的困难，不强行乐观、不诊断、不替用户编解决过程。',
    steadiness:'语气保持镇定、清楚且有分寸；不复刻怒气，也不把用户的情绪误当作事实结论。',
    relief:'让紧绷感自然松下来，同时尊重事情原本的分量；不擅自说问题已经彻底解决。',
    playful:'可以有轻快的回应，但只接本轮确实出现的梗；不为了活泼硬加口癖或角色动作。',
  };
  const emphasis=intensity>=.75
    ?'这轮态度应比较鲜明，让事情的分量体现在回应重点和节奏里，而非只贴情绪标签。仍要顺着具体内容说，不用固定开头或动作旁白。'
    :intensity>=.48
      ?'语气应带一点明确态度，不要压成客服式中性回应。'
      :'态度只作轻微底色，内容优先。';
  return '\n[角色回应状态：'+degree+'；只影响语气/节奏，不是用户事实或角色经历]\n'+emphasis+(style[stance]??'');
}

export function createEmotionExpression({now=()=>Date.now(),ttlMs=2*60*60_000,halfLifeMs=9*60_000,maxScopes=128,maxSources=48}={}){
  for(const [name,value] of Object.entries({ttlMs,halfLifeMs}))if(!finite(value)||value<=0)throw new TypeError(`${name} must be positive`);
  if(!Number.isInteger(maxScopes)||maxScopes<1||maxScopes>1024)throw new TypeError('maxScopes must be 1..1024');
  if(!Number.isInteger(maxSources)||maxSources<1||maxSources>512)throw new TypeError('maxSources must be 1..512');
  const scopes=new Map();
  const recentSources=new Map();
  const prune=at=>{
    for(const [key,value] of scopes)if(at-value.updatedAt>ttlMs)scopes.delete(key);
    for(const [key,value] of recentSources)if(at-value>ttlMs)recentSources.delete(key);
    while(scopes.size>maxScopes)scopes.delete(scopes.keys().next().value);
    while(recentSources.size>maxScopes*maxSources)recentSources.delete(recentSources.keys().next().value);
  };

  function observe({accountScope,chatKey,subjectId,sourceId,observedAt,userAffect,transition}={}){
    const at=now(),scope=safeScope({accountScope,chatKey,subjectId});
    if(!scope||typeof sourceId!=='string'||!SOURCE.test(sourceId)||!finite(observedAt)||observedAt<=0||observedAt>at+60_000||at-observedAt>ttlMs)
      return {accepted:false,reason:'invalid_scope_or_source'};
    if(transition!==undefined&&!EXPLICIT_TRANSITIONS.has(cleanLabel(transition)))
      return {accepted:false,reason:'unsupported_transition'};
    const signal=normaliseSignal(userAffect,transition);
    if(!signal)return {accepted:false,reason:'no_usable_explicit_affect'};
    prune(at);
    const dedupeKey=`${scope}\0${sourceId.toLowerCase()}`;
    if(recentSources.has(dedupeKey))return {accepted:false,reason:'duplicate_source',state:read({accountScope,chatKey,subjectId})};

    const prior=scopes.get(scope);
    const priorIntensity=presentationIntensity(prior,at,halfLifeMs);
    const changed=prior?.stance!==signal.stance;
    const strong=signal.source==='explicit_transition'||signal.intensity>=.8&&signal.confidence>=.8;
    const nextIntensity=prior?clamp(priorIntensity*.38+signal.intensity*.62):clamp(signal.intensity*.76);
    const polarityShift=prior&&ROLE_POLARITY[prior.stance]*ROLE_POLARITY[signal.stance]<-.3;
    const majorTransition=!!prior&&changed&&strong&&((polarityShift&&Math.min(priorIntensity,nextIntensity)>=.5)||Math.abs(nextIntensity-priorIntensity)>=.35);
    const state={
      version:'role-response-affect-v1',stance:signal.stance,
      intensity:Math.max(.2,nextIntensity),updatedAt:at,observedAt:observedAt,
      lastSourceId:sourceId.toLowerCase(),source:signal.source,
      majorTransition,
    };
    scopes.delete(scope);scopes.set(scope,state);
    recentSources.delete(dedupeKey);recentSources.set(dedupeKey,at);
    prune(at);
    return {accepted:true,majorTransition,previousStance:prior?.stance??'neutral',state:thislessExpose(state)};
  }

  function thislessExpose(state){
    return {version:state.version,stance:state.stance,intensity:Number(state.intensity.toFixed(4)),
      observedAt:state.observedAt,updatedAt:state.updatedAt,lastSourceId:state.lastSourceId,
      majorTransition:state.majorTransition};
  }

  function read({accountScope,chatKey,subjectId}={}){
    const scope=safeScope({accountScope,chatKey,subjectId}),at=now();
    if(!scope)return null;
    prune(at);const state=scopes.get(scope);if(!state)return null;
    const intensity=presentationIntensity(state,at,halfLifeMs);
    if(intensity<.12){scopes.delete(scope);return null;}
    return {...thislessExpose(state),intensity:Number(intensity.toFixed(4)),majorTransition:false};
  }

  function restore({accountScope,chatKey,subjectId,state}={}){
    const scope=safeScope({accountScope,chatKey,subjectId}),at=now();
    if(!scope||!state||state.version!=='role-response-affect-v1'||!ROLE_STANCES.has(state.stance)||
       typeof state.lastSourceId!=='string'||!SOURCE.test(state.lastSourceId)||!finite(state.observedAt)||!finite(state.updatedAt)||
       state.observedAt<=0||state.updatedAt<state.observedAt||state.updatedAt>at+60_000||at-state.updatedAt>ttlMs||
       !finite(state.intensity)||state.intensity<0||state.intensity>1)return {accepted:false,reason:'invalid_restore_state'};
    prune(at);
    const restored={version:state.version,stance:state.stance,intensity:presentationIntensity(state,at,halfLifeMs),
      updatedAt:at,observedAt:state.observedAt,lastSourceId:state.lastSourceId.toLowerCase(),source:'restored',majorTransition:false};
    if(restored.intensity<.12)return {accepted:false,reason:'expired_restore_state'};
    scopes.set(scope,restored);while(scopes.size>maxScopes)scopes.delete(scopes.keys().next().value);
    return {accepted:true,majorTransition:false,state:thislessExpose(restored)};
  }

  function render({accountScope,chatKey,subjectId,intent='general_chat',workMode='social',recalledAffect=null,explicitRoleplay=false,suppressStoredState=false}={}){
    if(workMode==='assistant'||intent==='technical_task'||intent==='continuation'||
       ['direct_question','identity','repair','short_ack','closing','source','provenance','literal','elicit'].includes(intent))return {text:'',state:null,majorTransition:false};
    if(explicitRoleplay)return {text:'',state:null,majorTransition:false};
    let state=suppressStoredState?null:read({accountScope,chatKey,subjectId});
    // The bridge has proved a short same-event vent continuation. This is a
    // presentation-only projection: no new user observation, refresh or surge.
    if(intent==='emotional_continuation'){
      if(!state)return {text:'',state:null,majorTransition:false};
      state={...state,intensity:Math.min(.25,state.intensity),majorTransition:false};
      return {text:cueFor(state.stance,state.intensity),state,majorTransition:false};
    }
    // A remembered user's affect may add a faint reflective shade, never create
    // or refresh the role's transient emotional state.
    const recalledStance=recalledAffect&&typeof recalledAffect==='object'
      ?(ROLE_STANCES.has(recalledAffect.roleStance)?recalledAffect.roleStance:USER_TO_ROLE.get(cleanLabel(recalledAffect.label)))
      :null;
    if(!state&&recalledStance&&finite(recalledAffect.confidence)&&recalledAffect.confidence>=.6)
      state={version:'role-response-affect-v1',stance:recalledStance,intensity:Math.min(.25,Math.max(.1,finite(recalledAffect.intensity)?recalledAffect.intensity*.2:.15)),majorTransition:false,restoredFromRecall:true};
    if(!state||!['emotional_disclosure','banter','general_chat'].includes(intent))return {text:'',state,majorTransition:false};
    const permitted=intent==='emotional_disclosure'||state.intensity>=.42;
    return {text:permitted?cueFor(state.stance,state.intensity):'',state,majorTransition:state.majorTransition===true};
  }

  function checkpoint({accountScope,chatKey,subjectId}={}){
    const scope=safeScope({accountScope,chatKey,subjectId}),state=scope?scopes.get(scope):null;
    return state?thislessExpose(state):null;
  }

  function clear(scope){
    if(scope===undefined){scopes.clear();recentSources.clear();return true;}
    const key=safeScope(scope);if(!key)return false;
    scopes.delete(key);for(const source of recentSources.keys())if(source.startsWith(key+'\0'))recentSources.delete(source);return true;
  }
  return {observe,read,restore,render,checkpoint,clear,get size(){prune(now());return scopes.size;}};
}

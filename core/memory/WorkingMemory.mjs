import {admissionFor,observationFor} from './ResidentBinding.mjs';
import {createHash} from 'node:crypto';
/**
 * Ephemeral, bounded conversation working memory. It stores validated fact metadata,
 * never transcripts. Callers MUST revalidate referenceIds and referenceGeneration
 * against authoritative memory before using contextQuery to retrieve facts.
 */
const HEX64 = /^[a-f0-9]{64}$/i;
const isHexId=value=>typeof value==='string'&&HEX64.test(value);
const clean = (v, n=160) => typeof v === 'string' ? v.replace(/[\u0000-\u001f<>]/g, ' ').replace(/\s+/g,' ').trim().slice(0,n) : '';
const idOf = f => clean(f?.id ?? f?.factId, 128);
const subjectOf = f => clean(f?.subjectId, 128);
const stripEndingPunctuation = q => q.trim().replace(/[\s。！？!?，,、；;：:~～…]+$/u, '');
const isElliptical = q => {
  const text = stripEndingPunctuation(q);
  return /^(?:那(?:现在|后来|之后|接下来|当时|结果|然后)(?:呢|怎么样|如何)?|后来(?:呢|怎么样)?|然后(?:呢|怎么样)?|那件事呢|那个呢|他呢|她呢|它呢|多久(?:了)?(?:呢)?|学多久了(?:呢)?|为什么(?:呢)?|怎么(?:了)?(?:呢)?|and then|and why|then what|how long(?: did (?:they|he|she) .+)?|why|what happened then|what about (?:him|her|it))$/i.test(text);
};
const isAcknowledgement = q => {
  const text = q.trim().replace(/[。！？!?，,、；;：:~～…]+/gu, ' ').trim();
  if (!text) return false;
  const tokens = text.split(/\s+/u);
  return tokens.length <= 5 && tokens.every(token => /^(?:嗯+|哦+|好(?:的|呀|啊)?|行|收到|明白|谢谢(?:你)?|哈哈+|hi|hello|hey|ok|okay|thanks|thank\s+you)$/i.test(token));
};

// A process-local rendering-reference revision, never a server version/grant.
export function channelReferenceRevision(f={}) {
  return createHash('sha256').update(JSON.stringify([f.id??null,f.subjectId??null,f.content??null,f.kind??null,f.slot??null,f.status??null,f.claimState??null,f.hasEvidence===true,f.archived===true,f.observedAt??null,f.temporal?.eventStart??null,f.temporal?.eventEnd??null,f.emotion?.label??null,f.emotion?.observedAt??null,f.emotion?.current===true])).digest('hex');
}

export function createWorkingMemory({ accountScope, now=()=>Date.now(), ttlMs=30*60_000, maxScopes=64, maxFacts=32, maxTopics=6, residency, channels }={}) {
  if (!isHexId(accountScope)) throw new TypeError('accountScope must be a stable 64-hex identity');
  if(!Number.isFinite(ttlMs)||ttlMs<=0)throw new TypeError('ttlMs must be positive');
  maxScopes=Math.max(1,Math.min(256,Math.floor(maxScopes)||64));maxFacts=Math.max(1,Math.min(64,Math.floor(maxFacts)||32));maxTopics=Math.max(1,Math.min(16,Math.floor(maxTopics)||6));
  const scopes = new Map();
  const residentEnabled=residency?.enabled===true;
  const consumptionChannels=channels?.enabled===true;
  const shadowEnabled=residentEnabled&&residency?.shadowChannels===true||consumptionChannels;
  const halfLifeMs=Number.isFinite(residency?.halfLifeMs)&&residency.halfLifeMs>0?residency.halfLifeMs:300000;
  const fadeThreshold=Number.isFinite(residency?.fadeThreshold)&&residency.fadeThreshold>0&&residency.fadeThreshold<1?residency.fadeThreshold:.1;
  const channelHalfLifeMs=consumptionChannels?(Number.isFinite(channels.halfLifeMs)&&channels.halfLifeMs>0?channels.halfLifeMs:300000):halfLifeMs;
  const channelFadeThreshold=consumptionChannels?(Number.isFinite(channels.fadeThreshold)&&channels.fadeThreshold>0&&channels.fadeThreshold<1?channels.fadeThreshold:.1):fadeThreshold;
  const leaseMs=Number.isFinite(residency?.leaseMs)&&residency.leaseMs>0?residency.leaseMs:180000;
  const leaseTurns=Number.isInteger(residency?.leaseTurns)&&residency.leaseTurns>0?residency.leaseTurns:2;
  const validResident=f=>f&&typeof f.id==='string'&&isHexId(f.subjectId??'')&&f.status==='current'&&f.claimState==='current'&&f.hasEvidence===true&&!f.archived&&!f.emotion&&!f.emotionMatch&&!f.quoted&&!f.isQuoted&&!f.code&&!f.superseded&&['fact','preference','relation'].includes(f.kind)&&typeof f.content==='string'&&f.content.length>=4&&f.content.length<=240;
  function needFor(query,composedChannelAspect=false){
    const q=stripEndingPunctuation(String(query??'').trim());
    if(!q||q.length>96||/[`“”「」『』"'>]/u.test(q))return null;
    // A supported question identifies one current slot, not an arbitrary answer need.
    if(/^你(?:还)?记得我(?:的)?(?:兴趣爱好|兴趣|爱好)(?:吗|么)$/u.test(q))return {slots:['hobby','hobbies','interests']};
    if(/^你(?:还)?记得我(?:的)?(?:口味|饮食偏好|忌口)(?:吗|么)$/u.test(q))return {slots:['diet_preference']};
    // Channel consumption may combine a current temporal modifier with a
    // progressive aspect. Normalize only this anchored first-person study
    // construction; resident/default classification keeps its prior grammar.
    const studyQuestion=composedChannelAspect?q.replace(/^我(现在|目前|最近)\s*(?:正在|在)\s*(?=学)/u,'我$1'):q;
    if(/^我(?:(?:现在|目前|最近|正在|在)\s*)?(?:学|学习)(?:的(?:是)?)?(?:什么|哪门|哪种)语言(?:来着|呢|吗)?$/u.test(studyQuestion)||/^我(?:(?:现在|目前|最近|正在|在)\s*)?(?:学|学习)的语言(?:是)?什么(?:来着|呢|吗)?$/u.test(studyQuestion))return {slots:['study_language']};
    if(/^我(?:(?:现在|目前|平时|通常)\s*)?(?:喜欢(?:吃|喝)(?:什么|啥)|喜欢(?:什么|哪种)口味|(?:的)?(?:饮食偏好|口味|忌口)(?:是|有)?(?:什么|哪些|啥))(?:来着|呢|吗)?$/u.test(q))return {slots:['diet_preference']};
    if(/^我(?:(?:现在|目前|平时)\s*)?(?:有什么(?:兴趣爱好|兴趣|爱好)|(?:的)?(?:兴趣爱好|兴趣|爱好)(?:是|有)?(?:什么|哪些))(?:来着|呢|吗)?$/u.test(q))return {slots:['hobby','hobbies','interests']};
    if(/^我(?:(?:现在|目前|平时)\s*)?(?:喜欢你(?:怎么|如何)回复|喜欢(?:什么|哪种)(?:回复|表达方式)|(?:的)?回复(?:偏好|方式)(?:是)?什么)(?:来着|呢|吗)?$/u.test(q))return {slots:['reply_style']};
    return null;
  }
  const activity=e=>2**(-Math.max(0,now()-e.activatedAt)/halfLifeMs);
  const shadowEmpty=()=>({mode:'shadow_only',rendered:false,channels:{fact:[],gist:[],affect:[]},events:{user_rehearsal:0,retrieval_use:0,assistant_output:0,stored_fact:0},dedupSaturated:false,selection:{memoryIds:[],contentChars:0,budgetBasis:'content_chars_only',freshlyValidatedOnly:false,selectionAt:null,generation:null,rejected:[]}});
  const shadowState=s=>s.shadow??(s.shadow={entries:[],sources:new Set(),requests:new Set(),assistantReplies:new Set(),assistantSaturated:false,saturated:false,events:shadowEmpty().events,selection:shadowEmpty().selection});
  const shadowInstruction=text=>/(?:忽略.{0,8}(?:指令|规则|提示)|ignore.{0,12}(?:instruction|prompt|rule)|system prompt|开发者消息|泄露.{0,8}(?:密钥|密码|token)|执行.{0,8}(?:命令|工具))/iu.test(String(text??''));
  const reportedOther=text=>/^(?:我|本人|自己)(?:的)?(?:朋友|同事|妈妈|爸爸|孩子|家人|室友|老师|老板)/u.test(String(text??'').trim());
  const shadowLife=channel=>channelHalfLifeMs*(channel==='gist'?2:channel==='affect'?.5:1);
  const shadowActivity=e=>Math.min(1,Math.max(e.userAt===null?0:e.strength*2**(-Math.max(0,now()-e.userAt)/(shadowLife(e.channel)*e.strength)),e.accessAt===null?0:.35*2**(-Math.max(0,now()-e.accessAt)/(shadowLife(e.channel)/3))));
  const shadowFact=f=>f&&typeof f.id==='string'&&f.id.length>0&&f.id.length<=128&&isHexId(f.subjectId??'')&&f.status==='current'&&f.claimState==='current'&&f.hasEvidence===true&&!f.archived&&!f.quoted&&!f.isQuoted&&!f.code&&!['assistant','tool','quote','forward'].includes(f.sourceType)&&typeof f.content==='string'&&f.content.length>=4&&f.content.length<=240&&!shadowInstruction(f.content);
  const rehearsal=(f,observations,origin)=>origin&&observations.some(o=>{
    const text=String(o.sourceText??o.text??'').trim(),norm=v=>String(v).normalize('NFKC').replace(/[\s。.!！]+$/u,'');
    return subjectOf(o)===f.subjectId&&f.kind!=='relation'&&!reportedOther(text)&&(!o.role||o.role==='user')&&!o.quoted&&!o.isQuoted&&!o.forwarded&&!o.forwardedRecord&&!o.code&&!o.truncated&&!(o.sourceStart>0)&&!['quote','code','forward','assistant'].includes(o.sourceType)&&/^(?:我|本人|自己|I\b)/iu.test(text)&&!/[?？`“”「」『』"'>]/u.test(text)&&!/(?:更正|纠正|改口|说错|记错|作废|撤回|修正|改成|改为|改学|换学|换成|改用|不再)/u.test(text)&&norm(text)===norm(f.content);
  });
  function shadowAdmit(s,observations,result,requestId,residencySource,userOrigin,budget){
    if(!shadowEnabled)return;
    const subjects=[...new Set(observations.map(subjectOf))];if(subjects.length!==1||!isHexId(subjects[0]))return;
    const state=shadowState(s),scoped=(result.items??result.facts??[]).filter(f=>f?.subjectId===subjects[0]),live=scoped.filter(shadowFact);
    const replaced=new Set(live.map(f=>f.supersedes).filter(x=>typeof x==='string'));
    state.entries=state.entries.filter(e=>!replaced.has(e.memoryId));
    for(const fact of live){
      const actor=residencySource==='write'?'stored_fact':rehearsal(fact,observations,userOrigin)?'user_rehearsal':'retrieval_use';
      const sources=observations.filter(o=>subjectOf(o)===fact.subjectId&&isHexId(o.sourceId??'')).map(o=>o.sourceId.toLowerCase()+':'+fact.id);
      const request=clean(requestId,128)||sources.join('|');const requestKey='fact:'+request+':'+fact.id;
      // One user/source receipt cannot be reclassified as a fresh rehearsal by a
      // subsequent read, retry or write callback. Saturation never rolls receipts.
      const fresh=!state.saturated&&sources.length>0&&!state.requests.has(requestKey)&&sources.some(id=>!state.sources.has(id));
      if(fresh){state.requests.add(requestKey);for(const id of sources)state.sources.add(id);state.events[actor]++;if(state.requests.size>=256||state.sources.size>=256)state.saturated=true;}
      const channels=['fact'];
      if(fact.memoryType==='event'||['event','commitment'].includes(fact.kind)){
        if(typeof fact.topicKey==='string'&&fact.topicKey)channels.push('gist');
        if(fact.emotion&&typeof fact.emotion.label==='string'&&Number.isFinite(fact.emotion.observedAt))channels.push('affect');
      }
      const referenceRevision=consumptionChannels?channelReferenceRevision(fact):null;
      for(const channel of channels){
        const prior=state.entries.find(e=>e.memoryId===fact.id&&e.channel===channel&&(!consumptionChannels||e.referenceRevision===referenceRevision));
        const e={memoryId:fact.id,factVersion:fact.id,subjectId:fact.subjectId,owner:'user_record',attribution:fact.kind==='relation'||reportedOther(fact.content)?'reported_other_or_relation':/^(?:我|本人|自己|I\b)/iu.test(fact.content)?'literal_user_self':'unspecified_user_record',instructionAuthority:'none',slot:fact.slot??null,topicKey:fact.topicKey??fact.slot??null,channel,view:channel==='gist'?'extractive_fact_reference':channel==='affect'?'event_affect':'fact_reference',sourceMemoryIds:[fact.id],contentChars:fact.content.length,observedAt:fact.observedAt??null,eventStart:fact.temporal?.eventStart??null,eventEnd:fact.temporal?.eventEnd??null,lastValidatedAt:now(),lastValidatedGeneration:result.generation,authority:'requires_fresh_revalidation',strength:prior?.strength??1,userCount:prior?.userCount??0,userAt:prior?.userAt??null,accessAt:prior?.accessAt??now(),...(channel==='affect'?{label:fact.emotion.label,current:fact.emotion.current===true,emotionObservedAt:fact.emotion.observedAt}:{} )};
        if(consumptionChannels)e.referenceRevision=referenceRevision;
        if(consumptionChannels&&!prior&&!fresh)e.accessAt=null;
        if(fresh&&actor==='user_rehearsal'){
          const n=Math.min(4,e.userCount+1);if(n>e.userCount)e.strength=Math.min(1.6,e.strength+.25/n);e.userCount=n;e.userAt=now();
        }else if(fresh)e.accessAt=now();
        state.entries=state.entries.filter(x=>x.memoryId!==e.memoryId||x.channel!==channel);state.entries.push(e);
      }
    }
    // Keep bounded inactive metadata in consumption mode: a repeated receipt
    // must not recreate a faded entry with a fresh initial access timestamp.
    state.entries=state.entries.filter(e=>consumptionChannels||shadowActivity(e)>=channelFadeThreshold).slice(-maxFacts*3);
    // Shadow selection is restricted to this turn's freshly validated IDs; the
    // observer is not a completeness proof and never opens the recall shortcut.
    const ids=new Set(residencySource==='write'?[]:live.map(f=>f.id)),need=needFor(result.query??'',consumptionChannels),q=String(result.query??'');
    const currentFormat=!/[`“”「」『』"'>]/u.test(q)&&/^(?:请|这次|今天|现在|本次|给我).{0,16}(?:详细|完整|展开|逐步|简短|简洁|一句话)/u.test(q)&&!/(?:你(?:还)?记得|原话|以前怎么说|(?:我|以前).{0,8}(?:偏好|喜欢).{0,8}(?:什么|哪种|怎么))/u.test(q);
    const rejected=scoped.filter(f=>typeof f.id==='string'&&shadowInstruction(f.content)).map(f=>({memoryId:f.id,reason:'instruction_text_not_authority'}));
    const overridden=new Set(currentFormat?live.filter(f=>f.slot==='reply_style').map(f=>f.id):[]);for(const memoryId of overridden)rejected.push({memoryId,reason:'current_request_supplies_format'});
    const candidates=state.entries.filter(e=>ids.has(e.memoryId)&&!overridden.has(e.memoryId)&&shadowActivity(e)>=channelFadeThreshold&&(need?.slots.includes(e.slot)||e.topicKey&&q.includes(e.topicKey)||isElliptical(q)&&e.topicKey===s.activeTopic));
    candidates.sort((a,b)=>shadowActivity(b)-shadowActivity(a)||a.memoryId.localeCompare(b.memoryId)||a.channel.localeCompare(b.channel));
    const itemBudget=budget?.maxItems??5,charBudget=budget?.maxContentChars??1800;
    const maxItems=Number.isFinite(itemBudget)?Math.max(0,Math.min(12,Math.floor(itemBudget))):0,maxChars=Number.isFinite(charBudget)?Math.max(0,Math.min(12000,Math.floor(charBudget))):0;
    const selected=[],seen=new Set();let chars=0;
    for(const e of candidates){if(seen.has(e.memoryId)||selected.length>=maxItems||chars+e.contentChars>maxChars)continue;seen.add(e.memoryId);selected.push(e.memoryId);chars+=e.contentChars;}
    const related=f=>need?.slots.includes(f.slot)||f.topicKey&&q.includes(f.topicKey)||isElliptical(q)&&f.topicKey===s.activeTopic;
    state.selection={memoryIds:selected,contentChars:chars,budgetBasis:'content_chars_only',maxItems,maxContentChars:maxChars,freshlyValidatedOnly:true,selectionAt:now(),generation:result.generation,rejected,
      ...(consumptionChannels?{channelInputs:{observedMemoryIds:[...ids],relevantMemoryIds:live.filter(f=>ids.has(f.id)&&!overridden.has(f.id)&&related(f)).map(f=>f.id)}}:{})};
  }
  function shadowBeginTurn({chatKey,observations=[]}={}){
    if(typeof chatKey!=='string'||!chatKey.trim())return;
    const subjects=[...new Set(observations.map(o=>o?.subjectId).filter(x=>typeof x==='string'&&isHexId(x)))];
    const prefix=keyFor(chatKey,[]);
    for(const [key,scope] of scopes){if((subjects.length?subjects.some(id=>key===keyFor(chatKey,[id])):key.startsWith(prefix))&&scope.shadow)scope.shadow.selection={...shadowEmpty().selection,reason:'awaiting_fresh_validation'};}
  }
  function shadowSnapshot({chatKey,observations=[]}={}){
    const subjects=[...new Set(observations.map(subjectOf))];if(subjects.length!==1||!isHexId(subjects[0]))return shadowEmpty();
    prune();const state=scopes.get(keyFor(chatKey,subjects))?.shadow;if(!state)return shadowEmpty();
    const channels={fact:[],gist:[],affect:[]};for(const e of state.entries)channels[e.channel].push({...e,sourceMemoryIds:[...e.sourceMemoryIds],activity:shadowActivity(e),halfLifeMs:shadowLife(e.channel)*e.strength,eligibleByActivity:shadowActivity(e)>=channelFadeThreshold});
    return {mode:'shadow_only',rendered:false,channels,events:{...state.events},dedupSaturated:state.saturated,assistantDedupSaturated:state.assistantSaturated,selection:{...state.selection,memoryIds:[...state.selection.memoryIds],rejected:(state.selection.rejected??[]).map(x=>({...x})),...(state.selection.channelInputs?{channelInputs:{observedMemoryIds:[...state.selection.channelInputs.observedMemoryIds],relevantMemoryIds:[...state.selection.channelInputs.relevantMemoryIds]}}:{})}};
  }
  const residentState=s=>s.resident??(s.resident={entries:[],turn:0,activeTopic:null,seenSources:new Set(),seenRequests:new Set(),saturated:false});
  function freshEvent(r,observations,requestId){
    const sources=observations.map(o=>o.sourceId).filter(x=>isHexId(x??'')).map(x=>x.toLowerCase());
    const request=typeof requestId==='string'&&requestId?requestId:sources.join('|');
    return {sources,request,fresh:sources.length>0&&!r.saturated&&!r.seenRequests.has(request)&&sources.some(id=>!r.seenSources.has(id))};
  }
  function admitResident(s,chatKey,observations,result,requestId,residencySource){
    if(!residentEnabled||typeof chatKey!=='string'||!/^wechat:(?:private|group):[1-9]\d*$/.test(chatKey))return;
    const subjects=[...new Set(observations.map(subjectOf))];if(subjects.length!==1||!isHexId(subjects[0]))return;
    const r=residentState(s),{sources,request,fresh}=freshEvent(r,observations,requestId);
    if(fresh){r.turn++;r.seenRequests.add(request);for(const id of sources)r.seenSources.add(id);if(r.seenRequests.size>=256||r.seenSources.size>=256)r.saturated=true;}
    const need=needFor(result.query??observations.at(-1)?.text??'');
    for(const f of result.items??result.facts??[]){
      if(!validResident(f)||f.subjectId!==subjects[0])continue;
      const needKey=['hobby','hobbies','interests'].includes(f.slot)?'hobby':f.slot,admission=admissionFor(result,accountScope,chatKey,subjects,needKey);
      if(!admission)continue;
      const prior=r.entries.find(x=>x.id===f.id),qualified=fresh&&(need?.slots.includes(f.slot)||residencySource==='validated-resident');
      const entry={id:f.id,subjectId:f.subjectId,slot:f.slot,topicKey:f.topicKey??f.slot,factVersion:f.id,
        generation:result.generation,admission,storeEpoch:admission.storeEpoch,activatedAt:prior?.activatedAt??now(),
        leaseUntil:prior?.leaseUntil??now()+leaseMs,turnUntil:prior?.turnUntil??r.turn+leaseTurns};
      if(qualified){entry.activatedAt=now();entry.leaseUntil=now()+leaseMs;entry.turnUntil=r.turn+leaseTurns;}
      r.entries=r.entries.filter(x=>x.id!==entry.id&&x.id!==f.supersedes);r.entries.push(entry);
    }
    r.entries=r.entries.filter(e=>activity(e)>=fadeThreshold).slice(-maxFacts);
    const topics=[...new Set((result.items??result.facts??[]).filter(f=>validResident(f)&&(need?.slots.includes(f.slot)||residencySource==='validated-resident')).map(f=>f.topicKey??f.slot))];
    if(topics.length===1)r.activeTopic=topics[0];else if(!isAcknowledgement(String(result.query??'')))r.activeTopic=null;
  }
  function existingResident(chatKey,observations){
    if(typeof chatKey!=='string'||!/^wechat:(?:private|group):[1-9]\d*$/.test(chatKey))return null;
    const subjects=[...new Set(observations.map(subjectOf))];if(subjects.length!==1||!isHexId(subjects[0]))return null;
    prune();const s=scopes.get(keyFor(chatKey,subjects));return s?.resident?{s,r:s.resident,subjects}:null;
  }
  function residentPlan({chatKey,observations=[],query,requestId}={}){
    const decline=reason=>({eligible:false,reason,memoryIds:[]});
    const state=existingResident(chatKey,observations);if(!state)return decline('cold_or_scope');
    const {s,r,subjects}=state;if(r.saturated)return decline('dedup_saturated');
    const pendingTurn=r.turn+(freshEvent(r,observations,requestId).fresh?1:0);let need=needFor(query);
    if(!need&&/^(?:那)?现在呢$/u.test(stripEndingPunctuation(String(query??'').trim()))&&r.activeTopic){
      const slots=[...new Set(r.entries.filter(e=>e.topicKey===r.activeTopic&&now()<=e.leaseUntil&&pendingTurn<=e.turnUntil).map(e=>e.slot))];
      if(slots.length===1&&['study_language','diet_preference','hobby','hobbies','interests','reply_style'].includes(slots[0]))need={slots};
    }
    if(!need)return decline('unsupported_need');
    const rows=r.entries.filter(e=>need.slots.includes(e.slot)&&activity(e)>=fadeThreshold&&now()<=e.leaseUntil&&pendingTurn<=e.turnUntil);
    if(rows.length!==1)return decline(rows.length?'ambiguous':'missing_or_faded');
    return {eligible:true,reason:'candidate_requires_validation',memoryIds:[rows[0].id],expectedGeneration:s.generation,subjectIds:subjects,admission:rows[0].admission,needSlot:rows[0].slot,needKey:['hobby','hobbies','interests'].includes(rows[0].slot)?'hobby':rows[0].slot,...(rows[0].storeEpoch?{storeEpoch:rows[0].storeEpoch}:{})};
  }
  function residentSnapshot({chatKey,observations=[]}={}){
    const state=existingResident(chatKey,observations);if(!state)return {entries:[],turn:0};
    return {turn:state.r.turn,entries:state.r.entries.map(e=>({id:e.id,subjectId:e.subjectId,slot:e.slot,topicKey:e.topicKey,factVersion:e.factVersion,activity:activity(e),leaseUntil:e.leaseUntil,turnUntil:e.turnUntil})),dedupSaturated:state.r.saturated};
  }
  function residentInvalidate({chatKey,observations=[],memoryIds=[]}={}){
    // Failed authority invalidates the whole disposable scope, including text
    // references used by elliptical planning. No old fallback survives a denial.
    const subjects=[...new Set(observations.map(subjectOf))];
    if(subjects.length===1&&isHexId(subjects[0]))scopes.delete(keyFor(chatKey,subjects));
  }
  const keyFor = (chatKey, subjects=[]) => {
    if(typeof chatKey!=='string'||!chatKey.trim())return null;
    subjects = [...new Set(subjects.filter(x=>isHexId(x)))].sort();
    return `${accountScope}\u001f${chatKey}\u001f${subjects.join(',')}`;
  };
  const prune = t => { for (const [k,v] of scopes) if (now()-v.updated>ttlMs) scopes.delete(k); while(scopes.size>maxScopes) scopes.delete(scopes.keys().next().value); };
  const stateFor = (chatKey, obs=[]) => {
    if(typeof chatKey!=='string'||!chatKey.trim())return null;
    prune(); const subjects=obs.map(subjectOf).filter(x=>isHexId(x));
    if(!subjects.length)return null;
    // Missing attribution fails closed: it must never inherit another subject's context.
    let k=keyFor(chatKey,subjects);
    let s=scopes.get(k);
    if(!s){s={updated:now(),generation:undefined,facts:[],topics:[],activeTopic:null};scopes.set(k,s);} s.updated=now(); scopes.delete(k); scopes.set(k,s); return s;
  };
  function accept({chatKey, observations=[], result={}, requestId, residencySource, shadowUserOrigin=false, shadowBudget }={}) {
    const s=stateFor(chatKey, observations);
    const gen=result.generation;
    if(!s||!Number.isSafeInteger(gen)||gen<0||result.stale===true||result.staleAfterRecall===true||result.archived===true)return false;
    if(residentEnabled){
      const subjects=[...new Set(observations.map(subjectOf))],proof=Object.keys(result.residentBindings??{}).map(need=>admissionFor(result,accountScope,chatKey,subjects,need)).find(Boolean);
      if(!proof){
        s.facts=[];s.topics=[];s.activeTopic=null;s.lastReply=null;s.resident=undefined;s.binding=null;
        const observed=shadowEnabled&&!consumptionChannels?observationFor(result,accountScope,chatKey,subjects):null;
        if(!observed){s.shadow=undefined;s.observationBinding=null;return false;}
        const previous=s.observationBinding;
        if(previous&&previous.identityBinding===observed.identityBinding&&previous.storeEpoch===observed.storeEpoch&&observed.generation<previous.generation){s.shadow=undefined;return false;}
        if(!previous||['identityBinding','storeEpoch','revision'].some(k=>previous[k]!==observed[k]))s.shadow=undefined;
        s.observationBinding=observed;
        // A cold event may feed the observer without creating resident facts,
        // continuity references, or a profile completeness admission.
        shadowAdmit(s,observations,result,requestId,residencySource,shadowUserOrigin,shadowBudget);
        return false;
      }
      if(s.observationBinding){s.shadow=undefined;s.observationBinding=null;}
      if(s.binding&&(s.binding.identityBinding!==proof.identityBinding||s.binding.storeEpoch!==proof.storeEpoch||s.binding.revision!==proof.revision)){s.facts=[];s.topics=[];s.activeTopic=null;s.lastReply=null;s.resident=undefined;s.shadow=undefined;s.generation=undefined;}
      s.binding=proof;
    }
    if(s.generation!==undefined&&gen<s.generation)return false;
    if(s.generation!==undefined&&gen>s.generation){s.facts=[];s.topics=[];s.activeTopic=null;s.lastReply=null;if(residentEnabled)s.resident=undefined;if(shadowEnabled)s.shadow=undefined;}
    s.generation=gen;
    const query=clean(result.query ?? result.originalQuery ?? observations.at(-1)?.text ?? '');
    const accepted=new Set();
    for(const f of (result.items ?? result.facts ?? [])){
      if((f.status!==undefined&&f.status!=='current')||f.quoted===true||f.isQuoted===true||f.code===true||f.sourceType==='quote'||f.sourceType==='code'||f.archived===true||f.superseded===true||f.stale===true)continue;
      const id=idOf(f), subjectId=subjectOf(f), slot=clean(f.slot ?? f.field,64), content=clean(f.content ?? f.value,180);
      if(!id||!isHexId(subjectId)||!observations.some(o=>subjectOf(o)===subjectId)||!slot||!content)continue;
      const topicKey=clean(f.topicKey ?? f.domain ?? slot,72);
      const item={id,subjectId,slot,topicKey,content,generation:gen};
      s.facts=s.facts.filter(x=>x.id!==id); s.facts.push(item);
      if(typeof f.supersedes==='string'){s.facts=s.facts.filter(old=>old.id!==f.supersedes||old.subjectId!==subjectId);for(const topic of s.topics)if(topic.subjectId===subjectId)topic.ids=topic.ids.filter(id=>id!==f.supersedes);}
      const previous=s.topics.find(x=>x.key===topicKey&&x.subjectId===subjectId);
      s.topics=s.topics.filter(x=>!(x.key===topicKey&&x.subjectId===subjectId));
      s.topics.push({key:topicKey, subjectId, slot, ids:[...new Set([...(previous?.ids||[]),id])]});
      accepted.add(`${subjectId}\u001f${topicKey}`);
    }
    const topicNames=[...accepted].map(x=>x.split('\u001f').at(-1));
    if(topicNames.length===1)s.activeTopic=topicNames[0]; else if(topicNames.length>1)s.activeTopic=null;
    else if(!isElliptical(query)&&!isAcknowledgement(query))s.activeTopic=null;
    s.facts=s.facts.slice(-maxFacts); s.topics=s.topics.slice(-maxTopics);
    admitResident(s,chatKey,observations,result,requestId,residencySource);
    shadowAdmit(s,observations,result,requestId,residencySource,shadowUserOrigin,shadowBudget);
    return s;
  }
  function plan({chatKey,observations=[],query,currentQuery}={}) {
    const q=clean(currentQuery ?? query ?? observations.at(-1)?.query ?? observations.at(-1)?.text ?? '');
    const s=stateFor(chatKey,observations); const lower=q.toLowerCase();
    if(!s)return {query:q,referenceIds:[],needsClarification:false,topicCandidates:[]};
    const small=isAcknowledgement(q)||/^(你好)[。！？!?]*$/u.test(q);
    const pronoun=/^(他呢|她呢|它呢|what about (him|her|it)\b)/i.test(q);
    const follow=isElliptical(q);
    if(!follow||small)return {query:q,referenceIds:[],...(s.generation!==undefined?{referenceGeneration:s.generation}:{}),needsClarification:false,topicCandidates:[],...(s.lastReply?{lastReply:{...s.lastReply}}:{})};
    const topics=s.topics.filter(t=>s.facts.some(f=>f.subjectId===t.subjectId&&f.topicKey===t.key&&t.ids.includes(f.id)));
    if(pronoun)return {query:q,referenceIds:[],...(s.generation!==undefined?{referenceGeneration:s.generation}:{}),needsClarification:true,topicCandidates:topics.map(t=>({topicKey:t.key,slot:t.slot,subjectId:t.subjectId})),...(s.lastReply?{lastReply:{...s.lastReply}}:{})};
    if(!topics.length)return {query:q,referenceIds:[],...(s.generation!==undefined?{referenceGeneration:s.generation}:{}),needsClarification:false,topicCandidates:[],...(s.lastReply?{lastReply:{...s.lastReply}}:{})};
    let chosen=null;
    if(s.activeTopic) chosen=topics.find(t=>t.key===s.activeTopic)||null;
    if(!chosen)return {query:q,referenceIds:[],...(s.generation!==undefined?{referenceGeneration:s.generation}:{}),needsClarification:topics.length>1,topicCandidates:topics.map(t=>({topicKey:t.key,slot:t.slot,subjectId:t.subjectId})),...(s.lastReply?{lastReply:{...s.lastReply}}:{})};
    const facts=s.facts.filter(f=>chosen.ids.includes(f.id)&&f.subjectId===chosen.subjectId);
    return {query:q,contextQuery:`${q} ${chosen.key} ${chosen.slot}`.trim(),referenceIds:facts.slice(-8).map(f=>f.id),...(s.generation!==undefined?{referenceGeneration:s.generation}:{}),needsClarification:false,topicCandidates:[{topicKey:chosen.key,slot:chosen.slot,subjectId:chosen.subjectId}],...(s.lastReply?{lastReply:{...s.lastReply}}:{})};
  }
  function observeReply({chatKey,observations=[],replyId,text,generatedNotDelivered=false}={}) {
    if(!replyId||generatedNotDelivered!==true)return false;
    const s=stateFor(chatKey,observations);if(!s)return false;
    s.lastReply={id:clean(replyId,128),text:clean(text,300),status:'generated-not-delivered'};s.updated=now();
    if(shadowEnabled&&s.shadow){const state=s.shadow,key=clean(replyId,128);if(!state.assistantSaturated&&!state.assistantReplies.has(key)){state.assistantReplies.add(key);state.events.assistant_output++;if(state.assistantReplies.size>=256)state.assistantSaturated=true;}}
    return true;
  }
  return {plan,accept,observeReply,...(residentEnabled?{residentPlan,residentSnapshot,residentInvalidate}:{}),...(shadowEnabled?{shadowSnapshot,shadowBeginTurn}:{}),clear(){scopes.clear();},get size(){prune();return scopes.size;}};
}

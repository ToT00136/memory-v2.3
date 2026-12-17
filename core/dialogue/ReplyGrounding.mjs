/**
 * High-precision draft diagnostics. This module never edits or replaces a
 * generated reply; ambiguous cases fail open.
 */
import {stripUntrustedExamples} from './EvidenceUsage.mjs';

const unobtrusive = value => stripUntrustedExamples(String(value ?? '')).replace(/https?:\/\/\S+/gi,' ').trim();
const maskUntrusted = value => String(value??'')
  .replace(/(?:```[\s\S]*?```|`[^`]*`|^[ \t]*>[ \t]?.*?$|[“「『][^”」』]*[”」』]|"[^"]*"|'[^']*'|‘[^’]*’)/gm,match=>match.replace(/[^\r\n]/g,' '))
  .replace(/https?:\/\/\S+/gi,match=>match.replace(/[^\r\n]/g,' '));
const asking = value => /[?？]|(?:吗|么)\s*[。！!]*$/.test(unobtrusive(value));
const preferencePattern = /(?:不太喜欢|不怎么喜欢|不喜欢|很喜欢|特别喜欢|喜欢|偏爱|偏好|不太爱|不爱|爱吃|讨厌)/u;
const actionPattern = /(?:每天|每周|每月|一周|一天|经常|总是|习惯(?:性)?|通常|偶尔|很少|从不|不常|一直).{0,12}(?:吃|喝|点|选|用|使用|做|参加|去)|(?:吃|喝)(?:得少|得不多|得很多|很少|不多|得多)|(?:不吃|不喝|不点|不能吃|不能喝|不耐受|过敏|吃不太来|吃不了|喝不了)|(?:能|不能|会|不会).{0,5}(?:吃|喝|点|使用)|(?:以后|下次).{0,12}(?:避开|不放|不点|不吃|不喝)|(?:点菜|点外卖).{0,12}(?:避开|不放|不辣)/u;
const ownTastePattern = /(?:我|本人)(?:也|其实|本来)?(?:不太喜欢|不怎么喜欢|不喜欢|很喜欢|喜欢|偏好|爱吃)|.{0,3}我(?:这边)?(?:也)?(?:一般般|还行|不太喜欢|不喜欢)/u;
const exclusion = /(?:你|用户)(?:就是|本来|一直)?(?:不太喜欢|不喜欢|喜欢|偏好).{0,8}(?:辣|咖啡|茶|牛奶|甜|香菜)/u;
const uncertain = /(?:不确定|无法确定|不能确定|不知道|说不准|拿不准|不清楚|没说过|没有提过|是否|会不会|不等于|不代表|并不意味着|不是|并不是)/u;

const normTopic=value=>{
 const text=String(value??'').normalize('NFKC').replace(/(?:口味|食物|这种|那个|的)$/u,'').replace(/味$/u,'').trim();
 if(/辣/u.test(text))return '辣';
 return text;
};
function topicMentions(value){
 const raw=unobtrusive(value),out=new Set();
 for(const match of raw.matchAll(/辣(?:味|椒|菜)?|咖啡|奶茶|牛奶|香菜|甜食|甜|辣的/gu))out.add(normTopic(match[0]));
 return [...out].filter(Boolean);
}
const preferenceSlot=/^(?:diet|food|taste|beverage|drink|spicy_food|coffee|cuisine)_preference$/i;
const isPreferenceFact=f=>f&&(f.kind==='preference'||preferenceSlot.test(String(f.slot??'')));
function domainFor(query,facts,observations,contextResolved){
 const requested=topicMentions(query);
 if(requested.length===1)return requested[0];
 if(requested.length>1)return '';
 const observationTopics=[...new Set(observations.filter(o=>preferencePattern.test(unobtrusive(o.sourceText??o.text))).flatMap(o=>topicMentions(o.sourceText??o.text)))];
 if(!asking(query)&&observationTopics.length===1)return observationTopics[0];
 const factTopics=[...new Set(facts.flatMap(f=>topicMentions(f.content)))];
 return contextResolved===true&&factTopics.length===1?factTopics[0]:'';
}
function observationHasSupportedBehavior(observations,topic,subjectId){
  return observations.some(o=>{
    if(o?.subjectId!==subjectId)return false;
    const raw=typeof o.sourceText==='string'?o.sourceText:o.text;
    const clean=unobtrusive(raw);
    // A question's premise is not an assertion/evidence.
    return !!clean&&!asking(clean)&&clean.includes(topic)&&actionPattern.test(clean);
  });
}
function factHasSupportedBehavior(facts,topic,subjectId){
  return facts.some(f=>f?.subjectId===subjectId&&f.status==='current'&&f.archived!==true&&f.claimState!=='disputed'&&f.hasEvidence===true&&topicMentions(f.content).includes(topic)&&actionPattern.test(String(f.content??'')));
}
function findingFor(text,code,pattern,topic){
  const match=pattern.exec(text);if(!match)return null;
  const start=Math.max(0,match.index),end=Math.min(text.length,start+match[0].length);
  return {code,span:{start,end,text:text.slice(start,end)},topic};
}
function assertedBehaviorFinding(text,topic){
 let start=0,topicCarries=false;
 for(const separator of text.matchAll(/[，,。！？!?；;\n]+/gu)){
   const end=separator.index,clause=text.slice(start,end);start=end+separator[0].length;
   const sameTopic=clause.includes(topic)||topicCarries;
   if(sameTopic&&!uncertain.test(clause)){
     const finding=findingFor(clause,'preference_to_behavior',actionPattern,topic);
     if(finding){finding.span.start+=start-separator[0].length-clause.length;finding.span.end+=start-separator[0].length-clause.length;return finding;}
   }
   topicCarries=/^[，,]+$/u.test(separator[0])&&(clause.includes(topic)||topicCarries);
 }
 const tail=text.slice(start);
 if((tail.includes(topic)||topicCarries)&&!uncertain.test(tail)){
   const finding=findingFor(tail,'preference_to_behavior',actionPattern,topic);
   if(finding){finding.span.start+=start;finding.span.end+=start;return finding;}
 }
 return null;
}

/**
 * Examines only scoped, supported preference answers. Returns annotations for
 * the caller; `text` is always returned byte-for-byte unchanged by this API.
 */
export function reviewReplyGrounding({text='',contract={},query='',observations=[],items=[]}={}){
 const raw=String(text??''), noReview={eligible:false,needsRepair:false,findings:[],supportedFacts:[]};
 const scope=replyGroundingScope({contract,query,observations,items});
 if(!raw||!scope.eligible)return noReview;
 const {subjectId,topic,facts,observations:obs}=scope;
 const supportedBehavior=observationHasSupportedBehavior(obs,topic,subjectId)||factHasSupportedBehavior(facts,topic,subjectId);
 // Mask untrusted regions without changing string length: spans still index
 // the original draft, and user-supplied quoted text is never actionable.
 const body=maskUntrusted(raw);
 const findings=[];
 if(!supportedBehavior){
   const action=assertedBehaviorFinding(body,topic);
   if(action&&body.includes(topic))findings.push(action);
 }
 const selfTaste=findingFor(body,'assistant_self_attribution',ownTastePattern,topic);
 if(selfTaste&&body.includes(topic)&&!uncertain.test(body)&&!exclusion.test(body))findings.push(selfTaste);
 return {eligible:true,needsRepair:findings.length>0,findings,supportedFacts:facts.map(f=>f.id).filter(Boolean)};
}

/** Draft-independent scope gate usable before an answer is generated. */
export function replyGroundingScope({contract={},query='',observations=[],items=[]}={}){
 const noScope={eligible:false,subjectId:null,topic:'',facts:[],observations:[],supportedFacts:[]};
 if(!Array.isArray(observations)||!Array.isArray(items)||!contract||!['answer','acknowledge'].includes(contract.mode)||contract.facet!==undefined&&contract.facet!=='preference')return noScope;
 if(['literal','elicit','task','source','resolve_conflict','answer_unknown','clarify','summarize_events'].includes(contract.mode)||/(?:^|[，,。\s])(?:他|她|朋友|同事|妈妈|爸爸|老板|室友|某人)/u.test(unobtrusive(query)))return noScope;
 const currentPreferences=items.filter(f=>f&&typeof f.content==='string'&&f.status==='current'&&f.archived!==true&&isPreferenceFact(f));
 const currentObs=observations.filter(o=>o&&typeof (o.sourceText??o.text)==='string'&&o.subjectId);
 const ids=new Set([...currentPreferences.map(x=>x.subjectId),...currentObs.filter(o=>preferencePattern.test(unobtrusive(o.sourceText??o.text))).map(o=>o.subjectId)]);
 // A mixed-speaker turn cannot be narrowed safely by string similarity.
 if(ids.size!==1)return noScope;
 const subjectId=[...ids][0],obs=currentObs.filter(o=>o.subjectId===subjectId);
 const currentEvidence=items.filter(f=>f?.subjectId===subjectId&&f.status==='current'&&f.archived!==true&&f.claimState!=='disputed'&&f.hasEvidence===true&&typeof f.content==='string');
 const facts=currentPreferences.filter(f=>f.subjectId===subjectId&&f.hasEvidence===true);
 const sourcePreference=obs.some(o=>!asking(unobtrusive(o.sourceText??o.text))&&preferencePattern.test(unobtrusive(o.sourceText??o.text)));
 const hasPreferenceEvidence=sourcePreference||currentPreferences.some(f=>f.subjectId===subjectId&&f.hasEvidence===true&&preferencePattern.test(f.content));
 if(!hasPreferenceEvidence||currentPreferences.some(f=>f.subjectId===subjectId&&f.claimState==='disputed'))return noScope;
 const topic=domainFor(query,facts,obs,contract.contextResolved===true);
 if(!topic)return noScope;
 return {eligible:true,subjectId,topic,facts:currentEvidence,observations:obs,supportedFacts:currentEvidence.map(f=>f.id).filter(Boolean)};
}

/** Source-bound reply planning, not an answer template or an output rewriter. */
import {stripUntrustedExamples} from './EvidenceUsage.mjs';
import {classifyResponsePresentation} from './ResponsePresentation.mjs';

const clip=(value,n=240)=>Array.from(String(value??'')).slice(0,n).join('');
const plain=value=>stripUntrustedExamples(String(value??'')).replace(/https?:\/\/\S+/gi,' ').trim();
const question=text=>/[?？]|[吗呢么]\s*[。！!]*$|^(?:请|帮我)?(?:告诉我|回忆|回顾)|什么|哪(?:个|种|些|天|年)|多少|多久|怎么|为何|为什么|^(?:what|when|where|why|how|do|did|does|is|are|can|could)\b/i.test(text);
const types=[
 ['preference',/(?:不太|不怎么|不|很|特别|比较|更|最)?(?:喜欢|喜爱|偏好|偏爱)|讨厌|厌恶/gu],
 ['intention',/(?:不太|不|很)?(?:愿意|想要)|不想|打算|计划|准备/gu],
 ['ability',/(?:不会|会)(?=游泳|做菜|做饭|骑车|开车|编程|写代码|弹琴|说英语|说日语)|不擅长|擅长/gu],
 ['behavior',/(?:从不|不|很少|偶尔|经常|每天)(?:吃|喝|使用|运动|熬夜)/gu],
 ['constraint',/过敏|忌口|不能吃|不能喝/gu],
 ['completion',/已经完成|已完成|完成了|尚未完成|还没完成|没有完成/gu],
];
const label={preference:'喜好',intention:'意愿或计划',ability:'能力',behavior:'实际行为',constraint:'限制条件',completion:'完成状态'};
export function predicateAnchors(text=''){
 const source=plain(text),found=[];
 for(const [kind,pattern] of types){pattern.lastIndex=0;for(const match of source.matchAll(pattern))found.push({kind,predicate:match[0],at:match.index});}
 return found.sort((a,b)=>a.at-b.at).filter((x,i,all)=>all.findIndex(y=>y.kind===x.kind&&y.predicate===x.predicate)===i).map(({kind,predicate})=>({kind,predicate}));
}
function requestedFacet(query){
 if(/为什么|为何|什么原因|why\b/i.test(query))return 'reason';
 if(/多久|多长时间|几年|几个月|how long/i.test(query))return 'duration';
 if(/(?:中间|具体|详细).{0,12}(?:步骤|过程|做了|做过|怎么|实现)|哪些步骤|怎么实现|用了什么/i.test(query))return 'details';
 if(/过敏|忌口|能不能吃|能不能喝|不能吃|不能喝/.test(query))return 'constraint';
 if(/愿不愿意|愿意|想不想|打算|准备|计划/.test(query))return 'intention';
 if(/(?:会不会|能不能|不会)(?:游泳|做菜|做饭|骑车|开车|编程|写代码|弹琴|说英语|说日语)|擅不擅长|擅长/.test(query))return 'ability';
 if(/喜不喜欢|喜欢|喜好|偏好|口味|讨厌/.test(query))return 'preference';
 if(/点.{0,12}(?:菜|外卖)|点不点|会不会点|吃不吃|喝不喝|是不是不吃|是不是不喝|真的不吃|真的不喝|(?:我|他|她).{0,5}(?:吃|喝).{0,10}[吗么]/.test(query))return 'behavior';
 if(/先.{0,20}后来|先做了什么|进展|先后|时间线|经过|后来/.test(query))return 'chronology';
 return 'current';
}
const explicitDuration=value=>{
 const text=value.replace(/\d{4}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?/gu,' ').replace(/\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?/gu,' ');
 return [...text.matchAll(/(?:\d+\s*|一|两|二|三|四|五|六|七|八|九|十|半)(?:年|个月|周|星期|天|小时)/gu)].some(m=>!/^\s*(?:前|后|以前|之后|时)/u.test(text.slice(m.index+m[0].length)));
};

export function buildAnswerContract({query='',observations=[],items=[],plan={},abstain=false,needsClarification=false,writeEligible=false,hasEvidence=false,emotionalEvent=false}={}){
 const text=plain(query),presentation=classifyResponsePresentation({query,hasFacts:items.length>0,abstain,hasEvidence});
 if(presentation.mode==='VERBATIM')return {text:'',mode:'literal',anchors:[],facet:null};
 if(/(?:考考我|问我|给我出题|向我提问|quiz me|ask me)/i.test(text))return {text:'',mode:'elicit',anchors:[],facet:null};
 const taskVerb='(?:解释|说明|讲解|分析|写|改|修复|优化|生成|设计|规划|安排|制定|推荐|比较|解决|翻译|总结|编写|实现)';
 if(new RegExp('(?:请(?:你)?|帮我|给我|为我|替我|麻烦你?|我想让你|我想请你).{0,12}'+taskVerb+'|^'+taskVerb,'u').test(text))return {text:'',mode:'task',anchors:[],facet:null};
 const asking=question(text),facet=requestedFacet(text);
 const subjects=new Set(observations.map(o=>o?.subjectId).filter(Boolean));
 const facts=items.filter(x=>x&&typeof x.content==='string'&&subjects.has(x.subjectId));
 if(!facts.length&&!writeEligible&&!abstain&&!needsClarification&&presentation.mode!=='PROVENANCE')return {text:'',mode:'none',anchors:[],facet};
 // A statement supplies new data. A question's wording is never evidence for
 // its own premise. Recalled fact metadata was authoritatively scoped upstream.
 const statements=!asking?observations.filter(o=>subjects.has(o?.subjectId)).map(o=>plain(o.sourceText??o.text)).filter(Boolean):[];
 const evidence=statements.length?statements:facts.map(x=>x.content);
 const anchors=[...new Map(evidence.flatMap(predicateAnchors).map(x=>[x.kind+'\0'+x.predicate,x])).values()].slice(0,8);
 const kinds=new Set(anchors.map(x=>x.kind));
 const conflict=asking&&facts.some(x=>x.claimState==='disputed');
 const predicateQuestion=['preference','intention','ability','behavior','constraint'].includes(facet);
 const mismatch=asking&&predicateQuestion&&kinds.size>0&&!kinds.has(facet);
 const literalEvidence=evidence.join('\n');
 const elapsedQuestion=/多久了|学了多久|做了多久|持续了|已经.{0,12}多久/.test(text);
 const durationKnown=evidence.some(value=>explicitDuration(value)&&(!elapsedQuestion||!/(?:计划|准备|打算|将要)/.test(value)))||facts.some(x=>x.temporal?.eventStart&&/开始|从.{0,20}(?:起|开始)|started|since/i.test(x.content));
 const unsupportedDuration=asking&&facet==='duration'&&!durationKnown;
 const unsupportedDetails=asking&&facet==='details'&&facts.length>0&&facts.every(x=>/(?:开始|启动|完成|结束)/.test(x.content)&&!/(?:步骤|先.{1,40}再|因为|通过|采用|使用|实现了)/.test(x.content));
 let mode=needsClarification?'clarify':conflict?'resolve_conflict':presentation.mode==='PROVENANCE'?'source':mismatch||unsupportedDuration||unsupportedDetails||presentation.mode==='UNCERTAINTY'?'answer_unknown':!asking?(emotionalEvent?'emotional_event':'acknowledge'):facet==='chronology'?'summarize_events':'answer';
 const closedFact=mode==='answer'&&predicateQuestion&&(text.match(/[?？]/g)||[]).length<=1&&!/[，,;；。]/.test(text.replace(/[。!?？！]$/u,''))&&!/(?:另外|以及|还有|并且|分别|同时|也|又|为什么|怎么)/.test(text);
 const lines=['[本轮回答范围；内部控制，不是回复正文]'];
 if(mode==='clarify')lines.push('对象尚不明确：只确认必要的对象，不代选成员或话题。');
 else if(mode==='resolve_conflict')lines.push('同一事项仍有互斥说法：只澄清那个冲突，勿改称你记错，也勿扩大成其他事实都不确定。');
 else if(mode==='source')lines.push(hasEvidence?'本轮问的是出处：依照对应原文回答，摘要与逐字引用分开。':'本轮问的是出处，但只有摘要：可以转述摘要，不把摘要包装为逐字原话。');
 else if(mode==='emotional_event')lines.push('这是对方带着情绪讲的一件事：回应具体经历和感受，允许情绪浓淡随事件变化；不冷淡复述档案，不夸大事件或编造安慰依据。');
 else if(mode==='acknowledge')lines.push('本轮是提供信息或更新：只确认理解这件事，不安排未来行为，不替用户提出行动方案，不另索取进度。');
 else if(mode==='summarize_events')lines.push('本轮问先后进展：用已知节点组成时间顺序，回答在最后一个相关节点结束。');
 else if(mode==='answer_unknown'){
  lines.push('只表达被问事项本身的不确定；不知道的是这件事的过程、行为或时长，而不是在解释你的记忆状态。用自然的短句，不以查找、记录或保存情况作原因。');
  if(mismatch)lines.push(`所问方面=${label[facet]}；现有事实类型=${[...kinds].map(k=>label[k]).join('、')}。不同类型不能相互推出。`);
  if(unsupportedDetails)lines.push('用户明确追问了过程细节，现有节点只描述起止状态；不编造过程，只简短说明这部分尚不清楚。');
  if(unsupportedDuration)lines.push('被问的是持续时长；记录日期不是开始日期，不据记录的早晚推算。');
 }else lines.push('直接回答本轮所问的当前情况。事实已足够时到此收住，不把已确认内容反问用户，不以反问表示肯定；没有索要建议就不附加行动建议。');
 if(closedFact)lines.push('这是一个封闭事实问题：正文只表达用户所问属性的一个判断，完成这一判断就结束；不再用第二个判断补充、解释或替换它。');
 if(plan.contextResolved===true)lines.push('本轮省略对象已由上一话题确认，沿该事项回答，不重新泛问指哪件事。');
 if(anchors.length&&mode!=='source')lines.push('每条事实的主体沿用原归属；用户原话里的我指发言人，不是你。回答对方自身情况用你或省略主语，不把用户偏好变成回复者自己的喜好。');
 if(anchors.length&&mode!=='source')lines.push('核心判断保留这些谓词与程度：'+anchors.map(x=>`${label[x.kind]}「${x.predicate}」`).join('；')+'。句式可以自然变化，但不省略程度词、不替换成别种属性、不加强判断。');
 if(kinds.has('preference')&&mode!=='source')lines.push('这是喜好程度，与实际行为和耐受能力各自独立。喜欢辣味不能推出能吃辣；不太喜欢辣味不能推出吃不太来。回答只保留有依据的属性，不给另一属性补结论，也不承诺以后避开某物。');
 if(!['source','clarify','resolve_conflict'].includes(mode))lines.push('只谈所问方面；未被问及的缺项不进入正文，不自述知道多少。当前情况不代表一直如此。');
 return {text:clip(lines.join('\n'),1100),mode,facet,anchors,closedFact};
}

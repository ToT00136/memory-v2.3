import {boundedSource} from './SourceEvidence.mjs';
const isHexId=value=>typeof value==='string'&&/^[a-f0-9]{64}$/i.test(value);
const scrub=text=>String(text??'')
 .replace(/\x60{3}[\s\S]*?\x60{3}|~~~[\s\S]*?~~~/g,' ')
 .replace(/\x60[^\x60\n]*\x60/g,' ')
 .replace(/[“「『][^”」』]*[”」』]|"[^"\n]*"|‘[^’]*’/g,' ')
 .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f<>]/g,' ')
 .replace(/\s+/g,' ').trim();
const saveCue=/(?:记住|记下来|记一下|帮我记|请记得|请保存|以后(?:聊天|回答|叫我|别|不要|都|每次)|更正|纠正|不再|改成|更新为|换成|约好|约定|计划|打算|正在学习|在学习|我(?:叫|住在|来自|从事|负责|偏好|喜欢|不喜欢|更喜欢|不吃|对.{0,8}过敏|长期在|最近在)|i(?:'m| am| prefer| like| dislike| live in| work as| study| have an allergy)|remember (?:that|this)|from now on)/i;
const obviousNoise=/^(?:早(?:上好)?|晚上好|中午好|你好|嗨|哈喽|在吗|嗯+|好(?:的)?|行|收到|懂了|谢谢|谢了|哈哈+|笑死|晚安|拜拜|再见|先这样|回头聊)[。！!？?,.， ]*$/i;
const historicalQuestion=/(?:你还记得|我说过什么|以前说过什么|我学什么|我喜欢什么|(?:我|你)?(?:之前|以前|上次|刚才|过去).{0,30}(?:什么|多少|哪个|哪里|吗|是否|[？?]))/i;

const writeOverride=/(?:记住|记下来|记一下|帮我记|请保存|更正|纠正|不再|改成|改学|更新为|换成|现在(?:改|只|开始|不|已经))/i;

export function classifyMemoryWrite(observations,{minCharsToExtract=8,maxCharsPerObservation=1200}={}){
 const source=Array.isArray(observations)?observations:[];
 const eligible=source.filter(o=>o&&(!o.role||o.role==='unknown'||o.role==='user')&&isHexId(o.subjectId)&&isHexId(o.sourceId)&&typeof o.text==='string'&&o.text.trim())
  .map(o=>({...o,_text:scrub(o.text).slice(0,Math.max(1,Number(maxCharsPerObservation)||1200))}));
 if(!eligible.length)return {write:false,reason:'no_attributed_observation',observations:[]};
 const candidates=eligible.filter(o=>o._text.length>=(writeOverride.test(o._text)?4:Math.max(1,Number(minCharsToExtract)||8))&&!obviousNoise.test(o._text)&&(!historicalQuestion.test(o._text)||writeOverride.test(o._text))&&(!/[？?]\s*$/.test(o._text)||saveCue.test(o._text)));
 if(!candidates.length)return {write:false,reason:'short_ack_or_historical_question',observations:[]};
 const explicit=candidates.filter(o=>saveCue.test(o._text));
 const chosen=candidates;
 return {write:true,reason:explicit.length?'explicit_memory_or_update':'candidate_for_conservative_extraction',
  subjectIds:[...new Set(chosen.map(o=>o.subjectId.toLowerCase()))],
  sourceIds:[...new Set(chosen.map(o=>o.sourceId.toLowerCase()))],
  observations:chosen.map(({_text,...o})=>({...o,...(typeof o.sourceText==='string'?boundedSource(o.sourceText,{...o,limit:Math.max(1,Number(maxCharsPerObservation)||1200)}):{})}))};
}

/** Same-budget context composition for ordinary recall and bounded associations. */
import {classifyResponsePresentation,renderPresentationContextDetails} from './ResponsePresentation.mjs';

const clean=(value,n=120)=>Array.from(String(value??'').replace(/[\u0000-\u001f<>]/g,' ').replace(/\s+/g,' ').trim()).slice(0,n).join('');
const emotionNames={happy:'开心',excited:'兴奋',grateful:'感激',relieved:'松了口气',calm:'平静',sad:'难过',angry:'生气',anxious:'担心',afraid:'害怕',nervous:'紧张',disappointed:'失望',lonely:'孤单',tired:'疲惫'};
const date=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)?value:null;

function relationNote(link,seed,target,index){
 const anchor=clean(link.anchor,80);
 if(!anchor||seed.subjectId!==target.subjectId)return '';
 const shared=link.linkType==='shared_topic'||link.linkType==='same_topic'?'同一主题':'共同实体';
 const parts=[`关联补入：对应第${index}条，${shared}“${anchor}”`];
 const relation=link.relation??link.eventRelation??link.timeRelation;
 const targetDate=date(link.targetEventStart??link.eventStart??target.temporal?.eventStart);
 const seedDate=date(link.seedEventStart??seed.temporal?.eventStart);
 // Recorded time never certifies event sequence. Dates and metadata must agree.
 if(seedDate&&targetDate){
  if(relation==='after'&&targetDate>seedDate)parts.push(`事件时间为后继（${targetDate}）`);
  else if(relation==='before'&&targetDate<seedDate)parts.push(`事件时间为前驱（${targetDate}）`);
  else if(relation==='overlap'||relation==='same')parts.push(`事件日期相近或重叠（${targetDate}）`);
  else parts.push(`事件日期 ${targetDate}`);
 }else if(targetDate)parts.push(`事件日期 ${targetDate}`);
 if(link.timeBasis==='observed'||link.axes?.timeBasis==='observed')parts.push('时间排序仅参考消息记录时间，不证明事件先后');
 const emotion=target.associationEmotion??target.emotion;
 if(emotion&&emotionNames[emotion.label]){
  parts.push(`该事件中的自述情绪：${emotionNames[emotion.label]}${emotion.intensity>=.8?'，强烈':''}`);
  if(typeof emotion.sourceId==='string'&&/^[a-f0-9]{64}$/i.test(emotion.sourceId))parts.push('情绪有对应的同主体原始消息来源');
 }
 if(link.linkType==='emotional_contrast'||link.axes?.emotionMode==='contrast')parts.push('仅为情绪转折关联，不构成因果证明');
 return parts.join('；')+'。';
}

/**
 * `items` is the API's unselected union. Links identify added candidates.
 * The added-candidate budget consumes the fixed global item/character budgets;
 * enabling association never changes those budgets.
 */
export function composeMemoryContext({items=[],links=[],query='',plan={},maxItems=5,associationLimit=2,maxChars=1800,classification,preserveBaseFacts=false}={}){
 const limit=Math.max(0,Math.min(12,Math.floor(Number(maxItems)||0)));
 const extraLimit=Math.max(0,Math.min(2,Math.floor(Number(associationLimit)||0)));
 const chars=Math.max(0,Math.min(12000,Math.floor(Number(maxChars)||0)));
 const rows=[],byId=new Map();
 for(const item of Array.isArray(items)?items:[]){
  if(!item||item.kind==='reflection'||typeof item.content!=='string'||!item.content.trim())continue;
  const id=typeof item.id==='string'&&item.id?item.id:`@context-${rows.length}`;
  if(byId.has(id))continue;
  const value={...item,id};byId.set(id,value);rows.push(value);
 }
 if(preserveBaseFacts===true){
  const primary=rows.filter(item=>item.retrievalSource!=='association');
  const primaryIds=new Set(primary.map(item=>item.id));
  const baseline=composeMemoryContext({items:primary,links:[],query,plan,maxItems:limit,associationLimit:0,maxChars:chars,classification});
  const required=new Set(baseline.renderedIds);
  let selected=baseline;const acceptedItems=[],acceptedLinks=[];
  const attempts=(Array.isArray(links)?links:[]).filter(link=>required.has(link?.seedId)&&!primaryIds.has(link?.memoryId)&&byId.get(link?.memoryId)?.retrievalSource==='association').slice(0,extraLimit);
  for(const link of attempts){
   const extra=byId.get(link.memoryId);if(acceptedItems.some(x=>x.id===extra.id))continue;
   const trial=composeMemoryContext({items:[...primary,...acceptedItems,extra],links:[...acceptedLinks,link],query,plan,maxItems:limit,associationLimit:extraLimit,maxChars:chars,classification});
   const shown=new Set(trial.renderedIds);
   if([...required].every(id=>shown.has(id))&&trial.associationIds.includes(extra.id)){
    acceptedItems.push(extra);acceptedLinks.push(link);selected=trial;
   }
  }
  return selected;
 }
 const valid=[];const targetIds=new Set();
 for(const link of Array.isArray(links)?links:[]){
  const seed=byId.get(link?.seedId),target=byId.get(link?.memoryId);
  if(!seed||!target||seed.id===target.id||!seed.subjectId||seed.subjectId!==target.subjectId||!clean(link.anchor))continue;
  if(targetIds.has(target.id))continue;
  targetIds.add(target.id);valid.push(link);
 }
 // Associations are one hop. A returned target cannot become another seed.
 const base=rows.filter(item=>!targetIds.has(item.id));
 const baseIds=new Set(base.map(item=>item.id));
 const acceptedLinks=valid.filter(link=>baseIds.has(link.seedId)).slice(0,extraLimit);
 const linkedBySeed=new Map();
 for(const link of acceptedLinks){if(!linkedBySeed.has(link.seedId))linkedBySeed.set(link.seedId,[]);linkedBySeed.get(link.seedId).push(link);}
 const ordered=[];const selected=new Set();
 const take=item=>{if(item&&!selected.has(item.id)&&ordered.length<limit){ordered.push(item);selected.add(item.id);return true;}return false;};
 for(const seed of base){
  if(ordered.length>=limit)break;
  take(seed);
  for(const link of linkedBySeed.get(seed.id)??[])take(byId.get(link.memoryId));
 }
 const usedLinks=acceptedLinks.filter(link=>selected.has(link.seedId)&&selected.has(link.memoryId));
 const positions=new Map(ordered.map((item,i)=>[item.id,i+1]));
 const annotations=new Map(usedLinks.map(link=>[link.memoryId,relationNote(link,byId.get(link.seedId),byId.get(link.memoryId),positions.get(link.seedId))]));
 const type=classification??classifyResponsePresentation({query,hasFacts:ordered.length>0,abstain:false});
 const rendered=renderPresentationContextDetails({items:ordered,classification:type,maxChars:chars,annotations,numberItems:true});
 const renderedSet=new Set(rendered.renderedIds);
 const finalLinks=usedLinks.filter(link=>renderedSet.has(link.seedId)&&renderedSet.has(link.memoryId));
 const extraIds=new Set(finalLinks.map(link=>link.memoryId));
 return {text:rendered.text,renderedIds:rendered.renderedIds,
  baseIds:rendered.renderedIds.filter(id=>!extraIds.has(id)),associationIds:rendered.renderedIds.filter(id=>extraIds.has(id)),
  selectedItems:ordered.filter(item=>renderedSet.has(item.id)),links:finalLinks};
}

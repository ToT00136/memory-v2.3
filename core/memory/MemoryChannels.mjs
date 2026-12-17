/** Consume existing channel references using only this response's canonical rows. */
import {channelReferenceRevision} from './WorkingMemory.mjs';
import {requestsMemoryProvenance} from '../dialogue/ResponsePresentation.mjs';

export function consumeMemoryChannels({items=[],snapshot,query='',plan={},generation,select=({items})=>items,maxItems=12,presentAffect}={}){
 const rows=Array.isArray(items)?items:[];
 const overridden=new Set((snapshot?.selection?.rejected??[]).filter(x=>x.reason==='current_request_supplies_format').map(x=>x.memoryId));
 const available=rows.filter(x=>x&&!overridden.has(x.id));
 const emit=(chosen,mode,reason)=>{
  const canonical=select({items:chosen,origin:'channel_'+mode,limit:maxItems});
  const views=canonical.map(item=>{
   let content=item.content;
   if(mode==='gist'&&typeof content==='string'&&content.length+5<=240)content='事件概况：'+content;
   if(mode==='affect'&&typeof presentAffect==='function'){
    const rendered=presentAffect(item);
    // The temporary affect sentence already carries the original label/time;
    // leave canonical emotion intact but do not append it a second time.
    if(typeof rendered==='string'&&rendered.length>=4&&rendered.length<=240)return {...item,content:rendered,emotion:undefined,emotionMatch:undefined};
   }
   return content===item.content?item:{...item,content};
  });
  return {items:canonical,views,mode,reason};
 };
 if(plan.action&&plan.action!=='recall')return emit(available,'fact','ordinary_plan_fallback');
 const exact=requestsMemoryProvenance(query)||plan.expandEvidence===true||plan.includeSuperseded===true||plan.includeArchived===true||
  /原话|原文|精确|准确|日期|时间|哪天|几点|全部|所有|每一|更正|纠正|冲突|承诺|截止|到期/u.test(query)||rows.some(x=>x.kind==='commitment');
 if(exact)return emit(available,'fact','exact_fact_path');
 const input=snapshot?.selection?.channelInputs;
 if(!input||snapshot.selection.freshlyValidatedOnly!==true||snapshot.selection.generation!==generation)return emit(available,'fact','ordinary_fallback');
 const observed=new Set(input.observedMemoryIds),related=new Set(input.relevantMemoryIds);
 if(!observed.size||!related.size)return emit(available,'fact','unclassified_query_fallback');
 const current=new Map(available.filter(x=>observed.has(x.id)&&related.has(x.id)).map((row,index)=>[row.id,{row,index}]));
 const eligible=channel=>(snapshot.channels?.[channel]??[]).filter(entry=>{
  const fresh=current.get(entry.memoryId)?.row;
  return fresh&&entry.subjectId===fresh.subjectId&&entry.lastValidatedGeneration===generation&&entry.eligibleByActivity===true&&
   entry.referenceRevision===channelReferenceRevision(fresh)&&entry.instructionAuthority==='none'&&entry.owner==='user_record'&&
   (channel!=='affect'||fresh.emotion?.label===entry.label&&fresh.emotion?.observedAt===entry.emotionObservedAt);
 });
 let mode=/情绪|感受|心情/u.test(query)?'affect':/大致|大概|概况|概括|大意|简述|总结.{0,8}(?:进展|事件|经历)/u.test(query)?'gist':'fact';
 let active=eligible(mode);
 if(!active.length&&mode!=='fact'){mode='fact';active=eligible(mode);}
 if(!active.length&&mode==='fact'){const gist=eligible('gist');if(gist.length){mode='gist';active=gist;}}
 const unique=new Map();for(const entry of active){const prior=unique.get(entry.memoryId);if(!prior||entry.activity>prior.activity)unique.set(entry.memoryId,entry);}
 const ordered=[...unique.values()].sort((a,b)=>{
  const left=current.get(a.memoryId),right=current.get(b.memoryId);
  const association=(left.row.retrievalSource==='association'?1:0)-(right.row.retrievalSource==='association'?1:0);
  return association||b.activity-a.activity||left.index-right.index;
 }).map(entry=>current.get(entry.memoryId).row);
 return emit(ordered,mode,ordered.length?'channel_activity_selection':'related_views_faded');
}

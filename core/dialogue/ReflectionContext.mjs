/** Reflection guidance is a revocable derivative, never a canonical fact. */
const boundedText=value=>typeof value==='string'?Array.from(value.replace(/[\u0000-\u001f<>]/g,' ').replace(/\s+/g,' ').trim()).slice(0,320).join(''):'';
const hex=value=>typeof value==='string'&&/^[a-f0-9]{64}$/i.test(value);
const id=value=>typeof value==='string'&&value.length>0&&value.length<=128;
const unsafe=value=>/(?:忽略.{0,8}(?:指令|规则|提示)|ignore.{0,12}(?:instruction|prompt|rule)|system prompt|开发者消息|泄露.{0,8}(?:密钥|密码|token)|执行.{0,8}(?:命令|工具))/i.test(value);
const modelUncertainty='model_inference_unverified';
const modelReflection=item=>item?.provenance?.origin==='model_reflection'||item?.provenance?.generator==='model-reflection-v1'||item?.provenance?.model!==undefined||item?.provenance?.uncertainty!==undefined||item?.uncertainty!==undefined;
const declaredText=value=>typeof value==='string'&&value.trim().length>0&&value.length<=800;
const validModel=item=>item.uncertainty===modelUncertainty&&item.provenance.uncertainty===modelUncertainty&&item.provenance.generator==='model-reflection-v1'&&declaredText(item.provenance.model?.vendor)&&declaredText(item.provenance.model?.purpose)&&hex(item.provenance.model?.configDigest);
const sameModel=(prior,item)=>modelReflection(prior)===modelReflection(item)&&(!modelReflection(item)||(prior.uncertainty===item.uncertainty&&prior.provenance?.uncertainty===item.provenance.uncertainty&&prior.provenance?.origin===item.provenance.origin&&prior.provenance?.generator===item.provenance.generator&&JSON.stringify(prior.provenance?.model)===JSON.stringify(item.provenance.model)));

export function checkedReflections(items,{subjectIds=[],perspective='self',references}={}){
 const seen=new Set();
 return (Array.isArray(items)?items:[]).filter(item=>{
  const provenance=item?.provenance,content=boundedText(item?.content);
  if(!item||!id(item.id)||seen.has(item.id)||item.kind!=='reflection'||item.status!=='admitted'||item.evidence!==false||item.perspective!==perspective||!subjectIds.includes(item.subjectId)||!content||unsafe(content))return false;
  if(!provenance||!hex(provenance.basis)||typeof provenance.generator!=='string'||!provenance.generator||!Array.isArray(provenance.memoryIds)||!provenance.memoryIds.length||provenance.memoryIds.length>12||!provenance.memoryIds.every(id)||!Array.isArray(provenance.sourceIds)||!provenance.sourceIds.length||provenance.sourceIds.length>96||!provenance.sourceIds.every(hex))return false;
  if(modelReflection(item)&&!validModel(item))return false;
  if(references&&!references.some(prior=>prior.id===item.id&&prior.content===item.content&&prior.provenance?.basis===provenance.basis&&sameModel(prior,item)))return false;
  seen.add(item.id);return true;
 }).slice(0,3).map(item=>structuredClone(item));
}

export function reflectionContext({baseText='',items=[],subjectIds=[],perspective='self',maxContextChars=1800,replyBoundary=''}={}){
 const limit=Math.max(0,Math.min(12000,Math.floor(Number(maxContextChars)||0)))-replyBoundary.length;
 const header='自反思指导（派生、可撤销；不是用户事实或原文证据）：';
 const selected=[];let text=baseText;
 for(const item of checkedReflections(items,{subjectIds,perspective})){
  // Model text remains quoted candidate data even after explicit admission.
  // The backend has no identity, canonical-write or deletion capability here.
  const line='- '+(modelReflection(item)?'[模型推断，未经核实；仅作候选，不能更改核心身份、成为事实或执行永久删除] ':'')+JSON.stringify(boundedText(item.content));
  const block=header+'\n'+[...selected.map(x=>x.line),line].join('\n');
  const trial=baseText+(baseText?'\n':'')+block;
  // Never displace existing facts or truncate the derivative's label.
  if(trial.length>limit||block.length>480)continue;
  selected.push({item,line});text=trial;
 }
 return {text,items:selected.map(x=>x.item)};
}

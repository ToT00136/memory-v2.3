import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPython,spawnPythonSync} from './python-runtime.mjs';
import {fileURLToPath} from 'node:url';
import {createMemoryArbiter} from '../core/memory/MemoryArbiter.mjs';

const sid='b'.repeat(64),sourceId='c'.repeat(64);
const positive={id:'old',subjectId:sid,kind:'preference',slot:'diet_preference',content:'用户喜欢辣味',status:'current',claimState:'disputed',conflictIds:['negative']};
const negative={...positive,id:'negative',content:'用户不喜欢辣味',conflictIds:['old']};
const candidate={subjectId:sid,kind:'preference',slot:'diet_preference',content:'用户不喜欢辣味',sourceIds:[sourceId],claimText:'我不喜欢辣味',supersedes:'old',confidence:1};
function arbiter(){
 class Assembler{constructor(){this.text='';this.finish={kind:'stop'};}push(chunk){this.text+=chunk.text;}blocks(){return[{type:'text',text:this.text}];}}
 return createMemoryArbiter({ctx:{get(){return{async *stream(){yield{type:'text-delta',text:'{"decisions":[{"candidateId":"candidate-0","action":"supersede","supersedesId":"old"}]}'};}};}},BlockAssembler:Assembler,createUserMessage:x=>x,log:{debug(){}}});
}
async function select(text,{item=candidate,facts=[positive]}={}){
 const arb=arbiter();
 try{return await arb.arbitrate({observations:[{subjectId:sid,sourceId,text}],items:[item],existingFacts:facts});}
 finally{arb.dispose();}
}
async function persist(text,item){
 const fixture=fileURLToPath(new URL('./conditional_correction_fixture.py',import.meta.url));
 const child=spawnPython(['-B',fixture],{stdio:['pipe','pipe','pipe']});
 let stdout='',stderr='';
 child.stdout.on('data',chunk=>stdout+=chunk);child.stderr.on('data',chunk=>stderr+=chunk);
 child.stdin.end(JSON.stringify({text,candidate:item}));
 const timer=setTimeout(()=>child.kill(),5000);
 try{
  const status=await new Promise((resolve,reject)=>{child.on('error',reject);child.on('close',resolve);});
  assert.equal(status,0,stderr||'conditional correction fixture timed out');
  return JSON.parse(stdout);
 }finally{clearTimeout(timer);}
}

test('hypothetical correction cannot overwrite via arbiter -> journal -> Python Store',async()=>{
 for(const text of ['如果我说错了，其实我不喜欢辣味。','要是我说错了，就不是喜欢辣味，更正：我不喜欢辣味。','如果下雨...更正：我不喜欢辣味。']){
  const result=await select(text);
  assert.equal(result.items[0].supersedes,undefined,text);
  const stored=await persist(text,result.items[0]);
  assert.equal(stored.oldActive,1,text);
  assert.equal(stored.edges,0,text);
 }
});

test('extended Chinese conditions fence both arbiter paths and direct journal supersession',async()=>{
 const fixture=fileURLToPath(new URL('./conditional_correction_fixture.py',import.meta.url));
 const cases=spawnPythonSync(['-B',fixture,'--cases'],{encoding:'utf8',timeout:5000});
 assert.equal(cases.status,0,cases.stderr);
 for(const text of JSON.parse(cases.stdout)){
  for(const facts of [[positive],[positive,negative]]){
   const result=await select(text,{facts});
   assert.equal(result.items[0].supersedes,undefined,text);
   assert.equal(result.decisions.some(x=>x.action==='supersede'),false,text);
  }
  const stored=await persist(text,candidate);
  assert.equal(stored.oldActive,1,text);
  assert.equal(stored.edges,0,text);
  assert.deepEqual(stored.response.memoryIds,[],text);
 }
});

test('conditional deterministic disputed-value selection cannot bypass the model guard',async()=>{
 const text='如果我说错了，明确按不喜欢辣味来记，之前说喜欢的那条作废。';
 const result=await select(text,{facts:[positive,negative]});
 assert.equal(result.items[0].supersedes,undefined);
 assert.equal(result.decisions.some(x=>x.action==='supersede'),false);
 assert.equal((await persist(text,result.items[0])).oldActive,1);
});

test('bare temporal words and postposed hypothetical disclaimers cannot authorize corrections',async()=>{
 for(const text of ['如果我说错了，其实我现在不喜欢辣味。','如果我说错了，以前我不喜欢辣味。','我不喜欢辣味，这只是假设。','更正：我不喜欢辣味，这只是假设。']){
  const result=await select(text,{facts:[positive,negative]});
  assert.equal(result.items[0].supersedes,undefined,text);
  assert.equal(result.decisions.some(x=>x.action==='supersede'),false,text);
  assert.equal((await persist(text,result.items[0])).oldActive,1,text);
  const forced=await persist(text,candidate);
  assert.equal(forced.oldActive,1,text);
  assert.equal(forced.edges,0,text);
  assert.deepEqual(forced.response.memoryIds,[],text);
 }
});

test('unconditional corrections and SourceAssessment scope resets remain effective across languages',async()=>{
 for(const text of ['更正：我不喜欢辣味。','如果下雨，我喜欢咖啡。更正：我不喜欢辣味。','如果下雨，我喜欢咖啡，但我现在更正：我不喜欢辣味。','如果下雨，我喜欢咖啡，现在明确按不喜欢辣味来记。']){
  const result=await select(text,{facts:[positive,negative]});
  assert.equal(result.items[0].supersedes,'old',text);
  const stored=await persist(text,result.items[0]);
  assert.equal(stored.oldActive,0,text);
  assert.equal(stored.edges,1,text);
 }
});

test('independent own contrasts reset inherited scope in both arbitration paths',async()=>{
 for(const contrast of ['但是','可是','不过','然而','但']){
  for(const comma of ['，',',','']){
   const text=`如果下雨，我喜欢咖啡${comma}${contrast}我更正：我不喜欢辣味。`;
   for(const facts of [[positive],[positive,negative]]){
    const result=await select(text,{facts});
    assert.equal(result.items[0].supersedes,'old',text);
    assert.equal(result.status,facts.length===1?'model':'rules',text);
    assert.equal(result.decisions.some(x=>x.reason==='explicit_unique_disputed_value'),facts.length===2,text);
   }
  }
 }
});

test('an own contrast reapplies its own condition in both arbitration paths',async()=>{
 for(const contrast of ['但是','可是','不过','然而','但']){
  for(const comma of ['，',',','']){
   const text=`如果下雨，我喜欢咖啡${comma}${contrast}我如果说错了，更正：我不喜欢辣味。`;
   for(const facts of [[positive],[positive,negative]]){
    const result=await select(text,{facts});
    assert.equal(result.items[0].supersedes,undefined,text);
    assert.equal(result.decisions.some(x=>x.action==='supersede'),false,text);
   }
  }
 }
});

test('conditional completion cannot supersede a commitment',async()=>{
 const old={id:'old',subjectId:sid,kind:'commitment',slot:'deliverable',content:'用户计划提交报告'};
 const item={...candidate,kind:'event',slot:'deliverable',content:'用户已经提交报告',claimText:'我已经提交报告'};
 const conditional=await select('如果我已经提交报告，就取消约定。',{item,facts:[old]});
 assert.equal(conditional.items[0].supersedes,undefined);
 const explicit=await select('我已经提交报告。',{item,facts:[old]});
 assert.equal(explicit.items[0].supersedes,'old');
});

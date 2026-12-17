import test from 'node:test';
import assert from 'node:assert/strict';
import {memoryObservations} from '../platform/packages/dsh-social-bridge-plugin/memory-source.mjs';
import {classifyMemoryWrite} from '../platform/packages/dsh-social-bridge-plugin/memory-write-policy.mjs';
import {formatCurrentMemoryTime,formatObservedMemoryTime,resolveMemoryTimeZone} from '../platform/packages/dsh-social-bridge-plugin/memory-time.mjs';

const A='a'.repeat(64),B='b'.repeat(64);
test('v3-style attributed observations remain byte-shape compatible unless source retention is opted in',()=>{
 const rows=[{sender_key:A,sender_id:'101',self_id:'999',sender_name:'同名',message_id:'m1',text:'  我正在学习Rust\n也喜欢短回答  ',timestamp:Date.now()/1000}];
 const legacy=memoryObservations('wechat:group:123',rows);
 assert.equal(legacy.length,1);assert.equal(legacy[0].text,'我正在学习Rust 也喜欢短回答');assert.equal('sourceText' in legacy[0],false);
 const v4=memoryObservations('wechat:group:123',rows,{includeSourceText:true});
 assert.equal(v4[0].text,legacy[0].text);assert.equal(v4[0].sourceText,rows[0].text);
 for(const rejected of [
  {...rows[0],is_self:true,message_id:'m2'},
  {...rows[0],forwardedRecord:true,message_id:'m3'},
  {...rows[0],quoteReply:{text:'我在学Rust'},message_id:'m4'},
  {...rows[0],interaction:'quote',message_id:'m5'},
  {...rows[0],kind:'image',message_id:'m6'},
 ])assert.equal(memoryObservations('wechat:group:123',[rejected],{includeSourceText:true}).length,0);
});
test('write gate skips greeting, acknowledgement, historical questions, code and quoted snippets',()=>{
 const skip=text=>assert.equal(classifyMemoryWrite([{subjectId:A,sourceId:B,text}],{minCharsToExtract:8}).write,false,text);
 const fence=String.fromCharCode(96).repeat(3);
 for(const text of ['你好','嗯嗯','晚安','我之前说过什么？','你还记得我学什么吗？','今天晚上吃什么？',fence+'text\n我喜欢辣\n'+fence,'“我喜欢咖啡”'])skip(text);
});
test('write gate retains explicit fact, remember request, current correction and bounded attribution',()=>{
 for(const text of ['我正在学习Rust','记住：我偏好直接简短的回答','更正，我现在改学Python，不学Rust了','以后聊天别每句都反问我']){
  const out=classifyMemoryWrite([{subjectId:A,sourceId:B,text}],{minCharsToExtract:8});
  assert.equal(out.write,true,text);assert.deepEqual(out.subjectIds,[A]);assert.deepEqual(out.sourceIds,[B]);
 }
 const empty=classifyMemoryWrite([{subjectId:'not-stable',sourceId:B,text:'我在学Rust'}]);
 assert.equal(empty.write,false);assert.equal(empty.reason,'no_attributed_observation');
});
test('time rendering uses configured timezone and never labels observation time as event time',()=>{
 const utc=Date.parse('2026-07-01T23:30:00Z'),now=Date.parse('2026-07-02T00:15:00Z');
 const london=formatCurrentMemoryTime(utc,'Europe/London');
 assert.equal(london.localDate,'2026-07-02');assert.equal(london.localTime,'00:30');
 assert.equal(formatCurrentMemoryTime('2026-07-01T23:30:00Z','Europe/London').localTime,'00:30');
 assert.equal(formatObservedMemoryTime(utc,now,'Europe/London'),'今天');
 assert.equal(formatObservedMemoryTime(Date.parse('2026-07-01T00:00:00Z'),Date.parse('2026-07-03T12:00:00Z'),'UTC'),'2天前');
 assert.equal(resolveMemoryTimeZone('Not/A_Timezone')!=='Not/A_Timezone',true);
 assert.equal(formatObservedMemoryTime(NaN,now,'Europe/London'),'观察时间不明');
});

test('write routing preserves past-tense corrections and each eligible member',()=>{
 const first={subjectId:A,sourceId:B,text:'我以前喜欢很辣的食物，现在改成清淡的口味。'};
 const second={subjectId:B,sourceId:A,text:'平时一周会去游泳三次，周末也经常去。'};
 const result=classifyMemoryWrite([first,second]);
 assert.equal(result.write,true);assert.equal(result.observations.length,2);
 assert.equal(classifyMemoryWrite([{...first,text:'记住我是医生'}]).write,true);
 assert.equal(classifyMemoryWrite([{...first,text:'我以前喜欢什么口味？'}]).write,false);
});

test('V4 JavaScript configuration bounds match the Python API contract',async()=>{
 const {validateMemorySettings}=await import('../platform/packages/dsh-social-bridge-plugin/memory-policy.mjs');
 for(const retrieval of [{candidateLimit:13},{implicitLimit:6},{explicitLimit:9},{evidenceChars:4001},{explicitMinRerankScore:2}])assert.throws(()=>validateMemorySettings({retrieval},{}));
 const settings=validateMemorySettings({retrieval:{enabled:true,explicitMinRerankScore:.005}},{});
 assert.equal(settings.retrieval.candidateLimit,12);assert.equal(settings.retrieval.explicitMinRerankScore,.005);
});

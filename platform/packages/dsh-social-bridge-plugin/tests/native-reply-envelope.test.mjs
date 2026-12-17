import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {nativeReplyEnvelope} from '../native-reply-envelope.mjs';

const msg=(...content)=>({content});
const text=value=>({type:'text',text:value});

test('requires completed native final-message evidence, and ignores incoming strings',()=>{
  assert.equal(nativeReplyEnvelope({message:msg(text('hello')),completed:false}),null);
  assert.equal(nativeReplyEnvelope({message:'hello',completed:true}),null);
  assert.equal(nativeReplyEnvelope({message:msg(text('hello')),completed:true,workMode:'assistant'}),null);
});

test('keeps visible typed text and excludes reasoning blocks',()=>{
  assert.deepEqual(nativeReplyEnvelope({message:msg({type:'reasoning',text:'hidden'},text('Hello.\n\nNext paragraph.')),completed:true}),{
    text:'RESPOND: Hello.\n\nNext paragraph.',replyEnvelope:{version:'native-reply-envelope-v1',source:'native-final-message',added:true}
  });
});

test('does not promote tool calls, nontext finals, or empty visible text',()=>{
  assert.equal(nativeReplyEnvelope({message:{toolCalls:[{}],content:[text('maybe')]},completed:true}),null);
  assert.equal(nativeReplyEnvelope({message:msg({type:'tool-call'},text('maybe')),completed:true}),null);
  assert.equal(nativeReplyEnvelope({message:msg({type:'image'}),completed:true}),null);
  assert.equal(nativeReplyEnvelope({message:msg({type:'reasoning',text:'only hidden'}),completed:true}),null);
});

test('preserves body bytes including multiline code and already-valid protocol',()=>{
  const body='Here is code:\n```js\nconst x = 1;\n```\n\nDone.  ';
  assert.equal(nativeReplyEnvelope({message:msg(text(body)),completed:true}).text,'RESPOND: '+body);
  for(const value of ['RESPOND: 原文\n第二段','回复：原文','SILENT','OBSERVE','DEFER','[STICKER:7]'])
    assert.deepEqual(nativeReplyEnvelope({message:msg(text(value)),completed:true}),{text:value,replyEnvelope:{version:'native-reply-envelope-v1',source:'native-final-message',added:false}});
});

test('malformed reserved headers and hidden/control markers are not promoted',()=>{
  for(const value of ['RESPOND 你好','RESPOND:','回复：','SILENT please','SILENT:stuff','OBSERVE: detail','DEFER: wait','OBSERVE detail','DEFER until later','STICKER_LABELS: x','正文 <think>hidden</think>','<tool_call>x</tool_call>','<function_call>x</function_call>','Thinking: hidden','analysis: hidden','[tool_call]x','[function_call]x','正文 [STICKER:7]'])
    assert.equal(nativeReplyEnvelope({message:msg(text(value)),completed:true}),null,value);
});

test('native event and cache-recovery paths are wired to completed final-message evidence',()=>{
  const source=fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..','native-context.mjs'),'utf8');
  assert.match(source,/nativeReplyEnvelope\(\{message:turn\?\.finalMessage,completed:!!turn&&turn\.finalMessageSeq>turn\.lastToolSeq/);
  assert.match(source,/reason==='completed'\?\{text:envelope\?\.text/);
  assert.match(source,/replyFormat:'final-message-v1',output/);
  assert.match(source,/recoveryMode==='assistant'[\s\S]{0,180}assistantReplyText\(final\?\.data\.message\)/);
  assert.match(source,/completed:!!final&&final\.seq>\(lastTool\?\.seq\?\?-1\)/);
});

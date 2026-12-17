import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {SOCIAL_TURN_OUTPUT_HINT, withSocialProtocol, cleanChatPrompt} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('protocol helper appends a concise host hint after text/images without altering payload', () => {
  const text = {type:'text', text:'literal RESPOND: keep this exactly'};
  const image = {type:'image', data:'opaque'};
  const original = {content:[text,image], source:{kind:'wechat-social-bridge'}};
  const first = withSocialProtocol(original);
  assert.notEqual(first, original);
  assert.deepEqual(first.content.slice(0,2), [text,image]);
  assert.deepEqual(first.content[2], {type:'text',text:SOCIAL_TURN_OUTPUT_HINT});
  assert.equal(original.content.length, 2);
  assert.equal(withSocialProtocol(first), first);
  assert.equal(first.content.filter(block=>block.text===SOCIAL_TURN_OUTPUT_HINT).length, 1);
  const userSupplied = {content:[{type:'text',text:SOCIAL_TURN_OUTPUT_HINT},{type:'image',data:'later'}]};
  const augmented = withSocialProtocol(userSupplied);
  assert.equal(augmented.content.length, 3);
  assert.equal(augmented.content.at(-1).text, SOCIAL_TURN_OUTPUT_HINT);
  assert.equal(augmented.content[1].type, 'image');
  assert.equal(withSocialProtocol(userSupplied,{workMode:'assistant'}),userSupplied);
});

test('native ordinary followup and scheduled decisions both use the same protocol helper', () => {
  const native = fs.readFileSync(path.join(root,'platform/packages/dsh-social-bridge-plugin/native-context.mjs'),'utf8');
  assert.match(native, /agent\.followup\(withSocialProtocol\(createUserMessage\(\{content:\[\{type:'text',text:message\},\.\.\.images\]/);
  assert.match(native, /workMode:profiles\[key\]\?\.workMode\?\?'social'/);
  assert.match(native, /messages:decision\.messages\.map\(message=>\(\{\.\.\.message,content:\[\.\.\.message\.content,\{type:'text',text:SOCIAL_FINAL_OUTPUT_HINT\}\]\}\)\)/);
  assert.match(native, /SOCIAL_PROTOCOL_NOTICE:SOCIAL_FINAL_OUTPUT_HINT/);
});

test('cleaning host prompt context does not strip the separately appended current protocol block', () => {
  const source = 'ordinary social payload';
  const wrapped = withSocialProtocol({content:[{type:'text',text:source}]});
  assert.equal(cleanChatPrompt(wrapped.content[0].text), source);
  assert.equal(wrapped.content[1].text, SOCIAL_TURN_OUTPUT_HINT);
});

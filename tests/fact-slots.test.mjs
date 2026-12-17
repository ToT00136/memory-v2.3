import test from 'node:test';
import assert from 'node:assert/strict';
import {normalizeFactSlots} from '../core/memory/FactExtraction.mjs';

test('food and taste aliases share the stable diet category without merging values',()=>{
  const items=[
    {kind:'preference',slot:'spicy_food_preference',content:'不喜欢辣味',subjectId:'member-a'},
    {kind:'preference',slot:'taste_preference',content:'喜欢辣味',subjectId:'member-a'},
    {kind:'fact',slot:'food_preference',content:'不吃香菜',subjectId:'member-b'},
  ];
  const normalized=normalizeFactSlots(items);
  assert.deepEqual(normalized.map(x=>x.slot),['diet_preference','diet_preference','diet_preference']);
  assert.deepEqual(normalized.map(x=>x.content),items.map(x=>x.content));
  assert.deepEqual(normalized.map(x=>x.subjectId),items.map(x=>x.subjectId));
  assert.notEqual(normalized[0],items[0]);
});

test('learning aliases use study_language while unrelated preferred language stays distinct',()=>{
  const items=[
    {kind:'fact',slot:'learning_language',content:'正在学日语'},
    {kind:'preference',slot:'programming_language_learning',content:'正在学Rust'},
    {kind:'preference',slot:'preferred_language',content:'更喜欢中文界面'},
  ];
  const normalized=normalizeFactSlots(items);
  assert.deepEqual(normalized.map(x=>x.slot),['study_language','study_language','preferred_language']);
  assert.deepEqual(normalized.map(x=>x.content),items.map(x=>x.content));
});

test('event, commitment, relation, unknown and custom slots remain unchanged',()=>{
  const items=[
    {kind:'event',slot:'spicy_food_preference',content:'参加辣味挑战'},
    {kind:'commitment',slot:'learning_language',content:'下周开始学日语'},
    {kind:'relation',slot:'food_preference',content:'甲介绍乙吃饭'},
    {kind:'preference',slot:'vehicle_preference',content:'喜欢骑车'},
    {kind:'preference',slot:undefined,content:'未分类偏好'},
    null,
  ];
  const normalized=normalizeFactSlots(items);
  assert.deepEqual(normalized,items);
  items.forEach((item,index)=>assert.equal(normalized[index],item));
});

test('canonical aliases are idempotent and metadata is preserved',()=>{
  const item={kind:'preference',slot:'diet_preference',content:'爱吃辣',topicKey:'food',sourceIds:['source-1'],observedAt:123};
  const once=normalizeFactSlots([item]);
  const twice=normalizeFactSlots(once);
  assert.equal(once[0],item);
  assert.equal(twice[0],item);
  assert.deepEqual(once[0],item);
  assert.equal(normalizeFactSlots(null),null);
});

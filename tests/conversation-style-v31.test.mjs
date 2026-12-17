import test from 'node:test';
import assert from 'node:assert/strict';
import {naturalConversationInstructions,NATURAL_CHAT_POLICY} from '../platform/packages/dsh-social-bridge-plugin/conversation-style.mjs';
import {createConversationDirector} from '../platform/packages/dsh-social-bridge-plugin/conversation-director.mjs';
test('v4 fresh conversations steer ordinary speech without inventing user preferences or suppressing requested role play',()=>{
 const d=createConversationDirector({accountScope:'a'.repeat(64)});
 const base={chatKey:'wechat:private:99000001',observations:[{subjectId:'b'.repeat(64),sourceId:'c'.repeat(64),text:'你好',at:1}]};
 const ordinary=d.beginTurn({...base,batchId:'ordinary'});
 assert.match(ordinary.text,/先接对方的具体内容/);assert.doesNotMatch(ordinary.text,/用户明确希望减少/);
 const requested=d.beginTurn({...base,batchId:'role',observations:[{...base.observations[0],text:'这次请用本鲸自称说一句晚安'}]});
 assert.doesNotMatch(requested.text,/不主动补本鲸/);d.dispose();
});
test('v3.1 expression policy lowers role tic frequency without removing relevant role play',()=>{
 const s=naturalConversationInstructions();assert.equal(NATURAL_CHAT_POLICY,'natural-contextual-conversation-v3.1');
 assert.match(s,/默认省略自称/);assert.match(s,/需要第一人称时自然用“我”/);
 assert.match(s,/当前话题确实涉及角色外形/);assert.match(s,/可以贴题用一下/);
 assert.match(s,/频次描述作为风格素材/);assert.match(s,/不为分两段补一段/);
});
test('tasks keep useful code and honest execution claims rather than role-flavored payloads',()=>{
 const s=naturalConversationInstructions({workMode:'assistant'});
 assert.match(s,/代码、配置、命令、测试、注释和docstring保持实用与准确/);
 assert.match(s,/不塞自称、角色台词/);assert.match(s,/尚未执行/);assert.match(s,/助手任务模式/);
 assert.match(s,/不改变聊天白名单/);assert.match(s,/RESPOND:\/SILENT协议/);
});

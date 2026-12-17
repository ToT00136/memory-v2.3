import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
import {performance} from 'node:perf_hooks';
import {createConversationDirector} from '../platform/packages/dsh-social-bridge-plugin/conversation-director.mjs';
const BASE=path.resolve(import.meta.dirname,'..');
const director=createConversationDirector({accountScope:'a'.repeat(64),maxChats:32,maxMembers:8});
const texts=['今天有点累，刚到家','好，继续把剩下的代码写完','哈哈笑死，这 bug 成精了','今天遇到件挺有意思的事','晚安，先这样','以后闲聊短一点，别总问我问题'];
const samples=[];let maxPromptChars=0;
for(let i=0;i<2200;i++){
 const args={chatKey:'wechat:group:'+String(101+i%40),batchId:'benchmark-batch-'+i,observations:[{subjectId:(i%9).toString(16).repeat(64),sourceId:'c'.repeat(64),subject:'synthetic',text:texts[i%texts.length],at:Date.now()}]};
 const start=performance.now();
 const result=director.beginTurn(args);
 director.finishTurn({chatKey:args.chatKey,batchId:args.batchId,token:result.token,output:i%3?'RESPOND: 好，先歇会儿。':'RESPOND: 具体是哪一段？',success:true});
 const elapsed=performance.now()-start;
 if(i>=200)samples.push(elapsed);
 maxPromptChars=Math.max(maxPromptChars,result.text.length);
 assert.ok(result.text.length<=1200);
}
samples.sort((a,b)=>a-b);
const diagnostics=director.diagnostics();assert.ok(diagnostics.chats<=32);assert.ok(diagnostics.members<=32*8);assert.ok(diagnostics.pendingOrRecentBatches<=32*4);
const result={component:'conversation-director beginTurn+finishTurn',samples:samples.length,warmup:200,p50Ms:samples[Math.ceil(samples.length*.5)-1],p95Ms:samples[Math.ceil(samples.length*.95)-1],maxMs:samples.at(-1),maxPromptChars,diagnostics,extraModelCalls:0,networkCalls:0,artificialDelayMs:0,liveChatQualityMeasured:false};
director.dispose();
await fs.writeFile(path.join(BASE,'artifacts/conversation-director-performance.json'),JSON.stringify(result,null,2));
console.log(JSON.stringify(result,null,2));

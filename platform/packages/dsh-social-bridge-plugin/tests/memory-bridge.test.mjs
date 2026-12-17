import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {createMemoryBridge} from '../memory-bridge.mjs';
import {validateMemorySettings} from '../memory-policy.mjs';

const hex='a'.repeat(64), subject='b'.repeat(64), chat='wechat:group:123';
class Assembler {constructor(){this.text='';this.finish={kind:'stop'};} push(c){if(c.type==='text-delta')this.text+=c.text;} blocks(){return [{type:'text',text:this.text}];}}
test('extract runs asynchronously through arbiter policy and writes only accepted source facts',async()=>{
 const root=await fs.mkdtemp(path.join(os.tmpdir(),'mem-bridge-'));await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state','memory-token.txt'),'local-token');
 const sent=[];let extractionPrompt='';const llm={async *stream(opts){assert.deepEqual(opts.tools,[]);extractionPrompt=opts.messages[0].content[0].text;yield {type:'text-delta',text:JSON.stringify({items:[{subjectId:subject,subject:'群友',kind:'fact',slot:'study',content:'同时学习 Rust 和 Go',importance:.7,confidence:.9,sourceIds:[hex]}]})};}};
 const ctx={get:k=>k==='llm'?llm:undefined};
 const fetchImpl=async(url,options)=>{sent.push({url:String(url),body:JSON.parse(options.body)});return new Response(JSON.stringify({ok:true,stale:false}),{status:200,headers:{'content-type':'application/json'}});};
 const settings={memory:{enabled:true,arbiter:{enabled:true},chats:{[chat]:true}},wechat:{whitelist:{groups:['123']}}};
 const bridge=createMemoryBridge({root,accountScope:hex,ctx,provider:'test',model:'test',createUserMessage:x=>x,BlockAssembler:Assembler,settings,isAllowed:()=>true,fetchImpl,log:{debug(){}}});
 const recall={generation:1,subjectIds:[subject],items:[{id:'commitment-1',subjectId:subject,subject:'群友',kind:'commitment',slot:'return_book',content:'约定归还图书'}]};
 assert.equal(bridge.scheduleExtract(chat,[{subjectId:subject,subject:'群友',sourceId:hex,text:'我同时学习 Rust 和 Go',at:Date.now()}],'ignored assistant output','batch-1',recall),true);
 await bridge.drain();assert.equal(sent.length,1);assert.equal(new URL(sent[0].url).pathname,'/remember');
 assert.equal(sent[0].body.items.length,1);assert.equal(sent[0].body.items[0].content,'同时学习 Rust 和 Go');
 assert.match(extractionPrompt,/"kind":"commitment"/);assert.match(extractionPrompt,/"slot":"return_book"/);
 bridge.dispose();await fs.rm(root,{recursive:true,force:true});
});
test('memory policy accepts optional organization, reranker and arbiter configuration',()=>{
 const cfg=validateMemorySettings({enabled:false,organization:{intervalSeconds:300},reranker:{enabled:false,minScore:.25},arbiter:{timeoutMs:6000}},{});
 assert.equal(cfg.organization.maxItems,300);assert.equal(cfg.reranker.maxCandidates,8);assert.equal(cfg.arbiter.timeoutMs,6000);
 assert.throws(()=>validateMemorySettings({arbiter:{timeoutMs:1}},{}));
 assert.equal(cfg.reranker.minScore,.25);
 assert.throws(()=>validateMemorySettings({organization:{maxItems:501}},{}));
 assert.throws(()=>validateMemorySettings({reranker:{maxCandidates:13}},{}));
 assert.throws(()=>validateMemorySettings({reranker:{budgetMs:201}},{}));
 assert.throws(()=>validateMemorySettings({reranker:{maxLength:513}},{}));
});

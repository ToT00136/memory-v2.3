import fs from 'node:fs/promises';
import {createMemoryBridge} from '../../core/memory/MemoryRecall.mjs';
import {validateMemorySettings} from '../../core/memory/MemoryPolicy.mjs';

// This process calls the real HTTP service. No response is mocked.
const input=JSON.parse(await fs.readFile(process.argv[2],'utf8'));
validateMemorySettings(input.config.memory,input.config);
if(input.validateOnly){console.log(JSON.stringify({valid:true}));process.exit(0);}
const results=[];
for(const c of input.cases){
 let api=null,status=null;
 const bridge=createMemoryBridge({root:input.root,accountScope:input.account,
  config:input.config,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{
   const body=JSON.parse(init.body);
   if(String(url).endsWith('/recall'))Object.assign(body,c.request??{});
   const response=await fetch(url,{...init,body:JSON.stringify(body)});
   if(String(url).endsWith('/recall')){api=await response.clone().json();status=response.status;}
   return response;
  }});
 const start=performance.now();
 try{
  const state=await bridge.recallTurn(c.chat,[{subjectId:input.subject,subject:'实验成员',sourceId:'e'.repeat(64),text:c.query,sourceText:c.query,at:input.now}],c.id);
  results.push({id:c.id,status,response:api,text:state.text,replyBoundary:state.replyBoundary,
   injectedIds:state.diagnostics?.injectedIds??[],contextChars:state.diagnostics?.contextChars??null,
   primaryCounts:state.diagnostics?.primaryCounts??{},sources:state.diagnostics?.sources??[],elapsedMs:performance.now()-start});
 }catch(error){results.push({id:c.id,status,response:api,error:String(error),contextChars:null,elapsedMs:performance.now()-start});}
 finally{bridge.dispose();}
}
await fs.writeFile(input.output,JSON.stringify(results,null,2));
console.log(JSON.stringify({cases:results.length,output:input.output}));

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import net from 'node:net';
import {spawnPython} from './python-runtime.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const BASE=path.resolve(import.meta.dirname,'..');
const ACCOUNT='a'.repeat(64);
const MEMBER=crypto.createHash('sha256').update('emotion-bridge-member-A').digest('hex');
const CHAT='wechat:private:99110004';
const delay=ms=>new Promise(r=>setTimeout(r,ms));
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');

async function startService(){
 const parent=path.join(BASE,'runtime','test-data');await fs.mkdir(parent,{recursive:true});
 const root=await fs.mkdtemp(path.join(parent,'memory-emotion-bridge-'));
 await fs.mkdir(path.join(root,'config'));await fs.mkdir(path.join(root,'state','weflow'),{recursive:true});
 const holder=net.createServer();await new Promise((resolve,reject)=>{holder.once('error',reject);holder.listen(0,'127.0.0.1',resolve);});
 const port=holder.address().port;await new Promise(resolve=>holder.close(resolve));
 const config={memory:{enabled:true,port,emotion:{enabled:true},wormhole:{enabled:true,limit:2},journal:{enabled:false},
  retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:1,evidenceLimit:2,evidenceChars:800,minRerankScore:.05,explicitMinRerankScore:.005},
  embedding:{backend:'lexical',modelDir:'',vendorDir:''},reranker:{enabled:false},organization:{enabled:false},arbiter:{enabled:false},timeZone:'Europe/London'},
  wechat:{whitelist:{private:[99110004,99110005],groups:[]}}};
 await fs.writeFile(path.join(root,'config','wechatagent.json'),JSON.stringify(config));
 await fs.writeFile(path.join(root,'state','weflow','active-account.json'),JSON.stringify({id:ACCOUNT}));
 const child=spawnPython([path.join(BASE,'services','MemoryService.py'),'--root',root,'--port',String(port)],
  {windowsHide:true,stdio:['ignore','ignore','pipe']});
 let stderr='';child.stderr.on('data',chunk=>stderr+=chunk);
 let token='';
 const rpc=async(route,chat,body={},accountScope=ACCOUNT)=>{
  const response=await fetch('http://127.0.0.1:'+port+route,{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},
   body:JSON.stringify({accountScope,chatKey:chat,...body}),signal:AbortSignal.timeout(5000)});
  const data=await response.json();return {status:response.status,data};
 };
 try{
  let ready=false;
  for(let attempt=0;attempt<60;attempt++){
   try{
    token=(await fs.readFile(path.join(root,'state','memory-token.txt'),'utf8')).trim();
    const response=await fetch('http://127.0.0.1:'+port+'/health',{headers:{Authorization:'Bearer '+token},signal:AbortSignal.timeout(1500)});
    const health=await response.json();if(response.status===200&&health.ok){ready=true;break;}
   }catch{}
   if(child.exitCode!==null)throw Error('MemoryService exited while preparing the isolated test.');
   await delay(100);
  }
  assert.equal(ready,true,'temporary MemoryService must become ready');
 }catch(error){child.kill();if(child.exitCode===null)await new Promise(resolve=>child.once('exit',resolve));await fs.rm(root,{recursive:true,force:true});throw error;}
 return {root,port,config,token,rpc,child,get stderr(){return stderr;},async close(){child.kill();if(child.exitCode===null)await new Promise(resolve=>child.once('exit',resolve));await fs.rm(root,{recursive:true,force:true});}};
}

function observation(text,key){return [{subjectId:MEMBER,subject:'测试成员',sourceId:hash('source:'+key),text,sourceText:text,at:Date.now()}];}

test('literal affect tags persist, drive same-member role transitions, and historical tags do not restore as current',async()=>{
 const api=await startService();let bridge;const rejected=[];
 try{
  const extractImpl=async input=>{
   const source=input.observations.at(-1)?.text??'';
   const entry=source.includes('复审申请没通过')
    ?{content:'星河项目复审申请没通过',topicKey:'星河项目复审申请',slot:'project_stage',claimText:'星河项目复审申请没通过'}
    :{content:'星河项目复审申请后来通过',topicKey:'星河项目复审申请',slot:'project_stage',claimText:'星河项目复审申请后来通过了'};
   return {items:[{subjectId:MEMBER,subject:'测试成员',kind:'event',...entry,importance:.8,confidence:.95,sourceIds:[input.observations.at(-1).sourceId]}]};
  };
  const makeBridge=()=>createMemoryBridge({root:api.root,accountScope:ACCOUNT,config:api.config,
   isAllowed:key=>[CHAT,'wechat:private:99110005'].includes(key),extractImpl,log:{debug(){}},fetchImpl:async(url,init)=>{const response=await fetch(url,init);if(String(url).endsWith('/remember')&&!response.ok){const data=JSON.parse(init.body);rejected.push({error:await response.clone().json(),items:data.items,sourceRecords:data.sourceRecords});}return response;}});
  bridge=makeBridge();
  const setback='星河项目复审申请没通过。我非常失望。',firstObs=observation(setback,'setback');
  const first=await bridge.recallTurn(CHAT,firstObs,hash('batch:setback'));
  assert.equal(first.userAffect?.label,'disappointed');
  assert.equal(first.roleResponse?.stance,'concern');
  assert.match(first.replyBoundary,/关切|关怀|认真对待/);
  assert.doesNotMatch(first.replyBoundary,/我非常失望|sourceId|evidenceText|valence|arousal|dominance/);
  assert.equal(bridge.scheduleExtract(CHAT,firstObs,'RESPOND: 复审申请没通过，很难受。',hash('batch:setback'),first),true);
  assert.equal(await bridge.drain(),true);

  const recovery='星河项目复审申请后来通过了。我非常兴奋。',nextObs=observation(recovery,'recovery');
  const next=await bridge.recallTurn(CHAT,nextObs,hash('batch:recovery'));
  assert.equal(next.roleResponse?.stance,'delight');
  assert.equal(next.emotionTransition?.role?.major,true,'same-member mood polarity transition must be explicit: '+JSON.stringify({transition:next.emotionTransition,user:next.userAffect,role:next.roleResponse}));
  assert.match(next.replyBoundary,/轻快|高兴|喜悦|兴奋/);
  assert.equal(bridge.scheduleExtract(CHAT,nextObs,'RESPOND: 复审通过，太好了。',hash('batch:recovery'),next),true);
  assert.equal(await bridge.drain(),true);

  const liveStats=await api.rpc('/stats',CHAT);assert.equal(liveStats.status,200);
  const working=await api.rpc('/working-set',CHAT,{subjectIds:[MEMBER],selectors:[{subjectId:MEMBER,kind:'event',slot:null}],expectedGeneration:liveStats.data.generation,limit:24});
  assert.equal(working.status,200);
  const failedFact=working.data.items.find(item=>item.content.includes('复审申请没通过'));assert.ok(failedFact,JSON.stringify({working:working.data,stats:liveStats.data,diag:bridge.diagnostics(),rejected}));
  const query=await api.rpc('/recall',CHAT,{query:'星河项目复审申请前后我是什么心情？',contextQuery:'星河项目复审申请',referenceIds:[failedFact.id],referenceGeneration:liveStats.data.generation,subjectIds:[MEMBER],limit:8});
  assert.equal(query.status,200,JSON.stringify(query.data));
  assert.ok(query.data.wormholeLinks?.length,'same named topic should link related facts across sessions');
  assert.ok(query.data.emotionHistory?.length,'an explicit emotion-history question returns source-tagged events');
  const historyIDs=query.data.emotionHistory.map(row=>row.memoryId);
  assert.ok(historyIDs.length>0);
  const historical=await api.rpc('/emotion-history',CHAT,{subjectIds:[MEMBER],memoryIds:historyIDs,
   expectedGeneration:query.data.generation,limit:4});
  assert.equal(historical.status,200);
  const events=historical.data.items.flatMap(row=>row.emotions);
  assert.ok(events.some(event=>event.label==='disappointed'));
  assert.ok(events.some(event=>event.label==='excited'));
  assert.ok(events.every(event=>!('evidenceText' in event)&&!('sourceId' in event)),
   'ordinary emotion history does not expose private excerpts or source IDs');

  const pastChat='wechat:private:99110005',pastID=hash('past-emotion-source');
  const past='月光项目当时没有通过。那时我非常失望。',pastContent='月光项目当时没有通过';
  const stats=await api.rpc('/stats',pastChat);assert.equal(stats.status,200);
  const seeded=await api.rpc('/remember',pastChat,{requestId:hash('past-emotion-fact'),expectedGeneration:stats.data.generation,
   items:[{subjectId:MEMBER,subject:'测试成员',kind:'event',slot:'project_stage',topicKey:'月光项目',content:pastContent,
    claimText:pastContent,importance:.7,confidence:.9,sourceIds:[pastID],
    emotion:{label:'disappointed',valence:-.61,arousal:.48,dominance:.3,intensity:.92,confidence:.95,evidenceText:'我非常失望',sourceId:pastID}}],
   sourceRecords:[{subjectId:MEMBER,sourceId:pastID,text:past,observedAt:Date.now()}]});
  assert.equal(seeded.status,200,JSON.stringify(seeded.data));
  const history=await api.rpc('/emotion-history',pastChat,{subjectIds:[MEMBER],memoryIds:seeded.data.memoryIds,
   expectedGeneration:seeded.data.generation,limit:4});
  assert.equal(history.status,200);
  assert.equal(history.data.items[0].emotions[0].current,false);

  const restartedBridge=makeBridge();bridge.dispose();bridge=restartedBridge;
  const neutral=observation('月光项目以前的经过如何？','historical-question');
  const restarted=await bridge.recallTurn(pastChat,neutral,hash('batch:past-question'));
  assert.equal(restarted.userAffect,null,'a historical tag must not restore present user affect after restart');
  assert.equal(restarted.roleResponse,null,
   'no present stance ⇒ no role projection (null means absent, not false)');
  assert.equal(restarted.emotionTransition,null,
   'a historical tag must not open a role transition after restart');
 }finally{bridge?.dispose();await api.close();}
 assert.equal(api.stderr,'');
});

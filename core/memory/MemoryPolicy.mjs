export const MEMORY_DEFAULTS=Object.freeze({enabled:false,halfLifeDays:14,recallLimit:8,timeoutMs:250,extractTimeoutMs:15000,maxContextChars:1800,minCharsToExtract:8,port:5032,timeZone:'Europe/London',growth:Object.freeze({enabled:false,logicalId:'',maxPromptChars:480,maxPromptBytes:1440}),journal:Object.freeze({enabled:false}),emotion:Object.freeze({enabled:false}),wormhole:Object.freeze({enabled:false,limit:2}),inertia:Object.freeze({enabled:false,maxMultiplier:3}),gestalt:Object.freeze({enabled:false,maxCompletions:4}),retrieval:Object.freeze({enabled:false,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:2,evidenceChars:800,minRerankScore:.05,explicitMinRerankScore:.005}),organization:Object.freeze({enabled:true,intervalSeconds:600,maxItems:300,clusterThreshold:.8,archiveAfterDays:90,archiveMaxImportance:.65}),reranker:Object.freeze({enabled:true,modelDir:'',vendorDir:'',budgetMs:100,maxCandidates:8,maxLength:128,minScore:.01}),arbiter:Object.freeze({enabled:true,timeoutMs:8000})});
const nested=(value,defaults,ranges,strings=[])=>{
 if(value===undefined)return defaults;
 if(!value||typeof value!=='object'||Array.isArray(value)||Object.keys(value).some(k=>!(k in defaults)))throw Error('Invalid memory subsettings');
 for(const [k,[min,max,integer]] of Object.entries(ranges))if(value[k]!==undefined&&(!Number.isFinite(value[k])||value[k]<min||value[k]>max||(integer&&!Number.isInteger(value[k]))))throw Error('Invalid memory setting '+k);
 for(const k of strings)if(value[k]!==undefined&&typeof value[k]!=='string')throw Error('Invalid memory setting '+k);
 if(value.enabled!==undefined&&typeof value.enabled!=='boolean')throw Error('Invalid memory enabled switch');
 return Object.freeze({...defaults,...value});
};
export function validateMemorySettings(memory,config){
 if(memory===undefined)return MEMORY_DEFAULTS;
 const known=['enabled','chats','halfLifeDays','recallLimit','timeoutMs','extractTimeoutMs','maxContextChars','minCharsToExtract','port','embedding','python','organization','reranker','arbiter','retrieval','timeZone','journal','emotion','wormhole','growth','inertia','gestalt'];
 if(!memory||typeof memory!=='object'||Array.isArray(memory)||Object.keys(memory).some(k=>!known.includes(k)))throw Error('Invalid memory settings');
 if(memory.enabled!==undefined&&typeof memory.enabled!=='boolean')throw Error('Invalid memory enabled switch');
 if(memory.chats!==undefined&&(!memory.chats||typeof memory.chats!=='object'||Array.isArray(memory.chats)||Object.entries(memory.chats).some(([k,v])=>!/^wechat:(?:group|private):[0-9]+$/.test(k)||typeof v!=='boolean')))throw Error('Invalid memory chat settings');
 const ranges={halfLifeDays:[1,3650],recallLimit:[1,12],timeoutMs:[50,5000],extractTimeoutMs:[1000,60000],maxContextChars:[100,12000],minCharsToExtract:[1,100],port:[1,65535]};
 for(const [k,[min,max]] of Object.entries(ranges))if(memory[k]!==undefined&&(!Number.isFinite(memory[k])||memory[k]<min||memory[k]>max||(k==='recallLimit'||k==='port')&&!Number.isInteger(memory[k])))throw Error('Invalid memory '+k);
 if(memory.embedding!==undefined){const e=memory.embedding;if(!e||typeof e!=='object'||Array.isArray(e)||Object.keys(e).some(k=>!['backend','modelDir','vendorDir','semanticThreshold'].includes(k))||typeof e.backend!=='string'||typeof e.modelDir!=='string'||typeof e.vendorDir!=='string'||e.semanticThreshold!==undefined&&(!Number.isFinite(e.semanticThreshold)||e.semanticThreshold<0||e.semanticThreshold>1))throw Error('Invalid memory embedding settings');}
 if(memory.python!==undefined&&typeof memory.python!=='string')throw Error('Invalid memory python setting');
 const growth=nested(memory.growth,MEMORY_DEFAULTS.growth,{maxPromptChars:[0,480,true],maxPromptBytes:[0,1440,true]},['logicalId']);
 if(growth.logicalId!==''&&!/^[a-f0-9]{64}$/.test(growth.logicalId))throw Error('Invalid logical identity reference');
 const journal=nested(memory.journal,MEMORY_DEFAULTS.journal,{});
 const emotion=nested(memory.emotion,MEMORY_DEFAULTS.emotion,{}),wormhole=nested(memory.wormhole,MEMORY_DEFAULTS.wormhole,{limit:[1,2,true]});
 const retrieval=nested(memory.retrieval,MEMORY_DEFAULTS.retrieval,{candidateLimit:[1,12,true],contextLimit:[1,12,true],implicitLimit:[1,5,true],explicitLimit:[1,8,true],evidenceLimit:[0,8,true],evidenceChars:[0,4000,true],minRerankScore:[0,1,false],explicitMinRerankScore:[0,1,false]});
 if(retrieval.explicitLimit>retrieval.candidateLimit||retrieval.implicitLimit>retrieval.candidateLimit)throw Error('Memory return limit cannot exceed candidate limit');
 const timeZone=memory.timeZone??MEMORY_DEFAULTS.timeZone;
 if(typeof timeZone!=='string'||timeZone.length>64)throw Error('Invalid memory timeZone');
 try{new Intl.DateTimeFormat('en-GB',{timeZone}).format(new Date(0));}catch{throw Error('Invalid memory timeZone');}
 const port=memory.port??5032,used=new Set(Object.values(config?.ports??{}).filter(Number.isInteger));for(const u of [config?.hook?.baseUrl,config?.hook?.base_url])if(u)try{used.add(Number(new URL(u).port));}catch{}
 if(used.has(port))throw Error('Memory port conflicts with another service');
 const organization=nested(memory.organization,MEMORY_DEFAULTS.organization,{intervalSeconds:[30,86400,true],maxItems:[1,500,true],clusterThreshold:[0,1,false],archiveAfterDays:[1,36500,true],archiveMaxImportance:[0,1,false]});
 const reranker=nested(memory.reranker,MEMORY_DEFAULTS.reranker,{budgetMs:[1,200,true],maxCandidates:[1,12,true],maxLength:[16,512,true],minScore:[0,1,false]},['modelDir','vendorDir']);
 const arbiter=nested(memory.arbiter,MEMORY_DEFAULTS.arbiter,{timeoutMs:[100,60000,true]});
 const inertia=nested(memory.inertia,MEMORY_DEFAULTS.inertia,{maxMultiplier:[0,20,false]});
 const gestalt=nested(memory.gestalt,MEMORY_DEFAULTS.gestalt,{maxCompletions:[1,8,true]});
 return Object.freeze({...MEMORY_DEFAULTS,...memory,timeZone,growth,journal,emotion,wormhole,retrieval,organization,reranker,arbiter,inertia,gestalt});
}
export function memoryEnabled(config,key){
 const m=config?.memory;if(!m||m.enabled!==true||!/^wechat:(?:group|private):[0-9]+$/.test(key??''))return false;
 if(m.chats&&Object.keys(m.chats).length>0&&m.chats[key]!==true)return false;
 const id=key.split(':').at(-1),kind=key.split(':')[1],list=kind==='group'?(config?.wechat?.whitelist?.groups??[]):(config?.wechat?.whitelist?.private??config?.wechat?.whitelist?.users??[]);
 return Array.isArray(list)&&list.some(x=>(typeof x==='string'||typeof x==='number'&&Number.isSafeInteger(x)||typeof x==='bigint')&&String(x)===id);
}

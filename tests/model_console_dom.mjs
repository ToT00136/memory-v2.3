// Synthetic DOM/event test. This is not a browser render or visual inspection.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import * as model from '../services/model_router/ui/model.mjs';

const fixture=JSON.parse(fs.readFileSync(0,'utf8'));
let document;
class Element {
  constructor(tag,attrs={}){this.tagName=tag.toUpperCase();this.attributes=new Map(Object.entries(attrs));this.children=[];this.parentElement=null;this.events=new Map();this.dataset={};this._value=attrs.value;this._text='';this.disabled='disabled' in attrs;this.checked='checked' in attrs;this.hidden='hidden' in attrs;this.open=false;this.readOnly='readonly' in attrs;for(const [k,v] of Object.entries(attrs))if(k.startsWith('data-'))this.dataset[k.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]=v;}
  get id(){return this.attributes.get('id');}set id(v){this.attributes.set('id',v);}
  get className(){return this.attributes.get('class')??'';}set className(v){this.attributes.set('class',v);}
  get classList(){return {add:(...v)=>{this.className=[...new Set([...this.className.split(/\s+/).filter(Boolean),...v])].join(' ');},remove:v=>{this.className=this.className.split(/\s+/).filter(x=>x!==v).join(' ');},contains:v=>this.className.split(/\s+/).includes(v),toggle:(v,force)=>{const has=this.className.split(/\s+/).includes(v);if(force??!has)this.classList.add(v);else this.classList.remove(v);}};}
  get textContent(){return this.tagName==='#TEXT'?this._text:this.children.map(c=>c.textContent).join('');}
  set textContent(v){if(this.tagName==='#TEXT')this._text=String(v);else this.replaceChildren(new Text(String(v)));}
  get value(){if(this._value!==undefined)return this._value;if(this.tagName==='SELECT')return this.children[0]?.value??'';if(this.tagName==='OPTION')return this.attributes.get('value')??this.textContent;return '';}
  set value(v){this._value=String(v);}
  append(...nodes){for(let child of nodes){if(typeof child==='string')child=new Text(child);child.parentElement=this;this.children.push(child);}}
  replaceChildren(...nodes){for(const c of this.children)c.parentElement=null;this.children=[];this.append(...nodes);}
  setAttribute(k,v){this.attributes.set(k,String(v));if(k==='class')this.className=v;}
  getAttribute(k){return this.attributes.get(k)??null;}
  removeAttribute(k){this.attributes.delete(k);}
  addEventListener(type,fn){if(!this.events.has(type))this.events.set(type,[]);this.events.get(type).push(fn);}
  async fire(type,target=this){for(const fn of this.events.get(type)??[])await fn({target,preventDefault(){},key:'',ctrlKey:false,metaKey:false});}
  async click(){assert(!this.disabled,'test attempted disabled button: '+(this.getAttribute('aria-label')??this.textContent));await this.fire('click');}
  focus(){document.activeElement=this;}
  showModal(){this.open=true;}
  close(){this.open=false;void this.fire('close');}
  querySelectorAll(selector){const parts=selector.split(',').map(x=>x.trim());const matches=e=>parts.some(s=>s.startsWith('[')?e.attributes.has(s.slice(1,-1)):s.startsWith('#')?e.id===s.slice(1):e.tagName===s.toUpperCase());const result=[];const visit=e=>{for(const child of e.children){if(matches(child))result.push(child);visit(child);}};visit(this);return result;}
  querySelector(s){return this.querySelectorAll(s)[0]??null;}
}
class Text extends Element{constructor(text){super('#text');this._text=text;}}
function construct(source){if(typeof source==='string')return new Text(source);const element=new Element(source.tag,Object.fromEntries(source.attrs??[]));element.append(...source.children.map(construct));return element;}
document=construct(fixture.html);document.documentElement=document.querySelector('html');document.createElement=tag=>new Element(tag);document.createElementNS=(namespace,tag)=>{const e=new Element(tag);e.namespaceURI=namespace;return e;};document.createTextNode=text=>new Text(text);document.getElementById=id=>document.querySelector('#'+id);
const $=id=>{const e=document.getElementById(id);assert(e,'missing '+id);return e;};
const store=structuredClone(fixture.config);const calls=[];
async function fetcher(path,options={}){
  calls.push({path,options});let value={};
  if(path.endsWith('ui-bootstrap'))value={demo:true,token:'synthetic-admin'};
  else{
    assert.equal(options.headers.Authorization,'Bearer synthetic-admin');
    assert.equal(options.redirect,'error');
    assert(!String(options.body??'').includes('synthetic-admin'));
    const body=options.body?JSON.parse(options.body):null;
    if(path.endsWith('/session'))value={principalId:'synthetic-admin',scopes:store.credentials[0].scopes,aliases:store.credentials[0].aliases,demo:true,persistence:'memory'};
    else if(path.endsWith('/profiles')&&options.method==='GET')value={data:store.profiles};
    else if(path.endsWith('/routes'))value={data:store.routes.map(r=>({...r,affectedScopeCount:1}))};
    else if(path.endsWith('/usage'))value={attempts:0,knownTokens:0,reservedUnknownTokens:0,unknownAttempts:0,unpricedAttempts:0,estimatedCost:[],items:[]};
    else if(path.endsWith('/validate-profile'))value={valid:true,networkUsed:false};
    else if(path.endsWith('/profiles')&&options.method==='POST'){assert(!store.profiles.some(p=>p.id===body.id));store.profiles.push(body);value=body;}
    else if(path.includes('/profiles/')&&options.method==='PUT'){const index=store.profiles.findIndex(p=>p.id===body.id);assert.equal(Number(options.headers['If-Match']),store.profiles[index].revision);store.profiles[index]=body;value=body;}
    else if(path.includes('/profiles/')&&options.method==='DELETE'){store.profiles=store.profiles.filter(p=>p.id!==path.split('/').at(-1));value={deleted:true};}
    else if(path.endsWith('/activate')){const alias=decodeURIComponent(path.split('/').at(-2));const route=store.routes.find(r=>r.alias===alias);assert.equal(Number(options.headers['If-Match']),route.revision);route.revision++;route.candidates=[body.profileId];value=route;}
    else throw Error('unexpected request '+path);
  }
  return {ok:true,status:200,json:async()=>structuredClone(value)};
}
class TestAPI extends model.RouterAPI{constructor(token){super(token,fetcher);}}
const context=vm.createContext({...model,RouterAPI:TestAPI,document,location:{origin:'http://synthetic.invalid'},fetch:fetcher,
  URL,Blob,AbortSignal,structuredClone,setTimeout:()=>0,clearTimeout:()=>{},console});
const source=fs.readFileSync('services/model_router/ui/app.mjs','utf8').replace(/^import .*?;\s*/,'');
await vm.runInContext('(async()=>{'+source+'})()',context);
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(setImmediate);};
const findButton=label=>{const b=document.querySelectorAll('button').find(e=>(e.getAttribute('aria-label')??e.textContent)===label);assert(b,'missing button '+label);return b;};
assert.equal($('provider-list').querySelectorAll('article').length,3);
assert.equal($('current-provider').textContent,'本地开发模型');
assert(!findButton('设为首选').disabled,'buttons must be re-enabled after initial load');
await findButton('编辑 本地开发模型').click();assert($('profile-dialog').open);assert($('profile-id').readOnly);
$('protocol').value='anthropic_messages';await $('protocol').fire('change');assert($('model-0-developer').disabled);assert(!$('model-0-developer').checked);
$('protocol').value='openai_chat';await $('protocol').fire('change');assert(!$('model-0-developer').disabled);
$('model-0-name').value='synthetic-edited-model';await $('validate-button').click();await flush();
assert(!$('profile-validation').hidden);assert.equal(store.profiles[0].modelMap['chat-default'].upstreamModel,'demo-chat-v1');
await $('profile-form').fire('submit');await flush();assert(!$('profile-dialog').open);
assert.equal(store.profiles[0].modelMap['chat-default'].upstreamModel,'synthetic-edited-model');assert($('current-model').textContent.includes('synthetic-edited-model'));
await $('add-button').click();$('profile-id').value='new-provider';$('display-name').value='新增合成模型';$('base-url').value='https://new.example.invalid';$('model-0-name').value='demo-new-v1';$('notes').value='<img src=x onerror=alert(1)>';
await $('profile-form').fire('submit');await flush();assert.equal($('provider-list').querySelectorAll('article').length,4);
assert.equal(document.querySelectorAll('img').length,0,'provider text must not create HTML');
const card=$('provider-list').querySelectorAll('article').find(e=>e.getAttribute('aria-label')==='新增合成模型');await card.querySelectorAll('button').find(e=>e.textContent==='设为首选').click();assert($('switch-dialog').open);
await $('switch-form').fire('submit');await flush();assert.equal($('current-provider').textContent,'新增合成模型');assert.equal(store.routes[0].candidates[0],'new-provider');
await findButton('删除 本地开发模型').click();await $('delete-form').fire('submit');await flush();assert.equal(store.profiles.length,3);assert(!store.profiles.some(p=>p.id==='local-model'));
await $('add-button').click();const before=calls.length;$('profile-id').value='invalid';$('base-url').value='javascript:alert(1)';await $('profile-form').fire('submit');await flush();assert(!$('profile-error').hidden);assert.equal(calls.length,before);$('profile-dialog').close();
await document.querySelectorAll('button').find(e=>e.dataset.view==='settings').click();await findButton('断开连接').click();assert.equal($('provider-list').querySelectorAll('article').length,0);assert.equal($('admin-token').value,'');
assert(!calls.some(c=>c.path.includes('/chat/completions')||c.path.includes('/messages')),'UI must never generate');
// Regression: the default fetcher must not be invoked as a RouterAPI method. Chromium's
// window.fetch is brand-checked and throws "Illegal invocation" whenever the receiver is not
// the global object, which is why the browser could not connect while this stub stayed green.
{const savedFetch=globalThis.fetch;
 try{globalThis.fetch=function(){if(this!==globalThis)throw new TypeError("Failed to execute 'fetch' on 'Window': Illegal invocation");
   return Promise.resolve({ok:true,status:200,json:async()=>({principalId:'synthetic-admin',scopes:store.credentials[0].scopes,aliases:store.credentials[0].aliases,demo:true,persistence:'memory'})});};
  const session=await new model.RouterAPI('synthetic-admin').call('GET','session');
  assert.equal(session.principalId,'synthetic-admin');}
 finally{globalThis.fetch=savedFetch;}}
console.log('Synthetic DOM: connect, edit, validate, save, create, switch, delete, error, logout passed; default fetch called without a RouterAPI receiver. No browser rendering performed.');

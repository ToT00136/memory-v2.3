// Narrow offline consumer contracts. No model, fetch, listener or live configuration.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import {extractWebContent} from '../platform/packages/dsh-social-bridge-plugin/web-reader-content.mjs';

const plugin=path.resolve(import.meta.dirname,'../platform/packages/dsh-social-bridge-plugin');
const read=name=>JSON.parse(fs.readFileSync(path.join(plugin,name),'utf8'));
const requirePlugin=createRequire(path.join(plugin,'package.json'));

test('declared versions and every locked tarball retain the public npm registry and integrity',()=>{
  const pkg=read('package.json'),lock=read('package-lock.json');
  assert.equal(pkg.dependencies['@deepseek-ai/dsh-llm'],'0.2.0-rc.2');
  assert.equal(pkg.dependencies.htmlparser2,'10.0.0');
  assert.equal(lock.packages['node_modules/@deepseek-ai/dsh-llm'].version,'0.2.0-rc.2');
  assert.equal(lock.packages['node_modules/htmlparser2'].version,'10.0.0');
  for(const [name,item] of Object.entries(lock.packages)){
    if(!name)continue;
    const url=new URL(item.resolved);
    assert.equal(url.protocol,'https:',name);assert.equal(url.hostname,'registry.npmjs.org',name);
    assert.equal(url.username,'',name);assert.equal(url.password,'',name);
    assert.match(item.integrity,/^sha512-[A-Za-z0-9+/]+={0,2}$/,name);
    assert.notEqual(item.hasInstallScript,true,name+' requires a separate lifecycle-script review');
  }
  // Lock inspection is not registry authentication or a tarball-script audit.
});

test('the real SDK provides the message and assembler interfaces consumed by the bridge',async()=>{
  const sdk=await import(pathToFileURL(requirePlugin.resolve('@deepseek-ai/dsh-llm')).href);
  assert.equal(typeof sdk.createUserMessage,'function');
  assert.equal(typeof sdk.BlockAssembler,'function');
  const content=[{type:'text',text:'synthetic interface check'}];
  const message=sdk.createUserMessage({content,source:{kind:'synthetic-runtime-contract'}});
  assert.deepEqual(message.content,content);
  assert.equal(message.source.kind,'synthetic-runtime-contract');
  const assembler=new sdk.BlockAssembler();
  assert.equal(typeof assembler.push,'function');
  assert.ok(Array.isArray(assembler.blocks()));
});

test('plain text extraction remains a pure path without the HTML dependency',()=>{
  assert.deepEqual(extractWebContent('A  B\n\nC','text/plain'),{title:'',text:'A B\n\nC',truncated:false});
});

test('real HTML extraction returns article text and excludes executable page material',()=>{
  const result=extractWebContent('<html><head><title>Synthetic paper</title></head><body><main><p>'+('Evidence text. '.repeat(20))+'</p></main><script>DO_NOT_INCLUDE_SCRIPT</script></body></html>','text/html');
  assert.equal(result.title,'Synthetic paper');assert.match(result.text,/Evidence text/);
  assert.doesNotMatch(result.text,/DO_NOT_INCLUDE_SCRIPT/);assert.equal(result.truncated,false);
});

test('real search parsers consume synthetic provider HTML without making searches',async()=>{
  const {parseBingPage,parseDuckDuckGoPage}=await import('../platform/packages/dsh-social-bridge-plugin/search-provider.mjs');
  const bing=parseBingPage('<ol><li class="b_algo"><h2><a href="https://example.org/paper#top">Synthetic paper</a></h2><p>Offline result</p></li></ol>');
  assert.equal(bing.length,1);assert.equal(bing[0].url,'https://example.org/paper');
  const ddg=parseDuckDuckGoPage('<div class="result"><a class="result__a" href="https://example.org/paper">Synthetic paper</a><a class="result__snippet">Offline result</a></div>');
  assert.equal(ddg.length,1);assert.equal(ddg[0].title,'Synthetic paper');
});

test('real meme parser extracts bounded image references without downloading or claiming visual verification',async()=>{
  const {extractMemeImages}=await import('../platform/packages/dsh-social-bridge-plugin/meme-library.mjs');
  const rows=extractMemeImages('<meta property="og:title" content="Synthetic"><meta property="og:image" content="/one.jpg"><img src="/one.jpg"><img src="/two.png" alt="Second"><img src="javascript:invalid">','https://example.org/page','synthetic');
  assert.equal(rows.length,2);assert.equal(new Set(rows.map(r=>r.candidateId)).size,2);
  assert.ok(rows.every(r=>r.visualVerified===false&&r.imageUrl.startsWith('https://example.org/')));
});

test('the actual plugin entry can import its declared exports without applying a host or starting services',async()=>{
  const entry=await import('../platform/packages/dsh-social-bridge-plugin/index.js');
  assert.equal(typeof entry.name,'string');assert.equal(typeof entry.apply,'function');
});

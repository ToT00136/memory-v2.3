import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const fixturesRoot = path.join(root, 'tests/fixtures');
const manifest = JSON.parse(fs.readFileSync(path.join(fixturesRoot, 'frozen-baselines.json'), 'utf8'));
function files(directory, suffix) {
  return fs.readdirSync(directory, {withFileTypes:true}).flatMap(entry => {
    // Source inventory only: never descend into real host data or binary trees.
    if(['state','runtime','models','work','node_modules','.git','__pycache__'].includes(entry.name)) return [];
    const target=path.join(directory,entry.name);
    if(entry.isSymbolicLink()) throw Error('Frozen/source test paths must not be links');
    return entry.isDirectory() ? files(target,suffix) : entry.name.endsWith(suffix) ? [target] : [];
  });
}
const specifiers = source => [...source.matchAll(/(?:from\s*|import\s*\(\s*)['"]([^'"]+)['"]/g)].map(match=>match[1]);

for(const fixture of manifest.fixtures) {
  test(`immutable historical oracle: ${fixture.id}`, () => {
    const base=path.join(fixturesRoot,fixture.directory);
    const modules=files(base,'.mjs');
    const actual=Object.fromEntries(modules.map(file=>[path.relative(base,file).replaceAll('\\','/'),
      crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex')]));
    assert.deepEqual(actual,fixture.sha256,'Historical fixture changed: add a new version, not a production sync');
    assert.ok(fixture.entry in actual);
    for(const file of modules) for(const specifier of specifiers(fs.readFileSync(file,'utf8'))) {
      if(specifier.startsWith('node:')) continue;
      assert.ok(specifier.startsWith('.'),'Only builtins or closed local historical dependencies');
      const target=path.resolve(path.dirname(file),specifier);
      assert.ok(target.startsWith(base+path.sep),'Historical oracle must not import current production');
      assert.ok(fs.existsSync(target));
    }
    for(const consumer of fixture.consumers) {
      assert.ok(fs.readFileSync(path.join(root,consumer),'utf8').includes(fixture.directory));
    }
  });
}

test('production imports never enter frozen test implementations', () => {
  for(const directory of ['core','memory_core','memory_service','memory_sdk','services','adapters','plugins','platform','sdk']) {
    for(const file of files(path.join(root,directory),'.mjs')) {
      for(const specifier of specifiers(fs.readFileSync(file,'utf8'))) {
        assert.doesNotMatch(specifier, /(?:tests\/|fixtures\/|memory-candidate-baseline|memory-three-channel-baseline)/);
      }
    }
  }
});

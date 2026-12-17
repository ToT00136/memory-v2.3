import fs from 'node:fs/promises';
import path from 'node:path';
import readline from 'node:readline/promises';
import {stdin, stdout} from 'node:process';
import {fileURLToPath} from 'node:url';
import {render} from './memory-context-fixtures.mjs';

if (process.argv[2] !== '--update') {
  console.error('Usage: node update-memory-context-fixtures.mjs --update'); process.exit(2);
}
if (!stdin.isTTY || !stdout.isTTY) {
  console.error('Refusing update: an interactive terminal is required.'); process.exit(2);
}
const root = path.dirname(fileURLToPath(import.meta.url));
const dir = path.join(root, 'fixtures', 'memory-context');
const names = ['f1', 'f2', 'f3'];
const proposals = new Map(names.map(name => [name, render(name).text]));
for (const [name, proposed] of proposals) {
  const file = path.join(dir, name + '.txt');
  let previous = null;
  try { previous = await fs.readFile(file, 'utf8'); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  console.log('--- ' + name + (previous === null ? ' (new)' : ' (existing)'));
  const oldLines = (previous ?? '').split('\n');
  const newLines = proposed.split('\n');
  let prefix = 0;
  while (prefix < oldLines.length && prefix < newLines.length && oldLines[prefix] === newLines[prefix]) prefix++;
  let suffix = 0;
  while (suffix < oldLines.length-prefix && suffix < newLines.length-prefix && oldLines.at(-1-suffix) === newLines.at(-1-suffix)) suffix++;
  for (const line of oldLines.slice(prefix, oldLines.length-suffix)) console.log('-' + line);
  for (const line of newLines.slice(prefix, newLines.length-suffix)) console.log('+' + line);
}
const rl = readline.createInterface({input: stdin, output: stdout});
const answer = await rl.question('Review the diff. Type UPDATE to write all three fixture files: ');
rl.close();
if (answer.trim() !== 'UPDATE') { console.log('No files changed.'); process.exit(1); }
await fs.mkdir(dir, {recursive: true});
for (const [name, text] of proposals) {
  const file = path.join(dir, name + '.txt'), temporary = file + '.tmp';
  await fs.writeFile(temporary, text, 'utf8');
  await fs.rename(temporary, file);
}
console.log('Updated f1.txt, f2.txt, f3.txt.');


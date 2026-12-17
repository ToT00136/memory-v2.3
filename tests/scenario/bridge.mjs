// Offline seam: real extraction contract, slot normalization and recall renderer.
import fs from 'node:fs';
import {makeExtractionContract,normalizeFactSlots} from '../../core/memory/FactExtraction.mjs';
import {renderMemoryContextDetails} from '../../core/memory/MemoryRecall.mjs';
const input=JSON.parse(fs.readFileSync(0,'utf8'));
if(input.op==='render') {
 const r=renderMemoryContextDetails({...input,maxChars:6000,maxItems:12});
 process.stdout.write(JSON.stringify(r));
} else {
 const results=input.batches.map(b=>{
  const c=makeExtractionContract({observations:b.observations});
  // The local deterministic extractor is implemented in Python; bind its output
  // using original IDs, as allowed by the production contract.
  return c.rebind(normalizeFactSlots(b.items));
 });
 process.stdout.write(JSON.stringify(results));
}

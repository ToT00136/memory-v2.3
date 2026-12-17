// Legacy host import adapter; active implementation lives in core.
export * from '../../../core/memory/MemoryRecall.mjs';
import {createMemoryBridge as createLegacyBridge, renderMemoryContextDetails} from '../../../core/memory/MemoryRecall.mjs';
import {createV2TurnBridge} from '../../../adapters/host-memory.mjs';
export {createHostMemory} from '../../../adapters/host-memory.mjs';
export function createMemoryBridge(options = {}) {
  if (options.memoryV2?.enabled !== true) return createLegacyBridge(options);
  return createV2TurnBridge({configuration:options.memoryV2,
    legacyFactory:() => createLegacyBridge(options), render:renderMemoryContextDetails});
}

// Generated transport operations; credential injection stays in MemoryClient.
import {PATHS} from './wire.generated.mjs';
export class MemoryOperations {
  remember(request) {return this.call(PATHS.remember,request);}
  recall(request) {return this.call(PATHS.recall,request,'POST',request?.retrieval !== undefined);}
  forget(request) {return this.call(PATHS.forget,request);}
  revoke(request) {return this.call(PATHS.revoke,request);}
  revokeSource(request) {return this.revoke(request);}
  workingSet(request) {return this.call(PATHS.workingSet,request);}
  evidence(request) {return this.call(PATHS.evidence,request);}
  sourceStatus(request) {return this.call(PATHS.sourceStatus,request);}
  capabilities(scope) {return this.call(PATHS.capabilities+'?'+new URLSearchParams(scope),undefined,'GET');}
}

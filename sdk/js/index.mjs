import {API_VERSION, AST_PREVIEW, AST_PATHS, AST_READ_PATHS} from './wire.generated.mjs';
import {MemoryOperations} from './operations.generated.mjs';
export class MemoryError extends Error {
  constructor(status, response) { super(response.error?.code ?? 'invalid_response'); this.status = status; this.code = this.message; this.response = response; }
}
export class MemoryClient extends MemoryOperations {
  constructor({baseUrl, tokenProvider, apiVersion = '2', timeoutMs = 10000, fetch: fetcher = globalThis.fetch}) {
    super();
    if (apiVersion !== API_VERSION) throw new TypeError('unsupported API version');
    this.baseUrl = baseUrl.replace(/\/$/, ''); this.tokenProvider = tokenProvider; this.timeoutMs = timeoutMs; this.fetch = fetcher;
    this.ast = Object.fromEntries(Object.entries(AST_PATHS).map(([method,path]) => [method, request => this.call(`ast/${path}`, request, 'POST', true)]));
    this.ast.indexAsync = request => this.ast.index({...request, async:true});
    this.ast.listSnapshots = ({scope, ...rest}) => this.call(`${AST_READ_PATHS.snapshots}?${new URLSearchParams({...scope, ...rest})}`, undefined, 'GET', true);
    this.ast.getSnapshot = ({scope, repoId, snapshotId}) => this.call(`${AST_READ_PATHS.snapshots}/${encodeURIComponent(snapshotId)}?${new URLSearchParams({...scope, repoId})}`, undefined, 'GET', true);
    this.ast.getJob = ({scope, repoId, jobId}) => this.call(`${AST_READ_PATHS.jobs}/${encodeURIComponent(jobId)}?${new URLSearchParams({...scope, repoId})}`, undefined, 'GET', true);
  }
  async call(path, request, method = 'POST', preview = false) {
    const headers = {'Authorization': `Bearer ${await this.tokenProvider()}`, 'Content-Type':'application/json'};
    if (preview) headers['X-Memory-Preview'] = AST_PREVIEW;
    const response = await this.fetch(`${this.baseUrl}/v2/${path}`, {method, headers, redirect: 'error', body: request === undefined ? undefined : JSON.stringify(request), signal: AbortSignal.timeout(this.timeoutMs)});
    const result = await response.json();
    if (!response.ok || !result.ok) throw new MemoryError(response.status, result);
    return result;
  }
}

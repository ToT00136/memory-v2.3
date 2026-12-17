// Generated from the canonical schema. Do not edit.
export type Scope = { tenantId: string; workspaceId: string; namespace: string };
export type SourceRef = { subjectId: string; sourceId: string };
export type Kind = "fact" | "preference" | "event" | "relation" | "commitment" | "decision" | "constraint";
export type Perspective = "self" | "user" | "third-person" | "hypothetical";
export type MemoryItem = { subjectId: string; kind: Kind; content: string; sourceRefs: Array<SourceRef>; clientItemId?: string; slot?: string; supersedes?: string };
export type SourceRecord = { subjectId: string; sourceId: string; kind: string; content: string; observedAt: string; supersedes?: SourceRef };
export type Selector = { subjectId: string; kind: Kind; slot?: string };
export type ForgetSelector = { memoryIds: Array<string>; subjectIds?: never } | { subjectIds: Array<string>; memoryIds?: never };
export type RememberRequest = { scope: Scope; perspective?: Perspective; expectedGeneration: number; extensions?: Record<string, unknown>; idempotencyKey: string; items: Array<MemoryItem>; sourceRecords?: Array<SourceRecord> };
export type RecallRequest = { scope: Scope; perspective?: Perspective; expectedGeneration?: number; extensions?: Record<string, unknown>; subjectIds?: Array<string>; includeInferences?: boolean; query: string; limit?: number; retrieval?: Record<string, unknown>; perspectives?: Array<Perspective> };
export type ForgetRequest = { scope: Scope; perspective?: Perspective; expectedGeneration: number; extensions?: Record<string, unknown>; idempotencyKey: string; selector: ForgetSelector; reason?: string };
export type RevokeRequest = { scope: Scope; perspective?: Perspective; expectedGeneration: number; extensions?: Record<string, unknown>; idempotencyKey: string; sourceRefs: Array<SourceRef>; reason?: string };
export type WorkingSetRequest = { scope: Scope; perspective?: Perspective; expectedGeneration: number; extensions?: Record<string, unknown>; subjectIds?: Array<string>; includeInferences?: boolean; needKey: string; selectors: Array<Selector>; limit?: number; maxChars?: number };
export type EvidenceRequest = { scope: Scope; perspective?: Perspective; expectedGeneration: number; extensions?: Record<string, unknown>; subjectIds: Array<string>; memoryIds?: Array<string>; evidenceIds?: Array<string>; includeOriginal?: boolean; limit?: number; maxChars?: number } & ({ memoryIds: Array<string>; evidenceIds?: never } | { evidenceIds: Array<string>; memoryIds?: never });
export type SourceStatusRequest = { scope: Scope; subjectId: string; sourceIds: Array<string> };
export type CapabilitiesRequest = { scope: Scope };
export type CandidateReviewRequest = { scope: Scope; perspective?: Perspective; expectedGeneration: number; extensions?: Record<string, never>; candidateId: string; decision: "approved" | "rejected" };
export type Versioned<T = Record<string, unknown>> = { ok: true; apiVersion: "2"; requestId: string; scope: Scope; memoryGeneration: number; revocationEpoch: number; policyRevision: number; data: T };
export type ReadContext = {scope: Scope; subjectIds?: string[]; perspective?: Perspective};
export type WriteContext = {scope: Scope; perspective?: Perspective; expectedGeneration: number; idempotencyKey: string};
export class MemoryError extends Error {status:number;code:string;response:Record<string,unknown>;}
export class MemoryClient {
  constructor(options:{baseUrl:string;tokenProvider:()=>string|Promise<string>;apiVersion?:"2";timeoutMs?:number;fetch?:typeof globalThis.fetch});
  remember(request: RememberRequest):Promise<Versioned>;
  recall(request: RecallRequest):Promise<Versioned>;
  forget(request: ForgetRequest):Promise<Versioned>;
  revoke(request: RevokeRequest):Promise<Versioned>;
  revokeSource(request: RevokeRequest):Promise<Versioned>;
  workingSet(request: WorkingSetRequest):Promise<Versioned>;
  evidence(request: EvidenceRequest):Promise<Versioned>;
  sourceStatus(request: SourceStatusRequest):Promise<Versioned>;
  capabilities(scope: Scope):Promise<Versioned>;
  ast: {
    index(request:Record<string,unknown>):Promise<Versioned>;
    queryRefs(request:Record<string,unknown>):Promise<Versioned>;
    impact(request:Record<string,unknown>):Promise<Versioned>;
    createSnapshot(request:Record<string,unknown>):Promise<Versioned>;
    snapshotDiff(request:Record<string,unknown>):Promise<Versioned>;
    indexAsync(request:Record<string,unknown>):Promise<Versioned>;
    listSnapshots(request:{scope:Scope;repoId:string;limit?:number}):Promise<Versioned>;
    getSnapshot(request:{scope:Scope;repoId:string;snapshotId:string}):Promise<Versioned>;
    getJob(request:{scope:Scope;repoId:string;jobId:string}):Promise<Versioned>;
  };
}

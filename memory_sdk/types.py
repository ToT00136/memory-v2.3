# Generated from core/contracts/memory-v2.schema.json. Do not edit.
from typing import Literal, TypedDict

Kind = Literal['fact', 'preference', 'event', 'relation', 'commitment', 'decision', 'constraint']

Perspective = Literal['self', 'user', 'third-person', 'hypothetical']

class Scope(TypedDict):
    tenantId: str
    workspaceId: str
    namespace: str


class SourceRef(TypedDict):
    subjectId: str
    sourceId: str


class _RequiredMemoryItem(TypedDict):
    subjectId: str
    kind: Kind
    content: str
    sourceRefs: list[SourceRef]

class MemoryItem(_RequiredMemoryItem, total=False):
    clientItemId: str
    slot: str
    supersedes: str


class _RequiredSourceRecord(TypedDict):
    subjectId: str
    sourceId: str
    kind: str
    content: str
    observedAt: str

class SourceRecord(_RequiredSourceRecord, total=False):
    supersedes: SourceRef


class _RequiredSelector(TypedDict):
    subjectId: str
    kind: Kind

class Selector(_RequiredSelector, total=False):
    slot: str


class ForgetSelector(TypedDict, total=False):
    memoryIds: list[str]
    subjectIds: list[str]


class _RequiredRememberRequest(TypedDict):
    scope: Scope
    expectedGeneration: int
    idempotencyKey: str
    items: list[MemoryItem]

class RememberRequest(_RequiredRememberRequest, total=False):
    perspective: Perspective
    extensions: dict
    sourceRecords: list[SourceRecord]


class _RequiredRecallRequest(TypedDict):
    scope: Scope
    query: str

class RecallRequest(_RequiredRecallRequest, total=False):
    perspective: Perspective
    expectedGeneration: int
    extensions: dict
    subjectIds: list[str]
    includeInferences: bool
    limit: int
    retrieval: dict
    perspectives: list[Perspective]


class _RequiredForgetRequest(TypedDict):
    scope: Scope
    expectedGeneration: int
    idempotencyKey: str
    selector: ForgetSelector

class ForgetRequest(_RequiredForgetRequest, total=False):
    perspective: Perspective
    extensions: dict
    reason: str


class _RequiredRevokeRequest(TypedDict):
    scope: Scope
    expectedGeneration: int
    idempotencyKey: str
    sourceRefs: list[SourceRef]

class RevokeRequest(_RequiredRevokeRequest, total=False):
    perspective: Perspective
    extensions: dict
    reason: str


class _RequiredWorkingSetRequest(TypedDict):
    scope: Scope
    expectedGeneration: int
    needKey: str
    selectors: list[Selector]

class WorkingSetRequest(_RequiredWorkingSetRequest, total=False):
    perspective: Perspective
    extensions: dict
    subjectIds: list[str]
    includeInferences: bool
    limit: int
    maxChars: int


class _RequiredEvidenceRequest(TypedDict):
    scope: Scope
    expectedGeneration: int
    subjectIds: list[str]

class EvidenceRequest(_RequiredEvidenceRequest, total=False):
    perspective: Perspective
    extensions: dict
    memoryIds: list[str]
    evidenceIds: list[str]
    includeOriginal: bool
    limit: int
    maxChars: int


class SourceStatusRequest(TypedDict):
    scope: Scope
    subjectId: str
    sourceIds: list[str]


class CapabilitiesRequest(TypedDict):
    scope: Scope


class _RequiredCandidateReviewRequest(TypedDict):
    scope: Scope
    expectedGeneration: int
    candidateId: str
    decision: Literal['approved', 'rejected']

class CandidateReviewRequest(_RequiredCandidateReviewRequest, total=False):
    perspective: Perspective
    extensions: dict


class Versioned(TypedDict):
    ok: Literal[True]
    apiVersion: Literal['2']
    requestId: str
    scope: Scope
    memoryGeneration: int
    revocationEpoch: int
    policyRevision: int
    data: dict


class _ScopeContext(TypedDict):
    scope: Scope

class ReadContext(_ScopeContext, total=False):
    subjectIds: list[str]
    perspective: Perspective

class _WriteContext(_ScopeContext):
    expectedGeneration: int
    idempotencyKey: str

class WriteContext(_WriteContext, total=False):
    perspective: Perspective

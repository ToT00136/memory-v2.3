# Memory ABI v0.1

Status: descriptive draft. Observation source: `ABI-P0-SEMANTICS.md` (2026-10-28). This ABI records tested behavior and names its current gaps; it does not certify that the native engine conforms to the strict six-invariant profile.

## 1. Scope and non-goals

This document describes a boundary for exchanging scoped memory operations and observed metadata. It does not specify a storage engine, vector model, ranking formula, prompt/UI, or a universal memory lifecycle. The native implementation has no export/import or capabilities endpoint; those ABI operations are unsupported until an adapter implements them. A SHOULD records a measured limitation, not a must-have behavior.

## 2. Terms

| Term | Meaning in this ABI | Native observation |
|---|---|---|
| Scope | Account + chat; a subject identifies a person/member within that scope. | `scopes` is keyed by account/chat; `memories` also stores subject_id. |
| Memory | A fact/event/profile row returned by a store operation. | `memories`; active duplicate uniqueness is account/chat/subject/kind/normalized content. |
| SourceRecord | Optional bounded excerpt with source ID, observation time and optional offsets. | Separate table; legacy fact can have `hasEvidence=false`. |
| Episode | Topic grouping with links to fact IDs. | `episodes` and `episode_facts`; association expansion returns links without inserting facts. |
| Derivation | A computed link/cluster/review or annotation that is not itself a user fact. | Association links are returned separately; no new memory row is created. |
| Generation | Revision counter on account/chat scope. | Initial scope starts at 0; ordinary successful remembers observed here did not advance it. |
| Tombstone | A record of a forgotten memory ID or revoked source identity. | Separate memory and source tombstone tables; forget also physically deletes memory rows. |

## 3. Data model (observed fields)

“Required” below means required by the native write path in this probe, not a promise for all historical rows. “Mutable” describes measured update behavior; unknown stays unknown.

| Object | Field | Type | Required | Semantics | Mutable? |
|---|---|---|---|---|---|
| Scope | account, chat, generation | string, string, integer | account/chat on calls; generation store-created | scope counter is account/chat, not subject scoped | generation observed unchanged on remember; forget advanced it |
| Memory | id/account/chat/subject_id/subject | string | yes | identity and three-level returned-row scope | identity fields not observed mutable |
| Memory | kind/content/norm_content/slot/value_norm | strings / nullable string | kind/content; remaining derived/optional | fact class and normalized matching values | active duplicate reuses its ID; content mutation was not measured |
| Memory | importance/confidence | numbers | defaults exist | ranking/write metadata | duplicate confirmation may update metadata |
| Memory | observed_at/created_at/updated_at/active/supersedes/generation | integer/integer/integer/bool/nullable string/integer | store populated | time, active state, correction link and scope generation | updates occur on confirmation/correction/forget paths |
| Memory | model/dimension/vector/vector_blob | nullable string/integer/text/blob | no | optional semantic encoding | backend-dependent |
| SourceRecord | account/chat/subject_id/source_id/text | strings | required if supplied | scoped source excerpt | first persisted text wins for an existing source identity in probe |
| SourceRecord | observed_at/created_at/truncated/source_length/source_start | integer/integer/bool/nullable integer/integer | observed_at required if supplied | observation and excerpt offsets | source text/offsets were unchanged on repeat confirmation |
| Episode | id/account/chat/subject_id/topic_key/created_at/updated_at/generation | string/string/string/string/string/integer/integer/integer | created only for source-grounded topic | topic grouping | updated when facts attach; exhaustive mutability not measured |
| Derivation | association link fields incl seedId/memoryId/subjectId/anchor/linkType/relation/timeBasis/axes/score | object | only when expansion finds eligible relation | returned explanation of relationship | returned only; probe showed no memory-row insertion |
| Generation | account/chat/generation | string/string/integer | scope row created lazily | current revision | forget advanced it; ordinary remember did not in P0 |
| Tombstone | account/chat/subject_id/memory_id/forgotten_at/generation | strings/integer | on successful memory forget | records forgotten memory identity | retained after memory row removal |
| Tombstone | account/chat/subject_id/source_id/revoked_at/generation | strings/integer | when linked source is revoked | prevents that source identity being replayed | same source was rejected after forget; new source could reassert content |

## 4. Six invariants and their measured profiles

Only the MUST subclauses below claim tested native behavior. Clauses explicitly marked SHOULD are observed gaps and do not count as native conformance.

### I1 — Scope fence

- **MUST (I1-T01):** Returned `Memory` rows have the exact account and chat used for the operation. Evidence: P0-R04, `MemoryStore.py:762-794`.
- **MUST (I1-T02):** When subjectIds is supplied, each returned row has one of those subject IDs; a valid foreign subject returns an empty result in the probe. Evidence: P0-R04.
- **MUST (I1-T03):** Invalid account scope and invalid native recall limit are rejected rather than silently normalized. Evidence: P0-R14.
- **SHOULD / GAP:** HTTP scope errors are not a single error shape: foreign active account gives 403 `account_scope_mismatch`; non-allowlisted chat gives 403 `chat_not_whitelisted`; permitted chat with another valid subject gives 200 empty. Evidence: P0-H01–H03.

### I2 — Evidence completeness

- **MUST (I2-T01):** For a valid accepted linked `SourceRecord`, stored text/offsets are kept separately and evidence returns that excerpt. Evidence: P0-R15/R16; `MemoryStore.py:136-143,320-375`.
- **MUST (I2-T02):** If an old/native write has no source excerpt, the implementation does not fabricate one; `hasEvidence=false` and evidence is empty. Evidence: P0-R09; `MemoryStore.py:417-451`.
- **MUST (I2-T03):** A repeat with the same source identity does not replace the first stored excerpt/offsets. Evidence: P0-R16; `MemoryStore.py:727`.
- **MUST (I2-T04):** Evidence response returns the stored `sourceStart` and `sourceLength` values unchanged. Evidence: P0-R15; `MemoryStore.py:320-375`.
- **SHOULD / GAP:** “Every Memory has a SourceRecord” is false: a no-source write was accepted. Universal evidence completeness is not a native guarantee. Evidence: P0-R09.

### I3 — Generation and replay

- **MUST (I3-T01):** Repeating a valid requestId while the scope generation is unchanged returns the cached response/IDs; observed on identical and changed valid payloads. Evidence: P0-R01; `MemoryStore.py:574-584`.
- **MUST (I3-T02):** A batch containing an invalid memory kind leaves no partial memory row and closes its transaction. Evidence: P0-R03.
- **MUST (I3-T03):** `revalidate` with stale expectedGeneration returns `stale=true` and no items. Evidence: P0-R05; `MemoryStore.py:224-266`.
- **SHOULD / GAP:** “Every successful write increments generation exactly once” was not observed; successful remembers returned generation 0. Native `recall` ignores expectedGeneration while `revalidate` enforces it. Evidence: P0-R01/R02/R05.

### I4 — Derivation is not a fact

- **MUST (I4-T01):** Association expansion may return derived IDs/links but must not insert an additional `memories` row. Evidence: P0-R07; `AssociationRecall.py:167-235`.

### I5 — Deletion and non-resurrection

- **MUST (I5-T01):** Native forget physically removes the memory row, subsequent recall omits it, and a memory tombstone is present. Evidence: P0-R10; `MemoryStore.py:846-901`.
- **MUST (I5-T02):** A revoked source identity is rejected on a fresh request after forget; the P0 probe observed `sourceRecordsSkippedRevoked=1`. Evidence: P0-R11; `MemoryStore.py:587-590`.
- **SHOULD / GAP:** A new source identity can reassert the same content; tombstone protection is identity-specific, not content-wide. Evidence: P0-R11.
- **SHOULD / GAP:** Export/import resurrection safety is not testable natively because those operations are absent. Evidence: P0-R12 and P0-H04/H05.

### I6 — Budget honesty

- **MUST (I6-T01):** Association scan hitting MAX_SCAN reports `budgetExhausted=true` with scanned/rowsRead at the bound. Evidence: P0-R08; `AssociationRecall.py:167-235`.
- **SHOULD / GAP:** Ordinary `MemoryStore.recall(limit=1)` returned one of nine eligible items without a budgetExhausted flag. The association budget flag cannot be generalized to every recall API. Evidence: P0-R06.

## 5. Operation set

The signatures are ABI names. `expectedGeneration`, when required by the native call, is passed explicitly. Native JSON responses do not use the normalized ABI error codes unless an adapter maps them.

| Operation | Signature | Preconditions / postconditions observed | Error / result | Idempotency observed |
|---|---|---|---|---|
| remember | `remember(scope, requestId, expectedGeneration, items, sourceRecords=[])` | request ID and expected generation required; batch transaction rejects invalid kind without partial rows | native ValueError, stale soft response, or ok/stored/memoryIds | cached by requestId/generation; fact dedup can still attach new source provenance |
| recall | `recall(scope, subjectIds?, query, limit, filters={})` | account/chat prefilter; optional subject prefilter; ranked result clipped to limit | native ValueError for malformed scope/query/limit; otherwise ok/items/generation | fixed-clock unchanged DB read repeated byte-equal; no revision fence on this endpoint |
| revalidate | `revalidate(scope, subjectIds?, memoryIds, expectedGeneration)` | exact IDs and revision checked | stale=true and empty items, or current exact rows | read-only under unchanged state |
| forget | `forget(scope, memoryId)` | scope required | ok/forgotten/IDs/generation; HTTP scope wrapper may reject earlier | repeat missing/deleted ID returns forgotten=0 but increments generation |
| export | `export_data(scope, format)` | operation unsupported natively | ABI adapter returns unsupported until implemented | not measured natively |
| import | `import_data(scope, bundle)` | operation unsupported natively | ABI adapter returns unsupported until implemented | not measured natively |
| capabilities | `capabilities()` | native method/route absent | ABI adapter declares support map; native HTTP route is 404 | not measured natively |

## 6. Error mapping

| ABI code | Mapping basis / caveat |
|---|---|
| scope_denied | Adapter maps HTTP account/chat denial (403) to this code; native permitted-scope foreign subject may instead return 200 empty. |
| stale_generation | Map native `stale=true` responses, including revalidate and cached-request replay after revision changed. |
| budget_exhausted | Map explicit association scan flag. Ordinary recall clipping is not observable as this code. |
| invalid_request | Adapter maps native `ValueError` / HTTP 400 input validation. Native store has no standardized stable code per invalid field. |
| not_found | HTTP /export, /import and /capabilities returned 404; native Store APIs do not share one not-found envelope. |
| unsupported | Used by an ABI adapter for a declared unsupported operation; native code has no such error envelope. |
| internal | Reserved adapter mapping; no stable native internal error code was asserted in P0. |

## 7. Capabilities

`capabilities()` is an ABI adapter method, not a native MemoryStore/MemoryService method. It reports supported operation names, the six invariant statuses, source format/version and the highest fully met consistency level. Unsupported Python operations raise ABIError(code=unsupported); JSON reports preserve that code; the reference adapter does not emulate export/import or discard missing provenance/deletion data. P0 found no native `/capabilities`, `/export`, or `/import` route (404).

## 8. Consistency levels

| Level | Required invariants | Native P0 result |
|---|---|---|
| 1 | I1 plus strict I3: every write +1 and fenced reads | Partial: I1 observed; I3 request replay/batch behavior observed, but native recall revision fencing is absent. |
| 2 | Level 1 plus universal I2 and migration-safe I5 | Not met: I2 explicitly allows source-less legacy writes; export/import resurrection cannot be certified. |
| 3 | Levels 1–2 plus I4 and universal truncation-honest I6 | Not met: I4 and association I6 were observed; other levels remain unmet. |

Per-clause results are not a certification level. There is no fully satisfied level in this P0 snapshot.

## 9. Change record and traceability

v0.1 initial descriptive draft, 2026-10-28. Requirements marked MUST only describe P0 observations or explicit unsupported behavior of the external Mem0 export mapping; proposed stricter semantics remain SHOULD/GAP. External evidence and field differences are recorded in `ABI-GAPS.md`.

| MUST | Mechanical test ID | Evidence / test file |
|---|---|---|
| I1 account/chat filter | I1-T01 | P0-R04; `tests/conformance/probes/p0_semantics.py` |
| I1 subject filter | I1-T02 | P0-R04; same probe |
| I1 invalid scope/limit rejected | I1-T03 | P0-R14; same probe |
| I2 source excerpt when supplied | I2-T01 | P0-R15; same probe |
| I2 absence is not fabricated | I2-T02 | P0-R09; same probe |
| I2 source identity excerpt immutable | I2-T03 | P0-R16; same probe |
| I2 source offsets retained | I2-T04 | P0-R15; same probe |
| I3 same-generation request replay | I3-T01 | P0-R01; same probe |
| I3 invalid batch atomicity | I3-T02 | P0-R03; same probe |
| I3 stale revalidation empty | I3-T03 | P0-R05; same probe |
| I4 derivation adds no fact row | I4-T01 | P0-R07; same probe |
| I5 forget leaves memory tombstone | I5-T01 | P0-R10; same probe |
| I5 revoked source cannot replay | I5-T02 | P0-R11; same probe |
| I6 association cap is explicit | I6-T01 | P0-R08; same probe |

Executable P2 traceability is listed below. Existing invariants include `tests/test_memory_invariants.py`; those existing assertions are not edited.

### P2 traceability and executed results

All fourteen test IDs above are executable in `tests/conformance/test_conformance.py`.

| IDs | Conformance functions | Existing related coverage |
|---|---|---|
| I1-T01/T02 | t_i1_sql, t_i1_subject | tests/test_memory_store.py:test_persists_and_scopes_by_account_chat_and_subject; test_fts_scope_is_applied_before_candidate_limit |
| I1-T03 | t_i1_invalid | tests/test_memory_store.py:test_validation_identifiers_and_tokenizer_not_false_positive |
| I2-T01/T04 | t_i2_evidence, t_i2_offsets | tests/test_memory_semantics.py:test_source_bounds_and_truncation_are_monotonic; test_source_text_preserves_whitespace_and_bounds_before_length_use |
| I2-T02 | t_i2_no_fabrication | P0-R09; no matching old universal-completeness assertion is claimed |
| I2-T03 | t_i2_immutable | P0-R16; tests/test_memory_v4_end_to_end.py:test_exact_source_evidence_and_duplicate_write is related, not identical |
| I3-T01 | t_i3_replay | tests/test_memory_store.py:test_idempotent_request_and_source |
| I3-T02 | t_i3_atomic | P0-R03; old validation tests are related, not an identical ABI clause |
| I3-T03 | t_i3_stale | tests/test_memory_v4_end_to_end.py:test_working_set_uses_current_slot_and_detects_stale_generation |
| I4-T01 | t_i4 | tests/test_wormhole_recall.py:test_cross_session_exact_topic_returns_original_fact_once |
| I5-T01/T02 | t_i5_delete, t_i5_source | tests/test_memory_store.py:test_forget_subject_generation_and_concurrent_writes; test_stale_idempotent_request_does_not_return_pre_forget_success |
| I6-T01 | t_i6_budget | tests/test_wormhole_recall.py:test_scan_and_extra_limits_are_hard_bounded |

Reference adapter: descriptive clauses 14/14 PASS; strict I1/I4 PASS, I2/I3/I6 GAP, I5 migration UNSUPPORTED, achieved level=0. An unmet requested level returns exit 1, not a fabricated certificate.

The adapter maps nested fixture sourceRecords to the native top-level list, and sourceLength to originalLength. Its observe extension exposes actual evidence, SQL trace and table snapshots; it is not an eighth required operation or a native HTTP endpoint. Missing fences, provenance and migration are not implemented by the adapter.

The Mem0 adapter handles documented-format JSON, not Mem0 retrieval. Explicit binding maps scope fields into unverified MemoryCandidate objects. It preserves logical raw JSON, does not certify runtime filtering, and does not turn a summary into SourceRecord evidence.

## Recall contract correction — 2026-10-28

This section supersedes only the initial P0 descriptions of G-03 and G-05. P0 raw observations remain a historical record. No other guarantee is upgraded.

### I3a / I3b

| Part | Meaning | Current observed status |
|---|---|---|
| I3a | Every successful write strictly increments generation | GAP: an ordinary successful remember still returns generation 0. Write policy is unchanged. |
| I3b — native | An explicitly supplied expectedGeneration fences native recall | PASS in test_t1_stale_generation, test_t2_current_generation_matches_unfenced_items_byte_for_byte and test_t6_reentrant_generation_change_is_simulated. |
| I3b — pipeline path | Existing pipeline forwards its captured generation to native recall | PASS for a real HTTP request whose fallback fetch receives a simulated intervening deletion; native response is stale and HTTP returns 200 with empty items. |
| I3b — external HTTP field | Client sends expectedGeneration in the HTTP request body | Still not forwarded by unchanged MemoryService. This field is not claimed to be supported by HTTP. |

Native recall retains the optional parameter. When supplied, its type is int (not bool) and its value is non-negative; invalid values raise ValueError. A mismatch before retrieval returns stale=true/items=[] immediately. Before every normal or empty result, the supplied generation is checked again. A mismatch discards all candidate items and returns the latest native generation. When absent, the former item selection/order remains unchanged; current-generation and pre-fix item bytes match in T2.

The final check is a return-boundary linearization point, not a claim of cross-process snapshot isolation or of write-generation increments. Reentrant fault injection is explicitly simulated, not evidence of all concurrent schedules.

### G-05 native return-limit metadata

All native recall results now include budgetExhausted and budgetStage=store_return_limit. budgetExhausted is true exactly when the final relevance-gated list has more than limit items; the returned list remains capped at limit. Exact fit, empty result and stale result have false. This says nothing about earlier FTS limits, candidate-only vector caps, pipeline acceptance limits or AssociationRecall scan exhaustion. Those stages are not modified.

T3 tests exact fit and limit+1; T5 tests the empty path. No schema, default configuration, ranking formula, producer service or pipeline was changed.

### Current conformance result

Unchanged conformance assertions now report I1/I4/I6 PASS, I2/I3 GAP, I5 migration UNSUPPORTED; fourteen descriptive clauses still pass. Strict achieved level remains 0 because I3a, universal I2 and migration-safe I5 remain unmet. I6-S01 passing certifies the tested native return-cap behavior, not every upstream budget.

New tests: tests/conformance/test_recall_contract.py. Machine evidence: tests/conformance/output/recall-fix/contract-results.json. The HTTP fallback test records two real native invocations and labels the generation-change injection simulated=true.

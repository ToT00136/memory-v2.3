# Four perspectives and the reflection loop



Task A, 2026-11-03. This is a targeted mainline implementation, not a copy of the
absent isolated R3 tree. The supported names and aliases come from
`core/memory/CognitiveSupport.py`: `self`, `user`,
`third-person` (`third_person`, `third person`, `observer`), and `hypothetical`.

`self` is the default **user-profile namespace**. It does not mean the assistant
or AI persona. `assistant` and `ai` are rejected as perspective values (including
case/whitespace variants) on writes and reads; select a supported perspective
explicitly. Source author `role: "assistant"` remains valid provenance metadata
and does not select a memory perspective.

## Scope and compatibility

The basic Store and service remember/recall, exact-ID validation, evidence,
working-set, episodes, claim, emotion-history, stats and forget operations select
one `perspective`; omission means `self`. A request/item perspective mismatch is
rejected, and explicit item perspectives are checked before request-receipt replay.
New memory IDs start with `<perspective>:`. Existing IDs are preserved
and existing rows and request receipts remain `self`. Deduplication, slot
correction, conflict detection, source links, receipts, lexical candidates and
vector caches respect the selected perspective. Health reports schema version 8.

Opening an already migrated store checks the perspective column, source-link
primary key, index definitions, absence of the legacy source-delete trigger, and
perspective/support tables without rebuilding them. Necessary perspective DDL
runs atomically under `BEGIN IMMEDIATE`, with a
15-second total busy-retry deadline and a fresh schema check after acquiring the
writer. Failure rolls back the migration and leaves existing data intact. Plain
Store readers/tools can open a database used by other Store processes; the
separate lifetime OS lock permits only one service per resolved state directory.
Remember preflight and final commit retry only `BEGIN IMMEDIATE` admission within
a 60-second budget each, preventing starvation from another process's stream of
short writes. The transaction body and encoder are never replayed by this retry;
nonbusy errors propagate immediately and the connection's busy timeout is restored.

The migration adds the memory perspective and replaces the source-link primary
key to allow the same immutable original source to support separate memories.
Original `sourceId`, source text, author role and timestamps stay unchanged.
The owner decision is **shared source, independent perspective memories**. The
same raw message has one canonical source ID, irrespective of perspective (do not mint
perspective-specific source IDs for the same raw message);
each perspective has its own memory ID, interpretation, confidence and status.
Correction and forget affect only the selected perspective's memory lineage.
They never revoke the original source or sibling perspectives. Forget fences
replay of the deleted interpretation using its kind/content hash/source links,
without blocking other interpretations of that source. Original source records
remain available until explicit source revocation, even after their last memory
link is removed.

Explicit `/revoke-source` removes that source's links from every dependent
perspective and applicable identity namespace. A memory with no valid supporting
source is deleted and cannot be recalled. A memory with remaining valid sources
is re-evaluated using those sources: source count, confidence/importance, observed
time, source assessment, temporal fields, claim status and interpretation fields
(content, subject label and slot) cannot retain support from the revoked message.
New per-link support and interpretation snapshots are recorded in
`memory_source_support`; legacy links without source-specific metadata receive
conservative re-evaluation rather than fabricated historical support.
Re-evaluation is deterministic and makes no model call: missing per-source
scores become zero; unattributable legacy subject labels/slots are cleared.
Each surviving profile source must independently pass the role and polarity
boundary. Literal interpretation details found only in the revoked original
cause that interpretation to be discarded, rather than copied to an unrelated
remaining source. This uses bounded literal/source checks, not general semantic
entailment or automatic rewriting of interpretations.
The revocation response reports deleted IDs in `memoryIds`/`forgotten` and
surviving reassessed IDs in `reevaluatedMemoryIds`.
Account/chat generation remains shared, so a change may conservatively
invalidate other in-flight reads.

Revocation also invalidates dependent gestalt, cluster/summary and reflection
records along the raw-source → canonical-memory → derived-record chain. Derived
dependencies currently accept canonical memory IDs; derived-to-derived input is
rejected. Content-bearing derived data, embeddings, FTS rows,
request receipts and pending write payloads are cleared in the mutation path;
vector caches are cleared. The Node bridge clears working/resident channels and
live retained context objects as soon as raw revocation starts, and also when
source-status polling discovers a revoked source. The bridge tracks at most 64
live context handles; eviction scrubs the old view before dropping its handle,
and disposal clears all handles. Pending growth payloads and execution
references are cancelled on source invalidation. Late admission or growth
responses cannot restore the cleared content. A surviving memory enters context
only through a fresh read and fresh derived admission.
Optional indexes with unusable dependency columns are purged within the affected
scope. If scoped erasure itself is impossible, the entire mutation rolls back;
revocation is never acknowledged with unerased derived content.

The native Node conversation bridge remains `self` only and rejects explicit
nonself turn options, including `assistant` and `ai`, before recall or write
admission. Python/service nonself recall uses the scoped basic Store;
legacy resident coverage, growth, journal recovery, maintenance, association and
emotion expansion protocols remain self-only and reject unsupported requests.
Their default-self reads exclude nonself memories. The read-only graph retains
its existing default-self projection. No runtime flags or real configuration
were enabled.

An explicit correction whose non-null slot differs from the target's non-null
slot is a per-item rejection: `{"index": <original batch index>, "reason":
"cross-slot supersedes"}`. Other valid items commit and a leased journal commit
succeeds. The rejected item leaves its target unchanged. This follows the same
batch behavior as a conditional-source supersede rejection; an omitted slot
still inherits the target's slot.

## Reflection lifecycle

Reflection guidance lives in `memory_reflections` with dependency links in
`memory_reflection_refs`. It is never inserted into `memories`, `source_records`,
the canonical search indexes, growth evidence, or the fact writer. Every outward
reflection has `kind: "reflection"`, `evidence: false`, its own perspective and a
provenance record containing generator version, generation, source and memory
IDs, author-role/time references, and hashes of current canonical dependencies.
Source text is not copied into reflection provenance.

All reflection POST operations use the existing authenticated service policy and
require `accountScope`, `chatKey`, `expectedGeneration`, and optionally
`perspective` (default `self`):

| Route | Additional input | Result |
| --- | --- | --- |
| `/reflection/generate` | `subjectId`, 1–8 `memoryIds` | Candidate guidance with provenance |
| `/reflection/admit` | `reflectionId` | Admitted only after current same-view dependencies validate |
| `/reflection/revalidate` | `subjectIds`, 1–8 `reflectionIds` | Only currently admitted and valid `items` |
| `/reflection/correct` | `reflectionId`, bounded `content` | Retires the old row and creates a new candidate linked by `supersedes` |
| `/reflection/revoke` | `reflectionId` | Terminal revocation; clears guidance text |

The default generator is deterministic `source-discipline-v1`. It reflects on
checking sources, author roles, corrections and perspective boundaries. It makes
no new claim about the user and performs no model call. Generation does not
imply admission. Correction is explicit caller-supplied guidance and requires a
new admission; it never edits a user fact. Candidates require the generation in
which they were generated. Correction and explicit revocation advance the shared
scope generation to reject in-flight consumption; repeating a completed revoke
at the current generation does not advance it again.

An optional model backend now uses the same lifecycle. Only trusted host
configuration can select it; a generation request cannot select a vendor or
widen disclosure. Before calling an injected adapter, the Store requires a
vendor, purpose, exact data fields/scope and a complete budget. Missing or invalid
declarations fail closed. Durable, nonrefundable reservations enforce call,
character, token and cost limits across retries and Store restarts. No vendor
SDK or live adapter is included. The complete configuration, adapter contract
and provider-side enforcement obligations are in
[`REFLECTION-BACKEND.md`](REFLECTION-BACKEND.md).

Model output is stored only as sourced, unverified reflection candidate data,
with `generator: "model-reflection-v1"` and
`uncertainty: "model_inference_unverified"` in provenance and the outward
uncertainty field. Explicit admission does not make it a canonical fact, grant
identity authority or permit automatic permanent deletion. Corrections retain
the model provenance and uncertainty label and require a new admission.

Later pipeline/service recall includes only relevant admitted reflections in a
separate `reflections` field, matched through the recalled canonical memory IDs.
Each admission/read checks active, unarchived, undisputed, same-subject, same-view
dependencies and their current source fingerprints and roles. Canonical
correction, forget and source revocation invalidate dependent guidance inside the
mutation transaction. Same-generation provenance changes also prevent reuse.
Managed identity selection is captured and confirmed using the existing
monotonic identity binding, including A→B→A changes. Physical-account and per-view
source tombstones are checked as well as the canonical namespace's tombstones.
Revoked/superseded rows cannot be admitted again. Bounds are eight dependencies,
eight explicit validation IDs, 64 scanned recall candidates and four returned
guidance records by default (at most eight); truncation is reported.

The Node bridge validates returned reflection IDs again immediately before
rendering. Guidance has a separately labelled, bounded context block and never
enters canonical items, excerpts, channel facts, extraction or growth evidence.
Model guidance remains quoted candidate data with a fixed uncertainty and
authority label, even after admission. Missing or changed model labels or
declarations fail validation; revalidation cannot silently relabel model output
as rule guidance.
The native host refreshes retained reflection context before later consumption;
correction, revocation, stale generation, changed provenance, source invalidation,
request replacement and disposal discard obsolete guidance.

## Validation and open design choices

The original Task A tests use RAM SQLite or disposable temporary databases, a socket-free real
Handler dispatcher, synthetic Node transports, and a Node-to-Python stdin bridge.
They cover namespace/receipt/source isolation, old-schema migration, persistence,
the complete reflection lifecycle, source/role/correction races and separation
from facts. They do not certify model quality, production migration, actual host
authentication, or live services.

Historical Task A results below predate the optional backend change; they are
not the current change's suite totals. Commands were compared with runs taken
before that implementation:

| Command | Baseline | Final |
| --- | --- | --- |
| `python3 -m unittest discover -s tests -p "test_*.py"` | 684 tests, 43 errors | 710 tests, same 43 error IDs and exception texts, no assertion failures |
| `node --test tests/*.test.mjs` | 71 files, 55 passed / 16 failed | 73 files, 57 passed / same 16 failed files |

No new failures. The 43 Python errors are 40 sandbox socket errors and three
missing ONNX/setup errors. Existing Node failures include missing fixtures,
runtime/environment restrictions and previously failing fixtures. The new tests
pass separately: Python 26/26; Node 18/18 with `--test-isolation=none` to expose
individual cases. The concurrent write/forget regression passed 150 successive
runs after serializing scope metadata lookup on the shared Store connection.
Final logs are `/tmp/cmwm-h1-final-python.log`,
`/tmp/cmwm-h1-final-node.log` and `/tmp/cmwm-h1-final-reflection-e2e.log`.
No installs, external network calls, real databases/credentials/services or git
commits were used; test stores were in RAM or disposable temporary directories.

Remaining design questions:

- Which provider adapter, if any, should a deployment supply under the optional
  backend contract? The default stays rule-based; generation and admission are
  explicit operations, with no automatic scheduler. Provider behavior and model
  quality require separate validation before any real use.
- Should native dialogue and the older advanced protocols support nonself views?
  Their absent contracts currently cause a conservative self-only boundary.

Focused coverage for the owner decision lives in
`test_shared_source_perspectives.py`, `test_shared_source_derived.py`,
`test_shared_source_revocation.py` and `shared-source-context.test.mjs`.
The Node tests use synthetic transports, with no sockets or model calls, and
cover canonical raw identity, immediate context/channel clearing, remote revoke
discovery, admission races, surviving-source refresh and late growth responses.

`test_write_journal_process_recovery.py` covers revocation and journal recovery
with independent Python interpreters and real `SIGKILL`/restart barriers. It
queues writes in pending, processing and retry-wait states, revokes before
replay or while encoding is paused, and checks revocation after a durable commit
whose receipt has not reached the caller. Restarted workers use the real journal
claim/remember path with deterministic extraction. The fixtures use only temporary
state directories, pipe IPC and fixed synthetic vectors; they do not start a
network service or call a model. A non-revoked queued write proves the same
restart replay loop actually claims and stores work. Run this focused suite with
`cd tests && python3 -m unittest test_write_journal_process_recovery -v`.

These regressions check all four perspectives for recall/evidence leaks and
inspect canonical rows, source excerpts/original text, FTS, derived records,
request receipts, journal payloads/leases and vector caches after replay.
Erasure here means no retained source-derived content. Existing ID-only source
tombstones, audit events, terminal journal metadata and revoked reflection records
with empty guidance remain as lifecycle and replay fences.

## Historical Task A file inventory

Changed files:

- `README.md`
- `core/dialogue/MemoryContext.mjs`
- `core/memory/AssociationRecall.py`, `CognitiveSupport.py`, `DenseRecall.py`,
  `EmotionRecall.py`, `GrowthMemory.py`, `IdentityConstitution.py`,
  `MemoryGraphExport.py`, `MemoryOrganization.py`, `MemoryPipeline.py`,
  `MemoryRecall.mjs`, `MemoryStore.py`, `ResidentIdentity.py`,
  `ResidentSourceProof.py`, `SourceRevocation.py`, `TextIndex.py`, `WriteJournal.py`
- `platform/packages/dsh-social-bridge-plugin/native-context.mjs`
- `services/MemoryService.py`

New files:

- `core/memory/ReflectionMemory.py`
- `core/dialogue/ReflectionContext.mjs`
- `docs/PERSPECTIVES-REFLECTION.md`
- `tests/test_memory_perspectives.py` (12 tests)
- `tests/test_reflection_loop.py` (14 tests)
- `tests/memory-reflection.test.mjs` (17 tests)
- `tests/memory-reflection-e2e.test.mjs` (one actual cross-language lifecycle)
- `tests/reflection-store-fixture.py` (RAM-only, socket-free real dispatcher)

The repository's existing whitelist-style exclusions hide these eight new files
from ordinary `git status`/`git diff`. They are present in the workspace; no index
or exclusion configuration was changed. `ELARA-TODO.ref.md` was not modified.

## Shared-source owner decision files and validation

The new implementation helper is `core/memory/SourceReevaluation.py`; the four
focused test files are listed above. These five files are tracked in git
(force-added past the repository's blanket `.git/info/exclude` whitelist).

The focused Python tests cover all four views, independent interpretations and
local corrections/deletions, source contribution/snapshot migrations, weaker
surviving confidence, time/status/claims/affect reconstruction, literal residue
checks, disabled/orphan/broken FTS, summary/reflection invalidation, restart,
replay and atomic rollback. Scenario deletion checks distinguish local memory
forget from raw-session source revocation and retain independently backed facts.

The final Python command, run from `tests/`, was
`python3 -m unittest discover -p "test_*.py"`: 850 tests, the same 43 environment
errors as the 812-test baseline, zero assertion failures, and no new error IDs.
All 37 new focused Python cases pass separately; one additional scenario case
covers revocation of a session whose facts still have independent support.
Focused Node regressions pass 63/63, including all 10 new source/context cases.
The required `node --test tests/` fails directory resolution on this Node 24
environment in both baseline and final runs. The full file-glob fallback,
`node --test tests/*.test.mjs`, finishes with 79 file outcomes: 63 pass and 16
pre-existing environment/dependency failures, with no new failing files. The
isolated HEAD baseline reports 78 files, 61 pass and 17 fail; its additional
`memory-bridge.test.mjs` failure is absent from the final run and passes when
rerun alone with individual test reporting.
Baseline code was reconstructed in a disposable copy using unchanged HEAD
versions of modified files plus the pre-existing excluded support files, after
shared `/tmp` baseline filenames were found to have been overwritten by another
worktree. This worktree's isolated logs and exact failure-set comparison are
under `/tmp/cmwm-i1-owner-validation/` (`comparison.json`).
No network, model/API calls, installs, real credentials/databases or commits were
used; test databases were temporary or in memory.

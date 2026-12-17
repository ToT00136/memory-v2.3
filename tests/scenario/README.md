Offline scenario harness
========================

Run from any directory:

    python3 tests/scenario/run_scenarios.py --pack PRIVATE_PACK --cases PRIVATE_CASE_DIR --out PRIVATE_OUTPUT_DIR

The pack has `Cursor/*.md` and `Deepseek/*.md` exports with numbered
`### N. 👤 用户` / `### N. 🤖 助手` headings. Cases and outputs must be
outside the repository. The runner refuses repository destinations. It creates
fresh `/tmp/scenario-db-*` directories and removes them on completion. No models,
network clients or services are started. Python socket connections are blocked.
Node executes only local imports and JSON on stdin/stdout.

Cases are JSON arrays (or objects with a `cases` array):

    {"id":"synthetic-own","category":"extraction","sourceId":"<sha256>",
     "contains":"<expected content substring>","expected":true}

Supported input categories: extraction, boundary, correction (same presence
checks), recall (`query`, `contains`), consolidation (`contains`, exactly one
fact), privacy (whole-database scan). `sourceId` is optional for presence checks.
Stable IDs hash relative file path plus export ordinal; session IDs hash paths.
No paths or unredacted text are written to the repository. Case authors should
keep redacted excerpts and rationales alongside expectations. Metrics measure
case-level expected-hit detection, not token-level/global extraction quality.
Precision/recall is null where the labelled denominator is absent; negative-only
boundary sets do not estimate recall. Recall cases test expected retrieval AND
visibility in Node's rendered context. Every failure is reported; evaluated
failures do not change the zero exit status. Invalid input/tool execution can
raise an infrastructure error.

Real components
---------------

* Python `MemoryStore.remember`, lexical FTS/token retrieval, scopes, provenance,
  duplicate linking, `WriteJournal.enqueue/claim/finish` with commit lease fencing.
* `SourceAssessment.assess_source`: measured diagnostics on extracted candidates.
  It is not a general store admission gate; the production growth consumers use
  it separately. The harness does not run GrowthMemory or infer growth claims.
* `QueryPlanner.plan_query`, `MemoryPipeline.recall`, and its actual idle worker
  with `MemoryMaintenance`. Only automatic thread startup is suppressed so the
  runner can deterministically interrupt before restart and drive one worker pass.
* Node `FactExtraction.makeExtractionContract` provenance rebinding and
  `normalizeFactSlots`, and `MemoryRecall.renderMemoryContextDetails`.

Stubbed / omitted components
----------------------------

The deterministic Python rule extractor replaces the model. It recognizes a
small set of explicit self statements and file-edit constraints. One fixed
canonical phrase intentionally normalizes equivalent edit restrictions BEFORE
the real store deduplicates; a consolidation pass therefore demonstrates store
idempotence, not production semantic paraphrase resolution. It does not receive
case expectations. Its limits and false positives must be distinguished from
store defects. Assistant observations go through parsing and the Node contract,
but the importer and extractor exclude them from user writes before journaling
(the journal itself drops role). Source records explicitly retain user role.
This protects this harness; it does not prove an adversarial model cannot
misattribute an assistant fact elsewhere in the product.

The Node orchestrator/HTTP client, model extractor factory, dialogue lifecycle,
and service authentication are NOT exercised. This is an in-process integration
evaluation with real Node contract/rendering seams, not an HTTP or full chat
UI test. Each turn is submitted individually to respect journal limits. The
extractor sees the whole redacted turn; the journal/source record retains a
bounded first excerpt with truncation metadata. Large exports may lose source
support beyond that excerpt. Timestamps use explicit turn time, otherwise file
metadata; naive export dates are interpreted as UTC (timezone is not specified
by the format). Unknown times are marked rather than invented from mtime.

There is no embedder and no downloaded BGE/ONNX model; the real store's
embedder-absent fallback runs. Reranking is explicitly disabled. All sessions use
one account/chat scope, matching a single user across later sessions; distinct
source IDs preserve session provenance. Concurrent replay uses the same scope
for maximum duplicate overlap, checks all extracted sessions against sequential
import, and compares both facts and source-link counts. The journal enqueue and
claim pair share its reentrant store lock; fact writes run outside that pair.

Restart checks preserve fact IDs and recover a durable pending tidy operation.
Deletion uses independent SQLite backups. Revoking a session erases every chosen
raw source and its links; memories with independent support may survive.
Forgetting the subject deletes its self-perspective memories while preserving
the raw originals and their revocation status. Both paths check source links,
FTS orphans, foreign keys, removed fact IDs via exact-content recall, and journal
payload scrubbing. They do not prove forensic erasure of freed SQLite pages.

Redaction runs before extraction, journaling, cases and reporting. It masks
labelled password/token values, common API key prefixes, emails and phone
patterns. Full detected spans AND extracted labelled password values are checked
against SQL dump and database/WAL bytes before cleanup. Originals exist only in
memory for this audit. This is a bounded pattern redactor, not universal secret
detection. Never paste private reproduction text into repository tests.

Focused synthetic checks:

    python3 -m unittest discover -s tests -p test_scenario_harness.py

They need no private pack. Node-dependent integration skips when Node is absent;
redactor/parser tests still run. Evaluation failures remain observable even when
the smoke test passes; the smoke test checks stable ingestion/lifecycle/privacy
invariants and valid output JSON, not perfect product recall quality.

The four reserved lifecycle IDs (`restart-idle-tidy`,
`parallel-session-overlap`, `revoke_session`, `forget_subject`) may be declared
in case JSON for provenance/documentation. Their fixed checks always run once,
even without declarations. Their expected fields are descriptive, not an
alternate executable assertion language.

Metadata-backed exports use strictly increasing heading ordinals rather than
Markdown fence nesting: exported tool payloads can themselves contain unmatched
fences. Repeated/reset heading ordinals inside examples are ignored. Without
export count metadata, fenced/detail payloads are masked. The runner reports
declared-versus-observed totals and mismatching session counts; it does not
invent missing turns or silently treat declared counts as successfully imported.

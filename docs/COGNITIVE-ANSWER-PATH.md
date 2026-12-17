# Cognitive answer context (Task B)

This extends the existing optional self-domain gestalt and inertia mechanisms.
Their configuration defaults remain disabled. No canonical schema, confidence,
source count, or memory content is changed by answer admission.
The service also leaves both features disabled when their settings are absent.

The owner policy keeps **both features off by default**, including exported Node
defaults, omitted configuration, and a Python Store opened without cognitive
settings. Enabling one does not enable the other. Gestalt completions are
speculative: both the containing derivation and each carried field are labelled
`status='hypothesis'`, `derived=true`, `evidence=false`. Older auxiliary rows gain
the same field labels when projected, without rewriting the original memories.
Completions remain in auxiliary tables and never fill canonical memory columns.
Inertia changes decay/ranking only; recall signals cannot raise fact confidence
or veto a correction or source revocation.

The checked-in configs in `tests/fixtures/cognitive-owner-policy/` are test inputs:

| Config | Gestalt | Inertia |
| --- | --- | --- |
| `gestalt-only.json` | on | off |
| `inertia-only.json` | off | on |
| `joint.json` | on | on |

`test_cognitive_owner_policy.py` creates a synthetic baseline Store, closes it,
and copies it into separate temporary state directories before applying these
configs. It compares complete canonical rows before/after cognitive operations
and verifies the original database file stays unchanged. The inertia-only and
joint cases check decay/ranking, unchanged stored and recalled confidence, and
correction/revocation despite accumulated inertia. The joint case also verifies
that a speculative repair stays separate while inertia is active.
`cognitive-owner-policy.test.mjs` uses the same config matrix with isolated
temporary config/state copies and synthetic transport to check defaults,
independent route activation, and speculative answer rendering.

Run these focused checks from the repository root:

```sh
(cd tests && PYTHONPATH=.. python3 -m unittest test_cognitive_owner_policy)
node --test tests/cognitive-owner-policy.test.mjs
```

These tests use temporary databases and synthetic inputs, with no model or API
calls. The test configs do not select or modify any real service configuration.

`MemoryRecall.mjs`, also exported by the plugin's `memory-bridge.mjs`, now awaits
gestalt completion for at most four rendered current memories. Only existing
carried time/slot fields can be rendered. Repairs occupy a separate
`derived / hypothesis` block, explicitly distinguished from user facts and user
wording. The block names the seed and donor memories and their source IDs/roles.
It uses at most 600 additional characters within the existing context cap;
complete provenance and labels must fit or that repair is omitted. Repairs never
become ordinary facts, evidence, working-memory channel entries, or extraction
inputs. Unfilled gaps remain unfilled.

Normal recall and inertia reinforcement make separate decisions. Normal recall
keeps its existing scope, relevance, history and archive rules, including support
for incomplete legacy source references. Unknown authorship alone does not remove
a memory from those results. Revoked or structurally invalid sources cannot
support either decision; a memory needs at least one usable scoped reference.

`MemoryInertia.reinforcement_admission` checks the current scope, perspective,
claim/status and complete persisted source records before any signal is counted,
including the first recall. Every usable linked source must have a known role.
Unknown, omitted or legacy NULL roles (and references without source records)
keep the memory in `inertiaAdmission.state='pending-review'`, with
`allowed=false` and `reason='unknown_source_role'` in recall/revalidation results.
Recording such a signal returns a pending-review rejection without changing
counters, contexts, memory content or stored roles. Roles are never inferred from
the current speaker. Mixed known/unknown support also stays pending review.
Known user, assistant, third-party and system roles retain their existing signal
semantics; known authorship alone does not authorize factual restatement.
Loading an existing inertia ledger repeats admission, and its basis includes
source authorship, so a same-generation role downgrade cannot retain a decay
benefit. Ledger rows with the older, unbound basis supply no decay benefit until
a fresh eligible signal replaces that basis. Pending review is computed from
persisted provenance, survives reopening,
and does not introduce a new canonical claim state or automatic role promotion.

With inertia enabled, every candidate that could enter factual answer context
(including the first recall and continuity fallback) needs fresh
public-restatement admission before rendering or reinforcement. Recall
and assistant-output counts cannot supply permission. Admission requires a current
canonical claim with explicit persisted `role='user'` support, assessed using the
existing bounded source assessor and an exact ordinary-event fallback. Quoted,
conditional, questioned, uncertain, assistant-only, and unknown-role sources do
not supply permission. Current user corrections/retractions are passed with their
subject IDs so they can suppress an old claim before asynchronous extraction
commits. Every gestalt dependency must pass the same gate when inertia is enabled.
User-supported memories can pass on their first recall with an empty inertia
ledger. Background recall/output signals require a current observation explicitly
marked `role='user'`; missing and unknown roles earn no reinforcement.
The core recording API leaves every signal pending review when any current
supporting source has missing/unknown authorship, including mixed known/unknown
support and self-output signals. Existing ledger rows with such support contribute
no decay benefit. All supporting authorship must be known for bookkeeping;
assistant-only memories still fail public admission. Self-output remains a
non-positive signal and never adds context novelty.

Source assessment inherits past scope (`以前`, `之前`, `过去`, `曾经`, and the
other recognized past cues) across ordinary commas. An independent `我` clause
after `但是`, `可是`, `不过`, `然而`, or `但` clears the inherited scope, with
Chinese/ASCII commas or no comma: `以前我喜欢狗，但是我喜欢猫` supports
`我喜欢猫`, while `我喜欢狗` remains ineligible as an unqualified/current claim.
The reset applies only forward; the earlier clause keeps its historical scope.
The contrast clause's own qualifier still applies, so `但是我以前喜欢猫` does
not support a current cat preference. `test_nl_memory_boundaries.py` covers these
cases, retained historical summaries, and ordinary-comma inheritance. Node's
`MemoryArbiter.mjs` shares the contrast boundaries for conditional correction
authority; `conditional-correction.test.mjs` exercises both arbitration paths
with synthetic responses and verifies that a restated condition stays fenced.
Profile past-time eligibility remains the Python assessor's responsibility.

`MemoryInertia.public_admission` is read-only and returns reference-only decisions
with a `memoryBasis`. `MemoryGestalt` returns `derived=true`, `evidence=false`,
`status='hypothesis'`, provenance, and a `basis`. These tokens bind canonical
dependencies and source records, including authorship, original text, and time
metadata. Corrections, source revocation, deletion, generation changes, or changed
dependency snapshots invalidate previous references.

Raw sources are shared across perspectives; canonical memories and their
interpretations are independent. Explicit raw-source revocation unlinks all
dependent memories, re-evaluates those with other valid sources, and invalidates
the raw-source → canonical-memory → gestalt/cluster/summary/reflection chain.
Derived records accept canonical memory dependencies only. Derived text and
content-bearing provenance are erased, rather than merely hidden by recall
filters. A correction or deletion in one perspective affects only its own
memory lineage and derived dependents; it never revokes the shared raw source.
See [the perspective/source contract](PERSPECTIVES-REFLECTION.md).

The authenticated service exposes `/inertia/admit` and `/gestalt/revalidate`
(also `/v1/…` aliases), guarded by the existing account/chat/member/managed-identity
checks. Gestalt revalidation can also renew the rendered base facts through the
existing canonical validator, so gestalt enabled by itself cannot restore a
deleted seed from cached context text.

Both native pre-step and request-retry hooks retire the active memory slot and
the previous admission message list before awaiting `revalidateCognition`. A
changed admission clears the cached answer material; a donor-only change can
remove the hypothesis while preserving independently valid base facts. Failed,
superseded, revoked, or disposed requests cannot restore their old context.
Growth and resident context continue using their existing validators and slot.
Source invalidation also clears live retained bridge context, source excerpts,
extraction observations, reflection/growth bases and working-memory channels
immediately. Source-status discovery of an external revoke takes the same path.
Epoch checks after asynchronous admission and growth validation prevent late
responses from repopulating these caches.

Other bounds of the answer path:

- Legacy unknown-role sources, disputed/superseded claims (even a historical
  request), and originals over 4,000 characters do not authorize factual answer
  context. Ordinary recall can still return memories permitted by its own rules.
- Support and pending-correction checks are bounded heuristics, not general
  semantic entailment or recognition of arbitrary paraphrases.
- The four-repair/600-character limits are conservative host budgets. No free
  text reconstruction or automatic promotion to canonical facts is introduced.

Offline coverage lives in `test_inertia_public_admission.py`,
`test_gestalt_context.py`, `test_cognitive_answer_routes.py`,
`cognitive-public-gate.test.mjs`, and `cognitive-answer-path.test.mjs`.
The latter uses `cognitive_answer_fixture.py`: real RAM Store, Pipeline and
authenticated Handler, connected to Node over stdio and exercised through the
actual native hook code and context slot helpers. It opens no sockets and uses
no real data, model, credentials, or service instance. Existing cognitive seam
tests now reflect foreground repair consumption before background recall signals.
These tests verify context construction and retirement, not live model adoption
or real host answer quality.

Owner-policy validation (2026-11-03): all 8 new Python and 8 new Node cases pass.
The focused Python cognitive regression run passes 51 cases; all four focused
Node cognitive test files pass. From `tests/`, the required
`python3 -m unittest discover -p "test_*.py"` ran 820 tests versus 812 before the
change, with the same 43 error identities and exception signatures. These include
40 socket permission errors and three missing-model/setup errors.

The required `node --test tests/` fails before discovery on this runtime with
`Cannot find module '.../tests'`, both before and after the change. The full
`node --test tests/*.test.mjs` fallback reports 79 file outcomes (63 passing,
16 failing), versus 78 (62 passing, the same 16 failing files) before the change.
Existing missing-fixture, runtime and timeout failures remain; no new failing
file was introduced. No failure was skipped or reclassified as passing.

Owner-decision regressions in `test_inertia_public_admission.py` and
`cognitive-answer-path.test.mjs` cover first recall before any ledger entry,
unknown/omitted/NULL roles, visible pending review, legacy references, mixed
support, revocation and malformed sources, invalid scope/status, role changes,
and a valid first reinforcement. All use RAM or disposable SQLite and synthetic
offline transports. Full-suite environment failures must be compared with a run
before the change; missing models, blocked sockets and absent Node dependencies
are not passing checks.

Owner-decision validation on this checkout: the full Python discovery run from
`tests/` ran 825 tests (812 before the change), with zero assertion failures and
the same 43 environment errors; error identities and exception signatures match.
`node --test tests/` fails before discovery here with the same directory
`MODULE_NOT_FOUND` as the baseline. The explicit fallback
`node --test tests/*.test.mjs` ran 78 files: 62 passed and the same 16 failed,
with unchanged failure identities/signatures. The change adds 13 Python test
methods and four Node integration tests. No network, installs, real model/API
calls, credentials, real databases or commits were used.

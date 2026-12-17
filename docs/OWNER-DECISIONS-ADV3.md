# Owner decision: tester round 3

The implementation keeps one OS-held service owner per resolved state directory,
with a clear contention error and OS release after shutdown or process death.
Plain Store processes can share the database. Perspective schema initialization
checks existing objects first; necessary migrations acquire `BEGIN IMMEDIATE`,
retry busy locks within a 15-second deadline, recheck the schema and commit or
roll back atomically. Reopening current stores does not recreate indexes or
triggers.
Concurrent stress also exposed starvation while acquiring the preflight writer
after schema initialization had succeeded. Remember preflight and final commit
now retry only writer admission within a 60-second deadline each. No transaction
body or encoding is replayed; unrelated database errors propagate immediately.

Chinese conditional, counterfactual and concessive markers now include 万一、
倘若、要不是、假使、即使、哪怕、如若、要是…的话 and related forms. The Python
source assessor and Node arbiter reject their use as authority to supersede an
existing memory. Sixteen shared fixture repros exercise both languages and the
journal-to-Store path. `MemoryPolicy.mjs` contains configuration defaults, with no
conditional grammar to change.

Historical event-date repair no longer runs on Store open. The report API and
CLI default to dry-run and list affected IDs with before/after values. Applying
requires `apply=True` or CLI `--apply`; repairs are atomic and idempotent. See
[EVENT-DATE-REPAIR.md](EVENT-DATE-REPAIR.md) for usage.

Gestalt and inertia remain off by default. First public recall admission requires
current user support and does not depend on prior reinforcement. Any missing or
unknown supporting authorship keeps every reinforcement signal pending review;
public admission still independently checks user evidence. See
[COGNITIVE-ANSWER-PATH.md](COGNITIVE-ANSWER-PATH.md).

## Test fixture adjustments

- Historical date tests that expected automatic changes on reopen now assert
  unchanged dates, then call explicit apply. Their old expectations contradicted
  the owner's no-repair-on-open decision.
- Cognitive fixtures that deliberately expect reinforcement now declare
  `role: 'user'`. Their omitted roles contradicted the owner's unknown-role
  restriction. Separate negative tests cover missing and explicit unknown roles.
- `adversarial3.H_MultiProcess` excludes the worker's `READY` startup marker from
  its committed-request set. It previously required this nonrequest token to
  exist in `requests`, making successful opens fail the receipt invariant. All
  actual request IDs and integrity/duplicate checks remain checked; H2 already
  consumes its startup markers separately.

## Validation scope

All work uses synthetic observations and temporary/in-memory SQLite stores,
without network requests, model/API calls, installs, real credentials or commits.
The baseline full Python discovery ran 812 tests with 43 environment errors;
the expanded Node run had 63 passing and 16 failing files out of 79. Python
errors include blocked sockets and absent local model assets. Node baseline
failures include absent fixture assets/interpreters and a runtime assertion.

| Check | Baseline | Final |
| --- | --- | --- |
| Full Python discovery, from `tests/` | 812 tests, 43 errors | 836 tests, the same 43 errors |
| Expanded Node test files | 63 pass / 16 fail, 79 files | 63 pass / 16 fail, identical failing files |
| Focused owner regressions | — | 120 Python tests pass, including all 11 adversarial3 tests and both SIGKILL cases |
| Focused Node regressions | — | 54 cases pass, including adversarial3 IDs and conditional/cognitive boundaries |

Failure names were compared against baseline: no new failures. Added coverage
includes schema/open idempotency, lock contention and bounded retries, preserving
single encoding and durable receipts, source/observation authorship, default-off
settings, first admission, explicit date repair/reporting/rollback and Chinese
conditional repros. `git diff --check` passes. Fully green broad suites remain
unverified because the existing environment failures persist.

Final logs are `/tmp/cmwm-final-python.log`,
`/tmp/cmwm-final-node-expanded.log`, `/tmp/cmwm-final-focused.log` and
`/tmp/cmwm-final-focused-node.log`; baseline logs have the `cmwm-baseline-` prefix.

`node --test tests/` was attempted before and after; this Node 24 installation
rejects the directory argument with `MODULE_NOT_FOUND`. The full file-based
fallback is `node --test tests/*.test.mjs tests/adversarial*/*.test.mjs`.

New implementation/test/documentation files are tracked in git (force-added
past the repository's `.git/info/exclude` whitelist): `core/memory/EventDateRepair.py`,
`scripts/repair-event-dates.py`, `tests/test_schema_open_concurrency.py`,
`docs/EVENT-DATE-REPAIR.md`, this report, and the supplied
`tests/adversarial3/test_adv3.py` and `tests/adversarial3/adv3-ids.test.mjs`.

## Schedule acceptance audit

The owner decision is that a scheduler must never report a falsy rejection after
accepting, retaining or enqueueing the requested work. Acceptance describes this
call, not eventual execution or commit. Disabled/stopped calls can reject a new
generation while older accepted work remains untouched.

Searching Python and JS (`.py`, `.js`, `.mjs`, `.cjs`) under `core/`, `services/`
and `platform/`, excluding dependencies in `node_modules/`, found exactly two
definitions named `schedule`: `MemoryPipeline.schedule` and the private
`ReceiptCorrelation.#schedule`. The related extraction/recovery schedulers and
write-journal/growth admission paths were audited as well. Service `/remember`
uses `MemoryPipeline.schedule`; native dialogue completion uses `scheduleExtract`.
Neither wrapper changes their acceptance result. External DSH schedule tools
are dependencies, not local scheduler implementations.

| Implementation and path | Outcome |
| --- | --- |
| `MemoryPipeline.schedule`: new queue entry | `True` |
| Queued/running duplicate, including newer/older generation coalescing | Truthy `"deferred"`; latest generation retained, no duplicate entry |
| Queue full | `"deferred"`; pending/recovery protected and pumped as capacity opens |
| Cooldown with unfinished pending work | `"deferred"`; latest generation retained for a later trigger |
| Disabled, shutdown before admission (including lock race), cooldown without pending work | `False`; this call retains/updates nothing |
| Queue infrastructure failure after pending/recovery retention | `"deferred"`; later trigger/restart can retry |
| Exception after enqueue, merge or retention, including trim/persistence/logger/startup failure | Preserve `True`/`"deferred"`; never convert acceptance into rejection |
| Recall busy or store/maintenance lock failure after admission | Initial acceptance stays truthy; worker waits or retains unfinished work |
| `scheduleExtract`: local enqueue or queued/running duplicate at the same source epoch/generation, including duplicate at capacity | `true`; duplicate does not add another task |
| Same batch after source invalidation or a new generation | New task admitted independently; an obsolete worker cannot claim or clear its ownership |
| Local queue full for a new request | `false`; no task/active-ID retained |
| Journal nonterminal job already admitted, including retry/foreground-busy recovery | `true`; retain job and request recovery |
| Journal admission missing/unavailable | `true`; local asynchronous admission retry accepted, even if storage later rejects it |
| Journal terminal status or explicit capacity/rejection status | `false`; no new extraction scheduled |
| Disabled/disposed, invalid input/snapshot, stale source, write-policy or legacy-length veto | `false`; no extraction accepted |
| Local task preparation exception before enqueue | `false`; no phantom active request ID |
| Notification exception after local enqueue or journal-job retention | `true`; accepted work remains retained |
| `scheduleRecovery`: timer created, earlier timer retained, or replacement fails with old timer still active | `true` |
| Recovery timer disposed, or creation fails with no existing timer | `false` |
| `ReceiptCorrelation.#schedule`: expiry timer created or old timer retained after replacement failure | `true` |
| Receipt timer disabled, no batches, or creation failure without an old timer | `false` |
| Either timer's `unref` throws after creation | `true`; timer was already accepted |
| `GrowthEvidence.callStarted`: duplicate execution | `null` before participation enqueue; no extra task |

The Python worker-start helper clears a failed thread handle so a later
accepted call, including dedup/full-queue admission, can retry startup. Timer
replacement creates the new timer before cancelling the previous one, so a
creation failure cannot leave a cleared handle masquerading as accepted work.
Callbacks check timer identity, so a superseded callback cannot erase the active
replacement, even if cancellation fails. Internal extraction request keys include
source epoch and generation; public batch/request IDs are unchanged.
The existing generation fences, bounded retry/cooldown policies and queue limits
are preserved.

`WriteJournal.enqueue` is a durable transaction returning structured statuses,
not a scheduling Boolean. Pending/processing/retry duplicates return the same
job; stale, revoked, sensitive and capacity cases explicitly return ignored or
cancelled status; transaction/lock exceptions do not claim an enqueue. Node's
`GrowthEvidence.task` returns a promise for the eventual result. Its disabled,
invalid, full-queue, cancelled and execution-failure results remain failures;
changing them to success would conceal their actual completion outcome.
Likewise `recover`/`drain` report progress/completion, not admission.

Persistence remains best effort: an accepted task can live only in RAM after a
disk failure. A failed worker start or exhausted maintenance retry can still
require a later trigger/restart. Truthy acceptance does not promise successful
execution, crash durability, or that `drain` empties every retained pending scope.

Focused regressions are in `tests/test_idle_tidy_persistence.py`
(`ScheduleContractTests`) and `tests/memory-recovery-fixtures.test.mjs`, with the
existing active-dedup expectation updated in `tests/memory-bridge.test.mjs`.
Direct temporary-SQLite journal capacity, duplicate and lock-admission cases are
in `tests/test_write_journal.py`.
They use temporary snapshots, deterministic worker/transport stubs and synthetic
inputs, covering dedup, capacity, shutdown races, busy/lock deferral and
exceptions before/after acceptance without network, installs, real models/APIs
or credentials. No files under `visualization/memory-graph/` were changed.

Scheduling audit validation (2026-11-03): 21 Python and 26 Node regressions were
added. Focused Python scheduling/persistence/journal/maintenance suites pass
90/90; the Node recovery/admission fixture passes 35/35. Related Node bridge,
identity and source-context checks also pass.

| Full-suite check | Before | After |
| --- | --- | --- |
| From `tests/`: `python3 -m unittest discover -p "test_*.py"` | 952 tests, 43 errors | 973 tests, identical 43 errors |
| `node --test tests/` | Directory `MODULE_NOT_FOUND` | Same Node 24 directory-resolution failure |
| `node --test tests/*.test.mjs tests/adversarial3/*.test.mjs` | 65 passing / 16 failing files | Identical 65 passing / 16 failing files |

Failure names were compared: no additions or removals. Existing environment
gaps include blocked loopback sockets, absent model assets, missing Node
dependencies (including `@deepseek-ai/dsh-llm` and `htmlparser2`), unavailable
fixture interpreters and process-fixture failures. They were not installed or
worked around. The baseline was also reproduced with original scheduler/test
sources in an isolated temporary copy. `git diff --check` passes. The resulting files were committed and are tracked.

Audit logs use the worktree-specific `/tmp/cmwm-j5-schedule-` prefix:
`baseline-python.log`, `baseline-node.log`, `final-python.log`, `final-node.log`,
`final-node-directory.log` and `comparison.json` (failure-set comparison).

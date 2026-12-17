# Optional reflection backend

Reflection defaults to the existing `source-discipline-v1` rule generator. An
omitted configuration, or `{"backend": "rules"}`, never calls a backend, even if
an adapter object has been injected. Selecting `backend: "model"` enables the
pluggable path only when its disclosure and budget contract validates. A missing
declaration or adapter produces a clear error; it does not silently fall back to
rules.

No vendor SDK, credentials or real-call adapter is included. Offline tests use
rules, synthetic source data and a FAKE backend. This verifies the local flow,
not model quality or a provider's billing behavior.

## Trusted configuration

The Python entry points are
`MemoryStore(path, reflection=config, reflection_backend=adapter)` and
`MemoryApplication(root, reflection_backend=adapter)`. The service reads the
configuration from `memory.reflection` when opening its Store. Adapter injection
is a host operation; request bodies cannot override backend selection, vendor,
purpose, disclosure or budget. Construction itself makes no backend call.

All model declarations are required. This example contains synthetic identifiers
and deliberately uses an in-memory Store:

```python
from core.memory.MemoryStore import MemoryStore

config = {
    "backend": "model",
    "vendor": "synthetic-fake",
    "purpose": "Review source discipline for synthetic memories.",
    "dataSent": {
        "scope": {
            "accountScope": "a" * 64,
            "chatKey": "wechat:private:991234",
            "subjectId": "b" * 64,
            "perspective": "self",
        },
        "fields": ["memoryId", "sourceIds", "content", "sourceReferences", "basis"],
    },
    "budget": {
        "maxCalls": 3,
        "maxChars": 20000,
        "maxTokens": 16000,
        "maxCost": 0.12,
        "maxInputChars": 4000,
        "maxOutputChars": 800,
        "maxOutputTokens": 300,
        "maxCallCost": 0.04,
        "currency": "USD",
    },
}
# fake_backend is a caller-supplied offline test adapter implementing generate().
store = MemoryStore(":memory:", reflection=config, reflection_backend=fake_backend)
```

`dataSent.scope` declares one exact account, chat, subject and perspective. Calls
outside it are refused. `fields` is a nonempty subset of `memoryId`, `sourceIds`,
`content`, `sourceReferences` and `basis`; `memoryId` and `sourceIds` are mandatory.
Only configured fields are copied into the adapter's memory payloads.
`sourceReferences` contains source IDs, author roles and observation times.
Immutable raw source text is not an allowed disclosure field. Selecting `content`
does disclose the stored canonical memory text, which is separate from the raw
source record. Scope, vendor, purpose and enforcement limits are always adapter
request metadata.

Before reserving a call, the Store checks current source-backed memories in the
declared subject and perspective, generation and identity binding. It rechecks
them after the adapter returns. A stale, revoked, corrected, archived or disputed
dependency cannot support a new candidate.

## Adapter contract

An adapter implements synchronous `generate(request)` and receives plain data,
without Store, identity, canonical-write or deletion interfaces:

```text
{
  vendor, purpose,
  scope: {accountScope, chatKey, subjectId, perspective},
  memories: [{memoryId, sourceIds, ...only configured optional fields}],
  limits: {
    maxInputChars, maxInputTokens, maxOutputChars, maxOutputTokens,
    maxCost, currency
  }
}
```

The adapter must enforce the supplied limits with the provider before making
any real call, including maximum output tokens and per-call cost. The wrapper
cannot undo an external charge after an adapter violates this contract. A future
provider adapter must also account for its own prompt framing and provider token
accounting within these limits.

The response has exactly these keys; extra action, identity, fact or deletion
fields are rejected:

```text
{
  content: bounded nonempty string,
  memoryIds: [all sent memory IDs, unique],
  sourceIds: [all sent source IDs, unique],
  uncertainty: "model_inference_unverified",
  usage: {inputTokens: integer, outputTokens: integer, cost: number or decimal string}
}
```

The memory and source ID sets must exactly match those sent, so the backend
cannot invent or substitute sources. Input tokens and cost must be nonnegative;
output tokens must be positive. Reported usage must fit the reserved limits.
Malformed, unsourced, over-limit or sensitive output is rejected and no
reflection candidate is created. Adapter exceptions and invalid output stop
further calls for that disclosure contract, including after a Store restart.

## Budget enforcement

Every budget field in the example is mandatory. `maxCalls`, `maxChars` and
`maxTokens` are aggregate nonnegative integer caps. `maxCost` is the aggregate
finite nonnegative monetary cap. `maxInputChars`, `maxOutputChars`,
`maxOutputTokens` and `maxCallCost` bound each call. Input characters and output
tokens must be positive integers; output characters must be in `1..800`.
`maxCallCost` must be finite, nonnegative and no greater than `maxCost`.
Booleans do not count as numbers. `currency` is an explicit uppercase currency
label of 3–12 characters. Zero aggregate limits can disable calls.

Before adapter execution, an SQLite transaction commits a worst-case reservation
to `reflection_backend_usage` and `reflection_backend_reservations`:

| Resource | Reserved amount per call |
| --- | --- |
| Calls | 1 |
| Characters | Length of the full canonical JSON request plus `maxOutputChars` |
| Tokens | Conservative input UTF-8 byte bound plus `maxOutputTokens` |
| Cost | `maxCallCost`, in the declared currency |

The input token bound includes the limit metadata in the request itself. The
complete serialized request must also fit `maxInputChars`. The reservation must
fit every remaining aggregate cap before the backend can run. Equality with a
cap is allowed; a reservation that would exceed a cap is refused. No Store lock
or SQLite transaction remains held while the adapter executes.

Reservations are durable and nonrefundable. Exceptions, rejected responses,
changed dependencies, identity changes and process restarts do not return call,
character, token or cost allowances. Valid smaller usage does not refund the
worst-case reservation. This conservatively bounds subsequent calls without
trusting reported usage to replenish the budget.

Usage is keyed by vendor, purpose, declared scope/fields and currency. Changing
budget numbers does not reset usage or clear a stopped contract. Reopening the
same database retains the ledger. Changing the actual vendor, purpose or
disclosure creates a distinct contract; it requires a corresponding trusted host
configuration change.

## Candidate authority and remaining limits

Valid model output is stored only in `memory_reflections` as a candidate with
current dependency provenance. It has `generator: "model-reflection-v1"`,
`origin: "model_reflection"`, and the fixed
`uncertainty: "model_inference_unverified"` label. Model metadata records vendor,
purpose and a configuration digest. The outward reflection repeats the
uncertainty label. Corrections retain model provenance and uncertainty.

Generation does not imply admission. Explicit admission and each later read
revalidate dependencies; a correction creates a replacement candidate requiring
new admission. Even admitted text stays quoted, uncertain candidate data in a
separate bounded Node context block. It never enters canonical facts, evidence,
extraction or growth inputs. It cannot override core identity, turn inference
into fact, or request automatic permanent deletion. Backend output is not routed
to mutation operations. Ordinary explicit correction/revocation controls remain
part of the existing [reflection lifecycle](PERSPECTIVES-REFLECTION.md).

The local checks validate structure, provenance, limits and authority boundaries;
they do not establish the truth of model prose. Only fake adapters have been
exercised. No live provider adapter, provider-side token/cost enforcement,
credentials, production configuration or model quality has been validated.

## Offline validation for this change

The new tests cover every required declaration, each aggregate and per-call
limit, exact decimal cost arithmetic, disclosure scope and field selection,
fake output validation, candidate admission and uncertainty labels, canonical
and identity boundaries, concurrent reservations, source/identity races, and
restart persistence. The real socket-free Python dispatcher reaches Node
context through both the rule generator and the fake model adapter. Corrections
and revocations retain source data and cannot promote guidance into facts.

There are 33 new Python tests and six new Node cases; all pass. Full suites were
compared with the pre-change runs on 2026-11-03:

| Command | Before | After |
| --- | --- | --- |
| `cd tests && python3 -m unittest discover -p "test_*.py"` | 812 tests, 43 errors | 845 tests, same 43 error IDs, no assertion failures |
| `node --test tests/` | Directory resolution fails | Same directory resolution failure |
| `node --test tests/*.test.mjs` | 78 files, 62 pass / 16 fail | Same 78 files and same 16 failed files |

The existing environment failures include unavailable sandbox sockets, missing
local model setup, and Node dependency/runtime failures such as unavailable
`@deepseek-ai/dsh-llm` and `htmlparser2`. New focused tests use only fake adapters,
synthetic sources, RAM SQLite or disposable databases. No installs, real model
calls, vendor SDK imports, real credentials or commits were used.

New files are `core/memory/ReflectionBackend.py`,
`tests/test_reflection_backend_contract.py`, `tests/test_reflection_model.py`
and this document. The repository's pre-existing whitelist exclusions hide
these files from ordinary `git status` and `git diff`; they remain present in
the workspace. The index and exclusion configuration were not changed.

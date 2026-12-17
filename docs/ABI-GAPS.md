# Memory ABI v0.1: conformance gaps

Date: 2026-10-28. This file distinguishes observed native gaps from unsupported operations and from external-format mapping gaps. No production behavior was changed.

| ID | ABI clause / capability | P0 observation | Classification | Native status |
|---|---|---|---|---|
| G-01 | I2 universal source completeness | A memory written with `sourceRecords=[]` is accepted, revalidates with `hasEvidence=false`, and yields no evidence excerpt (P0-R09). | Original universal I2 cannot be MUST for all native records. ABI keeps evidence integrity for excerpts that exist; universal completeness is SHOULD. | Partial |
| G-02 | I3 every write increments generation | Ordinary writes and same-content confirmation both returned generation 0 (P0-R01/R02). | Strict +1-per-write rule is not native behavior; SHOULD/GAP. Request-cache and stale-revalidate subclauses remain separately testable. | Partial |
| G-03 | I3 recall expected-generation fence | Native `MemoryStore.recall(expectedGeneration=999)` returned a current fact; `revalidate` rejected the same stale revision (P0-R05). | Do not claim every recall is revision-fenced. | Partial |
| G-04 | I5 export/import non-resurrection | Native export/import methods absent; `/export` and `/import` return 404 (P0-R12/H04/H05). Same-source replay is denied after forget, but a new source can restate the same content (P0-R11). | No native round-trip or global content tombstone claim. Source-ID revocation is not content-wide prohibition. | Unsupported / partial |
| G-05 | I6 general budget honesty | `MemoryStore.recall(limit=1)` returned one item without a budget flag despite nine eligible facts (P0-R06). Association scan does mark the MAX_SCAN boundary (P0-R08). | MUST scoped only to association scan boundary; generic recall truncation remains SHOULD/GAP. | Partial |
| G-06 | `capabilities` endpoint | No native method; HTTP `/capabilities` returns 404 (P0-R12/H06). | An ABI adapter needs to synthesize a declaration from tested support; never imply it is a native route. | Unsupported natively |
| G-07 | Mem0 scope translation | Ordinary exported Mem0 records document memory IDs/text and may contain `user_id`, `agent_id`, `run_id`, `metadata`; these do not alone encode this ABI's account + chat + subject triple. | Explicit caller-supplied bindings are required. Never infer chat/account from `user_id`. | External mapping gap |
| G-08 | Mem0 source evidence | A memory text is not proof of a source excerpt, source ID, observed offset, or truncation boundary. | Do not convert exported `memory` text into SourceRecord evidence. Only map separately supplied provenance; otherwise I2 unsupported. | External mapping gap |
| G-09 | Mem0 revision and tombstone | Export/get-all format does not certify this ABI's expectedGeneration fence or scoped non-resurrection tombstones. A history DELETE event is not proof of those semantics. | Mark I3 revision fencing and I5 non-resurrection unsupported unless independently supplied and tested. | External mapping gap |
| G-10 | Mem0 API/version identity | OSS REST and hosted Platform APIs differ; checked official GitHub documentation links point to moving `main`, not a locked commit. | This is a documented-format adapter probe, not a run against a live Mem0 instance and not a version-pinned conformance claim. | Evidence limitation |

## External references used for the format map

- Mem0 OSS REST docs explicitly separate OSS endpoints from hosted Platform `/v1/` endpoints: [OSS REST API](https://github.com/mem0ai/mem0/blob/main/docs/open-source/features/rest-api.mdx).
- The SDK documents `get_all`/`getAll`, history, and client-specific response shapes: [Mem0 Node client](https://github.com/mem0ai/mem0/blob/main/skills/mem0/client/node.md).
- Mem0 describes bulk `get_all` separately from structured exports with a caller-provided schema: [Exporting memories](https://github.com/mem0ai/mem0/blob/main/docs/cookbooks/essentials/exporting-memories.mdx).
- Hosted Platform has separate filters and export endpoints; these are not assumed to exist in OSS: [Platform API reference](https://github.com/mem0ai/mem0/blob/main/skills/mem0/references/api-reference.md).

## Unmeasured

No external Mem0 process was installed or run. No multi-process concurrent-write schedule, crash/restart schedule, export/import round trip, or unbounded recall-volume test was executed. These remain unsupported/unmeasured, not passes.

## Executed artifacts

Reference: output/reference-level3.json has fourteen descriptive passes and four strict gaps/unsupported invariants, level 0. Mem0: output/mem0-mapping.json maps one of four field sets with explicit binding; runtime operations remain unsupported. Source linkage proves stored excerpt association, not semantic entailment of an arbitrary paraphrase; offsets are caller-declared. Native migration fidelity is unmeasured.

## G-03 / G-05 correction — 2026-10-28

The table above records the initial P0 snapshot; the following status supersedes G-03/G-05 only.

| Gap | Current status | Evidence | Remaining boundary |
|---|---|---|---|
| G-03 | Resolved for explicitly supplied expectedGeneration in native recall | T1/T2 and simulated T6; real HTTP pipeline fallback test T4 | Direct HTTP body field is still not forwarded; HTTP/pipeline files are unchanged. I3a write increments remain G-02 and are not repaired. |
| G-05 | Resolved for native final return-limit clipping | T3 exact fit=false, limit+1=true; T5 empty=false | budgetStage=store_return_limit does not certify upstream FTS/vector or pipeline truncation. |

I3a=GAP (ordinary writes still do not increment generation); I3b native optional fence=PASS; existing pipeline internal fence path=PASS under labelled fault injection; external HTTP expectedGeneration=not forwarded. No other GAP row is closed.

Consistency re-run: I1/I4/I6 PASS; I2/I3 GAP; I5 UNSUPPORTED; level=0. Unsupported is distinct from failure and from pass.

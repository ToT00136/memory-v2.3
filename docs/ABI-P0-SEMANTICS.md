# Memory ABI P0: observed semantics

Date: 2026-10-28. Current repository implementation, Python 3.13, lexical store, fixed clock, synthetic scope only.
Probe: tests/conformance/probes/p0_semantics.py.
Full native/HTTP observations: tests/conformance/output/p0-observations.json; console output: p0-raw.log.
This document records observations, not required behavior.

| Operation | Question | Observed result | Evidence |
|---|---|---|---|
| remember | Replay the same requestId | Same response and ID, one row. A changed but valid payload using the same requestId in the same generation also returns the cached response. | P0-R01; MemoryStore.py:574-584 |
| remember | Same content, fresh requestId/source | stored=0; same active memory ID; a new source record is attached. | P0-R02; MemoryStore.py:657-673 |
| remember | One invalid kind in a batch | ValueError; fact-row count remains 1; transaction is closed after the exception. | P0-R03 |
| recall | Valid foreign account/chat/subject in native store | Empty items for each boundary. A traced candidate SELECT contains account, chat and subject predicates before ranking. | P0-R04, P0-SQL; MemoryStore.py:762-794 |
| recall | HTTP scope denied | Foreign active account: HTTP 403 account_scope_mismatch. Non-allowlisted chat: 403 chat_not_whitelisted. Different valid subject in an allowed scope: 200 with empty items. | P0-H01/H02/H03 |
| recall | Stale generation | Native recall with expectedGeneration=999 returns a fact at generation 0; revalidate returns stale=true, items=[]. | P0-R05; MemoryStore.py:224-266,741-812 |
| remember | Does every write increment generation? | Initial write and new-source duplicate both return generation 0. | P0-R01/R02/R05 |
| recall | Truncated result flag | Nine eligible facts at limit12; limit1 returns one without budgetExhausted. | P0-R06 |
| association | Scan budget flag | rowsRead=scanned=128, budgetExhausted=true at MAX_SCAN=128. | P0-R08; AssociationRecall.py:167-235 |
| association | Persist derived facts? | Expansion returns existing record IDs; fact-row count before/after unchanged. | P0-R07 |
| remember/evidence | Can a fact lack a SourceRecord excerpt? | Accepted. Revalidate reports hasEvidence=false; evidence returns empty items. | P0-R09 |
| evidence | Excerpt and offsets | Returns the stored source text, sourceStart=10, sourceLength=100 and linked memoryIds. | P0-R15 |
| source record | Update an existing source identity | A second write with changed text leaves the first source text and offsets intact. | P0-R16 |
| forget | Soft/hard delete and recall | Memory row physically absent; deleted ID absent from recall; memory and source tombstones created. | P0-R10; MemoryStore.py:846-901 |
| forget | Same-source replay | Old cached request becomes stale after deletion. Fresh request with revoked source stores zero facts and reports revoked source. A new source can reassert the same content. | P0-R11 |
| forget | Repeat deletion / missing ID | forgotten=0 but generation advances; two absent-ID deletions yield generations 3 and 4. Thus forget is not response/revision-idempotent. | P0-R11/R13 |
| export/import | Native migration and resurrection | No native export/import methods; HTTP /export and /import return 404 not_found. A native export/import replay could not be executed because the operations do not exist. | P0-R12, P0-H04/H05 |
| export/import | Association/time/emotion round-trip fidelity | Native migration is unsupported; no round-trip fidelity was measured. This is not a PASS. | P0-R12, P0-H04/H05 |
| capabilities | Native capability discovery | Method absent; HTTP /capabilities returns 404 not_found. | P0-R12, P0-H06 |
| all | Are all operations idempotent / reads replayable? | Same-request replay is generation-conditional; fresh-source dedup changes provenance; forget changes revision even when nothing is deleted. Two native reads are byte-equal only in this fixed-clock, unchanged-database probe. | P0-R01/R02/R11/R13 |
| validation | Native invalid requests | Invalid account, limit13 and missing write expectedGeneration raise ValueError with field-specific messages. | P0-R14 |

Scope of evidence: the SQL trace demonstrates the lexical candidate prefilter path exercised here. It does not certify every backend or prove all concurrent schedules. No external memory system was executed.

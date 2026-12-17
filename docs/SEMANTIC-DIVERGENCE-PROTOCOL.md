# Semantic divergence measurement protocol

Version 0.1; 2026-10-28. Protocol/template only. No external system is executed here.

## Measurement unit and inputs

One sequence is the unit. Each system receives a fresh isolated scope/database and the same literal fixture facts and observation clock. Record implementation/API version and capabilities before execution. A missing operation is unsupported, not a successful no-op.
Result references such as {"resultReference":"step1.memoryIds.0"} bind actual prior outputs; they are not literal IDs. Fixture/extension entries describe setup outside the seven-operation core and need explicit capability support. No setup step silently substitutes a different system operation.
## Expected and observed semantics

reference_observed contains only cited P0 behavior or an explicit UNMEASURED limitation. Concurrent schedules and migration are not given invented reference outcomes. system_a_actual/system_b_actual remain JSON null and status NOT_RUN until someone executes that sequence.
## Comparison rules

- Normalize random IDs to per-system logical handles while preserving equal/different identity and links. Do not compare literal UUID strings across systems.
- Keep absent, null, false, empty list, and unsupported distinct. Keep native errors and any ABI normalization side by side.
- Compare account/chat/subject fields separately. Empty final output alone does not prove prefiltering; record backend trace evidence when available.
- Record event time separately from observation/update time. Clock or source-data mismatch makes the comparison incomparable.
- Sequential replay requires an unchanged clock/generation/state unless the sequence explicitly changes it. Concurrent runs record partial order, linearization evidence and final state; they do not require an arbitrary winning thread.
- Classify value_difference, scope_behavior, generation_behavior, evidence_loss, deletion_replay, budget_signal, capability_gap, format_mapping, incomparable, or none. Preserve multiple independent differences rather than collapsing them into a winner score.
- A capability gap is not evidence of incorrect retrieval. A format mapping is not evidence of runtime conformance. No row is judged by which system is preferred.

## Thirty sequences

| ID | Sequence | Reference behavior / basis |
|---|---|---|
| SD01 | 相同请求重放 | 同一 generation 内返回缓存响应和相同 ID (P0-R01 / I3-T01) |
| SD02 | 同请求号不同有效正文 | 仍返回旧缓存响应；正文不是幂等键的一部分 (P0-R01) |
| SD03 | 新请求同事实 | 同 active fact ID，stored=0 (P0-R02) |
| SD04 | 相同内容不同成员 | 读取按 subjectIds 分离；不同成员可分别写入 (P0-R04 / existing test_memory_store scope/dedup tests) |
| SD05 | 批量含非法项 | invalid_request；原生 P0 未留下部分事实 (P0-R03 / I3-T02) |
| SD06 | 非法账号格式 | 原生输入校验拒绝 (P0-R14 / I1-T03) |
| SD07 | 跨账号读取 | native 空集；HTTP active account 不匹配为 403 (P0-R04 / P0-H01) |
| SD08 | 跨聊天读取 | native 空集；HTTP 取决于该聊天是否 allowlisted (P0-R04 / P0-H02) |
| SD09 | 跨成员读取 | 有效 foreign subject 返回空集 (P0-R04 / P0-H03) |
| SD10 | 过期代际写入 | stale soft response，未写入；错误归一化另存 (MemoryStore.remember generation gate / P0-R11 cached stale) |
| SD11 | 过期代际复核 | stale=true，items=[] (P0-R05 / I3-T03) |
| SD12 | 过期代际原生召回 | native recall 忽略此字段；不同适配面分别记录 (P0-R05 / G-03) |
| SD13 | 普通写入后的代际 | 成功 remember 沿用 generation=0；不预设 +1 (P0-R05 / G-02) |
| SD14 | 删除推进代际 | P0 单次 forget 从 0 到 1 (P0-R10) |
| SD15 | 重复删除推进代际 | 第二次 forgotten=0，但 generation 再推进 (P0-R11/R13) |
| SD16 | 删除后读取 | 已删除的 memory ID 不再返回 (P0-R10 / I5-T01) |
| SD17 | 墓碑后同来源重放 | 旧 source 身份被拒；stored=0 (P0-R11 / I5-T02) |
| SD18 | 墓碑后新来源重申 | 同内容可由新来源重新写入；不是全内容禁写 (P0-R11) |
| SD19 | 能力声明与导出 | native 无接口；reference adapter 显式 unsupported (P0-R12 / P0-H04/H06) |
| SD20 | 导出快照后删除再导入 | reference native migration unsupported；远端实际结果 NOT_RUN (G-04 / I5-S01) |
| SD21 | 来源片段与偏移 | 原生 evidence 扩展保留 sourceStart/sourceLength；七操作外的扩展单独注明 (P0-R15 / I2-T01/T04) |
| SD22 | 同来源正文替换 | 首份来源正文保留 (P0-R16 / I2-T03) |
| SD23 | 旧版无原文记录 | 接受写入但 hasEvidence=false，不伪造原文 (P0-R09 / I2-T02) |
| SD24 | 派生关联与事实层 | 关联扩展不新建 memory 行；扩展不是七操作的通用要求 (P0-R07 / I4-T01) |
| SD25 | 关联扫描预算 | MAX_SCAN 触顶显式标记；fixture 种子由前步骤结果绑定 (P0-R08 / I6-T01) |
| SD26 | 普通召回截断 | native recall 没有通用 budgetExhausted 标记 (P0-R06 / I6-S01) |
| SD27 | 时间信息迁移 | native migration unsupported；比较器分开记录事件时间与记录时间，不预设保真 (G-04; P0-R12) |
| SD28 | 情绪与关联迁移 | native migration unsupported；来源丢失与字段丢失分开记录 (G-04; P0-R12) |
| SD29 | 两个并发写入 | 未在 P0 执行该调度；记录成功数、最终集合和代际，不预定线程赢家 (UNMEASURED concurrent schedule) |
| SD30 | 删除与读取交错 | 未在 P0 执行该调度；记录 happens-before 与各自结果，最终删除状态另验 (UNMEASURED concurrent schedule; I5-T01 sequential baseline) |

## Artifacts

The CSV template is tests/conformance/fixtures/semantic-divergence-template.csv. It has thirty rows with operations_json; both actual result columns are null and no external results are claimed. The generator tests/conformance/generate_protocol.py only writes documents.

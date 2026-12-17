# Managed coverage 双绑定协议与交接（R2 主线开发集成）

当前主线补记（2026-10-30）：固定 R2 已经父级转交 Terra 静态／纯内存有界复审通过，并由唯一共享写入者在 ab2b7a3（含 runtime-contract-v2）之后实际合入。主线实跑 8/8 残留、19/19 绑定、12/12 Node、52/52 来源，分别列示不累加。下文“只写独立目录、没有写主树”是候选制作阶段历史；本次状态不等于真实 SDK、adapter/provider、跨进程、宿主或生产验收，真实配置仍关闭。runtime 的 MMTR、观测状态、有效零条及 rendered/injected 证据界限继续有效；依赖 2 PASS/5 FAIL、0 安装未重跑或美化。


基线为冻结主树最终 commit `12c4ad65148fd6138cfc20c27fe35d4f9f4b5f98`。本候选只写独立目录，按 joint-integration-manifest-r1.json 逐文件核验并复制 324 个源码文件。主树 Git 查询返回 Permission denied，未重试或通过其他方式读取主树 Git 元数据；源码基线由固定清单及每文件 SHA256 绑定。没有写主树、生产或 3D，没有安装或配置真实身份/producer/凭据，没有数据库文件、socket、rename、清理、浏览器或模型操作。

## 协议

原 `/working-set` / `/v1/working-set` 请求保持 `coverageMode: resident_profile_v1`、原 needKey 和参数。原 coverage.version=1、scopeBinding、literal_profile_v3、bounded_literal_active_records 和有限来源语法不变。新增字段：

- 冷 `/recall`：`readIdentity`、`residentBindings[needKey]`。
- 热 coverage：`physicalScopeBinding`、`identityBinding`、`admission`；admission 与同一快照的冷绑定采用同一格式。
- binding：`{version:2, needKey, physicalScopeBinding, identityBinding, managed, storeEpoch, revision}`。全部摘要为小写 64-hex；managed 为 boolean，只有四个既有 needKey。

physicalScopeBinding = SHA256(UTF8(JSON(["resident_scope_v2", physicalAccount, chat, sortedUniqueSubjects, needKey])))。
identityBinding = SHA256(UTF8(JSON(["resident_identity_v2", physicalAccount, chat, namespace, logicalInstance, hostOwnerId, canonicalIdentityRevision, lifecycle, providerSelectionRevision])))；unmanaged 用 ["resident_identity_v2",physicalAccount,chat,"unmanaged"]。序列化无空白、ensure_ascii=False；对象按 key 排序，数组顺序固定。身份摘要不是授权，也不公开原始 owner/namespace。

admission.revision 对同一 bounded literal snapshot 的事实元数据、来源、物理/namespace generation 及身份快照作摘要。热响应 coverage.revision 保留原有正文证明摘要含义；客户端检查它的格式，并另外精确比对 admission.revision。Store epoch 是进程内随机值，重启不能沿用。没有新增持久表、revision 字段或普通写入 generation 语义。

## 受信宿主契约

原 `trusted_identity.resolve(account,chat,action)` 授权与 owner 校验仍由 IdentityConstitution 执行。managed provider 新增 `selection_revision(account=...,chat=...) -> nonnegative int`：每次选择或相关策略变化（含 A→B→A）必须与选择状态原子地更新这个单调 token。读取前后核对 token，SQLite 同快照读取 namespace、实例、owner、revision/lifecycle、generation；提交后再开新读取复核，data_version/本地 total_changes 变化拒绝旧证明。只比较 logicalId 不能检测 ABA，因此没有该接口的 managed provider 返回 trusted_identity_snapshot_required；不能静默降格 unmanaged。原请求 owner、namespace、revision、managed 字段都不会成为 provider 的授权参数。

冷 Store recall 的 guard 保留初始身份；MemoryPipeline 和服务最终组装后重新读取绑定、比较 readIdentity，并核对返回的事实正文/类型/槽位/主体仍是该 namespace 中的当前行。这样 rerank、evidence 或后续阶段不能把 A 结果改贴为 B。legacy Pipeline 的 live-ID 与 generation 读取也改为宿主解析后的 scope。

native `ctx.get('trustedResidentAuthority')` 是显式代码注入的既有 residency adapter 入口，默认未配置；adapter 必须通过受信宿主或现有认证通道重新读取 `/working-set`，遵守 signal。`authorityTransport` 是测试/受信代码注入接口，默认仍走原 local bearer HTTP；HTTP 请求或 JSON 配置不能注入函数。内存 WeakSet 标记只区分本进程受信返回路径，不能防任意受信同进程代码伪造，也不是密码学授权。

## 消费和失效

WorkingMemory 只从受信返回路径保存带有效 binding 的候选；同 generation 的 identity/epoch/revision 变化同样清除旧 scope。旧 admission、无绑定或普通 JSON copy 不能保留 resident 文本。热读取必须同时通过原来源/预算/正文检查以及 physical/identity/admission/epoch/revision 比对；缺失、变动、异常会清除整个临时 scope（含省略句引用），去掉旧 context/continuity payload 后走冷召回。冷被拒则返回空。

每个 chat 的请求序号拒绝迟到 A 结果覆盖后来的 B。冷、热绑定视图都登记到既有最终重验流程；首次 pre-step 注入也先重验。两处 native hook 复用 `renewInstructionSlot`：等待权威读取前，先退役有效 session slot、上次和本次 messages 中的宿主 slot；失败保留空，成功且适用性通过后才重新同步。退役的是实际有效 surface 和 inbox admission，不删除 append-only 历史日志。证明只表示读取当时的状态，不承诺未来租约。

## 文件边界

本线修改 Store、IdentityConstitution.read_guard、MemoryPipeline、MemoryService、MemoryRecall、WorkingMemory、native-context、prompt-context；新增 ResidentIdentity.py、ResidentBinding.mjs、两个纯内存测试及本文档。没有修改 SourceAssessment.py、ResidentSourceProof.py、执行证据 producer、权限配置或另一线的依赖/3D/交接文档。原 docs/INTEGRATION-HANDOFF.md 原样保留，统一合并时应以本文补充其 managed 热路径说明。

## r2：身份 schema 损坏不得降格

r1 commit e1d6dd6e6ec834d45eecf8576bd863ff4ebb53d1 被 Terra 拒绝。修复前已纯内存复现：unmanaged 物理账号先写 Rust 合成 fact，之后迁移并配置 managed 实例；去掉 provider 时原本拒绝，仅 DROP identity_schema、保留 identity_instances 后却返回旧物理 fact，coverage.complete=true、admission.managed=false；精确恢复标记后又拒绝。复现证据在交付目录 downgrade-repro-v1.json。

r2 的生产代码只修改 IdentityConstitution.installed() 的安装状态判断。不存在策略标记不能直接等同于全新 unmanaged：主 schema 存在名称或所属表以 identity_ 开头的保留对象时，必须具备本版全部五张必需表和所需列，并且唯一版本/策略摘要匹配；否则抛出既有 IdentityDenied(identity_policy_unavailable)。TEMP 中的身份保留对象可能遮蔽主 schema，明确拒绝。没有保留对象的真正全新 store 继续返回 False；完整策略下未配置管理实例的 scope 也仍兼容 unmanaged。

ResidentIdentity.capture、常规 scope/read guard、冷 Store/Pipeline/Handler、coverage、消费及最终重验共用这个判断，不能独立退回旧物理 scope。损坏时不创建 unmanaged admission，HTTP Handler 返回 403，客户端按原有机制清除候选及已注入 slot，冷召回被拒则保持空。migrate 也不自动覆盖残留 schema。新修复不删除旧物理事实，不新增持久表，不改变双绑定/选择 revision/墓碑和原熔断语义。恢复必须提供精确有效策略；恢复标记本身不补充缺失 provider，只有合成受信 provider 恢复后才重新按 managed namespace 读取，旧物理 Rust 不进入 Go 的 managed 认识。

明确边界：这是对当前主/TEMP schema 可观察身份管理残留的防降格检查，不是身份历史追踪系统。如果备份把全部相关 schema/历史一起移除，且没有可用的外部可信记录，本补丁不能保证识别其曾经受管，不能把“当前没有残留”当成“从未管理”的历史证明。没有为此新增持久表或外部权限绑定。

r2 实际检查：新残留专项 Python 8/8；原双绑定 Python 19/19；原有限来源契约 Python 52/52；Node 12/12（原 10 个保留，新增损坏下缓存 unmanaged admission/实际 session 与两份 messages 清除、精确恢复仍隔离物理 fact、迟到物理结果不复活）。均为 RAM SQLite、合成 provider/受信假传输，无真实 socket/文件数据库。恢复测试将一次重复的冷拒绝检查直接送入真实 Handler，避免把本任务混同于既有三次失败熔断的 30 秒等待；没有修改运行时熔断阈值或旧断言。

## r1 历史验证与共同限制

- 新 Python RAM：19/19。覆盖稳定冷/热绑定、同代 A→B、伪造请求权威、provider 缺失/畸形/无版本 token、ABA 和读中/冷阶段后切换、revision/冻结/退休/删除、双 scope 墓碑、只读 generation floor、同代新增/纠正/来源截断、epoch 重载、本地读中源变动、真实 Handler 的认证/冷/热契约。
- 原有限来源契约：52/52，原断言未修改。
- Node RAM/pipe：10/10。真实 Python RAM Store + MemoryPipeline + Handler、实际 WorkingMemory/Recall、两处 hook 共用的实际 renewal helper，使用合成 session 和 fake authenticated transport；无 HTTP socket。覆盖稳定 managed 冷后热、同代切换、安全回退、旧 admission 清理、epoch、缺 provider 空结果、迟到结果、unmanaged、session 与两份 messages 的成功/失败清理。
- 为隔离绑定协议测试，fake cold transport 使用显式合成语言标签 `Rust Go Python` 并走 legacy Handler，另有真实 v4 Pipeline 合成测试；不把它声称为自然问题理解、模型质量、真实 SDK/native 宿主运行验证。

完整旧组与真实文件持久重启、HTTP socket、rename、清理、浏览器仍沿用既有拒项，本轮未重试。旧 resolve-only provider 与无绑定 resident 正例需要迁移到本协议，未修改旧断言求通过、未声称完整旧组已通过。身份、producer 和 residency 的真实配置均未启用，Terra 独立复审及父任务统一合入尚未完成。

诊断中一次 CIM 只读进程查询也被拒绝（无法从客户端访问 CIM 资源），未重试或换接口读取；挂起的本线测试通过原执行 session 的 Ctrl-C 结束。该诊断拒绝不影响源码交付。

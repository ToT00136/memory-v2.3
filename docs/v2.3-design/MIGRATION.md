> **当前默认值校正（2026-11-05）**：本页下文的 P3 是初始迁移计划，不是当前实现状态。
> v2 scope 在 normalize_policy 中将三种本地规则缺省设为开启；低层/legacy Store 后端仍缺省不构造。
> inferred 候选默认不返回，需 includeInferences。随仓示例现显式给出三个开关和双视角读取授权。
> 本轮没有把真实 third-person 数据改成 self、没有导入真实库，也没有翻转 legacy 默认。


# 渐进迁移：从 WeChatAgent / DSH 树抽出通用记忆模块

> 这是实施路线设计，本次只交付文档，没有搬迁文件、修改参考仓库、运行数据库迁移或接入真实提供方。目标边界见 [ARCHITECTURE.md](ARCHITECTURE.md)，协议见 [PUBLIC-API.md](PUBLIC-API.md)。每阶段独立验收，不以一次重写为前提。

## 1. 已核实的起点

| 当前耦合或既有能力 | 迁移处理 |
|---|---|
| [MemoryService.py](../../services/MemoryService.py) 读取 `config/wechatagent.json`、`state/weflow/active-account.json` | 注入通用配置与 scope policy；微信账号读取搬到兼容 adapter |
| [policy()](../../services/MemoryService.py) 校验微信 chatKey、当前账号、白名单与 memory 开关 | 保留 legacy policy 实现；新增通用 policy，不能简单删除校验而开放所有请求 |
| [authorize()](../../services/MemoryService.py) 已强制 Bearer | 继承认证，逐步换成独立 scoped credentials；不引入匿名本机调用或可选 token |
| `/remember` 等与对应 `/v1/*` 已存在；另有 working-set、evidence、source-status、growth、identity、writes、reflection 等 | 冻结已存在 wire 契约与错误语义；稳定六操作和实验控制面分别管理 |
| [wechatagent.example.json](../../platform/config/wechatagent.example.json) 使用 `dsh.provider`、`dsh.model`；旧版宿主启动器 依赖桌面 DSH 路径 | 对话提供方依赖从 Core 启动链移出，DSH 暂留宿主兼容接入 |
| `platform/packages/dsh-social-bridge-plugin` 和 `platform/components/qq-bridge` | 拆分宿主编排、通道接入与记忆客户端职责；微信 Hook/WeFlow、QQ OneBot 成为可选样例 |
| `MemoryStore`、`MemoryPipeline`、`SourceRevocation`、`WriteJournal`、`StoreFileLock`、文本/向量索引 | 优先复用现有算法、事务与恢复协议；包搬迁不顺带改写召回算法 |
| `MemoryGraphService`、可视化和认知关联图并存 | 作为独立消费者继续工作；它们不是系统级 AST 依赖图 |
| 当前 Gestalt / Inertia 要显式 `enabled: true`；Reflection 通过配置和注入后端运行 | 目标产品改为三者 DEFAULT ON；必须做配置迁移和可观察行为验收，不能只改文案 |

范围限定为已审阅模块与关键配置；“尚缺系统 AST 图”不等于整个仓库没有任何语法处理代码。DSH 当前传输协议须在实现阶段单独核实，不能据名称假设它是 OpenAI-compatible 服务。

## 2. 迁移必须守住的约束

1. 每个 scope 只有一个认知写入权威。影子服务只能读隔离快照；禁止旧新服务同时写一套 SQLite，或向两个数据库做无协调双写。
2. 旧 `/v1/*` 与无前缀别名的请求、响应、限制、幂等、generation 和删除语义保持。通用 scope、新错误封装和 AST 契约通过 `/v2/*` 引入。
3. 迁移保留 provenance、原来源 ID、主体、perspective、纠正链、tombstone 与审计关联。不能把来源丢失的旧记录补写成“用户已确认”。
4. 记忆、AST 证据和模型输出始终不是工具授权。Memory Bearer、执行证明与 provider secret 三者独立。
5. 目标默认是 **Gestalt、Inertia、Reflection 全开，各自可关闭**；已有显式关闭设置保留。远程反思仍须独立外发许可与预算。
6. AST 先独立索引、影子查询，再有限参与代码检索；不批量把仓库文件改造成认知事实，不用向量库替代结构图。
7. 每阶段都有可运行产物、验证门禁和回滚路径；未通过门禁只阻止该阶段扩展，不要求其他独立能力一并停工。

## 3. 分阶段交付

### P0：冻结基线与迁移清单

**产物**：现有 API 契约清单、配置有效值快照、数据清点与兼容样本。记录账号/chat/主体/perspective、活动与归档记忆数、来源数、纠正链、撤销记录、写作业状态、索引版本和实际启用能力。不将正文、token、密钥放进迁移报告。

选择小型脱敏 fixture 覆盖正常写入、generation 冲突、重复 requestId、forget 纠正链、跨视角读取、独立多来源撤销、source-status 和 optional features 的既有行为。对请求冻结的是语义，不是线程调度时间等偶然值。清点桥和 UI 对 Store、数据库及内部路径的直接依赖。

**门禁**：能说明每个 legacy 调用由谁发起、在哪个 scope、由谁授权；能够恢复一份一致备份并重放撤销记录。建立只读的认知检索基线与结构检索测试仓库。

**回滚**：本阶段不改变线上行为，保留基线产物即可。

### P1：在原树中建立可替换边界

**产物**：配置读取、`ScopePolicy`、身份验证、数据目录、来源提供者与后台调度的接口边界。继续使用原 `MemoryStore` 和 `MemoryPipeline`，先将 `MemoryService` 当成薄 transport adapter。

legacy 实现继续读取微信账号和白名单；通用实现使用凭证绑定的 scope 注册表。两者按明确入口或部署配置选择，不能凭请求体自称模式切换。把 `root` 的多重含义拆为配置目录、数据目录和受管资源目录。注入现有 ReflectionBackend 扩展点，禁止在 Core 构造时发现宿主账号或启动 DSH。

**门禁**：legacy fixture 等价通过；Core 的领域模块不新增微信/QQ/DSH import；API 仍强制认证。路径依赖先列清单、逐处切断，不用大规模全局替换掩盖运行依赖。

**回滚**：切回原配置/provider 实现；尚不改变数据所有者和库格式。

### P2：抽出可独立运行的包

**产物**：目标发布结构如下，表示未来职责划分，不要求本次创建目录。

```text
memory-core/          认知领域、Store、来源与撤销、检索端口
memory-service/       HTTP、鉴权、通用scope、配置、作业调度
memory-sdk-python/    六项稳定操作和版本化类型
memory-sdk-js/        同契约客户端
plugins/ast/          独立结构索引，尚未接入默认检索
services/model-router/ 提供方路由，可单独部署
adapters/             微信、QQ等接入包
examples/             最小宿主与通道样例
```

先用旧 import 路径的兼容 facade 转发到抽出的包，再逐调用方迁移，最后在明确的大版本移除 facade。包名、Python/JS 混合边界可沿现有代码组织逐步处理，不要求一轮把所有 `.mjs` 翻写为 Python。

`MEMORY_DATA_DIR` 等通用配置替换通道目录假设。保留单实例锁、SQLite 事务、WriteJournal 租约与恢复路径；Journal 是写作业机制，不等于可以替代所有安全审计。移出 IM、DSH、可视化和 Router 的强制启动依赖。

**门禁**：干净环境不安装 DSH、微信/QQ、Router、AST 和模型凭证，也能先通过 legacy 兼容 HTTP 面完成六项记忆操作；通用 v2 在下一阶段交付。embedding 不可用时可显式 lexical 降级，不能失败后偷偷请求外部模型。

**回滚**：切回兼容 facade 与旧发布包；数据格式暂不做破坏性改动。依赖图和打包检查确保没有隐含桌面组件。

### P3：通用 v2 与默认三开策略

**产物**：v2 scope、scoped credentials、稳定 SDK、证据生命周期与撤销栅栏；三认知能力的配置规范化和真实本地反思后端。新契约详见 [PUBLIC-API.md](PUBLIC-API.md)。

将 v1 ingress 映射到明确登记的 scope，保留旧 route handler 的 wire 行为；v2 使用通用字段。现有忘记和撤源语义分别保留：forget 删除相应记忆解释与纠正链、阻止其重放，原始来源可仍支持其他视角；revoke-source 撤去来源资格并重估全部相关依赖。旧 `forget` 没有强制 expectedGeneration，不能在旧路径无预告加成必填。

| 配置输入 | 迁入目标策略的有效值 | 说明 |
|---|---|---|
| 全新 scope，无三个能力字段 | 三者 `enabled: true` | 产品默认值 |
| 旧 scope，对应字段缺失 | 对应能力 `enabled: true` | 与当前缺省关闭的明确行为变化，写入迁移报告 |
| 任一能力显式 `enabled: false` | 该能力保持关闭 | 尊重现有明确配置；不是把缺省值冻结为关闭 |
| 任一能力显式 `enabled: true` | 保持开启 | 仍适用来源与授权边界 |
| 值类型非法、配置无法解析 | 拒绝激活该 scope 的新配置 | 不以配置错误暗中扩大功能或外发权限 |

外层 `memory.enabled=false` 继续有效；三个能力缺省改为开启不解除已有总开关，安全撤销与删除入口按 v2 契约独立保留。

默认 Reflection 使用版本化本地规则，检查来源失效、矛盾、期限、工作集和 AST 引用不一致，真实生成待审候选；无远程凭证仍能运行。缺少规则后端属于该阶段验收失败，不用空实现冒充 default on。Gestalt 的补全与 Reflection 的候选分存并带 provenance；Inertia 不把助手复述当新证据，不覆盖用户修正。远程提供方只在 disclosure grant、允许来源、目的和预算均满足时调用。

按 scope 灰度激活目标策略，记录配置 revision 和 before/after 有效值。灰度是发布节奏，不能将目标缺省重新定义成 opt-in。旧 wire 协议保持不代表运行策略永不变化；对迁入目标版本的 scope 明示新默认，并提供独立关闭能力。关闭时推进 `policyRevision` 与 scope 的 `memoryGeneration`、使工作集缓存失效、取消未开始任务，在途结果提交前再校验，禁止关闭后悄悄准入旧候选。

**门禁**：默认全开且无网络时实际产生合理候选；关闭各项后对应生成/加权/准入停止；未经审批候选不进入 verified 工作集。越权 scope、未知映射、重复幂等键不同 payload 均被拒绝。关停生成能力后，v2 的安全删除、撤源和来源状态查询仍可用。

**回滚**：以新的策略 revision 恢复该 scope 的先前有效策略与流量选择，`memoryGeneration`、`revocationEpoch` 均不得倒退；暂停 worker，先处理在途写入，再使相关缓存失效。不回滚 tombstone 或已生效的安全撤销；回滚默认策略不等于还原被删除正文。

### P4：接入项目内 Model Router

**产物**：provider profiles、模型别名映射、OpenAI Chat Completions / Anthropic Messages ingress 与 egress、路由层密钥注入、受约束 failover。见 [PROVIDER-ROUTER.md](PROVIDER-ROUTER.md)。

先把宿主的 DSH 调用包成独立兼容 adapter，保留已有调用路径并测清协议；然后把选定宿主迁到本地 Router。`dsh.provider`、`dsh.model` 只作为导入 profile 的迁移输入，不成为新 Core 字段。禁止读取或改写用户桌面 CLI 的全局配置，禁止从宿主登录状态提取凭据。

把通道收发留在 adapter，把对话/任务编排留在宿主，把 remember/recall 留在 SDK。Router 不自动记住所有聊天，不代理执行工具。Reflection 可选择 Router，但本地反思不因此依赖 Router 启动。

**门禁**：两个协议的最小互操作、流式工具参数、错误与取消通过契约测试；部分流失败不拼接另一模型；跨提供方候选逐一检查外发许可。Core 数据库、日志和响应中不存在 provider secret。

**回滚**：宿主按 profile revision 切回旧 DSH adapter 或已有模型客户端；Core 和记忆数据不回滚。撤销或轮换密钥另行处理，不能把旧 secret 复制入记忆作为恢复手段。

### P5：AST 影子索引，再逐步接入代码检索

**产物**：可选 Python AST 插件、独立 SQLite 索引、不可变快照与结构 diff、query-refs/impact API。实现策略见 [AST-PLUGIN.md](AST-PLUGIN.md)。

先给授权注册的一个 Python 仓库建立独立索引，用 tree-sitter CST 配合静态 scope/import resolver。初次全仓建基线，之后按编辑/文件内容变化增量更新；形状未变的标识符改名也需重解。索引 staging generation 完成后原子发布，不让新旧文件关系混在一个“当前版本”里。

影子期只比对已知定义、调用、变量读写、导入与签名变更影响；不改变生产 recall。随后为明确代码查询接入 repo/snapshot/symbol 过滤、结构邻域候选和向量重排。普通认知检索仍独立运行。AST 缺失或解析不确定时返回 degraded/unverified，纯文本 similarity 不得补成 verified 结构证据。

在通用撤销 outbox 与最终读取栅栏完成前，不开放 Core 到 AST 正文的联合召回。快照、diff、导出与证据详情均复核当前授权；旧快照可定位不意味着撤源内容永久可读。解析器只读源码，不 import 项目、不运行 hooks/构建/包安装。加入 JS/TS grammar 与 resolver 是后续插件扩展，不触动 Core 存储模型。

**门禁**：五类能力均有固定 fixture；同名无关函数被排除，动态分派标为 unresolved，签名变化影响覆盖直接调用、导入别名及可识别间接依赖；语法错误/监听丢事件/崩溃重启不发布伪完整索引。撤源后暂停索引清理，仍不得返回被撤证据。

**回滚**：关闭代码检索中的 AST 融合入口，或切回兼容的已验证索引版本；继续把结构查询显式标为不可用/过期。Core 原有记忆无需回迁，旧索引也仍受最新撤销约束。

### P6：独立发布与逐步收敛兼容层

**产物**：通用模块首位的产品文档、独立 SDK、最小宿主示例、可选通道样例、运维与可视化消费者。发布物可完全不含微信 Hook、WeFlow、QQ OneBot 或桌面 DSH。

在运行指标证实旧入口可退役且满足 API 版本窗口后，分版本移除内部 import facade 与旧配置读取。无前缀别名的移除按公共 API 弃用契约执行，不随重命名目录立即删除。可视化、图服务、诊断工具统一通过授权读面，不保留直连数据库绕过撤销的后门。

**门禁**：模块级安装、模型互换、通道移除、AST 关闭、Router 关闭均独立成立；新宿主无需伪造微信 chatKey。升级与回滚演练记录保留。

## 4. 数据搬迁与版本规则

### 4.1 Scope 和来源映射

登记不可歧义映射 `(legacyInstanceId, accountScope, chatKey) → (tenantId, workspaceId, namespace)`。实例标识防止两个旧安装同账号/chat 标识碰撞；scope 仅由受信注册配置决定，不依据模型请求临时创建。subjectId 与 perspective 保持原意，跨 scope 合并必须另设显式数据迁移，不按文本相似度自动合并。

保留旧 memoryId/sourceId。若目标格式要求新 ID，维护不可变 legacyId 映射，并完整改写所有关系引用；不得只改主表。历史未记录的 provenance 标为 `legacy_unverified`，不能生成伪造时间、作者或授权。无法校验的记录进入受限迁移隔离区，不作为 verified 证据。

AST source 标识包含 repo/file/content version，跨 workspace 复制引用仍需单独授权。映射别名保留撤销对应关系；注销旧 ID 不得使同源新 ID 逃过 tombstone。跨 scope 同一外部事件的撤销由已登记的来源映射协调，各 scope 独立授权并给出执行状态，不假设一个账号 token 能删除所有租户内容。

### 4.2 一致备份与所有权切换

1. 检查当前写作业、租约、后台维护及 SQLite WAL 状态。选用 SQLite online backup API，或在完整停写并正确 checkpoint 后取得一致备份；不能在服务运行时只复制 `.sqlite3` 主文件而遗漏 WAL。
2. 在目标数据目录恢复到隔离副本，做 schema 校验、ID/外键/纠正链/来源关系检查、撤销重放和 fixture 对比。不能把未处理 tombstone 的备份开放给宿主。
3. 正式切换时暂停新写入和后台派生，排空或取消有租约作业，写入交接水位；关闭旧所有者，释放进程锁。
4. 用交接点的一致数据启动新所有者，取得独占锁，核对最新撤销水位及 scope 映射，再切换 endpoint 和 scoped credentials。此时才恢复新写入。
5. 旧实例保留为停止状态的回滚对象，不挂着可写 endpoint 等待“随时切回”。增量同步若有必要，只使用一个权威的有序提交日志，不使用两主互相回写。

先保持旧库 schema，再以独立迁移版本逐步新增需要的表/列；禁止未经验证重写全部记忆表示。AST 使用独立索引库，可从授权源码重建；源撤销、用户决策和幂等提交记录不能因索引可重建而丢弃。

数据库 `schemaVersion`、scope 的 `memoryGeneration`、`revocationEpoch`、AST `indexGeneration` 和快照版本各管各事。迁移一次 schema 不等于每条证据自动换来源，也不能将 AST generation 填入 Core expectedGeneration。

### 4.3 切换后的回滚

切换后尚无新写入时，可停止目标并按已验证配置恢复旧所有者。已有新写入后，不能直接恢复旧备份：那会丢失新决定并复活已撤来源。

此时优先回滚应用版本而保留兼容的数据版本；若旧程序无法读取新 schema，使用经过演练的向后导出/有序重放，完整带回提交记录、来源撤销、forget fence、纠正链和 policy revision。停写期间先验证重放结果，再开放旧入口。无法保证无损时保持当前数据服务，暂停有问题的新能力，不盲目降级数据库。

AST 索引回滚只影响结构查询，不能回滚 Core 安全水位。备份正文的保留和最终物理清理由单独生命周期策略决定；本迁移不宣称通过逻辑删除完成磁盘安全擦除。

## 5. 风险、验证与交付顺序

| 风险 | 验证或缓解 | 停止扩展的条件 |
|---|---|---|
| scope 映射串租户 | 两旧实例同名账号/chat隔离 fixture，token/body 冲突测试 | 任一越权读取或跨 scope 撤销 |
| default on 产生任务风暴 | 每 scope 配额、输入/规则版本去重、候选数限制、关闭开关检查 | 关闭后仍提交候选，或自我候选循环强化 |
| 撤销事件积压泄漏正文 | 暂停 consumer 并验证最终读取 gate，检查失败则 fail closed | 任何新获准释放的正文含被撤来源 |
| SQLite 双写或漏 WAL | 单所有者交接、锁冲突、备份恢复与重放演练 | 无法确定唯一写权威或撤销水位 |
| AST 把猜测当精确关系 | 标签化解析等级、同名/别名/动态调用 fixture | unresolved 被计为完整精确影响 |
| Router 转换丢语义或泄密 | 协议契约、SSE边界、credential redaction、外发许可测试 | 静默降级角色、拼接部分流、密钥进入Core |
| 旧 UI/图服务绕过新安全边界 | 枚举直接数据库读取，改走受控 API | 撤源后可从图/导出/调试读取旧正文 |

建议首批变更按“契约基线 → 配置/policy 注入 → 可安装 Core → v2 与撤销栅栏 → 默认三开后端和策略迁移 → Router → AST 影子索引 → AST 检索接入”分成可独立评审的提交。Router 与 AST 的独立实现可在边界稳定后并行，但联合读取必须等待撤销协议门禁通过。

验证以行为为依据，不设未经实测的吞吐承诺。应记录 baseline 与目标版本的延迟、内存、索引更新耗时、影响查询截断率、反思队列长度和撤销清理积压，发现退化后能定位到具体阶段。完成以上阶段才称为迁移完成；本次六份设计文件不代表实现或上线已完成。

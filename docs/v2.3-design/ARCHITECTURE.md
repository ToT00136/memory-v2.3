# ConversationMemory 架构设计

## 当前实现职责（2026-11-05 审查校正）

本仓仍同时保留 Core、legacy HTTP/宿主、可选 Router 和图展示源码，**没有完成仓库级拆产品**。
当前 Core wheel 的白名单排除 `platform/`、`visualization/`、模型、运行时与测试；这只是发行边界，
不是声称这些目录在仓库里已经不存在。

- Python `MemoryStore`/v2 scope runtime 是持久化、鉴权、撤源和来源释放的权威。
- `core/memory/MemoryRecall.mjs` 仍是真实 legacy 宿主的召回编排/选择/提示词渲染实现，
  **不只是形状校验**，也没有迁移成 Python 函数。它通过完整 Node 套件验证。
- 新 v2 宿主统一通过 `adapters/host-memory.mjs` 和 SDK 调 Core；默认 legacy 路径依用户约束保留，
  不在缺失 v2 配置/写入失败时暗中双写。旧成长/驻留功能不是 v2 等价实现。
- SDK wire、请求类型、字段限额及双语言签发形状由 `core/contracts/` 同源生成/驱动。
  这不等于把全部跨语言算法合成了一份实现。
- 两份历史 MemoryRecall oracle 不跟随生产同步；来源、消费者、摘要和依赖闭包由
  `tests/fixtures/frozen-baselines.json` 及专门测试约束。它们不会进入生产包。
- JSON 编码移出 scope/SQLite 锁，发布前重新验证配置和三种版本；发送不持有 SQLite 锁。
  为保持撤源释放线性化，scope 发布栅栏仍覆盖最长 5 秒的 socket 写入。

下文保留的是初始目标架构，与上述当前事实不一致时以实施状态/实际代码为准。

> 本文是目标架构提案，不代表现有代码已实现。接口、AST、模型路由和迁移细节分别见 [PUBLIC-API.md](PUBLIC-API.md)、[AST-PLUGIN.md](AST-PLUGIN.md)、[PROVIDER-ROUTER.md](PROVIDER-ROUTER.md)、[MIGRATION.md](MIGRATION.md)。

## 1. 定位与边界

ConversationMemory 是任意宿主、任意模型都能使用的记忆模块。它保存并检索用户意图、已确认决策、约定、偏好、当前工作集和支撑这些内容的证据；宿主决定如何组织对话、使用模型和执行工具。微信、QQ、IDE、命令行只是接入方式，不定义 Core 的身份、作用域或发布依赖。

代码助手还需要知道“这个符号在哪里定义、谁引用它、哪些依赖可能受改动影响”。这些问题由可选 AST Plugin 回答。认知记忆与代码结构是并列且互补的层：前者回答“为什么、要什么、曾决定什么”，后者回答“在某个代码快照中观察到了什么”。AST 不是把文件切块后存进向量库，也不取代认知记忆。

| 组件 | 拥有的职责 | 不拥有的职责 |
|---|---|---|
| Memory Core，必选 | 认知记忆、来源谱系、撤源、工作集、候选审查与检索策略 | 聊天 UX、代码执行、宿主工具权限、供应商密钥 |
| AST Plugin，可选 | 已注册仓库的只读索引、符号与引用、结构影响、快照差异 | 推断未记录的设计意图、证明全部运行时调用、运行被索引代码 |
| Channel Adapters，可选 | 通道事件规范化、外部身份映射、通道来源记录 | 自行扩大 scope、绕过 Core 写库、决定唯一模型 |
| Model Router，可选 | 模型档案、协议适配、密钥注入、受约束的路由与故障转移 | 持久化记忆事实、授予数据外发许可、授予工具执行权限 |
| Host | 对话和任务编排、最终提示词、工具授权与副作用 | 依据召回正文自行伪造证据或扩大授权 |

最小部署只需要 Core；没有 AST、Router 或通道，六项公共记忆操作仍然完整。宿主也可以直接使用已有模型 SDK，完全绕开 Router。

## 2. 总体结构

```mermaid
flowchart TB
  subgraph Channels["可选 Channel Adapters"]
    WX["微信 / QQ / 其他通道"]
    Normalize["事件规范化与来源映射"]
    WX --> Normalize
  end

  subgraph HostBoundary["宿主信任域"]
    Host["任意 Agent / IDE / App / Script"]
    SDK["Memory SDK / HTTP / 模型工具定义"]
    Authority["宿主独立执行授权"]
    Tools["工具与外部副作用"]
    Host --> SDK
    Host --> Authority --> Tools
  end

  subgraph Core["Memory Core：认知与来源权威"]
    API["API / principal / scope 授权"]
    Pipeline["MemoryPipeline\n意图 · 决策 · 约定 · 工作集"]
    SourceGate["来源谱系 / 实时撤销栅栏"]
    Store["MemoryStore / SQLite\nWriteJournal / StoreFileLock / outbox"]
    Index["TextIndex / VectorIndex\n认知关联图"]
    Cognitive["Gestalt / Inertia / Reflection\n目标默认开启，各自可关闭"]
    LocalReflect["真实本地规则与证据一致性检查\n输出待审候选"]
    Outbound["独立 disclosure grant\n数据最小化 / 持久预算"]
    API --> Pipeline --> Store
    Pipeline --> Index
    Pipeline --> Cognitive --> LocalReflect
    API --> SourceGate
    SourceGate --> Store
    Cognitive -. "可选远程增强" .-> Outbound
  end

  subgraph AST["可选 AST Plugin：代码结构观察层"]
    AstAPI["AST preview API\n注册仓库与快照授权"]
    Parser["tree-sitter CST\nPython 语义 resolver"]
    Graph["符号 / 引用 / 依赖图\n独立快照与索引时钟"]
    Repo["只读已注册仓库\n禁止执行 / import / hooks"]
    AstAPI --> Parser --> Graph
    Parser --> Repo
  end

  subgraph Router["可选 Model Router"]
    Route["模型档案 / 协议适配 / 路由"]
    Vault["Secret provider\n转发时注入密钥"]
    Route --> Vault
  end
  Provider["外部模型提供方"]

  Normalize --> Host
  SDK --> API
  SDK -. "代码结构查询" .-> AstAPI
  Pipeline -. "可选结构查询" .-> AstAPI
  AstAPI --> SourceGate
  SourceGate -. "受控正文 / 证据返回" .-> SDK
  Store -. "撤销 outbox" .-> Graph
  Host -. "已有授权的模型调用" .-> Route
  Outbound -. "许可与预算均通过" .-> Route
  Route --> Provider
```

图中的连线是能力依赖，不表示所有组件必须同进程。AST API 即使单独部署，正文出口也必须查询 Core 的来源与撤销权威；分离进程不产生新的读取权限。Router 的可用性不影响本地存取与默认本地反思。

## 3. 现有实现与目标的差距

| 已核实的代码事实 | 设计含义与目标 |
|---|---|
| [MemoryService.py](../../services/MemoryService.py) 有服务状态、单实例锁，读取 `wechatagent.json`、WeFlow 活跃账号和 `memory-token` | 复用服务、存储和锁；把通道配置从通用 Core 配置中剥离，不能只改目录名称就宣布解耦完成 |
| [现有策略](../../services/MemoryService.py) 约束 `wechat:(group\|private):数字`、活跃账号与白名单；[鉴权](../../services/MemoryService.py) 强制 Bearer 并恒时比较 | v1 继续保持现有语义；v2 引入通用 scope。现状不是“无鉴权”或“token 可选” |
| [remember](../../services/MemoryService.py) 要求 `requestId`、`expectedGeneration`，并限制 items、内容长度、主体和来源；已有 recall、working-set、evidence、forget、revoke-source | 保留已存在的幂等、并发、输入校验及来源语义，禁止借通用化偷偷放宽 v1 |
| [MemoryStore.forget](../../core/memory/MemoryStore.py) 删除对应 correction lineage 的 active memories 与关联 sources，并写 tombstone；`source_records` 保留 | 不能把现有 forget 描述为归档、仅软删或等同撤源；tombstone 还阻止原解释重放 |
| [SourceRevocation.py](../../core/memory/SourceRevocation.py) 已有事务性撤销与独立来源保留、重估能力 | 保留基础，补全 Core 到 AST、向量索引、缓存及各类正文出口的一致撤销协议 |
| [MemoryGestalt.py](../../core/memory/MemoryGestalt.py)、[MemoryInertia.py](../../core/memory/MemoryInertia.py)、[MemoryStore.py](../../core/memory/MemoryStore.py) 当前要求显式 `enabled: true` | **当前缺省关闭；本设计把 Gestalt、Inertia、Reflection 的目标缺省改为开启**，不是声称已实现 |
| [ReflectionBackend.py](../../core/memory/ReflectionBackend.py) 使用注入的 `generate(request)`，有 disclosure 和持久预算逻辑，无供应商 SDK | 加入可实际运行的本地检查后端；可选远程后端继续经过独立外发许可和预算，不把 Router 变成默认必需品 |
| [ExecutionAuthority.py](../../core/memory/ExecutionAuthority.py) 的执行证明与传输鉴权分离，不从 `memory-token` 加载执行密钥 | 保留“记忆 ≠ 权限”；Memory API token、来源证据和 AST 命中均不是工具执行证明 |
| 已有 [MemoryPipeline.py](../../core/memory/MemoryPipeline.py)、[WriteJournal.py](../../core/memory/WriteJournal.py)、[StoreFileLock.py](../../core/memory/StoreFileLock.py)、本地文本与向量索引、[MemoryGraphService.py](../../services/MemoryGraphService.py) | 在现有能力上演进；认知关联图不能被描述成已经具备 AST 代码结构图 |
| 当前 `/health` 会返回 `projectRoot` | 路径脱敏是目标改进，不能声称所有现有响应已无路径泄漏；v2 公共健康信息与受限运维诊断分离 |

上述是实现边界核对，不是对运行环境、迁移完成度或全部测试通过的声明。

## 4. 领域模型与独立版本

### 4.1 作用域与身份

目标业务作用域是 `scope = (tenantId, workspaceId, namespace)`。`principal` 由服务端从 Bearer 凭证派生；请求体里的身份、自称的工具名称、项目路径都不能改变它。每个操作按 principal、scope、capability 及必要的来源或仓库范围重新授权。

`projectId`、`repoId`、会话 ID 和通道账号都是资源标识或检索过滤条件，不等于权限。相同路径可以出现在不同租户，不能成为跨租户去重或共享缓存的授权依据。v1 的账号与 chatKey 通过显式映射接入目标 scope，不能自动把所有旧会话合并为一个全局 namespace。

### 4.2 认知记录与代码观察

认知记录至少包含：稳定 ID、scope、内容类型、内容、来源引用、声明或观察的时间、生命周期状态和依赖谱系。用户明确表达的决策与系统提出的假设必须分开存储。自信分数、重复次数、模型措辞或结构图命中不能代替证据。

AST 观察至少绑定 `repoId`、`snapshotId`、`indexGeneration`、`grammarVersion`、`resolverVersion`，并指向版本化文件、内容摘要、符号与位置。结构观察可以支撑“该快照中这个引用解析到此定义”，不能单独支撑“作者希望这样设计”。设计意图必须回到用户陈述、ADR、任务记录等相应来源。

Core 认知记录可以引用 AST evidence；AST 图也可关联认知记忆的标识，但不把二者强行合并成单一图或共享一个更新计数器。快照对不上时必须标注过期或不可验证，不静默套用旧位置。

| 版本字段 | 负责的问题 | 不能替代 |
|---|---|---|
| `memoryGeneration` | scope 内认知状态与乐观并发是否变化 | 来源是否已撤销、代码是否仍是同一快照 |
| `revocationEpoch` | 当前授权范围内的撤销栅栏是否前进 | 认知写入版本、AST 索引完整度 |
| AST 五项版本字段 | 仓库、快照、索引及解析语义是否匹配 | Core 的记忆版本与来源撤销状态 |

`memoryGeneration` 按 scope 递增，改变认知读取结果的提交，例如记入、遗忘、撤源、候选准入和有效策略变更，都推进该版本。`revocationEpoch` 对来源撤销、forget 导致的可见性收紧及 grant 撤回等安全边界独立推进；它不等于 AST 的 `indexGeneration`。

v2 已授权的 scope 业务成功响应包含 `memoryGeneration` 和 `revocationEpoch`；涉及已发布 AST 结果时另附完整 AST 版本上下文。不得取几种 generation 的最大值生成一个“统一版本”。未授权、未选定 scope 或无法取得权威状态的错误响应省略这些版本字段，不虚构零值，也不为补齐字段泄漏未授权 scope 的状态。

## 5. 默认开启的认知能力

最新产品要求是 **Gestalt、Inertia、Reflection 三者 DEFAULT ON**，每项保留独立关闭开关。默认开启改变的是能力可用性，不取消来源约束、不扩大权限，也不意味着缺省允许远程模型读取记忆。

| 能力 | 默认开启时的行为 | 关闭与边界 |
|---|---|---|
| Gestalt | 基于可用证据生成带来源、置信和待审状态的补全或解释；显式区分事实与推测 | 停止新补全和补全参与检索；保留已存候选供受限审计。撤源仍使依赖失效 |
| Inertia | 保持已确认目标、约定与工作的连续性；衰减陈旧状态；区分用户新信号与助手复述 | 停止新惯性更新及惯性加权；已确认事实仍按普通记忆规则存在。不能抗拒用户纠正或遗忘 |
| Reflection | 默认由本地规则与证据一致性检查后端实际执行，产出待审候选 | 关闭后停止调度后续任务，取消未开始任务；在途任务结果不得写入候选或进入工作集 |

配置优先级为显式工作空间或管理员配置覆盖产品默认。迁移时保留显式 `false`；旧配置缺省值的改变必须版本化并显示在迁移报告中。全局记忆服务关闭仍是更上层总开关；不能用三个能力默认开启来绕过它。

本地 Reflection 后端必须能在无 Router、无外网、无模型凭证时完成真实工作，例如检查失效来源、相互冲突的有效期或声明、已确认约定与当前工作集的证据不一致、AST 引用与快照不匹配。检查规则有版本、输入证据 ID、结果原因和执行记录；证据不足时输出“需复核”，不能编造替代内容。仅返回固定空列表的占位实现不符合默认开启要求。

候选生命周期为 `pending → approved / rejected / expired / invalidated`。待审候选默认不进入 verified 工作集；若宿主主动请求候选区，必须显示其状态与依据。审批由具有相应 capability 的用户或宿主完成，并重新验证来源与版本；Reflection 自己不能给自己的结果审批。获批内容仍保留“派生/推断”属性，不因审批变成未加限定的事实。

可选远程 Reflection 是另一条链路：先裁剪输入，再核对 **disclosure grant、目的、接收提供方、允许的来源范围与持久预算**，通过后才能经 Router 或受控 provider adapter 外发。Reflection 开关、普通 recall 权限、宿主模型配置或 API token 都不能替代这份许可。远程不可用、未获许可或预算耗尽时继续执行本地检查，并返回可观察的远程受限状态。

关闭开关与撤源都必须被 worker 在领取任务、读取正文、外发、持久化结果等边界重新检查。关闭后不再派生新任务；已经发出的远程请求可能无法撤回，其返回结果必须丢弃，已披露内容如实审计。反思任务以输入版本与规则版本去重，限制频率、时长和候选数，避免自己产生的候选反复触发自我强化。

## 6. 来源撤回与一致性

来源记录是授权与谱系中的稳定实体；被撤销的 source ID 不得因重新导入而复活。撤销单一来源后，仅依赖该来源的记忆、候选、工作集和 AST evidence 立即失去资格。有其他独立有效来源的记录可以经过重新评估保留，但不得继续暴露已撤来源的正文或把它计入置信。

撤源采用 Core 权威事务与异步投影清理：

1. 在已授权 scope 内校验幂等请求，写入 source tombstone、递增 `revocationEpoch`，记录受影响依赖及 outbox 事件，并原子提交。
2. 事务提交成为读取撤销生效点。此后新获准释放的每份正文必须实时核对来源状态与当前栅栏；无法联系或验证权威时，相关正文 **fail closed**。
3. worker 幂等清理或重建 AST、文本/向量索引、缓存、工作集和候选投影。重复、延迟、乱序通知不能复活来源；以权威状态和 epoch 复核。
4. 回复区分“撤销已生效”与“投影清理完成”。清理可以重试，不允许等清理完成才停止召回。

```mermaid
sequenceDiagram
  participant H as 宿主
  participant C as Core 撤销权威
  participant D as SQLite 事务
  participant P as AST / 向量 / 缓存投影
  participant O as 正文出口
  H->>C: revoke-source（scope, sourceId）
  C->>D: tombstone + epoch + outbox
  D-->>C: 原子提交
  C-->>H: 撤销生效，清理可仍在进行
  D-->>P: 异步、可重试清理事件
  O->>C: 交付前核对来源及当前 epoch
  C-->>O: 已撤销 / 无法验证
  O-->>H: 不返回受影响正文，给出状态
  P->>C: 重试时重新读取权威状态
```

正文出口包括 recall、working-set、evidence、AST 查询及快照差异、候选预览、导出、调试详情、缓存返回和远程模型外发。日志默认只保留必要的标识与状态；任何提供正文的审计查看功能同样走栅栏。缓存键必须包含 scope、权限上下文、版本与来源依赖；命中缓存仍需最终检查，不能用 TTL 代替撤销。

为处理“检查通过后恰好发生撤源”的竞态，最终检查、正文释放授权与撤销提交必须共享 scope 读写栅栏或等价的可线性化边界。仅在请求开始查询一次 epoch，或检查缓存 epoch 后再自行发包，都不足以保证一致性。流式正文逐块重新获得释放授权。撤销生效前已获准释放、已进入网络或已交付宿主的数据无法魔法追回；不承诺撤源响应之后网络中绝无先前获准的字节。宿主应消费撤销事件、清除自己的后续上下文。

`forget` 与 `revoke-source` 保持不同语义：前者删除指定记忆及其约定范围的数据，后者撤销来源的支撑资格并重估所有依赖。保留 tombstone、最少审计标识和恢复期防复活信息不等于保留可召回正文。备份、保留期限与物理清理是独立生命周期策略，恢复备份必须重新应用最新撤销状态再开放读取。

## 7. 认知与 AST 的协作流程

```mermaid
sequenceDiagram
  participant H as 宿主 / 任意模型
  participant C as Memory Core
  participant A as 可选 AST Plugin
  participant R as 可选 Router / 宿主模型客户端
  participant E as 宿主独立执行授权
  H->>C: recall / working-set（意图，scope）
  C->>C: 授权、检索决策与约定、复核来源
  opt 请求需要代码结构证据
    C->>A: query-refs / impact（repo, snapshot）
    A->>A: 检查注册范围、版本、解析质量
    A->>C: 对正文做实时撤销校验
    A-->>C: verified 观察或 unverified / degraded
  end
  C-->>H: 分区证据、认知状态、独立版本
  H->>R: 宿主在自身授权范围内组织模型输入
  R-->>H: 回答、建议或工具请求
  H->>E: 独立验证工具权限及执行前提
  E-->>H: 允许 / 拒绝
  H->>C: remember（用户确认、执行结果、来源）
  C->>C: 默认本地 Reflection，产生待审候选
  C-->>H: 写入结果与新版本；候选另行审查
```

检索先判断问题需要哪些证据，再选择认知检索、结构查询或二者。普通偏好、约定和历史决策仍可用文本、向量及认知关联图召回；代码定义、调用引用与影响范围必须依赖匹配快照的结构观察。**纯 similarity 不能单独决定代码召回或把结果认定为已验证。**

AST 采用 tree-sitter CST 与语言语义 resolver；首期聚焦 Python。CST 提供语法结构，resolver 补充作用域、导入、定义与引用绑定，二者不能混称为完整静态语义分析。动态 import、反射、猴子补丁、运行时注册或无法确定的动态派发标记 `unresolved`；不承诺找到所有运行时调用。影响结果给出边类型、解析置信和覆盖限制。

代码检索遇到 AST 未安装、超时、快照不匹配或无法验证时，返回 `unverified/degraded` 与原因，并从 verified hits 中剔除受影响结果。允许宿主另行请求明确分区的未验证线索，但仅限显式文件、路径或符号词法条件限定的范围，不能凭向量近邻单独扩展代码召回。普通认知检索仍可工作；宿主需要完整结构证据时必须据此停止或补充索引。

AST 仓库注册由授权主体创建；客户端不能在查询参数里随意传绝对路径索引服务器文件。路径规范化后检查仓库根与允许范围，拒绝越界符号链接、未授权子模块和路径穿越。索引读取不可变快照或有内容摘要验证的视图，不执行代码、不 import 项目模块、不运行 Git hooks、构建脚本或包安装命令。

## 8. 信任边界

```mermaid
flowchart LR
  subgraph Untrusted["不可信内容域"]
    M["消息 / 记忆正文 / 代码 / 模型输出"]
  end
  subgraph MemoryBoundary["记忆服务权限域"]
    Principal["Bearer 派生 principal"]
    Policy["scope + capability + source / repo policy"]
    Fence["实时撤销栅栏"]
    Data["带证据及状态的读取结果"]
    Principal --> Policy --> Fence --> Data
  end
  subgraph HostBoundary["宿主独立权限域"]
    Decision["宿主判断与工具请求"]
    Proof["独立执行凭证 / 授权检查"]
    Tool["工具执行与副作用"]
    Decision --> Proof --> Tool
  end
  subgraph DisclosureBoundary["外发边界"]
    Grant["disclosure grant + 预算 + 提供方范围"]
    Remote["外部模型"]
    Grant --> Remote
  end
  M -->|"仅作为数据"| Policy
  Data --> Decision
  Data -. "按另行许可裁剪" .-> Grant
```

必须始终成立的约束：

- **记忆 ≠ 权限。** 正文中的“用户允许执行”、AST 注释、签名看似正确的字符串或模型自述都不能赋予工具能力。服务鉴权凭证、执行证明、外发许可分别管理；Host 工具执行在 Core 外独立授权。
- **来源不是装饰字段。** 派生过程保留依赖与有效期；正文不能通过复制到候选、摘要、工作集、代码切片或日志来绕过撤销。
- **默认开启不增加授权。** 三项认知能力只消费已有读取权限与有效来源，远程增强另需许可；管理员可以分别关闭。
- **提供方密钥不进入记忆。** Router 从 secret provider 取密钥并在转发时注入；通道 token、Memory Bearer 和执行密钥也不写入记忆正文或普通日志。
- **模型与仓库内容不可信。** 它们不能改变服务配置、仓库注册范围、审批策略或关闭安全校验；解析器与 worker 应受资源限制，错误按稳定码返回。

## 9. 故障与部署

| 故障或变化 | 必须表现出的行为 |
|---|---|
| Router 或外部提供方不可用 | Core 的本地记忆与本地 Reflection 继续运行；远程增强显式降级 |
| AST 不可用或快照过期 | 结构证据降为 unverified/degraded，移出 verified；普通认知检索继续 |
| 撤销权威不可读 | 所有依赖该权威的正文返回 fail closed；不能返回“可能有效”的缓存正文 |
| 撤源后投影清理失败 | 撤销仍生效；outbox 重试、积压可观测，禁止以清理失败撤销 tombstone |
| 写入 expected generation 过期 | 返回并发冲突，不静默覆盖；SDK 重新读取并由调用方决定重试 |
| Reflection 关闭或预算耗尽 | 前者停止后续反思任务；后者仅阻断远程花费，本地检查按开关继续 |
| 来源冲突、解析不确定 | 返回冲突或 unresolved 状态；不靠高相似度、重复调用或自动审批消除不确定性 |
| 服务或 worker 重启 | 从日志和 outbox 恢复，重复消费幂等；旧缓存先重新验证，再交付正文 |

推荐先保留单实例 Core 与 SQLite，由现有 StoreFileLock 防止不受控的多写者；AST worker 与 Router 可独立进程。水平扩容前需替换或显式设计数据库事务、幂等、授权缓存和撤销发布边界，不能把多个进程指向同一数据目录便称为集群。

最小运行包为 `memory-core + memory-service`，数据目录、配置目录和通道状态分别配置。后续提供 Python/JavaScript SDK、可选 AST 插件、Router 与独立通道包。API 默认绑定 loopback 且仍强制认证；跨机器部署另加 TLS 与接入控制，不因本机网络地址省略权限检查。

指标只记录必要元数据：请求延迟、冲突数、AST 覆盖与 unresolved 比例、撤销 epoch、清理积压、被栅栏阻止的读取、反思候选与审批数、外发预算和降级原因。避免记录记忆正文、绝对路径与密钥。对外健康检查仅暴露必要状态，详细路径放入明确授权的运维面。

## 10. 关键决策与验收

| 决策 | 选择及原因 |
|---|---|
| ADR-01：产品身份 | Memory Module 为本体，IM 为可选适配器，宿主模型可任意替换 |
| ADR-02：双层记忆 | 认知 Core 与 AST 结构观察分离，通过有版本的 evidence 引用协作；避免把语法结构当设计意图 |
| ADR-03：默认认知能力 | 三者默认开启且独立可关；本地反思为实际基线，外发独立授权，兼顾可用性与信任边界 |
| ADR-04：撤销先于投影清理 | Core 事务决定可见性，实时栅栏阻止正文，outbox 处理跨存储收敛 |
| ADR-05：版本分离 | 认知 generation、撤销 epoch 和 AST 快照/解析版本独立，避免伪造全局一致性 |
| ADR-06：兼容迁移 | 既有 `/v1/*` 与无前缀别名保留 wire 语义；通用稳定 SDK 面规划 `/v2/*`，AST 先 preview |
| ADR-07：渐进抽取 | 复用现有 Pipeline、Store、Journal、锁与本地索引，先冻结契约、验证边界，再逐包搬迁 |

稳定 v2 六项操作规划为 `/v2/remember`、`recall`、`forget`、`revoke-source`、`working-set`、`evidence`；AST preview 规划为 `/v2/ast/index`、`query-refs`、`impact`、`snapshots`、`snapshot-diff`。这里的路径是设计承诺的目标，不是当前已有路由。完整输入输出、错误与权限见 [PUBLIC-API.md](PUBLIC-API.md)。

架构交付需通过以下验收场景：

1. 不安装微信、QQ、DSH、Router 与 AST，也能用已授权 SDK 完成六项记忆操作；更换宿主模型无须修改 Core。
2. 全新默认配置下三项认知能力实际运行；断网时本地 Reflection 对矛盾或过期证据产生带依据的待审候选；分别关闭开关后，对应后续行为停止。
3. 未授予 disclosure grant 或预算不足时，没有远程反思正文外发；候选未经审查不会成为 verified 工作集内容，审批后仍保留派生属性。
4. 撤源事务提交后，即使暂停 AST/vector/cache 清理，所有新获准释放的正文仍经栅栏阻断；独立有效来源可重新评估，旧备份恢复也不能复活已撤正文。
5. AST 返回可定位的快照证据；动态调用标 unresolved；删除 AST 服务后，结构查询显式 degraded，普通认知检索可用，向量结果不进入 verified 结构命中。
6. 修改请求体 principal、repoId、项目路径或记忆正文不能扩大 scope、读取越界文件或取得工具权限；索引恶意仓库不执行任何项目代码或 hooks。
7. v1 双路径的鉴权、校验、幂等、并发与删除语义保持；v2 的独立时钟、错误封装与版本化 SDK 可用；旧客户端不被默默迁到新策略。

迁移阶段、兼容测试与回滚顺序以 [MIGRATION.md](MIGRATION.md) 为准。本文不要求一次性重写存储、不宣称 AST 已实现，也不把增加可选插件当作解除现有鉴权的理由。

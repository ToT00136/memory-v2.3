# PUBLIC-API — 通用记忆模块的 HTTP 与 SDK 契约

> 设计交付，非已实现接口。2026-11-04 依据只读参考树 `项目源码` 核对。文中的“现状”指现有代码；`/v2`、通用 SDK、AST API 与统一授权模型均为目标契约。整体边界见 [ARCHITECTURE.md](ARCHITECTURE.md)，代码结构协议见 [AST-PLUGIN.md](AST-PLUGIN.md)，模型调用见 [PROVIDER-ROUTER.md](PROVIDER-ROUTER.md)，落地次序见 [MIGRATION.md](MIGRATION.md)。

## 1. 稳定面、版本与兼容承诺

宿主只需六个记忆动作：`remember`、`recall`、`forget`、`revoke`、`working-set`、`evidence`。HTTP 撤销路径固定为 `revoke-source`；SDK `revoke()` 与 `revokeSource()` 映射到同一路径。Memory API 不提供聊天界面，不代理通用聊天会话，也不把记忆正文解释为执行权限。

| 接口面 | 定位 | 版本规则 |
|---|---|---|
| 现有 `/remember` 等无前缀路径 | legacy v1 别名 | 保留现有参数、校验、响应和开关门禁；不能通过改指向 v2 偷换含义 |
| 现有 `/v1/remember` 等已存在路径 | 冻结 wire 契约的兼容面 | 不强行补齐所有旧运维路径的 `/v1` 别名；兼容测试以真实路由为准 |
| `/v2/remember\|recall\|forget\|revoke-source\|working-set\|evidence` | 新通用稳定面 | 路径决定主版本；SDK 新项目默认 v2；不再同时引入另一套 `Accept` 主版本选择规则 |
| `/v2/source-status`、`/v2/capabilities`、`/v2/health` | 支撑面 | source-status、版本与有效能力查询稳定；诊断详情另行授权 |
| `/v2/ast/*` | 独立插件的 preview 面 | 显式 `X-Memory-Preview: ast-2026-11`；响应回显协商版本；不等于承诺已实现 |
| Gestalt、Inertia、Reflection 内部操作与旧 growth/identity/writes/maintenance | 受控扩展面 | 后台能力默认策略与 HTTP 稳定性分开；默认运行不使内部路由自动成为公共 API |

v2 的新增可选字段可以向后兼容增加；客户端必须忽略未知响应字段。删除字段、改变必填约束、修改 scope 语义、改变错误状态码属于下一主版本。未知请求字段默认拒绝，以便发现拼写错误；实验参数只放入有版本的 `extensions`。SDK 主版本与 API 主版本对应，AST preview 独立协商。

保留 v1 至少覆盖 v2 GA 后一个大版本周期，退役前公布实际日期、调用量与替代路径，不能由本设计凭空指定已确定的发布日期。兼容层必须保留旧成功/失败 envelope；例如部分旧 Store 冲突以 HTTP 200 加 `stale` 表达，不能直接替换为 v2 的 HTTP 409。

**兼容边界特别声明：**旧 wire 兼容不等于所有后台默认行为永久冻结。Gestalt、Inertia、Reflection 在目标版本默认全部开启；迁移过程中按 scope 激活并保留关闭开关。显式 `false` 保留，迁入目标配置版本时缺失字段规范化为 `true`。策略变化必须可见、可回滚，不对旧响应偷偷增加“已证明的事实”。

## 2. 身份、scope 与授权

### 2.1 三种上下文不能互相替代

```text
principal  = 服务端验证 Bearer 后得到的调用身份
scope      = (tenantId, workspaceId, namespace)
selection  = subjectIds + perspective + 具体资源 ID
```

请求中的 `scope` 是访问目标，`subjectIds` 是筛选范围，均不授予权限。租户、工作区、namespace、主体、仓库、operation 和 disclosure 的允许集合由宿主配置或签发的令牌决定。服务端取其交集；不能信任模型提供的 `principal`、`isAdmin`、`trusted`、`allowExternal`、`accountScope` 来扩权。请求不得携带可覆盖服务端身份的 `principal` 字段。

- 所有 HTTP 路由要求 `Authorization: Bearer <token>`，包括本机 loopback。绑定 loopback 是暴露面控制，不替代鉴权。令牌可以是服务端登记的 opaque token，或验证 issuer、audience、expiry 的签名 token；不能仅解码 JWT 即信任。
- 本机默认监听 loopback；跨机器部署使用 TLS。密钥进入 OS 凭据设施或部署 secret store；API 响应、错误、诊断与导出不回传密钥。
- 服务令牌与使用者身份可由可信 gateway 关联，代理代调用必须保留受验证的 delegation 链，不能把普通 body 的 `userId` 当认证。
- `perspective` 默认 `self`；读取或写入其他 perspective 还需独立许可。不同 perspective 不是不同租户，也不是来源撤销的逃生通道。
- `ExecutionAuthority` 的执行证明继续独立于 API Bearer：读到“运行部署命令”不等于拥有部署权。`WriteJournal` 是可选写作业协议，不等同于 API 的全部审计记录。

### 2.2 最小能力表

| 能力 | 允许的 API | 仍需额外校验 |
|---|---|---|
| `memory:read` | recall、working-set | scope、subject、perspective、当前可见性 |
| `memory:write` | remember | 来源登记、主体匹配、generation、幂等性 |
| `memory:evidence` | evidence 元数据与摘录 | 关联记忆可见、来源未撤销 |
| `memory:original` | evidence 的 `includeOriginal=true` | 来源原文 ACL、大小上限、当前 disclosure 策略 |
| `memory:forget` | 按 memoryIds 遗忘 | ID 必须在授权 scope 内 |
| `memory:forget-subject` | 按明确主体集合遗忘 | 不接受空 selector 表示全库 |
| `memory:revoke-source` | revoke-source、source-status | source key 在授权 scope/subject 内 |
| `ast:read` / `ast:index` / `ast:snapshot` | 对应 AST 操作 | repo grant、snapshot 权限、当前源码可见性 |
| `jobs:read` | 查询已授权 job 的状态 | 还需原操作的当前能力，不因拥有 jobId 获得正文 |
| `policy:read` / `policy:write` | 有效配置与宿主管理面 | 不向普通模型工具开放策略写入 |

这些是目标权限名称，不是宣称现有单 token 服务已经实现细粒度 RBAC。v1 迁移网关只能将旧 account/chat 注册到预先授权的 scope，不能为兼容性发放整个租户权限。

### 2.3 scope 与来源键

旧 `(accountScope, chatKey)` 通过宿主维护的注册表映射为唯一新 scope，不从 `chatKey` 的可读文本猜租户。`subjectIds`、`perspective`、旧记忆 ID、来源 ID 与来源链保留；必要的 ID 规范化使用显式可逆映射。不同旧账号中相同 chat 或 sourceId 不得碰撞。

来源主键为：

```text
SourceKey = scope + subjectId + sourceId
```

`perspective` 不进入 SourceKey，因此撤销同一来源会影响其跨 perspective 派生内容。代码来源使用已登记 repo/file/blob 的不可变身份，可表示为 `sourceId = repoId:fileId:blobHash`；文件路径只是可变化的展示信息。可信采集器为同一外部事件登记稳定身份，已知别名解析到同一撤销状态，不能通过重命名 sourceId 重摄入已撤来源；这不表示模块会把任何相同文本都判为同一来源。provenance 记录“内容来自哪里、由谁采集、怎样派生”，不承诺内容为真。

## 3. 统一传输、版本时钟与重试

### 3.1 请求和响应

所有业务 POST 使用 JSON；目标初始上限为单请求 256 KiB，不在 URL 放源码、原文或令牌。SDK 处理 UTF-8、超时、关联 ID 和错误 envelope。以下 v2 示例不是对 v1 的新解释。

```http
POST /v2/recall HTTP/1.1
Authorization: Bearer <host-issued-token>
Content-Type: application/json
X-Request-Id: host-turn-017

{
  "scope": {
    "tenantId": "t_demo",
    "workspaceId": "w_memory",
    "namespace": "architecture"
  },
  "subjectIds": ["project:memory"],
  "perspective": "self",
  "query": "为什么将模型路由独立出来？",
  "limit": 6,
  "includeInferences": false
}
```

```json
{
  "ok": true,
  "apiVersion": "2",
  "requestId": "req_017",
  "scope": {
    "tenantId": "t_demo",
    "workspaceId": "w_memory",
    "namespace": "architecture"
  },
  "memoryGeneration": 42,
  "revocationEpoch": 7,
  "data": {
    "items": [
      {
        "memoryId": "mem_12",
        "subjectId": "project:memory",
        "kind": "decision",
        "content": "Memory Core 不依赖某个聊天模型或聊天产品。",
        "epistemicStatus": "asserted",
        "claimState": "supported",
        "provenance": [{"subjectId": "project:memory", "sourceId": "design-note-3"}],
        "evidenceIds": ["ev_34"]
      }
    ],
    "inferences": [],
    "abstain": false,
    "coverage": "partial",
    "truncated": false
  }
}
```

`claimState=supported` 表示在本模块证据模型内有支持，不是客观真理认证。`confidence`、检索分数、来源类别、AST 解析确定性都不能用作授权凭据。`coverage=partial` 不代表“搜索完世界后没有其他证据”。成功的 scope 业务响应携带当前版本；未授权、未选定 scope 或无法获得权威状态的错误响应省略 scope 版本字段，不返回虚构的 0，也不泄漏未授权 scope 的计数。

### 3.2 三个时钟

| 字段 | 管辖范围与推进条件 | 使用约束 |
|---|---|---|
| `memoryGeneration` | scope 内任何改变认知读取结果的已提交变更：写入、遗忘、撤销、候选 admission、影响可见结果的有效策略变化 | v2 请求的 `expectedGeneration` 与此字段比较；不与 AST 代数比较 |
| `revocationEpoch` | scope 的安全可见性栅栏：来源撤销、遗忘导致的可见性收紧、grant 撤回 | 所有正文出口必须核对当前栅栏；客户端旧值不能豁免检查 |
| `indexGeneration` / `snapshotId` | 每个 scope/repo 的 AST 发布代数 / 不可变源码 manifest 身份 | 同一 snapshot 可由新版 resolver 生成新的 indexGeneration；两者均不是 memoryGeneration 或永久读取许可 |

撤销会同时推进前两个时钟。工作集读取可以固定 `memoryGeneration`，但不能固定一个过期的安全授权世界。AST snapshotId 冻结源码 manifest；结构结果还要固定 indexGeneration、grammarVersion 与 resolverVersion，不冻结权限。

### 3.3 并发、幂等和读取一致性

- v2 `remember`、`forget`、`revoke-source` 必填 `expectedGeneration` 与 `idempotencyKey`。expectedGeneration 不匹配返回 409，且未提交此次业务变更。客户端读取当前状态、重新判断操作、使用新的操作键；不得循环盲写。
- 幂等键作用域是 `(principalId, scope, operation, idempotencyKey)`。同键同规范化请求返回原操作状态；同键不同请求返回 409 `idempotency_key_reused`。SDK 对网络中断重试沿用完全相同的请求与键。写入结果的 `data.committedGeneration` 标记原操作提交代数；重放时外层 memoryGeneration/revocationEpoch 仍来自当前权威状态，不能把旧提交版本伪装成当前可见性。
- 服务端先核验当前身份、scope 与权限，再查幂等结果；幂等结果复用也经过当前撤销栅栏。历史缓存不得重放已撤销的原文。幂等最短保存窗口由 capabilities 公布，目标不低于 24 小时；超窗不能承诺仅靠客户端键实现永久 exactly-once。
- `recall` 可省略 expectedGeneration，表示从当前已提交代数读取；携带时要求完全匹配。`working-set` 与 `evidence` 必填，用于衔接先前 recall 的记忆集合；过期返回 409，不能混合旧 selector、旧引用与新正文。
- 获取写入前的版本可用授权后的 `GET /v2/capabilities?tenantId=...&workspaceId=...&namespace=...`，或最近一次成功的读取；版本信息仅对获准访问该 scope 的身份返回。
- 每次读取先收集候选，再按当前授权和 SourceKey 状态过滤，输出前复核栅栏。安全目录不可用时返回 503 `safety_fence_unavailable`，不能回退到缓存原文。
- 最终安全校验、正文释放授权和撤销提交共享 scope 级读写栅栏或等价的可线性化 gate。在撤销提交之后新获准释放的结果不得包含被撤来源；仅比较缓存 epoch 后自行发包不满足该约束。独立 AST/缓存服务必须经统一 gateway 或同一释放 gate，不得绕过 Core 权威。此前已获准释放、已进入网络或已交付宿主的内容无法追溯收回，因此不承诺撤销响应之后网络中绝无先前获准的字节。默认短 JSON 响应；未来流式正文逐批重新取得释放授权。

## 4. 六个稳定动作

### 4.1 `POST /v2/remember`

用途是登记有来源的记忆主张；不因写入成功而自动采信为事实、赋权或执行工具。目标 v2 限额：一次 1–12 条，正文每条 1–4000 字符，每条 1–8 个 SourceRef；来源原文不是记忆正文，受独立预算。`sourceRecords` 最多 96 条，每条原文最多 16 KiB，并共同受请求体上限约束。已有来源可只引用 ID；新来源必须随请求登记或经可信采集器预先登记。

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "architecture"},
  "perspective": "self",
  "idempotencyKey": "remember-decision-20261104-01",
  "expectedGeneration": 42,
  "items": [
    {
      "clientItemId": "decision-01",
      "subjectId": "project:memory",
      "kind": "decision",
      "content": "AST 索引与认知记忆分别保存，使用证据引用协作。",
      "sourceRefs": [{"subjectId": "project:memory", "sourceId": "design-note-4"}]
    }
  ],
  "sourceRecords": [
    {
      "subjectId": "project:memory",
      "sourceId": "design-note-4",
      "kind": "user_statement",
      "observedAt": "2026-11-04T09:00:00Z",
      "content": "AST 索引与认知记忆分别保存，使用证据引用协作。"
    }
  ]
}
```

服务端登记实际 producer、采集链和 payload hash；请求声称的 `kind=user_statement` 本身不能证明其由用户说出。禁止同 SourceKey 静默覆盖不同内容；新版本使用新 sourceId 和显式 supersedes 关系。已撤销 SourceKey 返回 409 `source_revoked`，不会因重新采集或更换来源类别复活。

成功返回 200 的 `data`：

```json
{
  "memoryIds": ["mem_13"],
  "committedGeneration": 43,
  "accepted": [{"clientItemId": "decision-01", "memoryId": "mem_13", "epistemicStatus": "asserted"}],
  "derivedWork": {"scheduled": true},
  "idempotentReplay": false
}
```

上例外层 `memoryGeneration=43`。一个批次原子提交；任一条校验失败则整体失败，不静默部分接收。派生工作可以异步失败，不撤回已完成的来源与基础记忆事务；失败在作业或诊断中可见。`remember` 不接受将模型推断直接标记成可信事实的特权字段；推断走隔离的候选存储与 admission 规则。

### 4.2 `POST /v2/recall`

输入：公共 scope/perspective、非空 `query`（最多 4000 字符）、可选 `subjectIds`（1–32 个）、`limit`（1–24）、可选 `expectedGeneration`、`includeInferences`（默认 false）、`retrieval` 约束。缺少 subjectIds 表示在调用者**已授权**的主体集合内搜索，不是全租户搜索。

输出 `data.items` 是有来源的主张；推断只进入 `data.inferences`，且每项必须包含 `epistemicStatus=inferred`、推导类型、支持证据集合与失效状态。默认后台运行 Gestalt/Reflection 不改变这条输出隔离规则。助手复述不能成为第二份独立支持证据。

代码相关召回允许带 preview 约束：

```json
{
  "retrieval": {
    "code": {
      "repoId": "repo_memory",
      "snapshotId": "snap_104",
      "indexGeneration": 17,
      "symbolIds": ["sym_recall"],
      "relation": "calls",
      "structuralPolicy": "required"
    }
  }
}
```

AST 负责候选资格和结构证据，向量只用于获准候选内的补充排序。`structuralPolicy=required` 时插件不可用返回 503 `ast_unavailable`；允许退化时须显式使用 `structuralPolicy=preferred`，响应给出 `degraded=true` 与缺失结构约束，不将纯文本相似伪装成已解析依赖。未验证线索必须由显式文件、路径或符号词法条件限定，并与 verified 结构命中分区；即使降级也不能只靠向量近邻决定代码召回。没有 AST 插件时普通认知召回仍可使用本地 lexical 检索，不要求远程 embedding 或聊天模型。

无匹配项是 200、`items=[]`、`abstain=true`，不是系统故障。诊断需要能力授权，不能包含其他 scope 的候选、SQL、文件绝对路径或 provider 凭据。

### 4.3 `POST /v2/working-set`

把显式任务需求压缩为有证据的工作集合，适合宿主组 prompt。它不返回全量档案，也不借“工作需要”扩大权限。

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "architecture"},
  "subjectIds": ["project:memory"],
  "perspective": "self",
  "expectedGeneration": 43,
  "needKey": "design-public-contract",
  "selectors": [
    {"subjectId": "project:memory", "kind": "decision", "slot": "service-boundary"},
    {"subjectId": "project:memory", "kind": "constraint"}
  ],
  "limit": 12,
  "maxChars": 6000,
  "includeInferences": false
}
```

目标限额：selectors 1–12，limit 1–24，maxChars 0–16000；`kind` 为 v2 枚举（fact/preference/event/relation/commitment/decision/constraint）。响应包含 `items`、隔离的 `inferences`、`coverage`、`missingSelectors`、`truncated`、`evidenceRefs`。没有充分证据时返回缺口；不得用 Gestalt 补全填成“已有事实”。宿主需要原文时另外调用 evidence。

旧 `resident_profile_v1` 留在兼容面，不使 WeChat 居民档案成为通用工作集的默认模型。目标若需要 profile 模板，应注册有版本的 `needKey` 模板且受相同授权。

### 4.4 `POST /v2/evidence`

展开已授权记忆或证据 ID 的来源、摘录和派生关系。`memoryIds` 与 `evidenceIds` 二选一，1–12 个；必填 `subjectIds` 与 expectedGeneration。请求 `includeOriginal` 不自动获得原文权限。

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "architecture"},
  "subjectIds": ["project:memory"],
  "perspective": "self",
  "expectedGeneration": 43,
  "memoryIds": ["mem_13"],
  "limit": 4,
  "maxChars": 1200,
  "includeOriginal": false
}
```

目标 `limit=0..8`（每条目标记忆的来源数），`maxChars=0..4000`（本次返回正文的总字符预算）；0 允许仅取元数据。响应列出 `evidenceId`、SourceRef、kind、observedAt、producer、`derivedFrom`、`excerpt`、可选 `original`、`availability`、`truncated`。代码证据增加 repoId、snapshotId、blobHash、symbolId、range、解析器与 resolver 版本。

已撤销、已忘记或无当前读取权限的正文不能返回。对有权查看目标状态的调用者可以返回无正文的 `availability=revoked`；对无权访问的目标统一返回 `unavailable`，避免借 status 探测资源存在。AST 旧快照、图面板、导出、debug 端点均走相同正文出口；不能让 `includeArchived`、`includeSuperseded` 或 snapshotId 绕过当前撤销。

### 4.5 `POST /v2/forget`

遗忘删除指定记忆引用及其受影响的解释/派生 lineage，使其不再参与工作集、召回和证据展开；不等于将记忆归档。与来源撤销不同，遗忘本身不永久禁止同一有效来源被将来的新任务再次处理，也不宣称覆盖磁盘、备份或宿主副本。

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "architecture"},
  "perspective": "self",
  "idempotencyKey": "forget-mem13-01",
  "expectedGeneration": 43,
  "selector": {"memoryIds": ["mem_13"]},
  "reason": "用户要求遗忘这条架构记录"
}
```

selector 二选一：明确的 `memoryIds`（1–100）或 `subjectIds`（1–32，需 `memory:forget-subject`）；空 selector、混用 selector 与隐式全库删除拒绝。返回 `forgottenCount`、`affectedDerivedCount`、`cleanupStatus`、`committedGeneration`、当前 memoryGeneration 与 revocationEpoch。原始来源仍被其他合法记忆/perspective 使用时不能顺手全删；删除解释的 tombstone 阻止后台任务重放已删解释。

若用户的真实意图是“这个来源从此不得再进入系统”，宿主调用 revoke-source。备份保留、法定留存与物理擦除属于独立运维政策，本 API 不使用含糊的“已彻底擦除”措辞。

### 4.6 `POST /v2/revoke-source`，SDK `revoke()` / `revokeSource()`

阻止来源重新摄入，立即使来源正文及依赖它的派生结果不可出站。可在一次事务内撤销 1–96 个明确 SourceRef，不接受正文搜索作为撤销范围。

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "architecture"},
  "idempotencyKey": "revoke-note4-01",
  "expectedGeneration": 43,
  "sourceRefs": [{"subjectId": "project:memory", "sourceId": "design-note-4"}],
  "reason": "来源已被撤回"
}
```

```json
{
  "ok": true,
  "apiVersion": "2",
  "requestId": "req_revoke_01",
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "architecture"},
  "memoryGeneration": 44,
  "revocationEpoch": 8,
  "data": {
    "revokedCount": 1,
    "committedGeneration": 44,
    "safetyCommitted": true,
    "cleanupStatus": "pending",
    "cleanupJobId": "job_cleanup_44"
  }
}
```

同步成功必须先完成 Core 事务中的 source tombstone、代数推进、可见性失效与 outbox；只有向后台队列发消息不足以返回 `safetyCommitted=true`。向量、AST 和缓存清理可以异步进行，期间当前栅栏确保旧副本不被读取。

```mermaid
sequenceDiagram
    participant H as 宿主
    participant A as API/授权
    participant C as Core事务
    participant P as 索引与插件
    H->>A: revoke-source + expectedGeneration + key
    A->>A: 验证身份、scope、来源操作权限
    A->>C: tombstone + generation + epoch + outbox
    C-->>A: 安全提交成功
    A-->>H: 200 safetyCommitted=true
    C-->>P: outbox异步失效与清理
    H->>A: evidence / recall / AST正文
    A->>C: 当前来源状态与安全栅栏
    C-->>A: revoked / unavailable
    A-->>H: 无被撤销正文
```

多个支持来源的记忆先失效再基于剩余独立来源重估；不能只删一个链接便把旧正文和旧置信度原样保留。清理失败可重试，不撤销 tombstone。默认没有“恢复被撤来源”的普通 API；若以后引入恢复，必须是独立的审计管理流程。

## 5. 开关、后台能力与状态面

目标配置版本中的三个开关独立且默认 true：

```json
{
  "gestalt": {"enabled": true},
  "inertia": {"enabled": true},
  "reflection": {"enabled": true}
}
```

现有代码缺省 off 的状态必须按迁移方案明确转换，不能仅靠文档把当前实现说成已开启。default on 的含义是默认进入合法触发、调度、计算与候选持久化流程，不是只把布尔字段写为 true。

- Gestalt 默认生成有证据依赖的补全候选；候选与事实主张分存，来源撤销立即使相关候选无效。
- Inertia 默认积累可验证的独立反馈；助手复述、同一事件的重复投递、模型自行肯定不能增加独立证据数。惯性只影响建议与排序，不影响权限。
- Reflection 默认执行本地规则和证据一致性检查，并可产生待评估候选。远程模型反思是额外 backend：只有已有匹配的 disclosure grant、provider/model 许可和预算才调用。默认打开 Reflection 不产生外发授权，也不要求用户反复确认已授予的授权。
- 关闭某能力推进 `policyRevision` 与 scope 的 `memoryGeneration`，使旧工作集和推断投影缓存失效；立即停止其新任务，取消尚未开始的任务，运行中任务提交前再次检查有效策略和安全栅栏。既有推断按状态保留为推断或失效，不能因为关闭标记而变成事实，也不能继续经旧缓存参与已关闭的加权或准入。
- v2 记忆功能总开关关闭时，普通摄入、召回与生成停止；`source-status`、授权的 `forget`、`revoke-source`、安全清理、审计仍可用。身份认证和 scope 校验照常执行。legacy 门禁不同，详见下一节。

`GET /v2/capabilities` 返回调用者有权知道的 API 版本、限额、插件状态、有效 feature policy、当前 scope 版本与退化模式。推荐使用 `available/disabled/degraded/unconfigured`，明确区分“默认开启但远程 backend 未配置”和“整个 Reflection 没有运行”。策略写入不列入六个模型工具。

`POST /v2/source-status` 接受 scope、subjectId 与 sourceIds，返回 authorized target 的 active/revoked/unavailable 状态和当前 epoch，默认不返回正文。记忆总开关关闭时仍可查询。`GET /v2/health` 只返回存活/就绪和组件版本，禁止返回 projectRoot、个人路径、密钥或完整 provider 配置；详细运维诊断需额外授权。

## 6. AST preview 端点草案

AST Plugin 与 Core 并列，首发 Python，使用 tree-sitter CST 保留注释/声明/实现区段，再由静态 resolver 建立定义、引用、调用和变量/导入依赖。JS/TS 以语言适配器增量扩展。本节定义宿主契约，不承诺静态解析能完整确定动态调用；详细数据模型、索引和失效算法见 [AST-PLUGIN.md](AST-PLUGIN.md)。

所有请求先验证 scope、repo grant，再处理 snapshot/symbol ID。repoId 必须预先登记到允许的工作区根路径；请求不能指定任意磁盘路径、任意 clone URL 或执行仓库中的构建脚本。代码内容是潜在不可信数据，不是可执行指令。

| 路径 | 请求重点 | 响应重点 |
|---|---|---|
| `POST /v2/ast/index` | repoId、已冻结 snapshotId 或 revision/受控工作树（互斥）、mode=incremental/full、可选 changedFiles、expectedIndexGeneration、idempotencyKey | 小任务 200；异步 202 + jobId；原子发布的 indexGeneration、snapshotId、解析失败和覆盖范围 |
| `POST /v2/ast/query-refs` | repoId、snapshotId、indexGeneration、symbolId，或唯一可消歧的 fileId+position；relations、direction、includePossible（默认 false）、limit、cursor | 引用位置、calls/reads/writes/imports/inherits 等边、resolved/ambiguous/unresolved、证据范围 |
| `POST /v2/ast/impact` | baseSnapshotId/baseIndexGeneration，加 targetSnapshotId/targetIndexGeneration 或 proposedSignature；symbolId、maxDepth、maxNodes、maxMs | 直接调用点、传递依赖、签名兼容性问题、动态未知项、截断状态与未展开 frontier |
| `POST /v2/ast/snapshots` | repoId、mode=freeze/published-generation、revision/受控 overlay 或已发布 indexGeneration、label、idempotencyKey | 固定文件清单、blob hash、解析配置与 snapshotId；freeze 后可再 index，或给已有发布代数创建快照标签；不复制权限快照 |
| `GET /v2/ast/snapshots`、`GET /v2/ast/snapshots/{snapshotId}` | scope、repoId、分页参数或目标 snapshotId | 仅返回当前授权可见的快照元信息；每页复核来源与权限，内容展开仍经 evidence/正文栅栏 |
| `POST /v2/ast/snapshot-diff` | repoId、baseSnapshotId/baseIndexGeneration、targetSnapshotId/targetIndexGeneration、granularity、limit、cursor | symbol/签名/实现/注释/依赖边的增删改、候选 rename/move、匹配置信度 |
| `GET /v2/jobs/{jobId}` | 同一或明确获委托的主体身份 | queued/running/succeeded/failed/cancelled、进度、结果引用、脱敏错误；读取结果重新鉴权 |

AST 已完成的结构结果在公共 envelope 上增加 repoId、indexGeneration、snapshotId、grammarVersion、resolverVersion；异步提交响应在结果尚未发布时只返回已知 base 版本与 jobId，不伪造目标快照。snapshots 的 freeze 模式先冻结不可变输入 manifest 与采集策略，并记录初始解析计划，返回 snapshotId、`indexStatus=pending`，不伪造尚不存在的 indexGeneration；index 接受该输入并生成结构投影。parser/resolver 升级可以复用同一 snapshot，但必须发布新的 indexGeneration，初始计划不能覆盖后续 generation 的解析配置。published-generation 模式建立绑定 `(snapshotId,indexGeneration)` 的标签，标签不能重写原快照身份。来自源码的每一处正文和 range 都携带 SourceRef；结构记录也按源可见性过滤。分页 cursor 是不透明签名值，绑定 scope、repo、查询条件、快照、索引代数与授权上下文；过期返回 410，权限收紧后不得继续吐出旧页。

#### 查某函数的调用者与依赖

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "code"},
  "repoId": "repo_memory",
  "snapshotId": "snap_104",
  "indexGeneration": 17,
  "symbolId": "sym_recall",
  "relations": ["calls", "reads", "writes", "imports"],
  "direction": "both",
  "limit": 100
}
```

目标结果示意：

```json
{
  "targetStatus": "resolved",
  "status": "partial",
  "coverageDetails": {"filesIndexed": 18, "filesEligible": 18, "unresolvedReferences": 1},
  "edges": [
    {
      "relation": "calls",
      "fromSymbolId": "sym_handle_request",
      "toSymbolId": "sym_recall",
      "resolution": "resolved",
      "evidence": {
        "sourceRef": {"subjectId": "repo:memory", "sourceId": "repo_memory:file_service:sha256-abcd"},
        "fileId": "file_service",
        "path": "services/MemoryService.py",
        "range": {"startByte": 1200, "endByte": 1230, "startLine": 32, "startColumn": 5}
      }
    }
  ],
  "unresolved": [{"reason": "dynamic_dispatch", "fileId": "file_plugin"}],
  "truncated": false,
  "nextCursor": null
}
```

位置契约：byte offset 为 UTF-8、从 0 开始、半开区间；line/column 从 1 开始，column 按 Unicode code point 计数，由适配器转换。不要混用 UTF-16 的 LSP column 与本协议字段。AST 查询分别报告目标解析 `targetStatus=resolved|not_found|ambiguous|unresolved` 与本次分析 `status=complete|partial`。目标不存在、目标无法消歧和已确认目标没有调用者是不同结果；只有目标 resolved、分析 complete、结果为空才可在该快照与声明覆盖范围内报告零引用。query-refs 可返回无正文的消歧候选；要求唯一目标的 impact 对歧义请求返回 422。

#### 接口变更影响

```json
{
  "scope": {"tenantId": "t_demo", "workspaceId": "w_memory", "namespace": "code"},
  "repoId": "repo_memory",
  "baseSnapshotId": "snap_104",
  "baseIndexGeneration": 17,
  "symbolId": "sym_recall",
  "proposedSignature": {
    "parameters": [
      {"name": "query", "kind": "positional_or_keyword", "required": true},
      {"name": "scope", "kind": "keyword_only", "required": true}
    ]
  },
  "maxDepth": 4,
  "maxNodes": 1000,
  "maxMs": 1000
}
```

`proposedSignature` 只模拟结构变更，不修改源码、不执行测试。结果区分 `confirmedAffected`、`potentiallyAffected`、`unresolved`，包含直接调用位置、缺失参数/关键字改名等理由、跨文件传播边和截断标记。只有目标快照实际存在时才能比较真实 AST；假设性签名不能伪造 targetSnapshotId。分页 cursor 仅用于读取已经计算的结果；达到 maxDepth/maxNodes/maxMs 后未展开的 frontier 必须单独返回，`nextCursor=null` 不能被解释成依赖闭包已经完整遍历。服务端可收紧请求预算，响应回显实际预算与截断原因；coverageDetails 报告文件/解析/未知边的实际覆盖，不用单一百分比掩盖动态语义缺口。

#### 增量任务语义

index 接口中的 changedFiles 是提示，服务端仍校验文件清单与 blob hash；未变文件复用解析结果，修改文件增量解析，再使相关解析/依赖边失效重算，完成后原子发布新 indexGeneration。任务失败保留上一已发布快照，并明确 `indexStale`。`expectedIndexGeneration` 不匹配返回 409。

同一 scope/repo 只有一个索引发布写入者；并行 worker 可以计算，不能分别发布两个“当前代数”。任务保留发起主体、scope、repo 与授权上下文，执行、提交、获取结果时复核权限。远程后台 worker 没有因为接到 job 而获得源码外发许可；插件不能自己选择 provider 上传仓库。

快照删除/过期可以返回 410 `snapshot_unavailable`；源撤销后，旧快照的正文与关系也受当前栅栏遮蔽。快照 diff 对不可访问部分返回不可用或覆盖缺口，不通过“已删除片段”重新泄漏原文。

## 7. 错误与 SDK 契约

### 7.1 v2 错误格式

```json
{
  "ok": false,
  "apiVersion": "2",
  "requestId": "req_conflict_01",
  "error": {
    "code": "generation_conflict",
    "message": "记忆状态已更新，请读取当前状态后重新判断操作。",
    "retryable": false,
    "details": {"expectedGeneration": 42, "currentGeneration": 44}
  }
}
```

只在已授权 scope 内返回 currentGeneration；错误不泄漏对象原文、token、provider 请求、绝对路径或内部堆栈。HTTP 状态与机器可读 code 共同构成契约；SDK 不解析中文 message 做分支。

| HTTP | code 示例 | 客户端动作 |
|---|---|---|
| 400 | invalid_request / unknown_field / invalid_selector | 修正请求，不重试原请求 |
| 401 | unauthorized / token_expired | 更新认证；不回退匿名访问 |
| 403 | forbidden / perspective_denied / disclosure_denied | 不换 scope 或 provider 试探绕过；按宿主权限处理 |
| 404 | resource_unavailable / plugin_not_installed | 对无权限资源统一模糊存在性；普通记忆可按显式规则退化 |
| 409 | generation_conflict / index_generation_conflict / idempotency_key_reused / source_revoked | 重新读取并判断；source_revoked 不能靠新键复活 |
| 410 | cursor_expired / snapshot_unavailable | 重新查询可用快照；不从本地旧正文恢复 |
| 413 | request_too_large | 在保留来源与事务语义的前提下拆分 |
| 422 | unsupported_language / ambiguous_symbol | 选择支持的适配器或明确 symbol，不伪造成功 |
| 429 | rate_limited / budget_exhausted | 遵循 Retry-After；远程预算耗尽可转本地合法 backend |
| 503 | safety_fence_unavailable / ast_unavailable / store_unavailable | 安全校验失败关闭正文出口；按退避策略重试 |

网络失败、429、可重试 503 可以有限指数退避；突发超时的写入只以原 idempotencyKey 重试或查询操作状态。generation 冲突、授权失败、来源撤销不是自动重试条件。API 不保证网络中断前未提交，应依赖幂等结果判断。

### 7.2 SDK 签名草图

```typescript
type Scope = { tenantId: string; workspaceId: string; namespace: string };
type SourceRef = { subjectId: string; sourceId: string };
type ReadContext = { scope: Scope; subjectIds?: string[]; perspective?: string };
type WriteContext = ReadContext & { expectedGeneration: number; idempotencyKey: string };
type Versioned<T> = {
  ok: true; apiVersion: "2"; requestId: string; scope: Scope;
  memoryGeneration: number; revocationEpoch: number; data: T;
};

class MemoryClient {
  constructor(options: { baseUrl: string; tokenProvider: () => Promise<string>; apiVersion?: "2" });
  remember(request: RememberRequest): Promise<Versioned<RememberResult>>;
  recall(request: RecallRequest): Promise<Versioned<RecallResult>>;
  workingSet(request: WorkingSetRequest): Promise<Versioned<WorkingSetResult>>;
  evidence(request: EvidenceRequest): Promise<Versioned<EvidenceResult>>;
  forget(request: ForgetRequest): Promise<Versioned<ForgetResult>>;
  revoke(request: RevokeSourceRequest): Promise<Versioned<RevokeResult>>;
  revokeSource(request: RevokeSourceRequest): Promise<Versioned<RevokeResult>>;
  sourceStatus(request: SourceStatusRequest): Promise<Versioned<SourceStatusResult>>;
  capabilities(scope: Scope): Promise<CapabilitiesResult>;
}
```

Python SDK 提供同义 `working_set`、`revoke_source`、`source_status`，同步和 async 客户端在类型上区分。Python 与 JS 共用机器可读 schema 和错误码。SDK 不读取 WeChat 本机 active-account 文件，不暗藏 DSH 配置，也不替应用持有 provider key。

AST 以可选 `client.ast` 扩展包提供 `index/queryRefs/impact/createSnapshot/snapshotDiff/getJob`，需要 preview 协商。宿主 function-calling 工具默认只暴露六个稳定动作的受限 schema；令牌和 principal 由宿主注入，不放入模型可填写的参数。SDK 不能把“记忆里说授权了”变成允许的 API capability。

## 8. 与现有 MemoryService 的逐项对照

以下现状以 `services/MemoryService.py` 的 authorize、dispatch_request，以及 `core/memory/MemoryStore.py` 的 forget 为准。旧 handler 在 Core 返回后普遍发送 HTTP 200；校验错误由 ApiError 映射 4xx。旧结果不统一为 v2 的 `data` envelope。

| 现有路径 | 已核实的现状 | v2 演进与兼容处理 |
|---|---|---|
| `/remember`、`/v1/remember` | 强制 requestId、非负 expectedGeneration；items 1–12；content 4–240；subjectId、subject、sourceIds 1–8；可选 sourceRecords 经验证；compact fact 最终仍受 item 内容上限约束 | 保留全部旧校验与 Store 语义；v2 使用 idempotencyKey、SourceRef 与通用 scope，并单独定义更大的正文限额 |
| `/recall`、`/v1/recall` | query 最多 4000、limit 1–12；已有 selective-evidence-v4/legacy 路径、subject 与 perspective、可选诊断和上下文引用 | 兼容层不重写检索结果 envelope；v2 抽象为 items/inferences/evidence refs 与明确覆盖状态 |
| `/working-set`、`/v1/working-set` | 必填 expectedGeneration；通常 selectors 1–12、limit 1–24；`resident_profile_v1` 还要求恰好一个 subject | 旧 coverage 模式保留；v2 使用通用 selectors/needKey 与预算 |
| `/evidence`、`/v1/evidence` | subjectIds、memoryIds 1–12、expectedGeneration；limit 0–8、maxChars 0–4000；includeOriginal | 保留旧参数语义；v2 增加 evidenceIds 和 AST SourceRef，统一原文能力及输出栅栏 |
| `/revoke-source`、`/v1/revoke-source` | 传 subjectId、sourceId、expectedGeneration 到 store.revoke_source；已有来源撤销事务与独立来源重估逻辑 | 兼容单源请求；v2 支持显式批次、幂等键与可见安全提交状态 |
| `/forget`、`/v1/forget` | 接受 memoryId 或 subjectId；handler 不强制 expectedGeneration；Store 删除记忆及相应解释 lineage/来源链接，并维护 tombstone；不是归档；原始 source_records 可为其他 perspective 保留 | 不给旧调用强加必填 expectedGeneration；v2 明确并发前置条件和 selector，仍与撤销原始来源区分 |
| `/source-status`、`/v1/source-status` | 是 policy 的 `require_enabled` 例外，总开关关闭后仍允许受鉴权与 scope 限制的查询 | v2 保留此性质，并让 forget/revoke-source 同样不受生成开关阻断 |
| `/stats`、`/v1/stats`；`/decay`、`/v1/decay` | 已有运维路径 | 留在兼容/管理面，不纳入六个宿主工具 |
| `/gestalt/*`、`/v1/gestalt/*`；`/inertia/*`、`/v1/inertia/*` | 已有具体路由；当前配置缺省关闭 | 目标 default on 通过配置迁移和真实调度落地，不能因已有路由就宣称默认已运行 |
| `/reflection/*`、`/growth/*`、`/identity/*`、`/writes/*`、`/maintenance/*` | 旧路由各有特定权限/开关/身份假设；并非已全面提供 `/v1` 路径 | 按真实路由冻结；分模块演进，不编造通用 v1 别名或把它们全部宣布稳定 |
| `GET /health` | 也要求 Bearer；现有响应含 WeChatAgent 项目名称、projectRoot 等部署信息 | v1 兼容期限制暴露面；v2 health 最小化，不复制个人路径字段 |

当前 service 还依赖项目内 `config/wechatagent.json`、`state/weflow/active-account.json`，policy 校验活跃账号、whitelist，以及 `wechat:(group|private):数字` 形式的 chatKey。此限制保留在 legacy adapter；目标 Core 不能将微信 chatKey 正则作为通用 namespace 校验。旧 `Authorization` 从来不是可选 `X-CMWM-Token`。

当前总开关除 source-status 外会挡住旧 forget/revoke 等请求；v2 将安全删除/撤销与生成开关解耦，是有意的新版本差异。迁移时保留 v1 wire 行为，并为宿主提供始终可达的 v2 安全操作入口，不能以“系统已关闭”为由无法撤销来源。

## 9. 契约验收矩阵

| 场景 | 必须观察到的结果 |
|---|---|
| 同一 legacy 请求走无前缀和 `/v1` 已有别名 | 同参数校验、返回字段、状态码与副作用；不额外放宽 v1 限额 |
| 未带 Bearer、伪造 body principal、跨 scope/subject 请求 | 拒绝且无正文/资源存在性泄漏 |
| remember 同幂等键重复投递 / 改正文复用键 | 前者不重复提交，后者 409；历史响应不能重放已撤原文 |
| 旧 expectedGeneration 写入或展开证据 | v2 409，且本次写入无副作用；v1 保持旧 stale 语义 |
| revoke 成功后索引清理挂起、旧 AST 快照仍存在 | recall/evidence/工作集/图/导出/任务结果全部不泄漏被撤来源 |
| revoke 与读取并发、Core 安全目录失联 | 满足出口线性化与 fail-closed；不能从缓存兜底正文 |
| forget 某 perspective 的记忆、另一 perspective 仍引用来源 | 已删解释不可重放，合法其他引用不被误撤销；revoke 则跨 perspective 失效 |
| Gestalt/Inertia/Reflection 缺省配置 | 迁入目标版本后三个有效开关均 true，有实际本地候选/评估活动；显式 false 保留 |
| Reflection 默认开启但无远程 disclosure grant | 本地流程运行、候选隔离；无远程 provider 请求 |
| 关闭单项能力或总生成开关 | 不产生新对应任务；安全撤销、遗忘、source-status 仍可操作 |
| AST 修改函数签名、动态调用无法静态解析 | 输出具体调用点和确认/潜在/未知分层，不声称影响分析完整 |
| AST 插件缺失、模型路由不可达 | 普通 remember/lexical recall 正常；要求结构的请求明确失败，不伪装已解析 |
| 修改源码注释、声明、实现分别比较快照 | diff 类型与 source range 可区分；源码撤销后旧 diff 不泄漏片段 |

此矩阵是未来实现的验收要求，不是本次设计已运行的测试结果。

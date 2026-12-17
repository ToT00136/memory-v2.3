# v2.3 集成参考

从 [README](../../README.md) 获取可直接运行的示例。下面记录服务生命周期、导入、检索及可选插件的实现细节。旧版宿主需要独立配置，公开仓库不附带账号环境。

## 服务生命周期与性能边界

- 幂等默认保留 86400 秒，规范源及 capabilities 一致；可通过管理员 memory 策略
  `retention.receiptSeconds` 设置 1..2592000 秒。后台每 5 秒尝试维护一次，每批最多 32 个过期
  回执及其 subject/core receipt 映射、32 个 processed outbox、32 个过期候选。忙碌 scope
  直接让行，不让维护排队阻塞请求；短数据库事务仍需同步，未承诺零锁或文件自动缩小。
  目标键到期后定点清理，不因积压阻止复用；候选每次准入即时检查年龄，不等待后台清理。
  未处理 outbox 和永久撤源栅栏不丢弃。模型 stat/glob/初始化在后台锁外准备，发布重查策略；
  不变策略/授权摘要的请求直接复用，显式策略变更仍同步生效。
- `evidence(memoryIds)` 用目标 ID 查询；`evidence(evidenceIds)` 用已释放 locator 索引。
  来源仍实时验证；旧版本在没有 locator 时发出的 ID 需先通过 recall/working-set 或
  memoryIds evidence 重新取得，不回退到全 subject 扫描。
- recall 不再同步补算 64 条。后台线程合并 scope/subject/perspective 任务，最多排队
  32 组，每批最多 8 条、每次唤醒最多 64 批；剩余可由后续 recall 再入队。
  inference 不持有 scope gate/SQLite 锁，写回重查原文/可见性/当前 encoder；撤源中的 donor
  不会被补算复活。首个 recall 不保证旧向量已经全部补齐，查看 `retrieval.indexing`。
- 配置按 inode/size/mtime_ns/ctime_ns 缓存解析结果和授权摘要，返回隔离副本；变化、
  缺失或坏 JSON 不用旧许可回退。等待 gate 后及发布前保留实时校验，热重载不是被关掉。
- JSON 编码在锁外，发布前重验配置和 memoryGeneration/revocationEpoch/policyRevision；
  版本变化丢弃旧响应。socket 写不持有 SQLite 锁，但为防止撤源后泄露旧响应，仍持有
  scope 发布栅栏（HTTP 写超时 5 秒）。同 scope 慢客户端仍会影响吞吐；未声称无限并发。
- Core 仍是 flat 向量检索，query encode 仍在前台；元数据 COUNT/规则任务也不是常数时间。
  此轮修复不等于 ANN、大规模线上容量认证或全仓 N+1 清零。

## 离线迁移与单写入者

`python -m memory_core.migration --manifest migration.json` 默认只读规划；加 `--apply`
才发布。清单提供 source、account、chat、scope、subject_map，**必须提供 state_dir**
（清单字段或 CLI `--state-dir`，两处同时提供且不同会拒绝）。state_dir 就是服务的
`--data-dir` / `MemoryApplication(..., state_dir=...)`，不再是目标 scope 目录。

Python 入口 migrate(source, state_dir=..., account=..., chat=..., scope=..., subject_map=...)
在内部固定派生 **state_dir/v2/digest(scope)**。调用方不再计算摘要或拼目录；旧 destination
参数/清单字段明确拒绝，而不是兼容到一个服务读不到的位置。目标 scope 目录必须尚不存在，
state_dir 可以是已存在的服务数据目录，但切换/发布前仍须冻结相应写入者。

报告始终带 stateDir、destination、layout=memory-service-v2（dry-run 也有，不创建目录）。
MemoryApplication 的 state_dir 使用同一个值；直接构造 V2Service 时传 state_dir/v2。
MemoryApplication(root) 省略 state_dir 仍是 root/state/memory，工具没有修改这个宿主默认，
也没有自动发现/改接真实服务。升级脚本和 HTTP 回归都已改用新接口，不再手拼 scope 目标。

目标含名为 state 的父目录时，只对内部派生的**确切目标**显式豁免 checked_path 的
state 限制；源库/清单文件、其他 state 子路径不随之豁免，junction/symlink 检查不跳过。
这让标准服务目录可迁入，但仍只从操作者准备在 state 之外的离线副本读取。

迁移保留原 memory/source 内部 ID、主体映射、perspective、活动与历史记录、
归档、纠正链、tombstone、审计和来源支持关系。缺失原文继续缺失；旧推断不会升级成事实。
全局 Reflection 调用/预留预算不属于某个 account/chat，不导入新 scope；报告列明这两张表。
未知扩展表或不兼容列会拒绝发布，而不是静默丢弃。源库不修改，不读取账号发现路径。
源库/清单的 state 路径、链接路径和已存在目标均被拒绝；派生服务目标的定点豁免见上。
这里只处理显式准备的离线副本，本轮实际执行也只用合成目录。

### generation 的唯一权威与落盘校验（2026-11-06）

memoryGeneration 唯一取自当前存储 owner/chat 的 scopes.generation；v2_state 只保存
revocationEpoch、policyRevision 等独立状态，不保存第二份 memory generation，也没有
缺表/缺行回退为 1。generation=0、epoch=1 可以合法共存，不应为了“对齐”而强行设成相等。
版本读取使用一条 SQL 同时取三个计数器，缺失或非法值显式 503 safety_fence_unavailable。

正式迁移工具原已有复制源 scope generation 的逻辑；现额外把 sourceGeneration 和
唯一权威字段写进无正文的报告。复制期间关闭 staging 的后台维护，持有 gate/Store 锁，
避免维护在线程间交错 commit/过期处理。完成事务后关闭 Runtime，再用独立只读连接
重读对应 scope 的 generation/epoch/policy revision，与报告逐项比对；不符不发布，
.pending 副本保留。回滚也只校验报告绑定的确切 scope，不再取任意 scopes 第一行。

启动现在区分全新库与已有 v2 元数据：
- 全新库的 v2 DDL、初始 scopes/state/history 行在显式事务内共同提交，失败一起回滚。
- 已有任意 v2_* 表却缺 state 表/单例行或合法版本，拒绝启动，不自动补零/补一。
- 有旧 scopes/事实、没有完整 v2 元数据的 legacy 文件要求显式离线迁移，不作为新空库
  启动。手工只建 v2_ids/v2_sources 不构成迁移，不据此恢复版本/撤源证明。
- 上述拒绝不提供“改一条 generation 就算导入成功”的路径；旧数据的 owner、主体映射、
  来源/撤源、历史与所有者交接仍要通过正式迁移流程。

Core 返回 stale 或不等于本次期望 generation 时，v2 现返回
503 store_generation_mismatch（retryable=true，details 带 expectedGeneration/storeGeneration）。
在此之前不排索引、不生成推断、不发布 evidence locator，更不会改写成 200 空 items +
abstain=true；任一视角发生这种内部错误，跨视角整次失败。客户端显式传旧
expectedGeneration 仍是 409 generation_conflict，与内部状态异常区分。

[Python 3.13 sqlite3 事务文档](https://docs.python.org/3.13/library/sqlite3.html#transaction-control)
说明了 executescript 的隐式提交规则；本次用显式 BEGIN 将 v2 初始化组成一个事务，
而不是假定 DDL 都随后续 DML 回滚。合成故障注入验证原初始化失败会留部分表、现在完整
回滚；这不等于已经确定用户所报“只有两个手建表”的运行路径。成功构造后的 commit
和正式迁移的 generation 复制原本就存在，不能把报告中的路径/进程差异归因成默认值 1。

全部验证只使用合成库：generation=0/7 迁移后重开可召回，授权变更后 API/Store 同步前进，
HTTP 入口使用明确 state_dir，两轮 app.close()/重建前后核对同一个目标数据库与落盘版本，
关闭后篡改 staging 版本被拒绝发布；未打开或修补真实 state，未重启真实服务进程。

`adapters.ownership.Ownership` 是两个入口共用的持久所有者登记：
`legacy → frozen → v2`。所有参与者必须先接入相同的登记库/lease；切换事务与整个
调用共用锁，禁止双写。`HostMemoryAdapter.call_legacy` 将六操作旧请求转换到 v2；
`call_v2` 使用同一所有者。未迁移前原生 v2 写入拒绝，切换后两个入口读同一 scope。
仍直连旧 Store 的未改造进程不受这个登记库控制，切换前必须停止它们；本轮未操作此类进程。

rollback 接受报告里的 destination；对标准 state 目录同时传入同一个 state_dir，CLI 为
`--rollback` 加报告目标路径、`--state-dir` 加服务数据目录。默认只预演，加 `--apply`
才将未改变的迁移目录移到同级 retired 目录，源库保持原样。工具先检查目标是该 state_dir
下的 v2/64位摘要，再读取报告核对 scope 派生路径；错 state_dir/scope 都拒绝，豁免不外扩。若 generation、epoch 或
policy revision 已改变则拒绝回退，避免丢弃切换后的写入。此时需要先冻结并做增量数据
协调，工具不声称实现任意新写入之后的自动逆向迁移。失败 staging 目录不发布。

无需准备任何数据的演练入口：

```powershell
python -m scripts.rehearse_upgrade
```

它只创建 `runtime/test-data` 下的新目录，自动生成合成库，完成 dry-run、升级、
旧新共享读取、冻结、回滚和恢复 legacy 所有者。没有接受真实源库的命令行参数。

## 一条命令批量导入全部 legacy scope

操作者先准备不在任何 state 目录中的一致离线 SQLite 副本，并冻结需要交接的旧写入者。
将副本放到 work/legacy-memory-copy.sqlite3
后，以下一条命令完成自动 scope/主体映射、复制、提交验证与服务配置生成：

```powershell
& 'python' -m memory_core.import_legacy --source-copy work/legacy-memory-copy.sqlite3 --state-dir work/imported-memory/state --expected-memories 100 --apply
```

示例假设副本有 100 条记录，请按实际数量填写。去掉 --apply 即默认只读规划，不创建目标、不读取事实正文/向量；--expected-memories
按所有 memories 行计数（含历史/非活跃），不把它称为活跃可召回数或质量指标。缺省不限定
数量，设置后不符则在写任何目标之前拒绝。命令不扫描账号目录、接真实宿主或启动服务。

- 自动枚举离线副本全部 account/chat，在 local / legacy-import 下为每个绑定派生独立的
  chat-摘要 namespace，并自动建立 legacy-subject:原内部ID 的外部别名；可显式指定 tenant/
  workspace。原 perspective、来源、tombstone、历史和 generation 保留，不把第三人称历史
  或 assistant 原文挤进 Codex 的 self。源 subject 要求规范 64 位 ID，单 scope 最多 32 个；
  超过 256 scopes、不兼容 schema 或未知视角明确拒绝，不静默漏掉记录。
- 规划与实际复制使用同一个只读 SQLite 事务快照；每个 scope 复用 migration.py 的复制
  内核及关闭后的持久校验，并复核行数。全部成功后才将整个新 state_dir 一次发布；中途
  失败只保留 .pending 诊断副本，既不发布半套配置也不覆盖已存在目标。
- state_dir/memory-import.local.json 是可供 memory_service 使用的注册配置，按实际视角
  设置 defaultRecallPerspectives，给映射后的主体 memory:read/evidence；只引用 tokenEnv
  MEMORY_IMPORT_TOKEN，不生成、读取或打印 token 值。服务启动时由操作者环境提供 token。
  原始账号/chat/subject 绑定只写私有 memory-import.json，不在 stdout 中回显；两种输出
  都被 .gitignore 和干净导出检查禁止入库/打包。
- state_dir 必须与之后服务 --data-dir / MemoryApplication.state_dir 完全相同；服务配置
  用该目录下生成的 memory-import.local.json。导入不会自动修改客户端配置或全局 MCP
  数据目录；不同原 chat 保留不同 namespace，调用方仍须按生成配置选择授权 scope。

未产生后续版本变更时整批回滚：

```powershell
& 'python' -m memory_core.import_legacy --rollback work/imported-memory/state --apply
```

同样去掉 --apply 只规划。先核对全部 scope 的目录清单、版本和各自迁移报告，再整体
移到同级 rolled-back 目录；任何 scope 新增/缺失或已改变就拒绝，要求先冻结并协调，
不做删除或任意增量写入后的自动逆向迁移。sourceUnchanged 表示工具没有写源库，不是
外部写入者已被冻结的证明。验证时使用合成数据和隔离目录。

## 认知任务与远程 Reflection

- 注册 AST 后，remember、索引发布、recall/working-set 自动执行有界关联任务。
  记忆正文中的 `api.py::send`、`src/client.ts::run` 是显式结构选择器；不根据向量相似度
  猜出精确代码关系。缺符号、歧义、旧快照均保持 unresolved/partial 或产生待复核候选。
  关联任务有游标、96 记录上限、来源栅栏及 subject/repo 授权检查。
- `memory_core.tasks.RemoteReflectionTask` 默认 `enabled=False`；本地规则保持默认后端。
  启用需要显式注入 ModelRouter、token provider、model alias、`permit` 和输出上限，
  并传给 `V2Service(..., remote_reflection=task)`。Core 宿主也可显式给已创建的
  `app.v2_service().remote_reflection` 赋值。没有读取配置中的密钥自动启用的逻辑。
- Router 对 source-bearing 请求仍要求在线 disclosure authority；静态 grant 不够。
  Router 的持久 token 预算覆盖每个尝试，远程任务在返回后再次检查许可、来源和版本。
  输出只能是 pending/inferred 候选，不写 canonical fact，不执行模型工具。

## AST

- 支持 Python，以及 `.js/.jsx/.mjs/.cjs/.ts/.tsx`。Python 使用标准库 AST；JS/TS
  可选安装 tree-sitter 与对应 grammar。缺依赖时自动使用标准库 tokenizer，明确
  `partial_js_ts_semantics`；即便 tree-sitter 校验语法，当前 JS/TS 解析器仍是保守子集。
- `index` 和 freeze snapshot 可指定 `revision: "HEAD"` 或 Git commit/ref。
  只读取 Git 对象，不 checkout、不执行 hooks/filter、不触碰 index。普通仓库 `.git`
  或注册在仓库内的 `gitDirectory` 可用；外部 worktree gitfile、alternates、链接和
  submodule 不自动放宽。快照记录解析后的 Git commit，而不是仅记 ref 文本。
- SDK `client.ast.index_async(request)` / JS `client.ast.indexAsync(request)` 通过
  `/v2/ast/index` 的 `async: true` 入有界队列；沿用 `/v2/jobs/<id>` 查询状态。
  默认仍同步。关闭等待 worker，重启将遗留 queued/running 标为 interrupted，
  不持久化或重放旧凭据。修改仓库注册且已有 worker 时需要服务重启。
- `V2Service.watch_repository(scope, repo_id, authorization, interval=1.0)` 是显式
  宿主 opt-in，默认不启动 watcher。它使用原有固定句柄采集、变化检测、异步队列，
  每次采集与提交重新授权；未授权或关闭的 scope 不继续索引。
- 限额：文件数、单文件/总字节、每文件/总代码节点、edge 数、索引时间、队列长度。
  达限不发布半个 generation。压力用例包括 300 文件、多代发布、缓存重用、文件/节点
  限额、队列饱和及 worker 生命周期；不把它称作长期线上大仓库性能认证。
- 类型推断、LSP、editor overlay、OS 级解析隔离仍不是当前实现范围。

## Router 管理与计费

管理接口复用 Router Bearer；profile CRUD 需要 admin 且授权覆盖该 profile 的所有 scope：

| 方法 | 路径 | 语义 |
|---|---|---|
| GET / POST | `/router/v1/profiles` | 列表 / 创建完整 profile（revision=1） |
| GET / PUT / DELETE | `/router/v1/profiles/<id>` | 读取 / 完整替换 / 删除 |
| GET | `/router/v1/usage` | 当前 scope 统计；非 admin 只能看自己 |

PUT/DELETE 要求 `If-Match` 等于当前 revision；PUT 的新 revision 必须加一。
被路由引用的 profile 不能删除。CLI 的 CRUD 原子写回显式 config 文件；嵌入模式若
没有注入 `config_sink`，变更只在进程内生效。配置持久化失败不切换内存配置。
实际 provider secret 不出现在管理响应中；只使用注册的 `secretRef`。

每个 modelMap 条目可选 `pricing`：`currency`、`revision`、`inputPerMillion`、
`outputPerMillion`，以及可选 `cachedInputPerMillion`、`cacheWritePerMillion`。
价格为管理员提供的非负十进制值，不访问报价网站。账本保存当时的 profile/价格版本，
统计输入、输出、缓存 token 与分币种**估算费用**。缺 usage 的尝试保留预留预算；
缺价格不报免费；不同币种不相加。没有真实厂商账单对账。

## 宿主与旧图消费者

- Python：`adapters.host.HostBinding / HostMemoryAdapter`，三个宿主类型使用同一转换与
  所有者实现。独立已验证事件仍使用 `adapters.channel.ChannelMemoryAdapter`。
- JS：`adapters/host-memory.mjs` 提供六操作 `createHostMemory` 和现有 native 生命周期
  `createV2TurnBridge`。`platform/.../memory-bridge.mjs` 统一选择入口；
  `native-context.mjs` 只读取显式注入的 `ctx.get('trustedMemoryV2')`。
  缺配置或 `enabled !== true` 完整保留旧工厂，不发现或读取 v2 凭据。
- trustedMemoryV2 需要 client、bindingForChat、ownerLease、verifyObservations；
  自动选记忆还需要 selectItems。未提供 selector 时不自动提取或调用模型。
  提交失败不回退旧写入。legacy-only growth/residency 内容不会混入 v2。
- 旧图服务支持 `--v2-config`：配置含 `enabled:true`、`baseUrl`、`tokenEnv`、`scope`、
  `subjectIds`。`V2GraphReader` 通过 SDK working-set 转换原 `memory-graph-live` 格式，
  不直读 legacy DB、不向浏览器暴露 token、不请求来源原文。跨请求 generation 改变即拒绝
  返回混合快照。默认不传该参数，旧图路径保持不变。

## Codex 与预留客户端的本地 stdio MCP

统一实现为 adapters/model_memory_mcp.py；不是厂商模型 API provider，也不另开 HTTP 服务。
全部通过现有 MemoryClient/V2Service/ScopeRuntime 的授权、版本、来源和持久化路径。
入口、实现和测试均纳入版本控制，不依赖运行时扫描 adapters 发现新文件：

| 客户端标识 | 薄入口模块 | 默认 scope workspaceId |
|---|---|---|
| codex | adapters.codex_mcp | codex（保留原值） |
| claude | adapters.claude_mcp | claude |
| gemini | adapters.gemini_mcp | gemini |
| deepseek | adapters.deepseek_mcp | deepseek |

Codex 旧脚本 scripts/codex-memory-mcp.py 继续有效；其 CodexMemoryMCP 类、旧 scope、
principal 名、credentials.json 格式和 codexSourceId 返回别名保留。四入口只固定 profile，
不重写读写、错误处理或协议循环。统一返回 sourceContainerId，Codex 另保留旧别名。
预留入口是可执行代码而非 TODO；例如只查看帮助、不访问数据：

```powershell
python -m adapters.claude_mcp --help
python -m adapters.gemini_mcp --help
python -m adapters.deepseek_mcp --help
```

正式 stdio 启动必须显式指定 --data-dir，可给 --resource-dir 选本地资产。
通用模块 adapters.model_memory_mcp 要求 --client；固定入口不允许用该参数切换 profile。
同一 profile/data_dir 的多进程共享记忆；不同 profile 即使同 data_dir 也分 workspace，
不会自动读取 Codex 或其他 profile 的记忆。profile 是宿主配置标签，不是厂商身份认证；
模型工具参数不能覆盖 scope、client_id、主体或凭证。没有自动发现/迁移其他客户端历史。

工具为 memory_search/remember/forget/status；assistant 来源仅接受 kind=event，user 是
caller-reported 自述标签，不把助手总结冒充用户事实。原 memory-mcp 的只读桥仍只提供
memory_search/memory_capabilities，没有被默认升级为写入口。

### UTF-8 与 result 契约

复现环境 ACP=cp936、utf8_mode=0：原测试 subprocess 文本管道没有 encoding，发送的
中文是 GBK；服务严格 UTF-8 解码后回 -32700 parse_error、id=null，根本没执行写入，
合成数据目录未创建。故该次“没有 result”不是成功写路径遗漏 return。
测试现固定 text=True, encoding="utf-8", errors="strict"；不靠 PYTHONUTF8=1 掩盖问题。

有效 tools/call 成功统一返回 result.isError=false、structuredContent 和同内容的 JSON
文本，保留请求 id。memory_remember 先检查有效 memoryGeneration、committedGeneration
及一个非空 memoryId，再报告成功。API/IO/SQLite/无效后端响应等执行错误统一放在
result.isError=true，带稳定 code/retryable，避免 KeyError/异常原文或凭证路径泄露。
请求错误现在分开保留 code：initialize_required（先握手）、unknown_tool（工具名/列表）、
invalid_tool_arguments（inputSchema）；未经类型标记的后端 ValueError/TypeError/KeyError/
AttributeError 为 memory_internal_error，不再误导为输入错误，也不按异常原文猜 code。
非法 UTF-8/JSON、未知协议方法仍是 JSON-RPC error，不伪造成功 result；坏帧后下一个
合法中文写入可继续成功。[MCP 工具规范](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)
区分工具执行错误和协议错误，本实现按这两条路径测试，不承诺强制进程崩溃时仍能回复。

11 项 Codex 回归与 5 项共享入口回归覆盖真实 stdio 合成库往返、两种子进程模式、中文/
emoji 路径、失败/畸形响应、跨 profile 隔离、Codex 兼容，以及注册入口必须被 Git 跟踪。
Git 跟踪检查在开发 checkout 生效，source archive 不要求携带 .git；不是动态代码沙箱。
没有安装/改接真实 Claude/Gemini/DeepSeek/Codex 客户端，也没有调用厂商 API；协议和
数据回归不等于真实宿主联调认证。

## 独立模型管理界面 Memory Switch

这是本项目 Router 的独立本地管理页，不是 CC Switch 的插件，也不接管 Codex、Claude、微信、QQ 或 DSH 的真实配置。
交互组织参考 [CC Switch 官方界面说明](https://github.com/farion1231/cc-switch/blob/main/docs/user-manual/en/1-getting-started/1.3-interface.md) 的侧栏、供应商卡片和编辑/切换动作；实现与图标为本仓独立代码，没有引入其桌面运行时。

### 打开方式

公开版建议先使用命令行演示。可选的 Windows 启动器需要项目运行时或环境变量 MEMORY_PYTHON 指向可用的解释器。

- 双击根目录 `打开模型管理.cmd`。它通过 `scripts/Open-ModelManager.ps1` 启动隐藏的合成演示进程，使用系统分配的空闲端口，再打开默认浏览器。不碰已有服务的端口或进程。
- 需要持久保存时，双击 `打开模型管理（正式）.cmd`。该薄入口复用同一 launcher，
  用户实际执行后才创建 `runtime/model-manager/router.json` 和 `admin.token`；配置优先用
  明确保留的本地 `examples/router.local.json`，缺失时回退到随仓 `router.example.json`。
  本地覆盖、生成配置/Token/账本全部忽略提交，不进入干净 bundle。
- 命令行：`python -m services.model_router --demo --port 8789`，打开 `http://127.0.0.1:8789/manage/`。
- 正式配置：`scripts\Open-ModelManager.ps1 -Config .\examples\router.example.json`。这只是用法说明，本轮未启动正式实例。启动前自行提供配置声明的 `MODEL_ROUTER_ADMIN_TOKEN`；示例的管理员与生成请求凭证分开，管理员没有外发 grant。
- 已有 Router 在 `/manage/` 提供同一页面；通过 `--config` 启动时，UI 保存会原子写回该显式配置。没有 config_sink 的嵌入模式只在进程内保存。

启动脚本把 PID、URL 和日志放在当前 checkout 的 `runtime/test-data/`，不创建或读取账号 state。演示使用内存账本和 fake transport，既不解析真实 provider secret，也不执行生成请求。启动脚本输出该实例 PID，关闭浏览器不等于结束服务器进程。

正式启动默认不打印管理员 Token、不触碰剪贴板。需要连接时可由操作者显式用
`scripts\Start-ModelManager.ps1 -ShowToken` 或 `-CopyToken`，再粘贴到页面的连接框；
这两个开关会主动显示/复制本机凭证。`-ResetConfig` 使用同目录原子替换，并保留旧配置备份。
本轮只验证正式脚本静态边界及 PowerShell 语法，没有执行正式启动、读取本地覆盖或 Token；
功能 HTTP/保存链路使用合成配置与 fake provider 测试。

### 日常操作

1. **连接**：正式模式输入 Router 管理员 Token；凭证必须带 admin 角色。Token 仅留在当前页面内存，不写 localStorage、URL 或导出文件。演示模式自动连接自己的合成管理凭证。
2. **选择模型用途**：用途来自当前凭证获准管理的既有 route alias。改变下拉框只切换查看对象，不修改路由。
3. **编辑供应商**：修改显示名称、备注、地址、协议、`env://` 密钥引用，以及实际模型名、上下文/输出上限、工具/流式能力和可选价格。已有 ID 和调用别名保持稳定；复制可创建新的 ID。
4. **检查配置**：只调用本地结构校验，不写文件、不做 DNS、不询问模型列表、不发生成请求；不把“校验通过”展示为“上游在线”。
5. **设为首选**：明确确认当前用途与目标供应商。默认替换该用途的候选列表；勾选时保留旧候选并启用有界备用尝试。切换只影响后续请求，不改其他用途，不新增外发授权。
6. **删除/导出/用量**：仍被路由引用的供应商拒绝删除。导出仅含可见 profiles/routes，不含管理员 Token 或实际 key。用量只显示账本已有记录，未计价与未知 token 不显示成免费。

Base URL 包含 `/v1` 时，默认端点会相应改为 `/chat/completions` 或 `/messages`，避免重复拼接 `/v1`。私有网络和 HTTP 仍需在高级设置显式开启。这里的协议选择是 Router 已支持的 Chat Completions / Messages 子集，不代表 Responses、全部多模态或厂商扩展已经支持。

路由是共享配置：管理凭证及目标供应商必须覆盖该路由影响的所有 scope，不能用单 scope 管理员修改其他空间共用路由。配置和切换都带 revision / If-Match；冲突保留表单输入并要求刷新，不静默覆盖别的窗口。

### 页面与接口

- `/manage/`：供应商、用量和连接三个视图；`services/model_router/ui/` 为离线 HTML/CSS/ES module 资源，无 CDN、外部字体或前端构建依赖。
- `GET /router/v1/session`：经过认证的管理员自身 scopes/aliases 和保存模式，无 provider secret。
- `GET /router/v1/routes`：当前管理范围内的路由。
- `POST /router/v1/routes/<alias>/activate`：body 为 profileId、可选 keepFallbacks；If-Match 为当前路由 revision。
- `POST /router/v1/validate-profile`：不保存的 profile 结构校验。
- 原 profile CRUD 与 usage 接口保持，新增可选 displayName/notes 元数据。
- 静态资源/浏览器管理请求检查本机 Host 和 Origin，CSP 不允许 inline script、第三方脚本或页面外连。正式 ui-bootstrap 不发任何自动登录凭据；只有纯演示实例返回它自己的合成 token。

### 设计与验证边界

浅灰画布 `#F5F7FA`、白色面板 `#FFFFFF`、墨色正文 `#182431`、青色操作 `#087F8C`、浅青选中态 `#E6F4F3`、分隔线 `#DBE2EA`；深色主题使用同一语义 token。字体使用 Windows 本地 Segoe UI / 微软雅黑回退，避免联网。左侧固定导航、中心供应商卡片、可滚动编辑窗口与固定操作栏，提供窄屏断点、键盘焦点、原生 dialog、错误焦点和 reduced-motion。

设计检索最初匹配到不适合的 FAQ landing 模式，未采用；缩小为 Developer Tool / IDE 后使用清晰层级、紧凑工具界面与可选深色的建议，布局以用户给出的 CC Switch 参考为准。

测试覆盖本机 HTTP 接口、表单逻辑、模拟 DOM 事件和 wheel 资源。模拟 DOM 不验证实际页面布局。


## 2026-11-05：语义检索、UTF-8 与单源契约

### 本地语义检索接入主 API

`MemoryApplication` 把自己的 resource-dir 传给 V2Service，legacy 与 v2 均通过
`core/memory/StoreFactory.py` 构造同一个 MemoryStore 实现，并使用同一份本地 embedding
选择策略。默认 `embedding.backend=auto`：在显式资源根目录下寻找
`models/bge-small-zh-v1.5` 和 `runtime/vendor313`（非 3.13 使用 vendor）；不下载模型、
不发现通道账号、不请求远端 provider。成功的 CPU ONNX session 按资源版本共享，
不为每个 scope 另载入一份。找不到模型或初始化失败时明确返回 lexical 状态及原因。

可显式设置：

```json
{"memory":{"embedding":{"backend":"onnx","semanticThreshold":0.55,"reindexBatchSize":64}}}
```

`backend: lexical`、`backend: none`、`enabled: false` 或整个 `embedding: false` 禁用向量。
相对 modelDir/vendorDir 以 resource-dir 为基准；旧配置若依赖工作目录，应指定同样的
resource-dir 或改用绝对路径。直接嵌入 V2Service 可传 `resource_dir=...`，不会猜上级目录。

capabilities 的 retrieval 不再硬编码：有 encoder 为 hybrid，无 encoder 为 lexical；
embedding 字段给出真实 backend、模型名、维度、128-token 截断上限及可用性。
recall 返回 retrieval 状态和每条候选的 lexicalHit / semanticScore，可以区分子串命中
与纯向量命中。Core 继续做阈值准入和词法/向量排名融合，不把相似度写成新事实。

旧 v2 记录缺向量或模型/维度不同，召回前最多补算 reindexBatchSize 条，只更新可丢弃的
向量索引，不改正文、provenance、来源或事实 generation；索引尚未完成时显式 remaining/partial。
此操作只在被授权的 scope/subject/perspective 内执行，写回前再次检查正文/活动状态。
本轮仅在合成库验证，没有打开真实用户库补算。

v2 原有的额外 SELECT * 全表子串补扫和逐命中重载已移除；候选公开 ID、claim 和惯性
装饰改成批量查询，规则/工作集的事实投影不取 vector_blob。Core 原有的 scope 级平铺
向量扫描及 provenance 检查仍存在，没有宣称实现 ANN 或把全项目所有查询变为常数次。
同时修复旧/异模型维度混杂导致的矩阵组装问题。

FTS trigram 对少于三个 Unicode 字符的匹配限制见
[SQLite 官方说明](https://www.sqlite.org/fts5.html#the_trigram_tokenizer)。这里没有把任意
中文 bigram 拆开 OR 成命中，也没有用手工“坚果=花生”规则冒充语义检索。

### 单源 wire，明确不同层的职责

`core/contracts/memory-v2.schema.json` 是规范源，生成两个 SDK 的 schema、请求类型、
类型声明、操作/别名路由和 wire 数据模块。服务端的字段白名单、capability/safe action
映射、v2 合约限额读取同一规范。公开 SourceRecord.kind 仍是来源类别字符串，不误用事实 kind。

```powershell
python -m core.contracts.generate --write
python -m core.contracts.generate --check
```

生成物不手改；正常检查及 unittest 会检测生成物偏离。JS SDK 包清单包含生成模块依赖，
wheel/sdist 也收录规范和生成物，避免源码可用而安装布局缺文件。

执行/撤源的字段、标识符、长度/数值界限、结果枚举、签名 domain 和 canonicalization
规则由共享数据驱动；Python/JS 运行同组边界/变异用例，并验证真实 JS HMAC 可由 Python
验签，篡改和 transport token 替代失败。JS 现在在签名前就拒绝 Python 原本不会准入的
不完整执行元数据；旧正向测试样本已补全为合法 typed result，负向断言保留。

JS 执行签发器与 Python 验签器不是互相替代的同一角色，JS 撤源控制器也不拥有 SQLite
写权限。Python 继续是凭证/许可和持久化变更的权威；形状通过不授予权力。legacy/v1 与
v2 保留各自 wire adapter 和隔离的数据目录，底层算法、构造、模型选择及共用校验收敛，
没有在未经迁移的情况下把旧/新库合并。另修复了 v2 16K 来源文本被 Core 的 legacy 1200
限制过滤的问题，限制现在来自选定合约，不再靠 v2 全表扫绕过它。

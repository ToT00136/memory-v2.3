# AST Plugin：代码结构层设计

本文是目标架构与接口草案，不表示现有仓库已经实现这些能力。ConversationMemory 的认知层 Memory Core 保存意图、历史决策、约定、工作集和可撤销证据；AST Plugin 与它并列，负责特定仓库、特定版本的代码结构。两者以版本化 evidence 协作，不共享“谁有权执行工具”的决定权。

AST Plugin 可选部署和启用。启用后的首批必支持语言是 Python；未启用 AST 时 Core 仍可独立工作，但不得把纯向量检索标成“结构已验证的代码命中”。Gestalt、Inertia、Reflection 在 Core 中默认全部开启，各有独立关闭开关；AST 的启停不改变这三个默认值。Reflection 默认执行真实的本地规则与一致性检查，远程模型分析另受 disclosureGrant 和持久化预算控制。

## 1. 能力承诺与可证明的边界

| 用户问题 | 结构层产出 | 必须同时展示的限制 |
|---|---|---|
| “谁调用了这个函数？” | 绑定到目标符号的调用位置、导入别名链、可能的间接引用 | 动态分派、反射、猴子补丁、运行时装饰器替换等可能无法静态确定 |
| “它依赖哪些变量、导入哪些模块？” | read/write/capture/import 边、作用域、导入来源、对应 source span | 这是静态依赖；不声称得到了所有运行时值或副作用 |
| “签名改了，哪里要改？” | 在所声明覆盖范围内，所有可静态识别的受影响位置及原因 | 动态未知项、忽略目录、外部调用者、解析失败和预算截断都必须列出 |
| “哪些是注释、声明、逻辑？” | 可重叠的结构区段与语义标签 | 声明可能包含运行语义；docstring 不能简单当作注释删除 |
| “排除长得像但无关的代码” | 按 scope、版本、符号、关系和语言过滤，再做检索融合 | similarity 只能提供候选或排序信号，不能单独建立代码关联 |
| “两个版本究竟改了哪里？” | 不可变快照、结构差异、旧新两侧精确区段和文本补充差异 | 结构差异不等于行为等价证明，移动匹配可能有歧义 |

`exact` 只表示：在指定快照、语言语义、解析器与 resolver 的覆盖范围中，这个引用的绑定唯一可确定。它不表示“此调用必定发生”，也不证明源码内容或注释是真实事实。不能静态证明的目标保留为 `ambiguous` 或 `unresolved`，不能为了提高覆盖率伪造 exact 边。

## 2. 技术选型与分层

```mermaid
flowchart TD
    R["已注册的只读仓库 / 隔离的编辑器 overlay"] --> S["冻结文件 manifest 与内容哈希"]
    S --> P["tree-sitter：CST、注释、错误恢复、增量解析"]
    P --> L["语言适配器：声明 / 引用 / 作用域 / 结构区段"]
    L --> B["Python scope + import resolver"]
    B --> O["可选类型服务 / 受控 LSP"]
    B --> G["staging：版本化符号、引用、依赖边"]
    O --> G
    G --> A["原子发布 indexGeneration"]
    A --> Q["query-refs / impact / snapshot-diff"]
    Q --> E["带 source provenance 的结构证据"]
    E --> M["Memory Core evidence 引用 / 结构约束检索"]
```

### 2.1 解析器不等于调用图

tree-sitter 提供具体语法树 CST，适合保留注释、源码位置、不完整编辑和增量重用；单独使用它不能得到可靠的跨文件语义调用图。Python 适配器在 CST 之上建立词法作用域、声明表、import/export 表、引用表，再用静态 resolver 解析目标。

可选使用与目标 Python 版本匹配的 `ast`、`symtable` 做语义交叉检查，绝不 `exec`、`eval` 或 `import` 被索引项目。标准库 `ast` 描述语法节点及位置，`symtable` 提供标识符作用域信息；两者仍需本项目实现跨文件导入解析与依赖分析。[Python ast 文档](https://docs.python.org/3/library/ast.html)、[Python symtable 文档](https://docs.python.org/3/library/symtable.html)

语言版本必须写进索引 manifest。宿主 Python 不能解析的目标语法不能悄悄当成旧版语义处理：保留 CST 与 parse diagnostic，降低覆盖状态。解析 worker 要限制文件大小、节点数、嵌套深度、CPU 和内存，避免畸形源文件耗尽服务。

### 2.2 Python 首批语义范围

- 支持 module、class、function、async function、lambda、参数、局部变量、global、nonlocal、闭包捕获、推导式与匹配绑定等目标语言版本中的作用域规则。类作用域与闭包作用域不能套用同一条名称查找规则。
- 解析 `import x`、`import x as y`、`from x import y as z`、相对导入、包的 `__init__.py`、静态可枚举的导出和重导出。搜索根由受信任的 repo 配置提供，禁止执行项目来读取 `sys.path`。
- 将 TYPE_CHECKING 分支、条件导入、星号导入、动态 `__all__`、命名空间包冲突和缺失依赖标记为条件边、候选集合或 unknown。已明确配置的静态 stub 可提供额外符号信息，其版本也进入解析上下文。
- `Name` 的唯一绑定、静态模块属性、可证明的别名赋值等可生成 exact 引用；实例方法、描述符、动态属性和高阶函数需要类型或数据流证据。仅“类里有同名方法”不足以确定 `obj.method()` 的目标。
- `getattr`、`importlib` 动态名称、`eval/exec`、插件注册、运行时注入、重载与猴子补丁保留动态标记。即使有常量字符串提示，也区分候选推断与可证明绑定。

`calleeBinding=exact` 与 `runtimeTarget=unknown` 可以同时成立：例如函数名静态绑定唯一，但装饰器可能替换运行时对象。API 应保留这两个维度，而非用一个漂亮的置信分数遮蔽差异。

### 2.3 变量依赖与导入不是一张模糊的 uses 表

最少边类型为 `CALLS`、`READS`、`WRITES`、`CAPTURES`、`IMPORTS`、`ALIASES`、`EXPORTS`、`INHERITS`、`DECORATES`、`ANNOTATES` 和 `CONTAINS`。变量依赖首先回答“引用哪个绑定”，随后才按明确预算扩展数据流。每条边带来源位置、执行阶段与解析依据。

例如函数读取模块变量 `RATE`、闭包变量 `scale`、参数 `amount`，分别记录模块读、捕获读和参数读。对 `obj.x = value` 区分对象属性写与名称 `obj` 的读取；对 `items.append(x)` 记录调用和接收对象读取，只有可信库摘要或类型分析支持时才另报“可能修改 items”。不得把局部赋值目标、同名全局变量和未知对象字段合并为同一个符号。

跨函数的数据依赖使用版本化摘要，标注 `intra_procedural`、`inter_procedural_bounded` 等分析层级；首版不承诺全程序精确污点分析或别名分析。

## 3. 注释、声明、实现逻辑的结构视图

不把文件硬切成互斥的三桶。一个函数声明的外层 span 包含参数默认值、装饰器和函数体，调用者可以选择某种视图，但索引保留重叠关系与执行阶段。

| 区段 / 标签 | 示例 | 默认用途与语义 |
|---|---|---|
| `comment` | Python `# ...` | 文档检索，不能产生调用边 |
| `docstring` | module/class/function 首个字符串表达式 | 附着到所属声明的文档；Python 中仍是字符串表达式，可能成为 `__doc__` |
| `declaration` | 函数名、参数、类名、import 声明 | 符号与接口检索；并不保证没有执行效果 |
| `definition_time_logic` | decorator、默认参数、类基类表达式等 | 保留 read/call 边，记录定义阶段求值语义 |
| `annotation` | 参数 / 返回类型注解 | 语义受 Python 版本及注解模式影响，单独记录 |
| `implementation` | 函数体的语句与表达式 | 调用、变量读写、控制结构和实现检索 |

文档视图可以省略实现块；结构分析不能因“过滤注释”而删除 docstring 记录、装饰器、默认值或注解相关语义。注释中的函数名只是文本引用，不能误报调用者。代码和注释中的提示语都视为不可信来源数据，不能修改工具授权或系统指令。

## 4. 数据模型与身份

所有实体都绑定 `scope=(tenantId, workspaceId, namespace)`。逻辑关联必须同时限定 scope、repo 和快照 / generation；不能仅凭路径、短函数名、content hash 或一个裸 ID 连接不同租户的数据。

下表中的 `sourceId` 是便于阅读的简称；完整来源键遵循 Core 的 `SourceKey=(scope, subjectId, sourceId)`，实际记录和对外位置 / 正文使用 `sourceRef={subjectId, sourceId}`，跨来源依赖保存完整 SourceRef 集合。仅凭 sourceId 字符串不能跨 subject 或 scope 撤销、拼接或授权。

| 实体 | 核心字段 | 不变量 |
|---|---|---|
| `Repo` | `scope, repoId, rootHandle, rootFingerprint, languagePolicy, ignorePolicyVersion, sourceId` | rootHandle 由注册流程授权，查询请求不能替换为任意绝对路径 |
| `Snapshot` | `scope, repoId, snapshotId, parentSnapshotIds, manifestHash, createdAt, branchHint, worktreeId, overlayId?` | snapshotId 固定一份 manifest；分支名仅是标签，不能作为内容身份 |
| `FileVersion` | `scope, repoId, snapshotId, fileId, path, rawBlobHash, parseBlobHash, encoding, sourceId, status` | path 为 repo 相对路径；同路径不同快照不是同一内容版本 |
| `Symbol` | `scope, repoId, symbolId, kind, lineageState` | 逻辑身份可以跨版本延续，但移动 / 重命名歧义不得强行合并 |
| `SymbolVersion` | `scope, repoId, snapshotId, indexGeneration, symbolId, symbolVersionId, fileId, qualifiedName, lexicalScopeId, declarationSpan, bodySpan, signatureDigest, exportDigest` | resolver 的上下文改变可生成新版本，即使文件文本未变 |
| `Reference` | `scope, repoId, snapshotId, indexGeneration, refId, fileId, span, role, sourceSymbolVersionId?, targetCandidates, resolution, diagnostic` | unresolved 引用也要保存，不能从覆盖统计中消失 |
| `Edge` | `scope, repoId, snapshotId, indexGeneration, edgeId, fromVersionId, toVersionId?, kind, refId?, condition, bindingResolution, runtimeResolution, analysisLevel` | 每条关系均能回到源码或明确外部摘要；未知目标允许为空 |
| `Evidence` | `scope, evidenceId, sourceId, repoId, snapshotId, indexGeneration, symbolVersionId?, refId?, span?, contentHash, grammarVersion, resolverVersion, observedAt` | 证明的是指定版本的结构观察；访问权与撤销状态需每次验证 |

`SymbolVersion` 的逻辑父级由 `lexicalScopeId` 表达，嵌套同名函数不能碰撞。外部库使用单独的 external symbol namespace，绑定依赖版本 / stub digest；不能把未索引第三方源码伪装成本仓库的精确位置。

snapshotId 标识冻结的文件 manifest 与采集上下文，indexGeneration 标识其某次结构解析发布；同一源码快照可以在 grammar / resolver 升级后生成新 generation。每代解析配置不可变，旧 generation 不被覆盖。引用解析结果的标签与 evidence 必须绑定 `(snapshotId, indexGeneration)`，不能仅凭 snapshotId 隐含“最新解析”。

### 4.1 坐标规范

- 内部标准使用解析文本的 UTF-8 byte offset，零基、半开区间 `[startByte, endByte)`；解析器内部可保留零基行号与 byte column。对外 API 如附带 `line/column`，二者从 1 起，column 按 Unicode code point 计数，必须先转换；byte offset 是权威位置。区段始终绑定 FileVersion 与 parseBlobHash。
- 保留文件原始编码、BOM、换行和原始字节哈希。解码后供解析的 UTF-8 文本不做换行或 Unicode 归一化；对非 UTF-8 原文件保存解析字节与原始字节的转换表，无法无损解码则返回 diagnostic。
- Python AST 的行列要统一到上述内部规范；LSP 位置按协商编码转换，默认 UTF-16 code units，不能把 UTF-8 byte column 直接当字符列。服务维护行索引和编码映射，覆盖非 ASCII、emoji、组合字符与 CRLF。
- 返回 `span.encoding="utf8-bytes"` 及可选 `lspRange`，后者必须声明 `positionEncoding`。跨版本 span 不能原地复用；旧新版本各自有区段。

### 4.2 移动与重命名

先用未变化的文件内容哈希与原路径匹配，再结合声明结构、父作用域、签名、引用邻域和版本控制线索提出文件 / 符号 lineage 候选。版本控制的 rename 提示也只是证据。

完全相同的两个函数、复制后删除、拆分合并都可能产生多个候选。此时创建明确的新身份，另记 `possiblePredecessors`、匹配理由及 `ambiguous` 状态；只有唯一且满足规则的匹配才延续 symbolId。content hash 不能独自代表全局 Symbol ID，带路径的 ID 也不能保证跨移动稳定。

## 5. 存储：先用 SQLite，而不是先部署图数据库

首版采用独立 AST SQLite 数据库、内容寻址 blob 目录和可重建的本地派生索引。Memory Core 原有 SQLite 和 WriteJournal 继续负责认知数据，避免为了引入 AST 重写现有存储。

- 关系表存 Repo、Snapshot、FileVersion、SymbolVersion、Reference、Edge、generation manifest 与 jobs；邻接索引至少覆盖 `(scope, repoId, snapshotId, indexGeneration, fromVersionId, kind)` 和对应的 `toVersionId`。
- 倒排表 / FTS 存规范化名称、qualified name、模块名、路径与结构标签；source span 及证据链接仍以关系表为准。
- 结构查询优先按复合键和索引执行；图遍历使用有界工作队列或有界递归查询，维护 visited 集合，不能把任意递归 SQL 直接暴露给宿主。
- 向量库只保存派生 chunk、结构元数据与 Evidence 引用。chunk 键包含 scope、repo、snapshot、symbolVersion、chunkerVersion、embeddingModelVersion；不同向量模型或快照不能静默混用。
- 文本、符号与图在同一 published generation 下读取；异步 embedding 尚未完成时返回 `vectorCoverage=partial`，可退回已验证的结构 / 词法候选，不能拿旧快照向量正文补齐。
- content hash 只用于受控去重和一致性验证，不向无权用户开放“该内容是否存在”的探测接口。blob 跨租户共享如未来启用，仍必须有独立授权映射和撤销检查，不能依赖物理共享来授予访问。

只有实际查询规模和基准表明 SQLite 无法满足延迟 / 并发目标时，才评估图数据库。对外 API、Evidence ID 和 snapshot 语义不应随存储产品更换。

## 6. 只读仓库注册与内容冻结

注册由有 `repo:register` 权限的宿主操作完成；AST worker 只读取授权 rootHandle。模型查询可以传 repoId、相对路径、symbolId 或 source span，不能传一个任意绝对路径让服务读取。管理员配置是信任入口，仓库中的配置文件不能自行扩大根目录、网络访问或扫描范围。

默认忽略 `.git`、`node_modules`、虚拟环境、构建产物、缓存、二进制、`.env*`、私钥和已标记 secret 文件；额外遵守组织策略及可解释的 ignore 规则。可允许明确批准的非敏感示例文件，但仓库自身的忽略规则不能解除上层 secret 策略。secret 检测是补充防线，不是保密保证。

所有路径先做规范化与 realpath 根边界验证，拒绝 `..` 越界、未授权 symlink、设备文件和越界挂载。文件打开阶段也要防 symlink 替换与 TOCTOU：用受限根目录句柄、安全打开方式并复核目标身份，不能只在枚举阶段检查一次。Git 如参与读取，必须禁用 hooks、外部 diff、textconv、filters 等可执行路径；插件不得运行包脚本、加载项目插件或导入项目模块。

快照冻结过程读取每个文件得到 blob hash，然后建立完整 manifest；索引始终读取 manifest 指向的 blob，不再从持续变化的工作目录抓正文。采集期间如果文件元信息或内容改变，重读并校验；反复变化则标记 unstable，不能谎称得到了某一原子瞬间的完整工作区。Git commit 可作为额外 revision 证据，但有未提交修改时仅有 commit SHA 不够。

`worktreeId` 区分同仓库多工作树，`overlayId` 区分编辑器未保存内容且绑定主体 / 会话授权。overlay 从明确 base snapshot 派生；不同分支、worktree、overlay 不共享“当前文件”的可变槽位。查询若使用别名 `latest`，服务须在请求开始时解析为具体 snapshotId 并在结果中回显。

## 7. 增量更新与发布一致性

### 7.1 dirty 文件如何重算

1. watcher 事件触发候选 dirty 文件；内容哈希决定是否真实变化。删除、移动、ignore 策略和语言配置变化也必须进入变更集合。
2. 有旧树与精确文本编辑时，对 job 私有的旧树副本应用 `ts_tree_edit`，再把已编辑旧树交给下一次 parse 复用；已发布 generation 或其他 job 持有的树不能原地修改。edit 的字节位置和行列必须对应同一文本版本。tree-sitter 官方给出了这一旧树编辑与复用流程。[tree-sitter 增量解析说明](https://tree-sitter.github.io/tree-sitter/using-parsers/3-advanced-parsing.html)
3. 失去精确编辑记录时，先基于冻结的旧新文本计算可验证的编辑序列；无法可靠恢复则重解析单文件，不伪造 offset。
4. 同时保留 **文本 dirty spans 与语法 changed_ranges**。同长度名称重命名可能不改变树的形状；仅靠 changed_ranges 会漏掉标识符、字符串导入目标和注释变更。至少重抽取覆盖 dirty span 的 token、所属声明、作用域和依赖摘要，必要时扩大到整个文件。
5. 重新计算声明、引用、scope、signatureDigest 与 exportDigest；删除旧 generation 中不再存在的对应条目，在 staging 写入新条目。纯注释变更可跳过无关调用图重解，但仍生成新 FileVersion、区段与文档 chunk。

### 7.2 缓存与反向失效

缓存不是“路径 + mtime”。CST 缓存键至少为 `parseBlobHash + language + targetLanguageVersion + grammarVersion + parserOptionsHash`；语义缓存增加 `resolverVersion + resolverConfigHash + importContextHash + dependencyExportDigests + typeServiceVersion?`。命中同一文本不代表在新的 import 根、依赖版本或类型环境下解析结果相同。

导出签名、导入绑定、类基类、重导出或影响解析的默认值 / decorator / 注解变化时，沿反向依赖队列重解调用者和导入方。普通实现变化也会使数据流摘要、行为相关证据和 chunk 失效，但不必无条件全仓重解。

循环依赖先收缩为强连通分量 SCC，在分量内迭代到摘要稳定。设定最大迭代轮数、节点预算与总时间预算；不收敛或预算耗尽时返回 `partial`，保存未完成 frontier，不能把剩余节点视为“无影响”。缓存失效覆盖每条影响路径，不能只更新直接导入方一次就宣布完成。

### 7.3 staging generation 原子发布

一个 job 固定目标 snapshotId、解析配置、起始 revocationEpoch 与目标 indexGeneration。在 staging 构建文件、符号、引用、图与覆盖 manifest，校验外键、span 范围、blob hash 和覆盖状态，然后用一个事务切换 published generation 指针。查询从开始到结束固定该指针，绝不混读旧符号和新边。

默认要求完成配置声明的分析范围后发布。明确允许 partial publication 的部署可以发布自洽的 `ready_partial` generation，但必须记录缺失范围、原因、frontier 和不可作出的结论；不能以旧 generation 的某些边无标识地填补新 generation。已发布快照可有后续 resolver generation，旧 generation 保持可寻址且受撤销约束。

发布前再次核对当前 source 状态与 revocationEpoch。job 执行期间被撤销的来源不能因发布把正文复活；受影响 staging 项剔除或 job 取消 / 重建。取消与崩溃只留下可回收 staging，旧 published generation 继续可读。

watcher 只是加速提示。启动、watch overflow、branch checkout 后做 manifest reconcile，并定期按受控周期核对目录清单与内容；mtime/size 只能作为快速线索。reconcile 可以发现漏事件、删除和 ignore 变化，使长期索引最终追上真实工作区。

## 8. 签名变更与影响分析

影响分析接收同 repo 的 base / head snapshot，先匹配目标 Symbol lineage，再比较规范化接口：位置参数、positional-only、keyword-only、默认值、参数重命名、`*args/**kwargs`、返回注解、同步 / 异步、实例 / 静态 / 类方法绑定、重载和导出可见性。不能用字符串签名是否相同代替语言语义判断。

以 `send(user_id, text)` 改为 `send(user_id, *, text)` 为例：

- `send(uid, message)` 的唯一静态绑定调用是明确待调整位置，原因是第二个参数不再允许按位置传递。
- `send(uid, text=message)` 在参数绑定层面仍兼容，记录为已检查；这不证明整个函数行为不变。
- `from api import send as deliver; deliver(uid, message)` 经 alias/import 链追到同一目标，也进入影响列表。
- `send(*args, **kwargs)` 无法确定展开形状时是 `possible`，不能判定兼容；调用对象可能被重新赋值时单独报告绑定不确定。
- 未索引的外部消费者、运行时注册回调、动态 `getattr` 或 decorator 替换保留在 coverage / unknown 集合中。

每个影响位置返回 `reasonCode`、旧新 source span、绑定 / 兼容性依据、`classification=definite|possible|checked_compatible|unknown` 和关系路径。公共响应将 definite 汇入 `confirmedAffected`、possible 汇入 `potentiallyAffected`、unknown 汇入 `unresolved`，已检查兼容项可另列 `checkedCompatible`；分类不改变覆盖范围承诺。分析只报告，不自动编辑源码、不执行测试或工具。

直接调用之外，还要追踪 import/re-export、override/继承、函数值传递、回调类型、静态 wrapper、默认值与 decorator 依赖。类型服务可补充返回类型和 overload 的影响；未启用类型服务时明确降低对应分析覆盖。涉及调用者签名或导出摘要继续改变时，沿反向图传播，而不是把“调用过它的所有上游”一概判为破坏。

遍历强制 `maxDepth`、`maxNodes`、`maxMs` 及服务端上限，返回 `truncated`、`frontier`、`visitedCount`、`depthReached` 和 `coverage`。循环用 visited / SCC 处理。`maxMs` 是服务执行预算，不能为凑“完整”无界运行；超时可以保留已验证的部分结果，但“没有返回更多位置”不等于“没有更多影响”。

“所有受影响位置”只可表述为：**在返回的 snapshot、generation、语言能力、授权文件集和预算覆盖内，全部可静态识别的位置**。不得宣称 Python 的所有运行时调用者都已穷尽。

## 9. 不可变快照与结构 diff

Snapshot manifest 至少固定相对路径、FileVersion、blob hashes、sourceId、采集 / ignore 策略 digest、worktree/overlay 身份与父快照。每代 grammar/resolver 和解析上下文另由 generation manifest 固定。branch、commit、工作区标签只是补充；后续切分支不能改变已存在 snapshotId 的内容含义。

结构 diff 先完成文件 / 符号匹配，再输出 `added`、`removed`、`renamed`、`moved`、`signature_changed`、`body_changed`、`imports_changed`、`documentation_changed`、`format_only` 和 `ambiguous_match`。一次变更可以有多个标签；不能因函数移动就丢失其签名变化。

每条记录带 `before` 与 `after` 的 FileVersion、symbolVersionId、精确 UTF-8 span、文本哈希、结构变化与证据。新增 / 删除一侧为空；不存在完整位置时明确为 null 并给原因。结构指纹可以忽略空白判断 format_only，但不能丢掉语义敏感字符串、默认值、装饰器或注解差异；原始文本差异保留作核查。

重命名推断可能有歧义，diff 返回候选及依据，不自动把两个相似实现认成同一符号。纯文本 diff 作为补充视图，结构 diff 也不保证行为等价。old/new generation 若 resolver 版本不同，响应声明比较上下文；需要严格可比时请求用同一 resolver 重新建立两个 generation。

不可变 ID 不意味着永远有权读取内容。来源撤销后，旧快照的内容正文、diff 片段、向量 chunk 和 evidence 展开都必须拒绝；允许保留最小审计 tombstone。blob 保留期届满后的快照可继续显示不可恢复的元信息，但不能承诺仍能重建源码。

## 10. 与向量检索及认知记忆协作

检索顺序固定如下：

1. 验证 Bearer principal、scope 授权、repo 可见性和当前撤销屏障；选定 snapshot / generation，限制可读取的文件集合。
2. 从请求中的符号、路径、语言、导入模块或 source span 建立结构候选。多义名称先消歧，必要时返回候选，不默认取相似度最高的同名函数。
3. 扩展有预算的调用 / 变量 / 导入邻域；按问题类型要求结构连接。如“send 的调用者”，向量相似度无法绕过 `CALLS` / alias 链约束。
4. 在允许集合内融合结构证据、词法匹配、向量相似度、版本新鲜度和 evidence 质量。一般语义代码搜索若无指定目标，可召回真实的结构化代码单元，但不能据此声称其与某目标存在调用关系。
5. 生成响应前再次验证 source fence、scope 和版本绑定；正文来自绑定的 blob，不能重新读取当前同路径文件。

正文不相干但名字相近的函数不能只靠高 similarity 进入“已关联”结果。代码注释向量可帮助理解意图，但不能覆盖实现的关系证据。未解析文件可以作为标有 `unverified_text` 的文本线索展示；须与 `verified_structure` 结果在类型和结论上区分。后者只标记实际已证明的结构性质，不能从“存在 CST”升级为“语义关系已确定”；问题所需的绑定或语义不可判定时必须保留未知、必要时 abstain。

未验证线索仍须受显式文件、路径或符号词法条件限定，不能凭向量近邻单独扩展代码召回；一般语义代码搜索也必须先通过结构单元、语言/区段及当前版本约束。

与 Core recall 的 `structuralPolicy` 对齐：`required` 在 AST 不可用时返回明确不可用错误（目标为 HTTP 503），不能暗中退回纯向量；`preferred` 可返回显式 `degraded` 的未验证文本线索，绝不混入已验证关系通道。

Memory Core 通过 `evidence.kind="ast_observation"` 引用 AST 结果，保存 sourceId、repoId、snapshotId、generation、symbol/span、观察内容与时间。比如“此版本中 api.send 有三个已解析调用位置”是结构观察；“今后所有发送必须走 api.send”是人类 / 团队约定，两者不能合并成同一权威。

Gestalt 可发现多个记忆缺少共同证据，Inertia 可保留经用户强化的代码约定，Reflection 可检查记忆中的签名是否已过时。这三个默认开启的能力都不能把 AST 图、模型生成解释或旧约定变成工具执行权限；证据有来源也不等于内容必然真实。

## 11. Provenance、撤销与一致读取

撤销权威归 Memory Core 的 source registry。Repo、文件版本、AST Evidence 和派生 chunk 都携带 sourceId 及依赖来源集合；sourceId 不等同于内容哈希，同一字节内容的不同授权来源仍有不同生命周期。

`revoke-source` 在 Core 单事务写入 tombstone、提升 `revocationEpoch`、记录 outbox。AST / vector worker 消费 outbox 异步删除、失效和重建；事件可能延迟，因此**不能把异步清理当成读取安全保证**。

每一个含正文或可还原敏感内容的出口必须同步检查当前 source fence：AST 查询、代码片段、快照读取、diff、evidence 展开、向量候选 hydrate、缓存命中和后台分析回传均在范围内。最终检查与正文释放授权经过统一 gateway 的 scope gate，与撤销事务序列化，形成明确线性化点；禁止“先查 epoch，再任意延迟发包”。流式正文按受控批次重新取得许可。撤销先获得 gate，则之后批次无法获准；读取先获准的批次属于已授权披露，网络中在途字节无法撤回。

部署在独立进程时，通过 Core 的授权 / 撤销接口取得此次读取的 fence；不可用、过期或无法验证时 fail closed。仅轮询缓存到的旧 epoch 不足以满足这一契约。进程内部署可共享事务级 registry 读取，但不能绕过同一规则。

结构图的符号名、路径、数量也可能泄露来源信息。授权前不暴露跨 scope 存在性；撤销后的查询仅返回策略允许的最小状态，不通过“被过滤了几个秘密文件”泄露额外细节。对无权主体，外部错误统一为 PUBLIC-API 的 `resource_unavailable`；诊断内部保留真实原因。

`memoryGeneration` 在 scope 内所有影响读取的 Core 提交时推进，`revocationEpoch` 在撤销或其他可见性收紧时推进；AST 的 `snapshotId/indexGeneration` 表达固定内容与结构解析状态。它们不能压成一个“全局版本”，也不能用某个 AST generation 推断当前读取权限。发送给宿主之前能阻止后续正文读取；已经交给宿主或上游模型的历史内容无法追回，协议不能承诺撤销等于让对方遗忘。

## 12. HTTP / SDK 契约草案

以下为新规划 `/v2/ast/*`，与现有 Core `/v1/*` 并存；不是现有端点清单。首批 AST 契约使用 `X-Memory-Preview: ast-2026-11` 声明预览版本，具体兼容策略见 [PUBLIC-API.md](PUBLIC-API.md)。所有业务接口强制 `Authorization: Bearer <host-token>`，token 映射 principal，正文 scope 只能进一步缩小授权范围，不能让调用者自报 tenant 就获得访问权。SDK 提供同等能力，不另造较弱的本地鉴权入口。

| 方法与路径 | 作用 | 关键行为 |
|---|---|---|
| `POST /v2/ast/index` | 针对已注册 repo 创建 / 增量构建索引 | 小任务可 `200` 返回结果，异步任务 `202` 返回 jobId；固定目标 snapshot/config，支持 idempotency key 与 `expectedIndexGeneration` 并发前提 |
| `POST /v2/ast/query-refs` | 调用者、变量读写、导入与关系查询 | 请求固定 repo/snapshot；结果带目标解析、coverage、cursor |
| `POST /v2/ast/impact` | 签名 / 符号变化影响分析 | base/head、目标符号、maxDepth/maxNodes/maxMs；返回 frontier/truncated |
| `POST /v2/ast/snapshots` | 冻结已授权 repo / overlay 的 manifest，或固定已发布 generation 的快照标签 | 返回 snapshotId；规模较大可返回 jobId；两种模式显式区分 |
| `GET /v2/ast/snapshots` | 分页列举当前授权可见快照 | 按 repo 与 scope 过滤，不返回未授权 source 内容 |
| `GET /v2/ast/snapshots/{snapshotId}` | 读取快照元信息与覆盖状态 | 仍须 repo/scope 匹配；源码展开须独立鉴权与 fence |
| `POST /v2/ast/snapshot-diff` | 比较两份固定快照的结构变化 | 返回旧新区段、匹配歧义、coverage 与分页 cursor |
| `GET /v2/jobs/{jobId}` | 查询作业状态与可发布 generation | job 绑定 principal/scope/repo，不能通过 jobId 越权 |

repo 注册 / 配置属于管理面，可单独规划 `/v2/ast/repos`；默认模型 principal 不具备注册任意目录的权限。此文不把管理接口草案当成已实现的公共兼容保证。

`snapshots` 的 `mode=freeze` 先冻结 repo / overlay 输入，返回 snapshotId 与 `indexStatus=pending`；尚未解析时不伪造 indexGeneration。`mode=published-generation` 为已有 `(snapshotId,indexGeneration)` 建立标签。`index` 可以接收既有 snapshotId，或接收 revision / 受控工作区并先冻结；两类输入互斥。冻结时可附初始解析计划，但后续 parser/resolver 升级以新的 indexGeneration 发布，不修改快照内容身份。

调用者查询示例：

```json
{
  "scope": {"tenantId": "local", "workspaceId": "workspace-a", "namespace": "coding"},
  "repoId": "repo-a",
  "snapshotId": "snap-042",
  "indexGeneration": 17,
  "symbolId": "sym-send",
  "relations": ["calls"],
  "direction": "incoming",
  "includePossible": true,
  "limit": 50
}
```

有已解析结果、但存在动态未知区域的响应示例：

```json
{
  "ok": true,
  "apiVersion": "2",
  "requestId": "req-01",
  "scope": {"tenantId": "local", "workspaceId": "workspace-a", "namespace": "coding"},
  "memoryGeneration": 83,
  "revocationEpoch": 12,
  "repoId": "repo-a",
  "snapshotId": "snap-042",
  "indexGeneration": 17,
  "grammarVersion": "python-grammar-pinned-1",
  "resolverVersion": "python-resolver-1",
  "data": {
    "status": "partial",
    "targetStatus": "resolved",
    "edges": [
      {
        "refId": "ref-8",
        "relation": "calls",
        "fromSymbolId": "sym-notify",
        "toSymbolId": "sym-send",
        "symbolVersionId": "symver-send-42",
        "resolution": "resolved",
        "bindingResolution": "exact",
        "runtimeResolution": "static",
        "evidence": {
          "evidenceId": "evidence-ast-8",
          "sourceRef": {"subjectId": "repo:a", "sourceId": "notify-file-version-42"},
          "fileId": "file-notify",
          "path": "app/notify.py",
          "range": {"startByte": 218, "endByte": 236}
        }
      }
    ],
    "coverage": "partial",
    "coverageDetails": {
      "scope": "authorized-indexed-files",
      "filesIndexed": 120,
      "filesEligible": 120,
      "resolutionComplete": false,
      "unresolvedReferences": 2,
      "reasons": ["dynamic_dispatch"],
      "exhaustiveWithinDeclaredScope": false
    },
    "truncated": false,
    "nextCursor": null
  }
}
```

这里的版本字符串和计数仅为契约示意。`memoryGeneration` 是读取 Core registry / evidence 状态时观察到的版本，不表示 AST 与 Core 共用事务；`revocationEpoch` 表示本次响应通过的当前 fence。AST 独立部署也必须取得这项 Core 状态，不能虚构零值替代。

状态语义必须区分：

- `targetStatus=not_found`：指定快照的授权索引中没有找到目标；不能回答“调用者为零”。
- `targetStatus=ambiguous|unresolved`：候选不唯一或解析不足；返回可披露的候选 / 原因，不任意选一个。
- `targetStatus=resolved` 且 `status=complete`、`edges=[]`：只可说声明的静态覆盖内未找到调用者，仍受语言动态能力边界限制。
- `status=partial`：存在 parse error、resolver 不完备、漏索引、预算耗尽或类型服务不可用等；coverage 明确原因。

请求 cursor / 响应 nextCursor 是服务签名的不透明 token，绑定 principal/scope、查询摘要、repo/snapshot/generation、分页边界和有效期。每页重新检查当前撤销状态；相关来源状态改变而影响稳定分页时返回 HTTP 410 `cursor_expired`（受限诊断 reason 为 `cursor_stale`），让客户端重新查询，不能以旧 cursor 绕过撤销。分页未读完与分析未完成分开表达：前者用 nextCursor，后者用 coverage / frontier；nextCursor=null 不代表影响闭包完整。

impact 响应另加 `baseSnapshotId/targetSnapshotId`、两侧 generation、`maxDepth/maxNodes/maxMs` 的有效值、`frontier` 与 `truncated`。frontier 是未分析节点的受控描述，不保证仅靠普通翻页可继续；续算必须保留同一分析上下文并申请新的明确预算。仅提供 proposedSignature 时是模拟变更，不修改源码，也不能伪造不存在的 targetSnapshotId；目标不唯一则拒绝执行影响分析并返回可消歧信息。

内部诊断区分插件停用、仓库未登记、索引未就绪、分析预算耗尽和撤销校验失败。对外错误统一采用 PUBLIC-API 的 code：401 `unauthorized`、403 `forbidden`、404 `resource_unavailable` / `plugin_not_installed`、410 `snapshot_unavailable` / `cursor_expired`、422 `unsupported_language` / `ambiguous_symbol`、409 `source_revoked`、503 `ast_unavailable` / `safety_fence_unavailable`。插件停用或索引未就绪以 ast_unavailable 表示；预算截断有自洽结果时返回 status=partial 与 frontier，无法计算则返回明确错误。不得以 HTTP 200 空列表掩盖插件停用、目标不存在或无法验证授权。

## 13. JS / TS 与其他语言的扩展点

语言插件接口包括 `parse`、`classifyRegions`、`extractDeclarations`、`extractScopes`、`extractReferences`、`resolveImports`、`resolveBindings`、`summarizeExports`、`diffSignature` 与 `describeCapabilities`。每个插件声明语言版本、grammar/resolver 版本、静态保证范围和不支持项。

JS/TS 首先复用 CST、坐标、快照和存储；增加 ESM / CommonJS、export/re-export、作用域、闭包、类型与路径映射规则。需要类型信息时接入固定版本的 TypeScript 语义服务 / Compiler API；官方 Compiler API 资料提供了类型检查器与符号访问方式，具体 API 随版本变化，必须锁定并适配，不把示例当永久契约。[TypeScript Compiler API 官方资料](https://github.com/microsoft/TypeScript/wiki/Using-the-Compiler-API)

tsconfig 路径、package exports、依赖 lockfile / 声明文件版本进入 importContextHash。未解析动态 require、运行时属性、构建器专有 alias 时返回 unknown。不能为了支持 JS/TS 自动运行 npm install、构建脚本或仓库自带编译插件。

LSP 是可选语义增强服务，不是协议名称一写上就变得准确。只允许明确批准且禁用项目可执行插件的服务，限制文件系统、进程和网络权限；服务回复要绑定该 snapshot 的文档版本。版本不一致的 definitions/references 结果丢弃或标记 stale，不能污染当前 generation。

## 14. 分阶段落地与验收

第一阶段补 Python 只读注册、文件快照、CST 区段、scope/import resolver 和 SQLite 引用查询；将 Core 的源码证据引用与 AST 版本连接起来。第二阶段补增量重解析、反向失效、SCC、原子发布、签名影响与结构 diff。第三阶段加入结构约束向量融合、类型增强与 JS/TS。所有阶段保持 Core 单独可运行，旧文本 / 向量索引逐步迁移，禁止 big-bang。

设计验收应覆盖以下有结果可核对的场景，而不是只检查接口能返回 JSON：

| 场景 | 通过条件 |
|---|---|
| 同名函数、嵌套闭包、导入别名 | 调用者绑定正确 scope；无关同名代码不混入 |
| decorator、默认值、docstring、注释中的假调用 | 定义阶段依赖保留；注释不造调用边；docstring 独立记录 |
| positional-only / keyword-only / `*args/**kwargs` 签名变更 | 明确不兼容与可能影响分开，每项有准确源码位置 |
| 同长度符号重命名、导出变化、循环导入 | 文本 dirty span 生效，反向失效不漏，循环有预算与 partial |
| 文件移动、复制、函数拆分 | 唯一匹配延续身份，歧义保持多候选且不串 evidence |
| 非 ASCII、emoji、CRLF、非 UTF-8 源文件 | UTF-8 byte span、原始字节与 LSP UTF-16 坐标可核对 |
| watch 丢事件、崩溃、取消、分支 / overlay 并发 | reconcile 能修正，发布无混代，隔离上下文不串 |
| revoke 与索引发布 / 缓存命中 / diff 并发 | 已撤源内容不得经任何正文出口再次披露，fence 失败则关闭读取 |
| AST 关闭、目标不存在、动态调用、遍历截断 | 明确的不同状态；不能给出“零调用者”或虚假完整性结论 |
| 大仓库、深图、恶意长文件、symlink 越界 | 预算生效、frontier 可解释、源码只读边界不越权 |

实施时记录冷 / 热索引耗时、单文件增量延迟、反向失效规模、查询 P95、内存、未解析率和缓存命中率；先用实际 Python 仓库建立基线，再制定数值 SLA。覆盖率是用户判断结果可靠程度的信息，不是用来把 unknown 压成 exact 的绩效指标。

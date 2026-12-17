# 可选多语言 AST 插件

操作、异步队列、Git revision、watcher 和预算配置统一见 [集成使用说明](../../docs/v2.3-design/DELIVERY-GUIDE.md#ast)。

Python 实现使用 Python 标准库 `ast` + `tokenize`，不执行、import 或构建被索引项目。解析器版本记录为运行环境的 Python 主次版本，resolver 为 `python-lexical-v1`。源码、结构结果和快照存入独立 SQLite，不写成认知事实。未启用插件时，普通 Memory Core 操作仍可独立运行。

通用服务的受信 scope 注册配置可加入：

```json
{
  "scope": {"tenantId": "local", "workspaceId": "demo", "namespace": "code"},
  "ast": {
    "enabled": true,
    "repos": [{"repoId": "demo", "root": "./examples/source", "subjectId": "repo:demo"}]
  }
}
```

`root` 只能由宿主配置，不接受模型请求中的目录。目录须已存在，建议部署时提供明确受管目录。principal 的 scope grant 同时包含 `repoIds: ["demo"]`、`subjectIds: ["repo:demo"]` 及所需的 `ast:read`、`ast:index`、`ast:snapshot` 能力。HTTP 强制 Bearer 和 `X-Memory-Preview: ast-2026-11`。Core evidence 的权限另外受 `memory:evidence` / `memory:original` 约束。

API 使用 `POST /v2/ast/index`、`query-refs`、`impact`、`snapshots`、`snapshot-diff`；快照元信息与任务通过相应 GET 读取。索引请求的 `expectedIndexGeneration` 与 AST 代数比较，不能填写 Core 的 `memoryGeneration`。索引和快照需要 `idempotencyKey`，复用键改变正文返回冲突。

实现覆盖：

- Python 模块、类、函数、async、lambda、参数、变量、闭包、global/nonlocal、推导式，以及静态 import/from/相对导入/重导出和简单赋值别名。记录 calls、reads、writes、captures、imports、aliases、exports、inherits、decorates、annotates、contains。
- 同名函数按词法 scope 区分。实例动态分派、条件/星号导入、未知外部依赖和循环绑定保留 unresolved/ambiguous。有装饰器的静态函数绑定另报 runtime target unknown。
- 注释、docstring、声明、定义时计算、注解及实现区段可重叠，UTF-8 byte range 和 Unicode 字符列一致；保留原始编码、原始字节与解析字节哈希。
- 完整受管目录核对后冻结不可变输入。`changedFiles` 仅作为提示，不替代扫描；已解析且未变文件复用持久解析缓存，所有跨文件绑定重新计算，SQLite 单事务发布新代数。解析失败保留上一次发布代数，不发布伪完整索引。
- `impact` 对直接调用检查必填、位置/关键字、重复参数等兼容性；间接依赖与动态参数分开报告，预算耗尽返回 frontier。真实快照比较与假设签名模拟区分，不修改源码。
- `snapshot-diff` 区分声明、实现、注释、docstring 与依赖变化；唯一结构匹配的函数移动/改名保留 symbol ID，复制歧义保留 predecessor 候选。
- `code_query` 先以 repo/snapshot/generation、symbol/path/关系筛选，再使用可选向量候选分数排序；错误 scope/版本的向量候选被排除。每一条结构观察携带 SourceRef 和 Evidence ID，源码来自冻结 blob，不读取实时同路径补正文。

嵌入接口：

```python
from plugins.ast import ASTPlugin

plugin = ASTPlugin(
    data_dir / "ast.sqlite3",
    repos=registered_repositories,
    authorize=check_repo_grant,               # (principal, scope, repo_id, capability)
    register_sources=register_source_records, # (scope, metadata_records)，无源码正文
    source_visible=check_current_source,      # (scope, source_ref) -> bool
)
```

所有公开方法接收 `(body, principal)`：`index`、`query_refs`、`impact`、`create_snapshot`、`snapshot_diff`、`get_snapshot`、`list_snapshots`、`get_job`、`code_query`、`evidence`。`code_query` 另接受 `vector_candidates` 关键字参数。默认鉴权检查完整 scope、repo、来源主体和 capability；自定义 authorize 回调承担同等检查。

`source_visible` 必须同步查询当前来源权威，缺失或失败时关闭正文出口。宿主持有 Core scope gate，贯穿插件调用与最终响应序列化；插件自己的锁不代替该跨组件 gate。来源注册回调不能复活 tombstone。Source ID 由 repo、相对路径和内容版本决定，迁移部署 root 不改变来源身份。`purge_sources(scope, refs)` 幂等清除已撤源 blob 和派生索引；清理积压期间，query/evidence/diff/快照/任务读取仍同步检查来源。不可变快照身份不代表永久可读。

## 本地 .gitignore 与私有导出

worktree、watcher 与 Git revision 均应用根/子目录的 .gitignore；在读取源码正文、
注册 provenance 和计入文件/字节预算前过滤。worktree 的规则文件也经固定句柄读取、
复核身份/变更时钟；revision 使用选定提交中的规则 blob，不把当前工作树规则冒充历史规则。
支持路径锚定、目录规则、* / ? / 字符集合、整段 **、转义 #/!、末尾空格和否定规则；
已排除父目录不能由子项否定规则穿透。只读仓库本地规则，不读取全局 Git 配置或 excludes。
POSIX 命名字符集合等未支持模式明确 unsupported_gitignore_pattern，不静默放行；
规则文件、总字节、条数和深度有单独预算，坏 UTF-8/过量规则均关闭采集而不是忽略规则。

既有硬排除优先，否定规则不能解除 state/runtime/models/.env 等保护。offline-memory.js
额外按文件名硬排除，即使没有 .gitignore 也不进入读取/预算路径，不再靠 4MB 的 413 挡住。
.gitignore 是采集策略，不是撤源权限：已经存在的历史快照若需撤销，仍用 source_visible/
purge_sources 的在线撤源机制，本轮没有读取、清除或验证真实用户的旧索引。
8 项新增合成回归覆盖巨型/私钥标记的忽略源、嵌套否定、规则变更 watcher、采集中变更、
Git blob 不读取、无规则时硬排除、规则语法/预算；不是对所有 Git 配置的完整模拟或 CPU 沙箱。

当前边界：

- 安全采集后端在 POSIX 使用 dirfd、`O_NOFOLLOW` 和固定 root 句柄；Windows 使用固定目录句柄、NtCreateFile 的 RootDirectory 相对打开与 GetFileInformationByHandleEx 枚举。两者均拒绝链接/重解析点与卷边界变化，并复核文件和目录身份。Windows 的 junction、读取中变更、长目录多批枚举及真实 HTTP 均已在本轮测试；OneDrive 未本地化的云重解析文件也可能被保守拒绝，不自动解除此限制。
- 输入支持受控 `worktree`、Git revision 和已冻结 snapshot。JS/TS 使用可选 tree-sitter 语法校验与明确 partial 的标准库提取；不执行 Git hooks/filter。editor overlay 与 LSP 未实现。
- 默认任务同步执行，也提供 opt-in 异步索引队列和 polling watcher；限制文件/总字节/每文件与总代码节点/edge 数/耗时/队列长度。没有远程 worker 或 OS 级 CPU/内存隔离；超时检查主要发生在单文件解析后。
- 快照声明 `captureStrategy=validated-worktree-interval`、`atomicWorktreeInstant=false`。逐文件及目录身份/变更时钟复核可发现采集期间的变动，但不宣称工作树全局原子瞬间。
- 无实例类型推断、运行期反射/猴子补丁/全程序数据流证明；静态 complete 仅限声明的可见 Python 索引范围。变量赋值的值流不做全程序证明。命名空间冲突、动态导出和难以证明的绑定明确降低覆盖。
- 没有自带 embedding 模型或付费 API 调用。向量分数由宿主在统一授权下显式传入，仅用于结构候选集内排序。
- 逻辑撤销和 SQLite 删除不等于介质安全擦除；SQLite WAL/备份保留策略由部署方管理。

离线验证：`python3 -m unittest discover -s tests -p 'test_v23_ast*.py'`，全部数据由测试在本工作区 `runtime/test-data` 生成。核心 fixture 覆盖别名、同名隔离、闭包、签名变化、Unicode/CRLF/非 UTF-8、快照、增量重解、失败原子性、向量过滤、撤销、权限与路径边界。

Windows 使用 `C:\MemoryRuntime\runtime\python313\python.exe` 执行同一 unittest 命令。原生句柄实现参考 [NtCreateFile](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntifs/nf-ntifs-ntcreatefile) 与 [FileIdBothDirectoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/minwinbase/ne-minwinbase-file_info_by_handle_class)，不加载被索引项目的可执行代码。

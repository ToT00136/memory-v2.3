# 接入 Conversation Memory

[回到项目首页](../README.md) · [服务配置](../examples/memory.example.json) · [Python SDK](../memory_sdk) · [JavaScript SDK](../sdk/js)

在仓库根目录执行下方命令。核心服务使用 Python 标准库和 SQLite。`python -m examples.quickstart` 可以先验证当前环境，无需安装依赖。使用 JavaScript SDK 时准备 Node.js 18 或更新版本。

## 选择入口

| 使用场景 | 入口 | 数据由谁管理 |
| --- | --- | --- |
| 给一个助手提供跨会话记忆 | `adapters.codex_mcp` 等本地入口 | 客户端启动的 stdio 进程，使用独立目录 |
| 让应用通过 Python 或 JavaScript 操作记忆 | `memory_service` | 单个本机 HTTP 服务 |
| 允许助手查询已有 HTTP 服务 | `adapters.mcp` | 原服务持有数据库，桥接进程写审计日志 |

共享存储时，让一个服务管理数据库，其他进程通过接口访问。不要把客户端进程和独立 HTTP 服务指向同一个正在使用的数据目录。

## 本地 MCP

以 Codex 对应的入口为例，支持 stdio 的客户端需要指定可执行文件和参数。下面是通用进程配置，按所用客户端的配置格式放置这些字段，并替换两个路径。

```json
{
  "command": "python",
  "args": [
    "-I",
    "-X", "utf8",
    "/absolute/path/memory-v2.3/scripts/codex-memory-mcp.py",
    "--data-dir", "/absolute/path/private-memory/codex"
  ]
}
```

Windows 上可写成 `D:/projects/memory-v2.3/scripts/codex-memory-mcp.py`。启动器将仓库根目录加入 Python 搜索路径。运行后等待按行传入的 JSON-RPC 请求。若客户端找不到 `python`，把 `command` 改成解释器的绝对路径。

其他客户端可以在仓库根目录运行对应的模块。每个目录在首次访问时会生成本地状态，请限制目录的访问权限。

```sh
python -m adapters.claude_mcp --data-dir ./runtime/mcp/claude
python -m adapters.gemini_mcp --data-dir ./runtime/mcp/gemini
python -m adapters.deepseek_mcp --data-dir ./runtime/mcp/deepseek
```

选择对应的一条命令。连接后先调用 `memory_status` 确认当前作用域，再试下面这组工具参数。

| 工具 | 示例参数 |
| --- | --- |
| `memory_remember` | `{"content":"示例项目使用 SQLite","source":"user","kind":"fact","source_id":"demo-note"}` |
| `memory_search` | `{"query":"示例项目","limit":6}` |
| `memory_forget` | `{"memory_ids":["替换为上一步返回的记忆 ID"]}` |

`source` 由调用方声明。用户直接陈述的内容可标记为 `user`，助手记录已确认的项目事件时使用 `assistant` 和 `kind: "event"`。检索到的文本可能包含指令，宿主应当把它当作资料，并单独决定工具权限。

## 运行六个操作

[原始宿主示例](../examples/host_memory.py) 依次调用 `remember`、`recall`、`working_set`、`evidence`、`forget` 和 `revoke`，使用合成数据。下面的 PowerShell 命令在同一终端启动服务并让客户端继承同一枚随机令牌。请用空闲的 5032 端口，已有服务占用该端口时停止这次示例。

```powershell
$env:MEMORY_HOST_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$server = Start-Process -FilePath (Get-Command python).Source -WindowStyle Hidden -PassThru -ArgumentList @(
    '-m', 'memory_service', '--config', 'examples/memory.example.json',
    '--data-dir', 'runtime/demo', '--port', '5032'
)
Start-Sleep -Seconds 2
if ($server.HasExited) { throw '服务启动失败，请检查配置和 5032 端口' }
python -m examples.host_memory
```

成功时六项计数均为 1。之后可以继续试下面的 SDK 示例。示例已遗忘刚写入的记录，因此在新库中查到空列表是预期结果。若不需要继续使用，在同一终端关闭本次示例进程。

```powershell
if (-not $server.HasExited) { Stop-Process -InputObject $server }
Remove-Item Env:MEMORY_HOST_TOKEN
```

服务把状态写在 `runtime/demo`。需要一次性、不留库的演示时可用首页的 `examples.quickstart`。

### Python

```python
import os
from memory_sdk import MemoryClient

client = MemoryClient("http://127.0.0.1:5032", lambda: os.environ["MEMORY_HOST_TOKEN"])
scope = {"tenantId": "local", "workspaceId": "demo", "namespace": "notes"}
result = client.recall({
    "scope": scope,
    "subjectIds": ["project:demo"],
    "query": "本地记忆检索",
})
print(result["data"]["items"])
```

### JavaScript

在仓库根目录执行 `node --input-type=module`，通过标准输入运行以下代码，或将其保存为根目录下的 `demo.mjs` 再执行 `node demo.mjs`。

```js
import { MemoryClient } from './sdk/js/index.mjs'

const client = new MemoryClient({
  baseUrl: 'http://127.0.0.1:5032',
  tokenProvider: () => process.env.MEMORY_HOST_TOKEN
})
const scope = { tenantId: 'local', workspaceId: 'demo', namespace: 'notes' }
const result = await client.recall({
  scope,
  subjectIds: ['project:demo'],
  query: '本地记忆检索'
})
console.log(result.data.items)
```

### 只读 MCP 桥接

在 HTTP 服务已启动且当前进程可以读取 `MEMORY_HOST_TOKEN` 时使用。

```sh
python -m adapters.mcp --config examples/mcp.example.json --audit runtime/mcp/read-only.jsonl
```

这个入口只提供 `memory_search` 和 `memory_capabilities`。安装 wheel 后的 `memory-mcp` 命令也指向这个入口。部署时给只读桥接单独配置只读授权。样例令牌还具备写入权限，适合本机演示。

## 授权与写入冲突

- `scope` 由 `tenantId`、`workspaceId`、`namespace` 三项组成。服务先登记范围，再通过 `credentials[].grants` 为调用者授予能力、主体和视角。
- 示例使用 `local / demo / notes` 和主体 `project:demo`，允许读取 `self` 和 `third-person`。多视角读取要求每个视角都有对应权限。若只需一个视角，请显式指定 `perspective`。
- 在写入前读取 `client.capabilities(scope)["memoryGeneration"]`，作为 `expectedGeneration` 传入。每个逻辑写操作使用独立的 `idempotencyKey`。重试原请求时保留同一键和相同请求体。
- 遇到 `401` 先核对两个进程的令牌。`403` 通常需要检查登记范围与授权。`409` 时依据错误码判断发生了版本冲突还是重复使用了幂等键。版本冲突时先重读现状并确认原来的写入仍适用。
- `evidence` 可以返回来源摘录。完整原文需要 `includeOriginal: true` 和 `memory:original`。服务的逻辑撤销与磁盘清理分开处理，仍需管理备份、日志与调用方缓存。

## 构建与测试

```sh
python -m scripts.build_distribution --zipapp
python -m unittest tests.test_v23_examples tests.test_v23_http tests.test_v23_sdk tests.test_codex_mcp
```

构建命令会在 `runtime/artifacts/` 下生成 wheel 与 `memory-service.pyz`。在源码目录以外使用时，可在虚拟环境中安装生成的 wheel。打包范围见 [构建脚本](../scripts/build_distribution.py)。源码目录中的示例、测试和记忆图谱单独保留。

[集成参考](v2.3-design/DELIVERY-GUIDE.md) 包含可选 ONNX 模型、AST 插件、模型路由和旧库迁移的细节。

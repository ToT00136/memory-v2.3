# Conversation Memory v2.3

**让 AI 助手记住项目决定，查得出依据，也能在依据撤销后停止引用。**

[运行示例](#运行示例) · [接入 MCP](#接入-mcp) · [HTTP 与 SDK](#http-与-sdk) · [开发指南](docs/GETTING-STARTED.md) · [发布范围](RELEASE.md)

假设项目周会上定下了周五发布。几天后，你换了一个会话，助手仍能找到这个决定，还能告诉你它来自哪份纪要。如果纪要有误、已经撤回，下一次检索就应当排除仅由它支持的决定。

Conversation Memory 把记忆和来源分开保存。宿主选择写入的内容，服务用 SQLite 保存记录、来源及其关联。读请求按工作区、主体和视角检查访问权限。基础检索在本地运行，不需要模型、API Key 或聊天账号。

## 运行示例

准备 Python 3.10+ 和 Git，在终端运行以下命令。若系统使用 `python3`，请相应替换 `python`。

```sh
git clone https://github.com/ToT00136/memory-v2.3.git
cd memory-v2.3
python -m examples.quickstart
```

```text
写入  星河项目的发布窗口定在周五下午。
召回  1 条
来源  release-notes-01
撤销来源后再次召回  0 条
```

[示例代码](examples/quickstart.py) 在本机随机端口启动 HTTP 服务，通过 Python SDK 完成写入、召回、查证与撤源。示例使用临时目录和随机令牌，退出时关闭服务并清理示例数据。

## 记忆、来源与权限

| 你想做的事 | Python SDK | 服务如何处理 |
| --- | --- | --- |
| 记录一个决定 | `remember` | 把记忆绑定到一个或多个来源，支持幂等重试 |
| 回答当前问题 | `recall` | 在获准的范围内检索，返回记忆和证据标识 |
| 取出任务需要的约定 | `working_set` | 按主体、类型或字段选择当前记录 |
| 核对依据 | `evidence` | 获取对应来源的摘录，读取完整原文需额外授权 |
| 忘记某条记忆 | `forget` | 按记忆或获准的主体选择要移除的记录 |
| 撤销一份来源 | `revoke_source` | 使该来源失效，影响依赖它的记忆 |

**忘记与撤源的区别**在于操作对象。要移除一条错误结论，用 `forget`。如果整份会议纪要都已作废，用 `revoke_source`。应用还需要处理已经发出的回答、外部缓存和备份。

## 接入 MCP

可直接把本地记忆交给支持 stdio 的 MCP 客户端。下面的命令从仓库根目录启动 Codex 对应的进程，进程会等待客户端从标准输入发送请求。

```sh
python -m adapters.codex_mcp --data-dir ./runtime/mcp/codex
```

其他入口有 `adapters.claude_mcp`、`adapters.gemini_mcp` 和 `adapters.deepseek_mcp`。各入口共用同一套实现，按客户端区分工作区。请为每个入口指定独立的数据目录。

- `memory_remember` 保存一条带来源标记的记录。
- `memory_search` 查询相关记忆并返回 ID。
- `memory_forget` 按明确列出的 ID 遗忘。
- `memory_status` 查看存储版本和检索后端。

应用程序可通过 [MCP 启动配置](docs/GETTING-STARTED.md#本地-mcp) 使用绝对路径。已有 HTTP 服务时，还可以使用[只读桥接](docs/GETTING-STARTED.md#只读-mcp-桥接)。

## HTTP 与 SDK

需要让多个程序访问同一个工作区时，运行独立的 HTTP 服务。下面是 PowerShell 示例，令牌只存在于当前终端及其子进程环境中。

```powershell
$env:MEMORY_HOST_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
python -m memory_service --config examples/memory.example.json --data-dir runtime/demo
```

默认地址为 `http://127.0.0.1:5032`。客户端需要相同的令牌。参见[同一终端启动服务并调用 SDK](docs/GETTING-STARTED.md#运行六个操作)，或直接查看 [Python 示例](examples/host_memory.py)、[JavaScript SDK](sdk/js/index.mjs) 和 [JSON Schema](core/contracts/memory-v2.schema.json)。

## 可选组件

| 组件 | 用途 |
| --- | --- |
| [本地语义检索](core/memory/StoreFactory.py) | 准备好 BGE ONNX 资源后可用混合检索。缺少模型时仍可用词法检索 |
| [AST 插件](plugins/ast/README.md) | 查询代码引用、变更影响和快照差异。Python 使用标准库，JS/TS 的解析能力取决于本地依赖 |
| [模型路由与管理页](services/model_router) | 管理模型配置、路由和预算。用 `python -m services.model_router --demo --port 8789` 启动合成演示，打开 [Memory Switch](http://127.0.0.1:8789/manage/) |
| [记忆图谱](visualization) | 在浏览器查看已有数据的会话关系与来源。公开仓库不附带个人记忆库 |

## 开发与数据边界

- [接入与调试](docs/GETTING-STARTED.md) 介绍 SDK、令牌、工作区、版本冲突、构建与测试。
- [集成参考](docs/v2.3-design/DELIVERY-GUIDE.md) 说明迁移、视角、AST 和模型管理。早期[架构设计](docs/v2.3-design/ARCHITECTURE.md) 包含规划中的功能，接口字段以当前代码和 Schema 为准。
- [公开版说明](RELEASE.md) 列出了发布内容、隐私处理和验证范围。配置真实服务前，请将凭据、数据库、审计日志和导出文件放在私有目录。发给模型或 MCP 客户端的检索结果受接收方的数据处理方式影响。

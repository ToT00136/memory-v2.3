# Model Router：给任意模型接入的项目内路由服务

> 目标设计，尚未实现。本服务可选，独立于 [Memory Core](ARCHITECTURE.md) 和 [AST Plugin](AST-PLUGIN.md)。Memory Core 不拥有 chat UX；稳定记忆接口见 [PUBLIC-API.md](PUBLIC-API.md)，抽离 DSH 的顺序见 [MIGRATION.md](MIGRATION.md)。

## 1. 借鉴范围与产品职责

借鉴 CC Switch 的 provider profiles、本地路由、协议适配、模型映射和故障转移思路。参考的是其在提供方与调用方之间设置代理的能力；项目自身将这些能力实现为可独立启动、配置、观测的服务，不接管桌面 CLI 配置、不切换用户全局账号。[CC Switch 官方仓库 README](https://github.com/farion1231/cc-switch/blob/9fcd4bf8271a4a8e146de7831e81b549334674b6/README.md)

| 组件 | 负责 | 不负责 |
|---|---|---|
| 宿主 Agent / IDE / App | 对话历史、用户界面、任务调度、上下文选择、工具执行、记忆调用 | 把召回文本当授权 |
| Memory Core | remember/recall/forget/revoke/working-set/evidence；认知候选与来源治理 | 聊天补全、持有模型密钥、替宿主执行工具 |
| Router | 处理宿主显式提交的模型请求，选择 profile，转换受支持协议，注入密钥并转发 | 自动读取全部记忆、自动记住整段聊天、主动拉取代码、给予外发或执行许可 |
| Channel Adapter | 微信/QQ等事件与消息适配、通道身份和来源映射 | 决定唯一模型，绑定 Core 的部署 |

“任意模型”是两层兼容承诺：任何模型的宿主都能调用稳定 Memory API；模型流量只有在 Router 已实现对应协议及能力时才经 Router 发送。模型未被 Router 支持时，宿主仍可使用自己的客户端并独立读写记忆，不必等待新协议插件。

最小 Core 部署没有 Router 仍可使用全部基础记忆操作；Gestalt、Inertia、Reflection 默认全部开启，其中 Reflection 默认使用本地规则与证据一致性检查。可选远程反思另外检查 disclosure grant 与预算，不把默认开启解释成默认允许把记忆发送给提供方。

## 2. 入口、部署与处理链

首期提供两个模型数据面入口，使用独立服务地址避免与 Memory 的 `/v1/*` 路由混淆：

| 入口 | 宿主输入协议 | 支持的上游 |
|---|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible Chat Completions | `openai_chat`，以及能力满足时转换至 `anthropic_messages` |
| `POST /v1/messages` | Anthropic Messages | `anthropic_messages`，以及能力满足时转换至 `openai_chat` |
| `GET /v1/models` | Router定义的可用模型别名列表 | 只列当前principal可调用的映射，不列全部secret/profile |
| `GET /router/v1/capabilities` | Router控制契约 | 协议版本、模型能力、转换支持及受限原因 |

模型入口保留各自协议封装；profile管理、路由策略与配置诊断使用受限管理面 `/router/v1/*`。管理权限和调用权限分离，不能通过一个 chat 请求新建 provider 或指定任意 `baseUrl`。

```mermaid
flowchart LR
  H["宿主显式模型请求"] --> A["本地认证 / scope / route权限"]
  A --> P["锁定profile与route revision"]
  P --> C["能力与外发许可检查"]
  C --> I["同协议适配或有限IR转换"]
  I --> B["预算预留 / deadline / circuit"]
  B --> S["读取secretRef并注入上游鉴权"]
  S --> U["选定提供方"]
  U --> O["流式转换 / 背压 / 脱敏"]
  O --> H
```

默认监听 loopback 或受控本地 socket，仍强制服务认证。宿主持有的是 Router scoped credential，不能直接访问 secret store；远程部署增加 TLS 与接入控制。模型响应按入口协议返回，Memory SDK 不添加 chat 方法，Router 也不承接 Memory 的来源数据库。

每次请求在开始时固定 profile/route revision、模型映射和能力集。在途请求不因管理员热更新改变上游或半路换模型；新请求采用新 revision。关闭 profile 可以阻止新调用，取消在途请求是否成功须明确报告，不承诺上游一定停止计费。

## 3. Provider profiles 与模型映射

以下 YAML 是配置设计示例，`.example` 地址和模型 ID 是占位值，不是可用凭据或现成部署配置。

```yaml
schemaVersion: 1
profiles:
  - id: provider-a
    revision: 7
    enabled: true
    protocol: openai_chat
    baseUrl: https://provider-a.example
    endpointPaths:
      generate: /v1/chat/completions
    secretRef: vault://conversation-memory/provider-a
    authScheme: bearer
    allowedScopes:
      - {tenantId: t_demo, workspaceId: w_memory, namespace: architecture}
    disclosureDomain: provider-a-contract
    capabilityRevision: 3
    timeoutMs: {connect: 3000, firstByte: 20000, idle: 15000, total: 60000}
    modelMap:
      reasoning-default:
        upstreamModel: MODEL_ID_A
        capabilities: [text, tools, stream]
        contextLimit: 32000
        outputLimit: 4000
  - id: provider-b
    revision: 4
    enabled: true
    protocol: anthropic_messages
    baseUrl: https://provider-b.example
    endpointPaths:
      generate: /v1/messages
    apiVersion: DEPLOYMENT_TESTED_VERSION
    secretRef: vault://conversation-memory/provider-b
    authScheme: x_api_key
    allowedScopes:
      - {tenantId: t_demo, workspaceId: w_memory, namespace: architecture}
    disclosureDomain: provider-b-contract
    capabilityRevision: 2
    modelMap:
      reasoning-default:
        upstreamModel: MODEL_ID_B
        capabilities: [text, tools, stream]
        contextLimit: 32000
        outputLimit: 4000
routes:
  - alias: reasoning-default
    revision: 5
    candidates: [provider-a, provider-b]
    maxAttempts: 2
    totalDeadlineMs: 60000
    retryableStatus: [429, 502, 503, 504]
    crossProtocol: supported_subset_only
    streamingFailover: before_first_event_only
    requireDisclosureGrantForEveryCandidate: true
```

allowedScopes 中每项对应完整 `(tenantId, workspaceId, namespace)`，并与已验证 principal 的 grants 求交；单独的 workspace 字符串不能成为授权依据。

以上限额仅为可配置示例，不表示任一真实模型能力。发布配置前必须将实际模型 ID、API 版本、上下文窗口、输出上限、数据边界和价格计量方式核验为该提供方支持的值。`capabilities` 不能单凭“兼容 OpenAI”字符串推断；协议探测或契约测试的结果绑定 profile、上游模型与能力 revision。

profile 还应支持 allowed hosts、TLS 校验、代理策略、保留/地域约束、请求大小上限、流式支持、工具调用约束、断路器参数与计费币种。secretRef 只存标识，由独立 secret provider 解析；允许受管 secret file、环境注入或 vault，API 不返回 secret 值。认证方案由已实现的协议适配器定义，任意请求体不能新增鉴权 header 模板。

模型映射规则：

1. 宿主提交逻辑别名，例如 `reasoning-default`，route 选出 profile 后再查该 profile 的 upstreamModel；别名不是对某个供应商模型名称的伪装。
2. 未知别名返回 `unknown_model_alias`；禁止默默改成“最接近”的模型。允许直接模型 ID 的场景也必须登记和授权，不把未知字符串原样转发。
3. 各备选模型必须满足本次请求的能力、上下文长度、输出预算与数据外发许可。主路由有映射不代表备选自动有权限。
4. 模型名映射与参数映射分开。reasoning effort、temperature、结构化输出等逐模型校验；例如请求的 `ultra` 不受支持时显式拒绝，不无声删除或改为低档位。
5. 对外响应保留入口协议允许的 model 信息，并以受限审计记录 requested alias、实际 profile/model 与 revision。真实提供方属于敏感配置时，普通调用方只见稳定route/attempt标识；管理员才可查看详细映射。

## 4. 双协议与有限中间表示

OpenAI Chat Completions 使用 messages 与工具相关字段，流式输出采用增量事件；Anthropic Messages 使用消息 content blocks、独立 system 内容及工具使用/结果块。具体字段随各自版本演进，适配器须固定已测试版本，不能只做字段重命名。[OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)、[Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create)

Router 内部中间表示 IR 至少区分：指令层级、按序消息与内容块、工具定义、工具调用 ID 和参数、工具结果、输出限制、流式事件、结束原因与 usage。IR 是受支持语义交集的表示，不能宣称任意厂商特性都可无损转换。原生拓展保留在有命名空间的扩展对象中，只能交给声明支持该拓展的适配器。

| 语义 | 转换规则 | 无法等价时 |
|---|---|---|
| 普通 user / assistant 文本 | 保留内容及顺序，按目标协议组织文本块 | 内容超限显式报错，不静默截掉关键历史 |
| system / developer 指令 | IR保留层级；同协议按已测能力转发 | 目标无法保持developer层级时默认 `unsupported_role_semantics`；只有宿主显式选择并知晓的适配策略才可转换，不能塞成普通user文本 |
| tool schema | 名称、说明、参数schema逐项验证 | schema关键字或tool_choice不受支持则拒绝，不能假装强约束仍有效 |
| 工具调用及工具结果 | 保留call ID、名称、参数和对应结果；正确映射到目标的调用/结果块 | 丢失ID、重复结果、顺序不合法则拒绝；Router不执行工具 |
| 工具参数 | 完整非流式参数须JSON合法；流式参数按调用ID暂存并校验完整结果 | 不完整JSON不能提前宣布工具调用可执行 |
| stop / finish reason | 区分正常完成、长度限制、工具等待、拒绝和错误 | 不认识的终止原因只在IR保留unknown；目标协议无对应可编码扩展时返回协议错误，不发出非法unknown枚举或一律写stop |
| usage | 保存provider原始计量维度及可比较的标准字段 | 不把缓存token、推理token直接当同一单价；缺失标unknown，不编造精确费用 |
| 多模态、思考块、缓存控制、服务端工具 | 仅在双方能力和许可匹配时转发 | 首版不支持的跨协议特性明确拒绝；不可把思考或签名块改成普通可见文本 |
| 多候选输出、logprobs、strict schema等拓展 | 同协议经白名单校验，跨协议按能力矩阵处理 | 不能只保留第一个候选或丢失约束后仍宣称成功 |
| 未知请求字段 | 校验字段所有权与适配器版本 | 默认返回unsupported_parameter；仅已登记的原生拓展可透传 |

首版跨协议验收范围为文本、基础工具调用/工具结果和SSE，通常限定单个输出候选。其他能力独立扩大支持矩阵。协议兼容指请求被正确接纳或明确拒绝，不代表不同模型答案、推理过程或token数量等价。

同协议优先使用最薄适配层，保留支持的原生语义；仍执行认证、能力、外发、限额与错误脱敏。未经验证的厂商“兼容接口”单独标记 capability 缺口，不影响 Core 面向该宿主的记忆能力。

## 5. 流式转换、取消与工具边界

两个协议的SSE事件模型不同。OpenAI流式调用返回增量chunks，Anthropic以消息和内容块事件组织流；适配器需要状态机，不能把每段字节当完整JSON。[OpenAI Streaming](https://developers.openai.com/api/docs/guides/streaming-responses)、[Anthropic Streaming](https://platform.claude.com/docs/en/build-with-claude/streaming)

状态机按 request 和协议内稳定索引跟踪消息开始、内容块、参数delta、usage和结束。OpenAI 工具增量按 `(choice.index, tool_calls[].index)` 关联；后续片段可能不再携带 ID/name，不能按缺失 ID 新建调用。Anthropic 按 content-block index 关联其起始 tool_use.id，保留索引到调用 ID 的映射。处理TCP切包、UTF-8边界、跨块JSON片段、空delta、keepalive和取消。工具调用ID如果需要改写，建立本次会话内可逆映射；后续宿主提交工具结果时必须能恢复关联，不能依赖进程内不可恢复的随机映射。优先采用保留原ID或无状态可验证映射，明确长度限制。

- 文本/工具内容块完成、模型给出 finish reason、传输结束及工具参数完整校验是不同状态。OpenAI 请求 include_usage 时，尾部 usage chunk 的 choices 可能为空；收到 finish reason 后仍处理 usage，直到协议结束标记 `[DONE]`。Anthropic 的累计 usage 字段按协议覆盖更新，不能逐事件相加。中断时缺失用量标为 unknown，不把局部计数冒充最终账单。[OpenAI 流式事件](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events)、[Anthropic Streaming](https://platform.claude.com/docs/en/build-with-claude/streaming)
- 在返回首个应用事件前完成路由、协议和能力检查；首个事件一经向客户端提交，就固定该attempt，之后失败返回流内终止错误，不接上另一模型内容。
- 客户端断开或主动取消时，向上游传播取消并释放本地资源；上游是否已执行或计费未知时保留 `outcome_unknown` 及预算预留，不把客户端断开当零成本。
- 设连接、首字节、空闲和总超时；重试共享总deadline，不为每个备选重新获得完整60秒。
- 施加缓冲区上限和背压；超限返回受控错误并中止上游，不无限缓存超大参数或整段响应。
- Router只返回工具请求；宿主根据独立权限检查决定是否执行，并将结果传回。工具调用在流结束前只作为候选事件，不能由Router自行触发副作用。

## 6. Failover 与预算

故障转移默认有序候选、有限次数和带抖动退避；不在多个提供方同时广播同一私密请求。每次attempt都重新检查候选能力、secret可用性、数据边界、授权和剩余预算。跨提供方failover是一次新的数据披露，不能沿用只授权给原提供方的grant。

| 状态 | 默认行为 |
|---|---|
| 发送前连接失败、受控DNS/TLS失败 | 检查配置与安全原因；可重试的临时故障才进入下一候选，TLS身份错误不降级验证 |
| 429、明确临时502/503/504且尚未输出 | 在剩余deadline内遵守Retry-After、退避，并选择获授权候选 |
| 请求格式、上下文过长、能力不支持 | 直接报错；不靠换模型隐藏不兼容 |
| 401/403、外发许可拒绝、预算不足 | 不自动改账户/提供方绕过；向宿主返回稳定错误，供管理员修正 |
| 已产生客户端可见事件、工具调用或部分正文 | 不自动failover，不拼接回答；宿主决定是否发起一轮新的显式请求 |
| 上游收到请求后超时，执行结果未知 | 记录outcome_unknown；仅对明确允许重试的无副作用生成，在预算覆盖重复成本时考虑重试 |
| 带上游服务端工具或其他可能副作用的请求 | 无明确幂等保证时不自动重放；入口幂等键不能伪造上游exactly-once |
| 同一候选持续临时失败 | 触发按profile/model统计的断路器；half-open只发有限探测，探测也受预算和外发限制 |

调用前预留本次最大允许成本或token预算；完成后按可获得的usage结算。失败但可能已计费的attempt保留未决费用，后续对账，不提前释放全部预算。请求级预算覆盖所有attempt，防止failover使持久反思预算被绕过。预算记录不存prompt正文。

如提供方支持幂等键，适配器在已核实的语义范围内传递；跨提供方不假设键共享。Router自己的request ID只用于审计、去重和追踪，不能证明模型服务只执行一次。

## 7. 密钥、外发许可与来源撤销

密钥仅在路由层向已验证endpoint发送时注入：宿主的Router凭证、Memory Bearer和执行证明在入口终止，不转发给上游。strip来路鉴权和不受支持的provider headers，然后由适配器生成上游鉴权；密钥不出现在IR、profile导出、错误原文、访问日志、trace或Memory数据库中。

`baseUrl` 只由授权管理员配置，配置校验及每次连接都约束host、scheme、端口和解析后的地址，防止SSRF与DNS重绑定。外部提供方默认HTTPS，禁止跟随跨origin重定向携带密钥；本地模型的HTTP/私网例外必须显式登记。provider返回的URL、模型输出或用户消息不能更改下一跳。profile更新先验证新配置，再原子发布revision。

数据披露由宿主或Core的独立安全策略授权，Router执行约束而不自行创造许可。远程反思grant至少绑定principal、scope、目的、来源/字段范围、有效期、允许接收方集合、预算和可重试范围。来自不可信请求体的“已获授权”标记无效；受信网关提供可验证、受众限定的许可或通过权威服务在线检查。

涉及Core来源的请求，在数据装配、每个attempt真正外发前，以及反思结果准入前重新验证当前来源状态和grant。Core的scope安全gate将最终正文释放授权与撤销提交序列化；独立Router不能靠缓存epoch自行决定外发。网关发放的许可必须是受约束的当前释放决定，不能成为可重复使用、绕过后续撤销的长期token。

撤源之前已经获准发往提供方的数据无法远程召回。撤源之后停止新的释放授权和后续failover，取消仍可取消的请求；在途推断返回后若依据失效，不写入候选或工作集。只记录必要审计元数据，不为了诊断再保存被撤正文。宿主自行直连模型时，必须由宿主承担同样的披露职责，不能宣称Router控制了其全部流量。

## 8. 接入流程与 DSH 迁移

宿主的一轮典型流程如下：

1. 用Memory SDK按scope读取working-set/recall，需要代码结构时查询AST证据，并检查有效版本和状态。
2. 宿主在其授权范围内选择上下文、确认接收提供方和所需能力，显式发起模型请求；可以经Router，也可以使用已有模型客户端。
3. Router只做本次协议、映射、密钥、路由和传输处理；模型回复回到宿主。
4. 宿主独立审批并执行工具，必要时将用户确认、执行结果与真实provenance调用remember写入；不是把整个模型回复自动升格事实。
5. 默认本地Reflection检查新证据与已有记忆的一致性；可选远程增强另行获准，结果作为派生候选。

当前DSH配置事实来自 [wechatagent.example.json](../../platform/config/wechatagent.example.json) 与 旧版宿主启动器。它们只证明现有产品选用DSH provider/model及桌面启动依赖，不能证明DSH传输层符合任一标准协议。

迁移先用 `DshCompatAdapter` 封装现调用，再核实能力与传输契约。若支持标准API，就登记为对应协议profile；若属于宿主专有接口，保留单独的兼容适配器，不把私有依赖带入Core或伪称原生OpenAI兼容。验证新的Router后逐宿主切换，保留可回滚profile revision，不改用户电脑或桌面CLI配置。

## 9. 错误、观测与验收

公共错误使用入口协议允许的错误封装和稳定分类；受限管理面保留request ID、attempt ID、route/profile revision、延迟、状态、重试理由与预算。上游错误正文先脱敏，不直接把provider堆栈、请求内容、密钥或内部URL透传给宿主。请求/响应正文记录默认关闭；临时诊断如需正文必须另行授权、限期并受来源撤销治理。

关键错误包括 `unknown_model_alias`、`unsupported_capability`、`unsupported_role_semantics`、`unsupported_parameter`、`disclosure_denied`、`budget_exhausted`、`upstream_auth_failed`、`upstream_unavailable`、`stream_interrupted` 和 `outcome_unknown`。失败不能触发秘密回退到未登记模型或直接绕过Router的provider请求。

| 验收场景 | 通过条件 |
|---|---|
| 两种入口、两种上游 | 四种组合的支持子集正确转发；不支持能力明确拒绝 |
| 指令层级与工具round trip | system/developer层级不被静默弱化；tool ID、参数、结果可准确往返 |
| SSE拆包、并行工具参数、取消 | 不串call ID、不提前执行工具、不无限缓存；取消可观测 |
| 首事件后上游失败 | 返回本次流失败，不拼接备选模型回答 |
| 429与部分预算消耗 | 候选独立检查许可，所有attempt共享deadline与预算 |
| 401/403或grant拒绝 | 不自动切换账户规避限制 |
| 同一记忆来源中途撤销 | 不再给予新外发授权；失效结果不准入；在途披露边界如实记录 |
| 恶意baseUrl、redirect及来路鉴权 | 拒绝越界目标；上游不获得宿主Memory/Router凭证 |
| 默认能力与依赖隔离 | Router停机时Core六操作和本地Reflection继续运行，三认知开关仍有效 |
| 更换模型或通道 | 不迁移记忆库、不改Core协议、不要求部署聊天界面 |

首版优先交付可测的有限协议互操作与上述边界，不以“任意模型”为由承诺无损支持所有厂商特性，也不把路由服务扩张成聊天产品。

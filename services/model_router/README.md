# 项目内 Model Router（P4）

Router 可独立运行，Memory Core、SDK、本地 Reflection 无需启动它。提供 `POST /v1/chat/completions`、`POST /v1/messages`、`GET /v1/models` 和受 admin 角色限制的 `GET /router/v1/capabilities`。不执行工具、不自动保存聊天、不读取记忆数据库或桌面账号。

```bash
python3 -m services.model_router --config examples/router.example.json --state-dir runtime/model-router
```

示例只登记本地模型，模型 ID 是占位符，外发 grant 已过期（`expiresAt: 0`），因此原样启动不会获得推理授权。部署者须填写自己已验证的模型、能力、期限、token 预算，通过 `MODEL_ROUTER_TOKEN` 和 `LOCAL_MODEL_KEY` 环境注入服务凭据与上游凭据。两种凭据相互独立。服务仅绑定 `127.0.0.1`；远程使用需要独立 TLS 网关。

请求仍用原生模型协议，`model` 是受控 alias。principal 只登记一个 scope 时默认使用该 scope；多个 scope 时以 `X-Router-Scope` 传完整 JSON 对象（tenantId/workspaceId/namespace），服务与凭证授权求交。模型 JSON 不能指定 URL、profile、密钥或凭空声明外发许可。

Profile 配置包含 protocol、baseUrl、allowedHosts/allowedPorts、secretRef、revision/capabilityRevision、allowedScopes、disclosureDomain、modelMap、输出/上下文限制和 timeoutMs。模型映射逐 candidate 查找，不透传未登记名称。管理更新通过重新加载配置（POSIX `SIGHUP` 或嵌入式 `configure`）；先校验完整配置，再原子发布，在途请求固定旧 profile/route revision，权限仍使用当前 credential/grant；热更新撤销凭证、收紧 scope/接收方或轮换 token 会阻断后续释放。HTTP 管理面不提供 secret 导出或写入接口。

支持的协议交集是单候选文本、system、基础工具 schema/调用/结果、tool_choice、输出限制、temperature/top_p、stop 和 SSE。developer 仅限声明该能力的 OpenAI profile；跨到 Messages 明确拒绝。多模态、thinking、服务端工具、strict schema、未知厂商参数、max_completion_tokens 和多候选均明确拒绝，不能作为任意模型的全功能无损转换器。Anthropic 转 OpenAI 遇到 tool_use 之后再出现 text 的块顺序也明确拒绝；同协议保持块顺序。`max_tokens` 是输出预算；没有 tokenizer 时以序列化请求 UTF-8 字节数加输出预算做保守容量/预算预留，可能比实际 token 限制更严格。

SSE 按字节增量解码，工具参数按协议索引绑定稳定 call ID，完成时校验 JSON，工具只作为候选事件交回宿主。消费 finish reason 后继续读取尾部 usage 与协议结束。Anthropic 累计 usage 覆盖更新；缺失用量不编造零成本。首个应用事件后失败只返回流内错误，不接上下一模型。生成器关闭和 HTTP 客户端断开会取消并关闭上游连接，可能已计费的请求保留 outcome_unknown。

Failover 仅在允许的临时状态/发送前连接失败且未输出时按候选顺序执行。401/403、能力不符、预算不足、授权拒绝不改账户规避。每个候选重新检查完整 scope、能力、外发许可和预算，共享总 deadline，遵守有界 Retry-After/退避。profile/model 断路器达到阈值后冷却，half-open 只容许一个并发请求。上游已收到而结果未知时默认不重试；显式 `retryUnknownOutcome` 仍需第二次授权与足额重复预算。

Secret provider 在已校验 endpoint、DNS/IP 与预算之后读取 `secretRef`，仅生成发往上游的鉴权 headers；入口 headers 不透传。默认环境 SecretProvider 之外可注入 `.resolve(reference)` 实现。真实 HTTP transport 不使用环境代理，不跟随重定向，固定已校验 IP，以登记 hostname 校验 TLS/SNI；公网提供方默认 HTTPS，HTTP/私网必须显式登记。DNS 解析使用系统 resolver，底层 DNS 阻塞时间取决于操作系统；连接/首字节/读取和重试受 deadline 限制。

默认外发授权仅来自管理员登记的、限 principal/scope/purpose/domain/期限/预算的 `disclosureGrants`。静态 grant **拒绝** `context.sourceRefs`；使用 Core 证据时，嵌入式宿主必须注入 `disclosure_check(principal, scope, profile, context)`，连接当前来源释放栅栏，并在每次实际发送前检查。Router 不声称静态期限 token 可以替代 Core 撤销栅栏，也不将结果自行准入记忆；结果准入由宿主/Core 再次验证来源。

SQLite `BudgetLedger` 为每次尝试持久化预留、实际 token 维度和未知结果，记录不含 prompt。grant ID 是预算周期标识，更新预算周期须换 ID。审计只保存至多 1000 条进程内 request/attempt、profile/model revision、状态与 usage 数字，默认不保存正文和上游错误原文。HTTP profile CRUD、逐 scope/token 统计和可选分币种费用估算已实现，统一用法见 [集成使用说明](../../docs/v2.3-design/DELIVERY-GUIDE.md#router-管理与计费)。没有远端账单对账或汇率换算；注入管理/secret/授权服务不改变 Core 边界。

DSH 现有代码在 `platform/packages/dsh-social-bridge-plugin/native-context.mjs` 调用 `agent.followup(createUserMessage(...))` 和 `agent.cancel({kind:'user'})`，是 native session 接口。`adapters/dsh-native.mjs` 封装已核实的 JS 调用；`adapters/dsh.py` 为注入的 native bridge 提供同形边界。现有宿主保留原调用链，provider/model 只作为迁移提示；尚未把微信宿主切换为 Router，也没有把 DSH 私有接口宣称成标准 HTTP。

验证：`python3 -m unittest discover -s tests -p test_v23_router.py` 使用 fake transport/secret 和合成数据，不开端口、不调用外部模型。Windows 续跑还使用 `runtime\python313\python.exe -m unittest tests.test_v23_http` 验证真实 loopback HTTP 的两个协议入口与 SSE，出站仍为 fake transport。真实提供方兼容性、上游 TLS 网络链路与实际账单未验证。

协议参考：

- [OpenAI Chat Completions 流事件](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events)
- [Anthropic Messages 流事件](https://platform.claude.com/docs/en/build-with-claude/streaming)


## 独立模型管理

同一服务的 `/manage/` 提供 Memory Switch 管理页；`python -m services.model_router --demo --port 8789` 可打开不联网的合成演示。界面复用管理员鉴权、profile CRUD、scope 约束和持久账本，额外提供路由首选切换与不发送请求的配置校验。完整用法与浏览器未验收边界见 [模型管理操作](../../docs/v2.3-design/DELIVERY-GUIDE.md#独立模型管理界面-memory-switch)。

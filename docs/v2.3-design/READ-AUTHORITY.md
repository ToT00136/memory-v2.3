# 读授权契约与端口热路径续修（2026-11-06）

## 基本信息

| 项目 | 范围 |
|---|---|
| 数据边界 | 全部合成/RAM 库；真实 state、现有宿主和真实客户端不动 |

## 读写授权契约

ReadPort 新增必须提供的 authorize(account, chat, operation, body)，无默认 allow。
recall_from_store 在 mutex 内、generation/事实查询之前执行 read 授权；候选/投影后、任何
成功或 stale envelope 返回之前再次执行。直接调用引擎也经过此能力，不再仅依赖 Store
装饰器。创建自定义端口的适配器必须实现当前的 fail-closed 授权，不能复用过期 grant。

Store._authorize_read 委托当前 IdentityConstitution.guard；缓存的是回调，而不是权限结果。
合成 managed 身份测试保留同一个端口，先能直接召回，身份 retired 后直接调用引擎即拒绝。
另测缺失 authorizer 不能构造、首次拒绝不执行 generation/SQL，以及读取期间撤权不释放结果。

**没有把 authorize 冒充整个 read_guard。** Store.recall 的显式装饰器继续维护 provider
选择 revision、身份快照/ABA、resident proof 与释放一致性；HTTP/SDK 的 principal/scope/
subject/view grant 仍由服务入口校验。不同层各司其职，端口不会自行获得 HTTP 权限。

## 持久化步骤

persist_items 从 153 行变成约 19 行编排；PendingFact 显式承载一条已验证事实，防止拆函数
后依赖隐含外层 locals。步骤为：

- resolve_event_identity：事件原文/日期身份合并。
- replay_source_link：已有来源的幂等重放。
- resolve_correction：目标/重复项选择、跨槽拒绝和槽位继承。
- persist_canonical：新增、重复确认或显式纠正分支。
- refresh_event_identity / persist_links / persist_metadata：日期身份、来源与时间/claim/episode。

原始 input_index 用于拒绝结果与向量选择；prepared/vector 对应不变。回执、lease、
来源撤销、commit hook 仍在外层同一事务。复杂 SQL/事实规则未被宣称消失，也不是仅换
函数名：所有状态通过参数/事实对象/端口传递，没有重新借 Store 私有命名空间。

## 静态护栏的范围

在原有 import/私有 Attribute 检查之外，对两个引擎、primitives 与 ports 加入
getattr( 与 __getattr__ 源码禁止断言，并保留 __import__ 禁止断言。它是源码依赖护栏，
不是 Python 沙箱或对任意反射别名的形式化证明。Store 适配器本身的可选扩展发现不混入
算法端口；不会以一个宽泛 __getattr__ 把 Store 隐式转发回去。

## 构造开销与缓存

ReadPort 使用 frozen+slots。Store 在 mutex 内复用端口，embedder、contract、connection、
mutex、vector_cache、inertia 身份或 FTS/阈值/半衰期改变时重建；close 清除缓存引用。
查询编码、来源读取、时钟与授权用具名绑定回调，不在每次 recall 构造 lambda。
clock 读取当前 now，权限检查读取当前 guard，不缓存旧时钟/授权结论。

结构测试验证 100 次不变配置只构造 1 个端口、无 __dict__、字段不可重绑、配置变更重建、
旧缓存遇身份退役仍拒绝。7 批×20000 次 getter 的本机诊断为：缓存约 371.96ns/次，
强制重建约 2430.27ns/次。这只对比 getter，不是完整 recall 提速，也没有复现或据此
宣称修复“端到端 +3%”数字。新的两次授权检查不能作为可选性能开关关掉。

slots 语义依据 [Python 3.13 dataclasses 文档](https://docs.python.org/3.13/library/dataclasses.html)。
没有新增运行依赖，也未宣称运行过 mypy/pyright。


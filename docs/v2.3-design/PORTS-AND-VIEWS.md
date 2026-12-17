# N1–N5 续修：端口边界、事务契约与视角公平性

## 基本信息

| 项目 | 当前范围 |
|---|---|
| 实现边界 | 只改 checkout；真实 state 不读写，现有宿主不启动/改接，不调用付费 API |

## N1：偿还对象依赖，不用 SLOC 代替结构判断

依赖方向改为：

```text
MemoryStore（连接/生命周期/权限适配）
  -> ReadPort / WritePort（显式能力，不带 store 字段或 __getattr__）
     -> MemoryRecall / MemoryWrite（算法）
        -> primitives / TextIndex / DenseRecall / RankFusion / temporal 等独立服务
```

- primitives.py 集中归一化、JSON、敏感字段规则、时间显示、类型/subject 校验和常量。
  fact_key 继续以 MemoryDedup 的既有算法为单源，通过 primitives 公开导出，不复制实现。
- 两个引擎不 import MemoryStore，不取 Store 的私有函数/stdlib 命名空间，也不访问 self._db。
  datetime/json/re/struct/sqlite3 都从自身所需的 stdlib 导入。
- ports.py 用 Connection/Cursor/Mutex/Inertia/Journal Protocol 和显式 dataclass 能力定义
  输入边界。Store 是其中一个适配器；无 Store 继承、私有字段伪装的 fake ports 可以执行
  空召回和回执重放。类型提示不是运行时授权，仍由拥有权限的入口组装这些能力。
- 召回拆为 parse_query、eligibility、retrieve_candidates、live_candidates、rank_candidates、
  project_candidate 与最终 generation 栅栏；入口只是编排，不是原来 150 行函数搬家。
- 写入拆为 validate_request、read_revocations、prepare_items、persist_items、persist_sources
  和事务编排。编码仍在事务外，最终事务重查权限/代际/来源/lease；提交 hook 与回执原子性保留。
  prepare/persist 的 rejected 结果通过 PreparedBatch 显式传递，保留原始索引及向量对应关系。
- 兼容 façade 仍导出部分旧名字，但生产原语消费者已迁到 primitives；它们不再是引擎依赖。
  词法故障注入测试改 patch 真正拥有该步骤的 MemoryRecall 模块，而非 Store 偶然导入的符号。

这里解耦的是 **Store 对象和命名空间依赖**，不是宣称已经支持任意数据库。SQL schema、
复杂事实持久化分支与旧可选扩展仍有耦合；写入的 persist_items 仍是较大的内聚步骤。
没有通过改类行数或让类型检查器忽略错误来声称架构全部完成；未运行 mypy/pyright。

实现参考了 [Python Protocol 文档](https://docs.python.org/3/library/typing.html#typing.Protocol)
与 [Cosmic Python 示例](https://github.com/cosmicpython/code) 的边界思路，未引入框架依赖。

## N2：明确 idle transaction 前置条件

直连 Store 的 remember 要求同一连接没有调用者未提交的事务。若存在，抛出
sqlite3.OperationalError("remember requires an idle store transaction")，不消费/提交/回滚
调用方事务；_generation() 也可能留下事务。调用者必须先完成自己的 commit 或 rollback。

HTTP/SDK 由服务管理连接生命周期，不暴露该连接。此条是已存在的行为契约补文档，
不是本轮新加一个隐式 commit。回归复现 _generation() 后直接 remember 失败、事务与
scope 行仍保留，显式 commit 后同请求成功。

## N3：不比较未校准跨视角分数

跨视角改用 **stratified-round-robin-v1**：视角内保留本地 RRF 排名，跨视角按该排名轮询。
分数再高、候选再多，也不能在有足够匹配的另一视角前吃掉全部名额。

| 输入 | 分配 |
|---|---|
| limit=6，两个视角各有至少 3 条 | 3 / 3 |
| limit=5，两个视角充足 | 3 / 2，请求顺序决定余数 |
| 一边为空 | 全部名额给非空视角 |
| 一边只有 1 条，limit=6 | 1 / 5 |
| limit=1，两个视角非空 | 1 / 0，明确报告未代表的视角 |

不能给每个视角都保证 ceil(limit/views)：不能整除时会超 limit。可行保证是非空且充足的
视角份额差不超过 1；空/耗尽名额回收。响应给出 allocatedByView、availableByView、
unrepresentedNonemptyViews、limitBelowNonemptyViewCount，逐条给 viewRank/mergePosition。
available 是已取回的有界候选数，不是整个库的行数。score/scoreDisplay 仍是本视角数据，
不要求合并后的 raw score 单调下降，也不把这些值变成跨视角校准概率。

## N4：中文短事实

legacy/direct Store 从 4..240 改为 **2..240 Unicode 字符**，“我过敏”“住巴黎”和两字母
事实可存可查，单字仍拒绝。v2 的 1..4000 不变。上游提取器自身的长度/来源/预算规则
仍独立，此处没有把放宽存储合法性写成短事实提取质量提升。

## N5：核清执行路径，不把旧限制误套到 v2

原 v2 recall_views 就逐视角调用同一个 ScopeRuntime.recall / Core Store，self 也不经过
legacy MemoryPipeline 的 self-only planning/coverage。旧 RELEASE 对 legacy 限制的描述
容易让人误以为 v2 把两种不同执行能力混排，现已改清楚。

本轮逐视角返回同一 pipeline 标签（memory-core、legacyPipeline=false、planning 与
coverageExpansion 均 not_applied），并用测试将 legacy MemoryPipeline.recall 替换成必失败
函数，验证 v2 双视角仍成功。**不是把 legacy planning 移植到了 third-person**；旧入口的
降级差异仍保留。公平合并是按本地名次和视角份额，不依赖“分数看起来同尺度”的假设。

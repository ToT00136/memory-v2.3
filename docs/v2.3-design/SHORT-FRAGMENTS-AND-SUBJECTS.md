# 标识符组件、短片段与 subject 省略规则（2026-11-06）

## 基本信息

| 项目 | 范围 |
|---|---|
| 匹配规则 | 按查询片段占命中词元的比例判断 |
| 数据 | 合成库/现有本地模型，真实 scope、state 和现有宿主不读取/改接 |

## 为什么保留严格边界，仍增加弱匹配

原严格标识符边界能阻止 Go→Django、Rust→RustPython、5kg→15kg，但也会挡住
2.3→v2.3。新增的是有标记的弱候选，不是把严格词法判断改成无条件 substring。

现在有两个明确区分的弱词法分支，**不是单纯把 4 调大**：

1. **完整组件**（identifier-component）：对整个 NFKC/casefold 后的 ASCII 标识符查询，
   用下划线、字母/数字交界拆出组件，连续带点数字版本保持整体。查询与完整组件完全相等
   才接纳，至少 2 字符，不再受 4 字符上限或整体 token 60% 约束。
   例如 python3.13 → python、3.13；build_distribution → build、distribution。
   没有 Python/版本/命令词白名单，也不按驼峰猜测语言实体：RustPython 不拆成 Rust/Python。
2. **普通短片段**（short-fragment）：仍是长 1..4 的 ASCII 标识符查询，query 占整个
   token 至少 **60%**；字母和数字用同一比例规则。Pyth/Python 约 67% 可补；长而不完整的
   ython/python3.13、distrib/build_distribution 仍拒绝，不把长句任意拆成半词。

公共约束：
- token 是 ASCII 字母数字及下划线/+/# 的连续部分，点号连接版本部分；连字符分隔。
- 数字段完整性同时约束严格词、SQL 候选与片段回退：不能把 3 当 12.3、12 当 12.3、
  2.3 当 2.3.4，也不能把 3.1 当 python3.13、2.3 当 12.3/2.30，或把 5kg 当 15kg。
  数字边缘检查直接相邻数字及“数字+点 / 点+数字”，组件不是任意位置的 substring。
- 同一行已有严格命中时保持原评分，不重复计为弱命中；完整标识符和显式分隔符不降权。
- 保留原 short_fragment_coverage 的 <=4/60% 含义；新增 identifier_lexical_match 返回
  组件/片段类型和覆盖分解，SQL 候选与最终排名共用这套匹配，不另外维护版本词表。

| query / token | 整体 token 占比 | 新词法分支结果 |
|---|---:|---|
| python / python3.13 | 60% | 完整组件，长度 6 不再挡住 |
| 3.13 / python3.13 | 40% | 完整组件，不伪称整体占比达到 60% |
| build / build_distribution | 约 28% | 完整下划线组件 |
| distribution / build_distribution | 约 67% | 完整下划线组件，长度 12 不再挡住 |
| 2.3 / v2.3 | 75% | 完整版本组件 |
| Pyth / Python | 约 67% | 普通短片段，证明纯字母走同一比例规则 |
| Go / Django | 约 33% | 非完整组件且占比不足，拒绝 |
| Rust / RustPython | 40% | 非完整组件且占比不足，拒绝 |
| 5kg / 15kg | 75% | 非完整组件且数字段截断，拒绝 |
| 3 / 12.3 | 25% | 严格边界也拒绝，不再误当点后独立整数 |
| 2.3 / 2.3.4 | 60% | 不接受点分版本的截断前缀 |
| 2.3 / v12.3 或 v2.30 | 60% 或更高 | 非完整组件且数字段截断，拒绝 |
| distrib / build_distribution | 约 39% | 不是完整组件且长度超过普通片段上限，拒绝 |

60% 是明确可审查的工程默认，不是用生产数据校准出的质量阈值。所有部分匹配仍可能
歧义；本轮未以“命中被补回”声称最终答案一定正确。向量匹配继续独立走已有阈值，
本规则只保证词法分支不会把 Go 当 Django 的完整词，未验证模型实体区分的泛化质量。

## 候选、权重与可解释性

- 严格候选优先填充原有最多 200 个词法候选槽；弱候选只用剩余槽，不能在来源检查前
  把严格候选挤出。FTS、无 FTS、FTS 故障均使用同一匹配规则和相同 scope 筛选。
- 不是只给 rank 一个大数字：RRF 会重新枚举位置，孤立弱候选仍可能变回第一名。
  现在明确把弱候选的**词法 RRF 贡献乘 0.2**，向量贡献不受这一词法折扣影响；原始
  confidence/importance/来源/时间语义不改。只剩一个弱候选时也确实降权。
- 部分匹配返回 partialHit=true、partialCoverage，lexicalHit=false（不是完整词命中）。
  partialKind 区分 identifier-component / short-fragment；componentCoverage 对完整组件为
  1.0，对普通片段为 null；partialCoverage 始终是 query/整个 token 的真实占比。
  scoreBreakdown 的 method 分别为 rrf-60-identifier-component-v1 / rrf-60-short-fragment-v1，
  同时给出 lexicalWeight、unweightedRrf。v2 retrievalSignals 保留同样标记；legacy pipeline
  的有效候选门槛保留弱信号，不用 componentCoverage=1 伪装成完整事实的严格词法命中。
- 旧 src 枚举将这类信号归到 fts 词法家族，**不表示它是完整词或实际一定由 FTS 命中**；
  消费者应同时看 partialHit，不能把它提升为严格命中或新的事实来源。
- 来源/撤源/归档/subject/view/时间与权限仍在统一候选路径检查。substring 是辅助查询，
  仍可能在 SQLite TEXT 内扫描，UDF 在该扫描中逐行执行匹配；标准化后的 query 在候选
  调用内复用。不宣称组件查询已做到索引内 O(log N)，不添加 SELECT * 全库 Python 扫描，
  不降低权限边界。[SQLite FTS5 的 trigram 文档](https://sqlite.org/fts5.html#the_trigram_tokenizer)
  描述的是子串索引，不替代项目自己的标识符边界/组件规则。

## 省略 subject 不等于当前说话者

**低层 Store**：未指定 subjectIds（或低层的 None）= 当前 storage owner/account + chat +
选定 perspective 内全部符合条件的主体，最后受 limit、来源、状态、时间/类型等过滤。
不是自动绑定当前发言者，也不是群聊成员级 ACL；不能把其结果一概当成提问者档案。

**v2 HTTP/SDK**：未传 subjectIds = 当前 principal 在 scope/选定视角获准的 subject 范围；
跨视角取共同获权范围。不越过 grant 搜整个 chat。显式请求未获权主体仍 403；显式 null
不是 v2 的省略默认值。**MCP** 始终传配置绑定的 subjectIds，模型不自行扩大它。

群聊适配器要查询“我”的信息时，必须传已验证发言者的已注册 subject ID，而不是只传
chat、依赖 self 视角或用显示名当身份。允许群聊聚合检索时可明确使用多个主体，但应保留
subjectId/source 标签，不把第二个人的内容归到第一个人。self 是视角，不是说话者 ACL。

用户提供过“1/20 scope 在未指定 subject 时返回第二主体”的观察。本轮**没有读取或
复核这些真实 scope**，不把 1/20 当项目统计；用同 chat 两个主体的合成回归记录设计行为，
并检查 v2 grant 收紧后省略参数仍只返回获权主体。

## 验证与保留项

前一轮新增 8 项回归涵盖占比/NFKC/数字完整性、孤立候选折扣、严格优先、FTS 缺失/故障、
200 候选压力、subject/view/chat/forget、legacy pipeline 及 v2 信号/默认授权范围。
另外保留原 Go/Rust/数字单位边界回归，未靠删断言让新 substring 分支通过。
组件续修另加 tests/test_identifier_components.py 的 10 项回归：四个缺口、NFKC、
长但非组件的拒绝、数字截断、严格评分不变、FTS 缺失/故障、200 候选压力、主体/视角/
归档/活跃/置信度/forget、v2 信号/授权与撤源。首次相关运行的 13 个 subTest error 来自
新夹具 forget 后仍传 generation=0，已改为获取当前 generation；生产事务栅栏没有放宽。

这不替代真实提取、最终回答、群聊实体解析和自然承接质量评估。


### 普通片段交付的历史执行结果（ec77792，不是组件续修数字）

Python ACP mode=0：1396 项、1393 通过、3 跳过、0 失败/错误，113.292 秒；
mode=1 同样结果，112.087 秒；Node 全集 1221/1221、0 跳过，91.742 秒。
首轮 Node 为 1220/1221：定时器用例传入工厂不支持的 now 参数，真实 Date.now 前进时
“提前 1ms”偶发未提前；测试现 mock 真正被调用的 Date.now，保留全部定时器去重/替换/
关闭断言。生产调度器没改，完整 Node 重跑通过，未拿单用例通过代替全量。
日志为 fragments-{acp,utf8,node}-full.log；初次失败另在 fragments-node-timer-before.log。


### 完整组件续修的执行结果

基于 ec77792，功能与 10 项新测试提交为 446a2b8。Python ACP mode=0：1406 项、
1403 通过、3 跳过、0 失败/错误，114.079 秒；mode=1 同样结果，112.748 秒；
Node 全集 1221/1221、0 跳过，94.016 秒。日志为 components-{acp,utf8,node}-full.log，
不是沿用前一轮数字。合成库验证四个 query 分别返回预期行，未读取真实库复测。
codegen 检查通过，当前 wheel/zipapp/sdist 已重建。没有扩大语义模型阈值、运行外部
评测集、调用真实回答器或改变既有宿主接入；不以此报端到端准确率。


### 数字段边界续修（起点 867a677）

原组件路拒绝数字截断，但严格 _literal_match 和 SQL matcher 把点号当普通边界，
使 3/12.3、12/12.3、2.3/2.3.4 误记严格命中。本轮提取 _numeric_pattern 供
_literal_pattern 与普通片段查询共用；SQL 不再手写另一份边界正则，FTS 行过滤也复用
_literal_match。完整的 3、12.3 仍是严格命中，3.13/python3.13 仍走完整组件弱命中。

新增 tests/test_numeric_lexical_edges.py 的 5 项回归覆盖严格/片段一致性、Store、
FTS 缺失/故障、205 条错误前缀不挤占候选预算，以及 lexical v2 API。向量贡献仍独立，
没有据词法边界声称模型不会返回数值相似候选。

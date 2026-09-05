# 模力指数 `keywordEvaluations` 接管品牌评价词设计

## 背景

当前品牌评价词由运行分析阶段的 Agent LLM 从回答原文中提取。系统为每个
`is_mentioned=true` 的 `ObservationBrand` 创建独立任务，经本地置信度、回答原文证据和
品牌指向校验后，将结果写入 `geo_brand_sentiment_phrase`，并汇总
`ObservationBrand.sentiment_label`。

模力指数“获取子任务结果”接口已经在 `data.keywordEvaluations` 返回本品关键词评价分析列表。
本项目提交模力指数任务时，`monitorKeywords` 固定来自项目当前目标品牌，
`monitorKeywordAliases` 来自目标品牌别名，因此该列表可确定性归属当前 Run 的目标品牌。

本设计将 `collection_source=molizhishu` 的目标品牌评价词权威来源切换为 Provider 返回值，
不再为该来源调用评价词 LLM；其他采集来源继续使用现有 LLM 链路。

官方契约来源：
[获取子任务结果](https://doc.molizhishu.com/docs/api/get-subtask-result)。

## 官方出参契约核对

接口为 `GET /task/result/{taskId}/{subTaskId}`，响应顶层为
`success`、`code`、`message`、`data`。`data` 的信息可分为：

| 分类 | 主要字段 |
| --- | --- |
| 子任务与回答 | `subTaskId`、`platform`、`mode`、`prompt`、`status`、`time`、`answerContent`、`pageScreenshot` |
| 引用与推理 | `referenceList`、`citationList`、`reasoningProcess`、`recommendedQuestions`、`searchKeywords` |
| 多媒体与商品 | `mediaContent`、`videoList`、`goods` |
| 错误与计费 | `errorMessage`、`proxyIp`、`amount` |
| 品牌分析 | `mentionPosition`、`mentionContext`、`sentiment`、`competitorRankings`、`allRankings`、`categoryRanking`、`keywordEvaluations` |

`data.keywordEvaluations` 的正式结构为：

| 字段 | 类型 | 语义 |
| --- | --- | --- |
| `keywordEvaluations` | Array | 本品关键词评价分析列表；未获取到时返回 `[]` |
| `keywordEvaluations[].keyword` | String | 归纳后的评价关键词 |
| `keywordEvaluations[].nature` | String | `positive`、`negative` 或 `neutral` |
| `keywordEvaluations[].context` | String | 关键词对应的回答上下文 |

Provider 示例表明 `keyword` 可以是对 `context` 的归一化表达，不保证是上下文的精确子串。
因此本地只能要求 `context` 来自回答原文，不能要求 `context` 精确包含 `keyword`。

## 已确认口径

1. 仅 `collection_source=molizhishu` 改用 Provider 评价词；其他来源保留现有 LLM。
2. 模力指数评价词路径在任何缺失、空值或非法情况下都不回退调用 LLM。
3. 有合法评价词时由 `nature` 集合汇总品牌情感。
4. `keywordEvaluations=[]` 且 `provider_sentiment` 合法时，短语为空，标签采用 Provider 标签。
5. 字段缺失、类型错误，或空数组且没有合法 `provider_sentiment` 时，情感分析不可用，
   `sentiment_label=NULL`。
6. 中性评价词进入词云和下钻，相关筛选支持 `neutral`。
7. Provider 未返回置信度，不制造合成置信度；Provider 评价词的 `confidence=NULL`。
8. 不自动回填历史数据；新采集或人工强制重跑的历史 Run 才应用新逻辑。

## 目标

- 模力指数 Run 的评价词分析不产生 `extract_brand_sentiment_phrases` LLM 调用和费用。
- 轮询、Callback、final sweep 等结果写入路径使用同一 Provider 解析逻辑。
- `geo_brand_sentiment_phrase` 继续作为评价词唯一事实来源，读接口和下游消费者无需平行数据源。
- 保留现有情感分析状态、版本隔离、执行 fencing、幂等重建和不可用语义。
- 支持 Provider 返回的 positive、negative、neutral 评价关键词。
- Provider 数据来源和无置信度事实可审计，不伪造模型或置信度。

## 非目标

- 不使用 `keywordEvaluations` 生成竞品或 Provider-only 品牌评价词；官方字段只描述“本品”。
- 不改变 official 等其他采集源的 LLM 提取提示词、置信度阈值和品牌级任务范围。
- 不新增情感趋势的中性序列；趋势继续只展示正向、负向 presence。
- 不自动扫描或回填历史 `raw_response_json`。
- 不新增前端页面，不修改报告模板，不把原始 Provider 列表建立为第二套查询来源。
- 不在本任务中修改模力指数提交字段；`monitorKeywords` 与目标品牌的绑定关系保持现状。

## 方案选择

### 采用：结构化 Provider 输入，分析阶段统一落事实

Adapter 将 Provider 字段解析为 `PlatformAnswer` 的结构化属性，采集阶段写入
`Observation`；分析阶段按 `collection_source` 分流，最终复用同一评价词事实表和分析状态。

优点：

- 轮询、Callback、final sweep 统一归一化，分析服务不理解 Provider 响应包裹结构；
- 原始响应与业务输入分离，Provider 字段变更的影响被限制在 Adapter；
- 保留现有分析版本、重跑、状态和读侧架构；
- 后续消费者仍只读取 `BrandSentimentPhrase`。

代价是增加一个可空 JSON 列和一次 Alembic migration。

### 不采用：分析阶段直接解析 `raw_response_json`

该方案无需新增 Observation 列，但会让品牌情感服务同时理解轮询、Callback 等响应包裹，
使 Provider 协议渗透到业务分析层；也更难证明所有恢复路径行为一致。

### 不采用：采集完成时直接写评价词事实

该方案会把分析版本、状态、幂等重建和 execution token fencing 引入采集事务，破坏
“采集 → 事实归一化 → 分析”的现有分层，也会扩大采集失败半径。

## 总体架构

```text
模力指数轮询 / Callback / final sweep
  → MolizhishuAdapter 解析 data.keywordEvaluations
  → PlatformAnswer.provider_keyword_evaluations
  → Observation.provider_keyword_evaluations_json
  → AnalysisGraph.extract_brand_sentiment
      ├─ collection_source=molizhishu
      │    → Provider 目标品牌评价词转换（零评价词 LLM 调用）
      └─ 其他 collection_source
           → 现有已提及品牌 LLM 提取
  → 共享的幂等事实写入
      → BrandSentimentPhrase
      → ObservationBrand.sentiment_label
      → ObservationAnalysisState(analyzer_code="sentiment")
```

`AnalysisGraph` 的节点拓扑不变，仍为：

```text
load_run_data → extract_brand_sentiment → persist_results
```

来源分流位于情感服务内部，不建立第二套分析图。

## Provider 采集与结构化存储

### Adapter 输出

在 `PlatformAnswer` 增加：

```python
provider_keyword_evaluations: list[dict[str, Any]] | None = None
```

`MolizhishuAdapter` 增加统一解析函数 `_extract_provider_keyword_evaluations()`：

- `data.keywordEvaluations` 缺失或不是数组：返回 `None`；
- 明确返回 `[]`：原样返回空数组；
- 数组中的对象只复制 `keyword`、`nature`、`context` 三个白名单键；
- 非对象项目保存为空对象 `{}`，使“非空但全部非法”与正式空数组可区分；
- 不在 Adapter 阶段解释 `nature`、截断关键词或判断上下文证据；业务校验留在分析服务；
- 完整 Provider 载荷继续保存在 `raw_response`，便于问题审计。

轮询查询结果、Callback 结果和其他调用统一构造 `PlatformAnswer`，不得分别实现解析规则。

### Observation 存储

`geo_observation` 增加：

```text
provider_keyword_evaluations_json JSON NULL
```

语义为：

- `NULL`：Provider 字段缺失或字段外层类型非法；
- `[]`：Provider 明确返回空列表；
- 非空数组：Provider 项目的三字段白名单快照，保留待分析值的原始 JSON 类型。

`_persist_observation_success()` 与所有复用该方法的采集完成路径负责写入该列。

## 分析阶段来源路由

现有 `extract_observation_brand_sentiments_for_run()` 调整为来源路由入口，或由其调用两个
内部实现：

- `molizhishu`：执行 Provider 评价词转换；
- 其他来源：执行现有 LLM 品牌评价词提取。

LLM 路径的候选范围、提示词、并发、置信度过滤、品牌指向验证和失败语义保持不变。

### 模力指数候选范围

Provider 路径只处理：

- `Observation.status='success'`；
- `Observation.is_valid=true`；
- `normalized_text` 非空；
- 当前 Run 中 `RunBrandScope.brand_role='target'` 对应的 `ObservationBrand`。

目标品牌 `is_mentioned=false` 时不读取或落地 Provider 评价项，清空该品牌旧短语并写
`skipped/brand_not_mentioned`。这样情感 outcome 继续与 `not_mentioned` 样本分离。

### 清理旧竞品事实

旧版本分析可能已通过 LLM 为同一模力指数 Run 的竞品或 Provider-only 品牌写过短语。
新版本重跑时必须：

- 删除非目标 `ObservationBrand` 的既有 `BrandSentimentPhrase`；
- 将其 `sentiment_label` 置为 `NULL`；
- 将 sentiment `ObservationAnalysisState` 写为 `skipped/provider_target_only`；
- 更新其情感分析版本。

这一步保证 Provider 接管后不会留下旧 LLM 竞品事实。

## Provider 字段转换与本地校验

### 字段映射

| Provider | `BrandSentimentPhrase` |
| --- | --- |
| `keyword` | `raw_phrase` |
| `keyword` 经空白归一化 | `normalized_phrase` |
| `nature` | `sentiment` |
| `context` | `evidence_text` |
| 无字段 | `confidence=NULL` |
| 固定来源 | `extraction_model_provider='molizhishu'` |
| 无模型标识 | `extraction_model_name=NULL` |
| 当前版本 | `extraction_version=CURRENT_SENTIMENT_ANALYSIS_VERSION` |

### 校验规则

Provider 数据不执行 LLM 置信度阈值和品牌名出现校验。每一项必须满足：

1. `nature` 是 `positive`、`negative`、`neutral` 之一；
2. `keyword` 是去除首尾空白后非空的字符串；
3. `context` 是去除首尾空白后非空的字符串；
4. `context` 是 `Observation.normalized_text` 的原文子串；
5. 不要求 `keyword` 是 `context` 的精确子串；Provider 可以返回归一化关键词；
6. `raw_phrase`、`normalized_phrase` 沿用现有 100 字符上限；`evidence_text` 最多保留
   500 字符，超长时做确定性截断；
7. 单个 ObservationBrand 内按 `(sentiment, normalized_phrase)` 去重。

数组中部分项目非法时丢弃非法项，并记录包含 Run、Observation、合法数、非法数的警告日志；
只要至少有一项合法数据，整体处理成功。Provider 原始项目仍可从 `raw_response_json` 审计。

### 情感标签汇总

有合法项目时，仅根据合法项目的 `nature` 确定标签：

- 同时存在 positive 与 negative：`mixed`；
- 仅存在 positive：`positive`；
- 仅存在 negative：`negative`；
- 仅存在 neutral：`neutral`；
- neutral 与 positive/negative 同时存在时，positive/negative 决定方向，neutral 不覆盖方向。

`Observation.provider_sentiment` 仅作诊断对照；若它与评价词汇总标签不一致，记录警告，
但不覆盖关键词事实推导结果。

## 空值、失败与状态语义

| 输入情况 | 短语 | `sentiment_label` | AnalysisState |
| --- | --- | --- | --- |
| 至少一项合法评价词 | 整体替换为合法项 | 由 `nature` 汇总 | `success` |
| `[]` 且 `provider_sentiment` 合法 | 清空 | 使用 Provider 标签 | `success` |
| 字段缺失或非数组 | 清空 | `NULL` | `failed/provider_keyword_evaluations_unavailable` |
| 非空数组但全部非法 | 清空 | `NULL` | `failed/provider_keyword_evaluations_invalid` |
| `[]` 且 `provider_sentiment` 非法或缺失 | 清空 | `NULL` | `failed/provider_keyword_evaluations_unavailable` |
| 目标品牌未提及 | 清空 | `NULL` | `skipped/brand_not_mentioned` |
| 目标品牌范围缺失 | 清空可定位的旧事实 | `NULL` | `skipped/scope_missing` |
| 非目标品牌 | 清空 | `NULL` | `skipped/provider_target_only` |

所有失败、缺失、空值路径都禁止回退评价词 LLM。失败仍不改变主 Run 的最终分析状态，
保持现有“情感分析可降级、Run 可完成”的语义。

### 空列表成功时的标签覆盖

现有成功持久化函数默认从短语集合派生标签，空集合会得到 neutral。Provider 路径需要支持
“空短语但标签来自 `provider_sentiment`”，因此共享持久化边界应接收显式的已解析标签，
而不是为 Provider 制造伪短语。LLM 路径仍通过现有 `derive_sentiment_label()` 产生该参数。

## 事务、幂等与并发安全

- Provider 数据在采集期已经落库，情感分析阶段不发起外部 API 或 LLM 调用。
- Provider 路径批量读取 Observation、RunBrandScope、ObservationBrand 和已有 AnalysisState，
  避免逐回答查询。
- 每个品牌事实继续使用“删除旧短语 → 写入新短语 → 更新标签与状态”的幂等替换语义。
- 每个写事务提交前继续执行 execution token fencing；被 stale 接管的旧 worker 不得删除或
  覆盖新执行的事实。
- Provider 路径不再需要 LLM 有界并发，但 `sentiment_job_count` 继续表示处理的品牌级任务数，
  不解释为 LLM 调用数。

## 数据模型与迁移

### ORM 变化

`Observation`：

```python
provider_keyword_evaluations_json: Mapped[list | None]
```

`BrandSentimentPhrase`：

```python
confidence: Mapped[Decimal | None]
```

`extraction_model_provider`、`extraction_model_name`、`extraction_version` 已能表达来源，
不新增平行的 `source_type` 列。

### Alembic

从当前 `0058` head 增加新的监测侧 migration，执行：

1. `geo_observation` 增加可空 JSON `provider_keyword_evaluations_json`；
2. `geo_brand_sentiment_phrase.confidence` 改为可空；
3. 不更新历史行，不扫描 `raw_response_json`；
4. 同步空库全量建表 SQL。

应用回滚不自动 downgrade 数据库。由于新 Provider 行允许 `confidence=NULL`，生产恢复旧应用前
需评估旧下钻接口对空置信度的显示，必要时在回滚后人工重跑受影响 Run。

## 分析版本与兼容 cohort

`CURRENT_SENTIMENT_ANALYSIS_VERSION` 从当前版本升级。新版本同时覆盖：

- 模力指数 Provider 权威评价词；
- 模力指数只写目标品牌情感事实；
- Provider 空列表和不可用语义；
- neutral 评价词读契约。

`ObservationBrand.analysis_version`、`BrandSentimentPhrase.extraction_version` 和 sentiment
`ObservationAnalysisState.analysis_version` 写入新版本。读侧继续使用
`require_sentiment_compatible=True`，旧 LLM 口径与新 Provider 口径不得进入同一兼容 cohort。
现有 ObservationScope 已按 `collection_source` 隔离 cohort，因此 official LLM 与 molizhishu
Provider 事实不会跨来源混算。

## API 契约变化

### `GET /brand-sentiment/filters`

`sentiments[]` 增加：

```json
{"value": "neutral", "label": "中性"}
```

### `GET /brand-sentiment/phrases`

- 显式 `sentiment` 支持 `positive`、`negative`、`neutral`；
- 默认不筛选时返回三种情感方向；
- 聚合键、排序、分页、`answer_ids`、`platform_breakdown`、`latest_seen_at` 不变。

### `GET /brand-sentiment/phrases/{normalized_phrase}/answers`

- `sentiment` 支持 `neutral`；
- `confidence` 从必有 decimal 字符串改为 `string | null`；
- Provider 项目返回 `null`，LLM 项目继续返回实际置信度字符串；
- 回答、证据、Run、平台和 Prompt 字段不变。

### Overview 与趋势

- `overview` 已有 neutral outcome，不新增字段；
- `trend` 继续只返回正向、负向 presence，不新增 neutral 序列；
- `provider_sentiment` 文档语义需修正为模力指数针对 `monitorKeywords` 返回的本品情感，
  不再描述为无品牌指向的回答整体情感。

### 不扩展 `raw_response_safe`

本任务不把 `keywordEvaluations` 复制到回答详情的 `raw_response_safe`。前端和其他消费者应读取
标准品牌情感接口，避免建立 Provider 专属读取契约；完整原始值仅用于内部审计。

## 下游消费者影响

GEO 优化理由证据只读取目标品牌 `BrandSentimentPhrase` 的
`sentiment`、`raw_phrase`、`evidence_text`，不读取 `confidence`。Provider 事实写入同一表后会
自然进入该链路，无需生成副本或增加来源分支，但必须增加回归测试证明 nullable confidence
不会影响证据加载。

现有指标、overview、词云、下钻继续读取 Observation 事实和 Metric Engine。报告当前不消费
评价词明细，本任务不修改报告。

## 历史数据与重跑

- migration 不扫描历史 `raw_response_json`，也不自动创建情感事实；
- 新采集 Observation 在采集完成时写入结构化 Provider 列；
- 人工强制重跑历史 Run 时，仅当对应 Observation 的结构化列已有数据才按新逻辑处理；
- 对于升级前只在 `raw_response_json` 中保存评价列表的历史 Observation，本设计不在分析阶段
  回退解析原始响应，因此仍为不可用；如未来确需批量恢复，应另立带审计与限流的回填任务。

## 测试设计

### Adapter 单元测试

- 合法 positive、negative、neutral 项完整映射；
- 明确 `[]` 保留为空数组；
- 缺失和非数组映射为 `None`；
- 对象项只保留三个白名单字段；
- 非对象项映射为空对象；
- 轮询和 Callback 使用同一解析结果；
- 完整响应仍保留在 `raw_response`。

### 采集集成测试

- 轮询完成写入 `Observation.provider_keyword_evaluations_json`；
- Callback 写入相同结构；
- final sweep / 晚到结果恢复路径写入相同结构；
- 新字段不影响回答正文、引用、截图、推理和 Provider 排名落库；
- Provider 非法字段不导致有效回答采集失败，只在情感分析阶段标记不可用。

### 情感服务测试

- molizhishu Run 的 `extract_brand_sentiment_phrases` LLM 调用数为 0；
- official Run 的 LLM 调用和置信度过滤不变；
- Provider 字段映射、`confidence=NULL` 和来源字段正确；
- positive、negative、neutral、mixed 标签汇总正确；
- 官方示例式归一关键词不要求精确出现在 context；
- context 不在回答原文时项目无效；
- 部分非法项目不影响合法项目落库；
- 非空但全部非法、字段缺失、空数组无标签分别写预期失败状态；
- 空数组和合法 `provider_sentiment` 成功且不制造短语；
- Provider 列表与 `provider_sentiment` 冲突时以列表汇总为准；
- 目标品牌未提及、范围缺失和非目标品牌写预期 skipped 状态；
- 重跑清除旧目标及竞品 LLM 短语，结果幂等；
- stale execution token 下短语、标签和状态零写入；
- 批量读取查询数有上限，不出现 Observation 级 N+1。

### API 与指标测试

- filters 返回 neutral；
- phrases 和下钻接受 neutral，非法枚举仍拒绝；
- 默认词云包含 neutral；
- Provider 下钻 `confidence=null`，LLM 下钻仍为 decimal 字符串；
- overview 的 neutral、mixed、unavailable 分母和现有 Metric Engine 口径不变；
- trend 仍只有 positive/negative；
- 新旧 sentiment analysis version 不混合；
- 当前活动目标品牌限制不变，竞品 Provider 旧事实不可见。

### GEO 优化与迁移测试

- nullable confidence 的 Provider 评价词能进入目标品牌优化理由证据；
- Alembic `heads` 唯一；
- 新增 DDL migration 的离线区间 `upgrade geo_monitoring_0058:head --sql` 成功；当前
  `0058` 是显式拒绝离线模式的数据迁移，因此不以从基线执行完整 `upgrade head --sql`
  作为本功能验收，也不为本功能修改历史 migration；
- migration 后新列可空、confidence 可空，旧行保持不变；
- 空库全量建表 SQL 与 ORM 一致。

## 发布与运维

1. 备份数据库和报告目录；
2. 先执行 Alembic upgrade；
3. 同步部署 API、worker、scheduler，避免不同情感分析版本并行处理；
4. 观察 `provider_keyword_evaluations_unavailable`、
   `provider_keyword_evaluations_invalid`、Provider/关键词标签冲突及 Provider 情感 LLM 调用日志；
5. 仅新采集和人工重跑使用新事实，不运行自动回填；
6. 应用回滚不自动 downgrade 数据库，按受影响 Run 人工决定是否重跑旧 LLM 逻辑。

无新增密钥和外部地址配置。`MIN_SENTIMENT_PHRASE_CONFIDENCE` 继续只作用于 LLM 路径。

## 文档影响

实施时应新增监测侧 change-note：

```text
docs/change-notes/molizhishu-keyword-evaluations.md
```

并按实际实现更新：

- `docs/geo-monitor/采集任务生命周期说明.md`；
- `docs/geo-monitor/分析任务生命周期说明.md`；
- `docs/geo-monitor/设计文档.md`；
- `docs/geo-monitor/数据流转说明.md`；
- `.env.example` / README 仅在最终实现引入配置变化时更新，本设计不新增配置。

功能分支不直接修改 `docs/API接口文档.md` 和
`docs/原型功能_API映射整合精简版.md`；change-note 需记录 neutral 筛选、可空 confidence、
Provider 评价词来源和 `provider_sentiment` 语义变化，供集成分支同步总文档。

## 验收标准

1. 模力指数情感阶段没有 `template_key=extract_brand_sentiment_phrases` 的 LLM 调用、日志或费用；
2. official 等其他来源的评价词 LLM 行为和测试保持不变；
3. 轮询、Callback、final sweep 产生相同的 Provider 评价词结构化输入；
4. 合法 Provider 项形成目标品牌评价词事实，来源可追溯，`confidence=NULL`；
5. positive、negative、neutral 和 mixed 汇总正确，中性词可进入词云并下钻；
6. 缺失、非法和无标签空列表不会被伪造为 neutral，也不会触发 LLM 回退；
7. Provider 重跑不会残留旧目标或竞品 LLM 短语；
8. overview、趋势、词云、下钻和 GEO 优化证据继续读取同一事实表；
9. 新旧 sentiment analysis version 严格隔离；
10. migration、专项测试、监测域相关回归及文档检查全部通过。

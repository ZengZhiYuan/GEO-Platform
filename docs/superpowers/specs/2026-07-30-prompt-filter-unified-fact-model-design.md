# Prompt 筛选统一事实模型设计

**日期：** 2026-07-30

**状态：** 已确认，待实施

**范围：** 数据大盘、指标趋势、竞品排名、信源、情感和会话查询

**已确认硬约束：** 本次新增事实表必须使用应用从数据库号段取得的严格 12 位十进制 `BIGINT` 主键，且不得创建数据库 `FOREIGN KEY`；这两项不是本设计可裁剪的优化项。

**交付边界：** 本设计定义 Expand、事实写入、统一查询和 Cutover 的完整目标，以及 Contract 的准入门槛。破坏性的 Contract 清理必须在稳定期结束后依据当时代码和数据库重新编写独立实施计划，不属于首次 Cutover 实施计划。

## 1. 背景

当前系统同时存在两条确定性数据查询路径：

- 无 Prompt 筛选时，优先读取 `geo_platform_analysis`、`geo_metric_snapshot`、`geo_source_stat` 等 Run × Platform 聚合结果。
- 有 Prompt 或时间筛选时，从 `geo_answer`、品牌结果、Provider 排名和引用明细重新计算。

这种双轨结构产生以下问题：

- 同一指标在不同接口、不同筛选条件下可能走不同计算实现。
- `geo_metric_snapshot.prompt_id` 虽然存在，但当前写入基本为 `NULL`。
- 平台级聚合无法切片到任意 Prompt 组合，只能回退明细重算。
- Provider 排名与本地品牌排名分别存储，查询阶段需要判断采集来源。
- 信源、品牌、情感和趋势使用不同聚合表，数据完整性和失败语义不一致。

本设计不把旧 Answer、快照或平台聚合数据回填到新事实表。新逻辑启用后，旧聚合数据不再参与业务计算；因此 Cutover 后的 canonical 页面只展示新事实 Run，历史旧 Run 仅能通过保留期内的旧审计或归档手段访问。Cutover 前必须至少生成并验收一个完整的新事实 Run，避免业务页面在切换瞬间无可用数据。

## 2. 目标与约束

### 2.1 目标

- 采集数据使用统一业务事实模型。
- 所有确定性指标只认一套事实来源。
- 所有接口共享一套样本池、指标公式和失败语义。
- 支持时间、平台、单 Prompt、任意多 Prompt 和品牌组合筛选。
- 多 Prompt 先合并回答池，再汇总分子、分母和排名观测；禁止平均单 Prompt 比率。
- 数据大盘、趋势和竞品接口在相同筛选条件下返回一致数值。
- 单项目支持 `30 Prompt × 8 Platform × 每日 1–3 Run`；一年约 87,600–262,800 条回答事实，高频规模下常用大盘与全年日趋势 p95 小于 500ms，Competitor / Sentiment 冷查询 p95 小于 800ms。
- 本次新增事实表继续使用 `BIGINT id` 关联，但主键由应用代码通过数据库号段生成严格 12 位十进制 ID，不使用数据库自增。
- 新事实表不建立数据库 `FOREIGN KEY`；跨环境迁移原样保留号段 ID 和父子关联 ID，不重新编号。
- 不改变现有同步 SQLAlchemy `Session` 和同步 Run/Repository 主调用链；号段服务提供同步取号核心，现有异步采集协程直接调用该同步核心，不为取号引入全链路异步化。
- Expand 和 Stabilize 期间不能破坏部署前已入队消息、在途 QueryTask、ProviderBatch、轮询或回调；旧、新 Run 必须按冻结的 `fact_schema_version` 路由到各自写入模型。

### 2.2 非目标

- 不要求 AI 改进建议、风险摘要、LLM 洞察支持 Prompt 筛选。
- 不迁移旧 Answer、快照或平台分析数据。
- 不预计算任意 Prompt 组合。
- Redis 不作为业务事实或指标正确性的来源。
- 不修改现有旧表的自增主键和既有外键；全量旧表主键改造不属于本次重构范围。
- 首次 Cutover 默认不实现把新 Observation 反向镜像为旧 QueryTask/Answer 的兼容层。应用回滚后无法读取 Cutover 产生的新 Run 是已接受边界；如果发布方要求旧版本读取新 Run，必须另行设计双写映射、对账和退出机制，不能在本计划中以可选代码隐式引入。
- 不在首次 Cutover 计划中创建或执行删除旧表的 Contract 迁移。

## 3. 方案选择

选择规范化回答级事实模型，并把交付拆为四个顺序门禁：

- 每个 `Run × Prompt × Platform` 只保存一条 Observation。
- 品牌、排名、引用和情感保存为 Observation 子事实。
- 查询时通过统一 Metric Engine 聚合。
- Redis 只缓存最终查询结果。
- 阶段 A（ID Foundation）：号段表、同步取号服务、进程生命周期和 readiness 独立验收。
- 阶段 B（Fact Write）：新 Run 写 Observation/Attempt/子事实；旧 Run、在途任务和回调仍按旧链路完成。
- 阶段 C（Query Core）：完成 EligibleRunScope、ObservationScope、Metric Registry/Engine、完整性门禁和 PostgreSQL 性能可行性验收。
- 阶段 D（Cutover）：所有读取器一次性切到新事实，并保留旧物理表进入稳定观察期。

未选择以下方案：

- 回答级指标贡献表：会把每条回答展开为大量 `Answer × Brand × Metric` EAV 行，指标变更需要重建贡献数据。
- Prompt 聚合立方体：会继续保存 Prompt、Platform、Brand、Overall 的多种组合粒度，无法从根本上消除双轨逻辑。
- 单次大爆炸式替换：会同时改变 ID、采集、回调、分析、查询、报告和删表，无法为在途任务、性能失败或应用回滚提供清晰边界。

## 4. 总体架构

```mermaid
flowchart LR
    Run["MonitorRun"] --> Observation["Observation<br/>Run × Prompt × Platform"]
    Observation --> Attempt["CollectionAttempt<br/>调用与重试审计"]
    Observation --> BrandFact["ObservationBrand<br/>回答 × Run 品牌成员"]
    Observation --> Citation["ObservationCitation<br/>回答 × 引用"]
    BrandFact --> Phrase["BrandSentimentPhrase<br/>回答品牌 × 评价词"]
    BrandIdentity["BrandIdentity<br/>项目品牌身份"] --> RunBrand["RunBrandScope<br/>Run 品牌范围快照"]
    RunBrand --> BrandFact
    Observation --> AnalysisState["ObservationAnalysisState<br/>分析器状态"]
    Observation --> MetricEngine["Metric Engine"]
    BrandFact --> MetricEngine
    Citation --> MetricEngine
    Phrase --> MetricEngine
    MetricEngine --> Overview["Dashboard Overview"]
    MetricEngine --> Trends["Trends"]
    MetricEngine --> Competitor["Competitor"]
    MetricEngine --> Source["Source"]
    MetricEngine --> Sentiment["Sentiment"]
    Observation --> Conversations["Conversations"]
```

确定性数据查询不得读取平台聚合数值或指标快照作为替代路径。

## 5. 数据模型

### 5.1 保留的维度和运行表

保留并继续使用：

- `geo_monitor_project`
- `geo_prompt_set`
- `geo_prompt`
- `geo_ai_platform`
- `geo_monitor_run`
- `geo_brand`
- `geo_brand_alias`
- `geo_provider_batch`

`geo_monitor_run` 新增：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_scope_version` | string | 本次 Run 配置品牌范围版本 |
| `fact_schema_version` | integer | Observation 事实结构版本 |
| `normalization_version` | integer | 回答、品牌和来源归一化版本 |
| `metric_version` | integer | 本次 Run 默认指标定义版本 |
| `fact_integrity_status` | string | `pending/running/passed/failed`，无外键事实查询发布门禁状态；不替代采集或分析状态 |
| `fact_integrity_checked_at` | datetime | 最近一次事实完整性校验时间 |
| `fact_integrity_report_json` | json | 问题码、计数和有界 ID 样本，不保存敏感事实正文 |

现有生命周期语义保持不变：全部采集任务终态时，先由现有 Run 聚合逻辑设置 `status`、`collection_status`、`completed_at` 和 `finished_at`；只有采集 Run 已终态，分析才允许启动。分析进入 `completed/partial_success` 后运行事实完整性校验，`fact_integrity_status=passed` 才使 Run 对 canonical 查询可见。完整性失败只写 `fact_integrity_status=failed` 和诊断报告，不把已完成的 `analysis_status` 篡改成分析失败，也不回写 `completed_at`。

历史趋势以一个明确锚点 Run 的 `prompt_set_version`、`brand_scope_version`、`collection_source`、`normalization_version` 和 `metric_version` 形成兼容 cohort；情感趋势还限定相同的 sentiment `analysis_version`。Provider 全品牌榜允许实际观测品牌池随 Run 变化，但必须返回 `cohort_size` 和 `ranking_scope`。

### 5.2 `geo_observation`

替代 `geo_query_task + geo_answer` 的业务事实职责。

粒度：

```text
一条记录 = 一个 Run × 一个 Prompt × 一个平台
```

唯一约束：

```text
UNIQUE(run_id, prompt_id, platform_code)
```

建议字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | bigint | 项目维度键，用于查询和完整性校验 |
| `run_id` | bigint | 运行 ID |
| `prompt_id` | bigint | Prompt ID |
| `platform_code` | varchar(32) | AI 平台 |
| `status` | varchar(20) | `pending/running/success/failed/cancelled` |
| `is_valid` | boolean | 是否为有效回答 |
| `invalid_reason` | varchar/text | 无效原因 |
| `contains_brand` | boolean | Run 创建时冻结的目标品牌导向标记，不允许为空 |
| `contains_brand_match_json` | json | 人工标记、命中的目标品牌名称/别名和匹配版本等审计信息 |
| `raw_text` | text | 原始回答文本 |
| `normalized_text` | text | 归一化回答文本 |
| `model_name` | varchar | 模型名称 |
| `prompt_tokens` | integer | Prompt token 数 |
| `completion_tokens` | integer | Completion token 数 |
| `total_tokens` | integer | 总 token 数 |
| `latency_ms` | integer | 采集耗时 |
| `collected_at` | datetime | 回答采集时间 |
| `page_screenshot_url` | text | 对话截图 |
| `provider_sentiment` | varchar | Provider 整体情感原值 |
| `reasoning_summary` | text | Provider 推理摘要 |
| `reasoning_content` | text | Provider 推理正文 |
| `search_keywords` | json | 回答使用的搜索关键词 |
| `raw_response_json` | json | 不可变 Provider 原始响应 |
| `normalization_version` | integer | 本行规范化版本 |

Run 创建时预创建全部 `Prompt × Platform` Observation，用于形成完整预期样本集合。采集失败也必须保留 Observation，不得只保存成功回答。

#### 5.2.1 `contains_brand` 冻结规则

品牌类确定性指标必须排除 Prompt 中包含目标品牌名称或目标品牌有效别名的品牌导向问答。Run 创建时，先冻结目标品牌身份、展示名、当时启用的别名集合和 `normalization_version`，再为每个 Prompt 计算：

```text
Observation.contains_brand =
    Prompt.contains_brand
    OR matches_target_brand(
        Prompt.prompt_text,
        frozen_target_brand_name_and_aliases,
        normalization_version,
    )
```

规则如下：

- `frozen_target_brand_name_and_aliases` 只包含本次 Run 的目标品牌名称及当时启用的目标品牌别名；竞品名称本身不触发该自动标记。
- Prompt 已由人工或上游流程标记 `contains_brand=true` 时直接保留；自动匹配只能把 `false` 提升为 `true`，不能覆盖人工标记。
- Prompt 文本和品牌词必须使用同一个版本化品牌归一化器，并采用适合对应语言的词或字符边界规则；禁止只用区分大小写的原文匹配，也禁止无边界子串匹配造成短别名误判。
- `contains_brand_match_json` 至少记录 `manual_flag`、命中的原始词、命中的归一化词、匹配类型 `canonical_name/alias` 和 `normalization_version`；未命中时允许为空。
- 目标品牌或别名后续变化不得修改历史 Observation。新的别名集合必须产生新的 `brand_scope_version`；匹配规则变化必须产生新的 `normalization_version`。
- 查询阶段只读取冻结的 `Observation.contains_brand`，不得使用当前品牌名称或别名重新扫描 Prompt，否则历史趋势会随配置变化而漂移。

例如一个 Run 有 30 条成功且有效的 Observation，其中 10 条对应的 Prompt 命中目标品牌名称或别名，则 `N_all=30`、`N_brand=20`。目标品牌和竞品的提及率、TopN、排名覆盖率、`rank_score`、SOV、提及次数和综合排名都只从这 20 条 `organic_brand` Observation 计算；引用率、信源和会话仍按各自的 `all_valid` 样本池处理。

### 5.3 `geo_collection_attempt`

替代 `geo_query_task` 中请求、重试和 Provider 状态字段。

粒度：

```text
一条记录 = 一次 Observation 采集尝试
```

唯一约束：

```text
UNIQUE(observation_id, attempt_no)
```

Provider 幂等约束：

```text
UNIQUE(provider_mode, provider_task_id, provider_subtask_id)
WHERE provider_task_id IS NOT NULL
  AND provider_subtask_id IS NOT NULL
```

SQLite 和 PostgreSQL 均使用条件唯一索引表达该约束。若某 Provider 的 `subtask_id` 在一个 `task_id` 下可空，则必须在 adapter 层生成稳定 `provider_request_id`，并对 `(provider_mode, provider_request_id)` 建等价条件唯一索引；禁止通过“按 ID 倒序取第一条”掩盖重复映射。

建议字段：

- `observation_id`
- `attempt_no`
- `provider_batch_id`
- `provider_request_id`
- `provider_task_id`
- `provider_subtask_id`
- `provider_platform_code`
- `provider_mode`
- `request_json`
- `response_http_status`
- `provider_status`
- `provider_result_json`
- `error_code`
- `error_message`
- `started_at`
- `finished_at`

该表只用于采集执行、重试和审计，不参与业务指标计算。

### 5.4 `geo_brand_identity`

统一配置品牌和 Provider-only 品牌的跨 Run 身份。

建议字段：

| 字段 | 说明 |
| --- | --- |
| `project_id` | 所属项目 |
| `configured_brand_id` | 对应 `geo_brand.id`，Provider-only 品牌可空 |
| `canonical_key` | 归一化稳定品牌键 |
| `display_name` | 当前展示名 |
| `identity_type` | `configured/provider_only` |
| `normalization_version` | 身份归一化版本 |

唯一约束：

```text
UNIQUE(project_id, normalization_version, canonical_key)
```

另建 `geo_brand_identity_alias`，保存 `project_id`、`brand_identity_id`、`raw_name`、`normalized_alias_key`、`alias_source` 和 `normalization_version`。使用 `UNIQUE(project_id, normalization_version, normalized_alias_key)` 保证同一版本的别名只能映射到一个 Identity，并使用 `UNIQUE(brand_identity_id, raw_name, alias_source)` 保证幂等写入。Provider-only 品牌以后映射到配置品牌时，更新身份映射，不复制 ObservationBrand 事实。不同 `normalization_version` 的 canonical key 不强行共用唯一键；范围解析器禁止跨版本混算，确需跨版本身份继承时通过显式 reconciliation 记录处理，不能静默改写历史 Identity 或 RunBrandScope。

### 5.5 `geo_run_brand_scope`

冻结每次 Run 的品牌角色和排名候选范围，避免品牌配置变化导致历史趋势漂移。

粒度：

```text
一条记录 = 一个 Run 中的一个品牌身份
```

建议字段：

| 字段 | 说明 |
| --- | --- |
| `run_id` | 运行 ID |
| `brand_identity_id` | 稳定品牌身份 |
| `configured_brand_id_snapshot` | Run 当时的配置品牌 ID，可空 |
| `brand_key_snapshot` | Run 当时的品牌键 |
| `display_name_snapshot` | Run 当时的展示名 |
| `brand_role` | `target/competitor/provider_only` |
| `is_configured` | Run 当时是否为配置品牌 |
| `is_active` | Run 当时是否参与业务品牌范围 |

唯一约束：

```text
UNIQUE(run_id, brand_identity_id)
```

目标品牌和 active 竞品在 Run 创建时写入；`candidate` 不进入业务品牌指标范围。Provider-only 品牌在规范化 Provider 排名事实时幂等补充。

### 5.6 `geo_observation_brand`

合并 `geo_answer_brand_result` 和 `geo_answer_provider_brand_ranking` 的规范化业务事实。

粒度：

```text
一条记录 = 一个 Observation × 一个 RunBrandScope 成员
```

唯一约束：

```text
UNIQUE(observation_id, run_brand_scope_id)
```

建议字段：

| 字段 | 说明 |
| --- | --- |
| `observation_id` | 回答事实 |
| `run_brand_scope_id` | Run 冻结品牌成员 |
| `is_mentioned` | 是否提及 |
| `mention_count` | 提及次数 |
| `first_position` | 本地文本首次位置 |
| `rank_no` | 统一业务排名 |
| `rank_source` | `local/provider` |
| `rank_source_detail` | `first_position/all_rankings/mention_position/competitor_rankings` |
| `in_provider_global_ranking` | 是否进入 Provider 全品牌池 |
| `sentiment_label` | `positive/neutral/negative/mixed`；仅情感不可用时为空 |
| `source_rank_json` | Provider 原始排名分量、冲突和审计信息 |
| `analysis_version` | 品牌和排名分析版本 |

规则：

- 本地采集按现有 `first_position` 相对排序规则，在写事实时生成 `rank_no`。
- 模力指数按现有 Provider `effective_rank` 规则，在写事实时生成 `rank_no`。
- 同一 Observation 下映射到同一 BrandIdentity 的多个 Provider 名称先去重，再取最优有效排名。
- 指标层只读取 `rank_no`，不得再次判断 `collection_source`。
- 配置目标品牌和竞品即使未提及也写一行；Provider-only 品牌仅在存在观测时写入。

### 5.7 `geo_observation_citation`

替代 `geo_answer_citation`。

粒度：

```text
一条记录 = 一个 Observation × 一个引用序号
```

唯一约束：

```text
UNIQUE(observation_id, citation_no)
```

字段沿用现有引用明细，并增加：

- `normalized_url`
- `normalized_domain`
- `source_type`
- `classifier_version`

`source_type` 在事实写入时冻结。后续分类规则变化通过显式重分析重建引用事实，不允许查询时使用当前分类规则动态改变历史趋势。

### 5.8 `geo_observation_sentiment_phrase` → `geo_brand_sentiment_phrase`

保留评价词明细，但改为引用 `observation_brand_id`，不再重复保存 project、run、prompt、platform 和 brand 维度。

Expand 和 Cutover 阶段使用物理表名 `geo_observation_sentiment_phrase`，避免与仍由旧逻辑使用的 `geo_brand_sentiment_phrase` 冲突。Contract 阶段删除旧表后，再通过独立迁移把新表重命名为最终名称 `geo_brand_sentiment_phrase`，并在同一发布中同步 ORM 表名。重命名前后都只允许一个新模型写入目标，不能让两个物理表同时成为情感事实来源。

唯一约束：

```text
UNIQUE(observation_brand_id, sentiment, normalized_phrase)
```

建议字段：

- `observation_brand_id`
- `sentiment`
- `raw_phrase`
- `normalized_phrase`
- `evidence_text`
- `confidence`
- `extraction_model_provider`
- `extraction_model_name`
- `extraction_version`

情感事实先按品牌拆分，再从指向该 `ObservationBrand` 的有效评价词确定汇总标签。回答中“目标品牌很好、竞品很差”应分别得到目标品牌 `positive`、竞品 `negative`，不能因为同一回答含有正负词就把两个品牌都标成 `mixed`。

对同一个已提及的 `ObservationBrand`，汇总规则固定为：

| 有效品牌级证据 | `ObservationBrand.sentiment_label` |
| --- | --- |
| 只有正面证据 | `positive` |
| 只有负面证据 | `negative` |
| 同时存在正面和负面证据 | `mixed` |
| 没有正负证据，仅为客观或无倾向描述 | `neutral` |
| analyzer 失败、跳过或无法可靠判断 | `NULL`，并由 AnalysisState 表示不可用原因 |

正面加中性仍归为 `positive`，负面加中性仍归为 `negative`；只有同一品牌同时存在达到置信度和品牌指向要求的正面、负面证据才归为 `mixed`。禁止通过正负证据相减或选择“占优情感”把 `mixed` 强行归入正面或负面。评价词和证据片段继续完整保留，汇总标签由版本化的确定性归并规则生成。

### 5.9 `geo_observation_analysis_state`

统一记录每类事实分析的状态，避免“事实缺失”被解释为“指标为零”。品牌识别和引用归一化是 Observation 级处理；情感提取是 ObservationBrand 级处理，因为同一回答中不同品牌可能分别成功或失败。

粒度：

```text
品牌/引用：一个 Observation × 一个 analyzer
情感：一个 ObservationBrand × sentiment analyzer
```

唯一约束和类型约束：

```text
UNIQUE INDEX(observation_id, analyzer_code)
WHERE observation_brand_id IS NULL

UNIQUE INDEX(observation_id, analyzer_code, observation_brand_id)
WHERE observation_brand_id IS NOT NULL

CHECK(
    (analyzer_code IN ('brand', 'citation') AND observation_brand_id IS NULL)
    OR
    (analyzer_code = 'sentiment' AND observation_brand_id IS NOT NULL)
)
```

使用两个条件唯一索引而不是 `coalesce(observation_brand_id, -1)` 表达式索引，确保 PostgreSQL 与 SQLite 测试 schema 的语义一致，并使 Observation 级和 ObservationBrand 级 analyzer 的目标类型可直接审计。

字段：

- `observation_id`
- `observation_brand_id`：仅品牌级 analyzer 使用，其他 analyzer 为空
- `analyzer_code`: `brand/citation/sentiment`
- `status`: `pending/running/success/failed/skipped`
- `analysis_version`
- `error_code`
- `error_message`
- `started_at`
- `finished_at`

### 5.9.1 `geo_platform_insight`

从现有 `geo_platform_analysis` 中分离只由 LLM/Agent 产生的非确定性洞察，不保存提及率、TopN、SOV、排名或其它确定性数值。

粒度与唯一约束：

```text
一条记录 = 一个 Run × 一个平台 × 一个 insight_code × 一个 analysis_version
UNIQUE(run_id, platform_code, insight_code, analysis_version)
```

字段至少包括 `run_id`、`platform_code`、`insight_code`、`analysis_version`、`status`、`content_json`、`model_provider`、`model_name`、`error_code` 和 `error_message`。确定性接口不得以 PlatformInsight 作为缺失 Metric Engine 结果的 fallback；报告中的洞察可以读取它，但报告数值仍必须来自统一指标服务。

### 5.10 主键、关联与 12 位号段 ID

本次新增的 `geo_observation`、`geo_collection_attempt`、`geo_brand_identity`、`geo_brand_identity_alias`、`geo_run_brand_scope`、`geo_observation_brand`、`geo_observation_citation`、`geo_observation_sentiment_phrase`、`geo_observation_analysis_state` 和 `geo_platform_insight` 统一使用应用获取号段后生成的 12 位十进制 ID：

```text
id = namespace * 10_000_000_000 + local_sequence
10 <= namespace <= 99
0 <= local_sequence <= 9_999_999_999
100_000_000_000 <= id <= 999_999_999_999
```

其中前两位是部署环境命名空间，后十位是该环境内由数据库号段分配器管理的序号。每个环境拥有 100 亿个 ID，总计可登记 90 个命名空间；命名空间只用于保证可互迁环境的 ID 范围不重叠，不得被业务代码解释为租户、项目、表类型或创建时间。命名空间用尽时必须升级 ID 方案版本，禁止复用已有命名空间。

规则如下：

- 新事实表的 `id` 物理类型保持 `BIGINT PRIMARY KEY`，设置 `autoincrement=false`，不创建 identity、sequence 或 `nextval` 默认值，并增加 `CHECK(id BETWEEN 100000000000 AND 999999999999)`。
- 现有 `BaseModel` 和旧表继续使用数据库自增 ID。本次实现新增独立的号段 ID 抽象模型或 mixin，禁止为了新表修改全部旧模型的主键策略。
- 父子表继续保存 `run_id`、`prompt_id`、`observation_id`、`run_brand_scope_id`、`observation_brand_id` 等 ID 列并通过等值连接；本次新增表不创建任何数据库 `FOREIGN KEY`。指向新事实的逻辑关联 ID 同样必须满足 12 位范围；指向旧表的 `run_id`、`prompt_id`、`project_id` 等继续遵循旧表 ID 范围。
- 取消外键不取消 `PRIMARY KEY`、`UNIQUE`、`NOT NULL`、`CHECK` 和普通索引。所有父子关联 ID 必须显式建索引，所有幂等业务粒度继续由唯一约束保护。
- 新事实 ID 必须在应用构造对象时显式取得，使父对象尚未 flush 时即可把同一个 ID 写入子对象；禁止依赖数据库插入后返回 ID，也禁止在各 Repository 中直接更新号段表或自行拼接 ID。
- 号段生成器的公共核心接口固定为同步 `next_id() -> int` 和 `next_ids(count: int) -> list[int]`。Run 创建、Repository、Scheduler 直接调用；现有异步采集协程也调用同一同步核心，因为项目数据库访问仍使用同步 SQLAlchemy `Session`。不得同时维护同步、异步两套游标或在业务函数签名中传播无必要的 `await`。
- ID 只保证唯一，不保证无间断，也不保证多个进程之间按生成时间严格递增。排序必须使用业务时间字段，并以 `id` 作为稳定次级排序键。
- 号段命名空间、位数、环境范围和分配步长一经上线不得直接修改。ID 生成失败必须中止当前事实写入，不得回退到数据库自增、随机整数、时间戳拼接或其它生成器。

#### 5.10.1 号段表、领取流程和环境隔离

新增无外键、无自增的运行时基础设施表 `geo_id_segment`：

| 字段 | 说明 |
| --- | --- |
| `biz_tag` | 业务号段标识；本设计固定使用 `geo_fact_v1` |
| `namespace` | `SMALLINT`，部署环境命名空间，范围 `10..99` |
| `range_start` | 当前命名空间起始值，等于 `namespace × 10,000,000,000` |
| `range_end` | 当前命名空间结束值，等于 `range_start + 9,999,999,999` |
| `next_value` | 下一段尚未分配的起始 ID |
| `segment_size` | 每次领取数量，固定为 `10,000` |
| `version` | 每次领取递增的分配版本，用于审计累计领取次数 |
| `updated_at` | 最近一次成功领取时间 |

`PRIMARY KEY(biz_tag, namespace)`；表内增加命名空间、范围公式、`next_value BETWEEN range_start AND range_end + 1`、`segment_size = 10000` 和 `version >= 0` 检查约束。所有新事实表共用 `geo_fact_v1`，因此不同事实表之间也不会产生相同 ID。

每个 API、Dramatiq Worker 或 Scheduler 进程在需要 ID 时，通过独立的同步 `Session` 和短事务原子领取一段：

```sql
UPDATE geo_id_segment
SET next_value = next_value + segment_size,
    version = version + 1,
    updated_at = CURRENT_TIMESTAMP
WHERE biz_tag = 'geo_fact_v1'
  AND namespace = :namespace
  AND next_value + segment_size - 1 <= range_end
RETURNING next_value - segment_size AS segment_start,
          next_value - 1 AS segment_end;
```

领取事务必须独立于业务事实事务并先提交；领取成功后进程使用线程安全的本地锁从 `[segment_start, segment_end]` 逐个发号。异步协程、Dramatiq 线程或普通同步调用共享该进程游标时必须经过同一锁。进程退出、崩溃或业务事务回滚时未使用的 ID 永久作废，不回收、不补号。一个进程用完当前号段后再领取下一段；数据库仅在每 10,000 个 ID 时参与一次协调，不按事实逐行取号。

部署配置 `ID_SEGMENT_NAMESPACE` 必须在生产、测试和所有可能互迁数据的环境显式设置为全局唯一的 `10..99` 值，并由运维登记。进程启动时创建或校验本命名空间的 `geo_fact_v1` 记录；数据库克隆到另一环境后，目标环境使用自己的命名空间新建记录，不得继续使用源环境命名空间。运行时只读取当前配置命名空间，克隆遗留的其它命名空间记录不得参与发号。

进程仍有本地余量时可以继续发号；本地号段耗尽且无法领取、配置与表中范围不一致或号段耗尽时，ID 生成进入 `not_ready` 并停止新事实写入。数据库整体不可用仍由既有数据库 readiness 判定。禁止循环回到范围起点、缩小步长偷取尾号或借用其它环境命名空间。

#### 5.10.2 API 与迁移契约

Python、PostgreSQL、SQLite、任务消息和 API JSON 中的新事实 ID 都使用整数。最大 12 位 ID 小于 JavaScript `Number.MAX_SAFE_INTEGER`，因此兼容字段 `answer_id` 继续维持现有整数契约；URL 路径中的新事实 ID 必须校验为 `100000000000..999999999999`。Prompt、Brand、Project、Run 等旧表 ID 的既有契约不因本设计整体改型。

跨环境迁移新事实时必须原样复制主键和关联 ID，并在 staging 阶段检查目标库主键冲突、命名空间冲突、孤儿 ID、跨 Run/跨项目关联和唯一键冲突。只有全部可互迁环境的 `ID_SEGMENT_NAMESPACE` 已登记且互不重复时，才允许声明“无需 ID 映射”。`geo_id_segment` 是运行时分配状态，不随逻辑业务事实迁移；完整数据库克隆可以保留历史记录，但目标环境必须以自己的命名空间领取新 ID。

#### 5.10.3 无外键完整性门禁

`geo_monitor_run` 额外保存：

- `fact_integrity_status`: `pending/running/passed/failed`
- `fact_integrity_checked_at`
- `fact_integrity_report_json`

新 Run 的 `fact_integrity_status` 初始为 `pending`。采集终态和 `completed_at` 已由现有 Run 聚合先行写入；分析进入允许终态后、发布到 `EligibleRunScope` 前，必须在短事务中校验父 ID 存在、Project/Run 一致、ObservationBrand 两端属于同一 Run、AnalysisState 的品牌事实属于同一 Observation、预期 Observation 数量、配置品牌事实覆盖率以及孤儿子事实数量。配置品牌事实覆盖率按 analyzer 状态校验：品牌识别成功时目标品牌和 active 竞品事实必须齐全，缺失即完整性失败；品牌识别进入 `failed/skipped` 终态时必须保留 AnalysisState，允许对应品牌事实缺失，并由品牌导向情感归为 `unavailable`。校验通过才原子写 `passed` 并触发缓存失效；失败只写 `failed` 和不含敏感信息的报告，保留原 `status`、`collection_status`、`analysis_status` 和 `completed_at` 作为真实阶段结果。失败 Run 不进入 canonical 指标，也不得由查询层自动修补。周期巡检使用同一校验器复查已发布 Run 并告警。

## 6. 旧表处置

| 现有表 | 新处置 |
| --- | --- |
| `geo_query_task` | 由 `geo_observation + geo_collection_attempt` 替代 |
| `geo_answer` | 由 `geo_observation` 替代 |
| `geo_answer_reasoning` | 合并到 `geo_observation.reasoning_summary/reasoning_content` |
| `geo_answer_brand_result` | 合并到 `geo_observation_brand` |
| `geo_answer_provider_brand_ranking` | 合并到 `geo_observation_brand.source_rank_json/rank_no` |
| `geo_answer_citation` | 替换为 `geo_observation_citation` |
| `geo_brand_sentiment_extraction` | 状态合并到 `geo_observation_analysis_state` |
| `geo_brand_sentiment_phrase` | Cutover 阶段保留旧表，新事实写 `geo_observation_sentiment_phrase`；Contract 阶段删除旧表并把新表重命名为最终名称 |
| `geo_metric_snapshot` | Cutover 后停止读写，Contract 阶段删除 |
| `geo_source_stat` | Cutover 后停止读写，Contract 阶段删除 |
| `geo_prompt_competitiveness` | Cutover 后停止读写，Contract 阶段删除 |
| `geo_platform_analysis` | Cutover 后由纯 `geo_platform_insight` 替代，Contract 阶段删除旧表 |

`geo_agent_execution` 可以继续保存 Agent 执行审计。报告中的确定性数值也必须改为调用统一 Metric Engine。

本节中的“替代”和“删除”描述最终数据归属，不表示首次生产切换时立即物理删表。Expand 和 Cutover/Stabilize 阶段保留全部旧表；Cutover 后旧表不得再作为业务事实来源，物理删除统一延后到满足第 18 节门槛的 Contract 清理版本。

## 7. 统一查询范围

所有确定性接口构造同一个 `FilterScope`：

```text
project_id
run_id / start_at / end_at
prompt_ids
platform_codes
brand_ids
```

所有历史确定性查询必须先构造统一的 `EligibleRunScope`。范围解析分两步：先从生命周期和完整性条件得到 candidate eligible Run，再按锚点版本选择可比较 cohort。一个 Run 只有同时满足以下条件才可成为 candidate：

```text
MonitorRun.is_deleted == false
AND MonitorRun.status IN (completed, partial_success)
AND MonitorRun.analysis_status IN (completed, partial_success)
AND MonitorRun.fact_integrity_status == passed
AND MonitorRun.completed_at IS NOT NULL
```

规则如下：

- `pending/collecting/analyzing/reporting` Run 整体不可见，即使其中已有部分 Observation 成功，也不得提前进入任何确定性指标、趋势、竞品、信源或报告计算。
- `completed` 和 `partial_success` 都是可查询终态。`partial_success` 中成功且有效的 Observation 正常参与指标，失败 Observation 只影响 `expected_count`、完整率和 analyzer 覆盖率。
- `failed/cancelled` Run 不进入 canonical 指标范围，只能由运行质量、错误诊断和审计接口查询。
- `analysis_status=partial_success` 表示分析流水线已经结束但存在可观测失败，可以进入范围；依赖失败 analyzer 的指标仍按第 12 节返回 `incomplete` 或 `null`。
- `completed_at` 表示采集聚合完成时间，继续在采集进入终态时写入；它不是事实发布时刻。Run 从不可见状态进入 `EligibleRunScope` 的原子边界是分析已终态后把 `fact_integrity_status` 提交为 `passed`。在此之前，任何已完成 Observation 都不能局部泄漏到聚合结果。

cohort 锚定规则固定为：

1. 显式 `run_id`：该 Run 同时是唯一查询 Run 和版本锚点；未就绪返回 `RUN_NOT_READY`。
2. 未指定时间范围的“最新值”：选择最新 candidate eligible 且 `fact_schema_version` 为当前版本的 Run。
3. 时间范围查询：选择范围内最新 candidate eligible Run 作为锚点；若接口提供显式 `anchor_run_id`，则使用该 Run。
4. 只纳入与锚点 `prompt_set_version`、`brand_scope_version`、`collection_source`、`normalization_version` 和 `metric_version` 全部一致的 candidate；情感指标再按 sentiment `analysis_version` 限定。
5. 范围内不兼容 Run 不报错、不静默混算，也不拆成一个响应中的多套数值；它们被排除并计入 `excluded_incompatible_run_count`，实际版本和 Run 列表写入 `data_scope`。

因此，同一自然日的多个兼容 Run 全部进入当日样本池；不兼容 Run 不会导致整个年度趋势不可用。若产品需要跨版本连续展示，只能按 cohort 分段展示，不能跨版本计算一个 canonical 点。

统一处理：

1. 校验项目。
2. 根据显式 Run、最新值或时间范围确定版本锚点。
3. 从 candidate eligible Run 中选择与锚点兼容的 cohort，并记录排除计数。
4. 校验 Prompt、Platform 和 Brand 归属。
5. 对列表去重并排序，用于 SQL 和缓存键。
6. 构造 `ObservationScope`。

`ObservationScope` 是后续 KPI、趋势、竞品、信源、情感和会话的唯一回答范围来源。

多 Prompt 语义：

```text
Observation.prompt_id IN (:prompt_ids)
```

选中 Prompt 的回答先合并，再计算全部指标。禁止先计算各 Prompt 指标再求平均。

## 8. 样本池

Metric Registry 在代码中声明样本池，不把公式配置存入数据库。

### 8.1 `all_valid`

```text
Observation.run_id IN EligibleRunScope
AND Observation.status == success
AND Observation.is_valid == true
```

用于：

- 有效回答数
- 引用率
- 信源统计
- 会话列表

### 8.2 `organic_brand`

```text
all_valid
AND Observation.contains_brand == false
```

用于：

- 品牌提及率
- Top1/Top3/Top10
- 平均排名
- 排名竞争力
- 综合排名
- SOV
- 品牌提及次数

### 8.3 `brand_directed_valid`

```text
all_valid
AND Observation.contains_brand == true
```

用于目标品牌的品牌导向情感结果分布。它与 `organic_brand` 互斥，分母包含该范围内全部采集成功且回答有效的品牌导向问答，不因目标品牌未被提及、品牌识别失败、情感 analyzer 失败、跳过或结果为空而缩小。

`contains_brand` 是 Run 创建时冻结的“Prompt 是否包含目标品牌名称或有效别名”标记，因此该样本池的 canonical 情感指标只解释目标品牌在品牌导向问答中的结果。竞品在该样本池中的情感只能描述“竞品在目标品牌导向问答中的情感出现”，不得与目标品牌直接做公平的品牌情感排名；自然提及情感或对称的逐品牌 Prompt 集如需统计，必须注册独立指标，不能与本样本池混算。

每条 `brand_directed_valid` Observation 针对目标品牌必须按以下优先级落入且只落入一个结果类别：

1. 目标品牌识别 analyzer 进入 `failed/skipped` 终态，或者目标品牌已提及但情感 analyzer 未成功或标签为空：`unavailable`。
2. 品牌识别成功且目标品牌 `is_mentioned=false`：`not_mentioned`。
3. 目标品牌已提及且情感 analyzer 成功：按 `sentiment_label` 落入 `positive/neutral/negative/mixed`。

六类 `positive/neutral/negative/mixed/not_mentioned/unavailable` 互斥且完备。分析失败不得改写为 `neutral`，但必须保留在 `brand_directed_valid` 分母并进入 `unavailable`。

品牌识别 AnalysisState 为 `success` 但目标品牌事实缺失属于事实完整性错误，必须阻止整个 Run 进入 `EligibleRunScope`，不能由查询层将其吞并为 `unavailable`。

## 9. Metric Registry

每个指标在代码中只注册一次：

| 属性 | 说明 |
| --- | --- |
| `metric_code` | 指标编码 |
| `metric_version` | 公式版本 |
| `sample_scope` | `all_valid/organic_brand/brand_directed_valid` |
| `required_analyzers` | 依赖的事实分析器 |
| `requires_brand` | 是否需要品牌维度 |
| `aggregate_kind` | `rate/count/average/rank/distribution` |
| `executor_code` | 受控的聚合执行器编码，不接受任意 SQL 字符串 |
| `result_contract` | 返回值、分子、分母和质量元数据契约 |
| `parameters` | 仅允许注册表校验过的静态参数，例如 TopN 的 `n` |

Overview、Trends 和 Competitor 不允许维护自己的指标公式，只能调用 Metric Engine 并改变分组维度。公式由受测试的执行器实现；Registry 负责选择执行器和样本池，不把可执行 SQL 或 Python 表达式存为配置字符串。

## 10. 指标公式

设：

- `N_all`：`all_valid` Observation 数。
- `N_brand`：`organic_brand` Observation 数。
- `N_directed`：`brand_directed_valid` Observation 数。
- `M(b)`：`organic_brand` 中提及品牌 `b` 的去重 Observation 数，也是 canonical 提及对话数；同一 Observation 同一品牌最多贡献 1。
- `Tn(b)`：`organic_brand` 中品牌 `b.rank_no <= n` 的去重 Observation 数。
- `R(b)`：品牌 `b` 的有效排名集合。
- `M(cohort)`：候选品牌集合中各品牌 `M(b)` 之和。同一 Observation 可以分别为多个品牌各贡献 1。
- `C_text(b)`：品牌 `b` 的原文出现次数 `mention_count` 总和，仅用于“文本出现次数”诊断，不参与 canonical SOV。
- `N_expected`：选定 Run、Prompt 和 Platform 矩阵内的全部 Observation 数，不受采集结果影响。
- `N_collected`：上述矩阵中 `status=success` 的 Observation 数，包含回答后来被判无效的成功采集。
- `N_valid`：上述矩阵中 `status=success AND is_valid=true` 的 Observation 数，等于 `N_all`。

公式：

```text
mention_rate(b) = M(b) / N_brand
top1_rate(b) = T1(b) / N_brand
top3_rate(b) = T3(b) / N_brand
top10_rate(b) = T10(b) / N_brand
average_rank(b) = sum(R(b)) / count(R(b))
rank_coverage_rate(b) = count(R(b)) / N_brand
rank_score(b) = sum(decay_factor ^ (rank_no - 1)) / N_brand
share_of_voice(b) = M(b) / M(cohort)
brand_mention_total_count(b) = M(b)
brand_text_occurrence_count(b) = C_text(b)
citation_rate = count(distinct Observation with valid citation) / N_all
sentiment_positive_only_rate =
    count(target brand outcome == positive) / N_directed
sentiment_neutral_rate =
    count(target brand outcome == neutral) / N_directed
sentiment_negative_only_rate =
    count(target brand outcome == negative) / N_directed
sentiment_mixed_rate =
    count(target brand outcome == mixed) / N_directed
brand_not_mentioned_rate =
    count(target brand outcome == not_mentioned) / N_directed
sentiment_unavailable_rate =
    count(target brand outcome == unavailable) / N_directed
sentiment_positive_presence_rate =
    count(target brand outcome IN (positive, mixed)) / N_directed
sentiment_negative_presence_rate =
    count(target brand outcome IN (negative, mixed)) / N_directed
collection_completeness_rate = N_collected / N_expected
answer_validity_rate = N_valid / N_collected
usable_answer_rate = N_valid / N_expected
```

前六个品牌导向结果率合计为 1；两个 presence rate 是允许重叠的辅助出现率，`mixed` 同时进入正面和负面分子，二者不能相加解释为构成比例。任何分母为零时对应比率返回 `null`。采集失败降低 `collection_completeness_rate`；成功但无效回答不降低采集完整率，但降低 `answer_validity_rate` 和 `usable_answer_rate`。比率和平均值使用 Decimal 计算，不使用浮点数。

`sentiment_coverage_rate` 用于描述 analyzer 质量，不替代上述固定分母：

```text
sentiment_coverage_rate =
    count(target brand mentioned AND sentiment analyzer success AND label not null)
    / count(target brand mentioned with successful brand recognition)
```

覆盖率分母为零时返回 `null`。接口同时返回目标品牌已提及数、情感成功数、情感失败/跳过数和情感不可用结果数。

综合排名：

1. 在同一个 `ObservationScope` 内计算每个候选品牌的 `rank_score`、覆盖率、排名观测数和平均排名。
2. 复用当前 `analysis/comprehensive_rankings.py` 的统一排序键：`rank_score` 降序、`rank_coverage_rate` 降序、`rank_observation_count` 降序、`average_rank` 升序且空值最后；`identity_key` 只用于相同指标键下的稳定展示顺序，不参与是否并列的判断。
3. 使用 competition ranking，允许 `1, 2, 2, 4`。
4. 模力指数可使用 Provider 全品牌池；官方采集使用冻结配置品牌池。
5. 综合排名是查询结果，不保存为快照。

## 11. 各模块查询

| 模块 | 查询方式 |
| --- | --- |
| Dashboard KPI | Metric Engine，整体分组 |
| Platform Cards | Metric Engine，按 `platform_code` 分组 |
| Trends | Metric Engine，按 Run 业务日期、平台、品牌分组 |
| Competitor | Metric Engine，按 BrandIdentity 分组并计算排名 |
| Source Analysis | 从同一 ObservationScope 关联 Citation，按域名和类型聚合 |
| Sentiment | 从同一 ObservationScope 关联 ObservationBrand/Phrase 聚合 |
| Conversations | 直接分页 Observation，并加载子事实 |
| Reports | 复用上述服务，不读取旧快照 |

趋势日期继续使用 `MonitorRun.completed_at` 在项目时区下的本地自然日，不使用 Observation 或快照写入时间。

### 11.1 同一自然日多次 Run 的聚合语义

同一项目可以在一个自然日内执行多次独立监测。只要 Run 的 `prompt_set_version`、`brand_scope_version`、`collection_source`、`normalization_version` 和 `metric_version` 兼容，选定日期、Prompt 和平台下的全部独立 Run 都进入当天的 `ObservationScope`：

```text
DailyObservationScope =
    项目时区同一自然日内兼容且 eligible 的 Run
    × 选中的 Prompt
    × 选中的 Platform
```

当天指标必须先合并这些 Run 的 Observation，再从合并样本池重新汇总分子、分母、排名观测和品牌候选池：

- 禁止对各 Run 已计算出的提及率、Top1/Top3/Top10、SOV 或情感率做算术平均；品牌导向情感率的分母不受 analyzer 成败影响，但采集失败、无效回答、平台范围或日内 eligible Run 数量仍可能改变实际分母。
- 平均排名必须基于合并后的有效 `rank_no` 观测计算；综合排名必须在当天固定的 `ranking_scope` 内重新计算 `rank_score`、覆盖率、排名观测数和平均排名，再执行 competition ranking，禁止平均各 Run 的名次。
- 同一 Prompt 和 Platform 在不同独立 Run 中产生的 Observation 是不同采样，均参与计算；同一 Observation 的重试、重复回调或重复轮询只增加或更新 CollectionAttempt，不得形成额外业务样本。
- 同日仍处于 `pending/collecting/analyzing/reporting` 的 Run 整体排除；它进入 `completed/partial_success`、分析进入 `completed/partial_success` 且 `fact_integrity_status=passed` 后，才作为一个完整 Run 原子加入当天样本池。
- 采集失败的 Observation 进入当天 `expected_count` 但不进入有效分母；响应继续返回 `collected_answer_count`、`valid_answer_count`、三类质量比率和 analyzer 覆盖率。
- 每日趋势对外返回一个聚合点，同时保留组成该点的 Run、分子、分母、样本数、覆盖率、`ranking_scope` 和 `cohort_size`，支持按单次 Run 下钻。

跨日或全年总体指标继续合并整个查询范围内的 Observation，因此监测次数更多的日期会贡献更多独立样本。若产品需要“每天等权”的展示统计，应定义为独立的派生视图并明确标记，不得替代 canonical 指标，也不得作为综合排名的事实来源。

“只取当日最新 Run”只允许作为独立的最新快照视图；趋势、竞品、报告等历史确定性指标不得默认丢弃同日较早的独立 Run。如果同一天存在不兼容版本，范围解析器按第 7 节只纳入锚点 cohort、记录 `excluded_incompatible_run_count`；展示层可以另行按 cohort 分段，但不能把不兼容 Run 静默合并为同一个点。

## 12. 数据质量与失败语义

### 12.1 Run 尚未就绪

- 非 `EligibleRunScope` 的 Run 整体不进入指标，已经成功的部分 Observation 也不进入分子、分母或 `expected_count`。
- 日期范围查询忽略尚未就绪的 Run，并选择范围内全部符合条件的 eligible Run；“最新可用数据”查询选择最新 eligible Run。不得因为当天有运行中的 Run 而丢弃当天较早的已完成 Run。
- 显式指定尚未就绪的 `run_id` 时返回明确的 `RUN_NOT_READY` 业务错误，不得返回部分指标，也不得静默回退到其他已完成 Run。
- 范围内没有 eligible Run 时返回 `data_status=unavailable` 和空范围元数据，不得返回全零指标冒充有效结果。

### 12.2 采集失败

- Observation 保留 `failed/cancelled` 状态。
- 不进入有效回答分母。
- 进入 `expected_count`，用于计算 `collection_completeness_rate` 和 `usable_answer_rate`。

### 12.3 品牌或引用分析失败

- 不得把缺失 ObservationBrand/Citation 当作未提及或无引用。
- 指标定义检查所需 `ObservationAnalysisState`。
- 依赖事实不完整时，对应指标族返回 `data_status=incomplete` 或 `value=null`，其他不依赖该分析器的指标仍可返回。品牌导向情感是显式例外：已进入 eligible Run 的终态品牌识别失败样本保留在固定分母并归入 `unavailable`，不能归入 `not_mentioned`。

### 12.4 情感分析失败

- 目标品牌已提及但情感分析失败、跳过或标签为空的样本继续进入 `N_directed`，并归入 `unavailable`。
- 固定分母的六类结果率和两个 presence rate 仍返回；存在失败时响应标记 `data_status=incomplete`，但不得把可计算值改为零或静默缩小分母。
- 响应返回 `sentiment_coverage_rate`、目标品牌已提及数、情感成功数、失败/跳过数和 `sentiment_unavailable_count`。
- 不得把分析失败当作 `neutral`。

### 12.5 建议统一响应元数据

确定性聚合响应包含：

- `metric_version`
- `data_status`
- `eligible_run_count`
- `excluded_in_progress_run_count`
- `excluded_incompatible_run_count`
- `excluded_integrity_failed_run_count`
- `expected_count`
- `collected_answer_count`
- `valid_answer_count`
- `organic_answer_count`
- `excluded_brand_prompt_count`
- `brand_directed_answer_count`
- `target_brand_mentioned_count`
- `sentiment_success_count`
- `sentiment_failure_count`
- `sentiment_unavailable_count`
- `sentiment_coverage_rate`
- `collection_completeness_rate`
- `answer_validity_rate`
- `usable_answer_rate`
- 所需 analyzer 的覆盖率
- `data_scope`，包含锚点 `run_id`、实际纳入的 `run_ids`、版本值和排除计数

`data_status` 首先是指标族级状态：只依赖采集事实的指标可以为 `complete`，同时品牌或引用指标因 analyzer 失败为 `incomplete`。为兼容需要顶层状态的接口，顶层值取本次请求所有指标族中的最差状态（`unavailable > incomplete > complete`），但不能用顶层状态抹掉每个指标族自己的状态和覆盖率。

## 13. 写入与幂等

1. 创建 Run，冻结 PromptSet、配置品牌范围、目标品牌名称和有效别名集合，并把 `fact_integrity_status` 初始化为 `pending`。
2. 通过唯一的号段 ID 服务在对象构造阶段为新事实显式分配 12 位 ID；使用冻结词集和规范化版本计算每个 Prompt 的 `contains_brand`，预创建全部 Observation 并保存匹配审计信息。
3. 每次外部调用使用新的号段 ID 新增 CollectionAttempt。
4. 成功采集后更新 Observation 原始回答和状态。
5. 外部 API 和 LLM 调用在数据库事务外完成。
6. 每个 analyzer 在短事务内整体替换对应版本的子事实并更新 AnalysisState。
7. 原始响应不可变；重分析只重建规范化子事实。
8. 采集任务全部终态时沿用现有聚合逻辑写 `status/collection_status/completed_at/finished_at`，然后触发分析。
9. 分析进入 `completed/partial_success` 后运行无外键事实完整性校验；只有校验结果为 `passed` 才把 Run 原子发布到 `EligibleRunScope`。完整性状态提交后更新 scope fingerprint 并失效缓存；失败不得覆盖真实采集或分析终态。

主键、唯一键和统一 ID 生成器保证重复回调、重复轮询和任务重放不会产生重复业务事实；父子存在性、同 Run/同项目一致性由写入服务、发布门禁和周期巡检共同保证。

### 13.1 过渡期权威性和回滚边界

- Observation 事实在新链路启用后始终是唯一权威来源。旧表即使保留，也不得用于补齐、覆盖或校正新事实。
- Cutover 后所有确定性查询必须一次性切到 ObservationScope + Metric Engine，不允许恢复“无筛选读旧表、有筛选读新表”的双轨查询。
- 本次默认不实现新事实到旧 QueryTask/Answer 的镜像。旧代码无法看见 Cutover 后的新 Run，该边界必须写入发布和回滚说明；回滚期间不得删除或改写新事实。
- 如果发布审批明确要求旧版本读取新 Run，必须暂停当前 Cutover，并为旧 QueryTask/Answer ID 映射、双写事务边界、对账、回放、失败隔离和退出日期编写独立设计。不得在通用业务服务中散落 best-effort 镜像写入。
- 每个 Run 在创建时冻结 `fact_schema_version`，同一 Run 不得一部分走旧事实、一部分走新事实。发布开关只允许在 Run 边界切换。
- Contract 前必须通过代码搜索、应用遥测和数据库访问监控确认旧表已经没有生产读写，并确认不存在旧 schema 的非终态 Run、排队消息、ProviderBatch 或可到达回调。

## 14. 索引

### 14.1 MonitorRun

```text
INDEX(project_id, completed_at, id)
WHERE is_deleted == false
  AND status IN (completed, partial_success)
  AND analysis_status IN (completed, partial_success)
  AND fact_integrity_status == passed
  AND completed_at IS NOT NULL
```

### 14.2 Observation

```text
UNIQUE(run_id, prompt_id, platform_code)
INDEX(project_id, run_id, prompt_id, platform_code, status)
INDEX(project_id, prompt_id, platform_code, collected_at)
INDEX(run_id, status, is_valid, contains_brand)
```

### 14.3 ObservationBrand

```text
UNIQUE(observation_id, run_brand_scope_id)
INDEX(run_brand_scope_id, observation_id)
INDEX(observation_id, is_mentioned, rank_no)
INDEX(run_brand_scope_id, is_mentioned, rank_no)
INDEX(observation_id, run_brand_scope_id, rank_no)
WHERE is_mentioned == true AND rank_no IS NOT NULL
```

Gate C / Task 12c：`sql_rank_histograms` 在 year-wide organic 样本上对
`geo_observation_brand` 做 Hash Join 时 Seq Scan 全表并过滤
`is_mentioned AND rank_no IS NOT NULL`（约 1/6 行）。上述 partial 索引只覆盖
histogram 行，避免为排名直方图扫描未提及/无排名行。

### 14.3.1 CollectionAttempt

```text
UNIQUE(observation_id, attempt_no)
UNIQUE(provider_mode, provider_task_id, provider_subtask_id)
    WHERE provider_task_id IS NOT NULL AND provider_subtask_id IS NOT NULL
INDEX(observation_id, provider_status, attempt_no)
INDEX(provider_batch_id, provider_status)
```

### 14.4 Citation

```text
UNIQUE(observation_id, citation_no)
INDEX(observation_id, is_citation)
INDEX(source_type, normalized_domain, observation_id)
INDEX(normalized_domain, observation_id)
```

### 14.5 Sentiment

```text
UNIQUE(observation_brand_id, sentiment, normalized_phrase)
INDEX(observation_brand_id, sentiment)
INDEX(sentiment, normalized_phrase)
```

### 14.6 无外键关联索引

```text
INDEX(collection_attempt.observation_id)
INDEX(brand_identity.project_id, brand_identity.canonical_key)
INDEX(brand_identity.configured_brand_id)
INDEX(brand_identity_alias.brand_identity_id)
INDEX(run_brand_scope.run_id, run_brand_scope.brand_identity_id)
INDEX(observation_analysis_state.observation_id, observation_analysis_state.observation_brand_id)
INDEX(observation_analysis_state.observation_id, observation_analysis_state.status)
WHERE analyzer_code == 'brand' AND observation_brand_id IS NULL
INDEX(
  observation_analysis_state.observation_id,
  observation_analysis_state.observation_brand_id,
  observation_analysis_state.status
)
WHERE analyzer_code == 'sentiment'
INDEX(platform_insight.run_id, platform_insight.platform_code)
```

Gate C / Task 12c：competitor brand-denominator 与 sentiment platform 聚合对
`geo_observation_analysis_state` Hash Join 时 Seq Scan 全表（约 3×Observation），
再分别过滤 `analyzer_code='brand' AND observation_brand_id IS NULL` 与
`analyzer_code='sentiment'`。两条 partial 索引各约 1×Observation，避免为 brand /
sentiment 状态连接扫描 citation 行。既有 `(observation_id, observation_brand_id)`
与 analyzer 唯一 partial 仍保留；不得因本条删除它们。

`run_brand_scope` 的 target 角色过滤在 year-wide EXPLAIN 中仅约 0.1ms Seq Scan，
不另增 `(run_id, brand_role)` 索引。

PostgreSQL 不会因为逻辑上的父子 ID 自动创建索引；迁移和 ORM metadata 测试必须逐项断言上述索引存在。`configured_brand_id_snapshot` 只是历史快照 ID，不建立外键，但仍可按实际查询需求建立普通索引。

当前规模不需要按日期分区。只有单项目事实增长到百万级且执行计划证明索引不足时，才考虑按 Run 日期分区或增加物化层。Task 12c 在 SQL 聚合之后若 covering / partial 索引仍无法让 Competitor / Sentiment 冷查询 p95 小于 800ms（Gate C 用户批准阈值），再评估 derived layer（按日/平台预聚合），不得用 Redis 替代该门禁。

## 15. 缓存

Redis 只缓存最终查询结果。

范围解析同时生成两个指纹：

- `data_fingerprint`：只包含实际纳入的 eligible cohort Run、版本、排序后的筛选条件和指标版本，用于缓存确定性数值。
- `scope_meta_fingerprint`：包含 candidate Run 的阶段状态和排除类别，用于保证 `excluded_*_run_count` 等范围元数据不会因缓存而陈旧；Observation 文本或单个进行中任务的更新不进入该指纹，只有 Run 阶段或完整性类别变化才更新。

若缓存完整响应，缓存键必须同时包含两个指纹；若只缓存指标 payload，则范围元数据必须在命中后重新解析并合并。禁止用仅含 eligible Run 的旧指纹缓存包含实时排除计数的完整响应。

缓存键必须包含：

- `project_id`
- `data_fingerprint` 和（缓存完整响应时）`scope_meta_fingerprint`
- 排序去重后的 `prompt_ids`
- 排序去重后的 `platform_codes`
- 排序去重后的 `brand_ids`
- 指标和分组维度
- `metric_version`
- cohort 锚点版本
- 分页和其他展示筛选

TTL 建议 1–5 分钟。Run 首次进入 `EligibleRunScope`、退出 eligible、排除类别变化、重分析完成或事实版本更新时主动失效。运行中 Run 的 Observation 内容变化不得生成新的业务数据缓存版本。Redis 故障时直接回源事实表，计算结果不得变化。

## 16. API 契约原则

- 所有大盘确定性接口统一使用 `prompt_ids`，不再混用 `promptIds`。
- `prompt_ids` 为 repeated query 参数。
- `None` 表示不过滤；显式空或全部非法不得回退全量。
- Prompt 必须属于项目和选定 Run 的 PromptSet。
- API 的 `brand_ids` 继续表示现有 `geo_brand.id`；服务层通过各 Run 的 `configured_brand_id_snapshot` 解析为 RunBrandScope。Provider-only BrandIdentity 不冒充配置品牌 ID，只在明确支持全品牌池的响应中返回独立 `brand_identity_id`。
- Overview、Trends、Competitor、Source、Sentiment、Conversations 使用同一 `FilterScope` 解析器。
- `dateRange` 只允许作为前端展示参数；后端契约统一使用 `start_at/end_at`。
- 相同筛选和指标在不同接口中必须返回相同分子、分母和值。
- 显式 `run_id` 必须属于 `EligibleRunScope`；尚未就绪时返回 `RUN_NOT_READY`，不得返回部分聚合或回退到最新完成 Run。
- 未显式指定 `run_id` 的最新值和时间范围查询只选择 eligible Run；“最新”指最新 eligible Run，不是最新创建或仍在执行的 Run。

## 17. 性能目标

基准数据：

```text
常规：30 Prompt × 8 Platform × 365 天 × 每日 1 Run = 87,600 Observation/项目/年
高频：30 Prompt × 8 Platform × 365 天 × 每日 3 Run = 262,800 Observation/项目/年
```

验收目标：

- 高频规模下，常用大盘请求（Overview）、Source 以及全年日趋势（Trends year-daily）数据库冷查询 p95 小于 500ms。
- 同规模下 Competitor 与 Sentiment 冷查询 p95 小于 800ms（Gate C 双阈值；benchmark CLI 分别由 `--p95-ms` 与 `--p95-ms-competitor` / `--p95-ms-sentiment` 控制）。
- Redis 命中不作为数据库性能验收结果。
- 不允许 N+1。
- 使用有限数量的集合聚合查询；Overview 可使用 CTE、条件聚合或 grouping sets 同时生成整体与平台分组。
- 所有性能测试记录 PostgreSQL `EXPLAIN ANALYZE`，确认复合索引生效。
- 性能验收必须覆盖 Overview、Trends、Competitor、Source 和 Sentiment；不得只用每日 1 Run 的基准结果推断每日 3 Run 的性能。
- 性能验证分两道门禁：Query Core 完成后、业务读取器切换前，先用 PostgreSQL 合成数据验证关键 SQL 和索引可行性；全部读取器切换后再做端到端复验。若前置门禁无法达到目标，必须先优化查询、索引或重新评估受控派生层，不能把性能风险推迟到 Cutover 最后一步。

## 18. 切换策略

旧业务数据仍不回填到新模型，但代码切换和物理删表采用 `Expand → Fact Write → Query Core → Cutover/Stabilize → Contract` 五阶段发布。首次生产切换不得同时执行不可逆的旧表删除。

### 18.1 Expand：向后兼容扩展

1. 基于 `geo_monitoring_0028` 新增 `geo_monitoring_0029`，只创建 `geo_id_segment` 号段表、新事实表、Run 版本/完整性字段、约束和索引；所有新增事实表的 12 位 `BIGINT PRIMARY KEY` 均无自增默认值，新增表之间及其到旧表之间都不创建 `FOREIGN KEY`。为兼容历史和仍走旧 schema 的 Run，新增 Run 字段在 Expand 时允许为空；只有明确选择新 schema 的 Run 才必须写入全部版本值，并把 `fact_integrity_status` 初始化为 `pending`。
2. 不删除、重命名或改变旧代码依赖的表和字段；旧版本应用在 0029 schema 上必须继续正常运行。
3. 不复制旧 Answer、快照或平台聚合数据。
4. 新情感评价词使用 `geo_observation_sentiment_phrase`，不占用旧表名。
5. 新增运行边界开关和版本化任务消息能力，但默认仍创建旧 schema Run；旧应用、旧 Worker 和旧消息在 0029 schema 上继续运行。

### 18.2 Fact Write：按 Run 版本并存写入

1. 只在 Run 创建边界决定 `fact_schema_version`，不能在 Run 已创建后切换。
2. 新 schema Run 预创建 Observation 并只以 Observation/Attempt 为权威写入；旧 schema Run 继续使用 QueryTask/Answer。
3. 任务消息必须携带 `fact_schema_version` 和语义明确的实体 ID，消费者在 Stabilize 结束前同时接受旧、新消息。不得把现有 `query_task_id` 字段原地改名后假设队列中没有旧消息。
4. `geo_provider_batch` 的 item 映射在过渡期同时允许 `query_task_id` 和 `observation_id`，二者必须互斥且由 Run 版本决定。轮询、回调、迟到恢复和停止监测先解析 batch/attempt，再按 Run 版本路由；部署前已创建的 Provider task 必须仍能完成。
5. 只有新 schema Run 才运行新事实分析、完整性门禁和新指标影子验证；生产业务读取仍使用旧路径，避免半成品新查询对外。
6. Fact Write 阶段至少完成一个新 Run 的采集、分析、完整性和影子指标验收，才能进入 Query Core。

### 18.3 Query Core：统一范围、指标与性能门禁

1. 完成 EligibleRunScope、ObservationScope、Metric Registry/Engine、品牌排名、信源和情感查询核心。
2. 使用同一黄金数据集验证单/多 Prompt、同日多 Run、失败语义、版本 cohort 和跨接口一致性。
3. 在 PostgreSQL 高频规模数据上先执行关键 SQL 的冷查询与 `EXPLAIN ANALYZE`。未达到前置性能门禁（Overview / Trends year-daily / Source p95 &lt; 500ms；Competitor / Sentiment p95 &lt; 800ms）时不得进入业务读取 Cutover。
4. 该阶段可以通过内部影子调用对比，但不得让同一个对外请求按“有无筛选”混用旧、新事实。

### 18.4 Cutover 与 Stabilize：切换业务但保留旧表

1. 基于 `geo_monitoring_0029` 新增非破坏性的 Cutover 支持迁移 `geo_monitoring_0030`；它只能补充经执行计划证明需要的约束、索引或字段，不得删除、重命名或改变旧代码依赖的结构。
2. 确认新 schema Run 已有可查询数据，前置性能门禁通过，并盘点旧 schema 的非终态 Run、队列消息、ProviderBatch 和回调窗口。
3. Overview、Trends、Competitor、Source、Sentiment、Conversations 和 Reports 在同一发布中全部改读统一 ObservationScope 和 Metric Engine。
4. 新建 Run 默认切到新 schema；旧 schema 的在途 Run 继续由兼容消费者完成，但不得进入新 canonical 范围。
5. 删除或禁用生产代码中的旧查询分支；数据库旧表继续存在，但不得作为新业务读取来源。
6. 回滚说明明确接受旧代码无法读取 Cutover 后新 Run 的边界；本次不实现旧表镜像。
7. 完成跨接口一致性、生命周期、报告、缓存和 PostgreSQL 端到端性能复验。
8. 进入稳定观察期。观察期按实际监测频率定义为若干完整调度周期，期间持续监控新旧 schema Run、错误率、完整率、查询延迟和旧表访问，并等待旧在途任务及回调窗口归零。

业务 Cutover 是一次性切换：同一请求只能读取新事实。保留旧表不等于允许长期双轨查询。

### 18.5 Contract：独立清理版本

只有同时满足以下门槛，才能创建并执行破坏性清理迁移：

- 新事实专项测试、完整后端回归、迁移检查和 PostgreSQL 性能基准通过。
- 目标环境已成功运行若干完整新模型 Run，采集、分析、查询、报告和缓存失效均通过验收。
- 代码搜索、应用遥测和数据库访问监控确认旧表没有生产读取和写入。
- 已明确接受应用回滚无法读取新 Run 的边界，回滚方案不再依赖旧表。
- 旧 schema 非终态 Run、排队消息、ProviderBatch、轮询任务和可到达回调窗口均已归零。
- 已备份数据库和报告目录，并明确旧数据的保留、归档与恢复方式。
- 删除迁移已在生产数据库副本或等价预发布环境验证旧表既有外键依赖顺序、执行时间、锁影响和升级 SQL。
- 获得明确的生产破坏性变更授权。

满足门槛后，必须基于当时最新 Alembic head、ORM 和旧表实际依赖重新编写独立 Contract 实施计划与迁移；不得在首次 Cutover 计划中预先固定其 revision 编号或删除顺序。目标仍是删除旧事实/聚合表，并在确认无命名冲突后把新情感表迁移到最终名称。生产回滚优先使用应用回滚或前向修复，不默认执行数据库 downgrade。

首次 Cutover 的完成标准是旧表不再承担 canonical 读取且稳定期监控已建立，不包含物理删表。未来 Contract 计划必须在测试或预发布环境实际演练最终 schema，不能因为生产暂缓删表而永久跳过破坏性迁移测试。

## 19. 验证范围

实施采用 Red-Green TDD，至少覆盖：

- 12 位号段 ID 的最小/最大边界、固定 10,000 步长、原子领取、多进程并发唯一性、号段耗尽和允许跳号语义。
- 同步 Run/Repository、异步采集协程、多个 Dramatiq 子进程和 Scheduler 共用同步取号契约并可并发领取不同号段；进程崩溃不回收尾号，数据库不可用时按本地余量进入 `degraded/not_ready`。
- 新事实模型全部为带 12 位范围检查的 `BIGINT PRIMARY KEY` 且无自增默认值；0029 新增表没有任何 `FOREIGN KEY`，但主键、唯一键、检查约束和关联索引完整存在。
- 新事实 ID 在 API JSON、任务消息和后端内部都使用整数，最小值、最大值及 URL 往返不变。
- 不同环境命名空间必须全局不重叠；跨环境 staging 导入原样保留主键和关联 ID，并拒绝主键冲突、命名空间冲突、孤儿 ID、跨 Run/跨项目关联；`geo_id_segment` 不随逻辑业务事实迁移。
- Observation 预创建、唯一键、采集失败和重试幂等。
- Provider 回调和轮询不会产生重复 Observation。
- Expand/Stabilize 期间旧、新任务消息、ProviderBatch、回调、迟到恢复和停止监测按 `fact_schema_version` 正确路由；部署前已入队消息和在途 Provider task 不因字段替换而失效。
- `pending/collecting/analyzing/reporting` Run 已成功的部分 Observation 不得出现在 Overview、Trends、Competitor、Source、Sentiment 或 Reports 中。
- Run 只有在 `status` 和 `analysis_status` 同时进入允许终态、`fact_integrity_status=passed` 且 `completed_at` 非空后，才原子加入 `EligibleRunScope`；人为构造孤儿或跨 Run 事实时门禁失败并证明整 Run 不可见。
- `partial_success` Run 的有效 Observation 参与指标，失败 Observation 只降低完整率；`failed/cancelled` Run 不进入 canonical 指标。
- 显式查询未就绪 `run_id` 返回 `RUN_NOT_READY`，无 eligible Run 返回 `data_status=unavailable`，两者都不得静默回退或返回全零指标。
- 本地与 Provider 排名统一写为 `rank_no`。
- 同一配置品牌的多个 Provider 别名在单 Observation 内去重。
- 单 Prompt 指标。
- 多 Prompt 合并样本池，特别覆盖分母不相等场景。
- Prompt 命中目标品牌 canonical name、启用别名或人工标记时，Observation 必须冻结 `contains_brand=true`；大小写、全半角、空白和边界场景按同一 `normalization_version` 处理。
- 竞品名称、未启用别名和无边界短子串不得误触发目标品牌自动标记。
- 目标品牌名称或别名配置变化不得改写历史 Observation，并通过新的 `brand_scope_version` 隔离趋势；匹配规则变化通过新的 `normalization_version` 隔离。
- 在 30 条有效回答中有 10 条 `contains_brand=true` 时，品牌提及率和 TopN 的分母必须为 20，SOV 和综合排名的事实范围也必须只包含这 20 条；引用率和会话仍可使用 30 条 `all_valid` Observation。
- 同一组 10 条 `contains_brand=true` 且有效的品牌导向回答必须形成 `N_directed=10`；目标品牌未提及、品牌识别失败、情感分析失败或标签为空都不得缩小该分母，采集失败或无效回答仍不得进入。
- 同一品牌只有正面证据时为 `positive`、只有负面证据时为 `negative`、同时存在有效正负证据时为 `mixed`、仅客观描述时为 `neutral`；正面加中性不变成 `mixed`。同一回答中目标品牌正面、竞品负面必须按品牌分别归并。
- `positive/neutral/negative/mixed/not_mentioned/unavailable` 六类必须互斥、完备且结果率合计为 1；`mixed` 同时进入 `sentiment_positive_presence_rate` 和 `sentiment_negative_presence_rate`，两个辅助出现率不要求合计为 1。
- 情感分析失败必须进入 `sentiment_unavailable_rate`，不能进入 `neutral`；接口同时返回固定分母、目标品牌已提及数、成功/失败数和覆盖率。
- 同一自然日三次独立 Run 合并 Observation 后重算日指标，特别覆盖各 Run 有效分母不相等的场景。
- 同一时间范围内存在不兼容版本时只纳入锚点 cohort，返回 `excluded_incompatible_run_count` 和实际版本，不报错、不静默混算。
- 同一 Observation 的重试和重复回调不得增加日样本数。
- 日提及率、TopN、SOV、平均排名和综合排名不得由各 Run 指标或名次直接平均。
- 最新 Run 快照不影响同日完整趋势聚合；监测频率不一致时返回正确的样本数和完整率。
- Prompt、平台、时间、品牌组合筛选。
- 提及率、Top1、Top3、Top10、平均排名、排名竞争力、SOV 和综合排名。
- 引用率、信源类型、域名和 URL 去重。
- 品牌导向的六类情感结果率、正负信号出现率、品牌级评价词和情感覆盖率。
- 采集失败不进入有效分母。
- `collection_completeness_rate=N_collected/N_expected`、`answer_validity_rate=N_valid/N_collected`、`usable_answer_rate=N_valid/N_expected`；成功但无效回答只降低后两者。
- 分析失败不被解释为未提及、无引用或中性。
- 相同筛选下 Overview、Trends 和 Competitor 分子、分母和值一致。
- Conversations 返回同一 ObservationScope 内的回答。
- Reports 与页面接口使用同一确定性服务。
- Redis 命中和回源结果完全一致。
- `geo_monitoring_0029` Expand 迁移只新增结构，新事实表无自增和外键，旧版本应用在升级后的 schema 上仍可运行。
- Cutover 后即使旧表仍存在，所有确定性查询也只能读取新事实；本次不实现旧表镜像，回滚说明必须覆盖旧代码看不到新 Run 的边界。
- Run 级 `fact_schema_version` 保证发布开关只在 Run 边界切换，同一 Run 不得混用新旧事实写入。
- 通过代码搜索、应用遥测和数据库访问监控证明旧表无 canonical 读取，并证明旧 schema 非终态 Run、队列消息、ProviderBatch 和可达回调窗口已经归零。
- Contract 在稳定期后依据最新代码另写计划，并在生产副本或预发布环境完成升级 SQL、旧表既有外键依赖顺序、锁影响、最终表名和最终 schema 验证。
- 应用回滚演练明确验证 Cutover 后新 Run 对旧代码不可见的已知边界，并保证回滚不删除或改写新事实。
- 每日 3 Run、全年 262,800 条 Observation 的 PostgreSQL 模拟数据下，常用接口（Overview）、Source 与全年日趋势 p95 小于 500ms；Competitor 与 Sentiment p95 小于 800ms。

## 20. 完成标准

### 20.1 业务切换完成

- 不再存在确定性指标快照读取路径。
- 不再在查询阶段判断 Provider 与本地排名口径。
- 所有确定性接口接受并正确应用 `prompt_ids`。
- 所有确定性指标只读取 `EligibleRunScope`，运行中或分析未结束的 Run 不会局部泄漏数据。
- 历史查询按锚点版本选择兼容 cohort，并显式返回不兼容、运行中和完整性失败 Run 的排除计数。
- 所有指标公式只有一个代码定义位置。
- 数据质量状态和覆盖率可观测。
- 采集完整率、回答有效率和可用回答率定义互不混淆。
- 本次新增事实表全部使用代码生成的 12 位号段 `BIGINT`，没有自增默认值和数据库外键；旧表主键策略保持不变。
- 各部署环境 `ID_SEGMENT_NAMESPACE` 全局不重复，多进程号段原子领取、领取失败和耗尽语义已验证，API 对外新事实 ID 继续使用安全整数。
- 只有 `fact_integrity_status=passed` 的 Run 可以进入 `EligibleRunScope`，孤儿、跨 Run 或跨项目事实会阻止发布并产生告警。
- 新事实模型、API 文档、生命周期文档和相关 change-note 同步完成。
- 专项测试、数据库迁移检查、完整后端回归和性能基准通过。
- 旧物理表在稳定观察期内保留，但生产 canonical 查询不得读取；在途旧 Run 和回调兼容链路必须可观测并最终归零。

### 20.2 Contract 清理完成（未来独立计划）

- 旧查询、旧写入和仅为旧 schema 在途任务保留的兼容代码全部删除。
- 基于稳定期结束时最新 Alembic head 编写的 Contract 迁移已在目标环境按授权执行，旧事实表和旧聚合表已物理删除。
- 新情感评价词表使用最终名称 `geo_brand_sentiment_phrase`，ORM、Alembic metadata 与数据库一致。
- 旧数据备份或归档位置、恢复方式和保留期限已记录。
- 最终 schema、完整回归、报告生成、性能基准和 CodeGraph 同步通过。

# 品牌导向问题识别与自然可见度指标过滤设计

**日期：** 2026-07-27

**分支：** `test`

**状态：** 已确认，待实施

**所属模块：** 监测设置、Prompt、运行快照、确定性指标、竞品分析、趋势、报告

## 1. 背景

当前 GEO 监测问题中同时存在两类问题：

- 品牌导向问题，例如“杭州宋城怎么样？”“宋城千古情值得看吗？”；
- 自然需求问题，例如“杭州旅游去哪里？”“杭州亲子游去哪玩？”。

品牌导向问题在问题正文中已经明确给出目标品牌或其别名，回答提及目标品牌的概率天然较高。
若这些 QA 对与自然需求 QA 对共同进入品牌提及率、TopN、排名竞争力、SOV 和综合排名等
指标，会系统性抬高品牌自然可见度。

现有 `geo_prompt.contains_brand` 已能表达“该问题是否包含品牌”，运行创建时也会把该值写入
`geo_query_task.request_json.contains_brand`。但当前存在两个问题：

1. `contains_brand` 只通过大小写敏感的目标品牌标准名子串匹配生成，未复用品牌别名和
   `exact / contains / context` 匹配规则；
2. 分析 DTO 与指标计算没有读取该字段，全部成功且正文非空的回答都进入品牌指标。

本设计复用 `contains_brand`，将它升级为由后端确定性品牌匹配规则生成的只读分类结果，并在
自然可见度及其派生指标中排除 `contains_brand=true` 的 QA 对。

## 2. 已确认决策

- 只检测目标品牌标准名和目标品牌启用别名。
- 暂不使用竞品名称或竞品别名判定 `contains_brand`。
- `contains_brand` 完全由后端自动计算，客户端只读。
- 第一阶段不支持单题人工覆盖。
- 不使用 LLM、NER 或外部模型判定品牌导向问题。
- `contains_brand=true` 的问题和回答继续采集、保存和展示，只从指定指标样本池排除。
- 运行创建后以 `QueryTask.request_json.contains_brand` 为冻结事实，不受后续品牌或别名修改影响。

## 3. 目标

- 统一目标品牌在 Prompt 和 Answer 中的确定性文本匹配规则。
- 正确识别目标品牌标准名及启用别名出现在问题正文中的情况。
- 自然可见度指标只使用成功、正文非空且 `contains_brand=false` 的 QA 对。
- 保留全部有效回答用于采集质量、引用、信源和原始对话展示。
- 保持平台快照、时间筛选重算、竞品页面、趋势和报告口径一致。
- 明确返回自然可见度样本数和排除数，使分母可解释、可审计。
- 历史快照与新口径不混合比较。

## 4. 非目标

- 不检测竞品名称或竞品别名。
- 不删除、跳过采集或隐藏品牌导向问题。
- 不根据回答内容反推问题是否为品牌导向问题。
- 不让 LLM、Provider 品牌字段或前端覆盖 `contains_brand`。
- 不改变品牌回答识别结果 `AnswerBrandResult` 的确定性属性。
- 不改变采集成功率、有效回答总数、引用率、信源覆盖和来源统计口径。
- 不在本设计阶段修改业务代码、数据库或总 API 文档。

## 5. 方案比较

### 5.1 方案 A：目标品牌名和别名逐个子串匹配

保存 Prompt 时对目标品牌标准名和启用别名执行大小写不敏感子串匹配。

优点：实现简单。缺点：复制现有品牌匹配规则，无法正确表达 `exact` 和 `context`，
Prompt 与 Answer 可能使用不同规则，后续维护容易漂移。

### 5.2 方案 B：Prompt 直接调用完整回答品牌匹配服务

保存 Prompt 时只传入目标品牌和其启用别名，调用 `match_brands_in_text`，取
`BrandMatchResult.is_mentioned` 作为 `contains_brand`。

优点：直接复用现有规则。缺点：完整回答匹配服务还承担提及次数、位置和上下文构造，
Prompt 分类只需要布尔结果，直接依赖会把两个职责耦合。

### 5.3 方案 C：抽取公共品牌文本匹配内核（采用）

从 `brand_matcher.py` 提炼无数据库依赖的纯匹配内核，由 Prompt 分类和 Answer 品牌识别
共同调用：

```text
match_brand_text(text, canonical_name, aliases) -> BrandTextMatch
```

`BrandTextMatch` 至少包含：

```text
matched
matched_terms
spans
```

Prompt 分类只读取 `matched`；Answer 品牌识别继续使用 `matched_terms / spans` 计算
`is_mentioned / mention_count / first_position / context_json`。

该方案保持单一规则来源，同时让 Prompt 分类与 Answer 结果构造保持清晰职责边界。

## 6. `contains_brand` 判定契约

### 6.1 输入

- Prompt 最终渲染后的 `prompt_text`；
- 当前项目目标品牌 `Brand.brand_name`；
- 当前目标品牌下 `enabled=true` 且未软删除的 `BrandAlias`。

Prompt 词库含 `{brand_name}` 模板时，必须先完成模板渲染，再执行品牌判定。

### 6.2 文本规范化

品牌匹配文本和匹配词使用同一规范化函数：

1. Unicode `NFKC`；
2. `casefold()`；
3. `\r\n`、`\r` 统一为 `\n`；
4. 连续水平空白压缩为单个空格；
5. 三个及以上连续换行压缩为两个换行；
6. 去除首尾空白。

不默认移除标点，不对文本做分词，不做拼音、同音词或语义扩展。特殊书写形式通过显式别名
配置，避免不可审计的模糊猜测。

### 6.3 匹配模式

目标品牌标准名固定按 `contains` 匹配。启用别名严格使用现有 `match_mode`：

| `match_mode` | 判定 |
| --- | --- |
| `contains` | 规范化后的别名是问题正文子串 |
| `exact` | 复用现有整词边界规则 |
| `context` | 别名出现，并且配置的上下文关键词至少命中一个 |

`context` 别名未配置上下文关键词时，沿用当前品牌匹配器的既有语义，不在本需求中新增隐式
限制。若需要收紧该语义，应作为品牌匹配规则的独立改造处理。

### 6.4 判定结果

```text
contains_brand = 标准品牌名命中 OR 任一启用别名命中
```

禁用、软删除和其它品牌的别名不得参与判定。匹配失败返回 `false`，不调用 LLM 或其它推断
路径。

## 7. 数据流

### 7.1 保存监测设置

```text
保存目标品牌及品牌词
  -> 同步 BrandAlias
  -> 渲染 Prompt 词库模板
  -> 加载目标品牌启用别名
  -> 调用公共品牌文本匹配内核
  -> 写 Prompt.contains_brand
  -> 激活后 Prompt 内容和分类保持版本化不可变
```

同一次监测设置保存必须使用刚同步的品牌与别名，不得读取旧缓存。

### 7.2 独立 Prompt 创建和更新

通用 Prompt 创建、更新接口也必须通过 PromptSet 的 `project_id` 加载目标品牌和启用别名，
由服务端重新计算 `contains_brand`。

现有 `PromptCreate.contains_brand` 与 `PromptUpdate.contains_brand` 不再作为客户端事实来源。
API 契约应把该字段调整为只读出参；为兼容旧客户端，过渡期即使收到该字段也不得覆盖后端
计算结果，并在 change-note 中记录行为变化。

### 7.3 创建运行

继续把最终值写入：

```text
QueryTask.request_json.contains_brand
```

该快照是本次运行的指标作用域事实。后续修改品牌标准名、别名或 Prompt 草稿，不得改变已创建
运行的分类结果。

### 7.4 分析输入

`AnswerInput` 增加：

```text
contains_brand: bool
```

所有 ORM Answer 到 `AnswerInput` 的转换统一从关联 QueryTask 的
`request_json.contains_brand` 读取，不重新匹配 Prompt 文本。

分析新口径要求该字段存在且为 boolean。历史任务缺少或字段非法时必须明确报错或先执行历史
修复，不得静默按 `false` 处理。

## 8. 指标样本池

### 8.1 两个基础作用域

```text
all_valid_answers =
    task_status == success
    AND normalized_text 非空

organic_brand_answers =
    all_valid_answers
    AND contains_brand == false
```

公共纯函数分别命名为：

```text
filter_valid_answers()
filter_organic_brand_answers()
```

不得改变 `filter_valid_answers()` 的既有语义，避免引用和信源指标被连带过滤。

### 8.2 使用 `organic_brand_answers` 的指标

以下指标及其分子、分母、排序和派生值必须统一排除品牌导向 QA：

- 目标品牌 `brand_visibility / brand_mention_rate`；
- 各配置品牌 `brand_mention_rate`；
- 提及对话数与 `brand_mention_total_count`；
- `brand_top1 / brand_top3 / brand_top10_mention_rate`；
- `average_mention_rank`；
- `brand_rank_score`、排名观测数、排名覆盖率；
- `share_of_voice`；
- 目标品牌与竞品可见度差；
- Top 竞品列表；
- 品牌榜的提及率、提及次数、平均排名、SOV、品牌得分；
- 配置品牌综合排名；
- 模力指数全品牌综合排名及其 TopN、覆盖率和趋势；
- Prompt 竞争力、平台问题热力图和高低表现问题场景；
- 使用上述指标生成的风险判断、平台洞察和报告建议。

品牌综合得分的全部组成部分必须使用同一个 `organic_brand_answers` 样本池，禁止把自然可见度
提及率与全量回答情感率混入同一综合分。

### 8.3 保持 `all_valid_answers` 的指标

- 运行和平台有效回答总数；
- 采集任务成功、失败、取消计数；
- 引用率；
- 官方域名信源覆盖；
- 引用来源分布、来源份额；
- Token、延迟和采集完整性；
- 原始对话、引用、截图和推理内容；
- 独立展示的目标品牌情感率；
- 独立展示的推荐意向率。

情感率和推荐意向用于“明确询问品牌时的评价”，不作为自然发现能力指标。本次不新增
`brand_directed` 专属 KPI；现有独立字段继续基于全部有效回答计算。

## 9. 计数与空样本语义

现有 `valid_answer_count` 保持“全部有效回答数”，不得改名或改为过滤后的数量。新增：

| 字段 | 含义 |
| --- | --- |
| `brand_metric_answer_count` | `organic_brand_answers` 数量 |
| `excluded_brand_answer_count` | 有效但 `contains_brand=true` 的回答数量 |

必须满足：

```text
valid_answer_count
  = brand_metric_answer_count + excluded_brand_answer_count
```

品牌比率指标的 denominator 使用 `brand_metric_answer_count`。如果全部有效问题均为品牌导向
问题：

- 品牌比率返回 `null`；
- 分子和分母均为 `0`；
- 排名、SOV、品牌得分和综合排名返回 `null` 或空列表；
- 不回退到全部有效回答；
- 引用、信源和情感等全量指标继续正常计算。

## 10. 各计算入口的统一改造

### 10.1 主分析与指标快照

- `analysis/dto.py`：为 `AnswerInput` 增加 `contains_brand`。
- `analysis/metrics.py`：增加品牌指标作用域过滤函数。
- `analysis/brands.py`、`analysis/competitors.py`：品牌指标统一使用过滤后的输入。
- `agents/nodes.py`：加载 QueryTask 快照，分离全量指标与自然品牌指标，写入新增计数。
- `PlatformAnalysis.summary_json.metrics` 和 `MetricSnapshot.metric_json` 保存样本池元数据。

`MetricSnapshot.denominator` 必须保存实际品牌指标分母，禁止继续使用
`PlatformAnalysis.valid_answer_count` 代替。

### 10.2 Dashboard 时间筛选重算

`dashboard.py` 的时间筛选路径会直接从 Answer 重算提及率、TopN、SOV、平均排名和排名竞争力，
必须读取相同 QueryTask 快照并复用同一过滤函数。

无时间筛选时读取平台快照；有时间筛选时实时重算。两条路径返回的计数和指标必须一致。

### 10.3 竞品分析

`competitor_analysis.py` 同时存在平台快照聚合和 Answer 实时重算两条路径。两条路径都必须使用
品牌指标分母，不能在快照字段缺失时回退到全量 `valid_answer_count`。

品牌榜、目标品牌 KPI、SOV、Top1 和配置品牌综合排名必须来自同一个自然样本池。

### 10.4 对话记录

品牌导向 Prompt 和 QA 继续出现在对话列表和详情中。响应增加：

```text
contains_brand
```

对于 `contains_brand=true` 的单问题聚合，品牌自然指标返回 `null`，并通过
`contains_brand=true` 表示“已排除”，不能展示为 `0%` 或 `100%`。不新增
`brand_metric_eligible`，避免与 `contains_brand` 建立互为反值的重复事实来源。

### 10.5 模力指数 Provider 排名

`provider_brand_analysis.py` 直接通过 SQL 统计有效回答分母和 Provider 排名直方图，绕过
`AnswerInput`，必须在 SQL 的有效回答作用域中增加：

```text
QueryTask.request_json.contains_brand == false
```

分母查询和排名直方图查询必须复用同一个条件，保证 `rank_observation_count` 与
`rank_denominator` 同源。

业务综合排名、竞品分析和通用指标趋势使用过滤后的自然样本池。面向原始 Provider 数据排查的
明细接口可以继续展示全部排名行，但必须明确标记为原始数据，不得把其聚合值回写业务指标。

### 10.6 报告

- 整体提及率继续池化各平台快照的 numerator / denominator；
- 品牌排名表读取过滤后的 `brand_metrics`；
- Prompt 热力图和高低表现卡不包含品牌导向 Prompt；
- 报告简介中的对话总数保持全部有效回答；
- 报告中补充“自然品牌指标样本数”和“排除品牌导向回答数”；
- 所有自然品牌指标为 `null` 时省略对应模块，不生成空壳或使用全量指标回退。

## 11. API 契约变化

### 11.1 监测设置

`GET /projects/{project_id}/monitor-setup` 与
`PUT /projects/{project_id}/monitor-setup` 的 `data.ai_questions[]` 出参新增：

```text
contains_brand: boolean
```

`PUT` 入参不新增 `contains_brand`，该字段由后端计算并只在出参返回。

通用 Prompt 接口同步收口：

| 接口 | 入参变化 | 出参变化 |
| --- | --- | --- |
| `POST /prompt-sets/{prompt_set_id}/prompts` | 从 `PromptCreate` 移除 `contains_brand` | `PromptOut.contains_brand` 保留，返回后端计算值 |
| `PUT /prompts/{prompt_id}` | 从 `PromptUpdate` 移除 `contains_brand` | `PromptOut.contains_brand` 保留，返回后端重算值 |
| `GET /prompt-sets/{prompt_set_id}/prompts` | 无 | 继续返回 `PromptOut.contains_brand` |

### 11.2 分析、Dashboard 与对话

本需求不新增任何查询入参，不提供是否启用过滤的请求开关。接口变化如下：

| 接口 | 入参变化 | 出参或行为变化 |
| --- | --- | --- |
| `GET /runs/{run_id}/analysis` | 无 | `platforms[]` 新增 `brand_metric_answer_count`、`excluded_brand_answer_count` |
| `GET /projects/{project_id}/dashboard` | 无 | `summary` 与 `platforms[].analysis` 新增上述两个计数 |
| `GET /projects/{project_id}/dashboard/overview` | 无 | `kpis` 与 `platforms[].analysis` 新增上述两个计数 |
| `GET /projects/{project_id}/conversation-questions` | 无 | `items[].contains_brand`；品牌导向问题的自然品牌指标返回 `null` |
| `GET /projects/{project_id}/conversation-questions/{prompt_id}/answers` | 无 | `data.contains_brand`，`items[]` 不重复该问题级字段 |
| `GET /projects/{project_id}/conversation-questions/export` | 无 | 新增“是否包含品牌”列；品牌导向问题的自然品牌指标列留空 |
| `GET /projects/{project_id}/trends` | 无 | 结构保持不变；既有 numerator、denominator、metric_value 使用自然样本池快照 |
| `GET /projects/{project_id}/competitor-analysis` | 无 | 结构保持不变；既有 KPI 与榜单值使用自然样本池 |
| `GET /projects/{project_id}/competitor-analysis/global-rank-competitiveness` | 无 | 结构保持不变；既有排名值使用自然样本池 |

以下接口不变：

- `POST /runs/{run_id}/analyze` 仍只触发分析；
- Provider 原始排名榜与原始排名诊断趋势保持原始数据语义；
- 高频评价标签、信源分析和来源明细不应用品牌问题过滤。

既有品牌比率字段名保持不变，但计算口径变为自然样本池。该行为属于指标契约变化，必须在
change-note 和总 API 文档中明确发布日期与计算版本。

## 12. 历史数据与可比性

### 12.1 计算版本

受影响的 `MetricSnapshot.metric_json` 增加：

```text
calculation_version = 2
metric_scope = organic_brand
valid_answer_count
brand_metric_answer_count
excluded_brand_answer_count
```

趋势可比性要求同时满足：

- `prompt_set_version` 相同；
- `calculation_version` 相同；
- 品牌指标作用域相同。

旧版本与版本 2 不得位于同一可比趋势序列中。

### 12.2 历史修复

历史修复是独立的数据操作，不随应用启动或 Alembic 升级自动执行：

1. 按历史 Prompt 所属项目的目标品牌标准名和当前启用别名重算
   `Prompt.contains_brand`；
2. 更新对应 QueryTask 快照中的 `contains_brand`；
3. 重新运行确定性分析并幂等覆盖平台分析与指标快照；
4. 重建模力指数整体和单平台综合排名快照；
5. 校验分母、排除数和报告结果；
6. 将成功重算的指标标记为 `calculation_version=2`。

由于历史别名配置可能已经变化，执行历史修复前必须先生成 dry-run 清单，展示每个 Prompt 的
旧值、新值和命中词。实际批量更新数据库属于高风险操作，必须另行获得明确确认。

未执行历史修复时，新代码只保证新创建 Run 使用版本 2；旧 Run 保持原始快照并标记不可与
版本 2 比较。

## 13. 错误处理

- 项目缺少活动目标品牌：沿用监测设置现有业务错误，不创建 Prompt。
- Prompt 文本为空：沿用现有校验，不执行匹配。
- 别名配置非法：由现有 schema 和数据库约束拒绝。
- QueryTask 快照缺少合法 `contains_brand`：分析明确失败并指出需要历史修复。
- 自然样本池为空：品牌指标返回 `null`，不视为分析失败。
- 单个平台自然样本为空：该平台品牌指标为 `null`，其它平台继续计算，保持平台隔离。

## 14. 测试设计

### 14.1 Prompt 分类单元测试

- 标准品牌名命中与不命中；
- 标准品牌名大小写与全半角归一化；
- 启用 `contains` 别名命中；
- 禁用或软删除别名不命中；
- `exact` 边界行为；
- `context` 别名有、无上下文关键词时的既有行为；
- 竞品名称和竞品别名不参与判定；
- Prompt 词库模板在渲染后判定；
- Prompt 更新文本后重新计算；
- 客户端传入 `contains_brand` 不能覆盖服务端结果。

### 14.2 纯指标测试

构造自然回答、品牌导向回答、失败回答和空回答，验证：

- 品牌导向回答不进入提及率分子和分母；
- Top1/3/10、提及次数、平均排名、排名竞争力和 SOV 使用同一自然样本池；
- `valid_answer_count = brand_metric_answer_count + excluded_brand_answer_count`；
- 引用率和信源覆盖仍包含品牌导向回答；
- 情感率和推荐意向仍按全部有效回答计算；
- 自然样本池为空时返回 `null`，无隐式回退。

### 14.3 服务集成测试

- Run 创建冻结正确的 `request_json.contains_brand`；
- 主分析写入正确的 PlatformAnalysis 和 MetricSnapshot 分母；
- Dashboard 无筛选与时间筛选重算结果一致；
- 竞品快照聚合与 Answer 重算结果一致；
- 对话列表保留品牌问题并返回不可参与自然指标标志；
- 模力指数 Provider 分母、直方图和综合排名排除品牌导向回答；
- 报告 KPI、品牌榜和 Prompt 热力图使用新口径；
- 新旧计算版本趋势不混合。

### 14.4 回归验证

- 品牌匹配已有 AnswerBrandResult 测试持续通过；
- 全部 geo_monitoring 专项测试通过；
- `git diff --check` 通过；
- 代码变更完成后执行 CodeGraph status / sync / status；当前仓库无 `.codegraph/` 时按项目规则跳过。

## 15. 实施顺序

后续实现计划应按 Red-Green TDD 拆分：

1. 公共品牌文本匹配内核与 Prompt 分类；
2. 监测设置和通用 Prompt API 的只读 `contains_brand` 契约；
3. AnswerInput 与自然品牌指标作用域；
4. 主分析、快照和新增计数；
5. Dashboard、对话和竞品重算路径；
6. 模力指数 Provider SQL 聚合；
7. 报告和趋势可比性；
8. change-note、API 文档和历史 dry-run 工具设计；
9. 专项回归与完整回归。

历史数据库更新不包含在普通代码实施中，必须在 dry-run 审核和单独确认后执行。

## 16. 验收标准

- 目标品牌标准名或任一启用别名命中时，Prompt 的 `contains_brand=true`。
- 竞品词单独出现不影响 `contains_brand`。
- 新 Run 的 QueryTask 快照完整保存该布尔值。
- 品牌自然指标完全排除 `contains_brand=true` 的有效 QA 对。
- 全量有效回答数、引用和信源指标不受过滤影响。
- 平台快照、时间筛选、竞品、趋势和报告使用相同分母。
- 品牌导向问题在对话页面可见且明确标记为不参与自然品牌指标。
- 自然样本池为空时返回 `null`，不回退、不伪造成功结果。
- 新旧计算版本不混合为可比趋势。
- 未经明确确认不执行历史批量更新、提交、推送或发布。

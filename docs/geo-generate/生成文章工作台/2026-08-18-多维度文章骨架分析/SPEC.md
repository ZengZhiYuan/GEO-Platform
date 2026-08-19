# 多维度文章骨架分析 SPEC

> 日期：2026-08-18
>
> 状态：已实施（2026-08-18）
>
> 实施计划：[PLAN.md](./PLAN.md)
>
> API 前缀：`/api/geo-generate`
>
> 关联文档：
>
> - [信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)
> - [骨架分析逐任务化与同步初始化 SPEC](../2026-08-13-骨架分析逐任务化与同步初始化/SPEC.md)
> - [骨架组合程序提取与结构化合成 SPEC](../2026-08-13-骨架组合程序提取与结构化合成/SPEC.md)
> - [骨架 JSON 结构精简 SPEC](../2026-08-17-骨架JSON结构精简/SPEC.md)
> - [生成文章工作台 API 接口文档](../../API接口文档.md)

## 1. 文档目标

在现有“单信源 × 文章类型”骨架分析基础上，统一扩展为四种分析维度：

1. `source_type`：单信源下每种文章类型的综合骨架分析；
2. `cross_source_type`：多个信源下同一文章类型的综合骨架分析；
3. `source_champion`：每个信源内综合引用评分最高文章的单篇骨架拆解；
4. `global_champion`：各信源冠军经过二阶段评分后产生的全局最高文章单篇骨架拆解。

四种维度复用现有引用聚合、URL 分类、任务认领、网页抓取、上下文预算、单阶段 Markdown 骨架合成、任务恢复和父运行收敛机制。引用事实只聚合一次，URL 只分类一次，不建立平行分析流水线。

本主题同时提供骨架运行与结果查询 API，使调用方能够查看四类结果、评分明细、样本选择过程、抓取状态和骨架产物。

## 2. 当前事实与问题

当前骨架分析以 `normalized_domain × article_type_code` 为唯一组合维度，已具备：

- 按项目、时间窗口和 Top N 信源聚合引用 URL；
- 12 类文章类型分类；
- 每个组合独立 `geo_skeleton_task`；
- URL 优选、HTTP/Playwright 抓取、正文抽取和上下文预算；
- 单阶段生成 `guide_markdown`；`guide_json` 列只保留历史兼容，新结果保持 `NULL`；
- claim、lease、fencing、重投、reconciliation 和父运行终态收敛；
- Guide 通过 `skeleton_task_id` 关联任务，任务是业务身份事实源。

当前缺少：

- 跨信源的同类型共同结构；
- 信源内冠军文章及全局冠军文章的确定性评分；
- 单篇冠军文章专用的拆解语义；
- 运行历史、维度汇总、结果列表和结果详情查询 API。

## 3. 范围

### 3.1 纳入

- 四种骨架分析维度及任务身份；
- 单信源评分和多信源评分两套确定性算法；
- 多信源类型分析的平衡选样；
- 冠军文章近似并列抓取兜底；
- 综合归纳与单篇拆解两种合成语义；
- 评分、候选、选择结果和骨架结果持久化；
- 运行历史、运行详情、结果列表和结果详情 API；
- 数据库迁移、自动化测试和 GEO 生成域文档更新。

### 3.2 不纳入

- 不修改发布配置候选逻辑；
- 不修改文章生成上下文或文章生成 Prompt；
- 不定义四类骨架在文章生成阶段的优先级、融合或选择方式；
- 不新增前端页面；
- 不改变 12 类文章类型清单；
- 不删除或回填历史 `guide_json` 数据；
- 不重新计算或回填历史运行的评分与新维度结果；
- 不在自动化测试中访问真实网页或付费模型。

## 4. 术语与信源边界

### 4.1 信源

信源业务键继续使用 `ObservationCitation.normalized_domain`，为空时回退 `domain`；两者均为空的引用不参与分析。

域名规范化沿用监测域现有规则：

- 转为小写；
- 去除首部 `www.`；
- 去除末尾 `.`；
- 保留其他子域名；
- 不按注册根域、公司或品牌合并。

因此 `www.example.com` 与 `example.com` 是同一信源，`news.example.com` 与 `example.com` 是不同信源。`site_name` 仅用于展示，不参与身份判定。

### 4.2 统一分析范围

四种维度共用同一次运行冻结的：

- 项目与租户边界；
- 半开时间窗口 `[window_start, window_end)`；
- 按信源引用总次数排序得到的 Top N 信源集合；
- URL 去重和引用事实口径；
- 模型、抓取、上下文和 Prompt 版本参数。

默认 Top N 仍由现有配置控制。四种维度不得各自重新查询或扩大信源范围。

### 4.3 评分对象

URL 继续按规范化 URL 去重。一篇文章的引用统计来自窗口内：

- 已完成且未删除的 `MonitorRun`；
- `status=success` 且 `is_valid=true` 的 `Observation`；
- `is_citation=true` 的 `ObservationCitation`。

同一文章可以有多个引用记录，但每项覆盖数按对应业务主键去重。

## 5. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 采用统一扩展现有骨架任务的方案，不建立四套独立流水线 |
| D2 | 四种分析维度固定为 `source_type`、`cross_source_type`、`source_champion`、`global_champion` |
| D3 | 引用数据只聚合一次，URL 只分类一次；全部组合任务复用同一分类事实 |
| D4 | 两个冠军维度均不区分文章类型 |
| D5 | `global_champion` 使用二阶段选拔：每个信源先产生单信源原始冠军，再在原始冠军之间计算多信源评分 |
| D6 | 单信源与多信源使用不同评分公式、权重和参照范围，LLM 不参与评分 |
| D7 | 评分使用 Decimal，换算到 `0–100`，API 返回 decimal 字符串 |
| D8 | 冠军第一名抓取失败时，只允许采用与第一名分差不超过 5 分且总排名位于前 3 的候选 |
| D9 | 冠军兜底必须同时保存原始冠军和实际采用文章，不允许静默替换 |
| D10 | `cross_source_type` 使用“每信源保底、剩余名额竞争、单信源动态限额、近似标题去重”策略 |
| D11 | 四种维度共用现有 Top N 信源集合 |
| D12 | 综合维度输出共同结构；冠军维度输出单篇结构拆解；新产物均为单阶段 `guide_markdown` |
| D13 | 本主题只产出、存储和查询骨架，不接入文章生成 |
| D14 | 本主题提供后端查询 API，不实现前端页面 |

## 6. 评分契约

### 6.1 原始指标

对文章 `a`、所属信源 `d`，在本次运行窗口内统计：

| 符号 | 含义 |
| --- | --- |
| `C_a` | 文章引用记录总数 |
| `Q_a` | 引用文章的不同 `prompt_id` 数 |
| `P_a` | 引用文章的不同 `platform_code` 数 |
| `R_a` | 引用文章的不同 `MonitorRun.id` 数 |
| `C_d` | 信源全部文章引用记录总数 |
| `Q_d` | 引用信源的不同 `prompt_id` 数 |
| `P_d` | 引用信源的不同 `platform_code` 数 |
| `R_d` | 引用信源的不同 `MonitorRun.id` 数 |

项目窗口有效范围同时统计：

| 符号 | 含义 |
| --- | --- |
| `Q_project` | 有效 Observation 覆盖的不同 `prompt_id` 数 |
| `P_project` | 有效 Observation 覆盖的不同 `platform_code` 数 |
| `R_project` | 包含有效 Observation 的不同 `MonitorRun.id` 数 |

所有分母为零时，对应分项按 `0` 计算并记录原始分子、分母。正常被引文章的信源内分母应大于零；零分母保护不得制造异常或 NaN。

### 6.2 单信源综合评分

单信源评分用于每个信源内部的全部文章排名，不区分文章类型：

```text
source_score = 100 × (
    0.40 × C_a / C_d
  + 0.25 × Q_a / Q_d
  + 0.20 × P_a / P_d
  + 0.15 × R_a / R_d
)
```

含义：

- 40%：信源内引用占比；
- 25%：信源内问题覆盖率；
- 20%：信源内平台覆盖率；
- 15%：信源内跨监测批次稳定性。

每个信源按 `source_score` 降序选出原始冠军。

### 6.3 多信源综合评分

多信源评分只在每个信源的原始冠军之间计算。设冠军候选集合为 `W`：

```text
C_max      = max(C_w for w in W)
C_source_max = max(C_d for winner w belonging to source d)

global_score = 100 × (
    0.35 × C_w / C_max
  + 0.25 × Q_w / Q_project
  + 0.20 × P_w / P_project
  + 0.10 × R_w / R_project
  + 0.10 × C_d / C_source_max
)
```

含义：

- 35%：候选冠军中的项目级引用强度；
- 25%：项目有效问题覆盖率；
- 20%：项目有效 AI 平台覆盖率；
- 10%：项目跨监测批次稳定性；
- 10%：所属信源整体权威度。

`global_score` 只决定 `global_champion` 排名，不覆盖或修改 `source_score`。

### 6.4 精度、版本与同分排序

- 服务端计算使用 `Decimal`，禁止二进制浮点参与最终分数；
- 持久化总分保留至少 3 位小数；
- API 总分和分项分数使用 decimal 字符串；
- 评分版本固定记录为 `citation_score_v1`；
- 权重、分项分子、分母、分项得分和总分必须同时保存；
- 评分版本与权重冻结到 run/task 快照，历史运行不受后续规则调整影响。

总分相同时依次比较：

1. 原始引用次数降序；
2. 不同问题数降序；
3. 不同平台数降序；
4. 不同监测批次数降序；
5. `normalized_url` 字典序升序。

## 7. 四种分析维度

### 7.1 `source_type`

身份：`normalized_domain + article_type_code`。

- 延续当前行为；
- 只使用分类成功且属于该信源、该类型的 URL；
- URL 选择继续使用现有稳定排序、近似标题去重和 `select_k`；
- 抓取成功至少 1 篇即可进行综合合成；
- 单阶段 Markdown 归纳该信源、该类型的可复用标题、写法参数、H2/H3 结构、被引位置和避免项。

### 7.2 `cross_source_type`

身份：`article_type_code`，`normalized_domain=NULL`。

候选集合是 Top N 信源中分类成功且属于同一文章类型的 URL。只有至少 2 个信源存在候选时才创建任务。

选样流程：

1. 每个信源内按 `source_score` 及同分规则排序；
2. 每个信源先保留该类型下排名最高的 1 篇；
3. 剩余候选按 `source_score`、引用次数、问题覆盖数、平台覆盖数、批次覆盖数和 URL 稳定排序统一竞争；
4. 单个信源不得超过动态限额；
5. 完成近似标题去重；被去重或超过限额后从后续候选稳定回填；
6. 将最终样本交给抓取和上下文预算。

设该类型候选信源数为 `S`，现有冻结参数为 `select_k`：

```text
K_effective = max(select_k, S)
per_source_cap = max(ceil(K_effective / S), ceil(K_effective × 30%))
```

`K_effective` 至少容纳每信源 1 篇，最大额外成本仍受 Top N 信源数约束。动态限额不得超过 `K_effective`。

上下文预算淘汰时优先淘汰非保底样本；若必须淘汰保底样本，应按稳定低优先级顺序处理。最终进入 LLM 的正文必须至少来自 2 个不同信源，否则任务跳过，原因记为 `insufficient_sources_after_fetch_or_budget`。

单阶段 Markdown 只输出跨信源可复用的共同结构，不把单个站点特有栏目强行写成公共必选章节，同时说明共同特征、主要差异、适用边界和避免项。

### 7.3 `source_champion`

身份：`normalized_domain`，`article_type_code=NULL`。

- 候选是该信源在 Top N 快照中的全部文章，不区分分类结果和文章类型；
- 按 `source_score` 产生原始冠军；
- 任务快照冻结原始排名及允许抓取的近似并列候选；
- 合成只分析最终成功抓取的一篇文章；
- 不输出“多篇文章共同特征”，改为单篇标题、开头、H2/H3、段落、证据、数据和被引位置拆解。

### 7.4 `global_champion`

身份：全局唯一，`normalized_domain=NULL`、`article_type_code=NULL`。

二阶段选拔：

1. 每个 Top N 信源先按 `source_score` 产生一个原始冠军；
2. 各信源原始冠军组成集合 `W`；
3. 对 `W` 计算 `global_score`；
4. 按多信源评分和同分规则产生全局原始冠军；
5. 按冠军兜底规则抓取并分析最终采用的一篇文章。

只有至少 2 个信源具有原始冠军时才创建任务。全局候选固定为各信源原始冠军；某个 `source_champion` 任务实际采用的信源内兜底文章不会替换该信源进入全局评分的原始冠军。

## 8. 冠军近似并列兜底

`source_champion` 和 `global_champion` 使用相同执行规则：

1. 原始冠军始终是评分第一名；
2. 首先抓取原始冠军；
3. 原始冠军失败时，只继续尝试同时满足以下条件的候选：
   - 排名不超过第 3；
   - 与原始冠军总分差值小于或等于 5.000 分；
4. 按排名顺序逐篇尝试，首篇抓取成功文章成为实际采用文章；
5. 总计最多尝试排名前 3 的文章，不扩展到第 4 名；
6. 没有可用近似候选时结果记为 `skipped`，不得采用分差超过阈值的文章。

成功或跳过都必须记录：

- `original_champion`；
- `selected_article`，无成功时为 `null`；
- `fallback_rank`；
- `score_gap`；
- `selection_reason`：`top_ranked`、`near_top_fallback` 或 `no_eligible_fallback`；
- 每次抓取尝试及失败原因。

兜底阈值、最大排名和选择算法版本冻结在 run/task 快照中。本主题固定为 5 分和前 3 名，不新增运行时环境变量。

## 9. 任务与数据流

### 9.1 Stage A：统一引用快照

Stage A 继续同步完成：

- 冻结窗口、Top N 和运行参数；
- 聚合 Top N 信源及 URL；
- 为每个 URL 聚合引用次数、平台分布、引用片段、问题覆盖数和批次覆盖数；
- 计算并冻结单信源评分所需的信源分母；
- 创建每信源一个 classification task；
- 首轮分发 classification task。

Stage A 不调用 LLM，不创建四类 combo task。

### 9.2 Stage B：URL 分类一次

- 每个 URL 继续只产生一行 `SkeletonUrlClassification`；
- 历史成功分类复用逻辑保持不变；
- 分类成功写入文章类型；
- 分类失败写入 `article_type_code=NULL`；
- 分类失败 URL 不进入两个类型维度，但保留引用统计和单信源评分，可进入冠军维度。

### 9.3 分类完成屏障与组合清单

所有 classification task 进入终态后，服务端幂等创建完整 combo 清单：

- 全部可用 `source_type` 任务；
- 至少包含两个信源的 `cross_source_type` 任务；
- 每个有效 Top N 信源一个 `source_champion` 任务；
- 至少有两个信源冠军时一个 `global_champion` 任务。

组合清单创建采用短事务和数据库唯一索引防重。LLM、HTTP 和消息发送不位于该事务内。清单提交后继续沿用 send-then-confirm 分发和 reconciliation 补投。

父运行的 `combo_total` 以完整清单为准，分类未全部终态前不得提前 finalize。组合不适用时不创建任务，不把“只有一个信源”计为失败或 skipped。

### 9.4 Stage C：统一 combo 执行器

combo Worker 按 `analysis_dimension` 分派纯程序准备逻辑，随后复用：

- task claim、lease 与 fencing；
- Tiered URL Fetcher 与 SSRF 防护；
- 正文抽取与抓取台账；
- 上下文预算；
- Markdown 纯文本单阶段合成及空输出重试；
- Guide 持久化和父运行计数。

合成模式分为：

| 模式 | 适用维度 | 语义 |
| --- | --- | --- |
| `composite` | `source_type`、`cross_source_type` | 从多篇正文归纳共同结构与差异 |
| `single_article` | `source_champion`、`global_champion` | 对最终采用的一篇正文做结构拆解 |

新运行统一使用当前骨架合成 Prompt 版本；新结果不生成 `guide_json`，历史 `guide_json` 数据保持不变。

### 9.5 Stage D：终态收敛

- 单个组合失败或跳过不阻断其他维度；
- 全部成功且无分类失败时 run 为 `succeeded`；
- 至少一个组合成功但存在分类失败、组合 skipped 或 failed 时为 `partial_success`；
- 无任何组合成功时为 `failed`；
- 无引用时保持现有空结果 `succeeded` 行为；
- reconciliation 必须按全部四类 combo 统一统计，不按维度建立平行收敛器。

## 10. 持久化设计

### 10.1 `geo_skeleton_url_classification`

新增字段：

| 字段 | 类型建议 | 说明 |
| --- | --- | --- |
| `prompt_coverage_count` | integer, nullable | 不同 `prompt_id` 数；历史行为空 |
| `run_coverage_count` | integer, nullable | 不同监测 Run 数；历史行为空 |
| `source_score` | numeric, nullable | `0–100` 单信源总分；历史行为空 |
| `source_score_breakdown` | JSON, nullable | 版本、权重、分子、分母、分项分数和总分 |

平台覆盖数由现有 `ai_platform_counts` 的有效键数量得到；引用次数继续使用现有 `citation_count`。

### 10.2 `geo_skeleton_task`

新增 `analysis_dimension`：

- classification task 为 `NULL`；
- combo task 必须为四种维度之一；
- 历史 combo task 回填 `source_type`。

`normalized_domain` 改为可空，并建立维度条件约束：

| kind / dimension | domain | type |
| --- | --- | --- |
| `classification / NULL` | 非空 | 空 |
| `combo / source_type` | 非空 | 非空 |
| `combo / cross_source_type` | 空 | 非空 |
| `combo / source_champion` | 非空 | 空 |
| `combo / global_champion` | 空 | 空 |

用四个 partial unique index 保证各维度业务唯一性。增加 `(run_id, kind, analysis_dimension, status, id)` 查询索引。

`input_snapshot` 冻结：

- 分析维度与选择策略版本；
- 候选 URL、排名和原始指标；
- 单信源或多信源评分完整 breakdown；
- Top N、`select_k`、动态限额和去重结果；
- 入选、淘汰及淘汰原因；
- 冠军分差阈值和最大尝试排名。

任务进入分发后不得重新计算或改写候选排名。

### 10.3 `geo_skeleton_article_guide`

新增 `selection_summary` JSON，保存：

- 原始冠军；
- 实际采用文章；
- fallback rank、score gap、selection reason；
- 冠军候选抓取尝试摘要。

非冠军维度允许为 `NULL`。Guide 不冗余 `analysis_dimension`，查询时继续从 task JOIN 投影，保持任务为业务身份事实源。

### 10.4 `geo_skeleton_analysis_run`

不新增四套固定计数列。四类任务的 total、pending、running、succeeded、skipped 和 failed 由 task/guide 按维度聚合。

run.params 新增冻结项：

- `score_version` 与两套权重；
- `selection_policy_version`；
- `champion_fallback_max_gap=5`；
- `champion_fallback_max_rank=3`；
- 多信源动态限额规则版本；
- 各维度 Prompt 版本。

### 10.5 迁移与历史数据

- 新增 Alembic migration；
- 历史 combo task 的 `analysis_dimension` 回填为 `source_type`；
- 历史 classification task 的维度保持 `NULL`；
- 替换旧 combo domain/type CheckConstraint 和唯一索引；
- 放宽 task `normalized_domain` nullable；
- 历史 URL 不补算覆盖数和评分；
- 历史 Guide 不补 `selection_summary`；
- 不修改历史 `guide_json`、`guide_markdown` 或文章生成消费行为。

## 11. 查询 API

### 11.1 运行历史

```http
GET /api/geo-generate/projects/{project_id}/skeleton-analysis-runs
```

查询参数：`page`、`page_size`、可选 `status`。

返回分页 `items/total/page/page_size`。每项包含现有 run 字段和四种维度的任务数量摘要。

### 11.2 运行详情

```http
GET /api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}
```

返回：

- run 基本信息、冻结窗口和参数；
- 分类计数；
- 父 combo 计数；
- 四种维度各自的任务状态聚合；
- 不适用维度的任务数为 0，不伪造 skipped 任务。

### 11.3 结果列表

```http
GET /api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}/results
```

支持：

- `analysis_dimension`；
- `status`；
- `normalized_domain`；
- `article_type_code`；
- `page`、`page_size`。

列表摘要包含：

- task id、维度、状态；
- 信源和文章类型；
- 样本数与引用次数；
- 原始冠军摘要；
- 实际采用文章摘要；
- 是否发生兜底；
- 是否已有 `guide_json` / `guide_markdown`。

列表不返回完整 Markdown、大体积候选快照或正文。

### 11.4 结果详情

```http
GET /api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}/results/{task_id}
```

返回：

- task 身份、状态、错误摘要和执行时间；
- 全部候选、排名、入选/淘汰原因；
- 评分版本、总分、分项、分子、分母和权重；
- 多信源保底、竞争、动态限额和标题去重结果；
- 原始冠军、实际采用文章、分差与兜底原因；
- 抓取总数、成功数、方式和失败原因；
- LLM 实际输入 URL id；
- `guide_json`、`guide_markdown`、模型和 Prompt 版本。

API 不返回抓取到的网页正文全文。

### 11.5 通用语义

- 运行中允许查询；已完成任务返回产物，未完成任务返回当前状态；
- 查询 API 使用统一的“有效结果状态”：task 为 `pending/running/failed` 时直接映射；task 为 `succeeded` 且 guide 为 `succeeded/skipped` 时分别映射为 `succeeded/skipped`；
- `status` 筛选和四维状态聚合均使用有效结果状态，不把 task 的执行成功误报为骨架生成成功；
- `succeeded` task 缺少 guide 属于完整性异常，reconciliation 必须告警，查询详情返回任务事实和完整性错误，不伪造成功结果；
- project、run、task 不存在、软删、跨项目或跨租户统一返回 `40400`；
- run 必须属于 path 中 project；task 必须属于 path 中 run；
- 普通响应继续使用 `{code,message,data}`；
- 分页继续使用 `items/total/page/page_size`；
- decimal 使用字符串；
- 不新增仅因 run 尚未完成而产生的 409 错误。

## 12. 错误与跳过语义

| 场景 | 行为 |
| --- | --- |
| URL 分类失败 | 类型维度排除该 URL；冠军维度继续使用其引用统计 |
| 某类型只有一个候选信源 | 不创建 `cross_source_type` task |
| Top N 只有一个有效信源 | 不创建 `global_champion` task |
| `source_type` 全部正文抓取失败 | skipped / `all_urls_fetch_failed` |
| `cross_source_type` 最终可用正文不足两个信源 | skipped / `insufficient_sources_after_fetch_or_budget` |
| 冠军第一名失败且无近似候选成功 | skipped / `champion_fetch_failed` |
| Markdown 单阶段最终为空 | skipped / `invalid_output` |
| LLM 或未捕获执行错误 | 沿用现有 failed/skipped 映射和错误摘要 |
| 单个维度失败 | 其他任务继续，父 run 可为 `partial_success` |

网页正文仍是不可信输入，不得改变任务维度、候选范围、评分、工具白名单或输出契约。

## 13. 并发、幂等与恢复

- 分类完成屏障由数据库终态计数判定；
- 组合清单生成必须可由 classification callback 和 reconciliation 重复调用；
- partial unique index 是重复创建任务的最终防线；
- task claim、attempt fencing 和 lease 语义保持不变；
- expired task 按现有规则重置或终结；
- 评分与候选排序仅在清单创建前计算一次，写入快照后不可漂移；
- send 失败不回滚已提交任务，由 reconciliation 补投；
- LLM、HTTP、Playwright 和消息发送均不得位于数据库长事务中；
- reconciliation 完整性检查扩展到四种维度的身份约束和 guide/task 关联。

## 14. Prompt 与输出契约

### 14.1 综合模式

适用于 `source_type` 和 `cross_source_type`：

- Markdown 中的标题、写法参数和 H2/H3 必须是样本共同结构的可复用模式；
- Markdown 覆盖共同特征、来源差异、被引位置、实体和数据、时效性、问答适配及避免项；
- 不把相关性陈述为已证明的引用因果关系。

### 14.2 单篇拆解模式

适用于 `source_champion` 和 `global_champion`：

- Markdown 输出该篇文章抽象后的标题、写法参数与 H2/H3 模板；
- 不复制样本专有事实、标题或实体为固定模板；
- Markdown 按单篇文章描述标题、开头、层级、段落、列表/表格、证据、数据、引用位置和可复用写法；
- 禁止使用“多篇共同特征”等与单样本不符的措辞。

两种模式都不保存网页正文，继续保存最终 `llm_input_url_ids`。

## 15. 测试要求

### 15.1 评分

- 单信源公式、权重和参照范围；
- 多信源公式、二阶段候选和信源权威度；
- Decimal 精度与 API 字符串；
- 零分母保护；
- 总分同分的完整稳定排序；
- 同一快照重复计算结果一致。

### 15.2 选择

- source champion 原始冠军；
- global champion 只使用各信源原始冠军；
- 分差恰好 5 分允许兜底，超过 5 分拒绝；
- 排名第 3 允许，排名第 4 拒绝；
- 原始冠军成功时不抓取兜底候选；
- 多信源类型每信源保底；
- 动态限额在 2、5、20 个信源下符合公式；
- 近似标题去重后稳定回填；
- 预算淘汰后仍至少保留两个可用信源。

### 15.3 任务与迁移

- 四种 combo 身份 CheckConstraint；
- 四种 partial unique index 防重；
- 历史 combo 回填 `source_type`；
- 分类完成前不创建 combo manifest；
- 分类完成后重复 ensure 不重复任务；
- 分类失败 URL 仍可进入冠军候选；
- claim、lease、fencing、重投和 reconciliation 回归。

### 15.4 合成

- 两个综合维度使用 composite Prompt；
- 两个冠军维度使用 single-article Prompt；
- 两种模式均产出非空 `guide_markdown`，新结果 `guide_json` 保持 `NULL`；
- 单篇 Prompt 不要求共同特征；
- 既有 transport retry 和 Markdown 空输出处理不回归。

### 15.5 API

- 运行列表与详情；
- 四维状态聚合；
- 结果分页与筛选；
- 结果详情评分、样本、抓取与骨架字段；
- 运行中查询；
- project/run/task 三级归属；
- 跨租户统一 `40400`；
- 大体积 Markdown 不进入列表响应。

### 15.6 端到端与回归

- SQLite + Fake LLM + mock HTTP 覆盖四种维度；
- 一个 URL 分类失败但冠军成功；
- 跨信源部分抓取失败后仍成功；
- 冠军近似并列兜底成功和失败；
- 父 run 的 succeeded、partial_success、failed；
- 现有发布配置候选和文章生成测试保持不变；
- 不访问真实网页、真实浏览器外网或付费模型。

## 16. 文档影响

实施完成时必须：

- 将本 SPEC 状态改为“已实施”；
- 在同目录维护 `PLAN.md` 并回写实际执行状态；
- 更新 `docs/geo-generate/FEATURE_CHANGES.md`；
- 更新 `docs/geo-generate/API接口文档.md`，删除“无骨架 run 查询 API”的旧事实并补充四个查询接口；
- 在原骨架分析 SPEC 增加本主题的覆盖说明；
- 检查目录命名、SPEC/PLAN 配对和内部链接。

## 17. 验收标准

1. 一次运行只聚合一次引用事实、只分类一次 URL。
2. 同一运行能够产生四种维度的任务和结果，且身份无重复。
3. 两套评分完全由确定性事实计算，公式、明细和版本可审计。
4. 单信源冠军和全局冠军均不区分文章类型。
5. 全局冠军严格从各信源原始冠军中二阶段选出。
6. 冠军只允许在 5 分内、排名前 3 的候选中抓取兜底，并保存原始与实际选择。
7. 多信源类型分析兼顾每信源代表性和高分文章，不被单一大站完全占据。
8. 多信源类型最终输入不足两个信源时不伪装为跨信源成功结果。
9. 综合维度与单篇维度使用正确合成语义，均产出 `guide_markdown`，且新结果不生成 `guide_json`。
10. 运行历史、运行详情、结果列表和结果详情 API 可查询运行中与终态数据。
11. 历史 combo 正确回填为 `source_type`，历史骨架和文章生成行为不变。
12. 专项测试、生成域回归、迁移 SQL 检查、文档检查和 CodeGraph 同步通过。

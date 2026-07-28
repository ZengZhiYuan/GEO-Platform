# 全部提及品牌排名与问题筛选

**分支：** `feat-dev/wzx-all-mentioned-brand-ranking`

**关联 spec：** `docs/superpowers/specs/2026-07-28-all-mentioned-brand-ranking-design.md`

**关联计划：** `docs/superpowers/plans/2026-07-28-all-mentioned-brand-ranking.md`

**关联历史 change-note：** `brand-directed-prompt-metric-filter.md`（提供 `ProviderAnswerScope.ORGANIC_BRAND` 自然样本池与 `contains_brand` 快照基础）、`competitor-analysis-global-rank-endpoint-split.md`（本接口的拆分历史）、`competitor-analysis-average-rank-scope-and-trend-removal.md`

## 背景

`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness` 原本以 `effective_rank` 为排名事实聚合全品牌综合排名分页榜，品牌可能来自 `allRankings`、`competitorRankings` 或目标品牌 `mentionPosition`，并为未观察到的已配置品牌补零分桶。

新页面「全部提及品牌」要求严格只展示 `allRankings` 实际出现过的全部品牌，并支持按时间、平台和一个或多个 Prompt 筛选。本次变更新该接口的业务语义与响应契约，使其聚合结构化 `geo_answer_provider_brand_ranking` 事实表，**不在请求路径读取或解析 `Answer.raw_response_json`**。

## 接口变化

### URL

不变（兼容前缀不变）：

```http
GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness
GET /api/v1/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness
```

**URL 不变，但响应契约发生变更**（属明确契约变更，仓库内调用方需一次性适配，不提供旧结构模拟或静默兼容）。

### Query 参数

| 参数 | 类型 | 约束与语义 |
| --- | --- | --- |
| `run_id` | integer | `ge=1`；显式指定单 Run，必须归属当前项目 |
| `prompt_ids` | integer[] | **新增**；每项 `ge=1`；重复 Query 参数（`prompt_ids=1&prompt_ids=2`）；多个 Prompt 取并集；不传表示数据范围内全部 Prompt |
| `platform_codes` | string[] | 重复 Query 参数；多个平台取并集 |
| `start_at` / `end_at` | datetime | ISO 8601；沿用 metric scope 时间语义 |
| `page` / `page_size` | integer | 默认 `1` / `20`；`page_size le=200` |

- `prompt_ids` 在进入缓存键和查询前按整数去重、升序排列；重复与乱序得到相同响应与缓存身份。
- 每项 `ge=1` 由 FastAPI/Pydantic 校验：非法值（`prompt_ids=0`、非整数）返回业务码 `422`（本应用统一响应约定：HTTP 200 + `code=422`，与既有参数校验错误一致）。
- 每个 Prompt 必须未软删除、属于当前项目、属于 metric scope 锚点 Run 的 `prompt_set_id`；任一不满足返回业务码 `40400`，不静默忽略。

### 响应字段

`data` 顶层：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 当前页品牌行；全量聚合、分配排名后再分页 |
| `valid_answer_count` | integer | **新增**；当前筛选范围内进入自然品牌指标样本池的有效回答总数（独立统计，不连接品牌排名事实） |
| `total` | integer | 至少出现在一条 `allRankings` 中的品牌身份总数 |
| `page` / `page_size` | integer | 当前页码 / 每页数量 |
| `cohort_size` | integer | 排名品牌池大小，等于 `total` |
| `ranking_scope` | string | **变更**；固定为 `all_rankings`（原 `all_observed` / `configured`） |
| `data_scope` | object | 实际 Run 选择、时间、时区、Prompt 集版本和采集来源 |

`items[]`（**最终 10 个字段**）：

| 字段 | 类型 | 可空 | 说明 |
| --- | --- | --- | --- |
| `mention_rank` | integer | 否 | **新增**；按提及回答数计算的提及排名 |
| `brand_id` | integer | 是 | 匹配到 `geo_brand` 时返回 ID；未知品牌为 `null` |
| `brand_name` | string | 否 | 品牌展示名称 |
| `is_target` | boolean | 否 | 是否为当前项目本品牌（基于当前 active 配置） |
| `is_followed_competitor` | boolean | 否 | **新增**；是否为当前项目当前关注竞品 |
| `mention_answer_count` | integer | 否 | **新增**；`allRankings` 包含该品牌的去重有效回答数 |
| `mention_rate` | decimal string | 是 | **新增**；`mention_answer_count / valid_answer_count`（4 位小数） |
| `average_rank` | decimal string | 是 | 品牌 `all_rank` 的平均值（1 位小数） |
| `rank_score` | decimal string | 是 | 覆盖率校正后的指数排名竞争力得分（6 位小数） |
| `comprehensive_rank` | integer | 是 | 当前筛选范围内的综合名次 |

**删除的旧字段**（不再返回）：`provider_brand_name`、`brand_key`、`is_configured`、`rank_observation_count`、`rank_coverage_rate`。**不新增** `brand_role`。

## 计算口径

- **严格 `allRankings + all_rank`**：品牌事实必须满足 `is_deleted=false AND in_all_rankings=true AND all_rank IS NOT NULL`。不再使用 `effective_rank`（其可能来自 `competitorRankings` 或 `mentionPosition`）。仅存在于 `competitorRankings` 或 `mentionPosition` 的品牌不进入榜单。
- **自然样本池**：`mention_answer_count`、`mention_rate`、`average_rank`、`rank_score`、`mention_rank`、`comprehensive_rank` 共用同一有效 Answer scope，即 `ProviderAnswerScope.ORGANIC_BRAND`（排除 `QueryTask.request_json.contains_brand=true` 的品牌导向回答）。
- **`valid_answer_count` 独立统计**：从 Answer × QueryTask 计数，不连接品牌排名事实；没有任何 `allRankings` 的有效回答仍计入分母。
- **品牌身份合并**：配置品牌按 `brand_id`（同一 Answer 内多 Provider 别名映射同一 `brand_id` 时按 `(answer_id, brand_id)` 去重并取最小 `all_rank`）；未知品牌按 `normalized_brand_name`。内部身份键不向前端暴露。
- **未观察配置品牌不补零分行**：仅返回筛选范围内至少出现一次的品牌。
- **品牌角色**：`is_target` / `is_followed_competitor` 基于查询时当前 `geo_brand`（`status=active AND is_deleted=false`）的 `brand_type` 计算；历史 Provider 行的 `is_target` 不作为 UI 标签事实。
- **提及排名**：只按 `mention_answer_count` 分配 competition ranking（相同提及数共享名次，如 `1,1,3`）；同名次稳定展示顺序依次用 `average_rank` 非空且较小优先、内部身份键升序。**分页后 `mention_rank` 不重新编号**。
- **综合排名**：沿用现有 `metric_sort_key`（`rank_score` 高 → `mention_rate` 高 → `mention_answer_count` 多 → `average_rank` 低）。

## 数据源与性能

- 请求路径**不读取、不解析** `Answer.raw_response_json`；只聚合结构化 `geo_answer_provider_brand_ranking` 事实表。
- 复杂度为 `O(筛选范围内 AnswerProviderBrandRanking 行数)`；分页只发生在全量聚合与排名之后，不能通过 `LIMIT page_size` 提前终止。
- **无默认 migration**：本次未新增表、字段或索引。优先利用现有索引（`geo_query_task(run_id, prompt_id, platform_code)`、`geo_answer_provider_brand_ranking(answer_id, effective_rank)`、`(brand_id, answer_id)`、`(normalized_brand_name, answer_id)`、`(answer_id, normalized_brand_name)` 唯一约束）。
- **PostgreSQL 查询计划验证（`EXPLAIN ANALYZE`）待验收环境执行**：需在本地或明确授权的验收 PostgreSQL 上覆盖「默认 latest Run / 30 天 daily-latest / 30 天+单 Prompt+单平台 / 30 天+多 Prompt+多平台」四类场景。若查询计划可接受，不新增索引；若出现与数据规模不相称的全表扫描，停止并单独设计 `answer_id` 开头的 `allRankings` 部分索引及 Alembic migration，不在代码中增加查询降级。

## 缓存影响

- 继续使用 `cache_aside_get_or_build`，缓存键包含 `page`、`page_size`、`platform_codes`（去重排序）、`prompt_ids`（去重排序）；时间范围与 Run 选择继续通过 `AnalysisScope.selection_fingerprint` 进入 revision。
- **无 `prompt_ids`、无平台过滤、默认第一页与默认页大小**：cache 参数仍为 `{page, page_size}`，等于 canonical 配置，继续命中标准近 7/30 天 canonical cache。
- **任意 `prompt_ids` 或平台过滤**：cache 参数不再等于 canonical，绕过 canonical cache，直接查询数据库。
- 已更新 canonical 参数判断，避免 `prompt_ids=[]` 与「参数缺失」形成错误缓存键或意外绕过。
- Redis miss/故障回源数据库，响应结构与口径不变。

## 历史数据与发布影响

- **历史覆盖审计与 dry-run 待验收环境执行**：需在本地或明确授权的验收数据库执行
  `backend/scripts/backfill_provider_brand_rankings.py --dry-run --batch-size 200`，确认「存在 `raw_response_json.allRankings` 但缺失对应 `in_all_rankings=true` 结构化行」的缺口范围。若 `no_recoverable_data > 0` 或存在需写入的历史 Answer，不执行正式回填，先记录项目/Run 范围并取得用户对数据写入的明确确认。
- 采集阶段已把 Provider 排名结构化写入 `geo_answer_provider_brand_ranking`；本次变更只改查询聚合，不改采集协议。
- 未知品牌继续作为 Provider 品牌事实展示，**不自动写入 `geo_brand`**。
- README、采集生命周期、部署与 `.env.example` 预计不受影响。

## 测试

新增/更新覆盖（`backend/tests/geo_monitoring/`）：

- `analysis/test_comprehensive_rankings.py`：`include_unobserved_configured` 开关与 `order_by_mention_count` 提及名次纯函数。
- `test_provider_brand_rankings_api.py`：`prompt_ids` 过滤、严格 `allRankings` 排除（`competitorRankings` / `mentionPosition` / 未观察配置品牌）、品牌导向 Prompt 不进分子与分母、独立分母。
- `test_competitor_analysis_api.py`：新 schema 契约、Prompt 归属校验（跨项目/非锚点 PromptSet → `40400`）、品牌角色（target/competitor/candidate/disabled/软删除/未知）、Prompt 多选并集、时间+平台+Prompt 组合、daily-latest 多 Run 合并 + Prompt 过滤、别名 `(answer_id, brand_id)` 去重 + `MIN(all_rank)`、`mention_rank` 与 `comprehensive_rank` 差异 + 分页不重编号、空数据变体（含有效回答但无 `allRankings` 保留真实 `valid_answer_count`）。
- `test_analytics_cache.py`：`prompt_ids` 缓存隔离、`competitor_global_rank` cache-aside 走 scope builder。

回归基线（本分支工作树）：
- `backend/tests/geo_monitoring`：1267 passed, 1 skipped。
- 其余后端目录：107 passed；`backend/tests/scripts/test_audit_period_fact_coverage.py::test_legal_zero_results_are_complete_not_missing` 失败，经在 base commit `5338445` 上单独验证为**预先存在失败**，与本计划无关。
- `/provider-brand-rankings`（`ALL_VALID + effective_rank`）原始诊断口径不变；Dashboard、趋势、分析 Worker 综合排名快照不变。

## 集成阶段待同步

- 本功能分支**未修改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（功能分支策略）；`test` 或指定集成分支依据本 change-note 同步两份总文档。
- 集成时需在 `docs/change-notes/_integration-log.md` 记录同步结果。

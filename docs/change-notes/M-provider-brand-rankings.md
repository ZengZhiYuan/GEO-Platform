# 模力指数第三方品牌排名结构化存储与排名指标切换

## 背景

此前 `collection_source=molizhishu` 运行的对外排名指标（`average_rank` / `average_mention_rank`、Top1 / Top3 / Top10、竞品分析目标平均排名与 Top1 等）基于本地文本匹配的 `AnswerBrandResult.first_position` 相对排名计算；provider 返回的 `mentionPosition` / `competitorRankings` / `allRankings` 只写入 `raw_response_json` 与 `context_json.provider_*`（任务书 §3.3 决策 **D6**）。

本次任务将模力指数运行的对外排名口径**切换为第三方排名**，并把 provider 排名结构化落库，覆盖 D6 关于 rankings 的旧口径。

> **决策变更：** D6「品牌指标以本地计算为准，provider rankings 只写入 raw/context_json」中**rankings 部分**被本任务取代。`mentionContext`、`sentiment` 等其它 provider 字段行为不变；`context_json.provider_*` 与 `raw_response_json` 保留用于审计与兼容。

## 数据库与模型变化

迁移 `geo_monitoring_0021`（`down_revision = geo_monitoring_0020`）新增表 `geo_answer_provider_brand_ranking`（ORM `AnswerProviderBrandRanking`）。每行表示「一个 Answer 中一个品牌的一次第三方排名观测」。

字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `answer_id` | bigint, not null, FK `geo_answer.id` ON DELETE CASCADE | 所属回答 |
| `provider_name` | varchar(64), not null | 当前固定 `molizhishu` |
| `brand_id` | bigint, nullable, FK `geo_brand.id` ON DELETE SET NULL | 精确匹配到的本地品牌；未知品牌为 null |
| `provider_brand_name` | varchar(255), not null | provider 原始品牌名 |
| `normalized_brand_name` | varchar(255), not null | 标准化品牌键（NFKC + 折叠空白 + strip + casefold） |
| `is_target` / `in_competitor_rankings` / `in_all_rankings` | boolean, not null | 来源归属标记 |
| `mention_position` / `competitor_rank` / `all_rank` | integer, nullable | 三个来源原始名次（> 0） |
| `effective_rank` | integer, nullable | 合并后对外排名 |
| `effective_rank_source` | varchar(32), nullable | `all_rankings` / `mention_position` / `competitor_rankings` |
| `rank_conflict` | boolean, not null | 多来源非空名次不一致时为 true |
| `normalization_version` | integer, not null, 默认 1 | 名称标准化版本 |
| `BaseModel` 公共字段 | — | `id` / `created_at` / `updated_at` / `deleted_at` / `is_deleted` / 租户审计 |

约束与索引：

- `UNIQUE(answer_id, normalized_brand_name)`：同一回答同一标准化品牌名只一行。
- CHECK：每个非空 rank `> 0`、`normalization_version > 0`、`effective_rank_source` 仅限三个枚举值或 null。
- 部分唯一索引 `uq_geo_answer_provider_brand_ranking_one_target`：每个 Answer 至多一条 `is_target=true`（PostgreSQL / SQLite 兼容）。
- 复合索引：`(answer_id, effective_rank)`、`(brand_id, answer_id)`、`(normalized_brand_name, answer_id)`、`(answer_id, is_target)`。

`Answer` ORM 新增 `provider_brand_rankings` 关系（`cascade="all, delete-orphan"`）。

## 排名归一化与合并（`analysis/provider_rankings.py`）

- `normalize_provider_brand_name`：Unicode NFKC → 连续空白折叠为单空格 → strip → casefold。
- 品牌身份映射：对 `Brand.brand_name` 与**启用** `BrandAlias.alias_name` 标准化后**精确**匹配；**禁止** `contains` / `context` 模糊身份映射；未匹配 `brand_id=null`，**不**自动创建 `candidate` / `competitor` Brand。
- 同一回答中标准化名称相同的 `allRankings` / `competitorRankings` 合并为一行。

有效排名优先级：

```text
effective_rank =
    all_rank
    ?? 目标品牌的 mention_position   # 仅目标品牌适用
    ?? competitor_rank
```

- `allRankings` 是横向对比首选口径；目标品牌未出现在 `allRankings` 时回退 `mentionPosition`；竞品未出现时回退 `competitorRankings[].rank`。
- 多来源给出不同非空名次时，保留三个原始字段，`effective_rank` 仍按上述优先级产生，`rank_conflict=true`。
- 非正整数、bool、空名称与非法结构不写为有效排名。
- `allRankings` 完整保存，**不再**沿用 `_MAX_PROVIDER_RANKINGS=20` 截断（context_json 历史仍最多 20 条）；对外列表用分页控制。
- 每个成功落库的模力指数 Answer 都创建目标品牌排名行，即使 `mentionPosition` 与 `effective_rank` 为 null（表达「有效回答中目标品牌未进入排名」）。

## 采集与幂等

`PlatformAnswer` 新增结构化字段 `provider_ranking: ProviderRankingPayload | None`；`MolizhishuAdapter.query` 与 `platform_answer_from_molizhishu_result` 均填充，采集服务**不**依赖 `raw_response_json` 写排名。

`collection.py::_persist_provider_brand_rankings` 在写 Answer / Citation / AnswerBrandResult 的同一事务内写排名明细。所有写入路径（普通轮询、ProviderBatch、callback、final sweep / 晚到结果恢复、唯一约束冲突恢复、重复 callback / 轮询）统一经 `_write_platform_answer_to_session` 单一入口，受 `uq_geo_answer_task` 唯一约束保护，**不**产生重复排名行。

## 排名指标切换

对 `collection_source=molizhishu` 运行：

- `average_rank` / `average_mention_rank` = 目标品牌所有非空 `effective_rank` 的算术平均；`effective_rank=null` 不进分母。
- Top1 / Top3 / Top10 = 目标品牌 `effective_rank <= N` 的有效回答数 / 全部有效回答数；目标品牌未提及或 `effective_rank=null` 的有效回答进入分母、不进分子；分母为 0 返回 `null`。
- 跨平台聚合按原始 `effective_rank` 观测重算，**不**平均「平台平均排名」。

统一排名读取函数 `metrics.resolve_brand_rank(answer, brand_id)`：`rank_source=molizhishu` 返回该品牌 `effective_rank`，否则返回本地 `first_position` 相对排名。已切换的消费者：

- `analysis/metrics.py`（`compute_brand_rank_rate` / TopN）、`analysis/brands.py`（`compute_average_mention_rank` 等）、`analysis/competitors.py`（`compute_prompt_competitiveness_rows`）。
- `agents/nodes.py` 分析链（`load_run_data` 注入 `rank_source`，序列化 / 反序列化保留 `effective_rank`）。
- `services/competitor_analysis.py`、`services/dashboard.py`、`services/conversations.py` 的回答重算路径。

禁止行为（已实现）：

- 模力指数排名缺失时**不**回退 `AnswerBrandResult.first_position`。
- **不**把本地字符位置直接当第三方排名。
- **不**把未知品牌的 `null brand_id` 当无效数据过滤掉。
- 非 `molizhishu` 运行保持本地 `first_position` 相对排名口径，官方采集测试不变。

> 说明：本次仅切换**排名**类指标。`brand_visibility` / 提及率仍基于本地 `AnswerBrandResult.is_mentioned`，不在本任务切换范围。

## 未知品牌展示、筛选与统计

新增专用接口（`api/provider_brand_analysis.py`，已注册 router）：

- `GET /api/geo-monitoring/projects/{project_id}/provider-brand-rankings`：排名榜，含 allRankings 中的未知品牌。
  - 项字段：`brand_id`（可空）、`provider_brand_name`、`brand_key`（标准化名）、`is_configured`、`is_target`、`average_rank`、`top1_rate` / `top3_rate` / `top10_rate`、`observation_count`。
  - 过滤：`run_id`（默认取最近模力指数运行）、`platform_codes`、`start_at` / `end_at`、`brand_key`（标准化键精确）、`keyword`（provider 品牌名模糊）；`page` / `page_size` 分页，禁止无限制返回。
  - 响应含 `rank_source`（`molizhishu` / `local`）；非 molizhishu 运行返回空列表 + `rank_source=local`。
- `GET /api/geo-monitoring/projects/{project_id}/provider-brand-rankings/trends`：Provider 原始排名诊断接口，按 Run 聚合指定 `brand_key` 的平均排名；每个 Run 的 `average_rank` 直接取原始 `effective_rank`，支持 `platform_codes` / 时间范围过滤。业务指标趋势（含综合排名）统一使用 `/projects/{project_id}/trends`。
  - 入参：`brand_key`（必填）、`run_id`（可选，按该 run 的 `prompt_set_version` 锚定趋势；缺省取最新模力指数运行）、`platform_codes`、`start_at` / `end_at`。
  - 响应：`brand_key`、`rank_source`、`prompt_set_version`（采用的版本）、`series[]`（`run_id` / `run_no` / `average_rank` / `observation_count`，仅含该版本且该品牌有观测的模力指数 run）。
  - 缺省 run 与榜单一致，均限定 `collection_source=molizhishu`：项目最新 Run 为官方采集时不会误判 `rank_source=local` 与空序列。

竞品分析 `GET /projects/{project_id}/competitor-analysis`：

- 响应新增 `rank_source` 字段。
- molizhishu 运行下，`boards.average_rank` 额外补入 allRankings 中未配置品牌（`brand_id=null`、`is_configured=false`、`provider_brand_name`、`brand_key`），已配置品牌项向后兼容。

## 历史回填

运维脚本 `backend/scripts/backfill_provider_brand_rankings.py`（服务 `provider_brand_backfill.backfill_provider_brand_rankings`）：

- 不调用真实模力指数接口、不产生费用。
- 数据源优先级：`QueryTask.provider_result_json` → `Answer.raw_response_json` → 目标品牌 `AnswerBrandResult.context_json.provider_*`（最后兜底）。
- 支持 `--dry-run`、`--batch-size`、`--limit`；按 `Answer.id` 游标分批；幂等（已有排名行的回答计入 `skipped`）。
- 输出 `scanned` / `written` / `skipped` / `no_recoverable_data` / `conflicts` 计数。
- Alembic 升级**不**做无界全表重计算，结构变更与数据回填分离。

**历史数据边界：** `context_json.provider_all_rankings` / `provider_competitor_rankings` 历史受 `_MAX_PROVIDER_RANKINGS=20` 截断，且只有目标品牌的 `AnswerBrandResult` 保留 provider 排名。因此仅靠 `context_json` 兜底的早期运行**无法完整恢复** allRankings；优先使用 `provider_result_json` / `raw_response_json` 的历史数据，无完整 raw 的回答计入 `no_recoverable_data`。

## 测试覆盖

- `backend/tests/geo_monitoring/analysis/test_provider_rankings.py`：名称标准化、载荷解析（null/非法 rank/bool/空名/>20 不截断）、合并优先级、目标回退 `mentionPosition`、竞品回退 `competitorRankings`、来源冲突、未知品牌 `brand_id=null`、精确别名映射、禁止 contains 模糊映射、目标行始终存在、同标准化名合并。
- `backend/tests/geo_monitoring/adapters/test_molizhishu.py`：`provider_ranking` 载荷解析与 `query` / callback 归一化。
- `backend/tests/geo_monitoring/test_collection_contract.py`：目标/竞品/未知品牌落库、目标行始终存在、幂等、Answer 删除级联、Brand 硬删保留 provider 品牌名、allRankings 不截断、非 molizhishu 不写、指标用 `effective_rank` 且不回退本地 `first_position`。
- `backend/tests/geo_monitoring/analysis/test_metrics.py` / `test_brands.py`：molizhishu 用 `effective_rank` 计算 TopN / 平均排名；本地口径不变。
- `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`：未知品牌上榜、`brand_key` 过滤、分页、趋势按 Run 从原始 `effective_rank` 聚合、`rank_source`。
- `backend/tests/geo_monitoring/test_provider_brand_backfill.py`：三数据源优先级、dry-run 不写库、幂等、无可恢复数据计数、非 molizhishu 跳过。
- `backend/tests/test_migrations.py`：`geo_monitoring_0021` 表、字段、约束、部分唯一索引契约。

## 文档同步

- `docs/采集任务生命周期说明.md`：§6.3 / §6.5 更新，新增 §6.6 描述结构化排名入库与回填。
- `.env.example` / README / Docker：无影响（无新增配置项；回填为显式运维脚本）。
- `docs/API接口文档.md` / `docs/原型功能_API映射整合精简版.md`：为总文档，按规则由集成阶段统一同步；本功能分支仅提交本变更片段。

## 代码审核整改（安全 / 性能 / 一致性）

- **租户隔离（P0）**：`get_provider_brand_rankings` 与 `get_provider_brand_ranking_trends` 入口先调用 `require_active_project(db, project_id)`，未授权或跨租户访问返回 `40400`。新增 `test_security.py::test_provider_brand_rankings_isolated_by_tenant` 覆盖跨租户榜单 / 趋势 / 缺省 run_id 三种入口。
- **趋势 Prompt 集版本隔离（P1）**：趋势按 `prompt_set_version` 锚定（`run_id` 锚定，缺省取最新模力指数运行），跨版本 run 不混合；响应返回 `prompt_set_version`。新增 `test_provider_brand_ranking_trends_isolate_by_prompt_set_version`。
- **竞品榜完整性（P1）**：竞品 average_rank 榜改用不分页的 `aggregate_provider_brand_rankings` 补入未知品牌，取消原 `page_size=200` 上限。新增 `test_provider_brand_rankings_aggregation_not_truncated_for_many_unknown_brands`（205 个未知品牌）。
- **聚合性能（P1）**：榜单改用 SQL `GROUP BY` + `AVG/SUM/CASE` 聚合（TopN 分母为去重 `answer_id` 计数，与品牌过滤无关），不再一次性读入全部排名行；趋势改为单次 `GROUP BY run_id` 查询，消除 N+1。
- **时间范围校验（P2）**：两个入口复用 `_validate_time_range`，`start_at > end_at` 返回 `422`。新增 `test_provider_brand_rankings_reject_inverted_time_range`。

## 二次审核整改

- **缺省 run 选择（P1）**：榜单与趋势在未传 `run_id` 时改为取「最新模力指数 Run」（`_select_latest_molizhishu_run`，优先已分析、其次终态，限定 `collection_source=molizhishu`），不再复用通用 `_select_latest_run`。修复项目最新 Run 为官方采集、次新为模力指数时，接口误返回 `rank_source=local` 与空序列的问题。新增 `test_default_run_prefers_latest_molizhishu_over_official`。

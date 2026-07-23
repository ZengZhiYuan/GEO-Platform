# 竞品分析：全品牌综合排名榜拆分为独立接口

## 背景

`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis` 是竞品分析页概览接口，但响应中同时携带 `data.global_rank_competitiveness`（全品牌综合排名分页榜），并接受 `global_rank_page` / `global_rank_page_size` 入参用于该全品牌榜的翻页。这使概览响应在模力指数（`collection_source=molizhishu`）运行下额外承载全品牌池聚合 + 分页结果，而该分页榜仅在「展示/翻页全品牌排名」时才需要。

本次将「所有品牌综合排名数据」从概览接口拆出为独立接口，仅在前端需要展示/翻页全品牌排名时调用，概览接口回归 KPI、目标品牌、配置竞品榜单与综合排名注入职责。

> 该全品牌榜由变更片段 `global-brand-comprehensive-ranking-trends.md` 引入；本片段仅调整其出口（从概览出参拆为独立接口），不改其聚合/排序/分页口径。

## 行为变化（本分支）

### 一、概览接口移除全品牌榜出参与分页入参

`backend/app/geo_monitoring/api/competitor_analysis.py` 的 `GET /projects/{project_id}/competitor-analysis`：

- 移除入参 `global_rank_page`、`global_rank_page_size`。传入这两个旧参数将被忽略（FastAPI 默认忽略未声明 query 参数），不影响概览结果。
- 响应 `data` 不再包含 `global_rank_competitiveness` 键。

`backend/app/geo_monitoring/services/competitor_analysis.py`：

- `get_competitor_analysis` 移除 `global_rank_page` / `global_rank_page_size` 形参；正常返回与 `_empty_payload` 空载返回均不再包含 `global_rank_competitiveness`。
- molizhishu 路径仍调用一次 `aggregate_all_observed_brand_rankings`（按当前 `platform_codes` / `start_at` / `end_at` 实时重算，不读快照），但**仅取配置品牌在全局池中的综合名次**注入 `kpis.comprehensive_rank` 与 4 个配置榜行的 `comprehensive_rank`，**不再为概览构建全品牌分页 envelope**。
- 官方采集路径（`_compute_configured_comprehensive_ranks`）不变，继续在配置集内按同口径分配 competition ranking。

`backend/app/geo_monitoring/schemas.py`：

- 从 `CompetitorAnalysisOut` 移除 `global_rank_competitiveness` 字段。`GlobalBrandRankingPageRead` / `GlobalBrandRankingItemRead` 保留，由新接口复用。

### 二、新增独立接口 `GET /projects/{project_id}/competitor-analysis/global-rank-competitiveness`

返回原 `global_rank_competitiveness` 的分页对象结构，复用既有全品牌聚合 / 序列化 / 分页逻辑，不引入平行实现：

- 路由：`backend/app/geo_monitoring/api/competitor_analysis.py` 新增 `get_global_rank_competitiveness`，挂在既有 `competitor_analysis_router` 下，因此 `/api/geo-monitoring` 与兼容前缀 `/api/v1/geo-monitoring` 同时可用，鉴权（`require_api_auth`）与概览接口一致。
- 服务：`get_global_rank_competitiveness` 复用概览同口径的 `_resolve_run`（默认取最近已分析/已终态 run，`run_id` 指定时校验归属项目，不归属返回 `40400`）、`_normalize_platform_codes`、`_validate_time_range`、`aggregate_all_observed_brand_rankings`、`_build_global_ranking_envelope`、`_empty_global_ranking_envelope`。

请求 Query 参数：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | `ge=1`，语义与概览接口一致 |
| `platform_codes` | list[str] | 否 | 平台过滤 |
| `start_at` | datetime | 否 | 起始时间 |
| `end_at` | datetime | 否 | 结束时间（不得早于 `start_at`，否则 `422`） |
| `page` | integer | 否 | 默认 1，`ge=1` |
| `page_size` | integer | 否 | 默认 20，`ge=1, le=200` |

响应 `data` 直接返回原 `global_rank_competitiveness` 对象结构（即 `GlobalBrandRankingPageRead`）：

```jsonc
{
  "items": [ /* GlobalBrandRankingItemRead，11 字段，与拆分前一致 */ ],
  "total": 0,
  "page": 1,
  "page_size": 20,
  "cohort_size": 0,
  "ranking_scope": "all_observed" | "configured"
}
```

口径不变项：

- **molizhishu Run**：按当前 `platform_codes` / `start_at` / `end_at` 实时重算全品牌池（不读未过滤快照），`ranking_scope="all_observed"`；分页在全量排名完成后切片，`cohort_size = total = 全品牌去重身份数`，第二页名次延续全量结果（不从 1 重编号）。
- **官方采集 Run**：无 provider 全品牌观测，`items=[]`、`total=0`、`cohort_size=0`、`ranking_scope="configured"`。
- **无 Run**：空榜 `ranking_scope="configured"`。

### 不变项

- 概览接口保留既有 KPI、`target_brand`、`boards`（`mention_rate` / `average_rank` / `rank_competitiveness` / `mention_count`）、`comprehensive_rank_scope`、`kpis.comprehensive_rank`、`boards.*.comprehensive_rank`、`brand_scope`、`rank_source` 等能力；目标品牌/配置竞品的综合排名展示不受拆分影响。
- 全品牌榜的聚合（`aggregate_all_observed_brand_rankings`）、序列化（`_serialize_global_ranking_item`）、分页（`_build_global_ranking_envelope`）逻辑与字段口径与拆分前完全一致，仅出口从概览出参改为独立接口。
- `aggregate_all_observed_brand_rankings` 为公共能力，仍服务于大盘趋势（`dashboard`）、Agent 洞察（`agents/nodes`）、回填脚本（`backfill_brand_comprehensive_rank`）、`provider-brand-rankings` 等，契约不变。
- 统一响应结构 `{ code, message, data }`、错误码、`/api/v1/geo-monitoring` 兼容前缀不变。
- 无 Alembic 迁移（无表/字段/索引变更）。

## 接口影响

- 响应契约变更（功能分支阶段提交本变更片段，不直接改总文档）：
  - `GET /competitor-analysis`：移除出参 `data.global_rank_competitiveness`；移除入参 `global_rank_page` / `global_rank_page_size`。
  - 新增 `GET /competitor-analysis/global-rank-competitiveness`：请求/响应见上文。
- 其余概览接口的入参、出参字段、错误码无变化。

## 调用方影响

- 仓库内 `frontend/` 未检索到对 `global_rank*` 或 `competitor-analysis` 的引用，本次拆分不破坏现有前端代码。
- 前端在实现/更新「全品牌综合排名翻页榜」时，应改为调用新接口 `GET /competitor-analysis/global-rank-competitiveness`，并携带当前 `run_id` / `platform_codes` / `start_at` / `end_at` 筛选与 `page` / `page_size` 翻页参数；不再从概览响应读取 `global_rank_competitiveness`，也不再向概览接口传 `global_rank_page` / `global_rank_page_size`。
- 后端无其他调用方读取概览的 `global_rank_competitiveness`；`CompetitorAnalysisOut` 此前未作为 `response_model` 挂载，移除其 `global_rank_competitiveness` 字段不影响 OpenAPI 序列化路径。

## 测试（均使用本地 SQLite + mock，不访问真实采集/LLM 接口）

`backend/tests/geo_monitoring/test_competitor_analysis_api.py`：

- 调整 `test_competitor_analysis_global_rank_not_compressed_by_configured_filter`：概览断言改为 `"global_rank_competitiveness" not in data`，并保留 molizhishu 下目标 `kpis.comprehensive_rank` 不被配置榜压缩（#2）、4 个配置榜共享同一 `comprehensive_rank`；原全品牌榜 items / `ranking_scope` / `cohort_size` / `total` 断言改为调用新接口。
- 调整 `test_competitor_analysis_global_rank_filter_recomputes_live`：概览与独立接口均按 `platform_codes` 实时重算；全品牌榜 items / total 断言改为调用新接口并带相同筛选。
- 调整 `test_competitor_analysis_configured_scope_for_official_run`：概览断言改为不含全品牌榜；新接口对官方采集 Run 返回 `items=[]`、`total=0`、`cohort_size=0`、`ranking_scope="configured"`。
- 新增 `test_competitor_analysis_overview_omits_global_rank_field_and_params`：传入旧 `global_rank_page` / `global_rank_page_size` 被忽略，概览不返回全品牌榜。
- 新增 `test_competitor_analysis_schema_has_no_global_rank_field`：`CompetitorAnalysisOut.model_fields` 不含 `global_rank_competitiveness`。
- 新增 `test_global_rank_competitiveness_pagination`：新接口全量排名完成后按 `page` / `page_size` 切片，第二页名次延续全量结果不重编号。
- 新增 `test_global_rank_competitiveness_v1_prefix_matches_v0`：新接口在 `/api/geo-monitoring` 与 `/api/v1/geo-monitoring` 前缀下行为一致。
- 新接口响应额外用 `GlobalBrandRankingPageRead.model_validate` 校验 schema 契约。

验收命令与结果见 Task 汇报。

## 跨分支待办（集成阶段统一更新总文档）

当前位于功能分支，按项目规则不直接修改两份总文档；以下在 `test` / 指定集成分支依据本片段同步：

- `docs/API接口文档.md` §18.1：
  - 从 `GET /competitor-analysis` 入参表删除 `global_rank_page` / `global_rank_page_size`。
  - 从 `GET /competitor-analysis` 出参删除 `global_rank_competitiveness` 对象及其字段说明（`global_rank_competitiveness` 对象字段表、`global_rank_competitiveness.items[]` 字段表）。
  - 新增 `GET /competitor-analysis/global-rank-competitiveness` 接口说明（入参 `run_id` / `platform_codes` / `start_at` / `end_at` / `page` / `page_size`；出参即原 `global_rank_competitiveness` 对象结构，复用 `GlobalBrandRankingPageRead` / `GlobalBrandRankingItemRead` 字段说明；molizhishu = `all_observed`、官方采集 = `configured` 空榜）。
- `docs/原型功能_API映射整合精简版.md`：
  - 「全品牌综合排名翻页」改为调用 `GET /competitor-analysis/global-rank-competitiveness?page=&page_size=`，并携带当前 run / platform / time 筛选。
  - 「全品牌综合排名榜」数据源由 `competitor-analysis.global_rank_competitiveness.items[]` 改为新接口响应。
  - 移除「直接使用 `competitor-analysis.global_rank_competitiveness`；翻页时追加 `global_rank_page` / `global_rank_page_size` 重新请求主接口」的过时指引。
- `.env.example` / README / 采集生命周期 / 部署文档：不受影响，无需同步。
- 无 Alembic 迁移。

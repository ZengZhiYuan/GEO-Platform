# 竞品分析：average_rank 收敛为目标品牌+竞品并移除 trends 字段

## 背景

`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis` 存在两个问题：

1. **`data.boards.average_rank` 返回过多品牌**：模力指数（`collection_source=molizhishu`、`rank_source=molizhishu`）运行下，`_augment_average_rank_board_with_unknown_brands` 会把 `aggregate_provider_brand_rankings` 聚合出的全部未配置/未知品牌（历史变更 `M-provider-brand-rankings.md` 已取消 `page_size=200` 上限，可 >200 个）追加进 `average_rank` 榜，导致榜单充斥与当前项目无关的品牌。
2. **`data.trends` 为无用占位**：该字段长期由 `_empty_trends()` 返回 4 个空数组（`days`/`mention_rate`/`average_rank`/`mention_count`），前端无调用方，竞品历史趋势已由 `GET /trends` 承担。

> 字段名说明：需求描述写作 `data.trend`，实际响应字段名为 `data.trends`（复数），本次按实际字段名处理。

## 行为变化（本分支）

### 一、`data.boards.average_rank`

`backend/app/geo_monitoring/services/competitor_analysis.py`：

- 删除 `_augment_average_rank_board_with_unknown_brands` 及其在 `get_competitor_analysis` 中的调用：不再把 allRankings 中的未配置品牌补入 `average_rank` 榜。
- `_build_boards` 的 `average_rank` 排序改为：包含目标品牌与当前项目竞品的全部行，按平均排名数值**升序**，**空排名居后**（`average_rank is None` 作为首要排序键置后），同值再按提及率降序、`brand_id` 升序稳定排序。原实现会过滤掉空排名行，现已保留并置于有效值之后。
- 目标品牌与竞品仍由项目实际配置识别（`Brand.brand_type` 为 `target` / `competitor`，`allowed_brand_ids`），不依赖品牌名称硬编码；`candidate` 等无关品牌继续被排除。
- 榜单基于既有 `_aggregate_*` 聚合（snapshot 口径或时间过滤答案重算口径），按 `brand_id` 去重，未引入 N+1 查询。

### 二、移除 `data.trends`

- `get_competitor_analysis` 的正常返回与 `_empty_payload` 空载返回均不再包含 `trends` 键。
- 删除仅供该字段使用的私有助手 `_empty_trends()`。
- `backend/app/geo_monitoring/schemas.py`：从 `CompetitorAnalysisOut` 移除 `trends` 字段，并删除 `CompetitorAnalysisTrendsRead` 类。
- `backend/app/geo_monitoring/api/competitor_analysis.py`：`brand_scope` 入参描述去除对已移除 trends 占位数组的过时引用。`brand_scope` 当前**仅校验（top5/all）并在响应中回显，不对榜单裁剪**（service 中 `normalized_scope = brand_scope` 直接回传，`_build_boards` 未消费该参数），描述据此改为「品牌范围参数（top5 或 all）；当前仅校验并在响应中回显，未对榜单裁剪」，避免前端误以为该参数会裁剪榜单。

### 不变项

- 除 `data.boards.average_rank`（过滤口径 + 排序）与 `data.trends`（移除）外，其余响应字段、字段类型、错误码、统一响应结构 `{ code, message, data }` 不变。
- `/api/geo-monitoring` 与兼容前缀 `/api/v1/geo-monitoring` 复用同一 router 与 service，行为一致。
- `aggregate_provider_brand_rankings` 为公共能力，仍服务于 `GET /provider-brand-rankings` 等接口，**未删除**；本次仅移除竞品分析接口对其的调用。

## 接口影响

- 响应契约变更（功能分支阶段提交本变更片段，不直接改总文档）：
  - `data.boards.average_rank`：仅含目标品牌与当前项目竞品；按平均排名升序、空值居后；无重复品牌。
  - `data.trends`：字段移除。
- 请求入参、错误码、其余响应字段无变化。

## 调用方影响

- 仓库内 `frontend/` 未检索到对 `competitor-analysis` 的 `trends`/`average_rank` 引用，移除 `trends` 不影响现有前端。
- 后端无其他调用方读取 `data.trends`；`CompetitorAnalysisOut` 此前未作为 `response_model` 挂载，移除其 `trends` 字段不影响 OpenAPI 序列化路径。

## 测试（均使用本地 SQLite + mock，不访问真实采集/LLM 接口）

`backend/tests/geo_monitoring/test_competitor_analysis_api.py`：

- 新增 `test_competitor_analysis_average_rank_excludes_irrelevant_brands`：目标 + 2 竞品 + 1 candidate，断言 `average_rank` 仅含目标与竞品。
- 新增 `test_competitor_analysis_average_rank_sorted_ascending_nulls_last`：断言升序、空排名居后。
- 新增 `test_competitor_analysis_average_rank_excludes_unknown_brands_molizhishu`：模力指数运行 allRankings 含未知品牌，断言未知品牌不进入 `average_rank`（复现并覆盖本次根因）。
- 新增 `test_competitor_analysis_average_rank_has_no_duplicate_brands`：断言无重复 `brand_id`。
- 新增 `test_competitor_analysis_omits_trends_field` / `test_competitor_analysis_empty_payload_omits_trends_field`：断言响应不含 `trends` 且其余主字段/统一结构不变。
- 新增 `test_competitor_analysis_schema_has_no_trends_field`：断言 `CompetitorAnalysisOut.model_fields` 不含 `trends`。
- 新增 `test_competitor_analysis_v1_prefix_matches_v0`：v0/v1 前缀行为一致。
- 调整既有 `test_competitor_analysis_empty_when_no_analysis_data`：原断言 `data.trends.* == []` 改为 `assert "trends" not in data`。
- 删除既有 `test_competitor_analysis_trends_empty_not_from_target_trends`（断言已移除字段，不再适用）。

验收命令与结果见 Task 汇报。

## 跨分支待办（集成阶段统一更新总文档）

- `docs/API接口文档.md` §18.1：删除 `trends` 出参字段及其子表（`days`/`mention_rate`/`average_rank`/`mention_count`）；更新 `boards.average_rank` 口径为「仅目标品牌 + 当前项目竞品，按平均排名升序、空值居后」；移除「本接口趋势序列当前为空数组」相关说明。
- `docs/API接口文档.md` §18.1 `brand_scope` 入参说明现为「控制榜单品牌范围」，但当前实现仅回显不裁剪；集成阶段需将该描述改为「仅校验并回显，未裁剪榜单」（或若决定实现 top5/all 裁剪，则同步实现 service 裁剪逻辑并补测试）。
- `docs/原型功能_API映射整合精简版.md`：移除「不要使用 `competitor-analysis.trends` 作为图表数据源」等已失效引用。
- `.env.example` / README / 采集生命周期 / 部署文档：不受影响，无需同步。
- 无 Alembic 迁移（无表/字段/索引变更）。

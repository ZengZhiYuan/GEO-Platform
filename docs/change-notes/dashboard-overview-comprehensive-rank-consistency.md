# Dashboard Overview 目标品牌 comprehensive_rank 口径对齐

**日期：** 2026-08-13
**分支：** 功能分支（非总文档集成分支）
**接口：** `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`

## 契约变化

- `data.kpis.comprehensive_rank` 与 `data.competitor_preview.boards.mention_rate` 中 `is_target=true` 行的 `comprehensive_rank` 必须同值（同为整数或同为 `null`）。
- 模力指数（`collection_source=molizhishu`）使用全品牌观察池名次，未知 / provider-only 品牌占用的名次不得被配置集重编号压缩。
- 官方采集仍使用配置品牌集名次。
- 竞品预览聚合失败时，预览榜为空且 `kpis.comprehensive_rank=null`，不再保留半残的配置集名次。
- `platforms[].analysis.comprehensive_rank` 按同一采集来源规则选择排名池（模力指数为该平台观察池的全品牌名次）。
- 路径、Query、字段名与 `competitor_preview.boards` 层级不变；不新增 `comprehensive_rank_scope`，不加回另外三类竞品榜。

## 根因

Observation 切换后，KPI 由 `_resolve_target_rank` 写死 `ranking_scope="configured"` 自算；预览榜复用竞品分析（模力指数 `ranking_scope="all"`）。同一响应出现两套名次。

## 实现落点

- `brand_ranking_engine.ranking_scope_for_collection_source`：`molizhishu` → `all`，其他 → `configured`。
- `competitor_analysis` 的综合排名调用改走该函数。
- `dashboard._build_dashboard_overview_from_scope`：成功时用 mention_rate 目标行覆盖 KPI 名次；失败置 `null`。
- `observation_readers._resolve_target_rank`：按锚点 Run `collection_source` 选择范围，供平台卡使用。

## 原型影响

- 数据大盘 KPI「综合排名」与竞品预览目标行必须展示同一数字。
- 模力指数项目上，若存在排在目标之前的未知品牌，KPI 不再显示配置集内的更靠前名次。
- 本分支不含前端代码改动。

## 测试

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank_not_compressed or official_comprehensive_rank_matches_preview or competitor_failure_clears_kpi or platform_comprehensive_rank_matches_molizhishu"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank or competitor_preview"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_competitor_analysis_api.py -k "comprehensive_rank"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_ranking_engine.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analytics_cache.py::test_cache_aside_hit_miss_and_redis_fault_fallback
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\worker\test_analytics_cache_actor.py -k "dashboard_overview or overview_preview or warm"
```

覆盖：模力指数未知品牌全局第 1、目标第 2 时 KPI/预览/平台卡均为 2；官方采集两字段相等；竞品失败时 KPI 名次为 null；`ranking_scope_for_collection_source` 纯函数。

## 生命周期、配置与部署影响

- 无数据库迁移、无配置新增、无采集生命周期或部署变更。
- Overview 缓存 `shape` 从 `overview_preview_v2` 升为 `overview_preview_v3`（API builder、canonical 参数、预热 Actor 三处同步），避免标准 7/30 天窗口在缓存开启时继续脏读分叉名次。

## 集成分支交接

总文档 15.2 节已写「模力指数 Run 使用全局品牌池名次」。集成时核对该表述与实现一致即可，无需改字段表。若平台卡仍写「复用单平台快照」，改为 Observation 实时重算、口径随采集来源选择排名池。

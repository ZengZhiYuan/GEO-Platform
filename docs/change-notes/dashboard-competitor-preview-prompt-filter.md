# Dashboard 竞品预览按问题筛选

**日期：** 2026-08-11
**分支：** 功能分支（非总文档集成分支）
**接口：** `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`

## 契约变化

- `competitor_preview.boards.mention_rate` 现在按已选 Run ∩ 平台 ∩ prompt_ids 的自然样本重新聚合。
- 未传 `prompt_ids` 保持全问题聚合；非法或跨项目 ID 归一为空范围，不回退全量。
- 榜单返回目标品牌和全部 active、未删除竞品，不以 Top 5 截断，也不返回 Provider-only 品牌。
- 响应路径、Query 名称、`boards.mention_rate` 层级与行字段保持不变；Overview 仍只返回 mention_rate 榜，不新增其他竞品榜。

### 行为明细

| 请求情况 | 竞品榜样本范围 |
| --- | --- |
| 未传 `prompt_ids` | 已选 Run × 已选平台 × 全部有效自然样本问题（原行为） |
| 传入一个或多个合法 `prompt_ids` | 已选 Run × 已选平台 × 选中问题并集 × 全部有效自然样本 |
| 仅传空数组、`0` 或负数 | 沿用 Overview 归一化规则，视作未传 |
| 全部 ID 非法、跨项目 | 归一为空问题范围，不回退全量；命中 eligible Run 时保留配置品牌行，`mention_rate=null` |

- 品牌行稳定排序不变：`mention_rate` 降序 → `mention_count` 降序 → `brand_id` 升序；目标品牌不强制置顶，由 `is_target` 标识。
- 品牌身份合并、别名归并与提及率计算继续复用竞品分析服务与 Metric Engine，Dashboard 不自建聚合。

## 实现落点

- 修改 `backend/app/geo_monitoring/services/competitor_analysis.py`：`get_competitor_analysis` 新增可选 `prompt_ids`，透传给既有 `_observation_scope_for_competitor`。
- 修改 `backend/app/geo_monitoring/services/dashboard.py`：`_build_dashboard_overview_from_scope` 调用点透传同一 `prompt_ids`，并移除误导性的 `brand_scope="top5"`（该参数不参与截断，品牌桶本就由目标品牌和全部 active 竞品构成）。
- 修改 `backend/app/geo_monitoring/services/analytics_cache.py`：`is_canonical_endpoint_params` 对 `dashboard_overview` 放宽，默认参数之外允许规范化筛选参数（`prompt_ids` / `platform_codes`，由 `build_dashboard_overview` 构造时去重排序），标准 7/30 天窗口下参与缓存键：相同 Prompt 集（参数顺序不同）复用同一规范化键，不同 Prompt 集与未筛选请求互不命中；非标准窗口与带 `run_id` 请求继续绕过缓存。
- 测试：`backend/tests/geo_monitoring/test_dashboard_api.py` 新增
  `test_dashboard_overview_competitor_preview_filters_prompt_ids_and_returns_all_configured_brands`
  （及专用夹具 `_seed_dashboard_competitor_preview_prompt_filter_scope`）。

## 原型影响

- 数据大盘竞品区移除五条上限和对应文案；继续通过 `is_target` 标识目标品牌。
- 前端需移除任何本地 `slice(0, 5)` 或"仅展示五条"的文案与布局假设；本分支不含前端代码改动。

## 测试

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "competitor_preview_filters_prompt_ids"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
```

覆盖：单选 A/B 问题各返回单问题比率（`1.0000`/`0.0000`），A+B 并集按分子分母合并重算（`0.5000`），参数顺序共享规范化缓存键，全量 7 个配置品牌行（目标 + 6 active 竞品）不截断，零提及品牌保留 `0.0000`/0，非法/跨项目 Prompt 空范围不回退全量，未传 `prompt_ids` 保持全问题基线，daily_latest 时间范围 + `platform_codes` + `prompt_ids` 三重交集，启用 analytics cache 后标准时间窗下带 `prompt_ids` 的请求参与 cache-aside——相同 Prompt 集（参数顺序不同）复用同一规范化缓存键（A+B 与 B+A 同键命中、返回同一业务载荷），不同 Prompt 集（A 与 B）与未筛选请求各自使用不同缓存键互不命中，`is_target` 标识与三层稳定排序。

## 生命周期、配置与部署影响

- 无数据库迁移、无配置新增、无采集生命周期或部署变更。
- 未传 `prompt_ids` 的既有调用路径行为不变；`/competitor-analysis` 公开分组接口、报告与缓存预热调用不受新增可选参数影响。

## 集成分支交接

同步 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 时，删除"竞品预览不按 prompt_ids 过滤"与"最多 5 条"描述，替换为按 Run ∩ 平台 ∩ prompt_ids 并集重聚合、返回目标品牌与全部 active 未删除竞品（含零提及品牌行、`is_target` 标识、三层排序）的最终契约。

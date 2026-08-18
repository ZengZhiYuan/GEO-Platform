# 作品追踪列表排序枚举扩展

## 契约变化

`GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works` 的 `sort_by` 枚举由 `created_at`、`first_cited_at` 扩展为四个：

- `created_at`：创建追踪时间（默认，不变）。
- `first_cited_at`：首次引用时间（不变）。
- `last_cited_at`：最近引用时间，按查询时间范围与 `platform_codes` 筛选内最后一条引用事件的业务时间；未引用作品为 `null`，在 asc / desc 下均排最后。
- `citation_count`：引用次数，按查询时间范围与 `platform_codes` 筛选内引用该作品的回答数（同一回答内多条引用只计一次）；未引用作品为 0，asc 时在前、desc 时在后。

排序 tiebreaker 均为作品 id（与 `sort_order` 同向）。`sort_order` 行为不变；无效枚举仍按项目惯例返回 HTTP 200 + `code=422`。

统计口径与列表展示的 `citation_summary` 一致（限定 `start_at` / `end_at` 与 `platform_codes`），非作品全量历史累计。

## 前端影响

列表排序下拉新增「最近引用时间」「引用次数」两个选项；排序切换行为与现有刷新矩阵一致（仅刷新 works 并回第 1 页），无页面结构变化。

## 生命周期、配置与部署影响

无配置项、worker、任务生命周期、数据库或部署变化。

## 验证

专项测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py
```

覆盖 legacy 与投影读两路径下 `last_cited_at` / `citation_count` 的 asc / desc 排序、未引用作品位置、无效枚举 422，以及投影读路径与 legacy 路径排序一致性。

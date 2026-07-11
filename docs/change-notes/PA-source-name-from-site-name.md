# PA: source_name 改用 citation.site_name

## 变更摘要

信源分析与 `SourceStat` 落库中「站点来源名称」`source_name` 改为取自 `geo_answer_citation.site_name`；为空时回退规范化 `domain`。不再使用 citation `title`。

## 接口影响

- 修改：`GET /api/geo-monitoring/projects/{project_id}/source-analysis` 的 `sites[].source_name` 语义
- 字段名不变；取值来源变更
- 无新错误码

## 原型映射

- 信源分析页「站点来源名称」展示口径与采集 `site_name` 对齐

## 相关测试

- `backend/tests/geo_monitoring/test_source_analysis_api.py::test_source_analysis_time_range_uses_site_name_not_title`
- `backend/tests/geo_monitoring/test_source_analysis_api.py::test_analyze_writes_source_stat_source_name_from_site_name`

## 其他文档

- 不影响采集生命周期
- 不改 `.env.example` / README
- 总文档 `docs/API接口文档.md` 由集成阶段同步

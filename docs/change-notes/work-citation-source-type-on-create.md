# 作品引用追踪批量新增/导入按域名分类入库

## 变更摘要

批量新增（`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`）
与文件导入（`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import`）
创建追踪作品时，`TrackedWork.source_type` 由固定 `"other"` 变为按域名自动分类入库：
项目/品牌官方域名 → `geo_domain_source_type` 缓存表 → 确定性规则 → `other`；
缓存命中时同步写入 `source_classifier_version`。链接检查（200 成功后按缓存表回填）路径不变。

## 接口影响

- 无新增/修改接口、请求字段或响应字段；创建响应 `source_type` / `source_type_label`
  自创建起即返回真实分类，不再固定 `"other"`。
- 分类优先级与 Run 分析阶段 `classify_run_source_types` 一致
  （官方域名 > 缓存 > 规则 > other）；缓存查询不按分类器版本过滤，与链接检查口径一致。
- 创建路径只读 `geo_domain_source_type`，不写回缓存表。

## 数据与流程

- 无表结构变化，无 migration。
- `source_classifier_version` 仅在缓存命中时写入；官方域名/规则判定为 NULL。

## 自动化测试

- `test_domain_source_type_classifier.py` 新增 `resolve_source_types_for_domains`
  单测：缓存/规则/other 优先级、官方域名优先于缓存、品牌官方域名、软删缓存不采纳、
  缓存单次查询。
- `test_work_citation_tracking_api.py` 新增批量创建与导入链路用例：缓存命中、
  官方域名、规则命中、未命中 other、软删缓存、混合域名、classifier_version 写入。
- 回归 `test_work_citation_projection_api.py`、`test_work_link_checker.py`。

## 文档影响

- `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 与监测侧总文档由集成阶段统一同步。

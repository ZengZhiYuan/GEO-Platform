# 作品引用导出移除「查询范围」工作表

## 契约变化

`GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/export` 返回的
XLSX 由三张工作表调整为两张：

- **移除** `查询范围` 工作表（请求开始/结束、实际开始/结束、状态、是否完整、原因、计算水位、
  平台筛选等范围元数据不再导出）。
- **保留** `作品汇总` 与 `引用明细` 两张工作表，内容与口径不变：`unavailable` 时作品统计
  单元格为空（不写 0）、明细为空；`partial` 时明细只含实际区间数据。

导出仍使用共享 `query_scope` 计算汇总与明细，范围解析逻辑未受影响；`query_scope` 信息在
列表/详情/趋势/证据等 JSON 接口继续返回，删除的仅是导出文件中的元数据表。

## 前端影响

- 前端不需要读取导出文件的工作表结构，无代码变化。
- 若前端或验收曾依赖导出文件首表展示查询范围，需改为从 `query_scope` JSON 接口获取。

## 生命周期、配置与部署影响

无配置项、worker、任务生命周期、数据库迁移或部署变化。

## 验证

专项测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py
```

覆盖：

- 实时读路径导出只含「作品汇总」「引用明细」两张表，不再包含「查询范围」表。
- partial 范围导出只含两张表，明细仍只含实际区间数据。
- unavailable 导出只含两张表，作品统计与引用明细为空，不写伪零。
- 导出公式转义、平台名转义等既有行为保持不变。

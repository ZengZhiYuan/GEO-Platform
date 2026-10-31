# 作品引用概览新增期间追踪作品数

日期：2026-10-21

## 契约变化

`GET /api/geo-monitoring/projects/{project_id}/citation-tracking/summary`（兼容
`/api/v1/geo-monitoring`）的 `data.overview` 新增必填整数字段
`period_tracked_work_count`：按请求时间区间 `[start_at, end_at)` 筛选作品加入追踪时间
`created_at`，统计当前项目、当前可见租户下未软删除的追踪作品数量。

- 未传时间时沿用项目时区近 7 个自然日的默认区间；带时区输入统一转换后精确比较。
- 起点包含、终点排除；空集返回 `0`。
- 不按文章发布时间 `published_at` 计算，不受 `platform_codes` 影响。
- 使用请求区间 `data.period` / `query_scope.requested_period`，不受引用投影的
  `calculated_period`、`partial` 或 `unavailable` 状态影响；始终返回整数。
- `tracked_work_count` 继续表示当前作品库存总量；被引用作品数、引用次数等指标口径不变。
- 历史期间作品被软删除后不再计入；本字段不是历史库存快照。

## 原型与前端影响

按时间筛选展示作品数量的卡片读取 `period_tracked_work_count`；当前库存卡片继续读取
`tracked_work_count`。日期变化时沿用 summary 刷新；切换平台不改变新字段。
`/works.total` 仍为库存总量，不与期间新增追踪作品数对账。

已同步 [专项前端对接文档](../geo-monitor/作品引用追踪前端对接接口文档.md) 的字段表、范围说明
和 TypeScript 类型。监测总 API 文档与原型映射由集成阶段据此同步，本功能分支不直接修改。

## 实现与验证

复用 `_work_conditions` 的项目、租户和软删除条件，在现有库存查询中追加条件聚合，
一次 SQL 同时获取总量和期间数量；实时与投影读路径共用此计数。

测试覆盖：两种读取模式，近 7 天 / 90 天、精确时间与左闭右开边界、默认窗口、空集、
平台无关、发布时间不参与、跨项目/租户及软删除隔离、投影 partial/unavailable 和 OpenAPI。

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py backend/tests/geo_monitoring/test_work_citation_projection_api.py --basetemp .pytest-tmp-period-count
```

## 生命周期、README、配置与部署影响

无迁移、配置项、采集/任务生命周期、worker、README 或部署步骤变化；响应为加法扩展。
前端如需展示期间数量，应在后端发布后接入新字段；本次不修改前端、不访问生产数据库。

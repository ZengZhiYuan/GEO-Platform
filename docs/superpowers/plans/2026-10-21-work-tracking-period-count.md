# 追踪作品期间数量 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 summary.overview 新增 period_tracked_work_count，与当前库存总数区分。

**Architecture:** 复用 get_summary 已解析的请求时间与 _work_conditions；在现有库存聚合中增加 created_at 条件计数，实时和投影读取共用结果。响应 schema 增加必填整数，不新增表、迁移或配置。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy、SQLite mock API 测试。

**Spec:** 本次用户已确认按加入追踪时间 created_at 统计；当前接口契约参见 [专项接口文档](../../geo-monitor/作品引用追踪前端对接接口文档.md)。

## Global Constraints

- period_tracked_work_count 按请求区间 [start_at, end_at) 统计当前未删除作品，不受 platform_codes、published_at 或引用投影水位影响。
- 复用现有默认近 7 个自然日、时区转换、项目访问与租户隔离规则；空集返回 0。
- tracked_work_count 及引用指标原有语义不变；本功能分支以 change-note 记录总文档集成事项。
- 当前分支直接实现，不创建分支、提交、推送或访问生产数据库；保留用户 .gitignore 修改。

## Review Focus

- 精确起点包含、终点排除，带 +08:00 参数与 UTC 存储对应。
- 长短范围计数不同，库存总数保持一致；不按文章发布时间计算。
- 软删除、其他项目和其他租户的作品不进入计数。
- 默认窗口与空窗口返回整数，平台变化不改变期间作品数。
- 投影 partial/unavailable 时仍按请求区间返回期间作品数。

## Task 1: 契约、聚合与回归

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Test: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Create: `docs/change-notes/work-tracking-period-count.md`

**Interfaces:** get_summary 的 overview 新增必填整数 period_tracked_work_count；接口参数不变。

- [x] 增加 API 测试：两种读取模式下近 7 天 / 90 天、精确边界、空集、平台无关、项目与软删除隔离；默认窗口与 OpenAPI schema；增强租户与投影范围用例。
- [x] 运行新增用例，确认因字段缺失而失败（7 个用例缺少 period_tracked_work_count）。
- [x] 在现有库存 SQL 中增加条件聚合并扩展响应 schema；更新精确响应断言。
- [x] 同步专项文档字段表、TypeScript 类型、范围说明与 change-note。
- [x] 运行两份 API 专项文件回归（187 passed）、diff 检查与 CodeGraph status / sync / status；核对最终变更范围。

本计划在当前会话由主 Agent 直接实施；用户已授权新增字段并确认时间口径。

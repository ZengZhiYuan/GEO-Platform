# Work Citation Query Completeness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 查询范围内的已有合格 Run 全部完成投影后，接口正确返回完整；保留未完成、版本失配、历史缺口和未来范围的保护。

**Architecture:** 复用当前 RunState、WorkState 和共享范围解析器。读取时一次性核对作品初始化起点至查询截止点的 Run 状态，为作品合并已确认的增量范围；不改写成功扫描记录，不新增表或并行投影流程。

**Tech Stack:** Python、SQLAlchemy 2、pytest、现有 SQLite fixture。

**Spec:** [问题分析](../../geo-monitor/作品引用追踪完整性判定分析-2026-11-17.md)，以及用户本次明确要求完善该问题。

## Global Constraints

- 在当前分支工作，保留此前三个未跟踪分析/验收文档，不提交、切换、推送或发布。
- 先写失败测试，再最小实现；后端命令使用 `backend/.venv`。
- 不伪造扫描完成时间；不把未来区间、待处理 Run、旧版本或新一代未完成作品宣称完整。
- 不修改监测总 API 文档；行为变更写监测 change-note 和专项对接文档。

## Review Focus

- 查询今天之前的初始化窗口中还有待处理 Run，不能只检查今天而漏掉历史缺口。
- Run 的处理时间晚于后一个未完成 Run，部分范围不能越过后者。
- 作品新增请求、旧成功版本或缺失覆盖字段，不能沿用不可信初始化记录扩大覆盖。
- 查询未来日期，即使目前全部 Run 已完成，也只能确认到本次读取时刻。
- 核对期间来源代数改变时，不能基于混合的新旧事实返回完整。

## Task 1: 全局表达偏好

**Files:** `C:/Users/PC/.codex/AGENTS.md`。

- [x] 保留原有内容，追加通俗、具体、按实际过程解释问题的全局偏好。
- [x] 读回核验，并确认不存在更优先的全局 override 文件。

## Task 2: 查询与作品完整性

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_read.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`（复用同次元数据）
- Test: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_completeness.py`

**Interfaces:** 继续复用 `get_projection_scope`、`resolve_citation_query_scope` 和 `resolve_projection_coverage`。额外核对证据仅在内部对象传递，公开 schema 不新增字段。

- [x] 新增回归：已完成 Run 的处理时间早于查询结束点，今天仍应完整；旧初始化上界加已完成增量应组成完整范围。
- [x] 新增历史缺口、未来区间、来源变化、未完成/旧版本和新代作品的反例；运行并记录目标失败。
- [x] 最小修改共享解析器：完整枚举当前合格 Run；保留真实 pending/stale 截断；确认边界不超过读取时刻。
- [x] 合并作品的已确认范围，保留原扫描记录及覆盖起点；禁止跨过未确认 Run 或使用未完成作品状态。
- [x] 验证新增回归转绿，修订以处理时间滞后模拟 partial 的旧 fixture，使其表达真实未完成任务。

## Task 3: 回归与文档

**Files:**
- Create: `docs/change-notes/work-citation-query-completeness.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`

- [x] 跑作品引用、回填、Worker 和报告相关回归，确认正常增量、证据、导出和冻结报告行为。
- [x] 验证分页查询次数不随作品数增长，核对新增 SQL 只读取状态元数据。
- [x] 更新专项契约和 change-note，说明无需数据库迁移或手工修改状态。
- [x] 检查 diff、UTF-8、内部引用、敏感信息和全局偏好文件；按实际结果交付。

## 实际验证

新增 17 项回归先确认目标行为失败后修复；最终相关集合 422 passed、3 skipped，退出码 0。Ruff、差异和文档检查通过，独立只读复核通过。未提交、推送或部署。

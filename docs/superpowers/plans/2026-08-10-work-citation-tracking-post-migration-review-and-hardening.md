# 作品引用追踪迁移后审核与加固 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按项目代码审核规范验证作品引用追踪完整迁移后的领域边界、业务闭环、安全性和生产可用性，并用回归测试修复确认的问题。

**Architecture:** 以已批准的监测域迁移设计和当前工作树为基线，沿 API → Service → ORM/ObservationCitation → Worker/Scheduler 的真实数据流审查。所有验证强制使用内存 SQLite、Mock HTTP 和 Stub broker，不连接远程数据库；数据库仅做 Alembic revision 图和离线 SQL静态检查。

**Tech Stack:** Python 3.12、FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、pytest、Ruff

## Global Constraints

- 保护当前未提交改动，不执行提交、合并、重置、推送或远程数据库操作。
- 只保留 `/api/geo-monitoring` 与 `/api/v1/geo-monitoring` 两组公开入口；生成域旧入口必须为 HTTP 404。
- 保留数据库表名、字段、索引、约束和 `geo_monitoring_0041` / `geo_monitoring_0042` revision 内容。
- 确认缺陷后先写能复现真实行为的失败测试，再实施单一最小修复。
- 不修改前端；前端联调需求只作为人工确认项报告。

---

### Task 1: 建立审核基线

**Files:**
- Read: `README.md`
- Read: `docs/代码审核要求.md`
- Read: `docs/superpowers/specs/2026-08-10-work-citation-tracking-monitoring-domain-migration-design.md`
- Read: `docs/change-notes/work-citation-tracking-monitoring-domain.md`
- Read: `backend/alembic/versions/20260811_0041-geo_monitoring_0041_work_citation_tracking.py`
- Read: `backend/alembic/versions/20260811_0042-geo_monitoring_0042_work_citation_match_index.py`

- [x] 核对当前分支、工作树、相对 `origin/main` 的提交基线与未提交 diff。
- [x] 将需求和验收标准映射到 API、Schema、Service、ORM、异步任务、配置、测试和文档。
- [x] 确认 `.codegraph/` 是否存在；不存在时使用 `rg` 和源码读取。

### Task 2: 审查端到端业务与非功能边界

**Files:**
- Review: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Review: `backend/app/geo_monitoring/work_citation_schemas.py`
- Review: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Review: `backend/app/geo_monitoring/services/work_citation_files.py`
- Review: `backend/app/geo_monitoring/services/work_link_checker.py`
- Review: `backend/app/geo_monitoring/models.py`
- Review: `backend/app/worker/actors/work_tracking.py`
- Review: `backend/app/scheduler/jobs.py`

- [x] 审核 9 个 API 操作的鉴权、租户隔离、入参、响应、事务和错误语义。
- [x] 审核引用事实匹配、去重、统计、分页、排序、日期范围和查询复杂度。
- [x] 审核 XLS/XLSX 导入导出防护、SSRF/DNS rebinding/重定向/超时和任务租约。
- [x] 审核领域反向依赖、旧入口残留、ORM metadata 和发布观测引用。

### Task 3: 执行专项流程测试并定位失败

**Files:**
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Test: `backend/tests/geo_monitoring/test_work_link_checker.py`
- Test: `backend/tests/geo_monitoring/test_work_citation_urls.py`
- Test: `backend/tests/geo_monitoring/test_work_citation_domain_boundary.py`
- Test: `backend/tests/scheduler/test_schedule_jobs.py`
- Test: `backend/tests/scripts/test_work_citation_hash_backfill.py`
- Test: `backend/tests/test_security.py`

- [x] 强制 `DATABASE_URL=sqlite+pysqlite:///:memory:` 并清除 `MIGRATION_TEST_DATABASE_URL`。
- [x] 运行引用追踪 API、链接检测、URL、调度、回填、鉴权与发布观测专项。
- [x] 对每个失败保留错误栈、稳定复现步骤，并沿调用链定位根因。

### Task 4: TDD 修复确认的问题

- [x] 每个确认缺陷新增一个最小失败测试，证明失败来自目标行为而非环境。
- [x] 每次只实施一个根因修复，并立即运行对应测试确认 Green。
- [x] 运行受影响模块回归，确认未引入领域、契约或数据口径回退。
- [x] 将实际契约和验证结果同步到监测 change-note；不直接修改监测总 API 文档。

### Task 5: 完整验证与最终审核

- [x] 运行作品引用追踪完整专项、相关后端回归和可行的非集成全量测试。
- [x] 运行 Ruff、`git diff --check`、残留导入/路由扫描和 OpenAPI 路由矩阵检查。
- [x] 运行 `alembic heads` 与 `alembic upgrade head --sql`；禁止实际 upgrade 或远程连接。
- [x] 按 `docs/代码审核要求.md` 输出中文 findings-first 报告，列明 P0/P1/P2、测试证据、人工确认项与合并建议。

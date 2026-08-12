# Work Citation Default Normal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox checkpoints and must preserve unrelated worktree changes.

**Goal:** 新作品直接以 `normal` 入库；既有 `checking` 且 `last_checked_at IS NULL` 的作品仅在 API 展示和筛选层视为 `normal`，不更新历史数据。

**Architecture:** 在作品引用追踪服务中集中定义“有效链接状态”和状态筛选条件，让创建、列表、详情及导出共享同一语义。ORM 与数据库 server default 同步改为 `normal`；Alembic 迁移只改列默认值，不执行数据回填。

**Tech Stack:** FastAPI、SQLAlchemy 2.0、Pydantic、Alembic、pytest、openpyxl。

**Constraints:** 使用现有功能分支和虚拟环境；不连接或写入远程测试数据库；不覆盖工作树中的既有改动；不修改监测总 API 文档和原型映射；不提交或推送。

---

## Task 1: 用失败测试锁定创建和 API 有效状态

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Inspect: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Inspect: `backend/app/geo_monitoring/services/work_citation_files.py`

- [ ] 在现有批量新增测试中断言响应 `link_status=normal`、`link_status_label=正常`、`last_checked_at=null`。
- [ ] 新增历史 `checking + last_checked_at=null` 的列表、详情及 `normal` 筛选测试，并在请求后确认数据库原值仍为 `checking`。
- [ ] 新增反例：`checking + last_checked_at非空` 和 `unknown` 不归一为 `normal`，也不被 `normal` 筛选命中。
- [ ] 若导出查询有独立筛选路径，增加导出筛选契约测试。
- [ ] 运行目标测试并确认因目标行为尚未实现而失败：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py --basetemp .pytest-tmp\work-citation-default-normal-red
```

## Task 2: 最小实现有效状态、筛选与创建默认值

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py`（仅当其筛选路径独立）
- Modify: `backend/app/geo_monitoring/models.py`

- [ ] 增加单一有效状态函数：仅将 `checking + last_checked_at is None` 映射为 `normal`。
- [ ] 增加可复用 SQL 条件：`normal` 匹配存储的 `normal` 或未检查的 `checking`；其他允许值保持精确匹配。
- [ ] 列表、详情和导出序列化/筛选复用上述规则。
- [ ] 批量创建显式写入 `normal`，ORM 默认值与 server default 改为 `normal`。
- [ ] 重新运行 Task 1 测试并确认通过。

## Task 3: 用失败测试锁定数据库迁移契约

**Files:**
- Modify: `backend/tests/test_migration_baseline.py`
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_models.py`

- [ ] 增加模型默认值测试，断言未显式传值时刷新后为 `normal`。
- [ ] 增加 revision `geo_monitoring_0044` 的迁移发现与 head 契约测试。
- [ ] 增加迁移源码契约测试：server default 改为 `normal`，downgrade 恢复 `checking`，且不含 `UPDATE`。
- [ ] 先运行测试并确认缺少迁移时失败：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_models.py backend\tests\test_migration_baseline.py backend\tests\test_migrations.py --basetemp .pytest-tmp\work-citation-migration-red
```

## Task 4: 实现无回填迁移并恢复绿色

**Files:**
- Create: `backend/alembic/versions/20260811_0045-geo_monitoring_0044_work_citation_default_normal.py`
- Modify: `backend/tests/test_migration_baseline.py`

- [ ] 新迁移下接 `geo_monitoring_0043`，upgrade 只把 `geo_tracked_work.link_status` 默认值改为 `normal`。
- [ ] downgrade 只恢复为 `checking`；迁移不得执行历史行更新。
- [ ] 更新迁移基线的当前 head 断言为 `geo_monitoring_0044`，保留工作树中已有的 `0043` 契约。
- [ ] 运行 Task 3 测试并确认通过。

## Task 5: 文档与完整专项验证

**Files:**
- Create: `docs/change-notes/work-citation-default-normal.md`

- [ ] 记录创建默认值、有效状态、筛选、迁移无回填、前端影响、部署注意事项与验证命令。
- [ ] 运行作品追踪、链接检查及迁移专项测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_citation_models.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\test_migration_baseline.py backend\tests\test_migrations.py --basetemp .pytest-tmp\work-citation-default-normal
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

- [ ] 检查最终 scoped diff，确认无凭据、远程数据库写入、历史数据更新或无关改动。

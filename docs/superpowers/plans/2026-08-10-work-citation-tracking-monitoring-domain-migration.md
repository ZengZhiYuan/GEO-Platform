# 作品引用追踪迁移至监测域 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将作品引用追踪的代码、模型、公开路由、测试和文档完整迁入 `geo_monitoring`，彻底移除生成域契约。

**Architecture:** 保留现有数据表、Alembic 修订、确定性引用口径和运行安全边界，仅改变 Python 领域归属与 API 挂载位置。`geo_monitoring` 内聚引用事实、作品库存、匹配、导入导出和链接检查；Worker/Scheduler 只调用监测域服务。

**Tech Stack:** Python 3.12、FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、pytest、PostgreSQL/SQLite

## Global Constraints

- 只暴露 `/api/geo-monitoring` 与 `/api/v1/geo-monitoring` 两组引用追踪路由。
- `/api/geo-generate/**/citation-tracking` 必须返回 HTTP 404，不保留兼容别名。
- 保留 `geo_tracked_work`、`geo_tracked_work_url_alias`、`geo_monitoring_0041` 和 `geo_monitoring_0042`。
- 不改变确定性统计口径、租户隔离、文件安全、SSRF 防护、租约或功能开关默认值。
- 所有后端 Python、pytest 和 Alembic 命令显式使用 `backend/.venv/Scripts/` 下的可执行文件。
- 不修改前端；不修改监测总 API 文档或原型映射，以 change-note 交由集成分支同步。
- 当前未授权 Git 提交、分支或推送，每个任务以验证检查点代替 commit。
- 禁止对远程数据库执行任何连接、迁移、回填或测试；pytest 强制使用内存 SQLite，并清除 `MIGRATION_TEST_DATABASE_URL`。

---

### Task 1: 用领域和路由测试锁定新契约

**Files:**
- Move: `backend/tests/geo_generate/test_work_citation_tracking_api.py` → `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Move: `backend/tests/geo_generate/test_work_link_checker.py` → `backend/tests/geo_monitoring/test_work_link_checker.py`
- Move/Modify: `backend/tests/geo_generate/test_domain_boundary.py` → `backend/tests/geo_monitoring/test_work_citation_domain_boundary.py`
- Modify: `backend/tests/test_security.py`

**Interfaces:**
- Consumes: FastAPI 应用的 `/api/geo-monitoring`、`/api/v1/geo-monitoring`、`/api/geo-generate` 路由表。
- Produces: 新领域契约的失败测试，后续代码迁移以此为准。

- [ ] **Step 1: 迁移专项测试文件，替换模块导入与基础路径**

  将模型导入改为：

  ```python
  from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
  from app.geo_monitoring import work_citation_schemas
  from app.geo_monitoring.services import work_citation_files
  from app.geo_monitoring.services import work_citation_tracking
  ```

  将成功请求基础路径改为：

  ```python
  base = f"/api/geo-monitoring/projects/{project_id}/citation-tracking"
  ```

- [ ] **Step 2: 将路由边界断言改为新契约**

  增加监测 v1 兼容路由成功和生成域路由 404 断言：

  ```python
  monitoring_v1 = client.get(
      f"/api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works"
  )
  assert monitoring_v1.status_code == 200

  removed_generate = client.get(
      f"/api/geo-generate/projects/{project_id}/citation-tracking/works"
  )
  assert removed_generate.status_code == 404
  ```

- [ ] **Step 3: 反转领域边界测试**

  ```python
  def test_work_tracking_implementation_belongs_to_geo_monitoring() -> None:
      backend_root = Path(__file__).resolve().parents[2]
      assert (backend_root / "app/geo_monitoring/api/work_citation_tracking.py").is_file()
      assert (backend_root / "app/geo_monitoring/services/work_citation_tracking.py").is_file()
      assert not (backend_root / "app/geo_generate/api/work_citation_tracking.py").exists()
      assert not (backend_root / "app/geo_generate/services/work_citation_tracking.py").exists()
  ```

  同时扫描 `backend/app/geo_generate/**/*.py`，断言不存在 `work_citation_tracking`、`work_link_checker`、
  `TrackedWork` 和 `TrackedWorkUrlAlias` 的当前实现或导入。

- [ ] **Step 4: 调整安全测试路径**

  将 `backend/tests/test_security.py` 中三处引用追踪 URL 改为
  `/api/geo-monitoring/projects/{project_id}/citation-tracking/...`。

- [ ] **Step 5: 运行领域和路由测试证明 Red**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_domain_boundary.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py -x --basetemp .pytest-tmp
  ```

  Expected: FAIL，原因是监测域目标文件/路由尚不存在，而不是 fixture 或环境错误。

### Task 2: 迁移 ORM、Schema、Service 与 API

**Files:**
- Modify: `backend/app/geo_monitoring/models.py`
- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/app/geo_monitoring/work_citation_schemas.py`
- Create: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Create: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Create: `backend/app/geo_monitoring/services/work_citation_files.py`
- Create: `backend/app/geo_monitoring/services/work_link_checker.py`
- Delete: `backend/app/geo_generate/schemas/work_citation_tracking.py`
- Delete: `backend/app/geo_generate/api/work_citation_tracking.py`
- Delete: `backend/app/geo_generate/services/work_citation_tracking.py`
- Delete: `backend/app/geo_generate/services/work_citation_files.py`
- Delete: `backend/app/geo_generate/services/work_link_checker.py`

**Interfaces:**
- Consumes: `build_citation_url_match_key()`、`resolve_display_source_type()`、监测项目/观测/引用 ORM 与租户校验。
- Produces: `TrackedWork`、`TrackedWorkUrlAlias`、追踪 Schema、API handlers、聚合/文件/链接检查服务。

- [ ] **Step 1: 移动作品 ORM 类并保留表级契约**

  将 `TrackedWork` 和 `TrackedWorkUrlAlias` 连同现有 `__table_args__`、字段与默认值移入
  `app.geo_monitoring.models`；保留：

  ```python
  __tablename__ = "geo_tracked_work"
  __tablename__ = "geo_tracked_work_url_alias"
  ```

  从 `app.geo_generate.models` 删除这两个类及仅为它们存在的 SQLAlchemy 导入。

- [ ] **Step 2: 迁移 Schema 到不与现有 `schemas.py` 冲突的专项模块**

  将现有 Schema 原样迁入 `app.geo_monitoring.work_citation_schemas`，保留公开名称：

  ```python
  CitationTrackingSummaryResponse
  TrackedWorkBatchCreate
  TrackedWorkBatchCreateResponse
  TrackedWorkDetailResponse
  TrackedWorkListResponse
  WorkCitationListResponse
  ```

- [ ] **Step 3: 迁移三个服务并收口导入**

  将内部导入统一为：

  ```python
  from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
  from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateItem
  from app.geo_monitoring.services import work_citation_tracking as tracking
  ```

  其余 SQL、匹配、文件限制、链接检查和状态机实现不改写。

- [ ] **Step 4: 迁移 API 并保持全部 9 个 operation**

  API 导入改为：

  ```python
  from app.geo_monitoring.work_citation_schemas import (
      CitationTrackingSummaryResponse,
      TrackedWorkBatchCreate,
      TrackedWorkBatchCreateResponse,
      TrackedWorkDetailResponse,
      TrackedWorkListResponse,
      WorkCitationListResponse,
  )
  from app.geo_monitoring.services import work_citation_files as file_service
  from app.geo_monitoring.services import work_citation_tracking as service
  ```

- [ ] **Step 5: 运行模型和服务导入冒烟**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -c "from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias; from app.geo_monitoring.api.work_citation_tracking import router; print(len(router.routes))"
  ```

  Expected: 打印 `9`，无 ImportError 或 SQLAlchemy 表重复注册。

### Task 3: 切换路由与运行时依赖

**Files:**
- Modify: `backend/app/geo_monitoring/api/__init__.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/__init__.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`
- Modify: `backend/tests/scripts/test_release_observability.py`
- Modify as required: `backend/alembic/env.py`

**Interfaces:**
- Consumes: Task 2 的监测 API router、ORM 模型和 `execute_work_link_check()`。
- Produces: 标准与 v1 监测路由、无生成域反向依赖的 Worker/Scheduler。

- [ ] **Step 1: 在监测 router 注册子路由**

  ```python
  from app.geo_monitoring.api.work_citation_tracking import (
      router as work_citation_tracking_router,
  )

  _SUB_ROUTERS = (
      # existing routers
      work_citation_tracking_router,
  )
  ```

  现有 `build_router()` 会使该路由同时获得 `/geo-monitoring` 和 `/v1/geo-monitoring` 前缀与鉴权依赖。

- [ ] **Step 2: 从生成 router 删除导入与 `_SUB_ROUTERS` 项**

  删除 `work_citation_tracking_router`，确保生成域仅保留知识库等自身子路由。

- [ ] **Step 3: 改造 Worker、Scheduler 和测试导入**

  ```python
  from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
  from app.geo_monitoring.services.work_link_checker import execute_work_link_check
  ```

- [ ] **Step 4: 检查 Alembic metadata 可见性**

  Run:

  ```powershell
  rg -n "geo_generate.models|geo_monitoring.models" backend\alembic\env.py backend\tests\conftest.py
  ```

  若 `env.py` 显式导入属性可保持表可见则只改导入；若导入整个模块，确认迁移后两域模型仍都被加载。

- [ ] **Step 5: 运行 Task 1 的失败测试确认 Green**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_domain_boundary.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\test_security.py --basetemp .pytest-tmp
  ```

  Expected: PASS。

### Task 4: 清理生成域文档并建立监测变更记录

**Files:**
- Create: `docs/change-notes/work-citation-tracking-monitoring-domain.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/apifox/README.md`
- Modify: `docs/geo-generate/apifox/export_openapi.py`
- Regenerate: `docs/geo-generate/apifox/geo-generate.openapi.json`
- Delete: `docs/geo-generate/作品引用追踪/`
- Modify where references exist: `README.md`, `.env.example`, `backend/app/geo_generate/__init__.py`

**Interfaces:**
- Consumes: Task 3 的实际公开路由与领域归属。
- Produces: 监测集成分支可消费的 change-note，不再宣称生成域拥有引用追踪的文档集。

- [ ] **Step 1: 写监测侧 change-note**

  文档必须明确列出：

  ```markdown
- 契约变化：9 个操作迁至 `/api/geo-monitoring` 与 `/api/v1/geo-monitoring`
- 删除契约：`/api/geo-generate/**/citation-tracking`
- 数据影响：无表、字段、迁移 ID 或存量数据变更
- 原型影响：页面仍属于 monitoring，前端 API client 需切换前缀
- 验证：专项、安全、调度、迁移与完整回归命令及结果
  ```

- [ ] **Step 2: 从生成 API 文档和功能变更中删除当前契约**

  更新组件数、章节目录和路径计数；不删除与其他生成域功能相关的记录。

- [ ] **Step 3: 更新 Apifox 导出筛选并重生成 JSON**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe docs\geo-generate\apifox\export_openapi.py
  ```

  Expected: 生成产物不包含 `citation-tracking`，其他生成域路由保留。

- [ ] **Step 4: 删除生成域专题目录并清理错误归属文案**

  全库搜索：

  ```powershell
  rg -n "geo_generate.*work_citation|geo-generate.*citation-tracking|所属域：.*生成" backend README.md .env.example docs
  ```

  历史实施计划可保留为历史记录，但不得被 README、当前 API 文档或当前功能记录引用为现行契约。

- [ ] **Step 5: 执行文档局部检查**

  Run:

  ```powershell
  rg -n "citation-tracking|作品引用追踪" docs\geo-generate\API接口文档.md docs\geo-generate\FEATURE_CHANGES.md docs\geo-generate\apifox
  git diff --check -- docs README.md .env.example
  ```

  Expected: 当前生成域文档无引用追踪契约，`git diff --check` 无输出。

### Task 5: 验证数据库、运行链路与完整回归

**Files:**
- Verify: `backend/alembic/versions/20260811_0042-geo_monitoring_0041_work_citation_tracking.py`
- Verify: `backend/alembic/versions/20260811_0043-geo_monitoring_0042_work_citation_match_index.py`
- Verify: all changed backend and test files

**Interfaces:**
- Consumes: Tasks 1–4 的完整迁移结果。
- Produces: 可重现的完成证据和剩余风险清单。

- [ ] **Step 1: 运行引用追踪与受影响专项**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_domain_boundary.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_urls.py backend\tests\scheduler\test_schedule_jobs.py backend\tests\scripts\test_release_observability.py backend\tests\scripts\test_work_citation_hash_backfill.py backend\tests\test_config.py backend\tests\test_deployment_contract.py backend\tests\test_security.py --basetemp .pytest-tmp
  ```

  Expected: PASS。

- [ ] **Step 2: 验证 Alembic 图与离线 SQL**

  Run:

  ```powershell
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
  ```

  Expected: 单 head；离线 SQL 生成成功，`0038/0039` 身份未改写。

- [ ] **Step 3: 运行完整后端回归**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests --basetemp .pytest-tmp
  ```

  Expected: PASS；如遇环境性失败，保留精确命令、失败节点和错误证据。

- [ ] **Step 4: 执行静态收口检查**

  Run:

  ```powershell
  rg -n "app\.geo_generate\.(models|schemas\.work_citation_tracking|services\.work_citation|services\.work_link_checker)" backend
  rg -n "/api/geo-generate/.+citation-tracking" backend docs README.md
  git diff --check
  git status --short
  ```

  Expected: 前两项不命中当前实现/契约；无 whitespace 错误、敏感信息或冲突标记。

### Task 6: 功能完整性审核

**Files:**
- Read: `docs/代码审核要求.md`
- Review: final diff against `08d9ce4`
- Update: `docs/change-notes/work-citation-tracking-monitoring-domain.md` 的实际验证结果

**Interfaces:**
- Consumes: Task 5 的测试、迁移和静态检查证据。
- Produces: findings-first 中文审核结论，以 P0/P1/P2 标识剩余问题。

- [ ] **Step 1: 逐项审查 API、数据、租户、导入导出、链接检查和运维能力**

  对照 9 个 API operation 和设计文档第 13 节完成标准，检查每项都有实现与测试证据。

- [ ] **Step 2: 按审核规则检查最终 diff**

  Run:

  ```powershell
  git diff --stat 08d9ce4..HEAD
  git diff -- backend/app backend/tests backend/alembic docs README.md .env.example
  ```

  工作树未提交改动另用 `git diff` 审查；禁止将历史已提交 diff 误报为本次未提交改动。

- [ ] **Step 3: 输出审核结论并记录验证数据**

  若无 finding，明确写“未发现 P0/P1/P2 问题”，并列出已运行命令及通过数。若有 finding，先修复可在当前迁移范围内确认的问题，重跑相关测试后再给出剩余风险。

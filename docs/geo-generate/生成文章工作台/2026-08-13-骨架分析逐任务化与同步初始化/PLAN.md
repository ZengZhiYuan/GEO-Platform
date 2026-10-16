# 骨架分析逐任务化与同步初始化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 人工触发在 API 请求内同步完成 Stage A（Top 信源聚合）并冻结分类 task 清单，然后把「按信源分类」和「按信源×文章类型组合」分别落成独立持久化任务；父 run 只承担快照、计数聚合和下游版本边界，不再由一个长 Actor 串行跑完 A/B/C。

**Architecture:** 公共 `prepare_skeleton_run` 完成 Stage A 并一次短事务写入 `classification` 清单；人工 POST 同步调用，月调度由短 Planner 调用。分类 task 在 `skeleton_task` 队列内按信源认领执行，成功后在同一短事务里增量插入该信源的 `combo` task 并原子加父计数；组合 task 同样在 `skeleton_task` 队列内按「信源×文章类型」认领，复用进程级 Chromium 单例执行 Agent 抓取，成功/失败都在短事务内更新 guide、task 终态和父计数，并尝试 CAS 收敛父终态。`skeleton_analysis` 队列只保留批次扫描、短 Planner 和周期 reconciliation。

**Tech Stack:** Python 3.11、FastAPI、SQLAlchemy 2.0、Alembic、Dramatiq、APScheduler、Playwright（Chromium）、PostgreSQL/SQLite、pytest、Docker Compose。

## Global Constraints

- 必须遵守 [SPEC.md](./SPEC.md)；冲突时以用户当次确认和 SPEC 为准。
- 可自动验证的业务行为必须 Red-Green TDD；先记录目标失败，再做最小实现。
- LLM、网页抓取（httpx/Playwright）、Dramatiq send 均不得位于数据库写事务内。
- task 消息只携带正整数 `task_id`；测试只使用 SQLite、Stub broker、Fake LLM 和 Fake Playwright/Chromium，不连接真实 Redis/LLM/浏览器，不产生付费请求或真实网络访问。
- 新增模块不得与旧长流水线并行形成两个事实来源；切换测试通过后删除旧 `analyze_skeleton_run` 长 Actor 与进程内 `_gather_combos_bounded` asyncio 并发路径。
- 父计数并发更新一律使用 SQL 原子加/条件更新（`UPDATE ... WHERE`），禁止 ORM 读出-修改-写回；任一原子更新影响行数为 0 时整事务回滚。
- `geo_skeleton_task` 只承担状态、输入快照和分发台账；业务结果继续只写 `geo_skeleton_url_classification` 与 `geo_skeleton_article_guide`。
- 本仓库没有生成文章工作台前端实现；本计划不新建前端页面，只完成后端契约与对接文档。
- 所有后端命令使用 `backend/.venv/bin/python` 或 `backend/.venv/bin/alembic`；单次 pytest 执行预算不超过 60 秒，超时按目录/文件分组执行。
- 保护当前工作树中其他未提交改动；实施前后检查 `git status --short`，不做无关重构。
- 未经用户明确要求，不创建/切换分支，不 commit、push 或创建 PR。
- 源码验收通过后执行 `codegraph status && codegraph sync && codegraph status`；索引失败单独报告，不推翻已通过测试。
- **迁移编号需在实施前核实**：写作本计划时数据库真实单头为 `geo_monitoring_0042`。若 [2026-08-12-优化分析逐问题任务化与同步初始化](../2026-08-12-优化分析逐问题任务化与同步初始化/PLAN.md) 的 `geo_generate_0007` 迁移已先落地，本计划 Task 1 的 `down_revision` 改为 `geo_generate_0007`，`revision` 顺延为 `geo_generate_0008`；否则维持本计划写定的 `revision=geo_generate_0007`、`down_revision=geo_monitoring_0042`。执行前先跑 `backend/.venv/bin/alembic -c backend/alembic.ini heads` 确认当前单头再落笔。

---

## File Structure

### 新增文件

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/skeleton/preparation.py` | 公共 run 初始化：Stage A + 冻结快照 + 创建分类 task manifest |
| `backend/app/geo_generate/services/skeleton/classification_execution.py` | 单信源认领、复用/LLM 分类、增量插入 combo task、原子计数 |
| `backend/app/geo_generate/services/skeleton/combo_execution.py` | 单组合认领、Agent 抓取、写 guide、原子计数、CAS finalize |
| `backend/app/geo_generate/services/skeleton/dispatch.py` | send-then-confirm 首投与补投（分类/组合两种 lease） |
| `backend/app/geo_generate/services/skeleton/reconciliation.py` | lease 恢复、计数修复、父终态收敛、stale Planner 恢复 |
| `backend/app/geo_generate/agents/chromium_process_runtime.py` | 进程级 Chromium 单例惰性构建与访问入口 |
| `backend/app/geo_generate/repositories/skeleton_tasks.py` | `geo_skeleton_task` 表查询、CAS 认领、分发台账 |
| `backend/alembic/versions/20260813_0044-geo_generate_0007_skeleton_tasks.py` | `combo_failed`、`geo_skeleton_task` 表、部分唯一索引 |
| `backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py` | 迁移结构、check 约束、部分唯一索引、非终态拒绝 |
| `backend/tests/geo_generate/skeleton/test_skeleton_tasks_repository.py` | task 仓储 CAS、分发台账、租户/软删除隔离 |
| `backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py` | 父 run 原子计数、CAS finalize、状态机五种终态 |
| `backend/tests/geo_generate/skeleton/test_skeleton_preparation.py` | Stage A 同步初始化、零信源、受控失败、重复 Planner |
| `backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py` | 单信源分类成功/失败/复用/幂等/fencing |
| `backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py` | 单组合成功/业务跳过/基础设施失败/fencing |
| `backend/tests/geo_generate/skeleton/test_skeleton_task_dispatch.py` | 发送确认、失败台账、重复消息、按 kind 选路由 |
| `backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py` | 漏投、lease 恢复、stale Planner、计数修复、遗漏 finalize |
| `backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py` | 进程级单例惰性构建、跨调用复用、按调用传入白名单 |

### 修改文件

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_generate/models.py` | `SkeletonAnalysisRun.combo_failed`、新增 `SkeletonTask` |
| `backend/app/geo_generate/agents/playwright_runtime.py` | `render_html` 按调用接收 `security_policy`，不再在构造函数绑定 |
| `backend/app/geo_generate/agents/fetch_tool.py` | `TieredUrlFetcher.fetch_once` 调 `render_html` 时显式传入自身白名单策略 |
| `backend/app/geo_generate/repositories/skeleton.py` | 初始化 CAS 认领、原子计数、CAS finalize、`combo_failed` 纳入约束 |
| `backend/app/geo_generate/services/skeleton/pipeline.py` | 收敛为兼容导出 + `create_skeleton_run`/`enqueue_skeleton_batch`；移除长流水线执行体 |
| `backend/app/worker/actors/skeleton_analysis.py` | 短 Planner、分类 Actor、组合 Actor、reconciliation Actor；删除 `analyze_skeleton_run` |
| `backend/app/scheduler/jobs.py` / `backend/app/scheduler/main.py` | 注册 60 秒骨架 reconciliation 任务 |
| `backend/app/geo_generate/schemas/articles.py` | `SkeletonAnalysisRunResponse` 增加计数/耗时/错误字段 |
| `backend/app/geo_generate/api/skeleton_analysis.py` | 摘要改为「同步初始化」，返回扩展响应 |
| `backend/app/core/config.py` | 新增分类/组合/reconcile 配置，移除 `AGENT_CONCURRENCY` 与旧 Actor 时限 |
| `backend/app/core/nacos_config.py` | 动态配置白名单同步增删 |
| `.env.example` / `docker-compose.yml` / `README.md` | 独立 `worker-skeleton-task` 与发布/观测说明 |
| `backend/scripts/geo_generate/run_skeleton_analysis_project.py` | 改为调用新 preparation + 任务执行路径 |
| `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py` | 改写/裁剪为新组件回归，删除长流水线专属用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_batch.py` | 批次投递目标改为短 Planner |
| `backend/tests/geo_generate/skeleton/test_skeleton_actor.py` | 覆盖新 Actor 集合，删除旧长 Actor 断言 |
| `backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py` | 响应契约改为同步初始化计数字段 |
| `backend/tests/geo_generate/skeleton/test_skeleton_repository.py` | 补充 `combo_failed`、`get_in_progress_run` 不受影响的回归 |
| `backend/tests/geo_generate/skeleton/test_skeleton_models.py` | `combo_failed`、`SkeletonTask` 约束与索引 |
| `backend/tests/geo_generate/skeleton/test_skeleton_config.py` | 新/旧配置项断言 |
| `backend/tests/geo_generate/skeleton/test_playwright_runtime.py` | `render_html(url, security_policy=...)` 契约 |
| `backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py` | 适配新 `render_html` 调用签名 |
| `backend/tests/test_config.py` / `backend/tests/test_nacos_config.py` / `backend/tests/test_deployment_contract.py` | 新配置默认值、跨字段校验、Compose Worker 契约 |
| `backend/tests/test_migration_baseline.py` | Alembic 单 head 延伸到本迁移 |
| `backend/tests/geo_generate/test_publication_candidates.py` | 骨架 `combo_failed>0` 不阻断可用 run 选取的回归 |
| `docs/geo-generate/FEATURE_CHANGES.md` 及关联主题文档 | 实施后同步产品、API、数据库和运维契约 |

---

## Task 1: 增加 `combo_failed` 字段、`geo_skeleton_task` 表与迁移

**Files:**

- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/alembic/versions/20260813_0044-geo_generate_0007_skeleton_tasks.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_models.py`
- Modify: `backend/tests/test_migration_baseline.py`

**Migration identity:** `revision = "geo_generate_0007"`；`down_revision = "geo_monitoring_0042"`（见 Global Constraints 的编号核实要求）。不新增外键，与现有生成工作台表一致。

- [ ] **Step 1: 写模型和迁移 RED 测试**

覆盖：

- `SkeletonAnalysisRun.combo_failed` 默认 `0`，且 `combo_succeeded + combo_skipped + combo_failed <= combo_total` check 约束生效。
- `SkeletonTask` 字段、`kind` check 约束、部分唯一索引、四个必要索引均存在。
- Alembic 仍为单 head，本迁移直接接在当前真实单头之后。
- online upgrade 时若存在 `pending/running` 骨架 run，迁移显式拒绝并抛出明确错误。
- 历史终态 run 迁移后 `combo_failed=0`，不改动其 `combo_skipped`。

```python
def test_skeleton_task_kind_check_constraint(db):
    project = _create_project(db)
    run = _seed_run(db, project_id=project.id, status="running")
    with pytest.raises(IntegrityError):
        db.execute(
            insert(SkeletonTask).values(
                run_id=run.id,
                project_id=project.id,
                tenant_id=project.tenant_id,
                kind="classification",
                normalized_domain="example.com",
                article_type_code="how_to",  # 分类 task 必须为 NULL
                input_snapshot={},
                status="pending",
            )
        )
        db.flush()
```

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_models.py \
  backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py \
  backend/tests/test_migration_baseline.py
```

Expected: FAIL，缺少新字段/新表/迁移。

- [ ] **Step 3: 在 ORM 增加结构**

`SkeletonAnalysisRun` 增加：

```python
combo_failed: Mapped[int] = mapped_column(
    Integer, default=0, server_default="0", nullable=False
)
```

`__table_args__` 的 `combo_succeeded + combo_skipped <= combo_total` 类约束改为完整版（SPEC §6.1）：

```python
CheckConstraint(
    "source_count >= 0 AND url_total >= 0 AND url_classified >= 0"
    " AND url_classification_failed >= 0"
    " AND url_classified + url_classification_failed <= url_total"
    " AND combo_total >= 0 AND combo_succeeded >= 0"
    " AND combo_skipped >= 0 AND combo_failed >= 0"
    " AND combo_succeeded + combo_skipped + combo_failed <= combo_total",
    name="ck_geo_skeleton_analysis_run_counters",
),
```

新增 `SkeletonTask`：

```python
class SkeletonTask(BaseModel):
    __tablename__ = "geo_skeleton_task"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('classification','combo')",
            name="ck_geo_skeleton_task_kind",
        ),
        CheckConstraint(
            "(kind = 'classification' AND article_type_code IS NULL)"
            " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
            name="ck_geo_skeleton_task_article_type_by_kind",
        ),
        CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_skeleton_task_status",
        ),
        Index(
            "uq_geo_skeleton_task_classification_domain",
            "run_id", "normalized_domain",
            unique=True,
            postgresql_where=text("kind = 'classification' AND is_deleted = false"),
            sqlite_where=text("kind = 'classification' AND is_deleted = 0"),
        ),
        Index(
            "uq_geo_skeleton_task_combo_domain_type",
            "run_id", "normalized_domain", "article_type_code",
            unique=True,
            postgresql_where=text("kind = 'combo' AND is_deleted = false"),
            sqlite_where=text("kind = 'combo' AND is_deleted = 0"),
        ),
        Index("ix_geo_skeleton_task_run_kind_status", "run_id", "kind", "status", "id"),
        Index("ix_geo_skeleton_task_dispatch_due", "status", "next_dispatch_at", "id"),
        Index("ix_geo_skeleton_task_lease_due", "status", "lease_expires_at", "id"),
        Index("ix_geo_skeleton_task_tenant_project", "tenant_id", "project_id"),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    article_type_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    site_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    article_type_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_snapshot: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default="pending", nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(
        SmallInteger, default=0, server_default="0", nullable=False
    )
    dispatch_attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_dispatch_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
```

Check 约束按 SPEC §6.2 显式加括号（比 SPEC 原文更明确，避免评审歧义；SQL 求值结果一致）。

- [ ] **Step 4: 实现 dialect-safe 迁移**

1. online 模式先查询 `geo_skeleton_analysis_run` 是否存在 `pending/running`，非零则 `RuntimeError` 拒绝；offline `--sql` 模式不尝试读结果。
2. 用 `batch_alter_table` 给 `geo_skeleton_analysis_run` 加 `combo_failed` 列并重建计数 check（兼容 SQLite）。
3. 创建 `geo_skeleton_task` 表、两个部分唯一索引和四个普通索引；JSON 列用 `JSONB().with_variant(JSON(), "sqlite")`。
4. downgrade：先删 `geo_skeleton_task` 表和索引，再把计数 check 还原为不含 `combo_failed` 的旧版本，最后删 `combo_failed` 列；文档注明该 downgrade 会丢失组合失败粒度。

- [ ] **Step 5: 运行 GREEN 和 Alembic 静态验证**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_models.py \
  backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py \
  backend/tests/test_migration_baseline.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

Expected: PASS；唯一 head 为本迁移 revision；生成 SQL 成功且无硬编码数据库地址。

---

## Task 2: 实现父 run 原子计数/CAS 原语与 `skeleton_tasks` 仓储

**Files:**

- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Create: `backend/app/geo_generate/repositories/skeleton_tasks.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_tasks_repository.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`

**Interfaces（`skeleton.py` 新增）:**

```python
def claim_pending_run_for_preparation(
    db: Session, *, run_id: int, started_at: datetime
) -> SkeletonAnalysisRun | None: ...

def commit_preparation_manifest(
    db: Session,
    run: SkeletonAnalysisRun,
    *,
    source_count: int,
    url_total: int,
    params: dict,
    status: Literal["running", "succeeded"],
) -> SkeletonAnalysisRun: ...

def atomic_increment_after_classification(
    db: Session,
    *,
    run_id: int,
    classified_delta: int,
    failed_delta: int,
    combo_delta: int,
) -> bool: ...

def atomic_increment_after_combo(
    db: Session,
    *,
    run_id: int,
    succeeded_delta: int = 0,
    skipped_delta: int = 0,
    failed_delta: int = 0,
) -> bool: ...

def try_finalize_run(
    db: Session, *, run_id: int, now: datetime
) -> str | None: ...
```

**Interfaces（`skeleton_tasks.py`）:**

```python
@dataclass(frozen=True, slots=True)
class ClaimedSkeletonTask:
    task_id: int
    run_id: int
    kind: Literal["classification", "combo"]
    attempt_count: int

def create_classification_tasks(
    db: Session, rows: Sequence[dict]
) -> list[SkeletonTask]: ...

def get_by_id(db: Session, task_id: int) -> SkeletonTask | None: ...

def claim_pending_task(
    db: Session,
    task_id: int,
    *,
    kind: Literal["classification", "combo"],
    now: datetime,
    lease_expires_at: datetime,
    max_attempts: int,
) -> ClaimedSkeletonTask | None: ...

def insert_combo_tasks(db: Session, rows: Sequence[dict]) -> list[SkeletonTask]: ...

def list_due_dispatch(db: Session, *, now: datetime, limit: int) -> list[SkeletonTask]: ...

def list_expired_running(db: Session, *, now: datetime, limit: int) -> list[SkeletonTask]: ...

def record_dispatch_result(
    db: Session,
    task_id: int,
    *,
    sent: bool,
    at: datetime,
    next_dispatch_at: datetime,
    error_summary: dict | None,
) -> bool: ...

def reset_expired_to_pending(
    db: Session, task_id: int, *, now: datetime
) -> bool: ...

def fail_expired_task(
    db: Session, task_id: int, *, now: datetime, error_summary: dict
) -> bool: ...

def has_non_terminal_classification(db: Session, *, run_id: int) -> bool: ...

def aggregate_terminal_counts(
    db: Session, *, run_id: int
) -> tuple[int, int, int, int]:
    """返回 (classification_succeeded, classification_failed, combo_succeeded_or_skipped, combo_failed)。"""
```

- [ ] **Step 1: 写 RED 测试**

`test_skeleton_run_counters_repository.py` 至少覆盖：

- `claim_pending_run_for_preparation` 只在 `status='pending' AND started_at IS NULL` 时生效，命中后仍返回 `status='pending'`。
- `commit_preparation_manifest` 零信源直接写 `succeeded`，非零写 `running` 并落 `source_count/url_total/params`。
- `atomic_increment_after_classification` / `atomic_increment_after_combo` 在 `status != 'running'` 时不写入（返回 `False`）；两条并发调用（同一事务串行执行两次）结果为两者之和，验证累加语义而非覆盖赋值。
- `try_finalize_run` 五种终态：`0 task`（零信源分支不经过这里）、全成功 `succeeded`、部分成功 `partial_success`、全分类失败零 combo `failed`、分类未全部终态时不 finalize（返回 `None`）。
- `try_finalize_run` 对同一已终态 run 重复调用返回 `None`，不重复写 `completed_at`。

`test_skeleton_tasks_repository.py` 至少覆盖：

- 批量创建分类 task 顺序、`(run_id, normalized_domain)` 唯一、租户/软删除隔离。
- `claim_pending_task` 只认领 `status='pending' AND attempt_count < max_attempts`；认领后 `attempt_count+=1`、写 `lease_expires_at`、清空 `next_dispatch_at` 和旧 dispatch 失败摘要。
- 认领返回值携带本次 `attempt_count`，作为后续成功/失败事务的 fencing 值。
- `insert_combo_tasks` 与 `(run_id, normalized_domain, article_type_code)` 唯一约束。
- `record_dispatch_result` 成功/失败两条路径的字段变化，与 SPEC §12.1 完全一致。
- `has_non_terminal_classification` 在存在 `pending/running` 分类 task 时返回 `True`，全部 `succeeded/failed` 时返回 `False`。

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_tasks_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

- [ ] **Step 3: 实现原子计数与 CAS 原语**

`atomic_increment_after_classification`：

```python
def atomic_increment_after_classification(
    db: Session,
    *,
    run_id: int,
    classified_delta: int,
    failed_delta: int,
    combo_delta: int,
) -> bool:
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
        )
        .values(
            url_classified=SkeletonAnalysisRun.url_classified + classified_delta,
            url_classification_failed=(
                SkeletonAnalysisRun.url_classification_failed + failed_delta
            ),
            combo_total=SkeletonAnalysisRun.combo_total + combo_delta,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1
```

`atomic_increment_after_combo` 同构，按传入的 `succeeded_delta/skipped_delta/failed_delta` 只更新对应列（每次调用恰好一个 delta 非零）。

`try_finalize_run` 用「先读当前计数、再以计数全字段相等做乐观 CAS」的方式实现，SQLite 与 PostgreSQL 通用，不依赖 `SELECT ... FOR UPDATE`（SQLite 不支持行锁）：

```python
def try_finalize_run(db: Session, *, run_id: int, now: datetime) -> str | None:
    run = db.execute(
        select(SkeletonAnalysisRun).where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
        )
    ).scalar_one_or_none()
    if run is None:
        return None
    if skeleton_tasks_repo.has_non_terminal_classification(db, run_id=run_id):
        return None
    combo_done = run.combo_succeeded + run.combo_skipped + run.combo_failed
    if combo_done != run.combo_total:
        return None

    if (
        run.combo_succeeded == run.combo_total
        and run.url_classification_failed == 0
        and run.combo_skipped == 0
        and run.combo_failed == 0
    ):
        terminal = "succeeded"
        error_summary = None
    elif run.combo_succeeded > 0:
        terminal = "partial_success"
        error_summary = build_error_summary(
            message="partial_success", stage="pipeline"
        )
    else:
        terminal = "failed"
        error_summary = build_error_summary(
            message="no_combo_succeeded", stage="pipeline"
        )

    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
            SkeletonAnalysisRun.combo_succeeded == run.combo_succeeded,
            SkeletonAnalysisRun.combo_skipped == run.combo_skipped,
            SkeletonAnalysisRun.combo_failed == run.combo_failed,
            SkeletonAnalysisRun.combo_total == run.combo_total,
            SkeletonAnalysisRun.url_classification_failed
            == run.url_classification_failed,
        )
        .values(status=terminal, completed_at=now, error_summary=error_summary)
    )
    db.flush()
    if int(result.rowcount or 0) != 1:
        return None
    return terminal
```

对全字段相等的 WHERE 保证：若在「读」和「写」之间有另一个并发事务已经改变了这些列（例如刚好也完成了收敛），本次 UPDATE 影响 0 行，安全返回 `None`——调用方（分类/组合成功或失败事务）无需重试，因为触发那次变化的事务自己也会调用一次 `try_finalize_run`。

- [ ] **Step 4: 实现 task 仓储最小 API**

`claim_pending_task` 使用条件 UPDATE + `RETURNING`（或 UPDATE 后按 `rowcount` 判定再单独 `SELECT`，SQLite 需要后者）：

```python
def claim_pending_task(
    db: Session,
    task_id: int,
    *,
    kind: str,
    now: datetime,
    lease_expires_at: datetime,
    max_attempts: int,
) -> ClaimedSkeletonTask | None:
    result = db.execute(
        update(SkeletonTask)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.kind == kind,
            SkeletonTask.status == "pending",
            SkeletonTask.attempt_count < max_attempts,
            SkeletonTask.is_deleted.is_(False),
        )
        .values(
            status="running",
            attempt_count=SkeletonTask.attempt_count + 1,
            lease_expires_at=lease_expires_at,
            next_dispatch_at=None,
            error_summary=None,
            started_at=func.coalesce(SkeletonTask.started_at, now),
        )
    )
    if int(result.rowcount or 0) != 1:
        db.flush()
        return None
    db.flush()
    row = db.get(SkeletonTask, task_id)
    return ClaimedSkeletonTask(
        task_id=task_id,
        run_id=int(row.run_id),
        kind=kind,
        attempt_count=int(row.attempt_count),
    )
```

- [ ] **Step 5: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_tasks_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

---

## Task 3: Playwright 运行时改为按调用传入白名单策略

**Files:**

- Modify: `backend/app/geo_generate/agents/playwright_runtime.py`
- Modify: `backend/app/geo_generate/agents/fetch_tool.py`
- Modify: `backend/tests/geo_generate/skeleton/test_playwright_runtime.py`
- Modify: `backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py`

**Contract:** `PlaywrightRuntime` 不再在构造函数持有 `security_policy`；`render_html` 新增必填关键字参数 `security_policy`，每次调用使用调用方传入的白名单，为后续「进程级单例、跨 run/跨 combo 复用」做准备。此任务只做接口重构，不改变进程级单例本身（单例在 Task 6 引入）。

- [ ] **Step 1: 写 RED 测试**

```python
async def test_render_html_uses_per_call_security_policy(monkeypatch):
    runtime = PlaywrightRuntime(
        timeout_seconds=5,
        concurrency=1,
        max_html_bytes=10_000,
        factory=_fake_playwright_factory,
    )
    policy_a = UrlSecurityPolicy({"https://a.example/x"}, _resolver)
    policy_b = UrlSecurityPolicy({"https://b.example/y"}, _resolver)

    await runtime.render_html("https://a.example/x", security_policy=policy_a)
    # 第二次调用换白名单：验证 route_request 校验用的是这次传入的 policy_b，
    # 不是构造时留存的任何策略。
    with pytest.raises(FetchSecurityError):
        await runtime.render_html("https://a.example/x", security_policy=policy_b)
```

另断言 `PlaywrightRuntime.__init__` 不再接受 `security_policy` 参数（旧签名调用应 `TypeError`）。

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_playwright_runtime.py \
  backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py
```

Expected: FAIL，当前 `render_html(self, url)` 不接受 `security_policy`。

- [ ] **Step 3: 修改 `PlaywrightRuntime`**

移除构造函数的 `security_policy` 参数；`render_html` 签名改为：

```python
async def render_html(
    self, url: str, *, security_policy: UrlSecurityPolicy
) -> RenderedPage:
    await self._ensure_browser()
    assert self._browser is not None
    async with self._semaphore:
        aborted: list[str] = []

        async def route_request(route: Any) -> None:
            req_url = route.request.url
            try:
                await security_policy.validate_network_target(req_url)
            except FetchSecurityError:
                aborted.append(req_url)
                await route.abort()
                return
            await route.continue_()
        # ... 其余逻辑不变（context/page/goto/close）
```

类 docstring 从「单 run 复用一个 Chromium」改为「跨调用复用一个 Chromium；安全策略按调用隔离」。

- [ ] **Step 4: 更新 `TieredUrlFetcher`**

```python
async def fetch_once(self, url: str) -> FetchOutcome:
    await self._security.validate_allowed_url(url)
    ...
    try:
        rendered = await self._playwright.render_html(
            url, security_policy=self._security
        )
    except (FetchSecurityError, PlaywrightFetchError) as exc:
        fallback_error = exc.code
    ...
```

- [ ] **Step 5: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_playwright_runtime.py \
  backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py \
  backend/tests/geo_generate/skeleton/test_skeleton_agent.py
```

Expected: PASS；`pipeline.py` 中 `_run_combos_async` 对 `runtime.render_html` 的间接调用（经 `TieredUrlFetcher`）本任务暂不修改调用方，Task 5/6 重写该调用方时一并处理。

---

## Task 4: 实现 `preparation.py` 与人工 POST 同步初始化

**Files:**

- Create: `backend/app/geo_generate/services/skeleton/preparation.py`
- Modify: `backend/app/geo_generate/services/skeleton/pipeline.py`
- Modify: `backend/app/geo_generate/schemas/articles.py`
- Modify: `backend/app/geo_generate/api/skeleton_analysis.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_preparation.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py`

**Interfaces:**

```python
@dataclass(frozen=True, slots=True)
class PreparationResult:
    run_id: int
    status: Literal["running", "succeeded", "failed", "skipped"]
    source_count: int
    url_total: int
    elapsed_ms: int

def prepare_skeleton_run(
    session_factory: Callable[[], Session],
    run_id: int,
    *,
    dispatch: Callable[[Sequence[int]], None] | None = None,
    settings: Any | None = None,
) -> PreparationResult: ...
```

`dispatch` 接收的是本轮新建分类 task 的 ID 序列，不是 run ID。生产默认 `session_factory=SessionLocal`；测试显式注入 fixture factory。

- [ ] **Step 1: 写 preparation RED 测试**

覆盖：

1. 有 20 个信源：返回 `running`，`source_count/url_total/params` 与 20 条分类 task 在返回前已提交；task 按 `normalized_domain` 稳定排序，`next_dispatch_at=now`。
2. task `input_snapshot` 含该信源全部 URL（`url/normalized_url/title/citation_count/ai_platform_counts/quoted_texts`），修改 `MonitorProject`/引用数据后已提交的快照不变。
3. 零信源：不建 task，父直接 `succeeded`，`combo_total=0`。
4. Stage A 抛出未捕获异常：父 `failed`，`error_summary` 脱敏，不建 task。
5. 重复 Planner 认领：第二次调用返回 `status="skipped"`，不重复建 task。
6. Stage A 读取阶段（`load_top_source_groups`）不持有写事务；只读 Session 与写事务分离。
7. `dispatch` 在 manifest commit 后调用；单条发送失败不回滚 manifest，父仍为 `running`。
8. `elapsed_ms >= 0`，`PreparationResult.source_count/url_total` 与落库值一致。

```python
def test_prepare_skeleton_run_creates_classification_manifest(db, session_factory):
    project = _create_project(db)
    _seed_citations(db, project_id=project.id, domains=20, urls_per_domain=3)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    dispatched: list[int] = []
    result = prepare_skeleton_run(
        session_factory, run.id, dispatch=dispatched.extend
    )

    assert result.status == "running"
    assert result.source_count == 20
    tasks = db.execute(
        select(SkeletonTask).where(SkeletonTask.run_id == run.id)
    ).scalars().all()
    assert len(tasks) == 20
    assert all(t.kind == "classification" for t in tasks)
    assert dispatched == [t.id for t in sorted(tasks, key=lambda t: t.id)]
```

- [ ] **Step 2: 写人工 API RED 测试**

```python
def test_api_returns_running_with_counts(client, db, monkeypatch):
    project = _create_project(db, name="skel-sync-ok")
    _seed_citations(db, project_id=project.id, domains=3, urls_per_domain=2)
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.skeleton_analysis.classify_skeleton_source.send",
        lambda task_id: dispatched.append(task_id),
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "running"
    assert data["source_count"] == 3
    assert data["url_total"] == 6
    assert data["combo_total"] == 0
    assert data["combo_succeeded"] == 0
    assert data["combo_skipped"] == 0
    assert data["combo_failed"] == 0
    assert data["initialization_elapsed_ms"] >= 0
    assert data["error_message"] is None
    assert len(dispatched) == 3
```

另断言零信源项目返回 `status="succeeded"`；`40948`/`50343` 冲突契约（复用现有 `test_trigger_manual_skeleton_run_rejects_in_progress` 等用例）保持不变；分类 Fake LLM 从未被调用。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_preparation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py
```

Expected: FAIL，现有人工 POST 只建 `pending` run 并投递长 Actor。

- [ ] **Step 4: 实现不改父状态的认领**

复用 Task 2 的 `claim_pending_run_for_preparation`：

```text
UPDATE geo_skeleton_analysis_run
SET started_at = :now
WHERE id = :run_id AND status = 'pending' AND started_at IS NULL
```

`started_at` 在此阶段表示「Planner 已认领」；父仍 `pending`，直到 manifest 事务按信源数转为 `running`/`succeeded`，使「非终态但尚无 task」可被 reconciliation 明确识别和恢复。

- [ ] **Step 5: 实现读阶段与 manifest 短事务**

1. 认领事务提交后，新只读 Session 执行 `load_top_source_groups`（Stage A），不持有写事务。
2. 构造分类 task 的 `input_snapshot`（按 SPEC §6.2 JSON 结构）和顶层 `site_name` 列。
3. 新 Session 的一个短事务内：重新校验父仍 `pending` 且尚无 task，批量写 task（`create_classification_tasks`，`next_dispatch_at=now`），再调用 `commit_preparation_manifest` 写 `source_count/url_total/params` 并转 `running`（有信源）或 `succeeded`（零信源）。
4. commit 后才执行首轮 `dispatch`；`dispatch` 内部逐条调用 `classify_skeleton_source.send(task_id)`，单条异常只记录日志不中断其余分发。

- [ ] **Step 6: 改造人工触发与响应 Schema**

`trigger_manual_skeleton_run` 建 `pending` run 并 commit 后，改为同步调用 `prepare_skeleton_run`（默认 `dispatch=lambda ids: [classify_skeleton_source.send(i) for i in ids]`），返回值改用 run 落库后的最新字段而非仅构造时的 `pending` 快照。

`SkeletonAnalysisRunResponse` 增加：

```python
source_count: int
url_total: int
combo_total: int
combo_succeeded: int
combo_skipped: int
combo_failed: int
initialization_elapsed_ms: int
error_message: str | None
```

`error_message` 只从父 `error_summary.message` 脱敏投影。API `summary` 从「人工触发骨架分析（异步）」改为「人工触发骨架分析（同步初始化，分类与组合异步执行）」。

- [ ] **Step 7: 增加结构化日志并运行 GREEN**

日志含 `run_id/project_id/trigger_type/source_count/url_total/elapsed_ms`，不含 URL 正文或引用片段。

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_preparation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py
```

Expected: PASS；所有人工触发用例在返回前已冻结快照且未调用分类 LLM。

---

## Task 5: 实现按信源分类 Worker

**Files:**

- Create: `backend/app/geo_generate/services/skeleton/classification_execution.py`
- Modify: `backend/app/geo_generate/repositories/skeleton_tasks.py`
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py`

**Interfaces:**

```python
def execute_classification_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    classify_llm_factory: Callable[[int, int, int | None], Any] | None = None,
    dispatch_combos: Callable[[Sequence[int]], None] | None = None,
    settings: Any | None = None,
) -> Literal["succeeded", "failed", "skipped"]: ...
```

`classify_llm_factory(run_id, project_id, tenant_id) -> GenerateLlm` 默认复用 `pipeline._build_default_skeleton_classify_llm`；`dispatch_combos` 接收新建 combo task ID 序列。

- [ ] **Step 1: 写 RED 测试**

用两个互不依赖的信源 task，覆盖：

- 单条成功：全部 URL 分类成功，写全部 `geo_skeleton_url_classification` 行、task `succeeded`、按 `article_type_code` 分组插入 combo task、父 `url_classified/combo_total` 原子加，提交后才 `dispatch_combos`。
- 分类结果 0 条有效类型：task 仍 `succeeded`，不插入 combo task，`combo_total` 不变。
- 复用命中：`lookup_latest_successful_classifications` 命中的 URL 不调用 Fake LLM，`model_name` 取历史值；未命中的 URL 使用父 `params.classify_model` 冻结模型名。
- 基础设施失败（Fake LLM 抛未捕获异常）：task `failed`，快照内尚未成功分类的 URL 写 `article_type_code=NULL` 计入 `url_classification_failed`，不插入 combo task。
- 重复消息、终态 task、软删除 task 均返回 `"skipped"`，Fake LLM 调用数不增加。
- lease 过期后 attempt 1 恢复为 attempt 2；attempt 1 的迟到结果因 fencing 被拒绝，不重复写分类行、不重复加计数、不重复插 combo。
- 最后一个分类 task 成功且此时全部 combo（若已存在）都已终态：触发 `try_finalize_run` 收敛父终态；否则不 finalize。

```python
def test_execute_classification_task_success_creates_combo_tasks(
    db, session_factory
):
    run, task = _seed_classification_task(
        db, urls=[("https://a.example/1", "how_to"), ("https://a.example/2", "faq")]
    )
    fake_llm = FakeClassifyLlm(codes=["how_to", "faq"])
    dispatched: list[int] = []

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=dispatched.extend,
    )

    assert outcome == "succeeded"
    db.expire_all()
    combos = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id, SkeletonTask.kind == "combo"
        )
    ).scalars().all()
    assert {c.article_type_code for c in combos} == {"how_to", "faq"}
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.url_classified == 2
    assert refreshed.combo_total == 2
    assert dispatched == [c.id for c in sorted(combos, key=lambda c: c.id)]
```

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py
```

- [ ] **Step 3: 实现认领和事务外工作**

1. 短事务 `claim_pending_task(kind="classification")`，提交后保存 `(task_id, run_id, attempt_count)`。
2. 新 Session 读取 task → run → project 归属与未删除状态；越权或缺失时按 `"failed"` 处理并写脱敏摘要（不得静默 `"skipped"`）。
3. 复用现有 `lookup_latest_successful_classifications` 排除本 `run_id`；未命中 URL 用 `SourceGroup`（从 `input_snapshot` 重建）调用 `classify_source_urls`。
4. LLM 调用全部位于写事务外。

- [ ] **Step 4: 实现带 fencing 的成功事务**

同一短事务：

1. 条件确认 task 仍为 `status='running' AND attempt_count=:claimed_attempt`（否则整体跳过，视为迟到 attempt）。
2. `bulk_insert_classifications` 写该信源全部分类行。
3. task 转 `succeeded`，清 lease/error，写 `completed_at`。
4. 按有效 `article_type_code` 分组，调用 `insert_combo_tasks` 写新 combo task（`input_snapshot` 为该类型 URL 子集，`next_dispatch_at=now`）。
5. `atomic_increment_after_classification(classified_delta, failed_delta, combo_delta=len(新combo))`；影响行数为 0（父已非 `running`）则整个事务回滚，不写业务行。
6. 调用 `try_finalize_run`（此处大概率不会命中，因为刚插入的 combo 还是 `pending`，仅在 `combo_delta=0` 且这是最后一个分类 task 时才可能生效）。

提交后再对新 combo task 调 `dispatch_combos`。

- [ ] **Step 5: 实现失败事务**

1. fencing 后把该信源快照内尚未成功写分类行的 URL，作为 `article_type_code=NULL` 写入 `geo_skeleton_url_classification`（保留可复用查询的一致性）。
2. task 转 `failed`，写 `build_error_summary` 脱敏摘要。
3. `atomic_increment_after_classification(classified_delta=0, failed_delta=快照URL数, combo_delta=0)`。
4. 不插入 combo task。
5. 调用 `try_finalize_run`。

- [ ] **Step 6: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classify_llm_factory.py
```

---

## Task 6: 实现按组合 Worker 与进程级 Chromium

**Files:**

- Create: `backend/app/geo_generate/agents/chromium_process_runtime.py`
- Create: `backend/app/geo_generate/services/skeleton/combo_execution.py`
- Modify: `backend/app/geo_generate/repositories/skeleton_tasks.py`
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Create: `backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py`

**Interfaces:**

```python
# chromium_process_runtime.py
def get_process_playwright_runtime(settings: Any | None = None) -> PlaywrightRuntime:
    """进程内惰性单例：首次调用创建，之后跨调用复用同一 Chromium。"""

def reset_process_playwright_runtime_for_tests() -> None:
    """仅测试用：清空模块级单例，避免测试间共享浏览器状态。"""

# combo_execution.py
def execute_combo_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    agent_model: Any | None = None,
    fetcher_factory: FetcherFactory | None = None,
    chromium_provider: Callable[[], PlaywrightRuntime] | None = None,
    settings: Any | None = None,
) -> Literal["succeeded", "failed", "skipped"]: ...
```

- [ ] **Step 1: 写进程级 Chromium RED 测试**

```python
def test_get_process_playwright_runtime_reuses_instance(monkeypatch):
    reset_process_playwright_runtime_for_tests()
    created: list[int] = []

    def _factory():
        created.append(1)
        return FakePlaywright()

    monkeypatch.setattr(
        "app.geo_generate.agents.chromium_process_runtime._build_runtime",
        lambda settings: PlaywrightRuntime(
            timeout_seconds=5, concurrency=1, max_html_bytes=1_000, factory=_factory
        ),
    )
    first = get_process_playwright_runtime(settings=_fake_settings())
    second = get_process_playwright_runtime(settings=_fake_settings())
    assert first is second
```

- [ ] **Step 2: 写组合执行 RED 测试**

覆盖：

- 单条成功：Agent 返回 `succeeded`，写 `fetch_status/fetch_method`、插入 `guide.status=succeeded`、combo task `succeeded`、父 `combo_succeeded+=1`，并在此时（若分类全终态且计数收敛）触发 `try_finalize_run`。
- 业务跳过（Agent 返回 `skipped`，`skip_reason` 为现有既定值）：guide `status=skipped`，combo task 仍 **`succeeded`**，父 `combo_skipped+=1`，不计入 `combo_failed`。
- 基础设施/lease 耗尽失败：combo task `failed`，父 `combo_failed+=1`，不写 `guide.status=succeeded`。
- fencing：迟到 attempt 不重复写 guide、不重复加计数。
- 重复消息、终态/软删除 task 返回 `"skipped"`。
- 两个不同 combo 的成功/失败互不影响（各自独立事务）。
- 使用 `chromium_provider` 注入 Fake Playwright 单例：同一 provider 被两个 combo 调用复用同一实例，且第二次调用使用第二个 combo 自己的 URL 白名单（验证 Task 3 的 per-call policy 生效，不会读到第一个 combo 遗留的白名单）。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py \
  backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py
```

- [ ] **Step 4: 实现进程级单例**

```python
_runtime_lock = threading.Lock()
_runtime: PlaywrightRuntime | None = None

def _build_runtime(settings: Any) -> PlaywrightRuntime:
    executable = (
        getattr(settings, "GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH", "") or ""
    ).strip() or None
    return PlaywrightRuntime(
        timeout_seconds=float(
            getattr(settings, "GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS", 30)
        ),
        concurrency=int(
            getattr(settings, "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY", 3)
        ),
        executable_path=executable,
        max_html_bytes=int(
            getattr(settings, "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES", 2_000_000)
        ),
    )

def get_process_playwright_runtime(settings: Any | None = None) -> PlaywrightRuntime:
    global _runtime
    if _runtime is not None:
        return _runtime
    with _runtime_lock:
        if _runtime is None:
            cfg = settings if settings is not None else get_settings()
            _runtime = _build_runtime(cfg)
    return _runtime
```

`threading.Lock` 只防止同进程多线程重复初始化；D10 已要求 `skeleton_task` Worker `threads=1`，实际竞争窗口只在首次调用。模块 docstring 注明：`aclose()` 只在进程退出（`atexit`）调用，不由单条 task 关闭。

- [ ] **Step 5: 实现单组合认领与事务外工作**

1. 短事务 `claim_pending_task(kind="combo")`，lease 用 `GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS`。
2. 新 Session 读取 task → run → project 归属；从父 `params` 取冻结的 Agent 模型、`agent_max_steps`、抓取超时等（不使用运行时配置覆盖）。
3. 从 `chromium_provider()`（默认 `get_process_playwright_runtime`）取运行时；组合白名单 `UrlSecurityPolicy` 每次新建，仅含本 combo 快照 URL。
4. 调用现有 `analyze_combo`（`ComboInput`/`ComboUrlInput`/`analyze_combo` 不变）；`TieredUrlFetcher` 传入本 combo 的 `security_policy`。
5. httpx `AsyncClient` 仍按任务创建、任务结束时关闭；Playwright Runtime 不关闭。

- [ ] **Step 6: 实现成功/失败事务**

成功事务：

1. fencing。
2. 用 `_url_hash(normalized_url)` 反推每个抓取 URL 对应的 `SkeletonUrlClassification` 行，调用 `bulk_update_fetch_outcomes`。
3. `insert_guides`：Agent `status="succeeded"` → guide `succeeded`；业务 skip → guide `skipped`。
4. combo task → `succeeded`（无论 guide 是 succeeded 还是业务 skipped）。
5. `atomic_increment_after_combo(succeeded_delta=1)` 或 `(skipped_delta=1)`。
6. `try_finalize_run`。

失败事务（lease 耗尽或未捕获异常，且**不能**确定性归为现有 `skip_reason`）：

1. combo task → `failed`，写脱敏摘要。
2. `atomic_increment_after_combo(failed_delta=1)`。
3. 不写 `guide.status=succeeded`。
4. `try_finalize_run`。

- [ ] **Step 7: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py \
  backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py \
  backend/tests/geo_generate/skeleton/test_skeleton_agent.py \
  backend/tests/geo_generate/skeleton/test_fetch_ledger.py
```

---

## Task 7: 实现 send-then-confirm 分发、两类 Actor 与短 Planner，删除旧长 Actor

**Files:**

- Create: `backend/app/geo_generate/services/skeleton/dispatch.py`
- Modify: `backend/app/worker/actors/skeleton_analysis.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_task_dispatch.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_actor.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_batch.py`

**Actor contract:**

```python
@dramatiq.actor(queue_name="skeleton_analysis", max_retries=0, time_limit=240_000)
def prepare_skeleton_run(run_id: int) -> None: ...

@dramatiq.actor(
    queue_name="skeleton_task",
    max_retries=0,
    time_limit=skeleton_classify_actor_time_limit_ms(),
)
def classify_skeleton_source(task_id: int) -> None: ...

@dramatiq.actor(
    queue_name="skeleton_task",
    max_retries=0,
    time_limit=skeleton_combo_actor_time_limit_ms(),
)
def analyze_skeleton_combo(task_id: int) -> None: ...

@dramatiq.actor(queue_name="skeleton_analysis", max_retries=0)
def run_skeleton_analysis_batch() -> dict: ...
```

**命名冲突提示：** Actor 名 `prepare_skeleton_run` 与服务函数 `app.geo_generate.services.skeleton.preparation.prepare_skeleton_run` 同名。Worker 模块导入时必须别名，例如：

```python
from app.geo_generate.services.skeleton.preparation import (
    prepare_skeleton_run as _prepare_skeleton_run_service,
)
```

再在 `@dramatiq.actor` 装饰的 `prepare_skeleton_run(run_id)` 函数体内调用 `_prepare_skeleton_run_service(...)`，避免装饰器覆盖导入名。

- [ ] **Step 1: 写 dispatch RED 测试**

覆盖：

- send 成功后才写 `dispatched_at`，`dispatch_attempt_count+=1`；分类 task 的 `next_dispatch_at=now+GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS`，组合 task 用 `GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS`，并清理旧 dispatch 失败摘要。
- send 失败：`dispatch_attempt_count+=1`，`dispatched_at` 保留最近一次确认值（首次失败为 `NULL`），`next_dispatch_at=now+60s`，记录脱敏 dispatch 摘要。
- `dispatch_task_ids` 按 task 的 `kind` 自动路由到 `send_classification` 或 `send_combo`，调用方无需自行区分。
- 一条 send 失败不阻断同批其余 task。
- 负数/0/非整数 task ID 不进入服务层。

```python
def test_dispatch_routes_by_kind_and_uses_matching_lease(db, session_factory):
    classification_task = _seed_pending_classification_task(db)
    combo_task = _seed_pending_combo_task(db)
    sent_classification: list[int] = []
    sent_combo: list[int] = []

    result = dispatch_task_ids(
        session_factory,
        [classification_task.id, combo_task.id],
        send_classification=sent_classification.append,
        send_combo=sent_combo.append,
    )

    assert result.sent == 2
    assert sent_classification == [classification_task.id]
    assert sent_combo == [combo_task.id]
    db.expire_all()
    refreshed_classification = db.get(SkeletonTask, classification_task.id)
    refreshed_combo = db.get(SkeletonTask, combo_task.id)
    assert refreshed_classification.next_dispatch_at > refreshed_combo.dispatched_at
```

- [ ] **Step 2: 写 Actor RED 测试**

- `prepare_skeleton_run` Actor 只调用 preparation 服务，不构建分类 LLM 或 Agent 模型。
- `classify_skeleton_source`/`analyze_skeleton_combo` Actor 分别只调 `execute_classification_task(task_id)`/`execute_combo_task(task_id)`，队列为 `skeleton_task`，`max_retries=0`，time limit 来自各自新配置。
- 业务 `failed/skipped` 不误报 `succeeded`；未捕获异常记录 `exc_type` 后重抛（含 `TimeLimitExceeded` 对齐旧行为）。
- `run_skeleton_analysis_batch` 只负责扫描项目和投递 `prepare_skeleton_run`，不等子任务、不调用分类 LLM。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_task_dispatch.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py
```

- [ ] **Step 4: 实现 `dispatch_task_ids`**

```python
def dispatch_task_ids(
    session_factory: Callable[[], Session],
    task_ids: Sequence[int],
    *,
    send_classification: Callable[[int], None],
    send_combo: Callable[[int], None],
    settings: Any | None = None,
) -> DispatchResult: ...
```

每个 task 独立 send 和独立确认事务；不把 broker send 包进数据库事务；单条失败不终止整批。固定安全常量 `_DISPATCH_RETRY_SECONDS=60`（不新增低价值运行配置）；lease 秒数按 task `kind` 从 settings 读取。

- [ ] **Step 5: 实现三类 Actor 并删除旧长 Actor**

- 新增 `prepare_skeleton_run`、`classify_skeleton_source`、`analyze_skeleton_combo` 三个 Actor；分类/组合 Actor 各自的 `dispatch_combos`/首轮 `dispatch` 通过闭包绑定 `dispatch_task_ids(session_factory, ids, send_classification=classify_skeleton_source.send, send_combo=analyze_skeleton_combo.send)`。
- `run_skeleton_analysis_batch` 保留，`enqueue_skeleton_batch` 的 `dispatch` 参数改为 `prepare_skeleton_run.send`。
- 删除 `analyze_skeleton_run` Actor 与 `skeleton_actor_time_limit_ms`；新增 `skeleton_classify_actor_time_limit_ms(settings=None)` 与 `skeleton_combo_actor_time_limit_ms(settings=None)`。

- [ ] **Step 6: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_task_dispatch.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py
```

---

## Task 8: 实现 reconciliation 与调度注册

**Files:**

- Create: `backend/app/geo_generate/services/skeleton/reconciliation.py`
- Modify: `backend/app/worker/actors/skeleton_analysis.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/app/scheduler/main.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py`

**Interfaces:**

```python
@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    dispatched: int = 0
    reset_expired: int = 0
    failed_expired: int = 0
    planners_dispatched: int = 0
    counters_repaired: int = 0
    runs_finalized: int = 0

def reconcile_skeleton_tasks(
    session_factory: Callable[[], Session],
    *,
    now: datetime,
    dispatch_tasks: Callable[[Sequence[int]], None],
    dispatch_planner: Callable[[int], None],
    task_limit: int,
    run_limit: int,
) -> ReconciliationResult: ...
```

`dispatch_tasks` 由 Actor 层用 `functools.partial` 绑定 `dispatch_task_ids(session_factory, ids, send_classification=classify_skeleton_source.send, send_combo=analyze_skeleton_combo.send)` 构造，reconciliation 内部不感知 kind 路由细节。

- [ ] **Step 1: 写 reconciliation RED 测试**

覆盖：

1. `pending + next_dispatch_at <= now`（含分类与组合）被补投；未到期不重投。
2. 过期 `running + attempt_count < max`：CAS 回 `pending`，清 lease/`dispatched_at`，设 `next_dispatch_at=now`，随后补投。
3. 过期 `running + attempt_count >= max`：按 kind 走对应失败路径（分类补 `url_classification_failed` 且不建 combo；组合计 `combo_failed`），父计数各只增加一次。
4. `pending` run 尚无 task：`started_at IS NULL` 直接补投 `prepare_skeleton_run`；`started_at` 超过 300 秒未建 task 时先 CAS 清空 `started_at` 再补投；未超过时不抢占。
5. 人为篡改父计数后，以 task 终态数重算 `url_classified/url_classification_failed/combo_total/combo_succeeded/combo_skipped/combo_failed`。
6. 分类全终态且 combo 全终态但父仍 `running`：CAS 收敛为正确终态。
7. 单轮最多 200 task / 50 run，稳定排序，单条失败不影响后续项。

- [ ] **Step 2: 写 Scheduler/Actor RED 测试**

- `reconcile_skeleton_tasks` Actor 在 `skeleton_analysis` 队列，`max_retries=0`。
- APScheduler 用 `IntervalTrigger(seconds=GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS)`，固定 job id，`max_instances=1/coalesce=True`。
- callback 只 send reconciliation Actor，不在调度线程内直接扫数据库。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/scheduler
```

- [ ] **Step 4: 实现小批量修复**

每条 lease 转换、每个父修复都用独立短事务和条件 UPDATE；扫描 Session 不在 broker send 期间保持写事务。`combo_total` 以已插入 combo task 数为准，成功/跳过/失败以 combo task 终态为准，guide 行数只作交叉检查不参与写回。历史迁移的终态 run 不回填 task，reconciliation 不重写已终态父计数。

- [ ] **Step 5: 注册调度**

`register_skeleton_analysis_job` 增加第二个 job（`SKELETON_RECONCILE_JOB_ID = "skeleton_analysis:reconcile"`），`skeleton_reconcile_fire_callback` 调 `reconcile_skeleton_tasks.send()`。

- [ ] **Step 6: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py \
  backend/tests/scheduler
```

---

## Task 9: 下游契约回归核对

**Files:**

- Modify: `backend/tests/geo_generate/test_publication_candidates.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`

**Contract:** `get_latest_usable_run`、`list_succeeded_guides`、`get_current_succeeded_guide` 签名与语义均不变（新架构仍通过 `try_finalize_run` 写相同的 `status/completed_at` 字段）。本任务只补充回归测试，不修改这三个函数的实现。

- [ ] **Step 1: 写 RED 测试锁定新架构下的下游契约**

- 构造一个通过「多条分类 task + 多条 combo task」逐步收敛到 `partial_success` 的 run（`combo_failed=1`，其余成功），断言 `publication_candidates` 仍能选中该 run 并只返回 `guide.status=succeeded` 的组合，`combo_failed` 的组合不出现在候选列表。
- 构造一个 `combo_total=0` 且 `url_classification_failed=0`（零信源分组产出的成功空结果）的 run，断言其被判定为 `succeeded` 且 `list_succeeded_guides` 返回空列表，调用方不会因空列表误判为异常。
- 新 run 处于 `running` 时，`get_latest_usable_run` 仍返回上一个 `succeeded/partial_success` run（与现有行为一致）。

- [ ] **Step 2: 运行**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

Expected: PASS。若因新架构下 run 落库路径变化导致失败，只允许修复测试 fixture 的构造方式，不修改 `publication_candidates.py` 的选取逻辑（该逻辑不属于本主题变更范围）。

---

## Task 10: 切换配置/部署并删除旧长流水线

**Files:**

- Modify: `backend/app/core/config.py`
- Modify: `backend/app/core/nacos_config.py`
- Modify: `.env.example`
- Modify: `docker-compose.yml`
- Modify: `README.md`
- Modify: `backend/app/geo_generate/services/skeleton/pipeline.py`
- Modify: `backend/app/geo_generate/services/skeleton/__init__.py`
- Modify: `backend/scripts/geo_generate/run_skeleton_analysis_project.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_config.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_nacos_config.py`
- Modify: `backend/tests/test_deployment_contract.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py`

**New settings:**

```text
GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS=900
GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS=1200
GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS=1800
GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS=2100
GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS=2
GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS=60
GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE=200
GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE=50
```

**Removed settings:**

```text
GEO_GENERATE_SKELETON_AGENT_CONCURRENCY
GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS
```

- [ ] **Step 1: 先改配置/部署 RED 测试**

断言新默认值、正数校验、`lease > time_limit` 跨字段校验（分类、组合各自）、Nacos 动态更新白名单增删、旧字段不再存在。Compose 契约断言：

- `worker-geo-generate` 继续消费 `optimization_analysis skeleton_analysis article_generation`（不变）。
- 新 `worker-skeleton-task` 只消费 `skeleton_task`，默认 `processes=2, threads=1`，分别用 Compose 变量 `GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES`/`GEO_GENERATE_SKELETON_TASK_WORKER_THREADS` 覆盖；两者不加入应用 `Settings`/Nacos。
- 生产仍共享同一 Redis broker，不使用 Stub。

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_config.py \
  backend/tests/test_config.py \
  backend/tests/test_nacos_config.py \
  backend/tests/test_deployment_contract.py
```

- [ ] **Step 3: 实现配置与 Compose**

`model_validator(mode="after")` 增加：分类 `GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS > GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS`，组合同理。`.env.example` 注释区分「确定性 Planner/reconciliation」与「付费 LLM + Playwright Worker」。README 写明启动顺序：先 `worker-geo-generate` 与 `worker-skeleton-task`，再 Scheduler，最后切 API 流量。

`docker-compose.yml` 新增：

```yaml
worker-skeleton-task:
  build: ./backend
  command: >
    dramatiq app.worker.actors.skeleton_analysis
    -Q skeleton_task
    --processes ${GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES:-2}
    --threads ${GEO_GENERATE_SKELETON_TASK_WORKER_THREADS:-1}
```

- [ ] **Step 4: 删除旧长流水线和进程内并发**

在全部入口已切换后删除：

- `pipeline.py` 中 `run_skeleton_pipeline`、`_run_combos`、`_run_combos_async`、`_gather_combos_bounded`、`_ComboWork`/`_ComboOutcome`、`_build_classification_plan`、`_persist_classifications`、`_persist_combo_results`、`_persist_all_classification_failed`、`_finalize_empty_success`、`_mark_run_failed`、`_log_and_mark_pipeline_failed`、`_resolve_run_status`、`_RecordingFetcher` 及仅服务于它们的私有 helper。
- `pipeline.py` 保留 `create_skeleton_run`、`trigger_manual_skeleton_run`（改为委托 `preparation.prepare_skeleton_run`）、`enqueue_skeleton_batch`、`SkeletonBatchEnqueueResult`。
- `worker/actors/skeleton_analysis.py` 中的 `analyze_skeleton_run` 与 `skeleton_actor_time_limit_ms` 已在 Task 7 删除，此处二次确认无残留引用。

用以下检查确认无生产引用：

```bash
rg -n "run_skeleton_pipeline|analyze_skeleton_run|_gather_combos_bounded|GEO_GENERATE_SKELETON_AGENT_CONCURRENCY|GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS" \
  backend/app backend/scripts .env.example docker-compose.yml
```

Expected: 无匹配（历史文档不纳入此清理命令）。

- [ ] **Step 5: 更新联调脚本**

`run_skeleton_analysis_project.py` 改为调用 `create_skeleton_run` + `preparation.prepare_skeleton_run`，输出 run ID、同步初始化耗时、`source_count/url_total` 和当前状态；不在脚本进程内循环等待分类/组合全部完成，需要观察异步进度时提示用户改用 DB 查询或日志。

- [ ] **Step 6: 改写旧 pipeline 测试为新组件回归**

`test_skeleton_pipeline.py` 中已由 Task 4/5/6 新测试覆盖的长流水线用例不得机械保留为死代码测试；把仍有价值的 Stage A 聚合、`SourceGroup` 构造、错误脱敏等断言迁到对应新测试文件，再删除旧用例文件或将其精简为仅保留 `create_skeleton_run`/`enqueue_skeleton_batch` 相关断言。

- [ ] **Step 7: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_config.py \
  backend/tests/test_config.py \
  backend/tests/test_nacos_config.py \
  backend/tests/test_deployment_contract.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py
```

---

## Task 11: 同步 API、Apifox、数据库与发布文档

**Files:**

- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md`
- Modify: `docs/geo-generate/apifox/export_openapi.py`（如需新增 schema 支持）
- Regenerate: `docs/geo-generate/apifox/geo-generate.openapi.json`
- Modify: `docs/geo-generate/apifox/README.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-10-骨架分析定时调度与Worker合并/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-11-骨架与优化分析人工触发/SPEC.md`
- Modify: `README.md` 和 `.env.example` 中发布/配置章节（若 Task 10 未已完整覆盖）

- [ ] **Step 1: 更新两份 API 文档**

精确记录：

- 人工 POST 为「同步 Stage A 初始化 + 分类/组合异步执行」；
- 响应新增 `source_count/url_total/combo_total/combo_succeeded/combo_skipped/combo_failed/initialization_elapsed_ms/error_message`；
- `partial_success` 语义（含 `combo_failed`）与「本主题不新增骨架 run 列表查询接口」的现状；
- 最长可接受请求时延目标（人工触发 Stage A 的建议客户端 timeout）。

- [ ] **Step 2: 回改受影响历史主题的「当前行为」语句**

不删除历史决策背景；对 2026-08-09/08-10/08-11 中「单长 Actor」、「进程内 asyncio 并发」、「不做手动触发/异步 POST」等已被覆盖条款加明确的 superseded 说明，指向本 SPEC；数据库说明书以 `combo_failed`、`geo_skeleton_task` 为当前事实补充新表章节。

- [ ] **Step 3: 在 `FEATURE_CHANGES.md` 记录实际已实施行为**

只在代码与测试已完成后写入，至少包含变更摘要、影响范围、迁移/部署顺序、验证命令和已知「LLM/Agent 成功返回后、commit 前崩溃可能多一次付费调用或重复抓取」边界。

- [ ] **Step 4: 重新导出 OpenAPI/Apifox**

```bash
backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app
```

检查 POST schema 含新增计数/耗时/错误字段，operation 数与 README 一致，JSON 中不含真实密钥或生产地址。

- [ ] **Step 5: 执行生成域文档局部检查**

```bash
test -f 'docs/geo-generate/生成文章工作台/2026-08-13-骨架分析逐任务化与同步初始化/SPEC.md'
test -f 'docs/geo-generate/生成文章工作台/2026-08-13-骨架分析逐任务化与同步初始化/PLAN.md'
rg -n "combo_failed|geo_skeleton_task|skeleton_task" \
  docs/geo-generate/API接口文档.md \
  docs/geo-generate/生成文章工作台/API接口文档.md \
  docs/geo-generate/FEATURE_CHANGES.md
git diff --check
```

---

## Task 12: 完整回归、迁移验收与发布前核对

**Scope:** 仅在 Task 1～11 的专项测试全部通过后执行。

- [ ] **Step 1: 骨架分析专项回归**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py \
  backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_tasks_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_preparation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py \
  backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py \
  backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py \
  backend/tests/geo_generate/skeleton/test_skeleton_task_dispatch.py \
  backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py \
  backend/tests/geo_generate/skeleton/test_skeleton_config.py \
  backend/tests/geo_generate/skeleton/test_skeleton_models.py \
  backend/tests/geo_generate/skeleton/test_playwright_runtime.py \
  backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py \
  backend/tests/geo_generate/test_publication_candidates.py
```

- [ ] **Step 2: 生成域回归**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

若超过 60 秒，按 `skeleton / optimization / article / knowledge` 现有目录或文件分组执行，不以延长无上限超时替代定位。

- [ ] **Step 3: 迁移与配置回归**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/test_migration_baseline.py \
  backend/tests/test_migration_roundtrip.py \
  backend/tests/test_config.py \
  backend/tests/test_nacos_config.py \
  backend/tests/test_deployment_contract.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

- [ ] **Step 4: 静态范围和敏感信息检查**

```bash
rg -n "run_skeleton_pipeline|analyze_skeleton_run|GEO_GENERATE_SKELETON_AGENT_CONCURRENCY|GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS" \
  backend/app backend/scripts .env.example docker-compose.yml
rg -n "(api[_-]?key|token|password)\s*[:=]\s*['\"][^'\"]+" \
  backend/app docs/geo-generate .env.example docker-compose.yml
git diff --check
git status --short
```

第二条可能命中脱敏示例或字段名，必须人工逐条确认，不得把命中自动当作泄露也不得忽略。

- [ ] **Step 5: 同步 CodeGraph 并审查最终 diff**

```bash
codegraph status
codegraph sync
codegraph status
git diff --stat
git diff -- backend/app/geo_generate backend/app/worker/actors/skeleton_analysis.py \
  backend/app/scheduler backend/app/core/config.py backend/alembic/versions \
  backend/tests/geo_generate docs/geo-generate .env.example docker-compose.yml README.md
```

确认不包含用户/其它 Agent 的无关改动，文档与实际测试输出一致。

- [ ] **Step 6: 发布前手工验收（需显式的可控环境授权）**

1. 先确认旧 `analyze_skeleton_run`/`skeleton_analysis` 消费者已停止，数据库无 `pending/running` 旧骨架 run。
2. 备份数据库和运行日志，再执行 online migration。
3. 先启动 `worker-geo-generate` 与 `worker-skeleton-task`，再启动 Scheduler，最后切 API 流量。
4. 使用匿名化项目人工 POST，验证响应内已冻结 `source_count/url_total` 且未等待分类 LLM 或组合 Agent。
5. 分别注入单信源分类失败、单组合 Worker 强制终止、broker 短时不可用，验证 `partial_success`（含 `combo_failed`）、lease 恢复和补投。
6. 观察典型 Top 20 信源人工初始化 p95 耗时；SPEC 未设硬性目标，超出预期时回到 Stage A 聚合 SQL 优化，不把分类 LLM 前移到同步路径。

本步不允许自动连接生产或真实付费 LLM/浏览器；执行前必须由用户明确指定环境并授权。

---

## Definition of Done

- [ ] 人工 POST 返回前已完成 Stage A 同步初始化和完整分类 task manifest commit，但未调用分类 LLM 或组合 Agent。
- [ ] 月调度只通过短 Planner 初始化；父 run 无长期 Worker。
- [ ] 每个信源恰有一条分类 task，每个「信源×文章类型」恰有一条组合 task；每条消息只携带 `task_id`。
- [ ] task、业务行（分类/guide）、父计数和父终态不会部分提交；迟到 attempt 被 fencing 阻止。
- [ ] 全成功/部分成功/全失败分别为 `succeeded/partial_success/failed`，`combo_failed` 与既有 `combo_skipped` 语义不混淆。
- [ ] 重复消息、send 后确认失败、lease 过期、stale Planner、计数偏差和遗漏 finalize 有自动恢复测试。
- [ ] Playwright/Chromium 是 Worker 进程资源，不是 run 资源；`render_html` 按调用使用组合白名单。
- [ ] Alembic 单 head、历史数据兼容、部署配置、两份 API 文档、Apifox、数据库设计说明书和 `FEATURE_CHANGES.md` 全部与实现一致。
- [ ] 不存在旧长 Actor / 进程内 asyncio 组合并发的生产引用，不包含无关工作树改动或敏感信息。

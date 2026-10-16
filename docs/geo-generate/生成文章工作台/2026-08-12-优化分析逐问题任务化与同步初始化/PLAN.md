# 优化分析逐问题任务化与同步初始化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 人工触发在 API 请求内完成确定性初始化，然后将每个待优化 Prompt 作为独立持久化任务投递；父批次只承担快照、manifest 和状态聚合，明确暴露 `partial_success`。

**Architecture:** 使用公共 `prepare_analysis` 生成一次不可变 task manifest；人工 POST 同步调用，冷启动/周调度由短 Planner 调用。每条 `geo_optimization_issue_task` 通过 `optimization_reason` 队列独立认领和执行，成功或失败时在同一短事务内更新 task、业务 issue 与父计数；周期 reconciliation 处理漏投、lease 过期、计数偏差和遗漏终态。

**Tech Stack:** Python 3.11、FastAPI、SQLAlchemy 2.0、Alembic、Dramatiq、APScheduler、PostgreSQL/SQLite、pytest、Docker Compose。

## Global Constraints

- 必须遵守 [SPEC.md](./SPEC.md)；冲突时以用户当次确认和 SPEC 为准。
- 可自动验证的业务行为必须 Red-Green TDD；先记录目标失败，再做最小实现。
- 确定性指标只能由 SQL/Python 计算；LLM 不得参与问题判定或修改指标。
- LLM、证据加载、broker send 不得位于数据库写事务内。
- task 消息只携带 `task_id`；测试只使用 SQLite、Stub broker 和 Fake LLM，不连接真实 Redis/LLM，不产生付费请求。
- 新增模块不得与旧长流水线并行形成两个事实来源；切换测试通过后删除旧父 Actor 执行路径和进程内线程池。
- 保留 `analysis.py` 中必要的兼容导出和入口编排，但实际职责分别收敛到 `deterministic.py / preparation.py / issue_execution.py / dispatch.py / reconciliation.py`。
- 本仓库没有生成文章工作台前端实现；本计划不新建前端页面，只完成后端契约与对接文档。
- 所有后端命令使用 `backend/.venv/bin/python` 或 `backend/.venv/bin/alembic`；单次 pytest 执行预算不超过 60 秒。
- 保护当前工作树中其他未提交改动；实施前后检查 `git status --short`，不做无关重构。
- 未经用户明确要求，不创建/切换分支，不 commit、push 或创建 PR。
- 源码验收通过后执行 `codegraph status && codegraph sync && codegraph status`；索引失败单独报告，不推翻已通过测试。

---

## File Structure

### 新增文件

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/optimization/deterministic.py` | 分组确定性判定与快照 DTO |
| `backend/app/geo_generate/services/optimization/preparation.py` | 公共批次初始化与 task manifest 创建 |
| `backend/app/geo_generate/services/optimization/issue_execution.py` | 单 task 认领、证据/LLM、原子终态 |
| `backend/app/geo_generate/services/optimization/dispatch.py` | send-then-confirm 首投与补投 |
| `backend/app/geo_generate/services/optimization/reconciliation.py` | lease 恢复、计数修复、父终态收敛 |
| `backend/app/geo_generate/repositories/optimization_issue_tasks.py` | task 表查询、CAS 认领、分发台账与终态聚合 |
| `backend/alembic/versions/20260812_0044-geo_generate_0007_optimization_issue_tasks.py` | 父字段/`partial_success`、task 表、历史回填 |
| `backend/tests/geo_generate/test_optimization_analysis_performance_contract.py` | `30×8×3` 结果等价与 SQL 上限 |
| `backend/tests/geo_generate/test_optimization_issue_tasks_repository.py` | task 仓储、CAS、索引和租户边界 |
| `backend/tests/geo_generate/test_optimization_analysis_preparation.py` | manifest 初始化、零问题、失败收尾 |
| `backend/tests/geo_generate/test_optimization_issue_execution.py` | 单 task 成功/失败/幂等/尝试代际 |
| `backend/tests/geo_generate/test_optimization_issue_dispatch.py` | 发送确认、失败台账和重复消息 |
| `backend/tests/geo_generate/test_optimization_analysis_reconciliation.py` | 漏投、lease、stale parent、计数修复 |
| `backend/tests/geo_generate/test_optimization_issue_task_migration.py` | 迁移结构、历史回填和非终态拒绝 |

### 修改文件

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_monitoring/services/metric_engine.py` | 补齐目标品牌 metric 分组聚合 |
| `backend/app/geo_generate/models.py` | 父计数、`partial_success`、`OptimizationIssueTask` |
| `backend/app/geo_generate/repositories/optimization_analyses.py` | 初始化 CAS、计数/终态 CAS、最新可用批次 |
| `backend/app/geo_generate/services/optimization/analysis.py` | 保留兼容导出/入口编排，人工触发和周批次改为新流程 |
| `backend/app/geo_generate/services/optimization/reason.py` | 按父批次冻结 model 构建生成器 |
| `backend/app/worker/actors/optimization_analysis.py` | 短 Planner、单 issue Actor、reconciliation Actor |
| `backend/app/scheduler/jobs.py` / `backend/app/scheduler/main.py` | 注册 60 秒 reconciliation 任务 |
| `backend/app/geo_generate/schemas/articles.py` | `partial_success`、计数和同步初始化响应 |
| `backend/app/geo_generate/api/optimization_analysis.py` | POST 摘要与同步初始化响应 |
| `backend/app/geo_generate/api/optimization_issues.py` | 返回最新可用快照及最新执行状态 |
| `backend/app/geo_generate/services/articles.py` | 工作台冷启动、最新可用批次、文章创建校验 |
| `backend/app/geo_generate/services/publication_candidates.py` | 接受可用的 `partial_success` 批次 |
| `backend/app/core/config.py` / `backend/app/core/nacos_config.py` | 新 task/reconcile 配置，移除旧线程池/长 Actor 配置 |
| `.env.example` / `docker-compose.yml` / `README.md` | 独立 `optimization_reason` Worker 与发布/观测说明 |
| `backend/tests/geo_generate/test_optimization_analysis_*.py` | 改写旧长 pipeline 断言为新状态机 |
| `backend/tests/geo_generate/test_optimization_issues_ensure.py` | 冷启动只投短 Planner |
| `backend/tests/geo_generate/test_publication_candidates.py` / `backend/tests/geo_generate/test_article_api.py` | 下游 `partial_success` 契约 |
| `backend/tests/geo_generate/test_article_workbench_repositories.py` | 最新可用与最新执行分离 |
| `backend/tests/test_config.py` / `backend/tests/test_nacos_config.py` / `backend/tests/test_deployment_contract.py` | 配置与部署契约 |
| `backend/tests/test_migration_baseline.py` | Alembic 单 head 延伸到 `geo_generate_0007` |
| `docs/geo-generate/FEATURE_CHANGES.md` 及第 11 节文档 | 实施后同步产品、API、数据库和运维契约 |

---

## Task 1: 锁定确定性算法等价性与 SQL 性能契约

**Files:**

- Modify: `backend/tests/geo_generate/test_optimization_analysis_evaluate.py`
- Create: `backend/tests/geo_generate/test_optimization_analysis_performance_contract.py`
- Consume: `backend/tests/geo_generate/optimization_analysis_factories.py`

**Contract:** 优化前后 `select_analysis_scope + evaluate_project_platforms` 的输出完全等价；`30 Prompt × 8 Platform × 3 Run` 不超过 30 条 SQL。

- [ ] **Step 1: 在现有 13 个规则测试上增加稳定序列化 helper**

```python
def _issue_signature(items: Sequence[EvaluatedIssue]) -> list[dict]:
    return [
        {
            "prompt_id": item.prompt_id,
            "contains_brand": item.contains_brand,
            "priority": item.priority,
            "platform_results": item.platform_results,
            "platform_severities": item.platform_severities,
        }
        for item in sorted(items, key=lambda row: row.prompt_id)
    ]
```

- [ ] **Step 2: 构造有机/品牌导向、缺失组、零分母、不兼容情绪 Run 的对照数据**

测试中保留一个仅供对照的逐组合计算 helper，不导入生产路径；断言分组输出与它字段级相等。

- [ ] **Step 3: 用 SQLAlchemy `before_cursor_execute` 事件计数**

```python
with count_sql_statements(db.get_bind()) as counter:
    scope = select_analysis_scope(db, project_id=project.id, period_end=period_end)
    actual = evaluate_project_platforms(db, project_id=project.id, scope=scope)
assert counter.count <= 30
```

不对墙钟时间做硬断言；仅通过 `record_property` 或测试日志输出 `elapsed_ms`。

- [ ] **Step 4: 运行并记录 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_performance_contract.py \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py
```

Expected: 规则测试 PASS；新 SQL 上限测试 FAIL，证明现有查询数随 `Prompt × Platform` 增长。

---

## Task 2: 实现目标品牌/sentiment 分组聚合并切换确定性判定

**Files:**

- Modify: `backend/app/geo_monitoring/services/metric_engine.py`
- Create: `backend/app/geo_generate/services/optimization/deterministic.py`
- Modify: `backend/app/geo_generate/services/optimization/analysis.py`
- Test: Task 1 两个测试文件

**Interfaces:**

```python
def aggregate_target_brand_metrics_grouped(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> dict[tuple[object, ...], dict[str, MetricAggregate]]: ...
```

`deterministic.py` 产出 `AnalysisScope`、`EvaluatedIssue`、`select_analysis_scope`、`evaluate_project_platforms`；`analysis.py` 暂时 re-export 这些名称，避免一次破坏脚本和旧测试导入。

- [ ] **Step 1: 为 `aggregate_target_brand_metrics_grouped` 增加单元测试**

在相同 `ObservationScope` 下按 `("prompt_id", "platform_code")` 分组，断言：

- 返回 key 顺序与 `group_by` 一致，内层 key 为 `metric_code`；
- 每组 `mention_rate` 的 numerator/denominator/data_status/quality 与旧单组 `target` 调用相等；
- 非 brand metric 和不支持的 group field 仍抛 `ValueError`；
- 空 scope 返回空字典。

- [ ] **Step 2: 在 metric engine 复用既有 `_group_columns`、quality 和 brand stats SQL**

仅为目标品牌返回分组结果，复用既有 metric definition、`_group_columns`、quality 和 brand stats 计算，不复制第二套指标口径，也不为当前需求提前扩展竞品分组 API。旧 `aggregate_brand_metrics(..., group_by=())` 保持公开返回结构不变。

- [ ] **Step 3: 一次加载确定性矩阵**

`evaluate_project_platforms` 仅执行：

1. 一次有机提及率 `aggregate_target_brand_metrics_grouped(..., ("prompt_id", "platform_code"))`；
2. 一次品牌导向情绪 `aggregate_metrics(..., _SENTIMENT_METRIC_CODES, ("prompt_id", "platform_code"))`；
3. 批量加载 Prompt、platform name、core keyword、冻结 `contains_brand`。

缺少分组行仍在 Python 组装为分母 0 / excluded，不改变原阈值和排序。严禁在 `for prompt` / `for platform` 内发 SQL。

- [ ] **Step 4: 把纯规则与 DTO 移入 `deterministic.py`**

移动时只做机械性调整；`analysis.py` 保留显式 import/re-export，直到全仓 `rg` 确认无旧私有 helper 依赖。

- [ ] **Step 5: 运行 GREEN 与监测指标回归**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_performance_contract.py \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py \
  backend/tests/geo_monitoring/test_metric_engine.py
```

Expected: 全部 PASS，SQL 计数 `<= 30`，13 个既有优化分析规则不变。如 metric engine 测试实际位于其它既有文件，执行前用 `rg --files backend/tests | rg metric_engine` 定位并使用真实路径。

---

## Task 3: 增加父计数、`partial_success` 和 issue task 模型/迁移

**Files:**

- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/alembic/versions/20260812_0044-geo_generate_0007_optimization_issue_tasks.py`
- Create: `backend/tests/geo_generate/test_optimization_issue_task_migration.py`
- Modify: `backend/tests/geo_generate/test_models.py`
- Modify: `backend/tests/test_migration_baseline.py`

**Migration identity:** `revision = "geo_generate_0007"`; `down_revision = "geo_monitoring_0042"`。不增加数据库外键，与现有生成工作台表一致。

- [ ] **Step 1: 先写模型和迁移 RED 测试**

覆盖：

- `OptimizationAnalysis.status` 允许 `partial_success`；
- 三个计数为非负数，且 `succeeded + failed <= total`；
- `OptimizationIssueTask` 字段、唯一约束和四个索引存在；
- Alembic 仍为单 head，`geo_generate_0007` 直接接在 `geo_monitoring_0042`；
- 历史完全成功、带有效 `failed_prompts`、零问题成功的回填结果；
- 存在 `pending/running` 历史批次时 online upgrade 明确拒绝。

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_models.py \
  backend/tests/geo_generate/test_optimization_issue_task_migration.py \
  backend/tests/test_migration_baseline.py
```

Expected: FAIL，缺少新表/字段/迁移。

- [ ] **Step 3: 在 ORM 增加结构**

`OptimizationAnalysis` 增加：

```python
issue_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
issue_succeeded: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
issue_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
```

`OptimizationIssueTask` 严格对齐 SPEC §6.2：身份/租户、Prompt 与确定性 JSON 快照、`pending/running/succeeded/failed`、尝试计数、分发确认、lease、四键错误摘要和时间字段。

- [ ] **Step 4: 实现 dialect-safe 迁移**

1. online 模式先查询非终态批次，非零则 `RuntimeError` 拒绝；offline SQL 模式不尝试读结果。
2. 使用 `batch_alter_table` 兼容 SQLite，重建父状态 check，增加计数/check。
3. 创建 task 表和索引，JSON 使用 `JSONB().with_variant(JSON(), "sqlite")`。
4. 分批读取历史父批次：现有 issue 数为成功数；`error_summary.failed_prompts` 仅计入正整数 `prompt_id`，按 Prompt 去重并排除已有成功 issue 的 ID；有失败的历史 `succeeded` 转 `partial_success`。
5. downgrade 先将 `partial_success` 折叠为旧版可识别的 `succeeded`，再删 task 表/计数并恢复旧 check；文档明确该 downgrade 会丢失失败任务粒度。

- [ ] **Step 5: 运行 GREEN 和 Alembic 静态验证**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_models.py \
  backend/tests/geo_generate/test_optimization_issue_task_migration.py \
  backend/tests/test_migration_baseline.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

Expected: PASS；唯一 head 为 `geo_generate_0007`；生成 SQL 成功且无硬编码数据库地址。

---

## Task 4: 实现 issue task 仓储与父终态原语

**Files:**

- Create: `backend/app/geo_generate/repositories/optimization_issue_tasks.py`
- Modify: `backend/app/geo_generate/repositories/optimization_analyses.py`
- Create: `backend/tests/geo_generate/test_optimization_issue_tasks_repository.py`
- Modify: `backend/tests/geo_generate/test_article_workbench_repositories.py`

**Interfaces:**

```python
def create_tasks(db: Session, rows: Sequence[dict]) -> list[OptimizationIssueTask]: ...
def get_by_id(db: Session, task_id: int) -> OptimizationIssueTask | None: ...
def claim_pending_task(
    db: Session, task_id: int, *, now: datetime, lease_expires_at: datetime,
    max_attempts: int,
) -> OptimizationIssueTask | None: ...
def list_due_dispatch(
    db: Session, *, now: datetime, limit: int
) -> list[OptimizationIssueTask]: ...
def record_dispatch_result(
    db: Session, task_id: int, *, sent: bool, at: datetime, error_summary: dict | None,
) -> bool: ...
def aggregate_terminal_counts(db: Session, analysis_id: int) -> tuple[int, int, int]: ...
def get_latest_usable(db: Session, *, project_id: int, tenant_id: int | None = None) -> OptimizationAnalysis | None: ...
def finalize_if_complete(db: Session, analysis_id: int, *, completed_at: datetime) -> str | None: ...
```

- [ ] **Step 1: 写仓储 RED 测试**

至少覆盖：批量创建顺序、`analysis_id+prompt_id` 唯一、租户/软删除隔离、只有 pending 可认领、认领递增 attempt 和 lease、旧 attempt 不能提交、send 成功/失败台账、稳定扫描排序。

父批次覆盖：

```text
0 task                                      -> succeeded
success=total                               -> succeeded
0 < success < total and terminal=total      -> partial_success
success=0 and failed=total                   -> failed
terminal < total                             -> no transition
```

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_tasks_repository.py \
  backend/tests/geo_generate/test_article_workbench_repositories.py
```

- [ ] **Step 3: 实现最小仓储 API**

- CAS 认领条件必须包含 `status='pending'` 和 `attempt_count < max_attempts`；认领时清空 `next_dispatch_at` 和旧 dispatch 失败摘要，执行失败再写新摘要。
- 返回的 claimed row 必须包含本次 `attempt_count`，作为后续成功/失败事务的 fencing generation。
- `record_dispatch_result` 仅在 send 返回后调用；send 成功设 `dispatched_at=now / next_dispatch_at=now+1200s` 并清 `error_summary`，send 失败保留最近一次已确认时间并设 `next_dispatch_at=now+60s`。
- `get_latest_usable` 使用 `status IN ('succeeded','partial_success')` 并保持现有 period/completed/id 排序；旧 `get_latest_succeeded` 暂作兼容 wrapper，实施尾声用 `rg` 确认无误用后再决定是否删除。
- `finalize_if_complete` 使用条件 update，只允许 `running -> terminal`；重复调用必须无写入。

- [ ] **Step 4: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_tasks_repository.py \
  backend/tests/geo_generate/test_article_workbench_repositories.py \
  backend/tests/geo_generate/test_optimization_analyses_repo_in_progress.py
```

---

## Task 5: 实现公共 preparation 服务和人工 POST 同步初始化

**Files:**

- Create: `backend/app/geo_generate/services/optimization/preparation.py`
- Modify: `backend/app/geo_generate/services/optimization/analysis.py`
- Modify: `backend/app/geo_generate/repositories/optimization_analyses.py`
- Modify: `backend/app/geo_generate/schemas/articles.py`
- Modify: `backend/app/geo_generate/api/optimization_analysis.py`
- Create: `backend/tests/geo_generate/test_optimization_analysis_preparation.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_api.py`

**Interfaces:**

```python
@dataclass(frozen=True, slots=True)
class PreparationResult:
    analysis_id: int
    status: Literal["running", "succeeded", "failed", "skipped"]
    issue_total: int
    monitor_run_count: int
    elapsed_ms: int

def prepare_analysis(
    session_factory: Callable[[], Session],
    analysis_id: int,
    *,
    dispatch: Callable[[Sequence[int]], None] | None = None,
) -> PreparationResult: ...

def trigger_manual_run(
    db: Session,
    *,
    project_id: int,
    period_end: datetime | None = None,
    dispatch: Callable[[Sequence[int]], None] | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> tuple[OptimizationAnalysis, PreparationResult]: ...
```

`dispatch` 接收的是 task ID 序列，不再是 analysis ID。生产默认 `session_factory` 使用 `SessionLocal`；测试显式注入 fixture factory。

- [ ] **Step 1: 写 preparation RED 测试**

覆盖：

1. 有 eligible Run 且有 3 个问题：返回 `running`，父快照、`reason_model`、计数和 3 条 task 在返回前已提交。
2. task 按 `prompt_id` 稳定排序，每条包含完整确定性快照；修改 Prompt 表后 task 快照不变。
3. 零问题：不建 task，父直接 `succeeded`，`reason_model is None`。
4. 无 eligible Run：父 `failed`，`error_summary` 脱敏，不建 task。
5. 有待优化问题但理由能力关闭或 model 缺失：父 `failed`，不创建 task，不使用伪 model 占位符。
6. 重复 Planner 只有一个能认领；另一个返回 `skipped`。
7. 确定性计算和读配置阶段无写事务；manifest 一次短事务批量提交。
8. `dispatch` 在 manifest commit 后调用；分发失败不回滚 manifest，父仍为 `running`。

- [ ] **Step 2: 写人工 API RED 测试**

```python
response = client.post(f"/api/geo-generate/projects/{project_id}/optimization-analysis-runs")
assert response.status_code == 200
data = response.json()["data"]
assert data["status"] in {"running", "succeeded", "failed"}
assert data["issue_total"] >= 0
assert data["issue_succeeded"] == 0
assert data["issue_failed"] == 0
assert data["initialization_elapsed_ms"] >= 0
```

另断言请求返回时 task manifest 已存在，Fake reason generator 从未被调用；`40948`、`50343` 且 broker 不可用时不留父行的现有契约保持。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_preparation.py \
  backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py
```

Expected: FAIL，现有人工 POST 只建 `pending` 父批次并投递长 Actor。

- [ ] **Step 4: 实现不改父状态的 preparation 认领**

```text
UPDATE geo_optimization_analysis
SET started_at = now
WHERE id = :id
  AND status = 'pending'
  AND started_at IS NULL
  AND is_deleted = false
```

`started_at` 在此阶段表示 Planner 已认领；父仍保持 `pending`，直到 manifest 事务根据 task 数转为 `running` 或 `succeeded`。这使得“非终态但尚无 task”可被明确恢复。

- [ ] **Step 5: 实现读阶段与 manifest 短事务**

1. 读取父批次归属与 `period_end`。
2. 在单独只读 Session 中执行 scope/evaluate，记录该连接 SQL 数。
3. 存在待优化问题时验证理由功能已启用且 model 非空，然后冻结 model 名；校验失败受控收尾父批次且不建 task，全程不调用 LLM。
4. 新 Session 的一个短事务内重新校验父仍 `pending`且尚无 task，批量写 task（`next_dispatch_at=now`）、父快照/计数/状态。
5. commit 后才执行首轮 dispatch。

- [ ] **Step 6: 改造人工触发与响应 Schema**

POST 仍按顺序执行：租户/项目校验 → broker 预检 → 进行中冲突 → 建 `pending` 父行并 commit → 同步 `prepare_analysis` → 返回。

`OptimizationAnalysisRunResponse` 增加：

```python
issue_total: int
issue_succeeded: int
issue_failed: int
initialization_elapsed_ms: int
error_message: str | None
```

`error_message` 只从父 `error_summary.message` 脱敏投影，不返回 task 失败列表。API summary 从“异步”改为“同步初始化，理由异步生成”。

- [ ] **Step 7: 增加结构化日志并运行 GREEN**

日志必须包含 `analysis_id/project_id/trigger_type/prompt_count/platform_count/monitor_run_count/issue_total/sql_count/elapsed_ms`，不含 Prompt 正文或回答证据。

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_preparation.py \
  backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py
```

Expected: PASS；所有人工触发用例在返回前已冻结快照，且无 LLM 调用。

---

## Task 6: 实现单 issue task 执行器和原子聚合

**Files:**

- Create: `backend/app/geo_generate/services/optimization/issue_execution.py`
- Modify: `backend/app/geo_generate/services/optimization/reason.py`
- Modify: `backend/app/geo_generate/repositories/optimization_issue_tasks.py`
- Modify: `backend/app/geo_generate/repositories/optimization_analyses.py`
- Modify: `backend/app/geo_generate/repositories/optimization_issues.py`
- Create: `backend/tests/geo_generate/test_optimization_issue_execution.py`
- Modify: `backend/tests/geo_generate/test_optimization_reason_generator.py`

**Interfaces:**

```python
@dataclass(frozen=True, slots=True)
class ClaimedTask:
    task_id: int
    attempt_count: int

def execute_issue_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    reason_generator_factory: Callable[[str], OptimizationReasonGenerator] | None = None,
) -> Literal["succeeded", "failed", "skipped", "deferred"]: ...

def build_default_optimization_reason_generator(
    *, model_override: str | None = None
) -> OptimizationReasonGenerator: ...
```

- [ ] **Step 1: 写执行器 RED 测试**

使用两条互不依赖的 task，覆盖：

- 单条成功：只加载本 Prompt 证据，使用冻结 model，写一条 issue，task `succeeded`，父成功数 +1。
- 业务终态失败：task `failed`，父失败数 +1，兄弟 task 仍 `pending`。
- 最后一条成功/失败分别收敛父为 `succeeded/partial_success/failed`。
- 重复消息、终态 task 和软删除 task 均 `skipped`，Fake LLM 调用数不增加。
- attempt 1 在 lease 过期后恢复为 attempt 2；attempt 1 的迟到结果因 fencing 失效，不写 issue/计数。
- issue insert 或父计数更新异常时整个终态事务回滚。
- LLM 成功后、commit 前注入异常：无重复 issue，task 保持可由 lease 恢复的 `running`。

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_execution.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

- [ ] **Step 3: 实现认领和事务外工作**

1. 短事务 CAS `pending -> running`，递增 `attempt_count`，写 `lease_expires_at`，commit 后保存 `(task_id, attempt_count)` generation。
2. 新 Session 校验 task → analysis → project 归属与未删除状态。
3. 仅用 task 快照构建确定性上下文，证据 loader 只传入一个 `prompt_id`。
4. 用父 `reason_model` 构建 generator；当前运行时默认 model 变更不得覆盖冻结值。
5. LLM 调用和输出校验全部位于写事务外。

- [ ] **Step 4: 实现带 generation fencing 的成功事务**

事务内按稳定顺序锁定/条件更新 task 和父批次，只在 `task.status='running' AND attempt_count=:claimed_attempt` 时：

1. 创建业务 issue；
2. task 转 `succeeded`、清 lease/error、写 `completed_at`；
3. 父 `issue_succeeded += 1`；
4. 调用 `finalize_if_complete`。

`(analysis_id, prompt_id)` issue 唯一约束是最终防线，不代替 task CAS。

- [ ] **Step 5: 实现失败分类与事务**

- 已知证据不足、配置不可用、输出校验失败等业务终态：同一短事务写 task `failed`、父失败数和可能终态。
- 未捕获的进程/数据库/基础设施异常：回滚并重新抛出，task 保持 `running`，由 lease 机制决定恢复或终态失败。
- 错误摘要统一走 `build_error_summary`，task 保存逐条事实；父只在终态时按 `prompt_id` 聚合最多 100 条 `failed_prompts`，完整数量以 `issue_failed` 为准。增加 101 条失败的测试锁定有界 JSON 行为。

- [ ] **Step 6: 运行 GREEN 和既有 reason 回归**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_execution.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/test_optimization_reason_evidence.py \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
```

---

## Task 7: 实现 send-then-confirm 分发、短 Planner 和单 issue Actor

**Files:**

- Create: `backend/app/geo_generate/services/optimization/dispatch.py`
- Modify: `backend/app/worker/actors/optimization_analysis.py`
- Create: `backend/tests/geo_generate/test_optimization_issue_dispatch.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_actors.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_batch.py`

**Actor contract:**

```python
@dramatiq.actor(queue_name="optimization_analysis", max_retries=0, time_limit=240_000)
def prepare_optimization_analysis(analysis_id: int) -> None: ...

@dramatiq.actor(
    queue_name="optimization_reason",
    max_retries=0,
    time_limit=optimization_issue_actor_time_limit_ms(),
)
def generate_optimization_issue(task_id: int) -> None: ...

@dramatiq.actor(queue_name="optimization_analysis", max_retries=0)
def run_optimization_analysis_batch() -> dict: ...
```

- [ ] **Step 1: 写分发 RED 测试**

覆盖：

- send 成功后才写 `dispatched_at`，`dispatch_attempt_count += 1`，设 `next_dispatch_at=now+1200s` 并清理旧 dispatch 失败摘要；
- send 失败也递增尝试，`dispatched_at` 保留最近一次确认值（首次失败为 `NULL`），`next_dispatch_at=now+60s`，记录脱敏 dispatch 摘要；
- 一次取 200 条时按 `next_dispatch_at ASC, id ASC` 公平轮转，连续失败的低 ID 不使后续 task 饥饿；
- 已确认 send 但因 actor 认领前数据库异常等原因仍 pending 超过 1200 秒时重投；重复消息不重复执行 LLM；
- send 成功但确认事务失败，再次分发产生重复消息，但 issue executor 只执行一次 LLM；
- 一条 send 失败不阻断同批其他 task；
- 负数/0/非整数 task ID 不进入服务层。

- [ ] **Step 2: 写 Actor RED 测试**

- Planner 只调 `prepare_analysis`，不构建 reason generator。
- issue Actor 只调 `execute_issue_task(task_id)`，队列为 `optimization_reason`、`max_retries=0`，time limit 来自新配置。
- 业务 `failed/skipped` 不误报 `succeeded`；未捕获异常记录 `exc_type` 后重抛。
- 周批次 Actor 只负责扫描和投 Planner，不等子任务。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_dispatch.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py
```

- [ ] **Step 4: 实现 `dispatch_task_ids`**

```python
def dispatch_task_ids(
    session_factory: Callable[[], Session],
    task_ids: Sequence[int],
    *,
    send: Callable[[int], None],
) -> DispatchResult: ...
```

每个 task 独立 send 和独立确认事务，返回 `sent/failed/skipped` 计数。不把 broker send 包进数据库事务，不因单条失败抛出终止整批。

`dispatch.py` 固定安全常量 `_DISPATCH_RETRY_SECONDS=60` 和 `_PENDING_REDISPATCH_SECONDS=1200`，不增加两个低价值运行配置；结构化日志必须暴露 task 年龄和分发尝试次数以便告警。

- [ ] **Step 5: 实现三个 Actor 并删除长父 Actor 引用**

- 用 `prepare_optimization_analysis` 替换 `analyze_optimization_analysis`。
- 用 `generate_optimization_issue` 执行单 task。
- `run_optimization_analysis_batch` 保留，但 dispatch 目标改为 Planner。
- 暂不在此 Task 删除旧 `run_analysis_pipeline` 实现；先让所有入口测试切到新路径，在 Task 10 统一清理。

- [ ] **Step 6: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_dispatch.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py
```

---

## Task 8: 实现 reconciliation 与自动入口恢复

**Files:**

- Create: `backend/app/geo_generate/services/optimization/reconciliation.py`
- Modify: `backend/app/geo_generate/services/optimization/analysis.py`
- Modify: `backend/app/worker/actors/optimization_analysis.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/app/scheduler/main.py`
- Create: `backend/tests/geo_generate/test_optimization_analysis_reconciliation.py`
- Modify: `backend/tests/geo_generate/test_optimization_issues_ensure.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_batch.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_actors.py`

**Interfaces:**

```python
@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    dispatched: int = 0
    reset_expired: int = 0
    failed_expired: int = 0
    planners_dispatched: int = 0
    counters_repaired: int = 0
    analyses_finalized: int = 0

def reconcile_optimization_analysis(
    session_factory: Callable[[], Session],
    *,
    now: datetime,
    dispatch_tasks: Callable[[Sequence[int]], None],
    dispatch_planner: Callable[[int], None],
    task_limit: int,
    analysis_limit: int,
) -> ReconciliationResult: ...
```

- [ ] **Step 1: 写 reconciliation RED 测试**

每个场景独立建数据，覆盖：

1. `pending + next_dispatch_at <= now` 被补投；未到期任务不重投，已确认 send 但 1200 秒未认领的任务需安全重投。
2. 过期 `running` 且 `attempt_count < max` 用 CAS 回 `pending`、清 lease/dispatched_at、设 `next_dispatch_at=now`，然后补投。
3. 过期 `running` 且已达 max 原子转 `failed`，父失败数只增加一次。
4. 新建 `pending + started_at IS NULL + no task` 被投 Planner。
5. `pending + started_at` 超过 300 秒 + no task：CAS 清 `started_at` 后重投 Planner；未超过时不抢占正常初始化。
6. 人为篡改父计数时，以 task 终态数修复 `issue_total/issue_succeeded/issue_failed`。
7. task 全终态但父仍 `running` 时收敛正确终态。
8. 每轮最多取 200 task / 50 analysis；task 按 `next_dispatch_at, id` 排序，analysis 按 `id` 稳定排序，单条失败不影响后续项。

- [ ] **Step 2: 写 Scheduler/Actor RED 测试**

- `reconcile_optimization_analysis_tasks` Actor 在 `optimization_analysis` 队列且 `max_retries=0`。
- APScheduler 使用 `IntervalTrigger(seconds=settings...RECONCILE_INTERVAL_SECONDS)`，job id 固定，`max_instances=1/coalesce=True`。
- callback 只 send reconciliation Actor，不扫数据库。
- `create_scheduler` 注册该 job。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_reconciliation.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py
```

- [ ] **Step 4: 实现小批量修复，不持有跨项长事务**

每条 lease 转换、每个父修复都使用独立短事务和 CAS。扫描 Session 不在 broker send 期间保持写事务。对非终态父批次，先锁父行，再聚合已提交的 task 终态并修复计数，不锁 task 行，与子任务的父计数更新串行化。`issue_total` 以实际 task 数为 manifest 事实，成功/失败数以 task 终态为事实；issue 行数作为成功计数交叉检查，不用来推导失败任务。历史迁移的终态父批次不回填 task，reconciliation 不重写已终态父计数，避免丢失历史 `failed_prompts` 投影。

- [ ] **Step 5: 拆分冷启动和人工触发**

`ensure_initial_optimization_analysis` 不得再调同步的 `trigger_manual_run`。它应：

1. 无任何 analysis 时预检 broker；不可用则返回 `none` 且不建行。
2. 创建 `pending` 父批次并 commit。
3. 投 `prepare_optimization_analysis(analysis_id)` 并立即返回 `pending`。
4. send 失败不伪装成已投递；保留 `pending` 交给 reconciliation 恢复，GET 仍可读。

周批次保留 active/周幂等/advisory lock 和快速 scope pre-filter，建父后只投 Planner。`_NON_FAILED_STATUSES` 增加 `partial_success`，防止已有部分成功周批次被同周自动重建。

- [ ] **Step 6: 注册 reconciliation 调度并运行 GREEN**

Planner Actor 墙钟上限固定为 240 秒，stale 阈值固定为 300 秒，保留 60 秒安全余量。两者不新增低价值环境变量，必须以模块常量命名并有中文注释。

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_reconciliation.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py \
  backend/tests/scheduler
```

---

## Task 9: 统一 `partial_success`、最新可用快照与最新执行契约

**Files:**

- Modify: `backend/app/geo_generate/schemas/articles.py`
- Modify: `backend/app/geo_generate/api/optimization_issues.py`
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/services/publication_candidates.py`
- Modify: `backend/tests/geo_generate/test_article_workbench_repositories.py`
- Modify: `backend/tests/geo_generate/test_optimization_issues_ensure.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_api.py`
- Modify: `backend/tests/geo_generate/test_publication_candidates.py`
- Modify: `backend/tests/geo_generate/test_article_api.py`

**Contract:**

```python
AnalysisRunStatus = Literal[
    "none", "pending", "running", "succeeded", "partial_success", "failed"
]
```

`OptimizationAnalysisMeta` 增加 `status/issue_total/issue_succeeded/issue_failed`。`issues[]` 仍只返回业务成功行，不暴露 task 摘要。

- [ ] **Step 1: 写查询 RED 测试**

构造顺序：旧批次 `partial_success(2/3)`，新批次 `running`。断言 GET：

```json
{
  "analysis": {
    "status": "partial_success",
    "issue_total": 3,
    "issue_succeeded": 2,
    "issue_failed": 1
  },
  "total": 2,
  "analysis_run_status": "running"
}
```

同时覆盖：仅有 failed 时无可用快照且不重复 ensure；仅有 partial 时返回 partial；零分析时只 ensure 一次。

- [ ] **Step 2: 写下游 RED 测试**

- 发布候选接受 `partial_success`，仍拒绝 `pending/running/failed`。
- 文章创建接受“最新可用” partial 批次，即使还有更新的 running 批次。
- 传入失败 task ID、非存在 issue ID、其它批次 issue ID 仍返回现有 `40400/40946` 边界。
- 文章优化快照只包含成功 issue，不包含 task/error summary。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_article_workbench_repositories.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_api.py
```

- [ ] **Step 4: 分离 latest usable 与 latest execution**

`get_workbench_issues` 先各查一次：

```python
usable = analysis_repo.get_latest_usable(db, project_id=project_id)
latest = analysis_repo.get_latest_analysis(db, project_id=project_id)
```

- `usable` 决定 `analysis/issues`。
- `latest.status` 决定 `analysis_run_status`。
- 只有 `latest is None` 时调冷启动 ensure。

- [ ] **Step 5: 改造候选与文章创建校验**

将“只接受 succeeded”改为“接受 latest usable（succeeded/partial_success）”，但不放宽 issue 归属、租户、项目或最新可用批次校验。

- [ ] **Step 6: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_article_workbench_repositories.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_api.py
```

---

## Task 10: 切换配置/部署并删除旧长流水线

**Files:**

- Modify: `backend/app/core/config.py`
- Modify: `backend/app/core/nacos_config.py`
- Modify: `.env.example`
- Modify: `docker-compose.yml`
- Modify: `README.md`
- Modify: `backend/app/geo_generate/services/optimization/analysis.py`
- Modify: `backend/app/geo_generate/services/optimization/__init__.py`
- Modify: `backend/app/worker/actors/optimization_analysis.py`
- Modify: `backend/scripts/geo_generate/run_optimization_analysis_project.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_nacos_config.py`
- Modify: `backend/tests/test_deployment_contract.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_pipeline.py`
- Modify: `backend/tests/scripts/test_evaluate_optimization_reason.py` 或对应现有脚本测试

**New settings:**

```text
GEO_GENERATE_OPTIMIZATION_ISSUE_ACTOR_TIME_LIMIT_SECONDS=900
GEO_GENERATE_OPTIMIZATION_ISSUE_LEASE_SECONDS=1200
GEO_GENERATE_OPTIMIZATION_ISSUE_MAX_ATTEMPTS=2
GEO_GENERATE_OPTIMIZATION_RECONCILE_INTERVAL_SECONDS=60
GEO_GENERATE_OPTIMIZATION_RECONCILE_TASK_BATCH_SIZE=200
GEO_GENERATE_OPTIMIZATION_RECONCILE_ANALYSIS_BATCH_SIZE=50
```

**Removed settings:**

```text
GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY
GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS
```

- [ ] **Step 1: 先改配置/部署 RED 测试**

断言新默认值、正数校验、Nacos 动态更新白名单、旧字段不再存在。Compose 契约断言：

- `worker-geo-generate` 继续消费 `optimization_analysis skeleton_analysis article_generation`；
- 新 `worker-optimization-reason` 只消费 `optimization_reason`；
- 新 Worker 默认 `processes=1, threads=4`，分别用 Compose 变量 `GEO_GENERATE_OPTIMIZATION_REASON_WORKER_PROCESSES` 和 `GEO_GENERATE_OPTIMIZATION_REASON_WORKER_THREADS` 覆盖；两者不加入应用 `Settings`/Nacos；
- 生产仍共享相同 Redis broker，不使用 Stub。

- [ ] **Step 2: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/test_config.py \
  backend/tests/test_nacos_config.py \
  backend/tests/test_deployment_contract.py
```

- [ ] **Step 3: 实现配置与 Compose**

`issue lease > actor time limit` 增加跨字段 model validator；批大小和尝试数均为正整数。`.env.example` 注释区分确定性 Planner 与付费 LLM Worker。README 写明启动顺序：先 Worker，再 Scheduler，最后 API 流量。

- [ ] **Step 4: 删除旧长流水线和进程内并发**

在全部入口已切换后，删除：

- `_reason_concurrency`、`_generate_reasons_parallel`、错模补偿删除竞态逻辑；
- `run_analysis_pipeline`、`analyze_optimization_analysis` 和父 Actor time limit helper；
- `ThreadPoolExecutor/as_completed/threading` 相关 import；
- 仅为旧 pipeline 存在的私有 persist/finalize helper。

保留仍被 preparation/issue executor 复用的纯组装和错误摘要 helper，并移到职责对应模块，不复制。用以下检查确认无生产引用：

```bash
rg -n "run_analysis_pipeline|analyze_optimization_analysis|_generate_reasons_parallel|GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY|GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS" \
  backend/app backend/scripts .env.example docker-compose.yml
```

Expected: 无匹配（历史文档不纳入此清理命令）。

- [ ] **Step 5: 更新手工脚本**

`run_optimization_analysis_project.py` 改为调入新 preparation/分发路径，输出 analysis ID、同步初始化耗时、task 数和当前状态；不在脚本进程内循环调 LLM，不自动等待全批完成。

- [ ] **Step 6: 改写旧 pipeline 测试为新组件回归**

`test_optimization_analysis_pipeline.py` 中已由 Task 5/6/7/8 新测试覆盖的长 pipeline 用例不得机械保留为死代码测试；将仍有价值的错误脱敏、Prompt 组装、证据事务边界断言迁到对应新测试文件后，再删除旧用例。

- [ ] **Step 7: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/test_config.py \
  backend/tests/test_nacos_config.py \
  backend/tests/test_deployment_contract.py \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/scripts/test_evaluate_optimization_reason.py
```

---

## Task 11: 同步 API、Apifox、数据库与发布文档

**Files:**

- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md`
- Modify: `docs/geo-generate/apifox/export_openapi.py`
- Regenerate: `docs/geo-generate/apifox/geo-generate.openapi.json`
- Modify: `docs/geo-generate/apifox/README.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md`
- Modify: 本 SPEC 关联的 2026-08-08 / 08-09 / 08-10 / 08-11 / 08-12 主题文档
- Modify: `README.md` 和 `.env.example` 中发布/配置章节（若 Task 10 未已完整覆盖）

- [ ] **Step 1: 更新两份 API 文档**

精确记录：

- 人工 POST 为“同步初始化 + 理由异步执行”；
- 最长可接受请求时延目标和客户端 timeout 建议；
- 响应新计数/耗时/错误字段；
- `partial_success` 状态、工作台提示要求、latest usable 与 latest execution 的差异；
- `issues[]` 只包含成功项，不公开失败 task 明细。

- [ ] **Step 2: 回改受影响历史主题的“当前行为”语句**

不删除历史决策背景；对“单父 Actor”、“进程内并发”、“部分失败仍 succeeded”、“人工纯异步”等已被覆盖条款加明确的 superseded 链接，指向本 SPEC；数据库说明书以新表/字段/索引为当前事实。

- [ ] **Step 3: 在 `FEATURE_CHANGES.md` 记录实际已实施行为**

只在代码与测试已完成后写入，至少包含变更摘要、影响范围、迁移/部署顺序、验证命令和已知“LLM 返回后 commit 前崩溃可能多一次付费调用”边界。

- [ ] **Step 4: 重新导出 OpenAPI/Apifox**

```bash
backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app
```

检查 POST 与 GET schema 含 `partial_success`、计数和同步初始化字段，operation 数与 README 一致，JSON 中不含真实密钥或生产地址。

- [ ] **Step 5: 执行生成域文档局部检查**

```bash
test -f 'docs/geo-generate/生成文章工作台/2026-08-12-优化分析逐问题任务化与同步初始化/SPEC.md'
test -f 'docs/geo-generate/生成文章工作台/2026-08-12-优化分析逐问题任务化与同步初始化/PLAN.md'
rg -n "partial_success|issue_total|optimization_reason" \
  docs/geo-generate/API接口文档.md \
  docs/geo-generate/生成文章工作台/API接口文档.md \
  docs/geo-generate/FEATURE_CHANGES.md
git diff --check
```

---

## Task 12: 完整回归、迁移验收与发布前核对

**Scope:** 仅在 Task 1～11 的专项测试全部通过后执行。

- [ ] **Step 1: 优化分析专项回归**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py \
  backend/tests/geo_generate/test_optimization_analysis_performance_contract.py \
  backend/tests/geo_generate/test_optimization_issue_tasks_repository.py \
  backend/tests/geo_generate/test_optimization_analysis_preparation.py \
  backend/tests/geo_generate/test_optimization_issue_execution.py \
  backend/tests/geo_generate/test_optimization_issue_dispatch.py \
  backend/tests/geo_generate/test_optimization_analysis_reconciliation.py \
  backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py \
  backend/tests/geo_generate/test_publication_candidates.py
```

- [ ] **Step 2: 生成域回归**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

若超过 60 秒，按 `optimization / skeleton / article / knowledge` 现有目录或文件分组执行，不以延长无上限超时替代定位。

- [ ] **Step 3: 迁移与配置回归**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_issue_task_migration.py \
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
rg -n "run_analysis_pipeline|analyze_optimization_analysis|GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY|GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS" \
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
git diff -- backend/app/geo_generate backend/app/worker/actors/optimization_analysis.py \
  backend/app/scheduler backend/app/core/config.py backend/alembic/versions \
  backend/tests/geo_generate docs/geo-generate .env.example docker-compose.yml README.md
```

确认不包含用户/其它 Agent 的无关改动，文档与实际测试输出一致。

- [ ] **Step 6: 发布前手工验收（需显式的可控环境授权）**

1. 先确认旧 `optimization_analysis` 队列已清空，且数据库无 `pending/running` 旧批次。
2. 备份数据库和运行日志，再执行 online migration。
3. 启动 Planner/Reconciliation Worker 和独立 `optimization_reason` Worker，再启 Scheduler/API。
4. 使用匿名化项目人工 POST，验证响应内已有 task manifest，且未等待 LLM。
5. 分别注入单 task 失败、Worker 强制终止和 broker 短时不可用，验证 `partial_success`、lease 恢复和补投。
6. 观察典型 `30×8` 人工初始化 p95；目标 `<=5s`，超标时回到 SQL 优化，不将 LLM 前移或静默裁剪 Prompt。

本步不允许自动连接生产或真实付费 LLM；执行前必须由用户明确指定环境并授权。

---

## Definition of Done

- [ ] 人工 POST 返回前已完成确定性初始化和完整 task manifest commit，但未等待任何 LLM。
- [ ] 冷启动/周调度只通过短 Planner 初始化；父批次无长期 Worker。
- [ ] 每个已成功初始化的待优化 Prompt 恰有一条 task manifest，每条消息只携带 `task_id`。
- [ ] task、业务 issue、父计数和父终态不会部分提交；迟到 attempt 被 fencing 阻止。
- [ ] 全成功/部分成功/全失败分别为 `succeeded/partial_success/failed`，工作台和文章下游语义一致。
- [ ] 重复消息、send 后确认失败、lease 过期、stale parent、计数偏差和遗漏 finalize 有自动恢复测试。
- [ ] `30×8×3` 确定性结果等价且 SQL `<=30`，无易抖动墙钟硬断言。
- [ ] Alembic 单 head、历史回填、部署配置、两份 API 文档、Apifox、README 和 `FEATURE_CHANGES.md` 全部与实现一致。
- [ ] 不存在旧长 pipeline/进程内理由线程池的生产引用，不包含无关工作树改动或敏感信息。

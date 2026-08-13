# Failed Collection Backfill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增一个按 Run 手工触发、通过 collection 队列异步执行的模力指数失败采集补录接口，只恢复轮询超限假失败，完整刷新 Attempt、Observation、ProviderBatch、MonitorRun 聚合字段，并在有恢复数据时重跑分析。

**Architecture:** `runs` API 在 Run 行锁内完成租户/状态/候选/幂等认领，随后投递专用 collection Actor。新建 `collection_backfill.py` 只负责任务 runtime、候选查询和外部查询编排；provider 结果继续进入 `handle_molizhishu_callback()` 唯一写入路径。ProviderBatch 处理后从关联 Observation 重算，全部 Batch 扫描结束后由 `runs.py` 的专用终态恢复聚合函数重算 Run 字段，再失效旧完整性结论并以 `force=True` 投递分析。

**Tech Stack:** Python 3、FastAPI、Pydantic、SQLAlchemy 2.0、Dramatiq、httpx/respx、pytest、SQLite 测试数据库。

## Global Constraints

- 设计事实源：`docs/superpowers/specs/2026-08-12-failed-collection-backfill-design.md`。
- 只允许未软删除、已终态、`collection_source=molizhishu` 且 `collection_status IN ('partial_success','failed')` 的 Run；`completed` 幂等 no-op。
- 只选择 Attempt `provider_status=failed`、`error_code=pending`、错误信息含 `batch poll limit exceeded` 且对应 Observation `status=failed` 的记录。
- 主任务 `data.status` 不是 `completed` 时不得调用子任务 result 接口。
- 所有第三方 HTTP 必须位于数据库事务和行锁之外；每个 Attempt 独立短事务写入。
- 不新建 ProviderBatch、CollectionAttempt 或数据库表，不重新提交采集任务，不新增 Alembic migration。
- provider 响应必须复用 `handle_molizhishu_callback()` / `apply_observation_provider_result()`；不得建立平行字段映射。
- MonitorRun 和 ProviderBatch 计数必须从全量 Observation 当前事实重算，禁止在旧计数上做增减。
- 保留 Run 原 `completed_at/finished_at`；保留 Batch 原 `total_items`，仅在首次进入终态且 `completed_at` 为空时补写。
- 至少恢复一条有效 Observation 才失效旧完整性结论并 `force=True` 重跑分析；无恢复不调用分析队列。
- 活动补录与手工分析双向互斥；错误码使用 `40911`、`40912`、`40913`、`40914`。
- 自动测试只使用 mock HTTP、Stub broker 和 Fake Agent LLM，不访问真实模力指数或付费 LLM。
- 后端命令一律显式使用 `backend\.venv\Scripts\python.exe`。
- 当前仓库规则禁止未经用户明确要求提交、推送或创建 PR；每个任务以 diff/status 检查作为审阅点，不执行 commit。
- 当前仓库没有 `.codegraph/`，实施时跳过 CodeGraph 查询与同步，不初始化索引。

---

## File Structure

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/services/collection_backfill.py`（新建） | 候选模型/查询、runtime 状态、API 认领、Actor 编排、第三方查询隔离、补录 payload 构造 |
| `backend/app/geo_monitoring/services/runs.py` | 提供带租户校验的 Run 行锁查询；抽取共享聚合写入；新增终态补录聚合入口 |
| `backend/app/geo_monitoring/services/collection.py` | 对共享 provider 结果路径做最小兼容修正：终态失败/非法 completed 结果正确清除 poll-limit 候选语义 |
| `backend/app/worker/actors/collection.py` | 新增 `backfill_failed_collections(run_id, job_id)` collection Actor |
| `backend/app/geo_monitoring/api/runs.py` | 新增 `POST /runs/{run_id}/backfill-failed-collections` 薄路由和 dispatch-failure 收尾 |
| `backend/app/geo_monitoring/api/analysis.py` | 手工分析前锁定 Run 并拒绝活动补录任务 |
| `backend/app/geo_monitoring/schemas.py` | 新增补录触发响应 schema |
| `backend/tests/geo_monitoring/test_collection_backfill_api.py`（新建） | 补录 seed、候选、API、Actor、字段聚合、幂等、故障隔离和安全专项测试 |
| `backend/tests/geo_monitoring/test_analysis_api.py` | 补充活动补录阻断手工分析的回归测试 |
| `backend/tests/geo_monitoring/test_molizhishu_callback.py` | 共享 provider 结果路径的错误字段兼容回归 |
| `docs/change-notes/failed-collection-backfill.md`（新建） | 功能分支接口/错误码/行为/测试增量 |
| `docs/geo-monitor/采集任务生命周期说明.md` | 新增手工补录阶段、状态修正和分析互斥说明 |

---

### Task 1: Candidate Selection, Runtime State, and Terminal Run Aggregation Primitives

**Files:**
- Create: `backend/app/geo_monitoring/services/collection_backfill.py`
- Create: `backend/tests/geo_monitoring/test_collection_backfill_api.py`
- Modify: `backend/app/geo_monitoring/services/runs.py:220-311,452-458`

**Interfaces:**
- Consumes: `run_service.get_run(db, run_id)`, `CollectionAttempt`, `Observation`, `ProviderBatch`, `observation_repo.count_observations_by_status()`, `count_valid_observations()`, `build_observation_error_summary()`.
- Produces: `CollectionBackfillCandidate`, `CollectionBackfillTrigger`, `list_collection_backfill_candidates(db, run_id)`, `claim_collection_backfill(db, run_id)`, `get_run_for_update(db, run_id)`, `refresh_run_aggregation_after_backfill(db, run)`.

- [ ] **Step 1: Add a complete seed helper for one terminal poll-limit failure**

In `backend/tests/geo_monitoring/test_collection_backfill_api.py`, add imports and a seed that creates Project, PromptSet, Prompt, AIPlatform, MonitorRun, ProviderBatch, Observation, and CollectionAttempt with real fact IDs:

```python
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_ids
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    ProviderBatch,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    CollectionAttempt,
    Observation,
)


def _seed_backfill_run(db, *, collection_status="partial_success", analysis_status="completed"):
    project = MonitorProject(project_name="补录测试", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="补录问题集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="backfill-p1",
        prompt_text="补录问题",
    )
    db.add(prompt)
    db.add(
        AIPlatform(
            platform_code="molizhishu_deepseek_web",
            platform_name="DeepSeek 网页端",
            model_name="molizhishu:deepseek",
            adapter_type="molizhishu",
            enabled=True,
            extra_config={"molizhishu_platform": "deepseek"},
        )
    )
    db.flush()
    run = MonitorRun(
        run_no=f"RUN-BACKFILL-{project.id}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        status=collection_status,
        collection_status=collection_status,
        analysis_status=analysis_status,
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["molizhishu_deepseek_web"],
        expected_query_count=1,
        total_tasks=1,
        success_query_count=99,
        failed_query_count=99,
        valid_answer_count=99,
        data_completeness_rate=Decimal("0.9900"),
        succeeded_tasks=99,
        failed_tasks=99,
        error_summary="stale summary",
        completed_at=datetime(2026, 8, 1, 8, 0, 0),
        finished_at=datetime(2026, 8, 1, 8, 0, 0),
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()
    batch = ProviderBatch(
        run_id=run.id,
        provider_name="molizhishu",
        provider_task_id="task-backfill-1",
        batch_no=1,
        status="failed",
        total_items=1,
        completed_items=0,
        failed_items=1,
        completed_at=datetime(2026, 8, 1, 8, 0, 0),
    )
    db.add(batch)
    db.flush()
    observation_id, attempt_id = next_segment_ids(2)
    observation = Observation(
        id=observation_id,
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_deepseek_web",
        status="failed",
        is_valid=False,
        invalid_reason="molizhishu batch poll limit exceeded",
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    attempt = CollectionAttempt(
        id=attempt_id,
        observation_id=observation.id,
        attempt_no=1,
        provider_batch_id=batch.id,
        provider_task_id="task-backfill-1",
        provider_subtask_id="sub-backfill-1",
        provider_platform_code="molizhishu_deepseek_web",
        provider_mode="reasoning_search",
        request_json={
            "molizhishu_task_id": "task-backfill-1",
            "molizhishu_subtask_id": "sub-backfill-1",
            "molizhishu_platform": "deepseek",
            "molizhishu_mode": "reasoning_search",
        },
        provider_status="failed",
        error_code="pending",
        error_message="molizhishu batch poll limit exceeded",
    )
    db.add_all([observation, attempt])
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "batch_id": batch.id,
        "observation_id": observation.id,
        "attempt_id": attempt.id,
    }


def _seed_backfill_run_in_new_session(session_factory, **kwargs):
    with session_factory() as db:
        return _seed_backfill_run(db, **kwargs)
```

- [ ] **Step 2: Write failing candidate-filter and aggregation tests**

Add tests that mutate one predicate at a time and prove only the exact poll-limit tuple is selected, plus a stale-count aggregation test:

```python
def test_list_backfill_candidates_only_selects_poll_limit_failed(db):
    seeded = _seed_backfill_run(db)
    from app.geo_monitoring.services.collection_backfill import (
        list_collection_backfill_candidates,
    )

    candidates = list_collection_backfill_candidates(db, seeded["run_id"])

    assert [(row.attempt_id, row.provider_task_id, row.provider_subtask_id) for row in candidates] == [
        (seeded["attempt_id"], "task-backfill-1", "sub-backfill-1")
    ]


@pytest.mark.parametrize(
    ("attempt_change", "observation_status", "expected"),
    [
        ({"error_code": "invalid_request"}, "failed", 0),
        ({"error_message": "provider timeout"}, "failed", 0),
        ({"provider_status": "error"}, "failed", 0),
        ({"provider_subtask_id": None}, "failed", 0),
        ({}, "success", 0),
    ],
)
def test_backfill_candidate_requires_every_recovery_predicate(
    db, attempt_change, observation_status, expected
):
    seeded = _seed_backfill_run(db)
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    observation = db.get(Observation, seeded["observation_id"])
    for key, value in attempt_change.items():
        setattr(attempt, key, value)
    observation.status = observation_status
    db.commit()
    from app.geo_monitoring.services.collection_backfill import (
        list_collection_backfill_candidates,
    )

    assert len(list_collection_backfill_candidates(db, seeded["run_id"])) == expected


def test_refresh_run_after_backfill_recomputes_all_fact_counters(db):
    seeded = _seed_backfill_run(db)
    observation = db.get(Observation, seeded["observation_id"])
    observation.status = "success"
    observation.is_valid = True
    observation.invalid_reason = None
    run = db.get(MonitorRun, seeded["run_id"])
    original_completed_at = run.completed_at
    from app.geo_monitoring.services.runs import refresh_run_aggregation_after_backfill

    refresh_run_aggregation_after_backfill(db, run)
    db.commit()

    assert run.status == "completed"
    assert run.collection_status == "completed"
    assert run.success_query_count == 1
    assert run.failed_query_count == 0
    assert run.valid_answer_count == 1
    assert run.data_completeness_rate == Decimal("1.0000")
    assert run.succeeded_tasks == 1
    assert run.failed_tasks == 0
    assert run.cancelled_tasks == 0
    assert run.error_summary is None
    assert run.completed_at == original_completed_at
```

- [ ] **Step 3: Run the tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "candidate or refresh_run"
```

Expected: collection fails because `collection_backfill` and `refresh_run_aggregation_after_backfill` do not exist.

- [ ] **Step 4: Implement focused domain dataclasses and the exact candidate query**

Create `collection_backfill.py` with these public types/signatures:

```python
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import CollectionAttempt, Observation

POLL_LIMIT_ERROR_FRAGMENT = "batch poll limit exceeded"
ACTIVE_BACKFILL_STATUSES = frozenset({"queued", "running"})


@dataclass(frozen=True)
class CollectionBackfillCandidate:
    batch_id: int
    attempt_id: int
    observation_id: int
    provider_task_id: str
    provider_subtask_id: str
    provider_platform_code: str
    provider_mode: str
    molizhishu_platform: str


@dataclass(frozen=True)
class CollectionBackfillTrigger:
    run_id: int
    job_id: str | None
    status: Literal["queued", "running", "noop_completed", "no_eligible_attempts"]
    eligible_attempt_count: int
    queued: bool
    deduplicated: bool


def list_collection_backfill_candidates(
    db: Session, run_id: int
) -> list[CollectionBackfillCandidate]:
    rows = db.execute(
        select(ProviderBatch, CollectionAttempt, Observation)
        .join(
            CollectionAttempt,
            CollectionAttempt.provider_batch_id == ProviderBatch.id,
        )
        .join(Observation, Observation.id == CollectionAttempt.observation_id)
        .where(
            ProviderBatch.run_id == run_id,
            ProviderBatch.is_deleted.is_(False),
            ProviderBatch.provider_task_id.is_not(None),
            CollectionAttempt.provider_task_id == ProviderBatch.provider_task_id,
            CollectionAttempt.provider_subtask_id.is_not(None),
            CollectionAttempt.provider_status == "failed",
            CollectionAttempt.error_code == "pending",
            CollectionAttempt.error_message.contains(POLL_LIMIT_ERROR_FRAGMENT),
            Observation.run_id == run_id,
            Observation.status == "failed",
        )
        .order_by(ProviderBatch.id.asc(), CollectionAttempt.id.asc())
    ).all()
    candidates: list[CollectionBackfillCandidate] = []
    for batch, attempt, observation in rows:
        request_json = attempt.request_json or {}
        task_id = str(batch.provider_task_id or "").strip()
        subtask_id = str(attempt.provider_subtask_id or "").strip()
        platform_code = str(attempt.provider_platform_code or "").strip()
        provider_mode = str(attempt.provider_mode or "").strip()
        molizhishu_platform = str(request_json.get("molizhishu_platform") or "").strip()
        if not all((task_id, subtask_id, platform_code, provider_mode, molizhishu_platform)):
            continue
        candidates.append(
            CollectionBackfillCandidate(
                batch_id=batch.id,
                attempt_id=attempt.id,
                observation_id=observation.id,
                provider_task_id=task_id,
                provider_subtask_id=subtask_id,
                provider_platform_code=platform_code,
                provider_mode=provider_mode,
                molizhishu_platform=molizhishu_platform,
            )
        )
    return candidates
```

Keep runtime mutation and external orchestration out of this first implementation step.

- [ ] **Step 5: Refactor Run aggregation once, then add the guarded terminal recovery entry point**

In `runs.py`, extract the existing count assignment into a private helper used by both aggregation paths. Preserve all existing `refresh_run_aggregation()` behavior. Add:

```python
def get_run_for_update(db: Session, run_id: int) -> MonitorRun:
    visible = get_run(db, run_id)
    locked = db.execute(
        select(MonitorRun)
        .where(MonitorRun.id == visible.id, MonitorRun.is_deleted.is_(False))
        .with_for_update()
    ).scalar_one_or_none()
    if locked is None:
        raise BusinessException(message="监测运行不存在", code=40400, status_code=404)
    return locked


def refresh_run_aggregation_after_backfill(
    db: Session, run: MonitorRun
) -> MonitorRun:
    if run.is_deleted or run.collection_source != "molizhishu":
        raise ValueError("run is not eligible for collection backfill aggregation")
    if run.status not in RUN_TERMINAL_STATUSES or run.status == "cancelled":
        raise ValueError("run is not a recoverable terminal run")
    counts, valid_count, error_summary = _load_run_fact_aggregation(db, run.id)
    _apply_run_fact_counts(
        run,
        counts=counts,
        valid_count=valid_count,
        error_summary=error_summary,
    )
    terminal_status = _resolve_natural_terminal_status(counts)
    run.status = terminal_status
    run.collection_status = _map_collection_status(terminal_status)
    db.flush()
    return run
```

The extracted `_apply_run_fact_counts` must assign `success_query_count`, `failed_query_count`, `valid_answer_count`, `data_completeness_rate`, `succeeded_tasks`, `failed_tasks`, `cancelled_tasks`, and `error_summary` exactly once. Do not assign `completed_at` or `finished_at` in the recovery entry point.

Keep `_resolve_natural_terminal_status()` unchanged: if all results queried during backfill are
`stopped`, it returns `cancelled` and the formerly failed Run converges to
`status/collection_status=cancelled`. The guard rejects a Run that was already cancelled before
backfill started.

- [ ] **Step 6: Run focused tests and existing Run lifecycle regression**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "candidate or refresh_run"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\geo_monitoring\test_runs.py
```

Expected: new tests pass; existing aggregation/lifecycle tests remain green.

- [ ] **Step 7: Review checkpoint**

Run:

```powershell
git diff --check
git status --short
```

Expected: only Task 1 files are changed; no commit is created.

---

### Task 2: API Claim, Queue Dispatch, and Job Idempotency

**Files:**
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py`
- Modify: `backend/app/geo_monitoring/schemas.py:927-950`
- Modify: `backend/app/geo_monitoring/api/runs.py:1-110`
- Modify: `backend/app/worker/actors/collection.py:1-42`
- Test: `backend/tests/geo_monitoring/test_collection_backfill_api.py`

**Interfaces:**
- Consumes: Task 1 `CollectionBackfillTrigger`, `list_collection_backfill_candidates()`, `get_run_for_update()`.
- Produces: `claim_collection_backfill(db, run_id)`, `mark_collection_backfill_dispatch_failed(db, run_id, job_id, message)`, `CollectionBackfillTriggerOut`, Actor `backfill_failed_collections`.

- [ ] **Step 1: Write failing API contract tests**

Add tests for queued, completed no-op, no candidates, wrong source, wrong status, analysis running, duplicate active job, dispatch failure, and tenant isolation. The core assertions are:

```python
def test_backfill_api_claims_and_enqueues_once(client, session_factory, monkeypatch):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["status"] == "queued"
    assert data["eligible_attempt_count"] == 1
    assert data["queued"] is True
    assert data["deduplicated"] is False
    assert sent == [(seeded["run_id"], data["job_id"])]


def test_backfill_api_deduplicates_active_job(client, session_factory, monkeypatch):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )
    first = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    ).json()["data"]
    second = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    ).json()["data"]

    assert second["job_id"] == first["job_id"]
    assert second["deduplicated"] is True
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("source", "status", "analysis_status", "http_status", "code"),
    [
        ("official", "partial_success", "completed", 409, 40912),
        ("molizhishu", "running", "pending", 409, 40913),
        ("molizhishu", "cancelled", "skipped", 409, 40913),
        ("molizhishu", "partial_success", "running", 409, 40911),
    ],
)
def test_backfill_api_rejects_ineligible_run(
    client, session_factory, source, status, analysis_status, http_status, code
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.collection_source = source
        run.status = status
        run.collection_status = status
        run.analysis_status = analysis_status
        db.commit()
    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )
    assert response.status_code == http_status
    assert response.json()["code"] == code


def test_backfill_api_completed_and_no_candidate_are_noops(
    client, session_factory, monkeypatch
):
    completed = _seed_backfill_run_in_new_session(
        session_factory, collection_status="completed"
    )
    no_candidate = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        attempt = db.get(CollectionAttempt, no_candidate["attempt_id"])
        attempt.error_code = "invalid_request"
        db.commit()
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )

    completed_data = client.post(
        f"/api/geo-monitoring/runs/{completed['run_id']}/backfill-failed-collections"
    ).json()["data"]
    no_candidate_data = client.post(
        f"/api/geo-monitoring/runs/{no_candidate['run_id']}/backfill-failed-collections"
    ).json()["data"]

    assert completed_data == {
        "run_id": completed["run_id"],
        "job_id": None,
        "status": "noop_completed",
        "eligible_attempt_count": 0,
        "queued": False,
        "deduplicated": False,
    }
    assert no_candidate_data["status"] == "no_eligible_attempts"
    assert no_candidate_data["queued"] is False
    assert sent == []


def test_backfill_api_hides_cross_tenant_run(
    auth_enabled_client, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        project = db.get(MonitorProject, seeded["project_id"])
        project.tenant_id = 100
        db.commit()

    response = auth_enabled_client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections",
        headers={"Authorization": "Bearer tenant-b-token"},
    )

    assert response.status_code == 404
    assert response.json()["code"] == 40400


def test_backfill_api_dispatch_failure_closes_queued_runtime(
    client, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)

    def fail_send(run_id: int, job_id: str):
        raise RuntimeError("broker unavailable secret-token")

    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        fail_send,
    )

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )

    assert response.status_code == 503
    assert response.json()["message"] == "补录任务投递失败"
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "failed"
        assert runtime["error_summary"] == "dispatch_failed:RuntimeError"
        assert "secret-token" not in str(runtime)
```

- [ ] **Step 2: Run API tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "api"
```

Expected: endpoint returns 404 because the route and Actor do not exist.

- [ ] **Step 3: Add the response schema**

In `schemas.py`, add:

```python
class CollectionBackfillTriggerOut(BaseModel):
    run_id: int
    job_id: str | None = None
    status: Literal["queued", "running", "noop_completed", "no_eligible_attempts"]
    eligible_attempt_count: int = Field(ge=0)
    queued: bool
    deduplicated: bool
```

Import `Literal` from `typing` if the file does not already import it.

- [ ] **Step 4: Implement runtime merge, active detection, claim, and dispatch-failure cleanup**

Add to `collection_backfill.py`:

```python
from uuid import uuid4

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.services import runs as run_service


def collection_backfill_runtime(run: MonitorRun) -> dict:
    result_json = run.result_json or {}
    runtime = result_json.get("collection_backfill_runtime")
    return dict(runtime) if isinstance(runtime, dict) else {}


def collection_backfill_is_active(run: MonitorRun) -> bool:
    return collection_backfill_runtime(run).get("status") in ACTIVE_BACKFILL_STATUSES


def _write_collection_backfill_runtime(run: MonitorRun, runtime: dict) -> None:
    result_json = dict(run.result_json or {})
    result_json["collection_backfill_runtime"] = runtime
    run.result_json = result_json


def claim_collection_backfill(db: Session, run_id: int) -> CollectionBackfillTrigger:
    run = run_service.get_run_for_update(db, run_id)
    if run.collection_source != "molizhishu":
        raise BusinessException(
            message="当前补录接口仅支持模力指数采集任务",
            code=40912,
            status_code=409,
        )
    if run.collection_status == "completed":
        db.commit()
        return CollectionBackfillTrigger(run.id, None, "noop_completed", 0, False, False)
    if run.status not in run_service.RUN_TERMINAL_STATUSES or run.status == "cancelled" or run.collection_status not in {"partial_success", "failed"}:
        raise BusinessException(
            message="当前运行不是已结束且结果不完整的采集任务",
            code=40913,
            status_code=409,
        )
    if run.analysis_status == "running":
        raise BusinessException(
            message="分析正在进行中，请稍后再补录",
            code=40911,
            status_code=409,
        )
    current = collection_backfill_runtime(run)
    if current.get("status") in ACTIVE_BACKFILL_STATUSES:
        candidates = list_collection_backfill_candidates(db, run.id)
        db.commit()
        return CollectionBackfillTrigger(
            run.id,
            str(current["job_id"]),
            str(current["status"]),
            int(current.get("eligible_attempt_count") or len(candidates)),
            True,
            True,
        )
    candidates = list_collection_backfill_candidates(db, run.id)
    if not candidates:
        db.commit()
        return CollectionBackfillTrigger(
            run.id, None, "no_eligible_attempts", 0, False, False
        )
    job_id = str(uuid4())
    _write_collection_backfill_runtime(
        run,
        {
            "job_id": job_id,
            "status": "queued",
            "eligible_attempt_count": len(candidates),
            "queued_at": now_store().isoformat(),
            "started_at": None,
            "finished_at": None,
            "error_summary": None,
        },
    )
    db.commit()
    return CollectionBackfillTrigger(run.id, job_id, "queued", len(candidates), True, False)
```

Implement `mark_collection_backfill_dispatch_failed()` with a Run row lock and `(job_id, status=queued)` condition. Store only `exc.__class__.__name__` plus the fixed text `dispatch_failed`; do not persist raw exception strings containing URLs or credentials.

- [ ] **Step 5: Add the collection Actor and API route**

In `worker/actors/collection.py`:

```python
@dramatiq.actor(queue_name="collection", max_retries=0)
def backfill_failed_collections(run_id: int, job_id: str) -> None:
    from app.geo_monitoring.services import collection_backfill

    asyncio.run(collection_backfill.execute_collection_backfill(run_id, job_id))
```

Add this temporary `execute_collection_backfill()` so the Actor is executable at the end of Task 2; Task 3 replaces the scan body while preserving the signature and job guard:

```python
async def execute_collection_backfill(run_id: int, job_id: str) -> None:
    runtime = collection_service.get_runtime()
    with runtime.session_factory() as db:
        run = run_service.get_run_for_update(db, run_id)
        current = collection_backfill_runtime(run)
        if current.get("job_id") != job_id or current.get("status") != "queued":
            db.rollback()
            return
        started_at = now_store().isoformat()
        _write_collection_backfill_runtime(
            run,
            {
                **current,
                "status": "completed",
                "started_at": started_at,
                "finished_at": started_at,
                "analysis_queued": False,
            },
        )
        db.commit()
```

In `api/runs.py`, import the Actor and schema, then add:

```python
@router.post(
    "/runs/{run_id}/backfill-failed-collections",
    summary="手工补录失败采集数据",
)
def backfill_failed_collections_api(
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    claimed = collection_backfill_service.claim_collection_backfill(db, run_id)
    if claimed.queued and not claimed.deduplicated and claimed.job_id is not None:
        try:
            backfill_failed_collections.send(run_id, claimed.job_id)
        except Exception as exc:
            collection_backfill_service.mark_collection_backfill_dispatch_failed(
                db, run_id, claimed.job_id, exc.__class__.__name__
            )
            raise BusinessException(
                message="补录任务投递失败",
                code=1,
                status_code=503,
            ) from exc
    payload = CollectionBackfillTriggerOut(**claimed.__dict__)
    return success(payload.model_dump(mode="json"))
```

Use `code=1` for the generic broker-unavailable response because the approved contract allocates only `40912`–`40914`; do not silently add another public business code in implementation.

- [ ] **Step 6: Run API and Actor tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "api or dispatch or deduplicates"
```

Expected: all Task 2 tests pass.

- [ ] **Step 7: Review checkpoint**

Run:

```powershell
git diff --check
git status --short
```

Expected: Task 1–2 files only; no commit.

---

### Task 3: Provider Status/Result Scan and Per-Item Failure Isolation

**Files:**
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py`
- Modify: `backend/app/geo_monitoring/services/collection.py:1647-1827`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_callback.py:455-720`

**Interfaces:**
- Consumes: Task 1 candidates; existing `get_molizhishu_task_status()`, `extract_molizhishu_task_status_payload()`, `get_molizhishu_subtask_result()`, `handle_molizhishu_callback()`; Task 2 runtime/job identity.
- Produces: complete `execute_collection_backfill(run_id, job_id)`, synthetic payload builder, per-Batch/Attempt counters, terminal-failure normalization.

- [ ] **Step 1: Write failing provider-gate and recovery tests with respx**

At the top of the test file import `asyncio`, `httpx`, `respx`, `Settings`, `AdapterRegistry`, `MolizhishuAdapter`, `ApiKeyCredential`, `CredentialKeyPool`, and `collection_service`. Define a module-local runtime fixture because `provider_batch_env` in another test module is not visible here:

```python
BASE_URL = "https://molizhishu.test"


@pytest.fixture
def collection_backfill_env(session_factory, tmp_path):
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="test-token",
        MOLIZHISHU_BASE_URL=BASE_URL,
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=True,
        COLLECTION_RAW_RESPONSE_ENABLED=True,
    )
    registry = AdapterRegistry()
    registry.register(
        MolizhishuAdapter(
            code="molizhishu_deepseek_web",
            molizhishu_platform="deepseek",
            default_mode="reasoning_search",
            base_url=BASE_URL,
            timeout_seconds=0.5,
        )
    )
    key_pool = CredentialKeyPool(None)
    key_pool.register_platform_credentials(
        "molizhishu_deepseek_web",
        [
            ApiKeyCredential(
                platform_code="molizhishu_deepseek_web",
                api_key="test-token",
            )
        ],
    )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)
    try:
        yield runtime
    finally:
        collection_service.reset_runtime()


def _claim_job(session_factory, run_id: int) -> str:
    from app.geo_monitoring.services.collection_backfill import claim_collection_backfill

    with session_factory() as db:
        claimed = claim_collection_backfill(db, run_id)
    assert claimed.job_id is not None
    return claimed.job_id


def _mock_completed_status_and_rich_result():
    status_route = respx.get(f"{BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {"status": "completed"},
            },
        )
    )
    result_route = respx.get(
        f"{BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {
                    "subTaskId": "sub-backfill-1",
                    "status": "completed",
                    "answerContent": "晚到回答",
                    "pageScreenshot": "https://img.example/backfill.png",
                    "sentiment": "positive",
                    "reasoningProcess": {"summary": "摘要", "content": "补录推理"},
                    "referenceList": [
                        {
                            "index": 1,
                            "title": "补录引用",
                            "url": "https://example.com/backfill",
                            "site": "示例站点",
                        }
                    ],
                    "citationList": [{"index": 1}],
                },
            },
        )
    )
    return status_route, result_route
```

Then add:

```python
@respx.mock
def test_backfill_only_fetches_results_after_batch_completed(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    status_route = respx.get(
        "https://molizhishu.test/task/status/task-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "processing"}},
        )
    )
    result_route = respx.get(
        "https://molizhishu.test/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(200, json={"success": True, "code": 200, "data": {"status": "completed", "answerContent": "晚到回答"}})
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 1
    assert result_route.call_count == 0
```

Add a completed case using `_mock_completed_status_and_rich_result()` and assert outcome counters show one recovery. Add two Batches where the first status request returns 500 and the second completes; assert the second still recovers. Add separately named cases for result `processing`, `failed`, `stopped`, invalid JSON/envelope, and empty completed answer, with assertions for the exact Attempt/Observation state defined in the spec.

- [ ] **Step 2: Add a transaction-boundary test**

Use a status-route side effect that opens a second session and reads the job runtime. It must observe `status=running`, proving the Actor committed before HTTP:

```python
def status_side_effect(request: httpx.Request) -> httpx.Response:
    with session_factory() as check_db:
        run = check_db.get(MonitorRun, seeded["run_id"])
        runtime = run.result_json["collection_backfill_runtime"]
        assert runtime["status"] == "running"
    return httpx.Response(
        200,
        json={"success": True, "code": 200, "data": {"status": "completed"}},
    )
```

Also assert no Run/Observation lock is held by performing a harmless read in that second session. Do not introduce a cross-session write assertion on SQLite's single StaticPool connection.

- [ ] **Step 3: Run provider tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "batch or result or provider or transaction"
```

Expected: the temporary Actor body does not call provider endpoints; tests fail on zero calls and unchanged Observation.

- [ ] **Step 4: Implement job start, snapshot, and synthetic payload helpers**

Add exact helpers:

```python
@dataclass
class CollectionBackfillCounters:
    eligible_attempt_count: int = 0
    checked_batch_count: int = 0
    provider_incomplete_batch_count: int = 0
    request_failed_batch_count: int = 0
    checked_attempt_count: int = 0
    recovered_attempt_count: int = 0
    duplicate_attempt_count: int = 0
    provider_failed_attempt_count: int = 0
    request_failed_attempt_count: int = 0


def _synthetic_result_payload(
    candidate: CollectionBackfillCandidate,
    result_response: dict,
    job_id: str,
) -> dict:
    raw_data = result_response.get("data")
    data = dict(raw_data) if isinstance(raw_data, dict) else dict(result_response)
    data["taskId"] = candidate.provider_task_id
    data["subTaskId"] = candidate.provider_subtask_id
    return {
        "data": data,
        "_meta": {
            "source": "manual_collection_backfill",
            "job_id": job_id,
        },
    }
```

Implement `_start_job()` as a conditional Run row-lock transition from matching `queued` to `running`; return `False` for old/mismatched/terminal messages. Implement `_candidate_still_eligible()` by rerunning the same exact predicates for the single `attempt_id`, not by trusting the initial snapshot.

Use these exact helper signatures so Task 4/5 call sites remain consistent:

- `_start_job(session_factory, run_id: int, job_id: str) -> bool`
- `_load_candidate_snapshot(session_factory, run_id: int) -> list[CollectionBackfillCandidate]`
- `_group_candidates_by_batch(candidates: list[CollectionBackfillCandidate]) -> list[tuple[int, list[CollectionBackfillCandidate]]]`
- `_job_and_run_still_writable(session_factory, run_id: int, job_id: str) -> bool`
- `_candidate_still_eligible(session_factory, run_id: int, candidate: CollectionBackfillCandidate) -> bool`
- `_store_batch_status_response(session_factory, batch_id: int, status_response: dict) -> None`
- `_apply_backfill_result(session_factory, candidate: CollectionBackfillCandidate, payload: dict) -> MolizhishuCallbackResult`
- `_count_outcome(counters: CollectionBackfillCounters, outcome: MolizhishuCallbackResult) -> None`
- `_finish_job_failed(session_factory, run_id: int, job_id: str, error_code: str) -> None`

Implement every helper in this step. `_apply_backfill_result()` opens a new session, calls
`handle_molizhishu_callback(db, payload)`, and closes the session after that shared path commits.

- [ ] **Step 5: Implement sequential Batch scan outside transactions**

Implement `execute_collection_backfill()` with this order:

```python
async def execute_collection_backfill(run_id: int, job_id: str) -> None:
    runtime = collection_service.get_runtime()
    if not _start_job(runtime.session_factory, run_id, job_id):
        return
    candidates = _load_candidate_snapshot(runtime.session_factory, run_id)
    counters = CollectionBackfillCounters(eligible_attempt_count=len(candidates))
    grouped = _group_candidates_by_batch(candidates)
    for batch_id, batch_candidates in grouped:
        if not _job_and_run_still_writable(runtime.session_factory, run_id, job_id):
            _finish_job_failed(
                runtime.session_factory,
                run_id,
                job_id,
                error_code="run_not_writable",
            )
            return
        credential = await runtime.key_pool.acquire(
            batch_candidates[0].provider_platform_code,
            request_id=f"collection-backfill-{job_id}-{batch_id}",
        )
        try:
            status_response = await get_molizhishu_task_status(
                batch_candidates[0].provider_task_id,
                api_key=credential.api_key or "",
                base_url=runtime.settings.MOLIZHISHU_BASE_URL,
                timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
            )
        except AdapterError as exc:
            counters.request_failed_batch_count += 1
            _append_sanitized_error(exc.sanitized_message())
            continue
        counters.checked_batch_count += 1
        _store_batch_status_response(runtime.session_factory, batch_id, status_response)
        if extract_molizhishu_task_status_payload(status_response) != "completed":
            counters.provider_incomplete_batch_count += 1
            continue
        for candidate in batch_candidates:
            if not _candidate_still_eligible(runtime.session_factory, run_id, candidate):
                counters.duplicate_attempt_count += 1
                continue
            counters.checked_attempt_count += 1
            try:
                result_response = await get_molizhishu_subtask_result(
                    candidate.provider_task_id,
                    candidate.provider_subtask_id,
                    api_key=credential.api_key or "",
                    base_url=runtime.settings.MOLIZHISHU_BASE_URL,
                    timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
                    molizhishu_platform=candidate.molizhishu_platform,
                    mode=candidate.provider_mode,
                    last_status="completed",
                )
            except (AdapterError, MolizhishuPendingError) as exc:
                counters.request_failed_attempt_count += 1
                _append_sanitized_error(_safe_adapter_message(exc))
                continue
            result_data = result_response.get("data")
            result_status = (
                str(result_data.get("status") or "").strip()
                if isinstance(result_data, dict)
                else ""
            )
            if result_status in {"pending", "assigned", "processing"}:
                # 保持本地 poll-limit failed/error_code=pending，供下一次手工补录。
                continue
            outcome = _apply_backfill_result(
                runtime.session_factory,
                candidate,
                _synthetic_result_payload(candidate, result_response, job_id),
            )
            _count_outcome(counters, outcome)
    _finalize_collection_backfill(runtime.session_factory, run_id, job_id, counters)
```

Implement helpers rather than one monolithic function. Each helper that touches the database opens/closes its own session and commits before returning. `_store_batch_status_response` merges a `backfill_last_provider_status` key into `ProviderBatch.raw_status_json` so it preserves existing `poll_count` and normal-poll data.

Wrap the complete scan after `_start_job()` in `try/except Exception`. An unexpected Actor-level
exception must call `_finish_job_failed(session_factory, run_id, job_id,
error_code=exc.__class__.__name__)` using only the
exception class name and a fixed sanitized message, then return; it must not leave runtime
`running`. Keep expected Batch/Attempt `AdapterError` cases inside their local isolation blocks.

- [ ] **Step 6: Normalize terminal/invalid provider failures in the shared write path**

In `apply_observation_provider_result()` terminal failure branch, explicitly set:

```python
attempt.error_code = (
    ErrorCategory.CANCELLED.value
    if status == "stopped"
    else ErrorCategory.INVALID_REQUEST.value
)
```

Keep the existing provider status/result/error message and Observation status mapping. Add a small helper in `collection_backfill.py` for `invalid_payload` returned from a completed result: lock the still-eligible Attempt/Observation, set Attempt `provider_status="failed"`, `error_code="invalid_request"`, sanitized error message, provider result, and `finished_at`; leave Observation `failed/is_valid=False` and set its `invalid_reason` to the sanitized parse error. This removes the poll-limit marker so subsequent API calls do not retry a permanently invalid completed payload.

Extend `test_molizhishu_callback.py` with:

```python
def test_late_callback_terminal_failure_replaces_poll_limit_error(
    session_factory, tmp_path, monkeypatch
):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as seed_db:
        seeded = _seed_poll_limit_failed_observation(seed_db)
    payload = {
        "taskId": seeded["provider_task_id"],
        "subTaskId": seeded["provider_subtask_id"],
        "status": "failed",
        "errorMessage": "provider failed permanently",
    }
    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(db, payload)
    assert result.outcome == "failed_task"
    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert attempt.error_code == "invalid_request"
        assert "poll limit" not in attempt.error_message
```

Extend `_seed_poll_limit_failed_observation()`'s return dictionary with
`"attempt_id": attempt.id` so the assertion addresses the exact recovered Attempt.

- [ ] **Step 7: Run provider scan and callback regressions**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "batch or result or provider or transaction"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_callback.py
```

Expected: all new provider cases and existing callback idempotency cases pass.

- [ ] **Step 8: Review checkpoint**

Run:

```powershell
git diff --check
git status --short
```

Expected: no unrelated files; no commit.

---

### Task 4: Exact Attempt/Observation/Batch/Run Reconciliation and Analysis Requeue

**Files:**
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py`
- Test: `backend/tests/worker/test_analysis_actor.py`

**Interfaces:**
- Consumes: Task 3 scan outcomes and shared result write; Task 1 `refresh_run_aggregation_after_backfill()`; existing `refresh_batch_counters()` and `retrigger_run_analysis_after_recovery()`.
- Produces: `_finalize_collection_backfill(session_factory, run_id, job_id, counters) -> None`, exact runtime counters, analysis-after-commit behavior.

- [ ] **Step 1: Write a failing end-to-end field reconciliation test**

Mock a completed Batch/result and seed deliberately wrong Batch/Run aggregate values. After executing the Actor service, assert every user-requested field:

```python
@respx.mock
def test_backfill_reconciles_attempt_observation_batch_and_run_fields(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()
    analysis_calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append((run_id, True)) or True,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        observation = db.get(Observation, seeded["observation_id"])
        batch = db.get(ProviderBatch, seeded["batch_id"])
        run = db.get(MonitorRun, seeded["run_id"])
        assert attempt.provider_status == "success"
        assert attempt.provider_request_id == "sub-backfill-1"
        assert attempt.provider_result_json is not None
        assert attempt.error_code is None
        assert attempt.error_message is None
        assert attempt.finished_at is not None
        assert observation.status == "success"
        assert observation.is_valid is True
        assert observation.invalid_reason is None
        assert observation.raw_text == "晚到回答"
        assert observation.normalized_text == "晚到回答"
        assert observation.page_screenshot_url == "https://img.example/backfill.png"
        assert observation.provider_sentiment == "positive"
        assert observation.reasoning_content == "补录推理"
        assert observation.raw_response_json["callback"]["_meta"]["source"] == "manual_collection_backfill"
        assert batch.status == "completed"
        assert batch.completed_items == 1
        assert batch.failed_items == 0
        assert run.status == "completed"
        assert run.collection_status == "completed"
        assert run.success_query_count == 1
        assert run.failed_query_count == 0
        assert run.valid_answer_count == 1
        assert run.data_completeness_rate == Decimal("1.0000")
        assert run.succeeded_tasks == 1
        assert run.failed_tasks == 0
        assert run.error_summary is None
        assert run.fact_integrity_status == "pending"
        assert run.fact_integrity_checked_at is None
        assert run.fact_integrity_report_json is None
        runtime = run.result_json["collection_backfill_runtime"]
        assert runtime["status"] == "completed"
        assert runtime["recovered_attempt_count"] == 1
        assert runtime["remaining_eligible_attempt_count"] == 0
        assert runtime["analysis_queued"] is True
    assert analysis_calls == [(seeded["run_id"], True)]
```

Also assert exactly one `ObservationCitation` with the provider URL. Add a partial recovery test with two Observations: one recovered and one still failed; expect Run `partial_success`, all count fields `1/1`, `data_completeness_rate=0.5000`, and `error_summary` only for the remaining failure.

- [ ] **Step 2: Write analysis/no-analysis and ordering tests**

Add:

```python
@respx.mock
def test_no_recovery_reconciles_run_but_does_not_enqueue_analysis(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    respx.get(f"{BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "processing"}},
        )
    )
    analysis_calls: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append(run_id) or True,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.success_query_count == 0
        assert run.failed_query_count == 1
        assert run.valid_answer_count == 0
        assert run.data_completeness_rate == Decimal("0.0000")
        assert run.succeeded_tasks == 0
        assert run.failed_tasks == 1
        assert "batch poll limit exceeded" in run.error_summary
        runtime = run.result_json["collection_backfill_runtime"]
        assert runtime["provider_incomplete_batch_count"] == 1
        assert runtime["recovered_attempt_count"] == 0
        assert runtime["analysis_queued"] is False
    assert analysis_calls == []


@respx.mock
def test_analysis_enqueue_observes_committed_batch_and_run_aggregates(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()

    def retrigger_spy(db, run_id):
        check_run = db.get(MonitorRun, run_id)
        check_batch = db.get(ProviderBatch, seeded["batch_id"])
        assert check_run.succeeded_tasks == 1
        assert check_batch.completed_items == 1
        return True

    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        retrigger_spy,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["analysis_queued"] is True
```

- [ ] **Step 3: Run reconciliation tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "reconciles or recovery or enqueue_observes"
```

Expected: provider recovery may pass, but stale Run fields/runtime/analysis assertions fail until finalization is implemented.

- [ ] **Step 4: Implement Batch and Run finalization in the required order**

Add helpers that open separate sessions:

```python
def _refresh_touched_batches(session_factory, batch_ids: set[int]) -> None:
    with session_factory() as db:
        for batch_id in sorted(batch_ids):
            batch = db.get(ProviderBatch, batch_id)
            if batch is None or batch.is_deleted:
                continue
            refresh_batch_counters(db, batch)
            if batch.status in collection_service.TERMINAL_BATCH_STATUSES and batch.completed_at is None:
                batch.completed_at = now_store()
        db.commit()


def _refresh_run_after_scan(session_factory, run_id: int) -> None:
    with session_factory() as db:
        run = run_service.get_run_for_update(db, run_id)
        run_service.refresh_run_aggregation_after_backfill(db, run)
        db.commit()
```

Call these only after all per-Attempt writes have committed. Always refresh the Run after a completed scan, including zero-recovery scans.

- [ ] **Step 5: Implement integrity invalidation, analysis requeue, and final runtime**

For `recovered_attempt_count > 0`, lock Run, set:

```python
run.fact_integrity_status = "pending"
run.fact_integrity_checked_at = None
run.fact_integrity_report_json = None
```

Commit these fields before calling `run_service.retrigger_run_analysis_after_recovery(db, run_id)`. Catch an enqueue exception without rolling back facts; store `analysis_queued=False` and a sanitized fixed-class error summary. Count remaining candidates by rerunning `list_collection_backfill_candidates()` after all writes.

Finalize runtime with all approved fields:

```python
{
    "job_id": job_id,
    "status": "completed",
    "eligible_attempt_count": counters.eligible_attempt_count,
    "checked_batch_count": counters.checked_batch_count,
    "provider_incomplete_batch_count": counters.provider_incomplete_batch_count,
    "request_failed_batch_count": counters.request_failed_batch_count,
    "checked_attempt_count": counters.checked_attempt_count,
    "recovered_attempt_count": counters.recovered_attempt_count,
    "duplicate_attempt_count": counters.duplicate_attempt_count,
    "provider_failed_attempt_count": counters.provider_failed_attempt_count,
    "request_failed_attempt_count": counters.request_failed_attempt_count,
    "remaining_eligible_attempt_count": remaining_count,
    "analysis_queued": analysis_queued,
    "started_at": started_at,
    "finished_at": now_store().isoformat(),
    "error_summary": sanitized_summary,
}
```

Update runtime only when its stored `job_id` still matches. Limit `error_summary` to a small fixed number of entries and 2,000 characters total; pass each adapter error through `sanitized_message()` and never include headers/tokens.

- [ ] **Step 6: Run exact field and analysis actor tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "reconciles or recovery or enqueue_observes"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_analysis_actor.py -k "force or enqueue"
```

Expected: field reconciliation, ordering, force reanalysis, and existing analysis idempotency tests pass.

- [ ] **Step 7: Review checkpoint**

Run:

```powershell
git diff --check
git status --short
```

Expected: only scoped implementation/test files; no commit.

---

### Task 5: Bidirectional Analysis Exclusion, Duplicate Messages, and Run Deletion Safety

**Files:**
- Modify: `backend/app/geo_monitoring/api/analysis.py:86-151`
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py:1-75`
- Test: `backend/tests/geo_monitoring/test_collection_backfill_api.py`

**Interfaces:**
- Consumes: Task 1 `get_run_for_update()`; Task 2 `collection_backfill_is_active()`; Task 3/4 job guard and finalization.
- Produces: HTTP `40914` analysis guard; stale/duplicate Actor no-op; cancel/soft-delete safe exit.

- [ ] **Step 1: Write failing active-backfill analysis test**

In `test_analysis_api.py`:

```python
def test_trigger_analysis_rejects_active_collection_backfill(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.result_json = {
            **(run.result_json or {}),
            "collection_backfill_runtime": {
                "job_id": "job-active",
                "status": "running",
            },
        }
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40914
    assert "补录" in response.json()["message"]
```

Parametrize runtime `queued/running` as blocked and `completed/failed` as allowed.

- [ ] **Step 2: Write failing duplicate/stale/deleted Actor tests**

Add direct Actor-service tests:

```python
@respx.mock
def test_duplicate_actor_message_does_not_query_provider(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    job_id = _claim_job(session_factory, seeded["run_id"])
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        runtime = dict(run.result_json["collection_backfill_runtime"])
        runtime.update(
            {
                "status": "completed",
                "started_at": "2026-08-12T10:00:00",
                "finished_at": "2026-08-12T10:00:01",
            }
        )
        run.result_json = {**run.result_json, "collection_backfill_runtime": runtime}
        db.commit()
    status_route = respx.get(f"{BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(500)
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))
    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "failed"


@respx.mock
def test_old_job_id_cannot_overwrite_new_runtime(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        new_runtime = {
            "job_id": "new-job",
            "status": "queued",
            "eligible_attempt_count": 1,
            "queued_at": "2026-08-12T10:01:00",
        }
        run.result_json = {
            **(run.result_json or {}),
            "collection_backfill_runtime": new_runtime,
        }
        db.commit()
    status_route = respx.get(f"{BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(500)
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], "old-job"))

    assert status_route.call_count == 0
    with session_factory() as db:
        stored = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert stored == new_runtime


@respx.mock
def test_soft_deleted_run_stops_backfill_without_fact_write(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    job_id = _claim_job(session_factory, seeded["run_id"])
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.is_deleted = True
        db.commit()
    analysis_calls: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append(run_id) or True,
    )
    status_route = respx.get(f"{BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(500)
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    assert analysis_calls == []
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert observation.status == "failed"
        assert attempt.provider_result_json is None
```

- [ ] **Step 3: Run exclusion/safety tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analysis_api.py -k "backfill"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "duplicate_actor or old_job or soft_deleted"
```

Expected: manual analyze currently queues; stale/deleted safety tests expose missing guards.

- [ ] **Step 4: Lock Run and add the manual analysis guard**

Modify `trigger_run_analysis()` to use `get_run_for_update(db, run_id)` instead of `get_run()`, then insert before Agent config validation:

```python
if collection_backfill_is_active(run):
    raise BusinessException(
        message="采集补录正在进行，暂不可触发分析",
        code=40914,
        status_code=409,
    )
```

Preserve existing `40910`, `40911`, config validation, commit, and Actor send semantics.

- [ ] **Step 5: Complete job/run identity guards**

Ensure every runtime transition uses all of:

```text
MonitorRun.id = run_id
MonitorRun.is_deleted = false
collection_backfill_runtime.job_id = job_id
collection_backfill_runtime.status = expected current status
```

Before every external Batch and every result write, recheck Run not cancelled/deleted and job still active. A failed guard returns without provider/fact/analysis writes. Duplicate messages never change `finished_at`, counters, or a newer job's runtime.

- [ ] **Step 6: Run analysis and safety regressions**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py -k "duplicate or old_job or soft_deleted or analysis"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_stop_monitoring.py -k "late or analysis or soft_delete"
```

Expected: new mutual exclusion tests and existing stop/callback guards pass.

- [ ] **Step 7: Review checkpoint**

Run:

```powershell
git diff --check
git status --short
```

Expected: no unrelated changes; no commit.

---

### Task 6: Documentation, Full Risk-Matched Regression, and Final Review

**Files:**
- Create: `docs/change-notes/failed-collection-backfill.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md:505-645,930-950,985-1000`
- Verify: all implementation/test files from Tasks 1–5

**Interfaces:**
- Consumes: final HTTP contract, runtime fields, state machine, error codes, tests.
- Produces: feature-branch change-note and current lifecycle documentation; no total-document edits.

- [ ] **Step 1: Write the monitoring change-note**

Create `docs/change-notes/failed-collection-backfill.md` with these concrete sections:

```markdown
# 失败采集数据手工补录接口变更片段

> **日期：** 2026-08-12
> **设计：** `docs/superpowers/specs/2026-08-12-failed-collection-backfill-design.md`

## 1. 接口

| 方法 | 标准路径 | v1 兼容路径 |
| --- | --- | --- |
| POST | `/api/geo-monitoring/runs/{run_id}/backfill-failed-collections` | `/api/v1/geo-monitoring/runs/{run_id}/backfill-failed-collections` |

## 2. 前置条件与错误码

- 仅 `molizhishu`、Run 已终态、`collection_status=partial_success/failed`。
- `completed` 返回 `noop_completed`；无 poll-limit 候选返回 `no_eligible_attempts`。
- `40911`：分析运行中；`40912`：非模力指数；`40913`：Run 状态不允许；`40914`：补录运行中禁止手工分析。

## 3. 候选与第三方门禁

- 仅 `provider_status=failed + error_code=pending + batch poll limit exceeded + Observation failed`。
- Batch 上游状态必须 completed 才查询 result。

## 4. 回填与聚合字段

- Attempt 成功时更新 `provider_status=success`、`provider_request_id`、
  `provider_result_json`、`finished_at`，清空 poll-limit `error_code/error_message`；
  不创建新 Attempt，不改变 provider IDs、批次、模式和 `attempt_no`。
- Observation 更新回答、标准化文本、模型、tokens、延迟、截图、provider 情感、推理、
  原始响应、`collected_at`、`status/is_valid/invalid_reason`；身份、Prompt、平台、品牌导向
  快照和版本字段不变；引用按 Observation 幂等写入。
- `ProviderBatch.completed_items=count(success Observation)`；
  `failed_items=count(failed/cancelled Observation)`；全成功为 `completed`，全失败为
  `failed`，终态混合为 `partial_completed`，仍有未终态为 `processing`。
- `MonitorRun.success_query_count=succeeded_tasks=count(success)`；
  `failed_query_count=failed_tasks=count(failed)`；
  `cancelled_tasks=count(cancelled)`；
  `valid_answer_count=count(success AND is_valid)`；
  `data_completeness_rate=valid_answer_count/(total_tasks or expected_query_count)`，
  Decimal 保留 4 位；`error_summary` 从仍失败 Observation 的最新 Attempt 重建。
- Run 原 `completed_at/finished_at` 不变；Batch 原 `total_items`、Run 原
  `total_tasks/expected_query_count` 不变；Batch 首次进入终态且 `completed_at` 为空时才补写。

## 5. 队列、幂等和分析

- collection Actor、`result_json.collection_backfill_runtime`、job_id 幂等、callback 竞态和有恢复才 force 分析。

## 6. 测试

- API：queued、completed no-op、无候选、状态/来源/租户门禁、重复认领和 dispatch failure。
- Provider：Batch completed 门禁、result 状态矩阵、HTTP/解析失败隔离、事务外请求。
- 持久化：Attempt/Observation 字段、引用幂等、Batch/Run 全量事实聚合与时间保留。
- 并发：callback 先后顺序、重复/旧 Actor 消息、软删除 Run、安全脱敏。
- 分析：有恢复才 force 重跑、无恢复不入队、活动补录与手工分析双向互斥。
- 回归：`test_molizhishu_collection.py`、`test_molizhishu_callback.py`、
  `test_molizhishu_provider_batch.py`、Run 生命周期/API 与 `test_analysis_actor.py`。

## 7. 其他影响

- 无 migration、无配置、无 Docker/README 变化；报告不自动重生成；总 API/原型文档由集成阶段同步。
```

- [ ] **Step 2: Update the lifecycle document**

In `docs/geo-monitor/采集任务生命周期说明.md`:

1. After §6.5.4 add “手工补录晚到结果”，描述 API → collection Actor → status gate → result → callback write path。
2. After §8.4 add Run 恢复聚合公式，逐项写出 `success_query_count`、`failed_query_count`、`valid_answer_count`、`data_completeness_rate`、`succeeded_tasks`、`failed_tasks`、`cancelled_tasks`、`error_summary`。
3. 写出 ProviderBatch `completed_items/failed_items/status` 的全量事实重算。
4. 在分析阶段说明 `queued/running` 补录与 `/analyze` 的 `40914` 互斥，以及有恢复才 `force=True`。
5. 在实现状态表中新增“失败采集手工补录 ✅ 已实现”并链接 change-note。

- [ ] **Step 3: Run the complete targeted suite**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_collection.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\geo_monitoring\test_runs.py backend\tests\geo_monitoring\test_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_analysis_actor.py
```

Expected: all commands exit 0. If a failure is unrelated and pre-existing, capture the exact test name/output and stop before claiming completion.

- [ ] **Step 4: Run document and diff validation**

Run:

```powershell
rg -n "TBD|TODO|FIXME|待定|待确认" docs\change-notes\failed-collection-backfill.md docs\geo-monitor\采集任务生命周期说明.md
rg -n "MOLIZHISHU_API_TOKEN|Bearer [A-Za-z0-9._-]{12,}|password=" docs\change-notes\failed-collection-backfill.md docs\geo-monitor\采集任务生命周期说明.md backend\app\geo_monitoring\services\collection_backfill.py backend\tests\geo_monitoring\test_collection_backfill_api.py
git diff --check
git status --short
git diff --stat
```

Expected: placeholder/sensitive searches return no matches; `git diff --check` exits 0; status contains only the planned spec/plan/implementation/test/change-note/lifecycle files.

- [ ] **Step 5: Perform final spec-to-diff review**

Check each approved requirement against a test and implementation line:

```text
completed no-op
terminal incomplete Run only
poll-limit candidate only
Batch completed gate
no HTTP in DB transaction
Attempt/Observation exact fields
ProviderBatch status/completed_items/failed_items
MonitorRun requested fields and formulas
historical completed timestamps preserved
job_id dedupe and stale message guard
callback concurrency
analysis mutual exclusion and force requeue
runtime counters/error sanitization
no migration/config/automatic report regeneration
```

If any line lacks both implementation and test evidence, add it before completion. Do not commit unless the user explicitly authorizes a commit after reviewing the completed diff.

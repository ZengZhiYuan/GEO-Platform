# 每日零点采集失败自动补录 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增一个由 `geo_schedule` 统一表控、每日 08:00（`Asia/Shanghai`）执行的自动补录任务，对当日 00:00 计划触发且符合既有补录门禁的模力指数失败 Run 自动投递现有补录 Actor。

**Architecture:** 在统一调度层注册新的全局 system Cron 任务，Handler 只向 maintenance 队列投递扫描 Actor；扫描 Service 根据调度计划时刻计算目标日期、按 Run 自身 `result_json.planned_fire_time` 精筛零点 Run，再逐 Run 调用 API 与定时任务共享的认领/投递编排。实际第三方查询、事实恢复、聚合刷新和 force 分析继续只由现有 `backfill_failed_collections(run_id, job_id)` Actor 执行。

**Tech Stack:** Python 3、FastAPI、SQLAlchemy 2.0、Dramatiq、APScheduler 3.x、Pydantic、pytest、SQLite 测试数据库、PostgreSQL 生产数据库。

**Spec:** `docs/superpowers/specs/2026-09-09-midnight-collection-auto-backfill-design.md`

## Global Constraints

- 开始前执行 `git branch --show-current` 与 `git status --short`；保护用户已有改动，不创建、切换、合并、提交或推送分支，除非用户明确授权。
- 所有后端 Python 和 pytest 命令使用 `backend\.venv\Scripts\python.exe`；测试只使用 SQLite、Stub broker、mock HTTP 和 Fake Agent LLM。
- 新平台行固定初始化为 `code=monitoring.failed_collection_backfill`、`task_type=failed_collection_backfill`、`cron_expr=0 8 * * *`、`timezone=Asia/Shanghai`、`managed_by=platform`、`scope_type=global`、`enabled=true`、`misfire_policy=fire_once`。
- `geo_schedule` 是任务触发时间与启停状态的唯一事实来源；不得新增静态 APScheduler Cron、Settings/Nacos 触发开关或平行调度流程。
- 自动任务只处理 `trigger_type=schedule`、`collection_source=molizhishu`、Run 状态为 `partial_success/failed`、采集状态为 `partial_success/failed`、分析不在 `pending/running` 的当日零点计划 Run。
- 扫描使用 `created_at` 做 UTC 日期窗口粗筛，使用 `result_json.planned_fire_time` 换算到调度行时区后做零点槽位精筛；不得用 Actor 实际消费时间或 Run 创建分钟代替计划时刻。
- API 与定时任务必须共用既有 `claim_collection_backfill` 门禁和一个认领/投递编排；现有 HTTP 路径、响应 schema、错误码和鉴权边界保持不变。
- Scheduler Handler 只投递；扫描 Actor 不调用第三方 API；外部 API 与 Broker 调用不得位于数据库长事务内。
- 本版本不实现十分钟后复查、人工处理表、人工处置 API 或前端页面，不新增 Alembic migration。
- 监测行为变化写入 `docs/change-notes/` 并更新采集生命周期和 README；功能分支不直接修改监测总 API 文档或原型映射。

## File Structure

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 保持补录门禁和执行状态机的单一事实来源；新增 API/定时任务共享的认领与 Broker 投递编排。 |
| `backend/app/geo_monitoring/services/scheduled_collection_backfill.py` | 新建；负责计划日期解析、候选 Run keyset 扫描、零点槽位精筛和逐 Run 失败隔离。 |
| `backend/app/geo_monitoring/api/runs.py` | 将现有补录路由切换到共享编排，保持 API 契约不变。 |
| `backend/app/scheduler/handlers/maintenance.py` | 新增只投递扫描 Actor 的统一调度 Handler。 |
| `backend/app/worker/actors/schedule_tasks.py` | 新增 maintenance 队列扫描 Actor，并把计划时刻/时区传给扫描 Service。 |
| `backend/app/scheduler/task_registry.py` | 注册 `failed_collection_backfill` 的 global + cron + empty payload 契约。 |
| `backend/app/scheduler/platform_schedules.py` | 定义第 10 个平台调度规格，供 `create-missing` 写入 `geo_schedule`。 |
| `backend/app/scheduler/bootstrap.py` | 将新 code 纳入必需平台任务健康检查。 |
| `backend/tests/geo_monitoring/test_collection_backfill_api.py` | 共享编排、触发来源、API 回归和并发去重测试。 |
| `backend/tests/geo_monitoring/test_scheduled_collection_backfill.py` | 新建；扫描窗口、零点精筛、分页和逐 Run 隔离测试。 |
| `backend/tests/scheduler/test_schedule_handlers.py` | 新 Handler 投递、参数和非法时区测试。 |
| `backend/tests/worker/test_schedule_tasks_actor.py` | 新扫描 Actor 的解析与 Service 委托测试。 |
| `backend/tests/scheduler/test_platform_schedule_migration.py` | 第 10 个平台行、幂等初始化、注册表总数和 rollback 数量测试。 |
| `backend/tests/scheduler/test_schedule_bootstrap.py` | 新必需 code 的缺失 gauge/warning 回归。 |
| `docs/change-notes/daily-failed-collection-backfill.md` | 记录行为、配置数据、测试、部署和文档影响。 |
| `docs/geo-monitor/采集任务生命周期说明.md` | 增加每日自动补录链路和筛选边界。 |
| `README.md` | 更新平台任务数量、`create-missing` 和上线核对步骤。 |

---

### Task 1: 提炼人工与自动任务共享的补录认领/投递编排

**Files:**
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py:46-55,174-262`
- Modify: `backend/app/geo_monitoring/api/runs.py:111-139`
- Test: `backend/tests/geo_monitoring/test_collection_backfill_api.py:362-516`

**Interfaces:**
- Consumes: 现有 `claim_collection_backfill(db: Session, run_id: int) -> CollectionBackfillTrigger`、`mark_collection_backfill_dispatch_failed(...)` 和 `backfill_failed_collections.send(run_id, job_id)`。
- Produces: `CollectionBackfillDispatchError`；扩展后的 `claim_collection_backfill(..., trigger_source="manual", trigger_slot=None, schedule_code=None)`；`trigger_collection_backfill(db, run_id, *, dispatch, trigger_source, trigger_slot=None, schedule_code=None) -> CollectionBackfillTrigger`。

- [ ] **Step 1: 写出 API 触发来源与共享编排的失败测试**

在 `test_collection_backfill_api.py` 的 API 认领测试附近增加：

```python
def test_backfill_api_records_manual_trigger_source(
    client, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory, task_suffix="manual")
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: None,
    )

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )

    assert response.status_code == 200
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
    assert runtime["trigger_source"] == "manual"
    assert runtime["trigger_slot"] is None
    assert runtime["schedule_code"] is None
```

再增加共享函数只发送一次和发送失败收尾测试：

```python
def test_trigger_collection_backfill_dispatches_new_job_once(
    session_factory
):
    from app.geo_monitoring.services import collection_backfill

    seeded = _seed_backfill_run_in_new_session(session_factory, task_suffix="shared")
    sent = []
    with session_factory() as db:
        first = collection_backfill.trigger_collection_backfill(
            db,
            seeded["run_id"],
            dispatch=lambda run_id, job_id: sent.append((run_id, job_id)),
            trigger_source="scheduled",
            trigger_slot=datetime.fromisoformat("2026-09-09T00:00:00+08:00"),
            schedule_code="monitoring.failed_collection_backfill",
        )
        second = collection_backfill.trigger_collection_backfill(
            db,
            seeded["run_id"],
            dispatch=lambda run_id, job_id: sent.append((run_id, job_id)),
            trigger_source="scheduled",
            trigger_slot=datetime.fromisoformat("2026-09-09T00:00:00+08:00"),
            schedule_code="monitoring.failed_collection_backfill",
        )

    assert first.queued is True and first.deduplicated is False
    assert second.job_id == first.job_id and second.deduplicated is True
    assert sent == [(seeded["run_id"], first.job_id)]
```

- [ ] **Step 2: 运行测试并确认因接口尚不存在或 runtime 字段缺失而失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v `
  backend\tests\geo_monitoring\test_collection_backfill_api.py::test_backfill_api_records_manual_trigger_source `
  backend\tests\geo_monitoring\test_collection_backfill_api.py::test_trigger_collection_backfill_dispatches_new_job_once
```

Expected: FAIL，失败原因是 `trigger_collection_backfill` 未定义或
`collection_backfill_runtime` 缺少 `trigger_source`。

- [ ] **Step 3: 扩展认领元数据并实现共享编排**

在 `collection_backfill.py` 增加异常类型和类型导入：

```python
from collections.abc import Callable
from datetime import datetime, timezone


class CollectionBackfillDispatchError(RuntimeError):
    """补录 job 已认领，但 Broker 明确未接受消息。"""
```

把认领签名改为：

```python
def claim_collection_backfill(
    db: Session,
    run_id: int,
    *,
    trigger_source: Literal["manual", "scheduled"] = "manual",
    trigger_slot: datetime | None = None,
    schedule_code: str | None = None,
) -> CollectionBackfillTrigger:
```

创建新 runtime 时追加兼容字段；`trigger_slot` 必须归一化为 UTC ISO，人工调用写
`None`：

```python
if trigger_slot is not None and trigger_slot.tzinfo is None:
    raise ValueError("trigger_slot must be timezone-aware")

"trigger_source": trigger_source,
"trigger_slot": (
    trigger_slot.astimezone(timezone.utc).isoformat()
    if trigger_slot is not None
    else None
),
"schedule_code": schedule_code,
```

在 `mark_collection_backfill_dispatch_failed` 后增加共享编排：

```python
def trigger_collection_backfill(
    db: Session,
    run_id: int,
    *,
    dispatch: Callable[[int, str], object],
    trigger_source: Literal["manual", "scheduled"],
    trigger_slot: datetime | None = None,
    schedule_code: str | None = None,
) -> CollectionBackfillTrigger:
    claimed = claim_collection_backfill(
        db,
        run_id,
        trigger_source=trigger_source,
        trigger_slot=trigger_slot,
        schedule_code=schedule_code,
    )
    if not claimed.queued or claimed.deduplicated or claimed.job_id is None:
        return claimed
    try:
        dispatch(run_id, claimed.job_id)
    except Exception as exc:
        mark_collection_backfill_dispatch_failed(
            db, run_id, claimed.job_id, exc.__class__.__name__
        )
        raise CollectionBackfillDispatchError(
            f"collection backfill dispatch failed: {exc.__class__.__name__}"
        ) from exc
    return claimed
```

不要把原始异常消息写入异常文本或 runtime；只保留异常类名。

- [ ] **Step 4: 将 API 路由切换到共享编排**

用以下调用替换路由内重复的认领/发送代码：

```python
try:
    claimed = backfill_service.trigger_collection_backfill(
        db,
        run_id,
        dispatch=backfill_failed_collections.send,
        trigger_source="manual",
    )
except backfill_service.CollectionBackfillDispatchError as exc:
    raise BusinessException(
        message="补录任务投递失败",
        code=1,
        status_code=503,
    ) from exc
```

保留 `CollectionBackfillTriggerOut` 序列化逻辑，不向 API 响应增加触发来源字段。

- [ ] **Step 5: 运行 API 专项回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_collection_backfill_api.py
```

Expected: PASS；现有认领、409 门禁、发送失败 503、候选恢复和分析重排测试全部通过。

- [ ] **Step 6: 创建任务检查点；仅在用户明确授权提交时执行 commit**

```powershell
git diff --check
git status --short
# 仅在用户明确授权提交时：
git add backend/app/geo_monitoring/services/collection_backfill.py backend/app/geo_monitoring/api/runs.py backend/tests/geo_monitoring/test_collection_backfill_api.py
git commit -m "refactor(geo-monitoring): share collection backfill dispatch"
```

---

### Task 2: 实现当日零点失败 Run 扫描 Service

**Files:**
- Create: `backend/app/geo_monitoring/services/scheduled_collection_backfill.py`
- Create: `backend/tests/geo_monitoring/test_scheduled_collection_backfill.py`

**Interfaces:**
- Consumes: Task 1 的 `trigger_collection_backfill(...)` 和 `CollectionBackfillDispatchError`；`MonitorRun.result_json.planned_fire_time`；调用方注入的 `dispatch(run_id: int, job_id: str)`。
- Produces: `ScheduledBackfillCandidatePage`；`ScheduledBackfillScanSummary`；
  `load_scheduled_backfill_candidate_page(...) -> ScheduledBackfillCandidatePage`；
  `execute_scheduled_collection_backfill_scan(...) -> ScheduledBackfillScanSummary`。

- [ ] **Step 1: 为日期窗口与零点槽位写失败测试**

创建 `test_scheduled_collection_backfill.py`，定义 UTC helper 和最小 Run 工厂：

```python
from datetime import datetime, timezone
from uuid import uuid4

from app.geo_monitoring.models import MonitorRun
from app.core.exceptions import BusinessException
from app.geo_monitoring.services import collection_backfill
from app.geo_monitoring.services import scheduled_collection_backfill as service


def utc(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def seed_run(
    db,
    *,
    planned_fire_time: str,
    created_at: datetime,
    trigger_type="schedule",
    collection_source="molizhishu",
    status="partial_success",
    collection_status="partial_success",
    analysis_status="completed",
):
    run = MonitorRun(
        run_no=f"RUN-SCHEDULED-BACKFILL-{uuid4()}",
        project_id=1,
        prompt_set_id=1,
        prompt_set_version="v1",
        trigger_type=trigger_type,
        status=status,
        collection_status=collection_status,
        analysis_status=analysis_status,
        report_status="skipped",
        collection_source=collection_source,
        platform_codes=["molizhishu_deepseek_web"],
        expected_query_count=1,
        total_tasks=1,
        created_at=created_at,
        result_json={"planned_fire_time": planned_fire_time},
    )
    db.add(run)
    db.commit()
    return run.id
```

增加主路径测试：

```python
def test_list_candidates_uses_planned_midnight_not_created_minute(db):
    expected = seed_run(
        db,
        planned_fire_time="2026-09-08T16:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 7),
    )
    seed_run(
        db,
        planned_fire_time="2026-09-08T22:00:00+00:00",
        created_at=utc(2026, 9, 8, 22, 1),
    )

    page = service.load_scheduled_backfill_candidate_page(
        db,
        target_date=datetime(2026, 9, 9).date(),
        schedule_timezone="Asia/Shanghai",
        after_id=0,
        limit=100,
    )

    assert page.run_ids == [expected]
    assert page.scanned_count == 2
    assert page.last_id is not None
```

用参数化测试覆盖 `completed`、`cancelled`、`collecting`、`analyzing`、manual、retry、official 和非法/缺失/naive `planned_fire_time` 均不返回。

- [ ] **Step 2: 运行新测试并确认模块不存在**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v `
  backend\tests\geo_monitoring\test_scheduled_collection_backfill.py
```

Expected: FAIL with import error for `scheduled_collection_backfill`。

- [ ] **Step 3: 实现扫描窗口、精筛与 keyset 查询**

新模块定义：

```python
from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import validate_timezone_name
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.services import collection_backfill

SCHEDULE_CODE = "monitoring.failed_collection_backfill"
SCAN_BATCH_SIZE = 100
logger = logging.getLogger(__name__)


@dataclass
class ScheduledBackfillScanSummary:
    target_date: date
    scanned_run_count: int = 0
    eligible_run_count: int = 0
    queued_run_count: int = 0
    deduplicated_run_count: int = 0
    noop_completed_count: int = 0
    no_eligible_attempts_count: int = 0
    skipped_run_count: int = 0
    dispatch_failed_count: int = 0


@dataclass(frozen=True)
class ScheduledBackfillCandidatePage:
    run_ids: list[int]
    scanned_count: int
    last_id: int | None
```

实现 aware datetime 校验、调度时区解析和窗口计算：

```python
def _scan_window(
    planned_fire_time: datetime, schedule_timezone: str
) -> tuple[date, datetime, datetime, ZoneInfo]:
    if planned_fire_time.tzinfo is None:
        raise ValueError("planned_fire_time must be timezone-aware")
    zone = ZoneInfo(validate_timezone_name(schedule_timezone))
    target_date = planned_fire_time.astimezone(zone).date()
    local_start = datetime.combine(target_date, time.min, tzinfo=zone)
    local_end = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=zone)
    return target_date, local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc), zone
```

候选查询使用以下实现；只选择 `id` 和 `result_json`，逐行解析计划时刻，非法值记录脱敏 warning 并跳过：

```python
def _planned_slot_status(
    result_json: dict | None, *, target_date: date, zone: ZoneInfo
) -> Literal["missing", "invalid", "naive", "not_midnight", "matched"]:
    raw = (result_json or {}).get("planned_fire_time")
    if not isinstance(raw, str):
        return "missing"
    try:
        planned = datetime.fromisoformat(raw)
    except ValueError:
        return "invalid"
    if planned.tzinfo is None:
        return "naive"
    local = planned.astimezone(zone)
    if local.date() == target_date and local.hour == 0 and local.minute == 0:
        return "matched"
    return "not_midnight"


def load_scheduled_backfill_candidate_page(
    db: Session,
    *,
    target_date: date,
    schedule_timezone: str,
    after_id: int,
    limit: int,
) -> ScheduledBackfillCandidatePage:
    if limit <= 0:
        raise ValueError("limit must be positive")
    zone = ZoneInfo(validate_timezone_name(schedule_timezone))
    local_start = datetime.combine(target_date, time.min, tzinfo=zone)
    local_end = datetime.combine(
        target_date + timedelta(days=1), time.min, tzinfo=zone
    )
    rows = db.execute(
        select(MonitorRun.id, MonitorRun.result_json)
        .where(
            MonitorRun.id > after_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.trigger_type == "schedule",
            MonitorRun.collection_source == "molizhishu",
            MonitorRun.status.in_({"partial_success", "failed"}),
            MonitorRun.collection_status.in_({"partial_success", "failed"}),
            MonitorRun.analysis_status.notin_({"pending", "running"}),
            MonitorRun.created_at >= local_start.astimezone(timezone.utc),
            MonitorRun.created_at < local_end.astimezone(timezone.utc),
        )
        .order_by(MonitorRun.id.asc())
        .limit(limit)
    ).all()
    run_ids = []
    for run_id, result_json in rows:
        slot_status = _planned_slot_status(
            result_json, target_date=target_date, zone=zone
        )
        if slot_status == "matched":
            run_ids.append(run_id)
        else:
            logger.warning(
                "scheduled_collection_backfill_skip run_id=%s reason=%s",
                run_id,
                slot_status,
            )
    return ScheduledBackfillCandidatePage(
        run_ids=run_ids,
        scanned_count=len(rows),
        last_id=rows[-1][0] if rows else None,
    )
```

日志只包含 `run_id` 和稳定枚举，不包含原始 `planned_fire_time` 字符串。

- [ ] **Step 4: 为多批扫描和逐 Run 失败隔离写失败测试**

在新测试文件增加：

```python
def test_execute_scan_isolates_one_run_failure(
    db, session_factory, monkeypatch
):
    first = seed_run(
        db,
        planned_fire_time="2026-09-08T16:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 1),
    )
    second = seed_run(
        db,
        planned_fire_time="2026-09-08T16:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 2),
    )
    calls = []

    def fake_trigger(db, run_id, **kwargs):
        calls.append(run_id)
        if run_id == first:
            raise BusinessException(message="state changed", code=40913, status_code=409)
        return collection_backfill.CollectionBackfillTrigger(
            run_id, "job-2", "queued", 1, True, False
        )

    monkeypatch.setattr(
        service.collection_backfill, "trigger_collection_backfill", fake_trigger
    )

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        planned_fire_time=utc(2026, 9, 9, 0),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: None,
        batch_size=1,
    )

    assert calls == [first, second]
    assert summary.skipped_run_count == 1
    assert summary.queued_run_count == 1
```

另加三个断言：`batch_size=1` 时跨批无重复；Task 1 的
`CollectionBackfillDispatchError` 只增加 `dispatch_failed_count`；活动 job 增加
`deduplicated_run_count` 且不重复发送。

- [ ] **Step 5: 实现扫描编排与摘要计数**

先实现固定计数映射：

```python
def _count_trigger(
    summary: ScheduledBackfillScanSummary,
    result: collection_backfill.CollectionBackfillTrigger,
) -> None:
    if result.deduplicated:
        summary.deduplicated_run_count += 1
    elif result.queued:
        summary.queued_run_count += 1
    elif result.status == "noop_completed":
        summary.noop_completed_count += 1
    elif result.status == "no_eligible_attempts":
        summary.no_eligible_attempts_count += 1
```

核心循环按以下结构实现：

```python
def execute_scheduled_collection_backfill_scan(
    session_factory,
    *,
    planned_fire_time: datetime,
    schedule_timezone: str,
    dispatch: Callable[[int, str], object],
    batch_size: int = SCAN_BATCH_SIZE,
) -> ScheduledBackfillScanSummary:
    target_date, _start, _end, _zone = _scan_window(
        planned_fire_time, schedule_timezone
    )
    summary = ScheduledBackfillScanSummary(target_date=target_date)
    after_id = 0
    while True:
        with session_factory() as db:
            page = load_scheduled_backfill_candidate_page(
                db,
                target_date=target_date,
                schedule_timezone=schedule_timezone,
                after_id=after_id,
                limit=batch_size,
            )
        if page.last_id is None:
            break
        summary.scanned_run_count += page.scanned_count
        summary.eligible_run_count += len(page.run_ids)
        for run_id in page.run_ids:
            try:
                with session_factory() as db:
                    result = collection_backfill.trigger_collection_backfill(
                        db,
                        run_id,
                        dispatch=dispatch,
                        trigger_source="scheduled",
                        trigger_slot=planned_fire_time,
                        schedule_code=SCHEDULE_CODE,
                    )
                _count_trigger(summary, result)
            except collection_backfill.CollectionBackfillDispatchError:
                summary.dispatch_failed_count += 1
            except BusinessException:
                summary.skipped_run_count += 1
        after_id = page.last_id
    logger.info(
        "scheduled_collection_backfill_scan_completed",
        extra={"summary": asdict(summary)},
    )
    return summary
```

扫描级非预期异常不得被捕获，使 Actor 基础设施可以重试；日志不得输出 Run 内容或 Provider 数据。

- [ ] **Step 6: 运行扫描 Service 专项测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_scheduled_collection_backfill.py `
  backend\tests\geo_monitoring\test_collection_backfill_api.py
```

Expected: PASS。

- [ ] **Step 7: 创建任务检查点；仅在用户明确授权提交时执行 commit**

```powershell
git diff --check
git status --short
# 仅在用户明确授权提交时：
git add backend/app/geo_monitoring/services/scheduled_collection_backfill.py backend/tests/geo_monitoring/test_scheduled_collection_backfill.py
git commit -m "feat(geo-monitoring): scan midnight runs for backfill"
```

---

### Task 3: 接入统一调度 Handler 与 maintenance 扫描 Actor

**Files:**
- Modify: `backend/app/scheduler/handlers/maintenance.py:20-31,189-229`
- Modify: `backend/app/worker/actors/schedule_tasks.py:20-26,108-125`
- Modify: `backend/tests/scheduler/test_schedule_handlers.py:324-422,606-676`
- Modify: `backend/tests/worker/test_schedule_tasks_actor.py:414-535`

**Interfaces:**
- Consumes: Task 2 的 `execute_scheduled_collection_backfill_scan(...)`；现有
  `backfill_failed_collections.send`；`ScheduleTaskContext.planned_fire_time` 与
  `schedule_timezone`。
- Produces: `handle_failed_collection_backfill(...) -> ScheduleExecutionResult`；Dramatiq Actor
  `run_failed_collection_backfill_scan(planned_fire_time_iso: str, schedule_timezone: str)`。

- [ ] **Step 1: 为 Handler 投递和时区门禁写失败测试**

把新 Actor 加入 `maintenance_actor_spies`，并增加：

```python
def test_failed_collection_backfill_handler_dispatches_planned_time_and_timezone(
    maintenance_actor_spies, session_factory
):
    result = handle_failed_collection_backfill(
        global_context("failed_collection_backfill"),
        session_factory=session_factory,
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "maintenance"}
    assert maintenance_actor_spies["failed_collection_backfill"].args == (
        PLANNED.astimezone(timezone.utc).isoformat(),
        "Asia/Shanghai",
    )


def test_failed_collection_backfill_handler_rejects_missing_timezone(
    maintenance_actor_spies, session_factory
):
    context = ScheduleTaskContext(
        schedule_id=1,
        execution_log_id=1,
        schedule_code="monitoring.failed_collection_backfill",
        task_type="failed_collection_backfill",
        scope_type="global",
        scope_id=None,
        planned_fire_time=PLANNED,
        schedule_timezone=None,
        payload=EmptyPayload(),
    )
    with pytest.raises(RuntimeError, match="context.schedule_timezone"):
        handle_failed_collection_backfill(context, session_factory=session_factory)
    assert maintenance_actor_spies["failed_collection_backfill"].calls == 0
```

- [ ] **Step 2: 为扫描 Actor 委托写失败测试**

在 `test_schedule_tasks_actor.py` 增加：

```python
def test_failed_collection_backfill_actor_parses_planned_time_and_delegates(
    monkeypatch
):
    called = {}
    sent = []

    monkeypatch.setattr(
        schedule_tasks_module.backfill_failed_collections,
        "send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )

    def fake_scan(session_factory, *, planned_fire_time, schedule_timezone, dispatch):
        called["planned_fire_time"] = planned_fire_time
        called["schedule_timezone"] = schedule_timezone
        dispatch(42, "job-42")
        return SimpleNamespace(queued_run_count=0)

    monkeypatch.setattr(
        schedule_tasks_module.scheduled_collection_backfill_service,
        "execute_scheduled_collection_backfill_scan",
        fake_scan,
    )
    schedule_tasks_module.run_failed_collection_backfill_scan.fn(
        "2026-09-09T00:00:00+00:00", "Asia/Shanghai"
    )

    assert called["planned_fire_time"] == utc(2026, 9, 9)
    assert called["schedule_timezone"] == "Asia/Shanghai"
    assert sent == [(42, "job-42")]
```

- [ ] **Step 3: 运行测试并确认新 Handler/Actor 尚不存在**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v `
  backend\tests\scheduler\test_schedule_handlers.py -k failed_collection_backfill `
  backend\tests\worker\test_schedule_tasks_actor.py -k failed_collection_backfill
```

Expected: FAIL with missing imports or attributes。

- [ ] **Step 4: 实现 dispatch-only Handler**

在 `maintenance.py` 导入扫描 Actor，并增加：

```python
def handle_failed_collection_backfill(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    schedule_timezone = _require_timezone(
        context.schedule_timezone, where="context.schedule_timezone"
    )
    dispatch_actor_message(
        run_failed_collection_backfill_scan,
        context.planned_fire_time.astimezone(timezone.utc).isoformat(),
        schedule_timezone,
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "maintenance"}),
    )
```

Handler 不查询 MonitorRun，不读取 Provider 配置，也不持有 Session。

- [ ] **Step 5: 实现 maintenance 队列扫描 Actor**

在 `schedule_tasks.py` 顶层导入 scheduled Service 和现有 collection Actor，增加：

```python
@dramatiq.actor(queue_name="maintenance", max_retries=3)
def run_failed_collection_backfill_scan(
    planned_fire_time_iso: str, schedule_timezone: str
) -> None:
    scheduled_collection_backfill_service.execute_scheduled_collection_backfill_scan(
        SessionLocal,
        planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
        schedule_timezone=schedule_timezone,
        dispatch=backfill_failed_collections.send,
    )
```

`schedule_tasks.py` 顶层增加：

```python
from app.geo_monitoring.services import (
    scheduled_collection_backfill as scheduled_collection_backfill_service,
)
from app.worker.actors.collection import backfill_failed_collections
```

`collection.py` 不导入 `schedule_tasks.py`，因此该单向导入不形成循环；不得在 Actor 内复制候选 SQL或认领规则。

- [ ] **Step 6: 运行 Handler 与 Actor 专项测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\scheduler\test_schedule_handlers.py `
  backend\tests\worker\test_schedule_tasks_actor.py
```

Expected: PASS；现有五类维护 Handler/Actor 行为不回归。

- [ ] **Step 7: 创建任务检查点；仅在用户明确授权提交时执行 commit**

```powershell
git diff --check
git status --short
# 仅在用户明确授权提交时：
git add backend/app/scheduler/handlers/maintenance.py backend/app/worker/actors/schedule_tasks.py backend/tests/scheduler/test_schedule_handlers.py backend/tests/worker/test_schedule_tasks_actor.py
git commit -m "feat(scheduler): dispatch daily collection backfill scan"
```

---

### Task 4: 注册第 10 个 `geo_schedule` 平台任务

**Files:**
- Modify: `backend/app/scheduler/platform_schedules.py:1-19,53-170,187-213,388-470`
- Modify: `backend/app/scheduler/task_registry.py:489-566`
- Modify: `backend/app/scheduler/bootstrap.py:64-75,420-440`
- Modify: `backend/tests/scheduler/test_platform_schedule_migration.py:1-42,126-207,306-400`
- Modify: `backend/tests/scheduler/test_schedule_bootstrap.py:1-7,622-667`

**Interfaces:**
- Consumes: Task 3 的 `handle_failed_collection_backfill`。
- Produces: `PLATFORM_SCHEDULE_SPECS` 中的稳定 code
  `monitoring.failed_collection_backfill`；TaskRegistry 定义
  `failed_collection_backfill`；bootstrap 必需 code 健康检查。

- [ ] **Step 1: 先把平台规格测试更新为 10 行/11 个 task type**

在 `EXPECTED_CODES` 增加新 code，把 `created/disabled` 的精确断言从 9 改为 10，注册表总数从 10 改为 11，并在规格表测试增加：

```python
row = rows["monitoring.failed_collection_backfill"]
assert row.name == "失败采集自动补录（每日）"
assert row.task_class == "system"
assert row.task_type == "failed_collection_backfill"
assert row.scope_type == "global"
assert row.scope_id is None
assert row.managed_by == "platform"
assert row.trigger_type == "cron"
assert row.cron_expr == "0 8 * * *"
assert row.timezone == "Asia/Shanghai"
assert row.task_payload == {}
assert row.enabled is True
assert row.misfire_policy == "fire_once"
```

把测试名称和注释中的“九个平台”更新为“十个平台”，“十个 task type”更新为“十一个 task type”。

- [ ] **Step 2: 运行平台初始化测试并确认精确数量失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v `
  backend\tests\scheduler\test_platform_schedule_migration.py
```

Expected: FAIL；实际仍创建 9 行且 TaskRegistry 缺少
`failed_collection_backfill`。

- [ ] **Step 3: 注册 TaskDefinition**

在 `register_system_maintenance_task_definitions` 的惰性导入中加入
`handle_failed_collection_backfill`，并注册：

```python
registry.register(
    TaskDefinition(
        task_type="failed_collection_backfill",
        allowed_scopes=frozenset({"global"}),
        allowed_trigger_types=frozenset({"cron"}),
        payload_model=EmptyPayload,
        execute=handle_failed_collection_backfill,
        retry_failed_slot=False,
        failed_slot_retry_window_seconds=None,
        retryable_error_codes=frozenset(),
    )
)
```

- [ ] **Step 4: 增加平台规格与必需 code**

在 `PLATFORM_SCHEDULE_SPECS` 的 monitoring system 任务附近增加：

```python
PlatformScheduleSpec(
    code="monitoring.failed_collection_backfill",
    name="失败采集自动补录（每日）",
    task_class="system",
    task_type="failed_collection_backfill",
    trigger_type="cron",
    cron_expr="0 8 * * *",
    timezone="Asia/Shanghai",
),
```

并在 `REQUIRED_PLATFORM_SCHEDULE_CODES` 增加同一 code。同步所有平台任务数量注释、docstring 和迁移摘要测试，禁止只改测试数字而漏掉生产健康检查集合。

- [ ] **Step 5: 验证 `create-missing`、注册表与 bootstrap 健康检查**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\scheduler\test_platform_schedule_migration.py `
  backend\tests\scheduler\test_task_registry.py `
  backend\tests\scheduler\test_schedule_bootstrap.py
```

Expected: PASS；首次 `created == 10`，第二次 `created == 0`，有效 code 集合精确为 10，TaskRegistry 类型数为 11，缺失 gauge 包含新 code。

- [ ] **Step 6: 创建任务检查点；仅在用户明确授权提交时执行 commit**

```powershell
git diff --check
git status --short
# 仅在用户明确授权提交时：
git add backend/app/scheduler/platform_schedules.py backend/app/scheduler/task_registry.py backend/app/scheduler/bootstrap.py backend/tests/scheduler/test_platform_schedule_migration.py backend/tests/scheduler/test_schedule_bootstrap.py
git commit -m "feat(scheduler): register daily failed collection backfill"
```

---

### Task 5: 文档、专项回归与发布验收

**Files:**
- Create: `docs/change-notes/daily-failed-collection-backfill.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md:571-583,1010-1040`
- Modify: `README.md:470-510`
- Verify: all files changed by Tasks 1-4

**Interfaces:**
- Consumes: Tasks 1-4 的最终行为、平台 code、task type、Cron/时区和测试输出。
- Produces: 可供集成、部署和运维验收的 change-note、生命周期说明和 README 步骤；无新 API schema。

- [ ] **Step 1: 写监测侧 change-note**

创建 `docs/change-notes/daily-failed-collection-backfill.md`，正文必须包含以下确定内容：

```markdown
# 每日失败采集自动补录

## 变更摘要
- 新增 `monitoring.failed_collection_backfill` 平台调度行，每日 08:00（Asia/Shanghai）触发。
- 仅扫描当日 00:00 计划触发且符合既有补录门禁的 molizhishu 定时 Run。
- 人工 API 与自动任务共用认领、幂等和 collection Actor 执行链路；API 契约不变。

## 配置与部署影响
- `geo_schedule` 平台有效 code 数由 9 增至 10。
- 发布后执行 `backend/.venv/Scripts/python.exe -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing`。
- 不新增 Settings/Nacos 键，不新增 Alembic migration。

## 原型与接口影响
- 无新页面、无新路由、无请求或响应字段变化。
- 本版本不包含十分钟复查或人工处理表。

## 验证范围
- `test_collection_backfill_api.py`
- `test_scheduled_collection_backfill.py`
- `backend/tests/scheduler`
- `test_schedule_tasks_actor.py`
- 自动化测试使用 Stub broker 和 mock HTTP，未访问真实模力指数或付费 LLM。
```

最终交付中的通过数量和耗时只引用 Task 5 Step 3 的实际输出；未运行的命令不得写为通过。

- [ ] **Step 2: 更新生命周期与 README**

在生命周期 §6.5.5 增加自动链路：

```text
geo_schedule: monitoring.failed_collection_backfill（0 8 * * *，Asia/Shanghai）
  -> Handler
  -> maintenance 扫描 Actor
  -> 当日 00:00 scheduled + molizhishu + 终态不完整 Run
  -> 共享认领/投递
  -> collection backfill Actor
```

明确：计划日期来自 08:00 调度槽位，零点身份来自 Run 的
`result_json.planned_fire_time`；非终态、分析活动、取消、其他来源和非零点 Run
跳过；最终执行仍遵循现有补录门禁和 runtime。

在 README 的统一调度发布步骤把平台 code 数从 9 更新为 10，补充新 code、
`create-missing` 幂等核对、`next_run_at/sync_error_*` 检查以及 maintenance/collection
Worker 必须在线。不要修改总 API 文档或原型映射。

- [ ] **Step 3: 运行完整专项回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_collection_backfill_api.py `
  backend\tests\geo_monitoring\test_scheduled_collection_backfill.py `
  backend\tests\scheduler `
  backend\tests\worker\test_schedule_tasks_actor.py
```

Expected: PASS。若出现基线外失败，先按 `superpowers:systematic-debugging` 定位根因；不得通过删断言、扩大 mock 或跳过用例掩盖失败。

- [ ] **Step 4: 运行静态、文档和敏感信息检查**

Run:

```powershell
git diff --check
rg -n "TB[D]|TO[D]O|PLACEHOLDE[R]|真实.*token|Authorization: Bearer" `
  docs/change-notes/daily-failed-collection-backfill.md `
  docs/geo-monitor/采集任务生命周期说明.md `
  README.md
git status --short
git diff --stat
```

Expected: `git diff --check` 无输出；文档无占位符或真实凭据；状态只包含本计划列出的文件和用户原有改动。

- [ ] **Step 5: 按仓库规则同步 CodeGraph（仅当 `.codegraph/` 存在）**

Run:

```powershell
if (Test-Path .codegraph) {
  codegraph status
  codegraph sync
  codegraph status
} else {
  Write-Output "CodeGraph skipped: .codegraph directory is absent"
}
```

Expected: 当前工作树没有 `.codegraph/` 时明确输出 skipped；若存在，sync 后状态正常。索引失败单独报告，不推翻已通过测试。

- [ ] **Step 6: 形成发布验收清单**

在最终交付中列出以下生产步骤，但不得在自动测试阶段连接真实生产库或执行付费采集：

```powershell
backend\.venv\Scripts\python.exe -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing
```

发布人员需要核对：

1. 新 code 唯一有效且字段与设计 §5 一致；
2. 第二次 `create-missing` 为 `created=0`；
3. `next_run_at` 为下一个 Asia/Shanghai 08:00，`sync_error_*` 为空；
4. Scheduler、worker-maintenance、worker-collection 在线；
5. 首次窗口的执行日志显示扫描消息已投递；
6. 目标 Run 的 `collection_backfill_runtime.trigger_source=scheduled`，实际结果以 runtime 而非 Scheduler success 判断；
7. 需要止血时先将该平台行 `enabled=false` 并清空 `next_run_at`，不删除历史。

- [ ] **Step 7: 创建最终检查点；仅在用户明确授权提交时执行 commit**

```powershell
git diff --check
git status --short
# 仅在用户明确授权提交时：
git add backend/app backend/tests docs/change-notes/daily-failed-collection-backfill.md docs/geo-monitor/采集任务生命周期说明.md README.md
git commit -m "feat(geo-monitoring): automate midnight collection backfill"
```

提交前再次确认暂存区不包含用户原有改动、敏感信息或本计划范围外文件。

## Final Verification

完成实现后、声明成功前必须使用 `superpowers:verification-before-completion`，以本次实际输出为证据核对：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_collection_backfill_api.py `
  backend\tests\geo_monitoring\test_scheduled_collection_backfill.py `
  backend\tests\scheduler `
  backend\tests\worker\test_schedule_tasks_actor.py
git diff --check
git status --short
```

最终报告必须分别说明：测试通过数量与耗时、未运行的更大范围测试、CodeGraph 是否跳过、文档与平台行初始化影响、工作树中是否存在用户原有改动，以及代码是否提交。

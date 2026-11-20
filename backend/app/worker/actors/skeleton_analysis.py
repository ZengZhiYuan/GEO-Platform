"""信源文章骨架分析 Dramatiq Actor（短 Planner + 分类/组合 task + 批次扫描）。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy.orm import Session

import dramatiq

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.timezone import now_store, to_store
from app.geo_generate.services.skeleton.classification_execution import (
    execute_classification_task,
)
from app.geo_generate.services.skeleton.combo_execution import execute_combo_task
from app.geo_generate.services.skeleton.dispatch import dispatch_task_ids
from app.geo_generate.services.skeleton.run_analysis_execution import (
    execute_run_analysis_task,
)
from app.geo_generate.services.skeleton.pipeline import enqueue_skeleton_batch
from app.geo_generate.services.skeleton.preparation import (
    prepare_skeleton_run as _prepare_skeleton_run_service,
)
from app.geo_generate.services.skeleton.reconciliation import (
    reconcile_skeleton_tasks as _reconcile_skeleton_tasks_service,
)
from app.scheduler.execution_store import record_business_outcome
from app.worker import broker as _broker  # noqa: F401

logger = logging.getLogger(__name__)

_session_factory: Callable[[], Session] | None = None
_PREPARE_ACTOR_TIME_LIMIT_MS = 240_000


def configure_session_factory(factory: Callable[[], Session]) -> None:
    global _session_factory
    _session_factory = factory


def reset_session_factory() -> None:
    global _session_factory
    _session_factory = None


def _open_session() -> Session:
    if _session_factory is not None:
        return _session_factory()
    return SessionLocal()


def _record_batch_outcome(
    execution_log_id: int | None,
    *,
    status: str,
    payload: dict,
    error_code=None,
    expected_count: int | None = None,
) -> None:
    if execution_log_id is None:
        return
    try:
        db = _open_session()
        try:
            record_business_outcome(
                db,
                int(execution_log_id),
                status=status,
                now=now_store(),
                expected_count=(
                    int(payload.get("enqueued", 0))
                    if expected_count is None
                    else expected_count
                ),
                error_code=error_code,
                detail=payload,
            )
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - 观测证据失败不得改变批次结果
        logger.exception(
            "skeleton batch business outcome recording failed "
            "execution_log_id=%s",
            execution_log_id,
        )


def skeleton_classify_actor_time_limit_ms(settings: object | None = None) -> int:
    """将分类 Actor 秒级配置转为 Dramatiq time_limit（毫秒）。"""
    cfg = settings if settings is not None else get_settings()
    seconds = int(
        getattr(cfg, "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS", 900)
    )
    return seconds * 1000


def skeleton_combo_actor_time_limit_ms(settings: object | None = None) -> int:
    """将组合 Actor 秒级配置转为 Dramatiq time_limit（毫秒）。"""
    cfg = settings if settings is not None else get_settings()
    seconds = int(
        getattr(cfg, "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS", 1800)
    )
    return seconds * 1000


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _planned_fire_time(value: str | None) -> datetime:
    """解析调度计划时刻；旧消息或无值时兼容为当前时刻。"""
    if not value:
        return now_store()
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        logger.warning("invalid skeleton batch planned_fire_time; using now")
        return now_store()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return to_store(parsed)


def _dispatch_bound_tasks(task_ids: Sequence[int]) -> None:
    dispatch_task_ids(
        _open_session,
        task_ids,
        send_classification=classify_skeleton_source.send,
        send_combo=analyze_skeleton_combo.send,
        send_run_analysis=analyze_skeleton_run.send,
    )


def _dispatch_prepare(run_id: int) -> None:
    prepare_skeleton_run.send(run_id)


def _log_status(
    queue: str, biz_id: int, status: str, exc_type: str = "-"
) -> None:
    log = logger.error if status == "failed" else logger.info
    log(
        "[geo-generate] queue=%s biz_id=%s stage=- status=%s exc_type=%s",
        queue,
        biz_id,
        status,
        exc_type,
    )


def _consume_outcome(queue: str, biz_id: int, invoke: Callable[[], str]) -> None:
    try:
        outcome = invoke()
        if outcome in {"failed", "skipped"}:
            _log_status(queue, biz_id, outcome)
            return
        _log_status(queue, biz_id, "succeeded")
    except Exception as exc:
        _log_status(queue, biz_id, "failed", type(exc).__name__)
        raise
    except BaseException as exc:
        # TimeLimitExceeded 非 Exception；日志对齐 failed，落库由执行函数负责。
        if type(exc).__name__ != "TimeLimitExceeded":
            raise
        _log_status(queue, biz_id, "failed", type(exc).__name__)
        raise


@dramatiq.actor(
    queue_name="skeleton_analysis",
    max_retries=0,
    time_limit=_PREPARE_ACTOR_TIME_LIMIT_MS,
)
def prepare_skeleton_run(run_id: int) -> None:
    """短 Planner：只跑 Stage A 初始化，不构建分类 LLM 或 Agent。"""
    parsed = _positive_int(run_id)
    if parsed is None:
        return

    def _invoke() -> str:
        result = _prepare_skeleton_run_service(
            _open_session,
            parsed,
            dispatch=_dispatch_bound_tasks,
            trigger_type="scheduled",
        )
        return result.status

    _consume_outcome("skeleton_analysis", parsed, _invoke)


@dramatiq.actor(
    queue_name="skeleton_task",
    max_retries=0,
    time_limit=skeleton_classify_actor_time_limit_ms(),
)
def classify_skeleton_source(task_id: int) -> None:
    """消费单信源分类 task；成功后由执行函数回调分发 combo。"""
    parsed = _positive_int(task_id)
    if parsed is None:
        return

    def _invoke() -> str:
        return execute_classification_task(
            _open_session,
            parsed,
            dispatch_combos=_dispatch_bound_tasks,
        )

    _consume_outcome("skeleton_task", parsed, _invoke)


@dramatiq.actor(
    queue_name="skeleton_task",
    max_retries=0,
    time_limit=skeleton_combo_actor_time_limit_ms(),
)
def analyze_skeleton_combo(task_id: int) -> None:
    """消费单组合 task；不重试，由执行函数负责状态收尾。"""
    parsed = _positive_int(task_id)
    if parsed is None:
        return

    def _invoke() -> str:
        return execute_combo_task(_open_session, parsed)

    _consume_outcome("skeleton_task", parsed, _invoke)


@dramatiq.actor(
    queue_name="skeleton_task",
    max_retries=0,
    time_limit=skeleton_combo_actor_time_limit_ms(),
)
def analyze_skeleton_run(task_id: int) -> None:
    """消费 run 级整体分析 task：冻结输入 → 一次 LLM → 保存理由 → 推送收尾。

    复用组合 Actor 时限与 lease 配置；不重试，状态收尾由执行函数负责。
    """
    parsed = _positive_int(task_id)
    if parsed is None:
        return

    def _invoke() -> str:
        return execute_run_analysis_task(_open_session, parsed)

    _consume_outcome("skeleton_task", parsed, _invoke)


@dramatiq.actor(queue_name="skeleton_analysis", max_retries=0)
def run_skeleton_analysis_batch(
    planned_fire_time: str | None = None,
    execution_log_id: int | None = None,
) -> dict:
    """扫 active 项目：按间隔天数幂等建 pending run 并投递短 Planner。"""
    db = _open_session()
    try:
        counts = enqueue_skeleton_batch(
            db,
            dispatch=_dispatch_prepare,
            now=_planned_fire_time(planned_fire_time),
            schedule_execution_log_id=execution_log_id,
        )
        payload = asdict(counts)
        logger.info("[骨架分析] 批次调度完成 counts=%s", payload)
        _record_batch_outcome(
            execution_log_id, status="dispatched", payload=payload
        )
        return payload
    except Exception as exc:
        _record_batch_outcome(
            execution_log_id,
            status="failed",
            payload={},
            error_code=type(exc).__name__,
        )
        raise
    finally:
        db.close()


@dramatiq.actor(queue_name="skeleton_analysis", max_retries=0)
def reconcile_skeleton_tasks(execution_log_id: int | None = None) -> dict:
    """周期修复：补投、回收 lease、stale Planner、计数与遗漏 finalize。"""
    cfg = get_settings()
    task_limit = int(
        getattr(cfg, "GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE", 200) or 200
    )
    run_limit = int(
        getattr(cfg, "GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE", 50) or 50
    )
    try:
        result = _reconcile_skeleton_tasks_service(
            _open_session,
            now=now_store(),
            dispatch_tasks=_dispatch_bound_tasks,
            dispatch_planner=_dispatch_prepare,
            task_limit=task_limit,
            run_limit=run_limit,
        )
        payload = asdict(result)
        logger.info("[骨架分析] reconciliation 完成 counts=%s", payload)
        _record_batch_outcome(
            execution_log_id,
            status="completed",
            payload=payload,
            expected_count=1,
        )
        return payload
    except Exception as exc:
        _record_batch_outcome(
            execution_log_id,
            status="failed",
            payload={},
            error_code=type(exc).__name__,
            expected_count=1,
        )
        raise

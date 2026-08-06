"""分析运行 Dramatiq Actor。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import dramatiq

from app.core.database import SessionLocal
from app.core.exceptions import BusinessException
from app.core.timezone import now_store, to_store
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.services.analysis import (
    begin_run_analysis,
    record_run_analysis_error,
    resolve_agent_llm_client,
    run_analysis,
)
from app.geo_monitoring.services.fact_integrity import publish_run_after_integrity_check
from app.geo_monitoring.services.runs import RUN_TERMINAL_STATUSES
from app.worker import broker as _broker  # noqa: F401

logger = logging.getLogger(__name__)

_ATTEMPT_IN_PROGRESS = frozenset({"running", "submitted"})

_session_factory: Callable[[], Session] | None = None


# 注入可替换的数据库会话工厂，便于测试。
def configure_session_factory(factory: Callable[[], Session]) -> None:
    global _session_factory
    _session_factory = factory


# 重置会话工厂为默认的 SessionLocal。
def reset_session_factory() -> None:
    global _session_factory
    _session_factory = None


# 打开数据库会话，优先使用已注入的工厂。
def _open_session() -> Session:
    if _session_factory is not None:
        return _session_factory()
    return SessionLocal()


# 采集全部结束后幂等地将运行分析任务入队。
def maybe_enqueue_run_analysis(
    run_id: int, *, db: Session | None = None, force: bool = False
) -> bool:
    """采集进入终态后自动入队一次分析（幂等；stale 可自动重试）。

    - 终态且仍有 running/submitted CollectionAttempt：不入队（采集未真正结束）。
    - 终态且有效答案为 0：直接标记 analysis_status=skipped，不入队。
    - analysis_status=skipped：首次入队。
    - analysis_status=running 且超过 stale 阈值：重置为 pending 重新入队（受最大
      自动重试次数限制；超限则收尾为 failed，避免永久卡死）。
    - analysis_status=running 且未 stale：不重复入队。
    - analysis_status=pending/failed/completed/partial_success：默认不重复入队；
      force=True（如晚到结果回填后重算、或手工强制重跑）时重新入队。
    """
    from app.core.config import get_settings

    owns_session = db is None
    if owns_session:
        db = _open_session()
    try:
        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None or run.status not in RUN_TERMINAL_STATUSES:
            return False

        # 仍有已开始未结束的采集尝试时不触发分析（pending 视为未开始，不阻塞）
        in_progress = (
            db.scalar(
                select(func.count())
                .select_from(CollectionAttempt)
                .join(Observation, Observation.id == CollectionAttempt.observation_id)
                .where(
                    Observation.run_id == run_id,
                    CollectionAttempt.provider_status.in_(_ATTEMPT_IN_PROGRESS),
                )
            )
            or 0
        )
        if in_progress > 0:
            return False

        # 无有效答案：直接 skipped，不浪费一次 LLM 分析
        if int(run.valid_answer_count or 0) == 0:
            if run.analysis_status != "skipped":
                run.analysis_status = "skipped"
                result_json = dict(run.result_json or {})
                result_json["skip_reason"] = "no_valid_answers"
                run.result_json = result_json
                db.commit()
            return False

        settings = get_settings()
        analysis_status = run.analysis_status

        if analysis_status == "running":
            if _is_analysis_stale(run, settings.ANALYSIS_STALE_SECONDS):
                retries = _analysis_auto_retries(run)
                if retries >= settings.ANALYSIS_MAX_AUTO_RETRIES:
                    record_run_analysis_error(
                        db,
                        run,
                        "analysis timed out (stale running), "
                        "max auto retries exceeded",
                        status="failed",
                    )
                    return False
                _bump_auto_retry(run)
            elif not force:
                return False  # 正常 running，不重复入队
            # force 命中 running（罕见）：落入下面的统一入队
        elif analysis_status == "skipped":
            pass  # 首次入队
        else:
            # pending（已排队）/ failed / completed / partial_success：默认不重复入队
            if not force:
                return False

        run.analysis_status = "pending"
        db.commit()

        analyze_run.send(run_id)
        return True
    finally:
        if owns_session:
            db.close()


# 读取 result_json.analysis_runtime.started_at；缺失视为 stale（异常可恢复状态）
def _analysis_started_at(run: MonitorRun) -> datetime | None:
    runtime = (run.result_json or {}).get("analysis_runtime") or {}
    started_raw = runtime.get("started_at")
    if not started_raw:
        return None
    try:
        # to_store 把可能的 aware 时间归一化为 store naive，与 now_store() 同体系，
        # 避免 naive - aware 触发 TypeError
        return to_store(datetime.fromisoformat(str(started_raw)))
    except (TypeError, ValueError):
        return None


def _analysis_auto_retries(run: MonitorRun) -> int:
    runtime = (run.result_json or {}).get("analysis_runtime") or {}
    return int(runtime.get("auto_retry_count") or 0)


def _is_analysis_stale(run: MonitorRun, stale_seconds: int) -> bool:
    # 注意：stale 判断仅在 maybe_enqueue_run_analysis 被调用时执行，触发方为
    # Observation 终态事件、手工重跑或调度分支的周期扫描。
    # 采集已全部终态且无后续事件时不会自动触发，需调度分支（feat/geo-scheduler-runflow）
    # 周期扫描 analysis_status=running 的终态 run 作为最终兜底。
    started = _analysis_started_at(run)
    if started is None:
        return True
    return now_store() - started >= timedelta(seconds=stale_seconds)


# 自动重试计数 +1 并写回 result_json.analysis_runtime
def _bump_auto_retry(run: MonitorRun) -> None:
    result_json = dict(run.result_json or {})
    runtime = dict(result_json.get("analysis_runtime") or {})
    runtime["auto_retry_count"] = int(runtime.get("auto_retry_count") or 0) + 1
    runtime["last_auto_retry_at"] = now_store().isoformat()
    result_json["analysis_runtime"] = runtime
    run.result_json = result_json


def _maybe_enqueue_analytics_cache_warm(
    *,
    project_id: int,
    trigger_run_id: int,
    analysis_status: str,
) -> None:
    """分析成功后投递 7/30 天预热；投递失败只记 warning，不影响 Run。"""
    if analysis_status not in {"completed", "partial_success"}:
        return
    try:
        from app.core.config import get_settings

        if not get_settings().ANALYTICS_CACHE_ENABLED:
            return
        # 懒导入避免 analysis ↔ analytics_cache Actor 循环依赖
        from app.worker.actors.analytics_cache import warm_project_analytics

        warm_project_analytics.send(project_id, trigger_run_id)
    except Exception:  # noqa: BLE001
        logger.warning(
            "analytics cache warm enqueue failed project_id=%s trigger_run_id=%s",
            project_id,
            trigger_run_id,
            exc_info=True,
        )


def _mark_fact_integrity_failed_after_publish_error(db: Session, run_id: int) -> None:
    """publish 失败时只标 integrity failed，不改写采集/分析阶段状态。"""
    try:
        db.rollback()
        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            return
        run.fact_integrity_status = "failed"
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning(
            "fact integrity failed-mark after publish error also failed run_id=%s",
            run_id,
            exc_info=True,
        )


# 消费分析队列消息，执行 LangGraph 语义分析并更新状态。
@dramatiq.actor(queue_name="analysis", max_retries=0, time_limit=3600000)
def analyze_run(run_id: int) -> None:
    """消费 run_id 消息，执行 LangGraph 分析。"""
    db = _open_session()
    analysis_status = ""
    is_fact_schema_run = False
    project_id: int | None = None
    try:
        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            return

        is_fact_schema_run = run.fact_schema_version is not None
        project_id = run.project_id

        try:
            begin_run_analysis(db, run_id)
        except BusinessException as exc:
            if exc.code == 40911:
                logger.info("analysis already running run_id=%s", run_id)
                return
            raise

        llm_client = resolve_agent_llm_client()
        result = run_analysis(db, run_id, llm_client=llm_client)
        analysis_status = str(result.get("analysis_status") or "")
        logger.info(
            "analysis finished run_id=%s status=%s skip_reason=%s",
            run_id,
            analysis_status,
            result.get("skip_reason"),
        )
    except Exception as exc:
        db.rollback()
        run = db.get(MonitorRun, run_id)
        if run is not None:
            record_run_analysis_error(db, run, str(exc), status="failed")
        logger.exception("analysis failed run_id=%s", run_id)
        raise
    else:
        # 完整性门禁与分析阶段隔离：publish 失败不得改写 analysis_status
        if (
            is_fact_schema_run
            and analysis_status in {"completed", "partial_success"}
        ):
            try:
                publish_run_after_integrity_check(db, run_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "fact integrity publish failed run_id=%s",
                    run_id,
                    exc_info=True,
                )
                _mark_fact_integrity_failed_after_publish_error(db, run_id)
        if project_id is not None:
            _maybe_enqueue_analytics_cache_warm(
                project_id=project_id,
                trigger_run_id=run_id,
                analysis_status=analysis_status,
            )
    finally:
        db.close()

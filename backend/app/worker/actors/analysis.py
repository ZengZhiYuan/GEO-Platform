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
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.services.analysis import (
    FINALIZE_DISPATCH_FAILURE_KEY,
    FINALIZE_DISPATCH_TOKEN_KEY,
    begin_run_analysis,
    record_run_analysis_error,
    resolve_agent_llm_client,
    run_analysis,
)
from app.geo_monitoring.services.fact_integrity import publish_run_after_integrity_check
from app.geo_monitoring.services.run_citation_tracking import (
    mark_tracking_skipped,
    sanitize_tracking_error,
)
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


def _is_finalize_dispatch_recovery(run: MonitorRun) -> bool:
    runtime = dict((run.result_json or {}).get("analysis_runtime") or {})
    return (
        not run.is_deleted
        and run.status != "cancelled"
        and run.workflow_finalized_at is not None
        and run.analysis_status == "skipped"
        and run.citation_tracking_status == "pending"
        and bool(runtime.get("analysis_dispatch_error"))
        and FINALIZE_DISPATCH_TOKEN_KEY not in runtime
        and FINALIZE_DISPATCH_FAILURE_KEY not in runtime
    )


# 项目流程收尾后幂等地将运行分析任务入队。
def maybe_enqueue_run_analysis(
    run_id: int,
    *,
    db: Session | None = None,
    force: bool = False,
    dispatch: Callable[[int], object] | None = None,
    finalize_dispatch_token: str | None = None,
) -> bool:
    """项目流程收尾且采集终态后入队一次分析（幂等；stale 可自动重试）。

    - 终态且仍有 running/submitted CollectionAttempt：不入队（采集未真正结束）。
    - 终态且有效答案为 0：直接标记 analysis_status=skipped，不入队。
    - analysis_status=skipped：首次入队。
    - analysis_status=running 且超过 stale 阈值：重置为 pending 重新入队（受最大
      自动重试次数限制；超限则收尾为 failed，避免永久卡死）。
    - analysis_status=running 且未 stale：即使 force=True 也不重复入队。
    - analysis_status=pending：已完成认领，force=True 也不重复入队。
    - analysis_status=failed/completed/partial_success：默认不重复入队；force=True
      （如手工强制重跑）时重新入队。
    """
    from app.core.config import get_settings

    owns_session = db is None
    if owns_session:
        db = _open_session()
    try:
        visible_run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if visible_run is None:
            return False

        if force:
            project = db.execute(
                select(MonitorProject)
                .where(
                    MonitorProject.id == visible_run.project_id,
                    MonitorProject.is_deleted.is_(False),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if project is None:
                return False
        run = db.execute(
            select(MonitorRun)
            .where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if (
            run is None
            or run.status == "cancelled"
            or run.workflow_mode != "full"
            or run.status not in RUN_TERMINAL_STATUSES
            or run.collection_status not in RUN_TERMINAL_STATUSES
            or run.workflow_finalized_at is None
        ):
            return False

        finalize_dispatch_recovery = force and _is_finalize_dispatch_recovery(run)
        if force:
            from app.geo_monitoring.services.runs import find_blocking_project_run

            blocking = find_blocking_project_run(
                db,
                run.project_id,
                exclude_run_id=run.id,
            )
            if blocking is not None:
                raise BusinessException(
                    message="同一项目存在未结束的运行",
                    code=40910,
                    status_code=409,
                )
            if (
                run.citation_tracking_status in {"pending", "running"}
                and not finalize_dispatch_recovery
            ):
                raise BusinessException(
                    message="作品引用追踪正在等待或执行，不能重跑分析",
                    code=40910,
                    status_code=409,
                )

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
            mark_tracking_skipped(db, run, "no_valid_answers")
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
                        commit=False,
                    )
                    mark_tracking_skipped(db, run, "analysis_failed")
                    db.commit()
                    return False
                _bump_auto_retry(run)
            else:
                return False  # 正常 running，不允许 force 造成并发执行
        elif analysis_status == "skipped":
            pass  # 首次入队
        elif analysis_status == "pending":
            return False  # 已被 finalize/手工触发认领，不重复投递
        else:
            # failed / completed / partial_success：仅显式 force 才重跑
            if not force:
                return False

        if force:
            previous_analysis_status = run.analysis_status
            previous_tracking_status = run.citation_tracking_status
            run.citation_tracking_status = "pending"
            run.citation_tracking_started_at = None
            run.citation_tracking_finished_at = None
            result_json = dict(run.result_json or {})
            tracking = dict(result_json.get("citation_tracking") or {})
            for key in (
                "last_error",
                "skip_reason",
                "invalidated_at",
                "dispatch_token",
                "dispatch_state",
                "dispatch_owned_at",
                "dispatch_queued_at",
                "dispatch_claimed_at",
            ):
                tracking[key] = None
            result_json["citation_tracking"] = tracking
            recovered_dispatch_error = None
            if finalize_dispatch_recovery:
                runtime = dict(result_json.get("analysis_runtime") or {})
                recovered_dispatch_error = runtime.pop(
                    "analysis_dispatch_error", None
                )
                runtime.pop(FINALIZE_DISPATCH_TOKEN_KEY, None)
                runtime.pop(FINALIZE_DISPATCH_FAILURE_KEY, None)
                result_json["analysis_runtime"] = runtime
            history = [
                dict(item)
                for item in (result_json.get("analysis_reactivation_history") or [])
                if isinstance(item, dict)
            ]
            history_entry = {
                "reactivated_at": now_store().isoformat(),
                "previous_analysis_status": previous_analysis_status,
                "previous_tracking_status": previous_tracking_status,
            }
            if finalize_dispatch_recovery:
                history_entry.update(
                    {
                        "reactivation_reason": "workflow_finalize_dispatch_failure",
                        "recovered_dispatch_error": recovered_dispatch_error,
                    }
                )
            history.append(history_entry)
            result_json["analysis_reactivation_history"] = history
            run.result_json = result_json

        run.analysis_status = "pending"
        if finalize_dispatch_token is not None:
            result_json = dict(run.result_json or {})
            runtime = dict(result_json.get("analysis_runtime") or {})
            runtime[FINALIZE_DISPATCH_TOKEN_KEY] = finalize_dispatch_token
            result_json["analysis_runtime"] = runtime
            run.result_json = result_json
        db.commit()

        try:
            (dispatch or analyze_run.send)(run_id)
        except Exception as exc:
            db.rollback()
            failed_run = db.execute(
                select(MonitorRun)
                .where(
                    MonitorRun.id == run_id,
                    MonitorRun.is_deleted.is_(False),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if failed_run is not None and failed_run.analysis_status == "pending":
                if finalize_dispatch_token is not None:
                    result_json = dict(failed_run.result_json or {})
                    runtime = dict(result_json.get("analysis_runtime") or {})
                    if (
                        runtime.get(FINALIZE_DISPATCH_TOKEN_KEY)
                        == finalize_dispatch_token
                    ):
                        runtime[FINALIZE_DISPATCH_FAILURE_KEY] = {
                            "token": finalize_dispatch_token,
                            "message": sanitize_tracking_error(exc),
                        }
                        result_json["analysis_runtime"] = runtime
                        failed_run.result_json = result_json
                        failed_run.analysis_status = "failed"
                        db.commit()
                else:
                    record_run_analysis_error(
                        db,
                        failed_run,
                        f"analysis dispatch failed: {exc}",
                        commit=False,
                    )
                    mark_tracking_skipped(db, failed_run, "analysis_failed")
                    db.commit()
            raise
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
    # finalize、手工重跑或调度分支的周期扫描。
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


def _locked_analysis_followup_run(
    db: Session,
    run_id: int,
    *,
    expected_analysis_status: str,
    expected_fact_integrity_status: str | None = None,
) -> MonitorRun | None:
    """Lock and revalidate a Run before a post-analysis terminal write.

    Project deletion owns Project -> Run locks.  This follow-up owns only the
    Run lock and never reaches back to Project, so deletion either wins first
    (and this returns ``None``) or waits and applies the final cancel audit.
    """
    db.rollback()
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        run is None
        or run.status == "cancelled"
        or run.workflow_finalized_at is None
        or run.analysis_status != expected_analysis_status
        or (
            expected_fact_integrity_status is not None
            and run.fact_integrity_status != expected_fact_integrity_status
        )
    ):
        db.rollback()
        return None
    return run


def _mark_fact_integrity_failed_after_publish_error(
    db: Session,
    run_id: int,
    *,
    expected_analysis_status: str,
) -> None:
    """publish 失败时只标 integrity failed，不改写采集/分析阶段状态。"""
    try:
        run = _locked_analysis_followup_run(
            db,
            run_id,
            expected_analysis_status=expected_analysis_status,
        )
        if run is None:
            return
        run.fact_integrity_status = "failed"
        if run.citation_tracking_status in {"pending", "running"}:
            mark_tracking_skipped(db, run, "fact_integrity_failed")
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
    try:
        claimed_run = begin_run_analysis(db, run_id)
        if claimed_run is None:
            logger.info("analysis message ignored by claim gate run_id=%s", run_id)
            return

        is_fact_schema_run = claimed_run.fact_schema_version is not None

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
        run = db.execute(
            select(MonitorRun)
            .where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if run is not None and run.analysis_status == "running":
            record_run_analysis_error(
                db,
                run,
                str(exc),
                status="failed",
                commit=False,
            )
            mark_tracking_skipped(db, run, "analysis_failed")
            db.commit()
        else:
            db.rollback()
        logger.exception("analysis failed run_id=%s", run_id)
        raise
    else:
        # 完整性门禁与分析阶段隔离：publish 失败不得改写 analysis_status
        if (
            is_fact_schema_run
            and analysis_status in {"completed", "partial_success"}
        ):
            try:
                published_run = publish_run_after_integrity_check(db, run_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "fact integrity publish failed run_id=%s",
                    run_id,
                    exc_info=True,
                )
                _mark_fact_integrity_failed_after_publish_error(
                    db,
                    run_id,
                    expected_analysis_status=analysis_status,
                )
            else:
                if published_run.fact_integrity_status == "failed":
                    failed_integrity_run = _locked_analysis_followup_run(
                        db,
                        run_id,
                        expected_analysis_status=analysis_status,
                        expected_fact_integrity_status="failed",
                    )
                    if (
                        failed_integrity_run is not None
                        and failed_integrity_run.citation_tracking_status
                        in {"pending", "running"}
                    ):
                        mark_tracking_skipped(
                            db,
                            failed_integrity_run,
                            "fact_integrity_failed",
                        )
                        db.commit()
        elif analysis_status == "failed":
            failed_analysis_run = _locked_analysis_followup_run(
                db,
                run_id,
                expected_analysis_status="failed",
            )
            if (
                failed_analysis_run is not None
                and failed_analysis_run.citation_tracking_status
                in {"pending", "running"}
            ):
                mark_tracking_skipped(db, failed_analysis_run, "analysis_failed")
                db.commit()
    finally:
        db.close()

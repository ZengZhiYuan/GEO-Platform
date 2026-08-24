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
from app.geo_monitoring.services.analysis_guard import (
    AnalysisExecutionFenced,
    require_execution_token,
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
    - analysis_status=running 且未 stale：不重复入队（force 亦不覆盖——正在运行的
      分析已基于最新数据，二次入队只会产生重复消息，消费时可能整轮重跑并重复
      消耗 LLM）。
    - analysis_status=pending/failed/completed/partial_success：默认不重复入队；
      force=True（如晚到结果回填后重算、或手工强制重跑）时重新入队。
    """
    from app.core.config import get_settings

    owns_session = db is None
    if owns_session:
        db = _open_session()
    try:
        run = db.execute(
            select(MonitorRun)
            .where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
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
            else:
                # 非 stale 的 running 一律不重复入队（force 亦不覆盖）：正在运行的
                # 分析必然启动于补录 completed 提交之后（补录活动期手工 40914 /
                # actor 40911 门禁拦截），已包含补录数据；force 二次入队只会产生
                # 重复消息，消费时可能整轮重跑并重复消耗 LLM（P1 并发窗口）
                return False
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


def _mark_fact_integrity_failed_after_publish_error(
    db: Session,
    run_id: int,
    *,
    execution_token: str | None = None,
) -> None:
    """publish 失败时只标 integrity failed，不改写采集/分析阶段状态。

    传入 ``execution_token``（Actor 失败兜底路径）时先校验仍持有当前 token：
    publish 失败后到兜底写入之间仍可能发生 stale 接管/force 重算，被接管的旧
    worker 不得把新执行的完整性状态改写为 failed（校验与写入同事务，FOR UPDATE
    与认领互斥）。调度/无执行上下文路径不传 token，保持原有行为。
    """
    try:
        db.rollback()
        if execution_token is not None:
            require_execution_token(db, run_id, execution_token)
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
    except AnalysisExecutionFenced:
        db.rollback()
        logger.info(
            "fact integrity failed-mark superseded run_id=%s", run_id
        )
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
    execution_token: str | None = None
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

        try:
            run = begin_run_analysis(db, run_id)
        except BusinessException as exc:
            if exc.code == 40911:
                logger.info("analysis already running run_id=%s", run_id)
                return
            raise

        # 认领时生成的 execution token：写阶段 fencing 依据。stale 接管后新执行
        # 会替换 token，本执行所有写（引用/缓存/分析状态/执行记录）被 fenced。
        from app.geo_monitoring.services.analysis import read_analysis_runtime

        execution_token = read_analysis_runtime(run).get("execution_token")

        llm_client = resolve_agent_llm_client()
        result = run_analysis(
            db,
            run_id,
            llm_client=llm_client,
            execution_token=execution_token,
        )
        analysis_status = str(result.get("analysis_status") or "")
        logger.info(
            "analysis finished run_id=%s status=%s skip_reason=%s",
            run_id,
            analysis_status,
            result.get("skip_reason"),
        )
    except AnalysisExecutionFenced:
        # 本执行已被 stale 接管的新执行取代：安全退出，不得覆盖新执行的数据/状态
        logger.info("analysis superseded by newer execution run_id=%s", run_id)
        return
    except Exception as exc:
        db.rollback()
        run = db.get(MonitorRun, run_id)
        if run is not None:
            try:
                record_run_analysis_error(
                    db,
                    run,
                    str(exc),
                    status="failed",
                    execution_token=execution_token,
                )
            except AnalysisExecutionFenced:
                # 失败收尾时已被接管：同样不得改写新执行的 running 状态
                logger.info(
                    "analysis error recording superseded run_id=%s", run_id
                )
                return
        logger.exception("analysis failed run_id=%s", run_id)
        raise
    else:
        # 完整性门禁与分析阶段隔离：publish 失败不得改写 analysis_status
        if (
            is_fact_schema_run
            and analysis_status in {"completed", "partial_success"}
        ):
            # 分析完成到完整性发布之间仍可能发生 stale 接管/force 重算：发布前
            # 校验 execution token（FOR UPDATE 与认领互斥），被接管则跳过发布，
            # 由新执行负责完整性门禁，旧 worker 不得改写 integrity 状态。
            try:
                require_execution_token(db, run_id, execution_token)
            except AnalysisExecutionFenced:
                logger.info(
                    "integrity publish superseded run_id=%s", run_id
                )
                return
            try:
                publish_run_after_integrity_check(db, run_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "fact integrity publish failed run_id=%s",
                    run_id,
                    exc_info=True,
                )
                _mark_fact_integrity_failed_after_publish_error(
                    db, run_id, execution_token=execution_token
                )
    finally:
        db.close()

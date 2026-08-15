"""信源文章骨架分析 Dramatiq Actor（批次扫描 + 单 run）。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict

from sqlalchemy.orm import Session

import dramatiq

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.geo_generate.services.async_boundary import run_async_from_sync
from app.geo_generate.services.skeleton_pipeline import (
    enqueue_skeleton_batch,
    run_skeleton_pipeline,
)
from app.worker import broker as _broker  # noqa: F401

logger = logging.getLogger(__name__)

_session_factory: Callable[[], Session] | None = None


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


def skeleton_actor_time_limit_ms(settings: object | None = None) -> int:
    """将秒级配置转为 Dramatiq time_limit（毫秒）。"""
    cfg = settings if settings is not None else get_settings()
    seconds = int(getattr(cfg, "GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS"))
    return seconds * 1000


def _dispatch_analyze(run_id: int) -> None:
    analyze_skeleton_run.send(run_id)


@dramatiq.actor(queue_name="skeleton_analysis", max_retries=0)
def run_skeleton_analysis_batch() -> dict:
    """扫 active 项目：按间隔天数幂等建 pending run 并投递 analyze actor。"""
    db = _open_session()
    try:
        counts = enqueue_skeleton_batch(db, dispatch=_dispatch_analyze)
        payload = asdict(counts)
        logger.info("[骨架分析] 批次调度完成 counts=%s", payload)
        return payload
    finally:
        db.close()


@dramatiq.actor(
    queue_name="skeleton_analysis",
    max_retries=0,
    time_limit=skeleton_actor_time_limit_ms(),
)
def analyze_skeleton_run(run_id: int) -> None:
    """消费单次骨架分析 run；不重试，由 pipeline 负责状态收尾。

    保持同步 def：每消费一条消息恰好经一次 ``run_async_from_sync`` 边界
    进入 async pipeline，避免在消息处理线程内残留事件循环。
    """
    try:
        outcome = run_async_from_sync(
            lambda: run_skeleton_pipeline(
                session_factory=_open_session, run_id=int(run_id)
            )
        )
        if outcome == "failed":
            # 业务失败已由流水线落库；勿误报 succeeded（对齐 FEATURE 2026-08-11）
            logger.error(
                "[geo-generate] queue=skeleton_analysis biz_id=%s stage=- "
                "status=failed exc_type=-",
                run_id,
            )
            return
        logger.info(
            "[geo-generate] queue=skeleton_analysis biz_id=%s stage=- "
            "status=succeeded exc_type=-",
            run_id,
        )
    except Exception as exc:
        logger.error(
            "[geo-generate] queue=skeleton_analysis biz_id=%s stage=- "
            "status=failed exc_type=%s",
            run_id,
            type(exc).__name__,
        )
        raise
    except BaseException as exc:
        # TimeLimitExceeded 非 Exception；日志对齐 failed，落库由 pipeline 负责。
        if type(exc).__name__ != "TimeLimitExceeded":
            raise
        logger.error(
            "[geo-generate] queue=skeleton_analysis biz_id=%s stage=- "
            "status=failed exc_type=%s",
            run_id,
            type(exc).__name__,
        )
        raise

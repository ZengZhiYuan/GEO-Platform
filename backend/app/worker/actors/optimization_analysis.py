"""优化分析 Dramatiq Actor（周批次 + 单项目分析）。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict

from sqlalchemy.orm import Session

import dramatiq

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.timezone import now_store
from app.geo_generate.services.optimization_analysis import (
    enqueue_weekly_batch,
    run_analysis_pipeline,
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


def optimization_analysis_actor_time_limit_ms(settings: object | None = None) -> int:
    """将秒级配置转为 Dramatiq time_limit（毫秒）。"""
    cfg = settings if settings is not None else get_settings()
    seconds = int(
        getattr(cfg, "GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS")
    )
    return seconds * 1000


def _dispatch_analyze(analysis_id: int) -> None:
    analyze_optimization_analysis.send(analysis_id)


@dramatiq.actor(queue_name="optimization_analysis", max_retries=0)
def run_optimization_analysis_batch() -> dict:
    """扫 active 项目建 pending 批次并投递 analyze actor。"""
    db = _open_session()
    try:
        counts = enqueue_weekly_batch(
            db, period_end=now_store(), dispatch=_dispatch_analyze
        )
        payload = asdict(counts)
        logger.info("[优化分析] 周批次调度完成 counts=%s", payload)
        return payload
    finally:
        db.close()


@dramatiq.actor(
    queue_name="optimization_analysis",
    max_retries=0,
    time_limit=optimization_analysis_actor_time_limit_ms(),
)
def analyze_optimization_analysis(analysis_id: int) -> None:
    """消费单项目分析：流水线内延迟构建默认理由生成器（生产路径）。"""
    try:
        outcome = run_analysis_pipeline(
            session_factory=_open_session, analysis_id=analysis_id
        )
        if outcome == "failed":
            # 业务失败已由流水线落库；勿误报 succeeded（对齐 FEATURE 2026-08-11）
            logger.error(
                "[geo-generate] queue=optimization_analysis biz_id=%s stage=- "
                "status=failed exc_type=-",
                analysis_id,
            )
            return
        logger.info(
            "[geo-generate] queue=optimization_analysis biz_id=%s stage=- "
            "status=succeeded exc_type=-",
            analysis_id,
        )
    except Exception as exc:
        logger.error(
            "[geo-generate] queue=optimization_analysis biz_id=%s stage=- "
            "status=failed exc_type=%s",
            analysis_id,
            type(exc).__name__,
        )
        raise

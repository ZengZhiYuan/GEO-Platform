"""优化分析 Dramatiq Actor（周批次 + 单项目分析）。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict

from sqlalchemy.orm import Session

import dramatiq

from app.core.database import SessionLocal
from app.core.timezone import now_store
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


def _dispatch_analyze(analysis_id: int) -> None:
    analyze_optimization_analysis.send(analysis_id)


@dramatiq.actor(queue_name="optimization_analysis", max_retries=0)
def run_optimization_analysis_batch() -> dict:
    """扫 active 项目建 pending 批次并投递 analyze actor。"""
    from app.geo_generate.services.optimization_analysis import enqueue_weekly_batch

    db = _open_session()
    try:
        counts = enqueue_weekly_batch(
            db, period_end=now_store(), dispatch=_dispatch_analyze
        )
        payload = asdict(counts)
        logger.info("optimization analysis weekly batch counts=%s", payload)
        return payload
    finally:
        db.close()


@dramatiq.actor(queue_name="optimization_analysis", max_retries=0)
def analyze_optimization_analysis(analysis_id: int) -> None:
    """消费单项目分析：默认 Unconfigured 理由生成器（生产路径）。"""
    from app.geo_generate.services.optimization_analysis import run_analysis_pipeline

    try:
        run_analysis_pipeline(session_factory=_open_session, analysis_id=analysis_id)
        logger.info("optimization analysis done analysis_id=%s", analysis_id)
    except Exception:
        logger.exception(
            "optimization analysis failed analysis_id=%s", analysis_id
        )
        raise

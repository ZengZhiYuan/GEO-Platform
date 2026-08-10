"""信源文章骨架分析 Dramatiq Actor。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

import dramatiq

from app.core.database import SessionLocal
from app.geo_generate.services.skeleton_pipeline import run_skeleton_pipeline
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


@dramatiq.actor(queue_name="skeleton_analysis", max_retries=0)
def analyze_skeleton_run(run_id: int) -> None:
    """消费单次骨架分析 run；不重试，由 pipeline 负责状态收尾。"""
    try:
        run_skeleton_pipeline(session_factory=_open_session, run_id=int(run_id))
        logger.info("skeleton analysis done run_id=%s", run_id)
    except Exception:
        logger.error("skeleton analysis failed run_id=%s", run_id)
        raise

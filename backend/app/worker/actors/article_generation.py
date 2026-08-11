"""文章生成 Dramatiq Actor（单篇独立状态流转）。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

import dramatiq

from app.core.database import SessionLocal
from app.geo_generate.services.article_generation import run_article_generation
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


@dramatiq.actor(queue_name="article_generation", max_retries=0)
def generate_article(article_id: int) -> None:
    """消费单篇文章生成；不重试，由流水线负责状态收尾。"""
    try:
        run_article_generation(
            session_factory=_open_session,
            article_id=int(article_id),
        )
        logger.info("文章生成 Actor 完成 article_id=%s", article_id)
    except Exception:
        logger.error("文章生成 Actor 失败 article_id=%s", article_id)
        raise

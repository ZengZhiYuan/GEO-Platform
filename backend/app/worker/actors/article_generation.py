"""文章生成 Dramatiq Actor（单篇独立状态流转）。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

import dramatiq

from app.core.database import SessionLocal
from app.geo_generate.services.article_generation import run_article_generation
from app.geo_generate.services.async_boundary import run_async_from_sync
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
    """消费单篇文章生成；不重试，由流水线负责状态收尾。

    保持同步 def：每消费一条消息恰好经一次 ``run_async_from_sync`` 边界
    进入 async 流水线，避免在消息处理线程内残留事件循环。
    """
    try:
        outcome = run_async_from_sync(
            lambda: run_article_generation(
                session_factory=_open_session,
                article_id=int(article_id),
            )
        )
        if outcome == "failed":
            # 业务失败已由流水线落库；勿误报 succeeded（对齐 FEATURE 2026-08-11）
            logger.error(
                "[geo-generate] queue=article_generation biz_id=%s stage=- status=failed exc_type=-",
                article_id,
            )
            return
        logger.info(
            "[geo-generate] queue=article_generation biz_id=%s stage=- status=succeeded exc_type=-",
            article_id,
        )
    except Exception as exc:
        logger.error(
            "[geo-generate] queue=article_generation biz_id=%s stage=- status=failed exc_type=%s",
            article_id,
            type(exc).__name__,
        )
        raise

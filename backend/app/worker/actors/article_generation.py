"""文章生成 Dramatiq Actor（单篇独立状态流转）。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

import dramatiq

from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.geo_generate.services.article_generation.service import run_article_generation
from app.worker import broker as _broker  # noqa: F401

logger = logging.getLogger(__name__)

_session_factory: Callable[[], Session] | None = None


def article_actor_time_limit_ms(settings: Settings | None = None) -> int:
    """将文章生成 Actor 秒级配置转为 Dramatiq time_limit（毫秒）。

    墙钟兜底，与 ``GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS``（agent 循环预算）职责不混用。
    """
    cfg = settings if settings is not None else get_settings()
    seconds = int(
        getattr(cfg, "GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS", 1800)
    )
    return seconds * 1000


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


@dramatiq.actor(
    queue_name="article_generation",
    max_retries=0,
    time_limit=article_actor_time_limit_ms(),
)
def generate_article(article_id: int) -> None:
    """消费单篇文章生成；不重试，由流水线负责状态收尾。"""
    try:
        outcome = run_article_generation(
            session_factory=_open_session,
            article_id=int(article_id),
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
    except BaseException as exc:
        # TimeLimitExceeded 非 Exception 子类；日志对齐 failed，落库由流水线负责。
        if type(exc).__name__ != "TimeLimitExceeded":
            raise
        logger.error(
            "[geo-generate] queue=article_generation biz_id=%s stage=- status=failed exc_type=%s",
            article_id,
            type(exc).__name__,
        )
        raise

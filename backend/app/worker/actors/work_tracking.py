"""作品引用追踪 Dramatiq Actor。"""

from __future__ import annotations

import dramatiq

from app.geo_monitoring.services.work_link_checker import execute_work_link_check
from app.worker import broker as _broker  # noqa: F401


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def check_tracked_work_link(work_id: int, dispatch_token: str | None = None) -> None:
    """受控检查单个作品链接并写回链接状态与确定性网页元数据。"""
    execute_work_link_check(work_id, dispatch_token)


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def rebuild_run_work_citation_projection(run_id: int, dispatch_token: str) -> None:
    """重建单个 Run 的作品引用事件与日桶投影（幂等、租约认领）。"""
    from app.geo_monitoring.services.work_citation_projection import (
        execute_run_projection,
    )

    execute_run_projection(run_id, dispatch_token)


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def backfill_work_citation_projection(work_id: int) -> None:
    """新增作品或 URL 别名后，按约定历史范围定向回算该作品引用事件。"""
    from datetime import timedelta

    from app.core.config import get_settings
    from app.core.database import SessionLocal
    from app.core.timezone import now_utc
    from app.geo_monitoring.services.work_citation_projection import (
        replace_work_projection,
    )

    settings = get_settings()
    start_at = now_utc() - timedelta(
        days=settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS
    )
    with SessionLocal() as db:
        replace_work_projection(db, work_id, start_at=start_at)
        db.commit()


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def purge_work_citation_projection(work_id: int) -> None:
    """作品软删除后异步清理其投影事件与日桶。"""
    from app.core.database import SessionLocal
    from app.geo_monitoring.services.work_citation_projection import (
        purge_work_projection,
    )

    with SessionLocal() as db:
        purge_work_projection(db, work_id)
        db.commit()

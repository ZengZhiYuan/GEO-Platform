"""作品引用追踪 Dramatiq Actor。"""

from __future__ import annotations

import dramatiq

from app.geo_generate.services.work_link_checker import execute_work_link_check
from app.worker import broker as _broker  # noqa: F401


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def check_tracked_work_link(
    work_id: int, dispatch_token: str | None = None
) -> None:
    """受控检查单个作品链接并写回链接状态与确定性网页元数据。"""
    execute_work_link_check(work_id, dispatch_token)

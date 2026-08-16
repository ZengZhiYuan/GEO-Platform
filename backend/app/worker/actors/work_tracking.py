"""作品引用追踪 Dramatiq Actor。"""

from __future__ import annotations

import dramatiq

from app.geo_monitoring.services.work_link_checker import execute_work_link_check
from app.worker import broker as _broker  # noqa: F401


def _work_citation_projection_actor_time_limit_ms() -> int:
    """两个投影 Actor 共用执行时限（毫秒）：Actor 内部按配置允许的最大执行时间。

    消息级超时只保护 Broker 生命周期，不改变数据库租约语义：执行认领后的
    360 秒执行租约由 ``WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS``
    控制，二者由配置校验保证 执行租约 > Actor 时限。
    """
    from app.core.config import get_settings

    return (
        int(
            getattr(
                get_settings(),
                "WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS",
                300,
            )
        )
        * 1000
    )


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def check_tracked_work_link(work_id: int, dispatch_token: str | None = None) -> None:
    """受控检查单个作品链接并写回链接状态与确定性网页元数据。"""
    execute_work_link_check(work_id, dispatch_token)


@dramatiq.actor(
    queue_name="work_tracking",
    max_retries=0,
    time_limit=_work_citation_projection_actor_time_limit_ms(),
)
def rebuild_run_work_citation_projection(run_id: int, dispatch_token: str) -> None:
    """重建单个 Run 的作品引用事件与日桶投影（幂等、租约认领）。

    Actor 只做编排：入口复核 P0 barrier → 短事务执行认领（dispatched→running
    token CAS）→ 锁外暂存 + 短事务原子交换 → token CAS 释放 barrier →
    恰好一次即时补位。``max_retries=0`` 保证消息投递失败不重试（交付失败由
    Dispatcher 按交付租约回收重派，不消耗执行尝试）。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        execute_run_projection,
    )

    execute_run_projection(run_id, dispatch_token)


@dramatiq.actor(
    queue_name="work_tracking",
    max_retries=0,
    time_limit=_work_citation_projection_actor_time_limit_ms(),
)
def rebuild_work_citation_projection(
    work_id: int, generation: int, dispatch_token: str
) -> None:
    """按代重建单个作品引用事件投影（generation + token 幂等、双租约认领）。

    取代旧 ``backfill_work_citation_projection(work_id)`` / ``purge_work_citation_
    projection(work_id)`` 直接任务：新老请求统一生成代数与 dispatch token 后
    （``request_work_projection``）由 Dispatcher 投递本 Actor；认领时
    dispatched→running token CAS 才启动 360 秒执行租约并递增尝试次数，重复
    消息与旧代消息直接 no-op。``max_retries=0`` 保证消息投递失败不重试。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        execute_work_projection,
    )

    execute_work_projection(work_id, generation, dispatch_token)

"""作品链接检查独立队列 Actor。

链接可达性检查迁移到独立 ``work_link_check`` 队列与独立并发池（设计 §10.6），
避免外部 HTTP 延迟占用投影/跟踪队列的执行线程。``max_retries=0`` 保证消息
投递失败不重试（交付失败由 60 秒首次检查扫描或次日 04:00 维护按 token 租约
回收重派，不消耗执行尝试）。

独立 link-check Worker 固定 1 进程：进程内按 ``normalized_domain`` 维护
``BoundedSemaphore`` 与最小请求间隔（见 work_link_checker._domain_request_gate）。
"""

from __future__ import annotations

import dramatiq

from app.worker import broker as _broker  # noqa: F401


@dramatiq.actor(queue_name="work_link_check", max_retries=0)
def check_tracked_work_link(
    work_id: int,
    dispatch_token: str | None = None,
    maintenance_date: str | None = None,
    maintenance_timezone: str | None = None,
) -> None:
    """受控检查单个作品链接并写回链接状态与确定性网页元数据。

    - ``dispatch_token``：扫描侧/新作品投递的派发 token；None 表示新作品
      创建后的直接投递（按 next_check_at 租约认领）；
    - ``maintenance_date``：周期复查所属维护业务日（ISO 日期字符串），用于
      日志与抖动槽位归属；首次检查为 None；
    - ``maintenance_timezone``：由调度行经 Handler → Actor 消息显式透传
      （设计 §13.1，Task 10），用于计算下次每日维护边界；None 回退模块常量。
    """
    from app.geo_monitoring.services.work_link_checker import execute_work_link_check

    execute_work_link_check(
        work_id, dispatch_token, maintenance_date, maintenance_timezone
    )

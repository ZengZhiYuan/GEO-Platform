"""APScheduler 真实计划时刻交接（设计 §7.4 / §18）。

APScheduler 3.x 不会把 ``scheduled_run_time`` 作为 Job 函数参数传入，但
``EVENT_JOB_SUBMITTED`` 携带真实值。executor 可能先进入回调，因此
:class:`SubmittedRunTimeRegistry` 用 Condition/rendezvous 在回调与事件监听器
之间交接：回调最多等待 2 秒，等待期间新到达的 SUBMITTED 条目可被认领。

规则（设计 §7.4）：
- SUBMITTED：仅处理 ``geo_schedule:`` 前缀 Job，按 Job 的 ``misfire_grace_time``
  推导 deadline 记为未认领；
- MISSED：按 ``(job_id, scheduled_run_time)`` 精确删除并记 ``schedule_misfire_total``，
  绝不留下供下一次回调消费；
- MAX_INSTANCES：只记 ``schedule_max_instances_total``，不建 Registry 条目也不建
  执行日志（Job 回调没有进入）；
- 回调：先删除 ``misfire_deadline + 100ms < callback_started_at`` 的过期条目，
  再认领最新且未认领的有效时刻；2 秒内仍无有效时刻时由 Executor fail closed；
- EXECUTED/ERROR：对同一键幂等清理；Registry 条目最终 TTL 为
  ``misfire_deadline + max(2 * poll_seconds, 60s)``，避免监听器异常造成无界内存增长。

监听器异常只记脱敏结构化日志，绝不抛回 Scheduler 线程。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Condition, RLock

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobEvent,
)

from app.core.timezone import as_utc, now_utc
from app.scheduler.observability import sanitize_log_message

logger = logging.getLogger(__name__)

GEO_SCHEDULE_JOB_ID_PREFIX = "geo_schedule:"

# 100ms 只吸收 APScheduler grace 检查到函数入口之间的进程内开销，
# 不扩大业务 misfire 窗口（设计 §7.4-4）。
_CALLBACK_ENTRY_GRACE = timedelta(milliseconds=100)

# Job 查不到或 misfire_grace_time 为 None 时的保守回退（APScheduler add_job 默认值）；
# 短 deadline 只会更快过期，fail closed，不会捏造可认领时刻。
_DEFAULT_MISFIRE_GRACE_SECONDS = 1


@dataclass(frozen=True, slots=True)
class SubmittedSlot:
    scheduled_run_time: datetime
    misfire_deadline: datetime


class SubmittedRunTimeRegistry:
    """线程安全的事件→回调计划时刻交接表（多 Scheduler 实例各自本地一份）。"""

    def __init__(self, poll_seconds: int):
        self._condition = Condition(RLock())
        self._slots: dict[str, dict[datetime, SubmittedSlot]] = {}
        self._poll_seconds = poll_seconds

    @property
    def size(self) -> int:
        with self._condition:
            return sum(len(slots) for slots in self._slots.values())

    def record_submitted(
        self, job_id: str, scheduled_run_time: datetime, misfire_deadline: datetime
    ) -> None:
        slot = SubmittedSlot(as_utc(scheduled_run_time), as_utc(misfire_deadline))
        with self._condition:
            self._slots.setdefault(job_id, {})[slot.scheduled_run_time] = slot
            self._condition.notify_all()

    def discard_missed(self, job_id: str, scheduled_run_time: datetime) -> bool:
        with self._condition:
            slots = self._slots.get(job_id)
            if slots is None:
                return False
            removed = slots.pop(as_utc(scheduled_run_time), None)
            if removed is not None and not slots:
                del self._slots[job_id]
            return removed is not None

    def complete(self, job_id: str, scheduled_run_time: datetime) -> bool:
        """EXECUTED/ERROR 幂等清理：同一键不存在时返回 False 且不抛异常。"""
        with self._condition:
            slots = self._slots.get(job_id)
            if slots is None:
                return False
            removed = slots.pop(as_utc(scheduled_run_time), None)
            if removed is not None and not slots:
                del self._slots[job_id]
            return removed is not None

    def claim_latest_valid(
        self,
        job_id: str,
        callback_started_at: datetime,
        wait_seconds: float = 2.0,
    ) -> datetime | None:
        """认领最新且未认领的有效计划时刻；等待由 ``time.monotonic()`` 控制。

        每次唤醒先删除 ``misfire_deadline + 100ms < callback_started_at`` 的
        过期条目，再取最大 ``scheduled_run_time``；未取到则在剩余时限上 wait。
        超时返回 ``None``（Executor fail closed）。
        """
        started = time.monotonic()
        entered = as_utc(callback_started_at)
        while True:
            with self._condition:
                slots = self._slots.get(job_id)
                if slots is not None:
                    for key in [
                        key
                        for key, slot in slots.items()
                        if slot.misfire_deadline + _CALLBACK_ENTRY_GRACE < entered
                    ]:
                        del slots[key]
                    if slots:
                        latest = max(slots)
                        del slots[latest]
                        if not slots:
                            del self._slots[job_id]
                        return latest
                    del self._slots[job_id]
                remaining = wait_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

    def purge_expired(self, now: datetime | None = None) -> int:
        """按最终 TTL（``misfire_deadline + max(2 * poll_seconds, 60s)``）清理。"""
        moment = as_utc(now) if now is not None else now_utc()
        ttl_span = timedelta(seconds=max(2 * self._poll_seconds, 60))
        purged = 0
        with self._condition:
            for job_id in list(self._slots):
                slots = self._slots[job_id]
                for key in [
                    key
                    for key, slot in slots.items()
                    if slot.misfire_deadline + ttl_span < moment
                ]:
                    del slots[key]
                    purged += 1
                if not slots:
                    del self._slots[job_id]
        return purged


# 保持 APScheduler 默认 executor 线程数：最坏 10 个回调各等待 2 秒，事件监听器
# 仍运行在 Scheduler 线程，不依赖这些等待线程（设计 §7.4-5）。
_LISTENER_MASK = (
    EVENT_JOB_SUBMITTED
    | EVENT_JOB_MISSED
    | EVENT_JOB_MAX_INSTANCES
    | EVENT_JOB_EXECUTED
    | EVENT_JOB_ERROR
)


def _job_misfire_deadline(scheduler, job_id: str, run_time: datetime) -> datetime:
    job = scheduler.get_job(job_id)
    grace = getattr(job, "misfire_grace_time", None)
    if grace is None:
        grace = _DEFAULT_MISFIRE_GRACE_SECONDS
    return as_utc(run_time) + timedelta(seconds=grace)


def _max_instances_log_fields(event: JobEvent) -> dict[str, str]:
    """MAX_INSTANCES 归因日志字段：schedule_id（按调度层约定脱敏）与计划时刻。"""
    suffix = event.job_id.removeprefix(GEO_SCHEDULE_JOB_ID_PREFIX)
    schedule_id = suffix if suffix.isdigit() else event.job_id
    fields = {"schedule_id": schedule_id}
    if event.scheduled_run_times:
        fields["scheduled_run_time"] = as_utc(
            event.scheduled_run_times[-1]
        ).isoformat()
    return fields


def install_scheduled_run_time_listeners(
    scheduler,
    registry: SubmittedRunTimeRegistry,
    telemetry,
    *,
    task_type_by_schedule_id: Mapping[int, str] | None = None,
) -> Callable[[JobEvent], None]:
    """安装四类事件监听器并返回监听器本体（测试与注销复用）。

    ``task_type_by_schedule_id``（可选，Task 4 Minor-1）：bootstrap 每轮同步
    重建的 schedule_id → task_type 映射；MAX_INSTANCES 容量拒绝时据此给
    ``schedule_max_instances_total`` 打 {task_type} 标签归因。映射缺失或该
    schedule 不在映射中时保持无标签旧语义（既有调用方不传此参数）。
    """

    def listener(event: JobEvent) -> None:
        try:
            _dispatch_scheduled_run_time_event(
                event, scheduler, registry, telemetry, task_type_by_schedule_id
            )
        except BaseException as exc:  # noqa: BLE001 监听器绝不抛回 Scheduler 线程
            logger.error(
                "scheduled_run_time listener failed code=%s job_id=%s error=%s",
                getattr(event, "code", "unknown"),
                getattr(event, "job_id", "unknown"),
                sanitize_log_message(str(exc)),
            )

    scheduler.add_listener(listener, _LISTENER_MASK)
    return listener


def _lookup_task_type(
    job_id: str, mapping: Mapping[int, str] | None
) -> str | None:
    """按 ``geo_schedule:{id}`` 前缀解析 schedule_id 并查 task_type。

    非数字后缀或映射缺失返回 None（监听器回退无标签指标）。
    """
    if not mapping:
        return None
    suffix = job_id.removeprefix(GEO_SCHEDULE_JOB_ID_PREFIX)
    if not suffix.isdigit():
        return None
    return mapping.get(int(suffix)) or None


def _dispatch_scheduled_run_time_event(
    event: JobEvent,
    scheduler,
    registry: SubmittedRunTimeRegistry,
    telemetry,
    task_type_by_schedule_id: Mapping[int, str] | None = None,
) -> None:
    if not event.job_id.startswith(GEO_SCHEDULE_JOB_ID_PREFIX):
        return
    if event.code == EVENT_JOB_SUBMITTED:
        # coalesce=true 时每次 SUBMITTED 最多携带一个时刻；循环覆盖极端情况
        for run_time in event.scheduled_run_times:
            registry.record_submitted(
                event.job_id, run_time, _job_misfire_deadline(scheduler, event.job_id, run_time)
            )
        return
    if event.code == EVENT_JOB_MAX_INSTANCES:
        # 容量拒绝：回调没有进入，不向 Registry 添加条目，也不创建执行日志
        # （设计 §7.4-3）。指标日志携带 schedule_id 与计划时刻，保证容量拒绝
        # 可归因到具体调度（max_instances=1 下被拒通常意味着慢/卡回调）。
        task_type = _lookup_task_type(event.job_id, task_type_by_schedule_id)
        if task_type:
            telemetry.increment(
                "schedule_max_instances_total",
                task_type=task_type,
                log_fields=_max_instances_log_fields(event),
            )
        else:
            telemetry.increment(
                "schedule_max_instances_total",
                log_fields=_max_instances_log_fields(event),
            )
        return
    if event.code == EVENT_JOB_MISSED:
        # 按精确计划时刻删除，绝不留下供下一次回调消费
        registry.discard_missed(event.job_id, event.scheduled_run_time)
        telemetry.increment("schedule_misfire_total")
        return
    # EXECUTED / ERROR：对同一键幂等清理，作为异常路径兜底
    registry.complete(event.job_id, event.scheduled_run_time)

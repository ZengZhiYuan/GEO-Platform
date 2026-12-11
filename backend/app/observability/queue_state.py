"""Dramatiq Redis 队列积压快照。

只读取配置的队列与 namespace，使用 pipeline 的 LLEN/ZCARD，不使用 KEYS、
不遍历消息载荷。Dramatiq 2.x RedisBroker 的键结构：

- ``<namespace>:<queue>``       ready 消息 ID 列表
- ``<namespace>:<queue>.DQ``    broker 侧延迟消息 ID 列表
- ``<namespace>:<queue>.XQ``    死信消息 ID 有序集合

Worker 已预取/内存中延迟的消息不在上述键内，必须使用 Worker 原生
``dramatiq_messages_inprogress`` / ``dramatiq_delayed_messages_inprogress``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    available: bool
    queues: dict[str, dict[str, int]] = field(default_factory=dict)
    reason: str | None = None


def _redis_client(redis_url: str, timeout_seconds: float):
    from redis import Redis

    timeout = max(0.5, float(timeout_seconds))
    return Redis.from_url(
        redis_url,
        socket_connect_timeout=timeout,
        socket_timeout=timeout,
        health_check_interval=0,
    )


def collect_queue_snapshot(
    redis_url: str,
    *,
    broker: str,
    namespace: str,
    queues: Iterable[str],
    timeout_seconds: float = 2.0,
) -> QueueSnapshot:
    queue_names = tuple(dict.fromkeys(name for name in queues if name))
    if broker.strip().lower() == "stub":
        return QueueSnapshot(
            available=False,
            reason="DRAMATIQ_BROKER=stub; Redis queue metrics unavailable",
        )
    if not queue_names:
        return QueueSnapshot(available=False, reason="no queues configured")

    client = _redis_client(redis_url, timeout_seconds)
    try:
        pipe = client.pipeline(transaction=False)
        for queue in queue_names:
            ready_key = f"{namespace}:{queue}"
            pipe.llen(ready_key)
            pipe.llen(f"{ready_key}.DQ")
            pipe.zcard(f"{ready_key}.XQ")
        values = pipe.execute()
    finally:
        client.close()

    expected = len(queue_names) * 3
    if len(values) != expected:
        raise RuntimeError(
            f"unexpected Redis pipeline result count: {len(values)} != {expected}"
        )
    result: dict[str, dict[str, int]] = {}
    for index, queue in enumerate(queue_names):
        ready, delayed, dead = values[index * 3 : index * 3 + 3]
        result[queue] = {
            "ready": int(ready or 0),
            "delayed": int(delayed or 0),
            "dead": int(dead or 0),
        }
    return QueueSnapshot(available=True, queues=result)

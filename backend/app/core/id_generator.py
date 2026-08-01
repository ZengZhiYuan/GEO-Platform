"""同步 12 位号段 ID 常量与本地游标生成器。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

MIN_NAMESPACE = 10
MAX_NAMESPACE = 99
NAMESPACE_FACTOR = 10_000_000_000
SEGMENT_SIZE = 10_000
MIN_FACT_ID = 100_000_000_000
MAX_FACT_ID = 999_999_999_999
BIZ_TAG_GEO_FACT_V1 = "geo_fact_v1"


class SegmentIdGenerator:
    """进程内同步号段游标；跨进程协调仅通过独立短事务领取号段。"""

    def __init__(
        self,
        *,
        namespace: int,
        session_factory: "sessionmaker[Session] | Callable[[], Session]",
    ) -> None:
        if not MIN_NAMESPACE <= namespace <= MAX_NAMESPACE:
            raise ValueError(
                f"namespace must be between {MIN_NAMESPACE} and {MAX_NAMESPACE}"
            )
        self._namespace = namespace
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._next: int | None = None
        self._end: int | None = None
        self._exhausted = False

    @property
    def namespace(self) -> int:
        return self._namespace

    @property
    def exhausted(self) -> bool:
        return self._exhausted

    @property
    def remaining_local(self) -> int:
        if self._next is None or self._end is None:
            return 0
        return max(0, self._end - self._next + 1)

    def next_id(self) -> int:
        return self.next_ids(1)[0]

    def next_ids(self, count: int) -> list[int]:
        if count <= 0:
            raise ValueError("count must be positive")
        with self._lock:
            return self._consume_or_reserve(count)

    def _consume_or_reserve(self, count: int) -> list[int]:
        if self._exhausted:
            raise RuntimeError("id segment exhausted")

        result: list[int] = []
        while len(result) < count:
            if self._next is None or self._end is None or self._next > self._end:
                self._reserve_segment()
            assert self._next is not None and self._end is not None
            available = self._end - self._next + 1
            take = min(available, count - len(result))
            start = self._next
            chunk = list(range(start, start + take))
            result.extend(chunk)
            self._next = start + take
        return result

    def _reserve_segment(self) -> None:
        from app.core.id_generator_runtime import reserve_segment

        try:
            segment_start, segment_end = reserve_segment(
                self._session_factory,
                namespace=self._namespace,
            )
        except RuntimeError as exc:
            # 仅真实耗尽锁定本地游标；row missing / 校验失败可重试，不得误标 exhausted。
            if "exhausted" in str(exc):
                self._exhausted = True
            raise
        self._next = segment_start
        self._end = segment_end

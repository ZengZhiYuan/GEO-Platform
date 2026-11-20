"""业务状态与 Redis 队列的单一 state exporter。

刷新线程周期执行固定数量的聚合 SQL 与 Redis pipeline；HTTP scrape 只读缓存
快照。DB 失败保留上一次成功快照并暴露失败/新鲜度；Redis 失败不导出队列
series（绝不把未知写成 0）。本进程不写业务表、不触发重试或外部调用。
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from typing import Any, Callable, Iterable

from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from app.core.timezone import now_utc
from app.observability.business_state import collect_business_snapshot
from app.observability.http_server import MetricsHTTPServer
from app.observability.queue_state import QueueSnapshot, collect_queue_snapshot

logger = logging.getLogger(__name__)

REFRESH_BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, float("inf"))

BusinessCollector = Callable[..., dict[str, Any]]
QueueCollector = Callable[..., QueueSnapshot]


class StateExporter:
    def __init__(
        self,
        session_factory,
        *,
        settings=None,
        business_collector: BusinessCollector = collect_business_snapshot,
        queue_collector: QueueCollector = collect_queue_snapshot,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.perf_counter,
    ) -> None:
        from app.core.config import settings as default_settings

        if os.environ.get("PROMETHEUS_MULTIPROC_DIR") or os.environ.get(
            "prometheus_multiproc_dir"
        ):
            raise RuntimeError(
                "state exporter must not use PROMETHEUS_MULTIPROC_DIR; "
                "that directory is reserved for Dramatiq worker instances"
            )
        self._settings = settings or default_settings
        self._session_factory = session_factory
        self._business_collector = business_collector
        self._queue_collector = queue_collector
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._business_snapshot: dict[str, Any] | None = None
        self._queue_snapshot: QueueSnapshot | None = None
        self._db_success = False
        self._redis_success = False
        self._db_last_success_at = 0.0
        self._redis_last_success_at = 0.0
        self._last_attempt_at = 0.0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self.registry = CollectorRegistry(auto_describe=False)
        self.registry.register(_StateCollector(self))
        self.refresh_total = Counter(
            "geo_observability_refresh_total",
            "State exporter refresh attempts by source.",
            ["source"],
            registry=self.registry,
        )
        self.refresh_failures = Counter(
            "geo_observability_refresh_failures_total",
            "State exporter refresh failures by source.",
            ["source"],
            registry=self.registry,
        )
        self.refresh_duration = Histogram(
            "geo_observability_refresh_duration_seconds",
            "State exporter refresh duration by source.",
            ["source"],
            buckets=REFRESH_BUCKETS,
            registry=self.registry,
        )

    @property
    def refresh_seconds(self) -> int:
        return int(self._settings.STATE_EXPORTER_REFRESH_SECONDS)

    @property
    def stale_after_seconds(self) -> int:
        return int(self._settings.STATE_EXPORTER_STALE_AFTER_SECONDS)

    def start(self) -> None:
        if self._thread is not None:
            return
        self.refresh_once()
        self._thread = threading.Thread(
            target=self._loop, name="geo-state-exporter", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=max(5, self.refresh_seconds + 5))

    def _loop(self) -> None:
        while not self._stop_event.wait(self.refresh_seconds):
            try:
                self.refresh_once()
            except BaseException:  # noqa: BLE001 - 循环自身绝不退出
                logger.exception("state exporter refresh loop swallowed error")

    def refresh_once(self) -> None:
        """执行一次 DB + Redis 刷新；任何采集异常只影响对应来源。"""
        attempt_at = self._clock()
        with self._lock:
            self._last_attempt_at = attempt_at
        self._refresh_source("db", self._refresh_business, attempt_at)
        self._refresh_source("redis", self._refresh_queue, attempt_at)

    def _refresh_source(
        self, source: str, callback: Callable[[], None], attempt_at: float
    ) -> None:
        started = self._monotonic()
        self.refresh_total.labels(source).inc()
        try:
            callback()
        except Exception:
            logger.exception("%s state refresh failed", source)
            self.refresh_failures.labels(source).inc()
            with self._lock:
                if source == "db":
                    self._db_success = False
                else:
                    self._redis_success = False
                    self._queue_snapshot = QueueSnapshot(
                        available=False, reason="redis refresh failed"
                    )
        else:
            with self._lock:
                if source == "db":
                    self._db_success = True
                    self._db_last_success_at = attempt_at
                else:
                    self._redis_success = True
                    self._redis_last_success_at = attempt_at
        finally:
            self.refresh_duration.labels(source).observe(
                max(0.0, self._monotonic() - started)
            )

    def _refresh_business(self) -> None:
        snapshot = self._business_collector(
            self._session_factory,
            now=now_utc(),
            settings=self._settings,
        )
        with self._lock:
            self._business_snapshot = snapshot

    def _refresh_queue(self) -> None:
        snapshot = self._queue_collector(
            self._settings.REDIS_URL,
            broker=self._settings.DRAMATIQ_BROKER,
            namespace=self._settings.OBSERVABILITY_DRAMATIQ_NAMESPACE,
            queues=self._settings.observability_queue_names(),
            timeout_seconds=min(
                5.0, float(self._settings.STATE_EXPORTER_QUERY_TIMEOUT_SECONDS)
            ),
        )
        with self._lock:
            self._queue_snapshot = snapshot

    def is_healthy(self) -> tuple[bool, str]:
        stale = self.snapshot_stale()
        if stale:
            return False, "stale\n"
        return True, "ok\n"

    def snapshot_stale(self) -> bool:
        now = self._clock()
        with self._lock:
            db_success = self._db_success
            redis_success = self._redis_success
            last_success = min(
                self._db_last_success_at, self._redis_last_success_at
            )
        if not db_success or not redis_success:
            return True
        return (now - last_success) > self.stale_after_seconds

    def snapshot_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "business": self._business_snapshot,
                "queue": self._queue_snapshot,
                "db_success": self._db_success,
                "redis_success": self._redis_success,
                "db_last_success_at": self._db_last_success_at,
                "redis_last_success_at": self._redis_last_success_at,
                "last_attempt_at": self._last_attempt_at,
            }


class _StateCollector(Collector):
    def __init__(self, exporter: StateExporter) -> None:
        self._exporter = exporter

    def collect(self) -> Iterable[Metric]:
        # 一次 scrape 使用同一份快照引用，避免刷新线程在 families 之间替换状态。
        state = self._exporter.snapshot_state()
        stale = self._exporter.snapshot_stale()
        yield from self._health_families(state, stale)
        yield from self._queue_families(state)
        yield from self._business_families(state)

    def _health_families(
        self, state: dict[str, Any], stale: bool
    ) -> Iterable[Metric]:
        yield _gauge(
            "geo_observability_db_collect_success",
            "Whether the latest DB snapshot refresh succeeded.",
            [],
            [("", 1.0 if state["db_success"] else 0.0)],
        )
        yield _gauge(
            "geo_observability_redis_collect_success",
            "Whether the latest Redis queue refresh succeeded.",
            [],
            [("", 1.0 if state["redis_success"] else 0.0)],
        )
        yield _gauge(
            "geo_observability_snapshot_stale",
            "1 when either source failed or the last success is too old.",
            [],
            [("", 1.0 if stale else 0.0)],
        )
        yield _gauge(
            "geo_observability_last_refresh_success_timestamp_seconds",
            "Unix timestamp of the latest successful refresh; 0 means never.",
            ["source"],
            [
                ("db", float(state["db_last_success_at"] or 0.0)),
                ("redis", float(state["redis_last_success_at"] or 0.0)),
            ],
        )

    def _queue_families(self, state: dict[str, Any]) -> Iterable[Metric]:
        queue: QueueSnapshot | None = state["queue"]
        available = bool(queue is not None and queue.available)
        yield _gauge(
            "geo_queue_collect_success",
            "Whether queue depth collection succeeded for the latest snapshot.",
            [],
            [("", 1.0 if available else 0.0)],
        )
        yield _gauge(
            "geo_queue_last_collect_success_timestamp_seconds",
            "Unix timestamp of the latest successful queue refresh; 0 means never.",
            [],
            [("", float(state["redis_last_success_at"] or 0.0))],
        )
        if queue is None or not queue.available:
            return
        ready: list[tuple[str, float]] = []
        delayed: list[tuple[str, float]] = []
        dead: list[tuple[str, float]] = []
        for name, depth in sorted(queue.queues.items()):
            ready.append((name, float(depth.get("ready", 0))))
            delayed.append((name, float(depth.get("delayed", 0))))
            dead.append((name, float(depth.get("dead", 0))))
        yield _gauge(
            "geo_queue_ready_messages",
            "Ready message ids in the Dramatiq Redis queue list.",
            ["queue"],
            ready,
        )
        yield _gauge(
            "geo_queue_delayed_messages",
            "Message ids in the broker-side Dramatiq delay list (.DQ); "
            "worker-retained delayed messages are excluded.",
            ["queue"],
            delayed,
        )
        yield _gauge(
            "geo_queue_dead_letters",
            "Message ids in the Dramatiq dead-letter sorted set (.XQ).",
            ["queue"],
            dead,
        )

    def _business_families(self, state: dict[str, Any]) -> Iterable[Metric]:
        snapshot: dict[str, Any] | None = state["business"]
        if snapshot is None:
            return
        status_rows: list[tuple[tuple[str, str], float]] = []
        for stage, statuses in sorted(snapshot.get("status_counts", {}).items()):
            for status, count in sorted(statuses.items()):
                status_rows.append(((stage, status), float(count)))
        yield _gauge(
            "geo_business_task_status",
            "Current business task count by stage and status.",
            ["stage", "status"],
            status_rows,
        )
        yield _gauge(
            "geo_business_oldest_pending_age_seconds",
            "Age of the oldest pending task by stage.",
            ["stage"],
            [
                ((stage,), float(age))
                for stage, age in sorted(
                    snapshot.get("oldest_pending", {}).items()
                )
            ],
        )
        yield _gauge(
            "geo_business_oldest_running_age_seconds",
            "Age of the oldest running task by stage; stage-specific start fields.",
            ["stage"],
            [
                ((stage,), float(age))
                for stage, age in sorted(
                    snapshot.get("oldest_running", {}).items()
                )
            ],
        )
        yield _gauge(
            "geo_business_stalled_tasks",
            "Active/pending tasks older than the configured stage threshold.",
            ["stage"],
            [
                ((stage,), float(count))
                for stage, count in sorted(snapshot.get("stalled", {}).items())
            ],
        )
        last_success = snapshot.get("last_success", {})
        yield _gauge(
            "geo_business_has_success",
            "1 when at least one success was observed within the lookback.",
            ["stage"],
            [
                ((stage,), 1.0 if value is not None else 0.0)
                for stage, value in sorted(last_success.items())
            ],
        )
        success_rows = [
            ((stage,), float(value))
            for stage, value in sorted(last_success.items())
            if value is not None
        ]
        if success_rows:
            yield _gauge(
                "geo_business_last_success_timestamp_seconds",
                "Unix timestamp of the latest successful completion by stage.",
                ["stage"],
                success_rows,
            )
        if snapshot.get("provider_batch_oldest"):
            yield _gauge(
                "geo_business_provider_batch_oldest_age_seconds",
                "Age of the oldest ProviderBatch by status.",
                ["status"],
                [
                    ((status,), float(age))
                    for status, age in sorted(
                        snapshot["provider_batch_oldest"].items()
                    )
                ],
            )
        yield _gauge(
            "geo_business_work_tracking_due",
            "Tracked works whose next link check is due.",
            [],
            [
                (
                    "",
                    float(snapshot.get("work_tracking_due", 0)),
                )
            ],
        )
        yield _gauge(
            "geo_business_work_tracking_oldest_due_age_seconds",
            "Age of the oldest due tracked work, in seconds.",
            [],
            [
                (
                    "",
                    float(snapshot.get("work_tracking_oldest_due_age", 0.0)),
                )
            ],
        )
        for key, metric_name, help_text in (
            (
                "active_slots",
                "geo_business_projection_active_slots",
                "Work citation projection slots with valid leases.",
            ),
            (
                "expired_leases",
                "geo_business_projection_expired_leases",
                "Work citation projection leases that have expired.",
            ),
        ):
            values = snapshot.get(key) or {}
            if values:
                yield _gauge(
                    metric_name,
                    help_text,
                    ["state"],
                    [
                        ((state_name,), float(value))
                        for state_name, value in sorted(values.items())
                    ],
                )
        has_cursor = int(
            snapshot.get("projection_maintenance_has_cursor") or 0
        )
        yield _gauge(
            "geo_business_projection_maintenance_has_cursor",
            "1 when the projection maintenance control row has a watermark.",
            [],
            [("", float(has_cursor))],
        )
        lag = snapshot.get("projection_maintenance_cursor_lag")
        if has_cursor and lag is not None:
            yield _gauge(
                "geo_business_projection_maintenance_cursor_lag_seconds",
                "Lag of the work citation projection maintenance watermark.",
                [],
                [("", float(lag))],
            )


def _gauge(
    name: str,
    help_text: str,
    label_names: list[str],
    samples: Iterable[tuple[Any, float]],
) -> GaugeMetricFamily:
    family = GaugeMetricFamily(name, help_text, labels=label_names)
    for label_values, value in samples:
        if not label_names:
            values: list[str] = []
        elif isinstance(label_values, str):
            values = [label_values]
        else:
            values = list(label_values)
        family.add_metric(values, value)
    return family


def build_state_exporter(
    session_factory,
    *,
    settings=None,
    business_collector: BusinessCollector = collect_business_snapshot,
    queue_collector: QueueCollector = collect_queue_snapshot,
) -> StateExporter:
    return StateExporter(
        session_factory,
        settings=settings,
        business_collector=business_collector,
        queue_collector=queue_collector,
    )


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    from app.core.config import settings
    from app.core.database import SessionLocal

    exporter = build_state_exporter(SessionLocal, settings=settings)
    server = MetricsHTTPServer(
        settings.STATE_EXPORTER_HOST,
        settings.STATE_EXPORTER_PORT,
        exporter.registry,
        health=exporter.is_healthy,
        component="state-exporter",
    )
    try:
        exporter.start()
        server.start()
    except Exception:
        logger.exception("state exporter failed to start")
        exporter.stop()
        server.stop()
        return 1

    stop_event = threading.Event()

    def _stop(signum, frame) -> None:  # noqa: ARG001
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):  # pragma: no cover - 非主线程/平台限制
            pass

    logger.info(
        "state exporter started host=%s port=%s refresh=%ss queues=%s",
        settings.STATE_EXPORTER_HOST,
        settings.STATE_EXPORTER_PORT,
        settings.STATE_EXPORTER_REFRESH_SECONDS,
        ",".join(settings.observability_queue_names()),
    )
    try:
        while not stop_event.wait(1.0):
            pass
    finally:
        server.stop()
        exporter.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Scheduler 进程内 ScheduleTelemetry 的 Prometheus 导出。

API/state exporter 不能读取另一个 Scheduler 进程的内存指标，因此本模块只在
scheduler 进程内注册 collector 并启动回环 exposition 端口。原有
``ScheduleTelemetry`` 仍是唯一调度统计入口，本模块不新建平行调度统计。

摘要型指标只导出 observations/sum/max，绝不伪装成可计算 P95 的 Histogram。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Iterable, Mapping

from prometheus_client import CollectorRegistry
from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    Metric,
)
from prometheus_client.registry import Collector

from app.observability.http_server import MetricsHTTPServer
from app.scheduler.observability import ScheduleTelemetry

logger = logging.getLogger(__name__)

#: Telemetry 名称 → (导出名, 类型)。显式映射保证 Counter/Gauge 后缀一致。
METRIC_EXPORTS: dict[str, tuple[str, str]] = {
    # counters
    "schedule_sync_added_total": ("geo_scheduler_sync_added_total", "counter"),
    "schedule_sync_rescheduled_total": (
        "geo_scheduler_sync_rescheduled_total",
        "counter",
    ),
    "schedule_sync_removed_total": ("geo_scheduler_sync_removed_total", "counter"),
    "schedule_sync_unchanged_total": (
        "geo_scheduler_sync_unchanged_total",
        "counter",
    ),
    "schedule_sync_invalid_total": ("geo_scheduler_sync_invalid_total", "counter"),
    "schedule_dispatch_outcome_unknown_recovery_total": (
        "geo_scheduler_dispatch_outcome_unknown_recovery_total",
        "counter",
    ),
    "scheduled_run_time_unavailable": (
        "geo_scheduler_run_time_unavailable_total",
        "counter",
    ),
    "schedule_execution_total": ("geo_scheduler_execution_total", "counter"),
    "execution_lease_lost_total": (
        "geo_scheduler_execution_lease_lost_total",
        "counter",
    ),
    "schedule_misfire_total": ("geo_scheduler_misfire_total", "counter"),
    "schedule_max_instances_total": (
        "geo_scheduler_max_instances_total",
        "counter",
    ),
    "schedule_tick_total": ("geo_scheduler_tick_total", "counter"),
    "schedule_tick_failure_total": (
        "geo_scheduler_tick_failures_total",
        "counter",
    ),
    # gauges（不得使用 _total 后缀）
    "schedule_enabled_total": ("geo_scheduler_enabled", "gauge"),
    "schedule_registered_total": ("geo_scheduler_registered_tasks", "gauge"),
    "schedule_config_error_total": ("geo_scheduler_config_errors", "gauge"),
    "schedule_execution_log_total": (
        "geo_scheduler_execution_log_entries",
        "gauge",
    ),
    "schedule_oldest_terminal_finished_at": (
        "geo_scheduler_oldest_terminal_finished_timestamp_seconds",
        "gauge",
    ),
    "schedule_required_platform_missing": (
        "geo_scheduler_required_platform_missing",
        "gauge",
    ),
    "schedule_tick_started_at": (
        "geo_scheduler_tick_started_timestamp_seconds",
        "gauge",
    ),
    "schedule_tick_success_at": (
        "geo_scheduler_tick_success_timestamp_seconds",
        "gauge",
    ),
    "schedule_tick_last_failure_at": (
        "geo_scheduler_tick_last_failure_timestamp_seconds",
        "gauge",
    ),
    "schedule_loop_started_at": (
        "geo_scheduler_loop_started_timestamp_seconds",
        "gauge",
    ),
    # summaries（count/sum/max；不是 Histogram）
    "schedule_dispatch_delay_seconds": (
        "geo_scheduler_dispatch_delay_seconds",
        "summary",
    ),
    "schedule_tick_duration_seconds": (
        "geo_scheduler_tick_duration_seconds",
        "summary",
    ),
}

METRIC_HELP: dict[str, str] = {
    "geo_scheduler_enabled": "Enabled, non-deleted geo_schedule rows.",
    "geo_scheduler_registered_tasks": "Registered APScheduler geo_schedule jobs.",
    "geo_scheduler_config_errors": "Schedule rows with sync_error_code.",
    "geo_scheduler_execution_log_entries": "Schedule execution log rows.",
    "geo_scheduler_oldest_terminal_finished_timestamp_seconds": (
        "Unix timestamp of the oldest terminal execution log; 0 means none."
    ),
    "geo_scheduler_required_platform_missing": (
        "Number of missing required platform schedule codes."
    ),
    "geo_scheduler_tick_started_timestamp_seconds": (
        "Unix timestamp when the latest bootstrap tick started."
    ),
    "geo_scheduler_tick_success_timestamp_seconds": (
        "Unix timestamp when the latest bootstrap tick completed successfully."
    ),
    "geo_scheduler_tick_last_failure_timestamp_seconds": (
        "Unix timestamp of the latest failed bootstrap tick."
    ),
    "geo_scheduler_loop_started_timestamp_seconds": (
        "Unix timestamp when the scheduler process started its loop."
    ),
    "geo_scheduler_tick_total": "Bootstrap ticks that completed successfully.",
    "geo_scheduler_tick_failures_total": "Bootstrap ticks that raised.",
    "geo_scheduler_misfire_total": "APScheduler misfire events.",
    "geo_scheduler_max_instances_total": "APScheduler max_instances rejections.",
    "geo_scheduler_execution_total": (
        "Terminal schedule executions by task_type, status, skip_reason and "
        "error_code."
    ),
    "geo_scheduler_execution_lease_lost_total": (
        "Schedule executions whose lease was lost before terminal write."
    ),
    "geo_scheduler_dispatch_outcome_unknown_recovery_total": (
        "Stale schedule executions recovered as dispatch_outcome_unknown."
    ),
    "geo_scheduler_run_time_unavailable_total": (
        "Callbacks that could not claim a scheduled run time."
    ),
    "geo_scheduler_dispatch_delay_seconds_observations": (
        "Number of observed scheduled-to-callback delays; no quantiles exported."
    ),
    "geo_scheduler_dispatch_delay_seconds_sum": (
        "Cumulative scheduled-to-callback delay seconds; no quantiles exported."
    ),
    "geo_scheduler_dispatch_delay_seconds_max": (
        "Maximum observed scheduled-to-callback delay seconds; no quantiles exported."
    ),
    "geo_scheduler_tick_duration_seconds_observations": (
        "Number of observed bootstrap tick durations; no quantiles exported."
    ),
    "geo_scheduler_tick_duration_seconds_sum": (
        "Cumulative bootstrap tick duration seconds; no quantiles exported."
    ),
    "geo_scheduler_tick_duration_seconds_max": (
        "Maximum observed bootstrap tick duration seconds; no quantiles exported."
    ),
}


def _parse_key(key: str) -> tuple[str, dict[str, str]]:
    name, separator, label_text = key.partition("|")
    labels: dict[str, str] = {}
    if separator:
        for item in label_text.split(";"):
            if not item:
                continue
            label, _, value = item.partition("=")
            if label:
                labels[label] = value
    return name, labels


def _export_name(name: str, kind: str) -> str:
    mapped = METRIC_EXPORTS.get(name)
    if mapped is not None:
        return mapped[0]
    # 未登记的新指标使用保守回退，并按 Prometheus 约定修正 gauge 后缀。
    if kind == "gauge" and name.endswith("_total"):
        name = name[: -len("_total")]
    if kind == "counter" and not name.endswith("_total"):
        name = f"{name}_total"
    return f"geo_scheduler_{name}"


def _metric_kind(name: str) -> str:
    mapped = METRIC_EXPORTS.get(name)
    if mapped is not None:
        return mapped[1]
    return "counter" if name.endswith("_total") else "gauge"


class SchedulerTelemetryCollector(Collector):
    """把 ScheduleTelemetry snapshot 转为有界 Prometheus families。"""

    def __init__(self, telemetry: ScheduleTelemetry) -> None:
        self._telemetry = telemetry

    def collect(self) -> Iterable[Metric]:
        snapshot = self._telemetry.snapshot()
        yield from self._collect_simple(snapshot.get("counters") or {}, "counter")
        yield from self._collect_simple(snapshot.get("gauges") or {}, "gauge")
        yield from self._collect_summaries(snapshot.get("summaries") or {})

    def _collect_simple(
        self, values: Mapping[str, float | int], kind: str
    ) -> Iterable[Metric]:
        grouped: dict[str, list[tuple[dict[str, str], float]]] = defaultdict(list)
        for key, value in values.items():
            name, labels = _parse_key(key)
            actual_kind = _metric_kind(name)
            if actual_kind != kind:
                continue
            grouped[_export_name(name, actual_kind)].append((labels, float(value)))
        for export_name, series in sorted(grouped.items()):
            label_names = sorted({label for labels, _ in series for label in labels})
            family_cls = CounterMetricFamily if kind == "counter" else GaugeMetricFamily
            family = family_cls(
                export_name,
                METRIC_HELP.get(export_name, f"Scheduler telemetry {export_name}."),
                labels=label_names,
            )
            for labels, value in series:
                family.add_metric(
                    [labels.get(label, "") for label in label_names], value
                )
            yield family

    def _collect_summaries(
        self, summaries: Mapping[str, Mapping[str, float]]
    ) -> Iterable[Metric]:
        grouped: dict[str, list[tuple[dict[str, str], Mapping[str, float]]]] = defaultdict(
            list
        )
        for key, summary in summaries.items():
            name, labels = _parse_key(key)
            if _metric_kind(name) != "summary":
                continue
            grouped[_export_name(name, "summary")].append((labels, summary))
        for export_name, series in sorted(grouped.items()):
            label_names = sorted({label for labels, _ in series for label in labels})
            for suffix, summary_key in (
                ("observations", "count"),
                ("sum", "sum"),
                ("max", "max"),
            ):
                metric_name = f"{export_name}_{suffix}"
                family = GaugeMetricFamily(
                    metric_name,
                    METRIC_HELP.get(
                        metric_name,
                        "Scheduler telemetry summary component; no quantiles exported.",
                    ),
                    labels=label_names,
                )
                for labels, summary in series:
                    family.add_metric(
                        [labels.get(label, "") for label in label_names],
                        float(summary.get(summary_key, 0.0)),
                    )
                yield family


def build_scheduler_registry(telemetry: ScheduleTelemetry) -> CollectorRegistry:
    registry = CollectorRegistry(auto_describe=False)
    registry.register(SchedulerTelemetryCollector(telemetry))
    return registry


def start_scheduler_metrics_server(
    telemetry: ScheduleTelemetry,
) -> MetricsHTTPServer | None:
    from app.core.config import settings

    if not settings.SCHEDULER_METRICS_ENABLED:
        return None
    registry = build_scheduler_registry(telemetry)
    server = MetricsHTTPServer(
        settings.SCHEDULER_METRICS_HOST,
        settings.SCHEDULER_METRICS_PORT,
        registry,
        health=lambda: (True, "ok\n"),
        component="scheduler",
    )
    server.start()
    return server

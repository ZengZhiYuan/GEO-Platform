"""Scheduler 指标：tick 心跳、失败不吞异常、摘要不伪装 P95、导出口。"""

from __future__ import annotations

import socket
import urllib.request
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families

from app.scheduler.bootstrap import BootstrapDependencies, bootstrap_tick
from app.scheduler.observability import InvalidTelemetryLabels, ScheduleTelemetry
from app.observability.scheduler_metrics import (
    build_scheduler_registry,
    start_scheduler_metrics_server,
)
from tests.observability.helpers import reload_settings


@pytest.fixture(autouse=True)
def _restore_settings_proxy():
    from app.core.config import settings as settings_proxy

    original = settings_proxy.current
    yield
    settings_proxy.reload(original)


def _samples(text: str, name: str):
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name:
                yield sample


class _FakeSession:
    def commit(self) -> None:
        pass


@contextmanager
def _fake_session_factory():
    yield _FakeSession()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_bootstrap_tick_records_real_heartbeat(monkeypatch):
    telemetry = ScheduleTelemetry()
    dependencies = BootstrapDependencies(
        task_registry=SimpleNamespace(),
        executor_callback=lambda **kwargs: None,
        telemetry=telemetry,
        task_type_by_schedule_id={},
    )
    monkeypatch.setattr(
        "app.scheduler.bootstrap.sync_geo_schedules",
        lambda *args, **kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "app.scheduler.bootstrap.recover_stale_schedule_executions",
        lambda *args, **kwargs: 0,
    )
    monkeypatch.setattr(
        "app.scheduler.bootstrap._refresh_sync_gauges",
        lambda *args, **kwargs: None,
    )

    bootstrap_tick(object(), _fake_session_factory, dependencies)

    snapshot = telemetry.snapshot()
    assert snapshot["counters"]["schedule_tick_total"] == 1
    assert snapshot["gauges"]["schedule_tick_started_at"] > 0
    assert snapshot["gauges"]["schedule_tick_success_at"] > 0
    assert snapshot["summaries"]["schedule_tick_duration_seconds"]["count"] == 1


def test_bootstrap_tick_failure_is_recorded_and_reraised(monkeypatch):
    telemetry = ScheduleTelemetry()
    dependencies = BootstrapDependencies(
        task_registry=SimpleNamespace(),
        executor_callback=lambda **kwargs: None,
        telemetry=telemetry,
        task_type_by_schedule_id={},
    )

    def _fail(*args, **kwargs):
        raise RuntimeError("tick failed")

    monkeypatch.setattr("app.scheduler.bootstrap.sync_geo_schedules", _fail)

    with pytest.raises(RuntimeError, match="tick failed"):
        bootstrap_tick(object(), _fake_session_factory, dependencies)

    snapshot = telemetry.snapshot()
    assert snapshot["counters"]["schedule_tick_failure_total"] == 1
    assert snapshot["gauges"]["schedule_tick_last_failure_at"] > 0
    assert "schedule_tick_success_at" not in snapshot["gauges"]


def test_telemetry_rejects_label_separator_characters():
    telemetry = ScheduleTelemetry()
    with pytest.raises(InvalidTelemetryLabels):
        telemetry.increment("schedule_execution_total", task_type="a;b")
    with pytest.raises(InvalidTelemetryLabels):
        telemetry.increment("schedule_execution_total", task_type="a|b")
    with pytest.raises(InvalidTelemetryLabels):
        telemetry.increment("schedule_execution_total", task_type="a=b")


def test_scheduler_registry_uses_geo_names_and_honest_summaries():
    telemetry = ScheduleTelemetry()
    telemetry.increment(
        "schedule_execution_total",
        task_type="monitor_run",
        status="success",
        skip_reason="",
        error_code="",
    )
    telemetry.increment("schedule_misfire_total")
    telemetry.set_gauge("schedule_enabled_total", 3)
    telemetry.set_gauge("schedule_registered_total", 2)
    telemetry.observe("schedule_dispatch_delay_seconds", 1.5)
    telemetry.observe("schedule_dispatch_delay_seconds", 2.5)

    text = generate_latest(build_scheduler_registry(telemetry)).decode("utf-8")

    execution = list(_samples(text, "geo_scheduler_execution_total"))
    assert execution and execution[0].labels == {
        "task_type": "monitor_run",
        "status": "success",
        "skip_reason": "",
        "error_code": "",
    }
    assert any(s.value == 3.0 for s in _samples(text, "geo_scheduler_enabled"))
    assert any(s.value == 2.0 for s in _samples(text, "geo_scheduler_registered_tasks"))
    assert "geo_scheduler_enabled_total" not in text
    assert "geo_scheduler_dispatch_delay_seconds_bucket" not in text
    assert any(
        s.value == 2.0
        for s in _samples(
            text, "geo_scheduler_dispatch_delay_seconds_observations"
        )
    )
    assert any(
        s.value == 4.0
        for s in _samples(text, "geo_scheduler_dispatch_delay_seconds_sum")
    )
    assert any(
        s.value == 2.5
        for s in _samples(text, "geo_scheduler_dispatch_delay_seconds_max")
    )


def test_refresh_sync_gauges_zeroes_missing_terminal_timestamp(session_factory):
    from app.scheduler.bootstrap import _refresh_sync_gauges

    class _Scheduler:
        def get_jobs(self):
            return []

    telemetry = ScheduleTelemetry()
    _refresh_sync_gauges(_Scheduler(), session_factory, telemetry)

    snapshot = telemetry.snapshot()
    assert snapshot["gauges"]["schedule_oldest_terminal_finished_at"] == 0.0
    assert snapshot["gauges"]["schedule_required_platform_missing"] == 10


def test_scheduler_metrics_server_serves_exposition(monkeypatch):
    port = _free_port()
    monkeypatch.setenv("SCHEDULER_METRICS_ENABLED", "true")
    monkeypatch.setenv("SCHEDULER_METRICS_HOST", "127.0.0.1")
    monkeypatch.setenv("SCHEDULER_METRICS_PORT", str(port))
    reload_settings()
    telemetry = ScheduleTelemetry()
    telemetry.set_gauge("schedule_enabled_total", 1)
    server = start_scheduler_metrics_server(telemetry)
    assert server is not None
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/metrics", timeout=5
        ) as response:
            payload = response.read().decode("utf-8")
        assert response.status == 200
        assert "geo_scheduler_enabled 1.0" in payload
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/healthz", timeout=5
        ) as health:
            assert health.status == 200
    finally:
        server.stop()

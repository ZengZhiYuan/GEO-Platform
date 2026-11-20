"""Worker 指标：目录清理、开关、真实 Dramatiq 中间件语义与多进程目录隔离。"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.observability.worker_metrics import (
    attach_worker_metrics_middleware,
    clean_metrics_dir,
    prepare_worker_metrics_environment,
)
from tests.observability.helpers import reload_settings

BACKEND_ROOT = Path(__file__).resolve().parents[2]
BASE_ENV = {
    "APP_ENV": "test",
    "APP_DEBUG": "false",
    "APP_TIMEZONE": "UTC",
    "DATABASE_URL": "sqlite+pysqlite:///:memory:",
    "REDIS_URL": "redis://test-redis.invalid:6379/15",
    "ID_SEGMENT_NAMESPACE": "12",
    "NACOS_ENABLED": "false",
    "PYTHONPATH": str(BACKEND_ROOT),
}

WORKER_ENV_KEYS = (
    "dramatiq_prom_db",
    "dramatiq_prom_host",
    "dramatiq_prom_port",
    "GEO_WORKER_METRICS_DIR_READY",
    "GEO_DRAMATIQ_WORKER",
)


@pytest.fixture(autouse=True)
def _restore_settings_proxy():
    from app.core.config import settings as settings_proxy

    original = settings_proxy.current
    yield
    settings_proxy.reload(original)


@pytest.fixture
def restore_worker_env():
    previous = {key: os.environ.get(key) for key in WORKER_ENV_KEYS}
    yield
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_bootstrap_module_is_runnable_and_delegates_to_main(capsys):
    from app.observability import worker_metrics, worker_metrics_bootstrap

    # Compose 使用 python -m app.observability.worker_metrics_bootstrap 启动 Worker；
    # 该模块必须存在并转发到实际实现。
    assert worker_metrics_bootstrap.main is worker_metrics.main
    assert worker_metrics_bootstrap.main([]) == 2
    assert "worker_metrics_bootstrap" in capsys.readouterr().err


def test_clean_metrics_dir_removes_only_multiprocess_files(tmp_path):
    (tmp_path / "counter_1.db").write_bytes(b"x")
    (tmp_path / "gauge_livesum_2.db").write_bytes(b"x")
    (tmp_path / "histogram_3.db").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("keep", encoding="utf-8")
    (tmp_path / "subdir").mkdir()

    removed = clean_metrics_dir(tmp_path)

    assert removed == 3
    assert not (tmp_path / "counter_1.db").exists()
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "keep"
    assert (tmp_path / "subdir").is_dir()


def test_prepare_cleans_only_once_per_instance(
    tmp_path, monkeypatch, restore_worker_env
):
    monkeypatch.setenv("WORKER_METRICS_DB_DIR", str(tmp_path))
    monkeypatch.setenv("WORKER_METRICS_HOST", "127.0.0.1")
    monkeypatch.setenv("WORKER_METRICS_PORT", "9191")
    reload_settings()
    (tmp_path / "counter_1.db").write_bytes(b"stale")

    prepare_worker_metrics_environment(clean=True)
    assert not (tmp_path / "counter_1.db").exists()
    assert os.environ["dramatiq_prom_db"] == str(tmp_path.resolve())
    assert os.environ["GEO_WORKER_METRICS_DIR_READY"] == "1"

    (tmp_path / "counter_2.db").write_bytes(b"new")
    prepare_worker_metrics_environment(clean=True)
    assert (tmp_path / "counter_2.db").exists()


def test_prepare_without_clean_keeps_existing_files(
    tmp_path, monkeypatch, restore_worker_env
):
    monkeypatch.setenv("WORKER_METRICS_DB_DIR", str(tmp_path))
    reload_settings()
    (tmp_path / "counter_1.db").write_bytes(b"existing")

    prepare_worker_metrics_environment(clean=False)

    assert (tmp_path / "counter_1.db").exists()


def test_stub_broker_does_not_attach_middleware(monkeypatch, restore_worker_env):
    from dramatiq.brokers.stub import StubBroker

    monkeypatch.setenv("WORKER_METRICS_ENABLED", "true")
    monkeypatch.setenv("DRAMATIQ_BROKER", "stub")
    reload_settings()
    broker = StubBroker()
    before = list(broker.middleware)

    assert attach_worker_metrics_middleware(broker) is False
    assert broker.middleware == before


def _run_worker_script(db_dir: Path, port: int) -> str:
    script = textwrap.dedent(
        """
        import time
        import dramatiq
        from dramatiq.brokers.stub import StubBroker
        from app.observability.worker_metrics import attach_worker_metrics_middleware

        broker = StubBroker()
        assert attach_worker_metrics_middleware(broker) is True
        broker.emit_after("process_boot")
        dramatiq.set_broker(broker)

        @dramatiq.actor(max_retries=1, min_backoff=1, max_backoff=1)
        def ok():
            return None

        @dramatiq.actor(max_retries=1, min_backoff=1, max_backoff=1)
        def boom():
            raise RuntimeError("boom")

        worker = dramatiq.Worker(broker, worker_threads=1)
        worker.start()
        ok.send()
        boom.send()
        time.sleep(3)

        from prometheus_client import CollectorRegistry, generate_latest
        from prometheus_client.multiprocess import MultiProcessCollector

        registry = CollectorRegistry()
        MultiProcessCollector(registry)
        print(generate_latest(registry).decode("utf-8"))
        worker.stop()
        """
    )
    env = {
        **os.environ,
        **BASE_ENV,
        "WORKER_METRICS_ENABLED": "true",
        "WORKER_METRICS_DB_DIR": str(db_dir),
        "WORKER_METRICS_HOST": "127.0.0.1",
        "WORKER_METRICS_PORT": str(port),
        "DRAMATIQ_BROKER": "redis",
        "GEO_WORKER_SERVICE_NAME": "test-worker",
    }
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def test_real_dramatiq_middleware_semantics_and_restart_isolation(
    tmp_path, restore_worker_env
):
    first = _run_worker_script(tmp_path, _free_port())
    assert 'dramatiq_messages_total{actor_name="ok",queue_name="default"} 1.0' in first
    assert 'dramatiq_messages_total{actor_name="boom",queue_name="default"} 2.0' in first
    assert 'dramatiq_message_errors_total{actor_name="boom",queue_name="default"} 2.0' in first
    assert 'dramatiq_message_retries_total{actor_name="boom",queue_name="default"} 1.0' in first
    assert 'dramatiq_message_rejects_total{actor_name="boom",queue_name="default"} 1.0' in first
    assert 'dramatiq_message_duration_milliseconds_count{actor_name="ok",queue_name="default"} 1.0' in first

    # 同一目录清理后重启：计数从零开始，不叠加旧进程残留。
    cleaned = clean_metrics_dir(tmp_path)
    assert cleaned >= 1
    second = _run_worker_script(tmp_path, _free_port())
    assert 'dramatiq_messages_total{actor_name="ok",queue_name="default"} 1.0' in second


def _broker_middleware_probe(tmp_path, *, marker: str, broker_kind: str) -> str:
    script = textwrap.dedent(
        """
        import app.worker.broker as broker_module
        names = [type(m).__name__ for m in broker_module.broker.middleware]
        print("prometheus" if "Prometheus" in names else "no-prometheus")
        """
    )
    env = {
        **os.environ,
        **BASE_ENV,
        "WORKER_METRICS_ENABLED": "true",
        "WORKER_METRICS_DB_DIR": str(tmp_path),
        "WORKER_METRICS_HOST": "127.0.0.1",
        "WORKER_METRICS_PORT": str(_free_port()),
        "DRAMATIQ_BROKER": broker_kind,
        "GEO_DRAMATIQ_WORKER": marker,
    }
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def test_broker_attaches_only_under_worker_entrypoint_marker(tmp_path):
    assert "prometheus" in _broker_middleware_probe(
        tmp_path, marker="1", broker_kind="redis"
    )
    assert "no-prometheus" in _broker_middleware_probe(
        tmp_path, marker="", broker_kind="redis"
    )
    assert "no-prometheus" in _broker_middleware_probe(
        tmp_path, marker="1", broker_kind="stub"
    )


def test_importing_api_and_broker_does_not_bind_metrics_port(tmp_path):
    port = _free_port()
    script = textwrap.dedent(
        """
        import socket
        import app.worker.broker  # noqa: F401
        import app.main  # noqa: F401
        port = int(__import__("os").environ["WORKER_METRICS_PORT"])
        sock = socket.socket()
        try:
            code = sock.connect_ex(("127.0.0.1", port))
        finally:
            sock.close()
        print("connect_ex", code)
        """
    )
    env = {
        **os.environ,
        **BASE_ENV,
        "WORKER_METRICS_ENABLED": "true",
        "WORKER_METRICS_DB_DIR": str(tmp_path),
        "WORKER_METRICS_HOST": "127.0.0.1",
        "WORKER_METRICS_PORT": str(port),
        "DRAMATIQ_BROKER": "redis",
        "METRICS_ENABLED": "false",
    }
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "connect_ex 0" not in completed.stdout

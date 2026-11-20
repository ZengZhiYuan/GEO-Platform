"""Redis 队列快照：键结构、无 KEYS/SCAN、失败不伪造零值。"""

from __future__ import annotations

import pytest

from app.observability import queue_state
from app.observability.queue_state import collect_queue_snapshot


class _Pipeline:
    def __init__(self, values):
        self.values = values
        self.calls: list[tuple[str, str]] = []

    def llen(self, key):
        self.calls.append(("llen", key))

    def zcard(self, key):
        self.calls.append(("zcard", key))

    def execute(self):
        if isinstance(self.values, Exception):
            raise self.values
        return self.values


class _Redis:
    def __init__(self, pipeline):
        self._pipeline = pipeline
        self.closed = False
        self.pipeline_transaction = None

    def pipeline(self, transaction=False):
        self.pipeline_transaction = transaction
        return self._pipeline

    def close(self):
        self.closed = True

    def keys(self, *args, **kwargs):  # pragma: no cover - 必须永不调用
        raise AssertionError("KEYS must not be used")

    def scan(self, *args, **kwargs):  # pragma: no cover - 必须永不调用
        raise AssertionError("SCAN must not be used")


def test_collects_ready_delayed_and_dead_keys(monkeypatch):
    pipeline = _Pipeline([3, 1, 0, 5, 2, 4])
    client = _Redis(pipeline)
    monkeypatch.setattr(queue_state, "_redis_client", lambda *args, **kwargs: client)

    snapshot = collect_queue_snapshot(
        "redis://example/0",
        broker="redis",
        namespace="dramatiq",
        queues=("collection", "analysis"),
    )

    assert snapshot.available is True
    assert snapshot.queues == {
        "collection": {"ready": 3, "delayed": 1, "dead": 0},
        "analysis": {"ready": 5, "delayed": 2, "dead": 4},
    }
    assert pipeline.calls == [
        ("llen", "dramatiq:collection"),
        ("llen", "dramatiq:collection.DQ"),
        ("zcard", "dramatiq:collection.XQ"),
        ("llen", "dramatiq:analysis"),
        ("llen", "dramatiq:analysis.DQ"),
        ("zcard", "dramatiq:analysis.XQ"),
    ]
    assert client.pipeline_transaction is False
    assert client.closed is True


def test_stub_broker_skips_redis(monkeypatch):
    def _fail(*args, **kwargs):  # pragma: no cover
        raise AssertionError("Redis must not be opened for stub broker")

    monkeypatch.setattr(queue_state, "_redis_client", _fail)
    snapshot = collect_queue_snapshot(
        "redis://example/0",
        broker="stub",
        namespace="dramatiq",
        queues=("collection",),
    )
    assert snapshot.available is False
    assert "stub" in (snapshot.reason or "")


def test_redis_error_propagates_and_client_is_closed(monkeypatch):
    pipeline = _Pipeline(RuntimeError("redis down"))
    client = _Redis(pipeline)
    monkeypatch.setattr(queue_state, "_redis_client", lambda *args, **kwargs: client)

    with pytest.raises(RuntimeError, match="redis down"):
        collect_queue_snapshot(
            "redis://example/0",
            broker="redis",
            namespace="dramatiq",
            queues=("collection",),
        )
    assert client.closed is True


def test_unexpected_pipeline_result_is_rejected(monkeypatch):
    client = _Redis(_Pipeline([1, 2]))
    monkeypatch.setattr(queue_state, "_redis_client", lambda *args, **kwargs: client)

    with pytest.raises(RuntimeError, match="unexpected Redis pipeline result"):
        collect_queue_snapshot(
            "redis://example/0",
            broker="redis",
            namespace="dramatiq",
            queues=("collection",),
        )

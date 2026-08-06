"""gather_bounded 受控并发执行器测试：并发上限、输入顺序、异常传播。"""

import asyncio

import pytest

from app.geo_monitoring.agents.concurrency import gather_bounded


class _ActiveWorker:
    """记录并发峰值的工作器：进入递增、退出递减。"""

    def __init__(self, *, delay_ticks: int = 1):
        self.delay_ticks = delay_ticks
        self.active_calls = 0
        self.max_active_calls = 0

    async def __call__(self, item: int) -> str:
        self.active_calls += 1
        self.max_active_calls = max(self.max_active_calls, self.active_calls)
        try:
            for _ in range(self.delay_ticks):
                await asyncio.sleep(0)
            return f"ok-{item}"
        finally:
            self.active_calls -= 1


def test_gather_bounded_runs_workers_concurrently_within_limit():
    worker = _ActiveWorker(delay_ticks=4)
    items = list(range(16))

    results = asyncio.run(gather_bounded(items, worker, limit=4))

    assert worker.max_active_calls == 4
    assert worker.active_calls == 0
    assert results == [f"ok-{item}" for item in items]


def test_gather_bounded_returns_results_in_input_order():
    worker = _ActiveWorker(delay_ticks=2)

    results = asyncio.run(gather_bounded(list(range(32)), worker, limit=4))

    assert results == [f"ok-{item}" for item in range(32)]


def test_gather_bounded_limit_one_runs_serially():
    worker = _ActiveWorker(delay_ticks=2)

    results = asyncio.run(gather_bounded(list(range(8)), worker, limit=1))

    assert worker.max_active_calls == 1
    assert results == [f"ok-{item}" for item in range(8)]


def test_gather_bounded_rejects_non_positive_limit():
    worker = _ActiveWorker()

    for bad_limit in (0, -1):
        with pytest.raises(ValueError, match="limit"):
            asyncio.run(gather_bounded([1, 2], worker, limit=bad_limit))


def test_gather_bounded_propagates_worker_exceptions():
    async def boom(item: int) -> str:
        if item == 3:
            raise RuntimeError("worker-boom")
        await asyncio.sleep(0)
        return f"ok-{item}"

    with pytest.raises(RuntimeError, match="worker-boom"):
        asyncio.run(gather_bounded(list(range(4)), boom, limit=2))


def test_gather_bounded_empty_items_returns_empty_list():
    results = asyncio.run(gather_bounded([], _ActiveWorker(), limit=4))
    assert results == []

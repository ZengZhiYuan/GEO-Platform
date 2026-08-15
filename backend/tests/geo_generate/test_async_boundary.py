"""同步边界适配器（run_async_from_sync）单测。

覆盖：无运行中事件循环的线程中执行一次并返回结果；
运行中事件循环内调用时拒绝，且不创建 coroutine（operation 不执行）。
"""

from __future__ import annotations

import pytest

from app.geo_generate.services.async_boundary import run_async_from_sync


def test_run_async_from_sync_executes_once_and_returns_result() -> None:
    calls: list[str] = []

    async def operation() -> str:
        calls.append("run")
        return "done"

    result = run_async_from_sync(operation)

    assert result == "done"
    assert calls == ["run"]


@pytest.mark.anyio
async def test_run_async_from_sync_rejects_running_loop_before_creating_operation() -> None:
    """loop 内调用必须抛 RuntimeError，且 operation 尚未被调用（无泄漏 coroutine）。"""
    called = False

    async def operation() -> str:
        nonlocal called
        called = True
        return "never"

    with pytest.raises(RuntimeError, match="异步调用方必须 await"):
        run_async_from_sync(operation)

    assert called is False

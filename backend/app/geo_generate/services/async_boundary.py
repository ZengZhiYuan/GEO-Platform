"""同步边界适配器：同步 FastAPI 路由 / Dramatiq Actor / CLI 进入异步核心的唯一入口。

只允许同步入口调用；async 服务必须直接 await。运行中事件循环内调用会抛错，
防止嵌套 ``asyncio.run`` 与未 await 的 coroutine 泄漏。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


def run_async_from_sync(operation: Callable[[], Awaitable[T]]) -> T:
    """在无运行中事件循环的线程中执行异步 operation 并返回结果。

    必须先检查 loop 再创建 coroutine：存在运行中的事件循环时抛
    ``RuntimeError``，避免生成未 await 的 coroutine。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(operation())
    raise RuntimeError("检测到运行中的事件循环；异步调用方必须 await")

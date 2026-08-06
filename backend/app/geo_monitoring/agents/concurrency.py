"""分析 Agent 受控并发执行器。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


async def gather_bounded(
    items: Iterable[T],
    worker: Callable[[T], Awaitable[R]],
    *,
    limit: int,
) -> list[R]:
    """以 ``limit`` 上限并发执行 ``worker``，结果按输入顺序合并。

    - 并发协程不共享任何有状态资源，仅接收物化后的 ``items``；
    - worker 抛出的异常原样向上传播，不伪造成功；
    - 完成后按输入顺序返回全部结果。
    """
    if limit <= 0:
        raise ValueError("limit must be a positive integer")
    semaphore = asyncio.Semaphore(limit)

    async def run_one(item: T) -> R:
        async with semaphore:
            return await worker(item)

    return await asyncio.gather(*(run_one(item) for item in items))

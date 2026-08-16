"""生成域统一 LLM transport retry helper。

只处理现有 ``GenerateLlmError.retryable=True`` 的错误（timeout / connection / 429 / 5xx）；
4xx、空响应、parse_error 等非 retryable 错误不做 transport retry。
重试基础等待秒数固定为 2，指数退避：第二次请求前等待 2 秒，第三次请求前等待 4 秒。
不新增 retry delay 配置项；调用方通过 ``max_attempts`` 控制请求预算。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.geo_generate.services.llm import GenerateLlmError

T = TypeVar("T")


async def run_llm_with_transport_retry(
    operation: Callable[[], Awaitable[T]] | Callable[[], T],
    *,
    max_attempts: int,
    base_delay_seconds: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """在 ``max_attempts`` 次实际请求预算内执行 LLM 调用并按指数退避重试。

    - 同步与异步 operation 均支持：调用后按返回值是否为 awaitable 统一 await。
    - retryable 的 ``GenerateLlmError`` 在预算内重试；非 retryable 错误与
      无关异常立即抛出，不重试。
    - 超过预算抛最后一次异常。
    """
    for attempt in range(1, max_attempts + 1):
        try:
            result = operation()
            if inspect.isawaitable(result):
                result = await result
            return result
        except GenerateLlmError as exc:
            if not exc.retryable or attempt >= max_attempts:
                raise
            # 第 attempt 次请求失败后，下一次请求前等待 base * 2**(attempt-1)
            await sleep(base_delay_seconds * (2 ** (attempt - 1)))

"""生成域统一 LLM transport retry helper 单测。

覆盖：retryable 错误按指数退避重试到成功；非 retryable 错误不重试；
超过请求预算抛最后一次异常；同步与异步 operation 均受支持。
"""

from __future__ import annotations

import pytest

from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry


def _retryable(message: str = "llm timeout") -> GenerateLlmError:
    return GenerateLlmError(message, retryable=True, code="timeout")


def _non_retryable(message: str = "bad request") -> GenerateLlmError:
    return GenerateLlmError(message, retryable=False, code="request_error")


class _SleepRecorder:
    """记录 sleep 收到的每次延迟秒数，不真正等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.mark.anyio
async def test_retries_retryable_error_until_success() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _retryable()
        return "ok"

    result = await run_llm_with_transport_retry(
        operation, max_attempts=3, sleep=sleep
    )

    assert result == "ok"
    assert attempts == 2
    assert sleep.calls == [2.0]


@pytest.mark.anyio
async def test_sleep_uses_exponential_backoff_for_two_retries() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise _retryable()
        return "ok"

    result = await run_llm_with_transport_retry(
        operation, max_attempts=3, sleep=sleep
    )

    assert result == "ok"
    assert attempts == 3
    assert sleep.calls == [2.0, 4.0]


@pytest.mark.anyio
async def test_non_retryable_error_is_not_retried() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        raise _non_retryable()

    with pytest.raises(GenerateLlmError) as exc_info:
        await run_llm_with_transport_retry(
            operation, max_attempts=3, sleep=sleep
        )

    assert exc_info.value.code == "request_error"
    assert attempts == 1
    assert sleep.calls == []


@pytest.mark.anyio
async def test_raises_last_error_when_attempts_exhausted() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        raise _retryable(f"timeout-{attempts}")

    with pytest.raises(GenerateLlmError, match="timeout-3"):
        await run_llm_with_transport_retry(
            operation, max_attempts=3, sleep=sleep
        )

    assert attempts == 3
    assert sleep.calls == [2.0, 4.0]


@pytest.mark.anyio
async def test_max_attempts_one_never_sleeps() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        raise _retryable("timeout")

    with pytest.raises(GenerateLlmError, match="timeout"):
        await run_llm_with_transport_retry(
            operation, max_attempts=1, sleep=sleep
        )

    assert attempts == 1
    assert sleep.calls == []


@pytest.mark.anyio
async def test_supports_sync_operation() -> None:
    sleep = _SleepRecorder()

    result = await run_llm_with_transport_retry(
        lambda: "sync-result", max_attempts=3, sleep=sleep
    )

    assert result == "sync-result"
    assert sleep.calls == []


@pytest.mark.anyio
async def test_supports_sync_operation_retryable_error_then_success() -> None:
    """sync operation 首轮抛 retryable 错误，第二轮成功后返回并按退避 sleep。

    该分支依赖 helper 对 sync 返回值逐轮 awaitable 判定；一旦改为只 await
    首轮或误判 sync 结果，此用例会立即失败。
    """
    sleep = _SleepRecorder()
    attempts = 0

    def operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _retryable()
        return "ok"

    result = await run_llm_with_transport_retry(
        operation, max_attempts=3, sleep=sleep
    )

    assert result == "ok"
    assert attempts == 2
    assert sleep.calls == [2.0]


@pytest.mark.anyio
async def test_unrelated_exception_propagates_without_retry() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await run_llm_with_transport_retry(
            operation, max_attempts=3, sleep=sleep
        )

    assert attempts == 1
    assert sleep.calls == []


@pytest.mark.anyio
async def test_respects_custom_base_delay() -> None:
    sleep = _SleepRecorder()
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise _retryable()
        return "ok"

    await run_llm_with_transport_retry(
        operation,
        max_attempts=3,
        base_delay_seconds=0.5,
        sleep=sleep,
    )

    assert sleep.calls == [0.5, 1.0]

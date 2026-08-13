"""进程级 Chromium 单例：跨 combo 复用同一 PlaywrightRuntime 与 event loop。

``aclose()`` 与 loop.close() 只在进程退出（atexit）调用，不得由单条 task 关闭。
禁止使用 ``asyncio.run``：它会关闭 loop，使 ``_browser`` / ``Lock`` / ``Semaphore``
无法跨 combo 复用（D10）。

``threading.Lock`` 只防止同进程多线程重复初始化；D10 要求
``skeleton_task`` Worker ``threads=1``，实际竞争窗口只在首次调用。
"""

from __future__ import annotations

import atexit
import asyncio
import logging
import threading
from collections.abc import Coroutine
from typing import Any, TypeVar

from app.geo_generate.skeleton.agents.playwright_runtime import PlaywrightRuntime

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_runtime_lock = threading.Lock()
_runtime: PlaywrightRuntime | None = None
_loop: asyncio.AbstractEventLoop | None = None


def _build_runtime(settings: Any) -> PlaywrightRuntime:
    executable = (
        getattr(settings, "GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH", "") or ""
    ).strip() or None
    return PlaywrightRuntime(
        timeout_seconds=float(
            getattr(settings, "GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS", 30)
        ),
        concurrency=int(
            getattr(settings, "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY", 3)
        ),
        executable_path=executable,
        max_html_bytes=int(
            getattr(settings, "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES", 2_000_000)
        ),
    )


def get_process_event_loop() -> asyncio.AbstractEventLoop:
    """进程内惰性单例 event loop：创建后直到 atexit 才 close。"""
    global _loop
    if _loop is not None and not _loop.is_closed():
        return _loop
    with _runtime_lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
    return _loop


def run_on_process_loop(coro: Coroutine[Any, Any, _T]) -> _T:
    """在进程级 loop 上跑完协程；不 close loop。"""
    loop = get_process_event_loop()
    asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


def get_process_playwright_runtime(settings: Any | None = None) -> PlaywrightRuntime:
    """进程内惰性单例：首次调用创建，之后跨调用复用同一 Chromium。"""
    global _runtime
    if _runtime is not None:
        return _runtime
    loop = get_process_event_loop()
    asyncio.set_event_loop(loop)
    with _runtime_lock:
        if _runtime is None:
            from app.core.config import get_settings

            cfg = settings if settings is not None else get_settings()
            _runtime = _build_runtime(cfg)
    return _runtime


def reset_process_playwright_runtime_for_tests() -> None:
    """仅测试用：清空模块级 runtime 单例；保留进程 loop。"""
    global _runtime
    _runtime = None


def _aclose_process_runtime() -> None:
    """进程退出时关闭 Chromium 与 loop；单条 task 不得调用。"""
    global _runtime, _loop
    runtime = _runtime
    loop = _loop
    _runtime = None
    try:
        if runtime is not None and loop is not None and not loop.is_closed():
            asyncio.set_event_loop(loop)
            loop.run_until_complete(runtime.aclose())
    except Exception:
        logger.exception("[骨架分析] 进程退出关闭 Chromium 失败")
    finally:
        if loop is not None and not loop.is_closed():
            loop.close()
        _loop = None


atexit.register(_aclose_process_runtime)

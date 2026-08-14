"""骨架 Agent 组合级中文运维日志表征测试（占位阶段）。

ReAct 组合路径已移除（Task 9 两阶段无工具 synthesize 接线），
``analyze_combo`` 为抛 ``NotImplementedError`` 的兼容占位；本文件改写为
验证占位行为，Task 9 重写时按新实现恢复日志断言。
"""

from __future__ import annotations

import asyncio

import pytest

from tests.geo_generate.skeleton.test_skeleton_agent import URL_A, combo
from app.geo_generate.agents.skeleton_agent import analyze_combo


def test_analyze_combo_placeholder_raises_not_implemented() -> None:
    with pytest.raises(NotImplementedError):
        asyncio.run(
            analyze_combo(
                combo=combo(URL_A),
                model=object(),
                fetcher=object(),
                max_steps=1,
                run_id=123,
            )
        )

"""骨架 Agent 组合级中文运维日志表征测试。"""

from __future__ import annotations

import asyncio
import logging

from tests.geo_generate.skeleton.test_skeleton_agent import (
    CountingFetcher,
    FakeGraph,
    URL_A,
    combo,
    graph_result,
)
from app.geo_generate.skeleton.agents.skeleton_agent import analyze_combo


def test_analyze_combo_logs_budget_exhausted(caplog):
    graph = FakeGraph(
        [
            graph_result(
                markdown=None,
                tool_urls=[URL_A],
                consume_steps=2,
            )
        ]
    )

    with caplog.at_level(logging.INFO):
        result = asyncio.run(
            analyze_combo(
                combo=combo(URL_A),
                model=object(),
                fetcher=CountingFetcher(),
                max_steps=1,
                graph_factory=graph,
                run_id=123,
            )
        )

    assert result.status == "skipped"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[骨架Agent] 组合开始" in joined
    assert "run_id=123" in joined
    assert "[骨架Agent] 步骤预算耗尽" in joined or "[骨架Agent] 组合结束" in joined
    assert "status=skipped" in joined or "步骤预算耗尽" in joined

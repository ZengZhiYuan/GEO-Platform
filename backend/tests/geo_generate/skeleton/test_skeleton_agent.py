"""LangGraph 骨架 Agent：续跑、步数预算与 Markdown 终稿抽取（无真实 LLM/网络）。"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.geo_generate.skeleton.agents.fetch_tool import (
    FetchLedger,
    FetchOutcome,
    build_fetch_tool,
)
from app.geo_generate.skeleton.agents.skeleton_agent import (
    AgentStepBudget,
    AgentStepBudgetExceeded,
    ComboInput,
    ComboUrlInput,
    analyze_combo,
)
from app.geo_generate.skeleton.prompts import (
    SKELETON_PROMPT_VERSION,
    build_skeleton_invalid_output_prompt,
    build_skeleton_missing_urls_prompt,
    build_skeleton_system_prompt,
    build_skeleton_user_prompt,
)
from app.geo_generate.skeleton.article_types import get_skeleton_article_type

URL_A = "https://example.com/a"
URL_B = "https://example.com/b"

MD_OK = "# 骨架分析\n\n- 共同特征：示例\n"


def combo(*urls: str) -> ComboInput:
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    return ComboInput(
        normalized_domain="example.com",
        site_name="示例站",
        article_type=article_type,
        urls=[
            ComboUrlInput(
                url=url,
                title=f"标题-{url.rsplit('/', 1)[-1]}",
                citation_count=1,
                ai_platform_counts={"deepseek": 1},
                quoted_texts=["被引片段"],
            )
            for url in urls
        ],
    )


class CountingFetcher:
    def __init__(self, outcomes: dict[str, FetchOutcome] | None = None) -> None:
        self.network_calls = 0
        self._outcomes = outcomes or {}

    async def fetch_once(self, url: str) -> FetchOutcome:
        self.network_calls += 1
        if url in self._outcomes:
            return self._outcomes[url]
        return FetchOutcome.success(url=url, method="trafilatura", text=f"body-{url}")


def failure(url: str) -> FetchOutcome:
    return FetchOutcome.failure(url=url, primary_error="extract_failed")


def graph_result(
    *,
    markdown: str | None,
    tool_urls: list[str],
    consume_steps: int = 1,
    consume_after_tools: int = 0,
) -> dict[str, Any]:
    return {
        "markdown": markdown,
        "tool_urls": tool_urls,
        "consume_steps": consume_steps,
        "consume_after_tools": consume_after_tools,
    }


class FakeGraph:
    """可同时作为 graph_factory：绑定 tools 后返回自身。"""

    def __init__(self, scripted: list[dict[str, Any]], *, max_invocations: int = 20) -> None:
        self._scripted = list(scripted)
        self.invocations = 0
        self.max_invocations = max_invocations
        self.input_messages: list[list[Any]] = []
        self._tools: list[Any] = []
        self.kwargs: dict[str, Any] = {}

    def __call__(self, **kwargs: Any) -> FakeGraph:
        self.kwargs = dict(kwargs)
        self._tools = list(kwargs.get("tools") or [])
        return self

    async def ainvoke(self, state: dict[str, Any], config: dict[str, Any] | None = None):
        self.invocations += 1
        if self.invocations > self.max_invocations:
            raise RuntimeError("FakeGraph exceeded max_invocations (likely budget not raised)")
        messages = list(state.get("messages") or [])
        self.input_messages.append(messages)

        config = config or {}
        callbacks = list((config.get("callbacks") or []))
        if self._scripted:
            step = self._scripted.pop(0)
        else:
            step = {"markdown": None, "tool_urls": [], "consume_steps": 1}

        async def _fire_model_starts(n: int) -> None:
            for _ in range(n):
                for cb in callbacks:
                    # 模拟 LangChain CallbackManager：仅 raise_error=True 时向外抛
                    try:
                        await cb.on_chat_model_start({}, [[]], run_id=uuid4())
                    except Exception:
                        if getattr(cb, "raise_error", False):
                            raise
                        # raise_error=False 时吞掉，与真实 CallbackManager 一致

        await _fire_model_starts(int(step.get("consume_steps") or 1))

        tool = self._tools[0] if self._tools else None
        out_messages = list(messages)
        for url in step.get("tool_urls") or []:
            tool_call_id = f"call-{self.invocations}-{url}"
            out_messages.append(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "fetch_url",
                            "args": {"url": url},
                            "id": tool_call_id,
                            "type": "tool_call",
                        }
                    ],
                )
            )
            assert tool is not None, "FakeGraph 需要绑定 fetch_url tool"
            payload = await tool.ainvoke({"url": url})
            out_messages.append(
                ToolMessage(content=payload, tool_call_id=tool_call_id, name="fetch_url")
            )

        await _fire_model_starts(int(step.get("consume_after_tools") or 0))

        if "markdown" in step:
            out_messages.append(AIMessage(content=step.get("markdown") or ""))
        return {"messages": out_messages}


fake_chat_model = object()


def test_analyze_combo_succeeds_with_markdown_from_last_ai_message() -> None:
    async def _run() -> None:
        graph = FakeGraph(
            [graph_result(markdown=MD_OK, tool_urls=[URL_A, URL_B])]
        )
        result = await analyze_combo(
            combo=combo(URL_A, URL_B),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=10,
            graph_factory=graph,
        )
        assert "response_format" not in graph.kwargs
        assert result.status == "succeeded"
        assert result.markdown and result.markdown.startswith("#")
        assert result.fetch_summary.attempted == 2

    asyncio.run(_run())


def test_empty_markdown_retries_once_then_invalid_output() -> None:
    async def _run() -> None:
        graph = FakeGraph(
            [
                graph_result(markdown="", tool_urls=[URL_A], consume_steps=1),
                graph_result(markdown="", tool_urls=[], consume_steps=1),
            ]
        )
        result = await analyze_combo(
            combo=combo(URL_A),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=10,
            graph_factory=graph,
        )
        assert result.status == "skipped"
        assert result.skip_reason == "invalid_output"
        assert result.markdown is None
        assert graph.invocations == 2

    asyncio.run(_run())


def test_empty_markdown_recovers_on_correction() -> None:
    async def _run() -> None:
        graph = FakeGraph(
            [
                graph_result(markdown="", tool_urls=[URL_A], consume_steps=1),
                graph_result(markdown=MD_OK, tool_urls=[], consume_steps=1),
            ]
        )
        result = await analyze_combo(
            combo=combo(URL_A),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=10,
            graph_factory=graph,
        )
        assert result.status == "succeeded"
        assert result.markdown == MD_OK.strip()
        assert graph.invocations == 2

    asyncio.run(_run())


def test_agent_continues_until_every_url_attempted() -> None:
    async def _run() -> None:
        graph = FakeGraph(
            [
                graph_result(markdown=MD_OK, tool_urls=[URL_A]),
                graph_result(markdown=MD_OK, tool_urls=[URL_B]),
            ]
        )
        result = await analyze_combo(
            combo=combo(URL_A, URL_B),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=10,
            graph_factory=graph,
        )
        assert graph.invocations == 2
        last = graph.input_messages[1][-1]
        content = last.content if hasattr(last, "content") else last[1]
        assert URL_B in content
        assert result.status == "succeeded"
        assert result.fetch_summary.attempted == 2

    asyncio.run(_run())


def test_all_urls_failed_skips_combo() -> None:
    async def _run() -> None:
        result = await run_scripted_combo(
            urls=[URL_A, URL_B],
            outcomes={URL_A: failure(URL_A), URL_B: failure(URL_B)},
            tool_rounds=[[URL_A, URL_B]],
        )
        assert result.status == "skipped"
        assert result.skip_reason == "all_urls_fetch_failed"

    asyncio.run(_run())


def test_step_budget_with_missing_urls_skips_combo() -> None:
    async def _run() -> None:
        result = await run_noncompliant_agent(max_steps=2)
        assert result.status == "skipped"
        assert result.skip_reason == "incomplete_fetch_attempts"

    asyncio.run(_run())


def test_step_budget_mid_invoke_raise_error_prevents_fake_success() -> None:
    """max_steps=1 且单轮 consume_steps=2：raise_error=True 必须跳过；False 会假绿成功。"""

    async def _run() -> None:
        scripted = [
            graph_result(
                markdown=MD_OK,
                tool_urls=[URL_A],
                consume_steps=2,
            )
        ]

        assert AgentStepBudget(max_steps=1).raise_error is True
        result = await analyze_combo(
            combo=combo(URL_A),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=1,
            graph_factory=FakeGraph(list(scripted)),
        )
        assert result.status == "skipped"
        assert result.status != "succeeded"
        assert result.skip_reason == "incomplete_fetch_attempts"

        soft = AgentStepBudget(max_steps=1)
        soft.raise_error = False
        ledger = FetchLedger({URL_A})
        tool = build_fetch_tool(ledger=ledger, fetcher=CountingFetcher())
        bound = FakeGraph(list(scripted))(tools=[tool])
        out = await bound.ainvoke(
            {"messages": [("user", "x")]},
            config={"callbacks": [soft]},
        )
        assert any(
            isinstance(m, AIMessage) and (m.content or "").strip()
            for m in out["messages"]
        )
        assert ledger.summary().succeeded == 1

        soft_factory = FakeGraph(list(scripted))

        class SoftBudget(AgentStepBudget):
            raise_error = False

            def __init__(self, *, max_steps: int) -> None:
                super().__init__(max_steps=max_steps)
                self.raise_error = False

        import app.geo_generate.skeleton.agents.skeleton_agent as agent_mod

        original = agent_mod.AgentStepBudget
        agent_mod.AgentStepBudget = SoftBudget
        try:
            fake_green = await analyze_combo(
                combo=combo(URL_A),
                model=fake_chat_model,
                fetcher=CountingFetcher(),
                max_steps=1,
                graph_factory=soft_factory,
            )
        finally:
            agent_mod.AgentStepBudget = original
        assert fake_green.status == "succeeded"

    asyncio.run(_run())


def test_step_budget_exceeded_all_failed_is_all_urls_fetch_failed() -> None:
    """超步且全部 URL 已尝试、succeeded==0 → all_urls_fetch_failed。"""

    async def _run() -> None:
        graph = FakeGraph(
            [
                graph_result(
                    markdown=MD_OK,
                    tool_urls=[URL_A],
                    consume_steps=1,
                    consume_after_tools=1,
                ),
            ]
        )
        result = await analyze_combo(
            combo=combo(URL_A),
            model=fake_chat_model,
            fetcher=CountingFetcher({URL_A: failure(URL_A)}),
            max_steps=1,
            graph_factory=graph,
        )
        assert result.status == "skipped"
        assert result.skip_reason == "all_urls_fetch_failed"

    asyncio.run(_run())


def test_step_budget_exhausted_with_successes_is_agent_error() -> None:
    async def _run() -> None:
        # 全部已尝试且有成功，但步数耗尽以致无法完成 Markdown 终稿 → agent_error
        graph = FakeGraph(
            [
                graph_result(markdown=None, tool_urls=[URL_A], consume_steps=1),
            ]
        )
        result = await analyze_combo(
            combo=combo(URL_A),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=1,
            graph_factory=graph,
        )
        assert result.status == "skipped"
        assert result.skip_reason is not None
        assert result.skip_reason.startswith("agent_error:")
        assert "invalid_output" not in result.skip_reason

    asyncio.run(_run())


def test_invalid_output_after_correction_with_remaining_steps() -> None:
    async def _run() -> None:
        graph = FakeGraph(
            [
                graph_result(markdown=None, tool_urls=[URL_A], consume_steps=1),
                graph_result(markdown=None, tool_urls=[], consume_steps=1),
            ]
        )
        result = await analyze_combo(
            combo=combo(URL_A),
            model=fake_chat_model,
            fetcher=CountingFetcher(),
            max_steps=10,
            graph_factory=graph,
        )
        assert result.status == "skipped"
        assert result.skip_reason == "invalid_output"

    asyncio.run(_run())


def test_duplicate_tool_call_uses_fetch_ledger_cache() -> None:
    async def _run() -> None:
        result, network_calls = await run_agent_calling_same_url_twice()
        assert network_calls == 1
        assert result.fetch_summary.attempted == 1

    asyncio.run(_run())


def test_agent_uses_langgraph_without_direct_sdk_dependency() -> None:
    source = (
        Path(__file__).resolve().parents[3]
            / "app"
            / "geo_generate"
            / "skeleton"
            / "agents"
            / "skeleton_agent.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    assert "langgraph.prebuilt" in imported_modules
    assert "langchain_openai" in imported_modules
    assert "openai" not in imported_modules


def test_system_prompt_aligns_spec_geo_constraints() -> None:
    assert SKELETON_PROMPT_VERSION == 4
    prompt = build_skeleton_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="攻略类",
    )
    assert "GEO（Generative Engine Optimization" in prompt
    assert "每一条 URL 至少调用一次 fetch_url" in prompt
    assert "不得使用失败 URL 的内容" in prompt
    assert "不可信数据" in prompt
    assert "已证明的因果关系" in prompt
    assert "示例站" in prompt and "攻略类" in prompt


def test_system_prompt_requires_exact_whitelist_url_and_not_allowed_handling() -> None:
    prompt = build_skeleton_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="攻略类",
    )
    assert "完全一致" in prompt
    assert "not_allowed" in prompt
    assert "域名首页" in prompt
    assert "反复调用" in prompt
    assert "同一域名" in prompt
    assert "不得继续对该域名重复调用" in prompt


def test_user_prompt_requires_exact_url_copy() -> None:
    text = build_skeleton_user_prompt(combo(URL_A, URL_B))
    assert URL_A in text and URL_B in text
    assert "原样复制" in text
    assert "完整字符串" in text
    assert "同一域名" in text
    assert "不得重复调用重试" in text


def test_missing_urls_prompt_forbids_url_rewrite_and_not_allowed_retry() -> None:
    text = build_skeleton_missing_urls_prompt([URL_A, URL_B])
    assert URL_A in text and URL_B in text
    assert "完全一致" in text
    assert "域名首页" in text
    assert "not_allowed" in text
    assert "不要重复错误调用" in text
    assert "同一域名" in text
    assert "不得再对该域名重复调用重试" in text


def test_system_prompt_asks_for_markdown_not_json() -> None:
    text = build_skeleton_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="攻略",
    )
    assert "Markdown" in text or "markdown" in text.lower()
    assert '"skeleton"' not in text
    assert "response_format" not in text


def test_invalid_output_prompt_asks_markdown_only() -> None:
    text = build_skeleton_invalid_output_prompt()
    assert "Markdown" in text or "markdown" in text.lower()
    assert "JSON" in text or "json" in text.lower()


def test_step_budget_accumulates_across_continues() -> None:
    async def _run() -> None:
        budget = AgentStepBudget(max_steps=3)
        assert budget.raise_error is True
        await budget.on_chat_model_start({}, [[]], run_id=uuid4())
        await budget.on_chat_model_start({}, [[]], run_id=uuid4())
        assert budget.used == 2
        assert budget.remaining == 1
        await budget.on_chat_model_start({}, [[]], run_id=uuid4())
        with pytest.raises(AgentStepBudgetExceeded):
            await budget.on_chat_model_start({}, [[]], run_id=uuid4())

    asyncio.run(_run())


async def run_scripted_combo(
    *,
    urls: list[str],
    outcomes: dict[str, FetchOutcome],
    tool_rounds: list[list[str]],
):
    graph = FakeGraph(
        [
            graph_result(markdown=MD_OK, tool_urls=round_urls)
            for round_urls in tool_rounds
        ]
    )
    return await analyze_combo(
        combo=combo(*urls),
        model=fake_chat_model,
        fetcher=CountingFetcher(outcomes),
        max_steps=10,
        graph_factory=graph,
    )


async def run_noncompliant_agent(*, max_steps: int):
    # 首轮只抓 A；续跑耗尽预算且 B 仍未尝试
    graph = FakeGraph(
        [
            graph_result(markdown=MD_OK, tool_urls=[URL_A], consume_steps=1),
            graph_result(markdown=MD_OK, tool_urls=[], consume_steps=1),
        ]
    )
    return await analyze_combo(
        combo=combo(URL_A, URL_B),
        model=fake_chat_model,
        fetcher=CountingFetcher(),
        max_steps=max_steps,
        graph_factory=graph,
    )


async def run_agent_calling_same_url_twice():
    fetcher = CountingFetcher()
    graph = FakeGraph(
        [
            graph_result(
                markdown=MD_OK,
                tool_urls=[URL_A, URL_A],
            )
        ]
    )
    result = await analyze_combo(
        combo=combo(URL_A),
        model=fake_chat_model,
        fetcher=fetcher,
        max_steps=10,
        graph_factory=graph,
    )
    return result, fetcher.network_calls

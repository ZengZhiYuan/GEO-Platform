"""骨架 Agent 模块：数据结构与兼容占位（ReAct 路径已移除，Task 9 将整体重写）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.geo_generate.agents.skeleton_agent import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
    analyze_combo,
)
from app.geo_generate.services.prompts import (
    SKELETON_PROMPT_VERSION,
    build_skeleton_invalid_output_prompt,
    build_skeleton_system_prompt,
)
from app.geo_generate.article_types import get_skeleton_article_type

URL_A = "https://example.com/a"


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


def test_analyze_combo_placeholder_raises_not_implemented() -> None:
    """ReAct 组合路径已移除；Task 9 两阶段 synthesize 接线前调用必须显式失败。"""

    async def _run() -> None:
        with pytest.raises(NotImplementedError):
            await analyze_combo(
                combo=combo(URL_A),
                model=object(),
                fetcher=object(),
                max_steps=1,
            )

    asyncio.run(_run())


def test_combo_input_dataclass_fields() -> None:
    c = combo(URL_A)
    assert c.normalized_domain == "example.com"
    assert c.site_name == "示例站"
    assert len(c.urls) == 1
    url_item = c.urls[0]
    assert url_item.url == URL_A
    assert url_item.citation_count == 1
    assert url_item.ai_platform_counts == {"deepseek": 1}
    assert url_item.quoted_texts == ["被引片段"]


def test_fetch_summary_dataclass_fields() -> None:
    summary = FetchSummary(
        total=2,
        attempted=2,
        succeeded=1,
        skipped=1,
        method_counts={"trafilatura": 1},
    )
    assert summary.total == 2
    assert summary.attempted == 2
    assert summary.succeeded == 1
    assert summary.skipped == 1
    assert summary.method_counts == {"trafilatura": 1}


def test_combo_result_statuses() -> None:
    skipped = ComboResult(
        status="skipped",
        skip_reason="all_urls_fetch_failed",
        markdown=None,
        fetch_summary=FetchSummary(
            total=1,
            attempted=0,
            succeeded=0,
            skipped=1,
            method_counts={},
        ),
    )
    assert skipped.status == "skipped"
    assert skipped.skip_reason == "all_urls_fetch_failed"
    assert skipped.markdown is None


def test_agent_source_has_no_langchain_tool_path() -> None:
    source = (
        Path(__file__).resolve().parents[3]
        / "app"
        / "geo_generate"
        / "agents"
        / "skeleton_agent.py"
    ).read_text(encoding="utf-8")
    assert "langchain_core.tools" not in source
    assert "build_fetch_tool" not in source
    assert "langgraph.prebuilt" not in source
    assert "create_react_agent" not in source


def test_fetch_tool_source_has_no_langchain_tool_path() -> None:
    source = (
        Path(__file__).resolve().parents[3]
        / "app"
        / "geo_generate"
        / "agents"
        / "fetch_tool.py"
    ).read_text(encoding="utf-8")
    assert "langchain_core.tools" not in source
    assert "build_fetch_tool" not in source


def test_system_prompt_aligns_spec_geo_constraints() -> None:
    assert SKELETON_PROMPT_VERSION == 2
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

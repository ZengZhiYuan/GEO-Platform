"""骨架组合数据结构契约（由 test_skeleton_agent 改名而来）。

覆盖：ComboInput / ComboUrlInput / FetchSummary / ComboResult 数据结构契约；
两阶段 synthesize_combo 可从 services.skeleton.synthesize 导出。
"""

from __future__ import annotations

import inspect

from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
)
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.services.skeleton.synthesize import synthesize_combo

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


def test_synthesize_combo_exported_and_async() -> None:
    assert callable(synthesize_combo)
    assert inspect.iscoroutinefunction(synthesize_combo)

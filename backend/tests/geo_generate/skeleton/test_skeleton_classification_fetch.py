"""骨架分类只读抓取公共接口。"""

from __future__ import annotations

import httpx

from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_generate.services.skeleton.citations import CitedUrl
from app.geo_generate.services.skeleton.classification_fetch import (
    FetchOptions,
    fetch_contents,
    select_fetch_headers,
)


def test_select_fetch_headers_desktop_by_default() -> None:
    headers = select_fetch_headers("https://www.example.com/article")
    assert "Macintosh" in headers["User-Agent"]


def test_select_fetch_headers_mobile_for_ctrip_trip_and_toutiao() -> None:
    for url in [
        "https://m.ctrip.com/webapp/you/community/detail?articleId=1",
        "https://you.ctrip.com/community/detail?articleId=1",
        "https://tw.trip.com/moments/detail/hangzhou-14-144866668/",
        # m.toutiao.com 对桌面 UA 302 跳 PC 端 JS 空壳；移动 UA 直取 SSR 全文
        "https://m.toutiao.com/article/7578743021614481972/",
        "https://www.toutiao.com/article/7578743021614481972/",
    ]:
        headers = select_fetch_headers(url)
        ua = headers["User-Agent"]
        assert ("iPhone" in ua or "Android" in ua), url


def test_select_fetch_headers_suffix_match_is_exact_domain_boundary() -> None:
    # notctrip.example.com 不应命中 ctrip.com 后缀
    headers = select_fetch_headers("https://notctrip.example.com/a")
    assert "Macintosh" in headers["User-Agent"]


def test_fetch_contents_returns_body_and_outcome_without_cache_session() -> None:
    """探查模式可以复用同一套抓取器，但不要求传入数据库会话。"""

    item = CitedUrl(
        url="https://example.com/article",
        normalized_url="https://example.com/article",
        title="示例文章",
        citation_count=2,
        ai_platform_counts={"platform-a": 2},
        quoted_texts=["引用片段"],
    )

    class FakeFetcher:
        async def fetch_once(
            self, url: str, *, quoted_texts: tuple[str, ...]
        ) -> FetchOutcome:
            assert url == item.url
            assert quoted_texts == tuple(item.quoted_texts)
            return FetchOutcome.success(
                url=url,
                method="httpx",
                text="正文内容",
            )

    result = fetch_contents(
        items=[item],
        fetcher_factory=lambda **_kwargs: FakeFetcher(),
        runtime=None,
        options=FetchOptions(
            timeout_seconds=1,
            max_bytes=10_000,
            max_chars=10_000,
            concurrency=1,
        ),
    )

    assert result.content_by_url == {item.url: "正文内容"}
    assert result.outcome_by_url[item.url].method == "httpx"


def test_fetch_contents_builds_client_with_selected_headers(monkeypatch) -> None:
    """按 URL 分组选择 UA：ctrip 域名用移动 UA，其余用默认桌面 UA。"""
    from app.geo_generate.services.skeleton import classification_fetch as mod

    seen: list[dict[str, str]] = []

    class FakeClient:
        def __init__(self, *, headers: dict[str, str], **_kwargs) -> None:
            seen.append(dict(headers))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(mod.httpx, "AsyncClient", FakeClient)

    items = [
        CitedUrl(
            url="https://m.ctrip.com/webapp/you/detail?articleId=1",
            normalized_url="https://m.ctrip.com/webapp/you/detail?articleId=1",
            title=None,
            citation_count=1,
            ai_platform_counts={},
            quoted_texts=[],
        ),
        CitedUrl(
            url="https://www.example.com/a",
            normalized_url="https://www.example.com/a",
            title=None,
            citation_count=1,
            ai_platform_counts={},
            quoted_texts=[],
        ),
    ]

    class FakeFetcher:
        async def fetch_once(self, url, *, quoted_texts=()):
            return FetchOutcome.success(url=url, method="httpx", text="t")

    fetch_contents(
        items=items,
        fetcher_factory=lambda **_kwargs: FakeFetcher(),
        runtime=None,
        options=FetchOptions(
            timeout_seconds=1,
            max_bytes=10_000,
            max_chars=10_000,
            concurrency=1,
        ),
    )

    mobile = [h for h in seen if "iPhone" in h.get("User-Agent", "") or "Android" in h.get("User-Agent", "")]
    desktop = [h for h in seen if "Macintosh" in h.get("User-Agent", "")]
    assert len(mobile) == 1 and len(desktop) == 1

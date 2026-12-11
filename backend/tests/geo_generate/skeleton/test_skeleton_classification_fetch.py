"""骨架分类只读抓取公共接口。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from app.core.timezone import now_store
from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_generate.models import SkeletonUrlContent
from app.geo_generate.services.skeleton.citations import (
    CitedUrl,
    load_top_source_groups,
)
from app.geo_generate.services.skeleton.classification_fetch import (
    FetchOptions,
    _cache_fetched_outcomes,
    fetch_and_cache_db_citation_contents,
    fetch_and_cache_everyinfra_contents,
    fetch_contents,
    resolve_content_source_route,
    select_fetch_headers,
)
from tests.geo_generate.skeleton.conftest import (
    WINDOW_END,
    WINDOW_START,
    _create_project,
    _seed_quoted_citations,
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


# ---------------- Stage B 三路正文获取：路由 / 数据库直供 / 外部 API ----------------

_FETCH_OPTIONS = FetchOptions(
    timeout_seconds=1,
    max_bytes=10_000,
    max_chars=10_000,
    concurrency=1,
)


def _cited(url: str) -> CitedUrl:
    return CitedUrl(
        url=url,
        normalized_url=url,
        title=None,
        citation_count=1,
        ai_platform_counts={},
        quoted_texts=[],
    )


def _contents_by_url(db, project_id: int) -> dict[str, SkeletonUrlContent]:
    db.expire_all()
    return {
        row.normalized_url: row
        for row in db.execute(
            select(SkeletonUrlContent).where(
                SkeletonUrlContent.project_id == project_id
            )
        ).scalars()
    }


@pytest.mark.parametrize(
    ("domain", "expected"),
    [
        ("xiaohongshu.com", "db_citation"),
        ("www.xiaohongshu.com", "db_citation"),
        ("WWW.XiaoHongShu.com", "db_citation"),
        ("zhuanlan.zhihu.com", "everyinfra_api"),
        ("www.zhuanlan.zhihu.com", "everyinfra_api"),
        ("zhihu.com", "everyinfra_api"),
        ("www.zhihu.com", "everyinfra_api"),
        ("iesdouyin.com", "everyinfra_api"),
        ("douyin.com", "everyinfra_api"),
        ("m.douyin.com", "everyinfra_api"),
        ("tw.trip.com", "crawler"),
        ("m.toutiao.com", "crawler"),
        ("example.com", "crawler"),
        ("", "crawler"),
        ("not a domain", "crawler"),
    ],
)
def test_resolve_content_source_route(domain, expected):
    assert resolve_content_source_route(domain) == expected


def test_fetch_and_cache_db_citation_uses_longest_non_empty_quoted_text(
    db, session_factory
):
    project = _create_project(db)
    url_a = "https://xiaohongshu.com/a"
    url_b = "https://xiaohongshu.com/b"
    _seed_quoted_citations(
        db,
        project_id=project.id,
        rows=[
            (url_a, "短片段"),
            (url_a, "  更长的正文片段  "),
            (url_a, None),
            (url_b, "   "),
            (url_b, ""),
        ],
    )

    result = fetch_and_cache_db_citation_contents(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[_cited(url_a), _cited(url_b)],
        normalized_domain="xiaohongshu.com",
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        options=_FETCH_OPTIONS,
        now=now_store(),
    )

    assert result.outcome_by_url[url_a].ok is True
    assert result.outcome_by_url[url_a].method == "db_citation"
    assert result.outcome_by_url[url_a].text == "更长的正文片段"
    assert result.outcome_by_url[url_b].ok is False
    assert result.outcome_by_url[url_b].primary_error == "empty_content"
    assert set(result.prepared_by_url) == {url_a}
    contents = _contents_by_url(db, project.id)
    assert set(contents) == {url_a}
    assert contents[url_a].fetch_method == "db_citation"
    assert contents[url_a].content == "更长的正文片段"
    assert result.prepared_by_url[url_a].content_id == contents[url_a].id


def test_fetch_and_cache_db_citation_truncates_to_max_chars(db, session_factory):
    project = _create_project(db)
    url = "https://xiaohongshu.com/long"
    _seed_quoted_citations(
        db, project_id=project.id, rows=[(url, "正" * 50)]
    )

    result = fetch_and_cache_db_citation_contents(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[_cited(url)],
        normalized_domain="xiaohongshu.com",
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        options=FetchOptions(
            timeout_seconds=1, max_bytes=10_000, max_chars=10, concurrency=1
        ),
        now=now_store(),
    )

    assert result.outcome_by_url[url].text == "正" * 10
    assert _contents_by_url(db, project.id)[url].content == "正" * 10


def test_fetch_and_cache_db_citation_excludes_brand_citations(db, session_factory):
    project = _create_project(db)
    url = "https://xiaohongshu.com/brand"
    _seed_quoted_citations(
        db,
        project_id=project.id,
        rows=[(url, "品牌导向引用正文")],
        contains_brand=True,
        prompt_code="p-brand",
        run_no="MON-FETCH-BRAND",
    )

    result = fetch_and_cache_db_citation_contents(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[_cited(url)],
        normalized_domain="xiaohongshu.com",
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        options=_FETCH_OPTIONS,
        now=now_store(),
    )

    assert result.outcome_by_url[url].primary_error == "empty_content"
    assert _contents_by_url(db, project.id) == {}


def test_fetch_and_cache_db_citation_window_missing_skips_query():
    def _must_not_open_session():  # pragma: no cover - 调用即失败
        raise AssertionError("窗口缺失时不得查询数据库")

    urls = ["https://xiaohongshu.com/a", "https://xiaohongshu.com/b"]
    result = fetch_and_cache_db_citation_contents(
        _must_not_open_session,
        project_id=1,
        run_id=1,
        items=[_cited(url) for url in urls],
        normalized_domain="xiaohongshu.com",
        window_start=None,
        window_end=None,
        options=_FETCH_OPTIONS,
        now=now_store(),
    )

    assert set(result.prepared_by_url) == set()
    for url in urls:
        outcome = result.outcome_by_url[url]
        assert outcome.ok is False
        assert outcome.primary_error == "window_missing"


class _FakeEveryInfraClient:
    def __init__(
        self,
        outcomes: dict[str, FetchOutcome],
        *,
        fail_call_index: int | None = None,
    ) -> None:
        self._outcomes = outcomes
        self._fail_call_index = fail_call_index
        self.calls: list[tuple[list[str], dict]] = []

    async def fetch_batch(self, urls, *, max_chars=None):
        index = len(self.calls)
        self.calls.append((list(urls), {"max_chars": max_chars}))
        if self._fail_call_index is not None and index == self._fail_call_index:
            raise RuntimeError("everyinfra-batch-down")
        return {
            url: self._outcomes[url]
            for url in urls
            if url in self._outcomes
        }


def test_fetch_and_cache_everyinfra_writes_success_and_keeps_failures(
    db, session_factory
):
    project = _create_project(db)
    ok_url = "https://zhuanlan.zhihu.com/p/1"
    fail_url = "https://zhuanlan.zhihu.com/p/2"
    client = _FakeEveryInfraClient(
        {
            ok_url: FetchOutcome.success(
                url=ok_url, method="everyinfra_api", text="知乎正文", title="标题"
            ),
            fail_url: FetchOutcome.failure(url=fail_url, primary_error="empty_content"),
        }
    )

    result = fetch_and_cache_everyinfra_contents(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[_cited(ok_url), _cited(fail_url)],
        client=client,
        options=_FETCH_OPTIONS,
        now=now_store(),
    )

    assert set(result.prepared_by_url) == {ok_url}
    assert result.prepared_by_url[ok_url].fetch_method == "everyinfra_api"
    assert result.outcome_by_url[fail_url].ok is False
    assert result.outcome_by_url[fail_url].primary_error == "empty_content"
    contents = _contents_by_url(db, project.id)
    assert set(contents) == {ok_url}
    assert contents[ok_url].fetch_method == "everyinfra_api"
    assert contents[ok_url].content == "知乎正文"


def test_fetch_and_cache_everyinfra_only_passes_max_chars(db, session_factory):
    """爬虫 FetchOptions 的 timeout/concurrency 不得覆盖客户端内置值。"""
    project = _create_project(db)
    url = "https://www.douyin.com/video/1"
    client = _FakeEveryInfraClient(
        {url: FetchOutcome.success(url=url, method="everyinfra_api", text="正文")}
    )

    fetch_and_cache_everyinfra_contents(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[_cited(url)],
        client=client,
        options=FetchOptions(
            timeout_seconds=20, max_bytes=10_000, max_chars=123, concurrency=1
        ),
        now=now_store(),
    )

    assert client.calls == [([url], {"max_chars": 123})]


def test_fetch_and_cache_db_citation_naive_utc_window_matches_stage_a(
    db, session_factory
):
    """naive UTC 窗口必须与 Stage A 同口径，不得按项目时区偏移 8 小时漏查。"""
    project = _create_project(db)
    # 用未排除域名验证窗口口径；db_citation 取文本函数本身与域名无关。
    url = "https://limit.example/note/boundary"
    # 引用 completed_at = 2026-07-20 12:00（UTC），窗口右边界仅在其后 2 小时。
    _seed_quoted_citations(db, project_id=project.id, rows=[(url, "边界窗口正文")])
    window_start = datetime(2026, 7, 20, 0, 0, 0)
    window_end = datetime(2026, 7, 20, 14, 0, 0)

    groups = load_top_source_groups(
        db,
        project_id=project.id,
        window_start=window_start,
        window_end=window_end,
        source_domain_whitelist=["limit.example"],
    )
    assert [cited.normalized_url for cited in groups[0].urls] == [url]

    result = fetch_and_cache_db_citation_contents(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[_cited(url)],
        normalized_domain="limit.example",
        window_start=window_start,
        window_end=window_end,
        options=_FETCH_OPTIONS,
        now=now_store(),
    )

    assert result.outcome_by_url[url].ok is True
    assert result.outcome_by_url[url].text == "边界窗口正文"


def test_fetch_and_cache_everyinfra_persists_batches_before_failure(
    db, session_factory
):
    """分批落盘：后续批次异常时，前面已拉回的付费正文必须已在缓存。"""
    project = _create_project(db)
    urls = [f"https://zhuanlan.zhihu.com/p/{index}" for index in range(45)]
    client = _FakeEveryInfraClient(
        {
            url: FetchOutcome.success(
                url=url, method="everyinfra_api", text="正文"
            )
            for url in urls
        },
        fail_call_index=1,
    )

    with pytest.raises(RuntimeError):
        fetch_and_cache_everyinfra_contents(
            session_factory,
            project_id=project.id,
            run_id=1,
            items=[_cited(url) for url in urls],
            client=client,
            options=_FETCH_OPTIONS,
            now=now_store(),
        )

    contents = _contents_by_url(db, project.id)
    assert len(contents) == 20
    assert {row.fetch_method for row in contents.values()} == {"everyinfra_api"}


def test_cache_fetched_outcomes_dedupes_same_normalized_url_hash(db, session_factory):
    project = _create_project(db)
    first = CitedUrl(
        url="https://xiaohongshu.com/a?x=1",
        normalized_url="https://xiaohongshu.com/a",
        title=None,
        citation_count=1,
        ai_platform_counts={},
        quoted_texts=[],
    )
    second = CitedUrl(
        url="https://xiaohongshu.com/a?x=2",
        normalized_url="https://xiaohongshu.com/a",
        title=None,
        citation_count=1,
        ai_platform_counts={},
        quoted_texts=[],
    )
    outcomes = {
        first.url: FetchOutcome.success(
            url=first.url, method="db_citation", text="正文一"
        ),
        second.url: FetchOutcome.success(
            url=second.url, method="db_citation", text="正文二"
        ),
    }

    prepared = _cache_fetched_outcomes(
        session_factory,
        project_id=project.id,
        run_id=1,
        items=[first, second],
        outcomes=outcomes,
        now=now_store(),
    )

    # 去重只影响缓存写入行数；同 hash 的每个成功 URL 仍必须映射到同一缓存行，
    # 否则调用方会把已成功的 URL 误标为 fetch_failed。
    contents = _contents_by_url(db, project.id)
    assert len(contents) == 1
    assert set(prepared) == {first.url, second.url}
    assert prepared[first.url].content_id == contents[first.normalized_url].id
    assert prepared[second.url].content_id == contents[second.normalized_url].id

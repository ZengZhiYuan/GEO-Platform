from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.geo_monitoring.services.work_link_checker import (
    UnsafeWorkUrlError,
    WorkLinkFetchResult,
    WorkPageMetadata,
    execute_work_link_check,
    extract_html_metadata,
    validate_public_http_url,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.models import DomainSourceType, TrackedWork, TrackedWorkUrlAlias


def test_work_link_actor_uses_scheduler_retry_instead_of_message_retry() -> None:
    from app.worker.actors.work_tracking import check_tracked_work_link

    assert check_tracked_work_link.options["max_retries"] == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/article",
        "http://169.254.169.254/latest/meta-data",
        "http://10.2.3.4/article",
        "http://[::1]/article",
        "file:///etc/passwd",
        "https://user:password@example.com/article",
    ],
)
def test_link_checker_rejects_private_metadata_and_credential_urls(url: str) -> None:
    with pytest.raises(UnsafeWorkUrlError):
        validate_public_http_url(url)


def test_link_checker_requires_every_dns_answer_to_be_public() -> None:
    def resolver(host: str, port: int, *, type: int):
        return [
            (2, type, 6, "", ("93.184.216.34", port)),
            (2, type, 6, "", ("192.168.1.10", port)),
        ]

    with pytest.raises(UnsafeWorkUrlError):
        validate_public_http_url("https://example.com/article", resolver=resolver)


def test_link_checker_rejects_ip_literals_and_non_standard_ports() -> None:
    def public_resolver(host: str, port: int, *, type: int):
        return [(2, type, 6, "", ("93.184.216.34", port))]

    with pytest.raises(UnsafeWorkUrlError):
        validate_public_http_url("https://93.184.216.34/article")
    with pytest.raises(UnsafeWorkUrlError):
        validate_public_http_url(
            "https://example.com:8443/article", resolver=public_resolver
        )


def test_fetch_work_page_enforces_total_wall_clock_deadline(monkeypatch) -> None:
    from app.geo_monitoring.services import work_link_checker

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def iter_bytes(self):
            yield b"first"
            yield b"second"

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args):
            return FakeResponse()

    ticks = iter((0.0, 1.0, 2.0, 11.0))
    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_PROXY_URL="http://proxy.example:8080",
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=0,
        WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES=1024,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)
    monkeypatch.setattr(
        work_link_checker, "monotonic", lambda: next(ticks), raising=False
    )
    monkeypatch.setattr(
        work_link_checker,
        "validate_public_http_url",
        lambda _url, **_kwargs: None,
    )

    with pytest.raises(TimeoutError, match="总时限"):
        work_link_checker.fetch_work_page("https://example.com/article")


def test_fetch_work_page_delegates_dns_and_rebinding_checks_to_proxy(monkeypatch) -> None:
    """受控代理负责 DNS；Worker 本地校验不得再执行不可控时长的解析。"""
    from app.geo_monitoring.services import work_link_checker

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def iter_bytes(self):
            yield b"ok"

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args):
            return FakeResponse()

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_PROXY_URL="http://proxy.example:8080",
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=0,
        WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES=1024,
    )
    original_validator = work_link_checker.validate_public_http_url

    def validate_without_local_dns(url: str, *, resolve_dns: bool = True):
        assert resolve_dns is False
        return original_validator(url, resolve_dns=resolve_dns)

    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)
    monkeypatch.setattr(
        work_link_checker, "validate_public_http_url", validate_without_local_dns
    )

    result = work_link_checker.fetch_work_page("https://example.com/article")

    assert result.status_code == 200


def test_extract_html_metadata_uses_deterministic_priority() -> None:
    html = b"""
    <html><head>
      <title>HTML title</title>
      <meta property="og:site_name" content="Example News">
      <meta property="article:published_time" content="2026-08-01T09:30:00+08:00">
      <link rel="canonical" href="https://example.com/article/1">
      <script type="application/ld+json">
        {"@type":"NewsArticle","datePublished":"2026-07-31T10:00:00+08:00"}
      </script>
    </head></html>
    """
    metadata = extract_html_metadata(html, content_type="text/html; charset=utf-8")
    assert metadata.site_name == "Example News"
    assert metadata.canonical_url == "https://example.com/article/1"
    assert metadata.published_at == datetime.fromisoformat("2026-07-31T10:00:00+08:00")
    assert metadata.published_at_source == "json_ld"


def test_extract_html_metadata_distinguishes_html_meta_from_open_graph() -> None:
    html_metadata = extract_html_metadata(
        b'<meta name="date" content="2026-07-30T10:00:00+08:00">',
        content_type="text/html",
    )
    open_graph_metadata = extract_html_metadata(
        b'<meta property="article:published_time" content="2026-08-01T10:00:00+08:00">',
        content_type="text/html",
    )

    assert html_metadata.published_at_source == "html_meta"
    assert open_graph_metadata.published_at_source == "open_graph"


def test_extract_html_metadata_traverses_deeply_nested_parsed_json_ld(
    monkeypatch,
) -> None:
    """已解析的深层 JSON-LD 应使用迭代遍历继续提取元数据。"""
    from app.geo_monitoring.services import work_link_checker

    depth = 1_100
    parsed: object = {"datePublished": "2026-08-01T10:00:00+08:00"}
    for _ in range(depth):
        parsed = [parsed]
    monkeypatch.setattr(
        work_link_checker.json,
        "loads",
        lambda _block: parsed,
    )

    metadata = extract_html_metadata(
        b'<script type="application/ld+json">{}</script>',
        content_type="text/html",
    )

    assert metadata.published_at == datetime.fromisoformat("2026-08-01T10:00:00+08:00")
    assert metadata.published_at_source == "json_ld"


def test_extract_html_metadata_skips_json_ld_rejected_for_parser_depth(
    monkeypatch,
) -> None:
    """解析器拒绝过深 JSON-LD 时应安全降级为空元数据。"""
    from app.geo_monitoring.services import work_link_checker

    def reject_for_parser_depth(_block: str) -> object:
        raise RecursionError("JSON-LD exceeds parser depth")

    monkeypatch.setattr(
        work_link_checker.json,
        "loads",
        reject_for_parser_depth,
    )

    metadata = extract_html_metadata(
        b'<script type="application/ld+json">[]</script>',
        content_type="text/html",
    )

    assert metadata == WorkPageMetadata()


def _create_tracked_work(
    session_factory,
    project_id: int,
    *,
    source_url: str = "https://short.example/article",
) -> int:
    key = build_citation_url_match_key(source_url)
    assert key is not None
    with session_factory() as db:
        work = TrackedWork(
            project_id=project_id,
            title="链接检查作品",
            source_url=source_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            normalized_domain="short.example",
            source_name="short.example",
            source_type="other",
            link_status="checking",
        )
        db.add(work)
        db.commit()
        return work.id


def _link_settings() -> SimpleNamespace:
    return SimpleNamespace(
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
        WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY=4,
        WORK_TRACKING_LINK_CHECK_RECHECK_HOURS=24,
    )


def test_link_check_treats_forbidden_as_reachable(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=403,
            final_url="https://example.com/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_status == "normal"


def test_link_check_actor_only_claims_the_current_dispatch_token(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.link_check_dispatch_token = "current-token"
        work.next_check_at = datetime.now() + timedelta(minutes=5)
        db.commit()

    calls = 0

    def fetch(_url):
        nonlocal calls
        calls += 1
        return WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        )

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(work_link_checker, "fetch_work_page", fetch)

    execute_work_link_check(work_id, "stale-token")
    assert calls == 0
    execute_work_link_check(work_id, "current-token")
    assert calls == 1

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_check_dispatch_token is None


def test_link_check_only_persists_safe_same_site_canonical_and_effective_domain(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(
        session_factory,
        project_id,
        source_url="https://example.com/submitted",
    )
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://example.com/article",
            redirect_urls=("https://example.com/article",),
            metadata=WorkPageMetadata(canonical_url="https://other.example/article"),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.canonical_url is None
        assert work.normalized_domain == "example.com"


def test_link_check_deduplicates_identical_canonical_and_redirect_alias(
    session_factory, project_id, monkeypatch
) -> None:
    """canonical 与 redirect 归一后相同时只保留一个有效别名。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(
        session_factory,
        project_id,
        source_url="https://example.com/submitted",
    )
    duplicate_url = "https://example.com/article"
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url=duplicate_url,
            redirect_urls=(duplicate_url,),
            metadata=WorkPageMetadata(canonical_url=duplicate_url),
        ),
    )

    execute_work_link_check(work_id)

    key = build_citation_url_match_key(duplicate_url)
    assert key is not None
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        aliases = list(
            db.execute(
                select(TrackedWorkUrlAlias).where(
                    TrackedWorkUrlAlias.work_id == work_id,
                    TrackedWorkUrlAlias.url_match_hash == key.sha256,
                    TrackedWorkUrlAlias.is_deleted.is_(False),
                )
            ).scalars()
        )
        assert work is not None
        assert work.link_status == "normal"
        assert work.canonical_url == duplicate_url
        assert len(aliases) == 1


def test_link_check_domain_classification_does_not_update_another_tenant_work(
    session_factory, project_id, monkeypatch
) -> None:
    """后台批量复用域名分类时也必须保持作品租户隔离。"""
    from app.geo_monitoring.services import work_link_checker

    current_work_id = _create_tracked_work(
        session_factory,
        project_id,
        source_url="https://shared.example/current",
    )
    foreign_key = build_citation_url_match_key("https://shared.example/foreign")
    assert foreign_key is not None
    with session_factory() as db:
        current_work = db.get(TrackedWork, current_work_id)
        assert current_work is not None
        current_work.tenant_id = 100
        foreign_work = TrackedWork(
            project_id=project_id,
            tenant_id=200,
            title="其他租户作品",
            source_url=foreign_key.normalized_url,
            normalized_url=foreign_key.normalized_url,
            url_match_version=foreign_key.version,
            url_match_hash=foreign_key.sha256,
            normalized_domain="shared.example",
            source_name="shared.example",
            source_type="other",
            link_status="checking",
        )
        db.add_all(
            [
                foreign_work,
                DomainSourceType(
                    domain="shared.example",
                    source_type="news_media",
                    classification_source="rule",
                    classifier_version="test-v1",
                    classified_at=datetime(2026, 8, 1),
                ),
            ]
        )
        db.commit()
        foreign_work_id = foreign_work.id
        domain_row = db.execute(
            select(DomainSourceType).where(DomainSourceType.domain == "shared.example")
        ).scalar_one()
        assert domain_row.source_type == "news_media"
        assert domain_row.is_deleted is False

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://shared.example/current",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        ),
    )

    execute_work_link_check(current_work_id)

    with session_factory() as db:
        current_work = db.get(TrackedWork, current_work_id)
        foreign_work = db.get(TrackedWork, foreign_work_id)
        assert current_work is not None
        assert foreign_work is not None
        assert current_work.last_checked_at is not None
        assert current_work.normalized_domain == "shared.example"
        assert foreign_work.source_type == "other"
        assert current_work.source_type == "news_media"


def test_cross_site_final_redirect_does_not_change_attribution(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://unrelated.example/article",
            redirect_urls=("https://unrelated.example/article",),
            metadata=WorkPageMetadata(
                canonical_url="https://unrelated.example/canonical"
            ),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        aliases = list(
            db.execute(
                select(TrackedWorkUrlAlias).where(
                    TrackedWorkUrlAlias.work_id == work_id
                )
            ).scalars()
        )
        assert work is not None
        assert work.normalized_domain == "short.example"
        assert work.canonical_url is None
        assert aliases == []


def test_published_at_is_not_downgraded_to_lower_priority_source(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    original = datetime.fromisoformat("2026-07-31T10:00:00+08:00")
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.published_at = original.replace(tzinfo=None)
        work.published_at_source = "json_ld"
        db.commit()
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(
                published_at=datetime.fromisoformat("2026-08-01T09:30:00+08:00"),
                published_at_source="open_graph",
            ),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.published_at == original.replace(tzinfo=None)
        assert work.published_at_source == "json_ld"


@pytest.mark.parametrize(
    "published_at",
    [
        datetime.fromisoformat("1989-12-31T23:59:59+08:00"),
        datetime.fromisoformat("2100-01-01T00:00:00+08:00"),
    ],
)
def test_implausible_published_at_is_ignored(
    session_factory, project_id, monkeypatch, published_at
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(
                published_at=published_at,
                published_at_source="json_ld",
            ),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.published_at is None
        assert work.published_at_source is None


def test_first_transient_failure_keeps_checking_and_lease_prevents_duplicate_fetch(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    calls = 0

    def timeout(_url):
        nonlocal calls
        calls += 1
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(work_link_checker, "fetch_work_page", timeout)

    execute_work_link_check(work_id)
    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_status == "checking"
        assert work.consecutive_failures == 1
        assert work.next_check_at is not None
    assert calls == 1

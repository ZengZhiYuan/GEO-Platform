from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.geo_generate.services.work_link_checker import (
    UnsafeWorkUrlError,
    WorkLinkFetchResult,
    WorkPageMetadata,
    execute_work_link_check,
    extract_html_metadata,
    validate_public_http_url,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_generate.models import TrackedWork, TrackedWorkUrlAlias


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
    from app.geo_generate.services import work_link_checker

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
    monkeypatch.setattr(work_link_checker, "validate_public_http_url", lambda _url: None)

    with pytest.raises(TimeoutError, match="总时限"):
        work_link_checker.fetch_work_page("https://example.com/article")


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
        b'<meta property="article:published_time" '
        b'content="2026-08-01T10:00:00+08:00">',
        content_type="text/html",
    )

    assert html_metadata.published_at_source == "html_meta"
    assert open_graph_metadata.published_at_source == "open_graph"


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
    from app.geo_generate.services import work_link_checker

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
    from app.geo_generate.services import work_link_checker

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
    from app.geo_generate.services import work_link_checker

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
            metadata=WorkPageMetadata(
                canonical_url="https://other.example/article"
            ),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.canonical_url is None
        assert work.normalized_domain == "example.com"


def test_cross_site_final_redirect_does_not_change_attribution(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_generate.services import work_link_checker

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
    from app.geo_generate.services import work_link_checker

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
    from app.geo_generate.services import work_link_checker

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
    from app.geo_generate.services import work_link_checker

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

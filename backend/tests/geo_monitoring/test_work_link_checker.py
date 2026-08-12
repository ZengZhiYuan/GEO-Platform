from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.geo_monitoring.services.work_link_checker import (
    UnsafeWorkUrlError,
    WorkLinkFetchResult,
    execute_work_link_check,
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
        status_code = 302
        headers = {"location": "/moved"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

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
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=True,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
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
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=True,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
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


def test_fetch_work_page_direct_mode_does_not_consume_response_body(
    monkeypatch, caplog
) -> None:
    from app.geo_monitoring.services import work_link_checker

    captured_kwargs = {}

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "text/html", "content-length": "999999"}
        closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.closed = True
            return False

        def iter_bytes(self):
            raise AssertionError("response body must not be consumed")

    response = FakeResponse()

    class FakeClient:
        def __init__(self, **kwargs):
            captured_kwargs.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url):
            assert method == "GET"
            assert url == "https://example.com/article"
            return response

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL=None,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=False,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)
    work_link_checker._log_link_check_mode_once.cache_clear()

    with caplog.at_level("WARNING"):
        result = work_link_checker.fetch_work_page("https://example.com/article")

    assert "proxy" not in captured_kwargs
    assert captured_kwargs["trust_env"] is False
    assert response.closed is True
    assert "直连模式" in caplog.text
    assert result.status_code == 200
    assert result.final_url == "https://example.com/article"
    assert result.redirect_urls == ()


def test_fetch_work_page_requests_the_validated_normalized_url(monkeypatch) -> None:
    from app.geo_monitoring.services import work_link_checker

    requested_urls = []

    class FakeResponse:
        status_code = 204
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, _method, url):
            requested_urls.append(url)
            return FakeResponse()

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL=None,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=False,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)

    result = work_link_checker.fetch_work_page(
        "HTTPS://ExAmPlE.CoM/article#client-fragment"
    )

    assert requested_urls == ["https://example.com/article"]
    assert result.final_url == "https://example.com/article"


def test_fetch_work_page_rejects_missing_proxy_and_disabled_direct_mode(
    monkeypatch,
) -> None:
    from app.geo_monitoring.services import work_link_checker

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=False,
        WORK_TRACKING_LINK_CHECK_PROXY_URL=None,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=False,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)

    with pytest.raises(RuntimeError, match="显式直连模式"):
        work_link_checker.fetch_work_page("https://example.com/article")


def test_direct_mode_warning_is_emitted_once_without_logging_sensitive_values(
    caplog,
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_link_checker._log_link_check_mode_once.cache_clear()
    with caplog.at_level("WARNING"):
        work_link_checker._log_link_check_mode_once("direct")
        work_link_checker._log_link_check_mode_once("direct")

    messages = [record.getMessage() for record in caplog.records]
    direct_messages = [message for message in messages if "直连模式" in message]
    assert len(direct_messages) == 1
    assert "https://example.com/private?token=secret" not in caplog.text
    assert "proxy-user:proxy-password" not in caplog.text


def test_fetch_work_page_rejects_proxy_without_declared_hard_timeout(
    monkeypatch,
) -> None:
    from app.geo_monitoring.services import work_link_checker

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL="http://proxy.example:8080",
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(
        work_link_checker.httpx,
        "Client",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("client must not be constructed")
        ),
    )

    with pytest.raises(RuntimeError, match="硬墙钟超时"):
        work_link_checker.fetch_work_page("https://example.com/article")


def test_fetch_work_page_prefers_controlled_proxy_when_both_modes_are_enabled(
    monkeypatch,
) -> None:
    from app.geo_monitoring.services import work_link_checker

    captured_kwargs = {}

    class FakeResponse:
        status_code = 204
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeClient:
        def __init__(self, **kwargs):
            captured_kwargs.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args):
            return FakeResponse()

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL="http://proxy.example:8080",
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=True,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)

    result = work_link_checker.fetch_work_page("https://example.com/article")

    assert captured_kwargs["proxy"] == "http://proxy.example:8080"
    assert result.status_code == 204


def test_fetch_work_page_closes_each_redirect_response_without_reading_body(
    monkeypatch,
) -> None:
    from app.geo_monitoring.services import work_link_checker

    class FakeResponse:
        def __init__(self, status_code, headers):
            self.status_code = status_code
            self.headers = headers
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.closed = True
            return False

        def iter_bytes(self):
            raise AssertionError("response body must not be consumed")

    first = FakeResponse(
        302, {"location": "HTTPS://ExAmPlE.CoM/moved#client-fragment"}
    )
    second = FakeResponse(403, {})
    responses = [first, second]

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args):
            return responses.pop(0)

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL=None,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=False,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)

    result = work_link_checker.fetch_work_page("https://example.com/article")

    assert first.closed is True
    assert second.closed is True
    assert result.final_url == "https://example.com/moved"
    assert result.redirect_urls == ("https://example.com/moved",)


@pytest.mark.parametrize(
    "location",
    [
        "file:///etc/passwd",
        "https://user:password@example.com/article",
        "http://127.0.0.1/internal",
        "http://localhost/internal",
        "https://service.internal/data",
        "https://example.com:8443/article",
    ],
)
def test_fetch_work_page_rejects_dangerous_redirect_before_next_request(
    monkeypatch, location
) -> None:
    from app.geo_monitoring.services import work_link_checker

    calls = []

    class FakeResponse:
        status_code = 302
        headers = {"location": location}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url):
            calls.append((method, url))
            return FakeResponse()

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL=None,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=False,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)

    with pytest.raises(UnsafeWorkUrlError):
        work_link_checker.fetch_work_page("https://example.com/article")

    assert calls == [("GET", "https://example.com/article")]


def test_fetch_work_page_stops_at_configured_redirect_limit(monkeypatch) -> None:
    from app.geo_monitoring.services import work_link_checker

    calls = []

    class FakeResponse:
        status_code = 302
        headers = {"location": "/again"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url):
            calls.append((method, url))
            return FakeResponse()

    settings = SimpleNamespace(
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL=None,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=False,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=False,
        WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10,
        WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=1,
    )
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)

    with pytest.raises(ValueError, match="跳转次数超过限制"):
        work_link_checker.fetch_work_page("https://example.com/article")

    assert calls == [
        ("GET", "https://example.com/article"),
        ("GET", "https://example.com/again"),
    ]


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


@pytest.mark.parametrize("status_code", [200, 204, 401, 403, 405, 429])
def test_link_check_treats_http_presence_statuses_as_normal(
    session_factory, project_id, monkeypatch, status_code
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=status_code,
            final_url="https://example.com/article",
            redirect_urls=(),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_status == "normal"
        assert work.last_http_status == status_code


@pytest.mark.parametrize("status_code", [404, 410])
def test_link_check_treats_explicit_absence_as_invalid(
    session_factory, project_id, monkeypatch, status_code
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=status_code,
            final_url="https://short.example/article",
            redirect_urls=(),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_status == "invalid"
        assert work.consecutive_failures == 1


def test_link_check_marks_repeated_unconfirmed_status_unknown(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.consecutive_failures = 2
        db.commit()

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=500,
            final_url="https://short.example/article",
            redirect_urls=(),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_status == "unknown"
        assert work.consecutive_failures == 3


def test_link_check_records_configuration_error_without_degrading_work(
    session_factory, project_id, monkeypatch, caplog
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.link_status = "normal"
        work.consecutive_failures = 2
        db.commit()

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: (_ for _ in ()).throw(
            work_link_checker.WorkLinkConfigurationError("受控代理配置无效")
        ),
    )

    with caplog.at_level("ERROR"):
        execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.link_status == "normal"
        assert work.consecutive_failures == 2
        assert work.check_error_code == "configuration_error"
    assert "作品链接检查部署配置无效" in caplog.text
    assert "https://" not in caplog.text


def test_link_check_does_not_clear_existing_page_metadata(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    published_at = datetime(2026, 7, 31, 10, 0, 0)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.canonical_url = "https://short.example/canonical"
        work.source_name = "历史站点名"
        work.published_at = published_at
        work.published_at_source = "json_ld"
        db.commit()

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article-v2",
            redirect_urls=("https://short.example/article-v2",),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.canonical_url == "https://short.example/canonical"
        assert work.source_name == "历史站点名"
        assert work.published_at == published_at
        assert work.published_at_source == "json_ld"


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


def test_link_check_persists_same_site_redirect_and_effective_domain(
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
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.canonical_url is None
        assert work.normalized_domain == "example.com"


def test_link_check_deduplicates_identical_redirect_alias(
    session_factory, project_id, monkeypatch
) -> None:
    """同一重定向重复出现时只保留一个有效别名。"""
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
            redirect_urls=(duplicate_url, duplicate_url),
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
        assert work.canonical_url is None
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

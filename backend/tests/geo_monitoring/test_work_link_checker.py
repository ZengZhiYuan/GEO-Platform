from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from app.core.timezone import from_store, now_store, now_utc, store_to_utc
from app.geo_monitoring.services.work_link_checker import (
    UnsafeWorkUrlError,
    WorkLinkFetchResult,
    WorkPageMetadata,
    deterministic_link_check_delay_seconds,
    execute_work_link_check,
    extract_html_metadata,
    next_link_check_boundary,
    validate_public_http_url,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.models import DomainSourceType, TrackedWork, TrackedWorkUrlAlias


def test_work_link_check_actor_lives_on_independent_queue() -> None:
    from app.worker.actors import work_tracking
    from app.worker.actors.work_link_check import check_tracked_work_link

    assert check_tracked_work_link.queue_name == "work_link_check"
    assert check_tracked_work_link.options["max_retries"] == 0
    # 链接检查消息不得进入 work_tracking 队列
    assert not hasattr(work_tracking, "check_tracked_work_link")


def test_next_link_check_boundary_aligns_to_next_maintenance_day() -> None:
    """05:00 完成的检查必须对齐到次日 04:00，而不是完成时间 +24 小时。"""
    checked_at = datetime(2026, 8, 16, 5, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    boundary = next_link_check_boundary(checked_at, "Asia/Shanghai", 1)

    expected = datetime(2026, 8, 17, 4, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert boundary == expected.astimezone(timezone.utc)
    assert boundary.tzinfo is not None and boundary.utcoffset() == timedelta(0)
    # 旧逻辑 +24h 会落到 05:00 并错过次日 04:00（约 47 小时）
    assert boundary != checked_at + timedelta(days=1)
    assert (boundary - checked_at).total_seconds() == 23 * 3600


def test_next_link_check_boundary_before_maintenance_hour_uses_next_day() -> None:
    """03:00 完成的检查同样对齐到下一维护日 04:00（25 小时后）。"""
    checked_at = datetime(2026, 8, 16, 3, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    boundary = next_link_check_boundary(checked_at, "Asia/Shanghai", 1)
    expected = datetime(2026, 8, 17, 4, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert boundary == expected.astimezone(timezone.utc)
    assert (boundary - checked_at).total_seconds() == 25 * 3600


def test_next_link_check_boundary_supports_multiple_recheck_days() -> None:
    checked_at = datetime(2026, 8, 16, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    boundary = next_link_check_boundary(checked_at, "Asia/Shanghai", 3)
    expected = datetime(2026, 8, 19, 4, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert boundary == expected.astimezone(timezone.utc)


def test_deterministic_link_check_delay_seconds_is_stable_and_bounded() -> None:
    maintenance_date = date(2026, 6, 17)
    first = deterministic_link_check_delay_seconds(7, maintenance_date, 7200)
    second = deterministic_link_check_delay_seconds(7, maintenance_date, 7200)

    assert first == second
    assert 0 <= first <= 7200


def test_deterministic_link_check_delay_seconds_changes_across_dates() -> None:
    assert deterministic_link_check_delay_seconds(
        7, date(2026, 6, 17), 7200
    ) != deterministic_link_check_delay_seconds(7, date(2026, 6, 18), 7200)


def test_domain_request_gate_enforces_per_domain_min_interval(
    monkeypatch,
) -> None:
    """同一域名二次请求必须等待最小间隔；不同域名不受影响。"""
    from app.geo_monitoring.services import work_link_checker

    clock = {"now": 100.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr(work_link_checker, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(work_link_checker, "sleep", fake_sleep)
    monkeypatch.setattr(
        work_link_checker,
        "get_settings",
        lambda: SimpleNamespace(
            WORK_TRACKING_LINK_CHECK_PER_DOMAIN_CONCURRENCY=1,
            WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS=1,
        ),
    )
    work_link_checker._DOMAIN_GATES.clear()

    timestamps: list[float] = []
    with work_link_checker._domain_request_gate("example.com"):
        timestamps.append(clock["now"])
    with work_link_checker._domain_request_gate("example.com"):
        timestamps.append(clock["now"])
    with work_link_checker._domain_request_gate("other.com"):
        timestamps.append(clock["now"])

    assert timestamps == [100.0, 101.0, 101.0]
    work_link_checker._DOMAIN_GATES.clear()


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
        WORK_TRACKING_LINK_CHECK_RECHECK_DAYS=1,
    )


def _projection_link_settings() -> SimpleNamespace:
    """开启投影代际合并的链接检查设置。"""
    values = SimpleNamespace(**vars(_link_settings()))
    values.WORK_CITATION_PROJECTION_ENABLED = True
    values.WORK_TRACKING_LINK_CHECK_PER_DOMAIN_CONCURRENCY = 1
    values.WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS = 1
    return values


def _create_work_projection_state(
    session_factory,
    project_id: int,
    work_id: int,
    *,
    status: str = "pending",
    requested_at: datetime | None = None,
) -> datetime:
    """创建第 1 代 new_work 投影状态行（Task 2 状态表夹具）。"""
    from app.geo_monitoring.models import WorkCitationWorkProjectionState
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
    )

    if requested_at is None:
        requested_at = now_utc() - timedelta(seconds=30)
    with session_factory() as db:
        db.add(
            WorkCitationWorkProjectionState(
                project_id=project_id,
                work_id=work_id,
                operation="rebuild",
                request_reason="new_work",
                priority=1,
                status=status,
                requested_generation=1,
                completed_generation=1 if status == "completed" else 0,
                window_start_at=requested_at - timedelta(days=30),
                requested_at=requested_at,
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                dispatch_not_before=requested_at + timedelta(seconds=120),
            )
        )
        db.commit()
    return requested_at + timedelta(seconds=120)


def _read_work_state(session_factory, work_id: int):
    from app.geo_monitoring.models import WorkCitationWorkProjectionState

    with session_factory() as db:
        return db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )
        ).scalar_one()


def _alias_success_fetch(_url) -> WorkLinkFetchResult:
    """同域 redirect 别名发现的成功抓取结果。"""
    return WorkLinkFetchResult(
        status_code=200,
        final_url="https://short.example/redirected",
        redirect_urls=("https://short.example/redirected",),
        metadata=WorkPageMetadata(),
    )


def test_first_check_success_with_aliases_releases_same_generation_debounce(
    session_factory, project_id, monkeypatch
) -> None:
    """首次检查发现别名且第 1 代未运行时：同代合并，不重复请求新代。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(
        session_factory, project_id, source_url="https://short.example/submitted"
    )
    original_debounce = _create_work_projection_state(
        session_factory, project_id, work_id
    )
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(work_link_checker, "fetch_work_page", _alias_success_fetch)

    execute_work_link_check(work_id)

    state = _read_work_state(session_factory, work_id)
    assert state.requested_generation == 1
    assert state.request_reason == "new_work"
    assert state.priority == 1
    released = store_to_utc(state.dispatch_not_before)
    assert released < store_to_utc(original_debounce)
    assert released <= now_store() + timedelta(seconds=1)


def test_first_check_success_without_aliases_still_releases_debounce(
    session_factory, project_id, monkeypatch
) -> None:
    """首次检查成功但未发现别名：只提前解除防抖，不产生任何代际变化。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    original_debounce = _create_work_projection_state(
        session_factory, project_id, work_id
    )
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        ),
    )

    execute_work_link_check(work_id)

    state = _read_work_state(session_factory, work_id)
    assert state.requested_generation == 1
    released = store_to_utc(state.dispatch_not_before)
    assert released < store_to_utc(original_debounce)


def test_first_check_explicit_failure_releases_same_generation_debounce(
    session_factory, project_id, monkeypatch
) -> None:
    """显式失败（请求错误）同样提前解除第 1 代防抖。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    original_debounce = _create_work_projection_state(
        session_factory, project_id, work_id
    )
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: (_ for _ in ()).throw(httpx.ConnectTimeout("timeout")),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.check_error_code == "request_failed"
        assert work.last_checked_at is not None
    state = _read_work_state(session_factory, work_id)
    assert state.requested_generation == 1
    released = store_to_utc(state.dispatch_not_before)
    assert released < store_to_utc(original_debounce)


def test_first_check_timeout_never_delays_dispatch_beyond_debounce(
    session_factory, project_id, monkeypatch
) -> None:
    """防抖已过才完成的首次检查不得把 dispatch_not_before 推迟到自然防抖之后。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    # 模拟检查在自然防抖之后很久才完成（如队列积压 + 抓取超时）
    original_debounce = _create_work_projection_state(
        session_factory,
        project_id,
        work_id,
        requested_at=now_utc() - timedelta(seconds=300),
    )
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: (_ for _ in ()).throw(httpx.TimeoutException("deadline")),
    )

    execute_work_link_check(work_id)

    state = _read_work_state(session_factory, work_id)
    # min 语义：防抖已经过去，检查完成后不得把派发时刻推后
    assert store_to_utc(state.dispatch_not_before) == store_to_utc(
        original_debounce
    )


def test_alias_merge_while_generation_one_running_requests_new_generation(
    session_factory, project_id, monkeypatch
) -> None:
    """第 1 代已 running 时发现别名：创建 alias_changed 更高代。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(
        session_factory, project_id, source_url="https://short.example/submitted"
    )
    _create_work_projection_state(session_factory, project_id, work_id, status="running")
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(work_link_checker, "fetch_work_page", _alias_success_fetch)

    execute_work_link_check(work_id)

    state = _read_work_state(session_factory, work_id)
    assert state.requested_generation == 2
    assert state.request_reason == "alias_changed"
    assert state.priority == 2
    assert state.status == "pending"


def test_alias_merge_after_generation_one_completed_requests_new_generation(
    session_factory, project_id, monkeypatch
) -> None:
    """第 1 代已 completed 时发现别名：进入 stale 并创建 alias_changed 更高代。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(
        session_factory, project_id, source_url="https://short.example/submitted"
    )
    _create_work_projection_state(
        session_factory, project_id, work_id, status="completed"
    )
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(work_link_checker, "fetch_work_page", _alias_success_fetch)

    execute_work_link_check(work_id)

    state = _read_work_state(session_factory, work_id)
    assert state.requested_generation == 2
    assert state.request_reason == "alias_changed"
    assert state.priority == 2
    assert state.status == "stale"


def test_link_check_writeback_aligns_next_check_at_to_maintenance_boundary(
    session_factory, project_id, monkeypatch
) -> None:
    """成功写回后 next_check_at 对齐下一维护日 04:00 边界，而非 +24 小时。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _projection_link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.last_checked_at is not None
        checked_utc = from_store(work.last_checked_at)
        boundary = next_link_check_boundary(
            checked_utc, "Asia/Shanghai", 1
        )
        expected = from_store(work.next_check_at)
        assert expected == boundary
        assert boundary != checked_utc + timedelta(days=1)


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


def test_article_record_published_at_not_overwritten_by_json_ld(
    session_factory, project_id, monkeypatch
) -> None:
    """导入的发稿时间（article_record，优先级最高）不被链接检查的 json_ld 降级覆盖。"""
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.published_at = datetime.fromisoformat("2026-08-10T02:00:00+00:00").replace(
            tzinfo=None
        )
        work.published_at_source = "article_record"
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
                published_at=datetime.fromisoformat("2026-08-11T09:30:00+08:00"),
                published_at_source="json_ld",
            ),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.published_at_source == "article_record"
        assert work.published_at == datetime(2026, 8, 10, 2, 0)


# ---------------------------------------------------------------------------
# Task 10：维护时区显式透传 + 迁出 Scheduler 的扫描/复查派发链路
# ---------------------------------------------------------------------------


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


@pytest.fixture
def settings(monkeypatch) -> SimpleNamespace:
    """可变 Settings 命名空间：链接检查能力开关打开，其余复制真实配置。"""
    from app.core.config import get_settings
    from app.geo_monitoring.services import work_link_checker

    values = SimpleNamespace(**get_settings().model_dump())
    values.WORK_CITATION_TRACKING_ENABLED = True
    values.WORK_TRACKING_LINK_CHECK_ENABLED = True
    values.WORK_TRACKING_LINK_CHECK_RECHECK_DAYS = 1
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: values)
    return values


@pytest.fixture
def dispatch_token() -> str:
    return "tok-maintenance-2026-08-26"


def _claimable_tracked_work(session_factory, project_id, dispatch_token: str) -> int:
    """带 dispatch token 的作品：链接检查可经 token CAS 认领。"""
    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        work.link_check_dispatch_token = dispatch_token
        db.commit()
    return work_id


@pytest.fixture
def work_id(session_factory, project_id, dispatch_token) -> int:
    return _claimable_tracked_work(session_factory, project_id, dispatch_token)


def load_work(db, work_id: int) -> TrackedWork:
    return db.get(TrackedWork, work_id)


def _success_fetch(_url) -> WorkLinkFetchResult:
    return WorkLinkFetchResult(
        status_code=200,
        final_url="https://short.example/article",
        redirect_urls=(),
        metadata=WorkPageMetadata(),
    )


def test_link_check_next_boundary_uses_message_timezone_not_legacy_setting(
    monkeypatch, settings, work_id, dispatch_token, db, session_factory
) -> None:
    """下一次每日边界来自消息时区；旧 Settings 键已删除仍正常（设计 §13.1）。"""
    from app.geo_monitoring.services import work_link_checker

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "now_store", lambda: utc(2026, 8, 25, 21, 0))
    monkeypatch.setattr(work_link_checker, "fetch_work_page", _success_fetch)

    execute_work_link_check(
        work_id=work_id,
        dispatch_token=dispatch_token,
        maintenance_date="2026-08-26",
        maintenance_timezone="Asia/Shanghai",
    )
    # SQLite 回读 naive，经 from_store 归一化到 aware UTC 后比较
    assert from_store(load_work(db, work_id).next_check_at) == utc(2026, 8, 26, 20, 0)


def test_link_check_next_boundary_falls_back_to_constant_without_timezone(
    monkeypatch, settings, work_id, dispatch_token, db, session_factory
) -> None:
    """None 时区回退模块常量（与旧默认一致），不读取已删除的旧 Settings 键。"""
    from app.geo_monitoring.services import work_link_checker

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "now_store", lambda: utc(2026, 8, 25, 21, 0))
    monkeypatch.setattr(work_link_checker, "fetch_work_page", _success_fetch)

    execute_work_link_check(work_id=work_id, dispatch_token=dispatch_token)
    assert from_store(load_work(db, work_id).next_check_at) == utc(2026, 8, 26, 20, 0)


def test_work_link_scan_callback_threads_maintenance_timezone(
    monkeypatch, session_factory, project_id
) -> None:
    """迁出 Scheduler 的扫描回调：显式时区写进消息 kwargs（Task 10 链路）。"""
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_link_check import check_tracked_work_link

    sent = []

    def _fake_send(*args, **kwargs):
        sent.append((args, kwargs))

    monkeypatch.setattr(check_tracked_work_link, "send", _fake_send)
    monkeypatch.setattr(work_link_checker, "get_settings", _scan_dispatch_settings)
    work_id = _create_tracked_work(session_factory, project_id)

    dispatched = work_link_checker.work_link_check_scan_callback(
        session_factory=session_factory,
        maintenance_timezone="Asia/Tokyo",
    )
    assert dispatched == 1
    assert len(sent) == 1
    assert len(sent[0][0]) == 2  # (work_id, dispatch_token)
    assert sent[0][0][0] == work_id
    assert sent[0][1] == {"maintenance_timezone": "Asia/Tokyo"}


def test_work_link_scan_callback_keeps_legacy_message_shape_without_timezone(
    monkeypatch, session_factory, project_id
) -> None:
    """无显式时区时保持旧消息形态：2 位置参数、无 kwargs（旧静态 Job 兼容）。"""
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_link_check import check_tracked_work_link

    sent = []

    def _fake_send(*args, **kwargs):
        sent.append((args, kwargs))

    monkeypatch.setattr(check_tracked_work_link, "send", _fake_send)
    monkeypatch.setattr(work_link_checker, "get_settings", _scan_dispatch_settings)
    _create_tracked_work(session_factory, project_id)

    dispatched = work_link_checker.work_link_check_scan_callback(
        session_factory=session_factory
    )
    assert dispatched == 1
    assert len(sent[0][0]) == 2
    assert sent[0][1] == {}


def _scan_dispatch_settings() -> SimpleNamespace:
    """扫描/周期复查派发所需能力开关与批量参数。"""
    return SimpleNamespace(
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
        WORK_TRACKING_LINK_CHECK_JITTER_SECONDS=7200,
        WORK_CITATION_MAINTENANCE_MAX_CANDIDATES=5000,
    )


def _recheckable_work(
    session_factory,
    project_id,
    next_check_at: datetime,
    *,
    source_url: str = "https://short.example/article",
) -> int:
    work_id = _create_tracked_work(session_factory, project_id, source_url=source_url)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        work.last_checked_at = now_utc() - timedelta(days=1)
        work.next_check_at = next_check_at
        db.commit()
    return work_id


def test_dispatch_periodic_link_rechecks_threads_timezone(
    monkeypatch, session_factory, project_id
) -> None:
    """周期复查派发：时区作为第 4 个消息参数，jitter 与日期保持。"""
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_link_check import check_tracked_work_link

    sent = []

    def _fake_send_with_options(*, args, delay):
        sent.append({"args": args, "delay": delay})

    monkeypatch.setattr(check_tracked_work_link, "send_with_options", _fake_send_with_options)
    monkeypatch.setattr(work_link_checker, "get_settings", _scan_dispatch_settings)
    boundary = utc(2026, 8, 26, 4, 0)
    work_id = _recheckable_work(
        session_factory, project_id, next_check_at=boundary - timedelta(hours=1)
    )
    future_id = _recheckable_work(
        session_factory,
        project_id,
        next_check_at=boundary + timedelta(hours=1),
        source_url="https://short.example/future",
    )

    dispatched = work_link_checker.dispatch_periodic_link_rechecks(
        session_factory=session_factory,
        maintenance_date=date(2026, 8, 26),
        maintenance_boundary=boundary,
        maintenance_timezone="Asia/Tokyo",
    )
    assert dispatched == 1
    assert len(sent) == 1
    assert sent[0]["args"][0] == work_id
    assert sent[0]["args"][2] == "2026-08-26"
    assert sent[0]["args"][3] == "Asia/Tokyo"
    assert sent[0]["delay"] > 0

    with session_factory() as check_db:
        reserved = check_db.get(TrackedWork, work_id)
        assert reserved.link_check_dispatch_token is not None
        not_reserved = check_db.get(TrackedWork, future_id)
        assert not_reserved.link_check_dispatch_token is None

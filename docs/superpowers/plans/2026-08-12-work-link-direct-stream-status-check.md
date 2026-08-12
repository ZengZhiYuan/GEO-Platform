# Work Link Direct Stream Status Check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow explicitly opted-in direct link checks that determine HTTP-level page existence from status codes and redirects without consuming response bodies.

**Architecture:** Keep the existing Scheduler, `work_tracking` queue, lease, retry, and database write-back flow. Add a fail-closed direct transport option beside the existing controlled-proxy path, refactor the fetch result to contain status and redirect facts only, and preserve previously stored page metadata because the checker no longer reads HTML.

**Tech Stack:** Python 3, Pydantic Settings, httpx streaming API, SQLAlchemy 2.0, Dramatiq, pytest.

## Global Constraints

- The accepted meaning is HTTP-level existence only: soft 404, login, CAPTCHA, SPA shell, or replaced content returned as `2xx` may be classified as present.
- Direct mode does not claim SSRF, DNS rebinding, private-network, cloud-metadata, or hard wall-clock protection.
- Initial and redirected URLs must use only `http://` or `https://`; reject credentials, IP literals, internal hostname suffixes, non-`80/443` ports, and redirects beyond the configured maximum before issuing the next request.
- Application code must not call `response.read()`, `response.content`, `response.text`, `response.json()`, `iter_bytes()`, or any HTML/body parser during link checks.
- The response-size limit is exactly 0 application-consumed body bytes; kernel or HTTP-library buffering is outside this guarantee.
- A configured controlled proxy takes precedence over direct mode and retains both existing capability declarations.
- Direct access must require `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=true`; missing proxy configuration must never silently enable direct access.
- Keep ordinary httpx timeouts, redirect limits, worker concurrency, scheduling, leases, failure counters, and current status transitions.
- Preserve existing `canonical_url`, `source_name`, `published_at`, `published_at_source`, and historical aliases; do not clear or backfill them.
- Do not alter citation facts, citation metrics, API response fields, database schema, or migrations.
- Use only `backend/.venv/Scripts/python.exe` for Python and pytest commands.
- Preserve all unrelated uncommitted work in the current dirty worktree. Do not reset, restore, stage, commit, switch branches, or push unless the user explicitly authorizes it.

---

## File Structure

- Modify `backend/app/core/config.py`: declare the direct-mode opt-in and validate that production link checking has either a fully declared proxy or explicit direct transport.
- Modify `backend/app/geo_monitoring/services/work_link_checker.py`: select the transport, stop body consumption, simplify fetch results, and preserve stored metadata while retaining redirect/domain handling.
- Modify `backend/tests/test_config.py`: cover configuration truth table and `.env.example` parity.
- Modify `backend/tests/geo_monitoring/test_work_link_checker.py`: cover direct/proxy transport selection, no-body behavior, redirects, state mapping, and metadata preservation.
- Modify `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`: characterize that API creation only enqueues the asynchronous worker and never fetches the target inline.
- Modify `.env.example`: document the direct opt-in and remove the now-unused response-body size setting.
- Modify `README.md`: update the production configuration summary.
- Modify `docs/geo-monitor/设计文档.md`: replace the controlled-proxy-only design statement with the two explicit transport modes and HTTP-existence limitation.
- Modify `docs/geo-monitor/AI应用监测平台操作手册.md`: document enablement, deployment verification, troubleshooting, and rollback for direct mode.
- Modify `docs/geo-monitor/作品引用追踪前端对接接口文档.md`: state that status means HTTP-level existence and that direct mode does not inspect bodies.
- Create `docs/change-notes/work-link-direct-stream-status-check.md`: record configuration and behavior changes, scope, deployment impact, and verification evidence.
- Modify `docs/superpowers/specs/2026-08-12-work-link-direct-stream-status-check-design.md` only if implementation uncovers a contradiction; do not silently diverge from it.

---

### Task 1: Add an Explicit Fail-Closed Direct Transport Configuration

**Files:**
- Modify: `backend/app/core/config.py` (`Settings` work-tracking fields and production model validation)
- Modify: `backend/tests/test_config.py` (`_SETTINGS_FIELDS_IN_ENV_EXAMPLE` and production link-checker tests)
- Modify: `.env.example` (work link-check configuration block)

**Interfaces:**
- Produces: `Settings.WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED: bool`, default `False`.
- Produces: transport validity rule: configured proxy with both capability flags, or no proxy plus explicit direct opt-in.
- Removes: `Settings.WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES`; response bodies are no longer consumed.

- [ ] **Step 1: Add failing settings-field and direct-mode production tests**

Add `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED` to `_SETTINGS_FIELDS_IN_ENV_EXAMPLE`, remove `WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES`, and replace the proxy-only configuration test with the following cases:

```python
def test_prod_link_checker_rejects_missing_transport(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    with pytest.raises(ValidationError, match="proxy or explicit direct mode"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **_prod_required_overrides(),
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
        )


def test_prod_link_checker_accepts_explicit_direct_mode(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        **_prod_required_overrides(),
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=True,
    )
    assert settings.WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED is True
    assert settings.WORK_TRACKING_LINK_CHECK_PROXY_URL is None
```

Keep `test_prod_link_checker_accepts_controlled_proxy`, `test_prod_link_checker_rejects_proxy_without_ssrf_guarantee`, and `test_prod_link_checker_rejects_proxy_without_hard_timeout_guarantee`. Add an assertion to the controlled-proxy case that direct mode remains false by default.

- [ ] **Step 2: Run the configuration tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py -k "link_checker or env_example"
```

Expected: FAIL because `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED` is not a `Settings` field or `.env.example` key, and production still requires a proxy URL.

- [ ] **Step 3: Implement the minimal settings and validation rule**

Add beside `WORK_TRACKING_LINK_CHECK_ENABLED`:

```python
WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED: bool = False
```

Remove `WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES`. In the production validator, keep the existing requirement that link checking also requires `WORK_CITATION_TRACKING_ENABLED=true`, then use this truth table:

```python
link_check_enabled = self.WORK_TRACKING_LINK_CHECK_ENABLED
proxy_configured = bool(self.WORK_TRACKING_LINK_CHECK_PROXY_URL)
direct_enabled = self.WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED

if link_check_enabled and not proxy_configured and not direct_enabled:
    raise ValueError(
        "WORK_TRACKING_LINK_CHECK_ENABLED=true requires a controlled proxy "
        "or explicit direct mode"
    )
if link_check_enabled and proxy_configured:
    if not self.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF:
        raise ValueError(
            "WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=true is required "
            "when the link checker uses a proxy"
        )
    if not self.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT:
        raise ValueError(
            "WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true is "
            "required when the link checker uses a proxy"
        )
```

Do not require either proxy capability flag for the explicit direct path. If both a proxy URL and direct mode are configured, validate and use the proxy path.

- [ ] **Step 4: Update `.env.example` in the same deliverable**

Use this configuration shape and keep the existing timeout, redirect, concurrency, batch, recheck, and scan settings below it:

```dotenv
# 作品链接定时检查开关；默认关闭。
WORK_TRACKING_LINK_CHECK_ENABLED=false
# 无受控代理时的显式直连开关；只检查 HTTP 状态，不读取正文，也不提供 SSRF/DNS rebinding/硬墙钟隔离。
WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=false
# 可选受控代理；配置后优先于直连模式，并必须确认下列两项代理能力。
WORK_TRACKING_LINK_CHECK_PROXY_URL=
WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=false
WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=false
```

Delete `WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES` and its response-size comment because no response body is consumed.

- [ ] **Step 5: Run the focused configuration tests and verify Green**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py -k "link_checker or env_example"
```

Expected: all selected tests PASS, including env-key parity and all proxy/direct production combinations.

- [ ] **Step 6: Review the Task 1 diff without staging it**

Run:

```powershell
git diff --check -- .env.example backend/app/core/config.py backend/tests/test_config.py
git diff -- .env.example backend/app/core/config.py backend/tests/test_config.py
```

Expected: no whitespace errors; diff contains only the explicit transport configuration and obsolete body-size setting removal. Do not commit without user authorization.

---

### Task 2: Refactor Link Fetching to Stream Status Without Consuming Bodies

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_link_checker.py`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: `Settings.WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED: bool` from Task 1.
- Produces: `WorkLinkFetchResult(status_code: int, final_url: str, redirect_urls: tuple[str, ...])` with no metadata payload.
- Produces: `fetch_work_page(url: str) -> WorkLinkFetchResult`, selecting proxy-first or explicit direct transport and never consuming the response body.
- Preserves: `execute_work_link_check(work_id: int, dispatch_token: str | None = None) -> None` public service signature.

- [ ] **Step 1: Add failing transport-selection and no-body tests**

Replace body-parsing fetch tests with fakes that fail if any body API is used:

```python
def test_fetch_work_page_direct_mode_does_not_consume_response_body(monkeypatch):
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

    result = work_link_checker.fetch_work_page("https://example.com/article")

    assert "proxy" not in captured_kwargs
    assert response.closed is True
    assert result == WorkLinkFetchResult(
        status_code=200,
        final_url="https://example.com/article",
        redirect_urls=(),
    )
```

Add these separate cases:

```python
def test_fetch_work_page_rejects_missing_proxy_and_disabled_direct_mode(monkeypatch):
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
    monkeypatch.setattr(
        work_link_checker.httpx,
        "Client",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("client must not be constructed")
        ),
    )

    with pytest.raises(RuntimeError, match="显式直连模式"):
        work_link_checker.fetch_work_page("https://example.com/article")


def test_fetch_work_page_prefers_controlled_proxy_when_both_modes_are_enabled(
    monkeypatch,
):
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


def test_fetch_work_page_rejects_proxy_without_declared_hard_timeout(monkeypatch):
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

    with pytest.raises(RuntimeError, match="硬墙钟超时"):
        work_link_checker.fetch_work_page("https://example.com/article")


def test_fetch_work_page_closes_each_redirect_response_without_reading_body(
    monkeypatch,
):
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

    responses = [
        FakeResponse(302, {"location": "/moved"}),
        FakeResponse(403, {}),
    ]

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

    first, second = responses
    result = work_link_checker.fetch_work_page("https://example.com/article")

    assert first.closed is True
    assert second.closed is True
    assert result.final_url == "https://example.com/moved"
    assert result.redirect_urls == ("https://example.com/moved",)
```

Add dangerous-redirect and total-deadline tests:

```python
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
):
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


def test_fetch_work_page_stops_between_redirects_at_total_deadline(monkeypatch):
    from app.geo_monitoring.services import work_link_checker

    calls = []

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
    ticks = iter((0.0, 1.0, 2.0, 11.0))
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: settings)
    monkeypatch.setattr(work_link_checker, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(work_link_checker.httpx, "Client", FakeClient)

    with pytest.raises(TimeoutError, match="超过总时限"):
        work_link_checker.fetch_work_page("https://example.com/article")

    assert calls == [("GET", "https://example.com/article")]
```

- [ ] **Step 2: Add failing persistence tests for status meaning and metadata preservation**

Update all existing `WorkLinkFetchResult` fixtures to remove `metadata=...`. Replace HTML parser/canonical/publication tests with these actor-level assertions:

```python
@pytest.mark.parametrize("status_code", [200, 204, 401, 403, 405, 429])
def test_link_check_treats_http_presence_statuses_as_normal(
    session_factory, project_id, monkeypatch, status_code
):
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
        assert work.link_status == "normal"
        assert work.last_http_status == status_code
```

```python
def test_link_check_does_not_clear_existing_page_metadata(
    session_factory, project_id, monkeypatch
):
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
```

Add explicit status-transition tests:

```python
@pytest.mark.parametrize("status_code", [404, 410])
def test_link_check_treats_explicit_absence_as_invalid(
    session_factory, project_id, monkeypatch, status_code
):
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
):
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
```

Retain and update the existing focused cases proving:

- `404` and `410` follow the existing consecutive-failure transition to `invalid`.
- `500` and request exceptions remain or become `unknown` only under the existing consecutive-failure rules.
- same-site redirect aliases and effective-domain classification still work.
- cross-site redirects do not change attribution or add aliases.
- dispatch-token claiming, lease protection, tenant isolation, and first transient failure behavior remain unchanged.

Add an API characterization test showing that URL access remains asynchronous:

```python
def test_batch_add_only_enqueues_link_check_without_fetching_inline(
    client, project_id, monkeypatch
):
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_tracking import check_tracked_work_link

    sent_work_ids = []
    monkeypatch.setattr(
        work_citation_tracking,
        "get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
        ),
    )
    monkeypatch.setattr(
        check_tracked_work_link,
        "send",
        lambda work_id: sent_work_ids.append(work_id),
    )
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: (_ for _ in ()).throw(
            AssertionError("API request must not fetch the target URL inline")
        ),
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "异步检查文章",
                    "url": "https://example.com/async-status-check",
                }
            ]
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["link_check_queued"] is True
    assert sent_work_ids == [data["items"][0]["work_id"]]
```

- [ ] **Step 3: Run the checker tests and verify Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "work_link or link_check or async_status_check" --basetemp .pytest-tmp\work-link-red
```

Expected: FAIL because direct mode is rejected, the current implementation calls `iter_bytes()`, fetch results still require metadata, and successful checks currently execute metadata mutation logic.

- [ ] **Step 4: Implement transport selection and the status-only fetch result**

Change the result model to:

```python
@dataclass(frozen=True, slots=True)
class WorkLinkFetchResult:
    status_code: int
    final_url: str
    redirect_urls: tuple[str, ...]
```

Delete the production-only HTML metadata machinery from this module: `_MetadataParser`, `WorkPageMetadata`, `extract_html_metadata`, `_parse_datetime`, `_json_ld_objects`, `_should_update_published_at`, metadata priority constants, and their unused imports. Keep URL normalization, same-domain checks, alias persistence, domain classification, lease handling, and status write-back.

Select client kwargs without passing `proxy=None`:

```python
client_kwargs: dict[str, object] = {
    "timeout": httpx.Timeout(timeout_seconds),
    "follow_redirects": False,
    "headers": {"User-Agent": "GEO-Platform-WorkLinkChecker/1.0"},
}
if settings.WORK_TRACKING_LINK_CHECK_PROXY_URL:
    if not settings.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF:
        raise RuntimeError("作品链接检查代理未声明具备 SSRF 与 DNS rebinding 防护")
    if not settings.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT:
        raise RuntimeError("作品链接检查代理未声明具备硬墙钟超时防护")
    client_kwargs["proxy"] = settings.WORK_TRACKING_LINK_CHECK_PROXY_URL
elif not settings.WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED:
    raise RuntimeError("作品链接检查未配置受控代理或显式直连模式")
```

Inside each `client.stream("GET", current)` context, read only `response.status_code` and, for redirect statuses, `response.headers.get("location")`. Return the final status immediately from inside the context; context exit closes the response. Delete the chunk loop, response-size enforcement, body concatenation, content-type access, and metadata extraction.

Keep `validate_public_http_url(current, resolve_dns=False)` for syntax, credentials, hostname form, explicit IP, internal hostname suffix, and port checks. Do not add DNS resolution in direct mode; the accepted design does not claim DNS/SSRF isolation.

- [ ] **Step 5: Remove metadata mutation while preserving redirect facts**

In the successful `2xx` write-back block:

- remove canonical discovery and canonical alias creation;
- never assign `work.canonical_url`, `work.source_name`, `work.published_at`, or `work.published_at_source`;
- continue adding same-site redirect aliases;
- derive `effective_key` from `result.final_url` when it is same-site, otherwise from `source_url`;
- retain domain classification and tenant-scoped propagation exactly as currently implemented.

This must preserve old stored metadata rather than setting it to `None`.

- [ ] **Step 6: Emit the direct-mode warning once without logging URLs**

Add a module logger and an `@lru_cache(maxsize=2)` helper:

```python
@lru_cache(maxsize=2)
def _log_link_check_mode_once(mode: str) -> None:
    if mode == "direct":
        logger.warning(
            "作品链接检查使用直连模式：仅判断 HTTP 状态，不读取正文，且不提供出网安全隔离保证"
        )
    else:
        logger.info("作品链接检查使用受控代理模式")
```

Call it after transport validation and before constructing the client. Tests using `caplog` must clear the helper cache and assert that neither the checked URL nor proxy credentials are logged.

Add this exact log-safety test:

```python
def test_direct_mode_warning_does_not_log_checked_url_or_credentials(caplog):
    from app.geo_monitoring.services import work_link_checker

    work_link_checker._log_link_check_mode_once.cache_clear()
    with caplog.at_level("WARNING"):
        work_link_checker._log_link_check_mode_once("direct")

    rendered = caplog.text
    assert "直连模式" in rendered
    assert "https://example.com/private?token=secret" not in rendered
    assert "proxy-user:proxy-password" not in rendered
```

- [ ] **Step 7: Run checker tests and verify Green**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "work_link or link_check or async_status_check" --basetemp .pytest-tmp\work-link-green
```

Expected: all tests PASS; no test accesses real network or DNS.

- [ ] **Step 8: Run adjacent worker and scheduler regressions**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_run_citation_tracking_actor.py backend\tests\scheduler\test_schedule_jobs.py --basetemp .pytest-tmp\work-link-adjacent
```

Expected: all tests PASS; queue registration and run-stage behavior remain unchanged.

- [ ] **Step 9: Review the Task 2 diff without staging it**

Run:

```powershell
git diff --check -- backend/app/geo_monitoring/services/work_link_checker.py backend/tests/geo_monitoring/test_work_link_checker.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git diff -- backend/app/geo_monitoring/services/work_link_checker.py backend/tests/geo_monitoring/test_work_link_checker.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
```

Expected: no whitespace errors; there is no body-read call or metadata clearing assignment in the link-check execution path. Do not commit without user authorization.

---

### Task 3: Update Deployment and Product Documentation

**Files:**
- Modify: `README.md`
- Modify: `docs/geo-monitor/设计文档.md`
- Modify: `docs/geo-monitor/AI应用监测平台操作手册.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Create: `docs/change-notes/work-link-direct-stream-status-check.md`

**Interfaces:**
- Consumes: exact configuration and status behavior implemented by Tasks 1–2.
- Produces: one monitoring-domain change-note for integration and deployment operators.

- [ ] **Step 1: Update current documentation statements**

Replace controlled-proxy-only statements with these exact operational facts wherever applicable:

- default remains `WORK_TRACKING_LINK_CHECK_ENABLED=false`;
- proxy mode remains preferred and takes precedence when configured;
- no-proxy deployments must explicitly set `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=true`;
- direct mode sends streaming `GET`, reads status plus redirect headers, and does not actively consume the response body;
- `2xx/401/403/405/429` means HTTP-level present, `404/410` means explicitly absent under existing failure thresholds, and other failures mean unable to confirm;
- soft 404 and other content-level invalidity are intentionally not detected;
- previous canonical, site-name, publication-time, and alias data remain stored, while new body-derived metadata is no longer discovered;
- rollback closes direct or global link checking and requires no database downgrade.

Do not edit `docs/API接口文档.md` or `docs/原型功能_API映射整合精简版.md`: request/response schemas, routes, error codes, and page coverage do not change.

- [ ] **Step 2: Create the monitoring change-note**

Create `docs/change-notes/work-link-direct-stream-status-check.md` with these sections:

```markdown
# 作品链接直连流式状态检查

## 变更摘要
## 接口与状态口径影响
## 配置与部署影响
## 数据库与历史数据影响
## 安全边界
## 测试与验证
## 回滚
```

State explicitly that there is no API schema change and no migration. Under verification, record only commands actually run and their real results; do not copy expected counts from this plan.

- [ ] **Step 3: Perform documentation-only checks**

Run:

```powershell
rg -n "必须.*受控代理|MAX_RESPONSE_BYTES|读取.*正文|canonical|软 404|DIRECT_ENABLED" README.md .env.example docs/geo-monitor docs/change-notes/work-link-direct-stream-status-check.md
rg -n "https?://[^ ]*(token|key|password)=" README.md .env.example docs/geo-monitor docs/change-notes/work-link-direct-stream-status-check.md
git diff --check -- README.md .env.example docs/geo-monitor docs/change-notes/work-link-direct-stream-status-check.md
```

Expected: no stale statement that a proxy is the only supported mode; obsolete response-body-size configuration is absent; no secret-bearing URL; no whitespace errors.

- [ ] **Step 4: Review the documentation diff without staging it**

Run:

```powershell
git diff -- README.md .env.example docs/geo-monitor docs/change-notes/work-link-direct-stream-status-check.md
```

Expected: documentation matches implemented facts and does not modify unrelated historical material. Do not commit without user authorization.

---

### Task 4: Run Final Verification and Inspect Scope

**Files:**
- Verify all files listed above; modify only to fix failures attributable to this feature.

**Interfaces:**
- Consumes: Tasks 1–3 completed and individually green.
- Produces: fresh verification evidence suitable for the change-note and final handoff.

- [ ] **Step 1: Run the combined focused regression**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\worker\test_run_citation_tracking_actor.py backend\tests\scheduler\test_schedule_jobs.py --basetemp .pytest-tmp\work-link-final
```

Expected: all selected tests PASS. If unrelated dirty-worktree failures occur, record their exact failure and prove whether the changed files are involved before changing anything.

- [ ] **Step 2: Verify that production code cannot consume the response body**

Run:

```powershell
rg -n "response\.(read|content|text|json)|iter_bytes|extract_html_metadata|HTMLParser|WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES" backend/app/geo_monitoring/services/work_link_checker.py backend/app/core/config.py .env.example
```

Expected: no matches. `response.headers` and `response.status_code` remain allowed.

- [ ] **Step 3: Run syntax/static checks available in the repository**

Run:

```powershell
backend\.venv\Scripts\python.exe -m compileall -q backend\app\core\config.py backend\app\geo_monitoring\services\work_link_checker.py backend\tests\test_config.py backend\tests\geo_monitoring\test_work_link_checker.py
git diff --check
```

Expected: both commands exit 0.

- [ ] **Step 4: Check and synchronize CodeGraph only when available**

Run:

```powershell
if (Test-Path .codegraph) {
    codegraph status
    codegraph sync
    codegraph status
} else {
    Write-Output "CodeGraph skipped: repository has no .codegraph index"
}
```

Expected: index is synchronized when present; otherwise record the explicit skip without initializing an index.

- [ ] **Step 5: Record fresh verification evidence in the change-note**

Update only `## 测试与验证` in `docs/change-notes/work-link-direct-stream-status-check.md` with command names, actual pass/fail counts, and the CodeGraph outcome. Never report an unexecuted command as passing.

- [ ] **Step 6: Inspect final scope and sensitive data**

Run:

```powershell
git status --short
git diff --stat
git diff --check
git diff -- .env.example backend/app/core/config.py backend/app/geo_monitoring/services/work_link_checker.py backend/tests/test_config.py backend/tests/geo_monitoring/test_work_link_checker.py README.md docs/geo-monitor docs/change-notes/work-link-direct-stream-status-check.md docs/superpowers/specs/2026-08-12-work-link-direct-stream-status-check-design.md docs/superpowers/plans/2026-08-12-work-link-direct-stream-status-check.md
```

Expected: feature files match the approved design, unrelated existing changes remain untouched, no credentials or mojibake were introduced, and there are no staged files or commits created by this plan.

## Post-implementation Review Hardening (2026-08-12)

The findings-first review added two transport invariants without changing the accepted direct-mode risk model:

- construct `httpx.Client` with `trust_env=False`, so ambient proxy variables and `.netrc` credentials cannot silently alter the selected direct/proxy transport;
- use the normalized URL returned by `validate_public_http_url` for the initial request, every redirect request, `final_url`, and persisted redirect aliases.

Both changes were implemented with focused Red-Green tests. The worker actor docstring was also corrected to describe HTTP status write-back rather than removed body-derived metadata extraction.

Execution status: the feature-focused suite is green. The previously recorded repository-wide failure in `backend/tests/worker/test_collection_actor.py::test_cancelled_run_skips_external_api` was subsequently authorized for repair and fixed through the Run-finalization plan's narrow cancelled-claim exception. The fresh repository-wide result is `3027 passed, 262 skipped, 0 failed`.

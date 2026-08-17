"""按组合 Worker：认领、抓取台账、guide、原子计数、fencing 与进程级 Chromium。"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx

from sqlalchemy import select

from app.geo_generate.agents.chromium_process_runtime import (
    get_process_playwright_runtime,
    reset_process_playwright_runtime_for_tests,
)
from app.geo_generate.agents.fetch_security import UrlSecurityPolicy
from app.geo_generate.agents.fetch_tool import FetchOutcome
from app.geo_generate.agents.playwright_runtime import PlaywrightRuntime
from app.geo_generate.agents.skeleton_agent import ComboResult, FetchSummary
from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.prompts import SKELETON_PROMPT_VERSION
from app.geo_generate.services.skeleton.classification import CLASSIFICATION_PROMPT_VERSION
from app.geo_generate.services.skeleton import combo_execution as combo_execution_mod
from app.geo_generate.services.skeleton.combo_execution import execute_combo_task
from app.geo_monitoring.models import MonitorProject
from tests.geo_generate.skeleton.test_playwright_runtime import FakePlaywrightFactory

NOW = datetime(2026, 8, 13, 12, 0, 0)
WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)
CODE_HOWTO = SKELETON_ARTICLE_TYPES[0].code
CODE_FAQ = SKELETON_ARTICLE_TYPES[6].code
FROZEN_AGENT = "frozen-agent"
LIVE_AGENT = "live-settings-agent"
MD_OK = "# 骨架分析\n\n- 共同特征：示例\n"
URL_A = "https://a.example/howto"
URL_B = "https://b.example/faq"


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _snapshot_url(url: str) -> dict:
    return {
        "url": url,
        "normalized_url": url,
        "title": f"title-{url}",
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "quoted_texts": [f"quote-{url}"],
    }


def _create_project(db, *, name: str = "skel-combo") -> MonitorProject:
    row = MonitorProject(project_name=name, status="active", tenant_id=9)
    db.add(row)
    db.flush()
    return row


def _seed_run(db, project: MonitorProject, **overrides) -> SkeletonAnalysisRun:
    params = overrides.pop(
        "params",
        {
            "agent_model": FROZEN_AGENT,
            "agent_max_steps": 7,
            "fetch_timeout_seconds": 11,
            "fetch_max_bytes": 12345,
            "fetch_max_chars": 800,
            "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
            "prompt_version": SKELETON_PROMPT_VERSION,
        },
    )
    run = skeleton_repo.create_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params=params,
    )
    run.status = "running"
    for key, value in overrides.items():
        setattr(run, key, value)
    db.flush()
    return run


def _classification_row(
    run: SkeletonAnalysisRun, url: str, *, type_code: str
) -> dict:
    return {
        "run_id": run.id,
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "normalized_domain": url.split("/")[2],
        "site_name": f"站点-{url.split('/')[2]}",
        "url": url,
        "normalized_url": url,
        "url_hash": _url_hash(url),
        "title": f"title-{url}",
        "article_type_code": type_code,
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "quoted_texts": [f"quote-{url}"],
        "model_name": "frozen-classify",
        "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
    }


def _combo_task_row(
    run: SkeletonAnalysisRun,
    *,
    domain: str,
    type_code: str,
    type_name: str,
    urls: list[str],
    **overrides,
) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "site_name": f"站点-{domain}",
        "article_type_code": type_code,
        "article_type_name": type_name,
        "input_snapshot": {
            "urls": [_snapshot_url(url) for url in urls],
        },
        "status": "pending",
    }
    row.update(overrides)
    return row


def _seed_combo(
    db,
    *,
    url: str = URL_A,
    type_code: str = CODE_HOWTO,
    extra_combos: list[tuple[str, str, str]] | None = None,
    run_overrides: dict | None = None,
    task_overrides: dict | None = None,
    project: MonitorProject | None = None,
) -> tuple[SkeletonAnalysisRun, SkeletonTask]:
    project = project or _create_project(db)
    extras = extra_combos or []
    domain = url.split("/")[2]
    type_name = next(item.name for item in SKELETON_ARTICLE_TYPES if item.code == type_code)
    combo_total = 1 + len(extras)
    run = _seed_run(
        db,
        project,
        source_count=combo_total,
        url_total=combo_total,
        url_classified=combo_total,
        combo_total=combo_total,
        **(run_overrides or {}),
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": run.tenant_id,
                "kind": "classification",
                "normalized_domain": domain,
                "site_name": f"站点-{domain}",
                "input_snapshot": {"urls": []},
                "status": "succeeded",
            }
        ],
    )
    skeleton_repo.bulk_insert_classifications(
        db, [_classification_row(run, url, type_code=type_code)]
    )
    created = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task_row(
                run,
                domain=domain,
                type_code=type_code,
                type_name=type_name,
                urls=[url],
                **(task_overrides or {}),
            )
        ],
    )
    for extra_url, extra_code, extra_name in extras:
        extra_domain = extra_url.split("/")[2]
        skeleton_repo.bulk_insert_classifications(
            db, [_classification_row(run, extra_url, type_code=extra_code)]
        )
        tasks_repo.insert_combo_tasks(
            db,
            [
                _combo_task_row(
                    run,
                    domain=extra_domain,
                    type_code=extra_code,
                    type_name=extra_name,
                    urls=[extra_url],
                )
            ],
        )
    db.commit()
    db.refresh(run)
    db.refresh(created[0])
    return run, created[0]


def _refresh_task(db, task_id: int) -> SkeletonTask:
    db.expire_all()
    row = db.get(SkeletonTask, task_id)
    assert row is not None
    return row


def _guides(db, run_id: int) -> list[SkeletonArticleGuide]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonArticleGuide)
            .join(
                SkeletonTask,
                SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
            )
            .where(
                SkeletonTask.run_id == run_id,
                SkeletonTask.kind == "combo",
                SkeletonTask.is_deleted.is_(False),
                SkeletonArticleGuide.is_deleted.is_(False),
            )
            .order_by(SkeletonArticleGuide.id.asc())
        )
        .scalars()
        .all()
    )


def _classifications(db, run_id: int) -> list[SkeletonUrlClassification]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonUrlClassification)
            .where(
                SkeletonUrlClassification.run_id == run_id,
                SkeletonUrlClassification.is_deleted.is_(False),
            )
            .order_by(SkeletonUrlClassification.id.asc())
        )
        .scalars()
        .all()
    )


def _success_result() -> ComboResult:
    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown=MD_OK,
        fetch_summary=FetchSummary(
            total=1,
            attempted=1,
            succeeded=1,
            skipped=0,
            method_counts={"trafilatura": 1},
        ),
    )


def _skipped_result(reason: str = "all_urls_fetch_failed") -> ComboResult:
    return ComboResult(
        status="skipped",
        skip_reason=reason,
        markdown=None,
        fetch_summary=FetchSummary(
            total=1,
            attempted=1,
            succeeded=0,
            skipped=1,
            method_counts={},
        ),
    )


class SuccessFetcher:
    def __init__(self, *, runtime: Any = None, security_policy: Any = None, **_kwargs):
        self.runtime = runtime
        self.security_policy = security_policy
        self.calls: list[str] = []

    async def fetch_once(
        self, url: str, *, quoted_texts: tuple[str, ...] = ()
    ) -> FetchOutcome:
        self.calls.append(url)
        if self.runtime is not None and self.security_policy is not None:
            await self.runtime.render_html(url, security_policy=self.security_policy)
        return FetchOutcome.success(url=url, method="trafilatura", text=f"body-{url}")


class RecordingRuntime:
    def __init__(self) -> None:
        self.closed = False
        self.policies: list[set[str]] = []
        self.urls: list[str] = []

    async def render_html(self, url: str, *, security_policy: UrlSecurityPolicy):
        self.urls.append(url)
        self.policies.append(set(security_policy._allowed_urls))
        return SimpleNamespace(final_url=url, title="", html="", aborted_requests=[])

    async def aclose(self) -> None:
        self.closed = True


def _install_analyze(monkeypatch, *, result: ComboResult | None = None, raise_exc=None):
    captured: dict[str, Any] = {}

    async def _fake_analyze(**kwargs: Any) -> tuple[ComboResult, list[FetchOutcome], list[str]]:
        captured["kwargs"] = kwargs
        combo = kwargs["combo"]
        if raise_exc is not None:
            raise raise_exc
        allowed = {item.url for item in combo.urls}
        policy = UrlSecurityPolicy(allowed, combo_execution_mod._default_dns_resolver)
        fetcher_factory = kwargs["fetcher_factory"]
        assert fetcher_factory is not None
        fetcher = fetcher_factory(
            runtime=kwargs["runtime"],
            security_policy=policy,
            http_client=None,
            allowed_urls=allowed,
        )
        outcomes: list[FetchOutcome] = []
        for item in combo.urls:
            outcome = await fetcher.fetch_once(
                item.url, quoted_texts=tuple(item.quoted_texts)
            )
            outcomes.append(outcome)
        assert result is not None
        return result, outcomes, []

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._analyze_combo_async",
        _fake_analyze,
    )
    # 组合执行已被 stub，synthesize LLM 仅作为 model_name 来源注入，避免无配置报错
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )
    return captured


def _live_settings() -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_LLM_MODEL=LIVE_AGENT,
        GEO_GENERATE_SKELETON_AGENT_MAX_STEPS=999,
        GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS=99,
        GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS=2100,
        GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS=2,
    )


def test_execute_combo_task_success_writes_fetch_guide_and_finalizes(
    db, session_factory, monkeypatch
):
    run, task = _seed_combo(db)
    captured = _install_analyze(monkeypatch, result=_success_result())
    fetchers: list[SuccessFetcher] = []

    def _factory(**kwargs):
        fetcher = SuccessFetcher(**kwargs)
        fetchers.append(fetcher)
        return fetcher

    outcome = execute_combo_task(
        session_factory,
        task.id,
        agent_model=object(),
        fetcher_factory=_factory,
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )

    assert outcome == "succeeded"
    assert captured["kwargs"]["fetch_timeout"] == 11
    assert captured["kwargs"]["llm"] is not None
    rows = _classifications(db, run.id)
    assert len(rows) == 1
    assert rows[0].fetch_status == "succeeded"
    assert rows[0].fetch_method == "trafilatura"
    guides = _guides(db, run.id)
    assert len(guides) == 1
    guide = guides[0]
    assert guide.skeleton_task_id == task.id
    assert guide.status == "succeeded"
    assert guide.guide_markdown == MD_OK
    assert guide.model_name == FROZEN_AGENT
    # run_id 由仓库按 skeleton_task_id 推导冗余（0010 起回升）
    assert guide.run_id == run.id
    assert not hasattr(guide, "normalized_domain")
    assert not hasattr(guide, "fetch_attempted")
    assert not hasattr(guide, "fetch_skipped")
    assert guide.fetch_total == 1
    assert guide.fetch_succeeded == 1
    refreshed_task = _refresh_task(db, task.id)
    assert refreshed_task.status == "succeeded"
    assert refreshed_task.lease_expires_at is None
    assert refreshed_task.error_summary is None
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_skipped == 0
    assert refreshed.combo_failed == 0
    assert refreshed.status == "succeeded"
    assert refreshed.completed_at is not None


def test_execute_combo_task_business_skip_succeeds_task(
    db, session_factory, monkeypatch
):
    run, task = _seed_combo(
        db,
        extra_combos=[(URL_B, CODE_FAQ, "问答类")],
    )
    _install_analyze(monkeypatch, result=_skipped_result("all_urls_fetch_failed"))

    def _factory(**kwargs):
        return SuccessFetcher(**kwargs)

    outcome = execute_combo_task(
        session_factory,
        task.id,
        agent_model=object(),
        fetcher_factory=_factory,
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )

    assert outcome == "succeeded"
    guides = _guides(db, run.id)
    assert len(guides) == 1
    assert guides[0].skeleton_task_id == task.id
    assert guides[0].status == "skipped"
    assert guides[0].skip_reason == "all_urls_fetch_failed"
    assert guides[0].guide_markdown is None
    assert not hasattr(guides[0], "fetch_attempted")
    assert not hasattr(guides[0], "fetch_skipped")
    assert _refresh_task(db, task.id).status == "succeeded"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_skipped == 1
    assert refreshed.combo_failed == 0
    assert refreshed.combo_succeeded == 0
    assert refreshed.status == "running"
    sibling = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()
    assert sibling.status == "pending"


def test_execute_combo_task_infra_failure_fails_without_succeeded_guide(
    db, session_factory, monkeypatch
):
    run, task = _seed_combo(
        db,
        extra_combos=[(URL_B, CODE_FAQ, "问答类")],
    )
    _install_analyze(monkeypatch, result=_success_result(), raise_exc=RuntimeError("chromium-down"))

    outcome = execute_combo_task(
        session_factory,
        task.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )

    assert outcome == "failed"
    assert _guides(db, run.id) == []
    failed_task = _refresh_task(db, task.id)
    assert failed_task.status == "failed"
    assert failed_task.error_summary is not None
    assert failed_task.error_summary["exc_type"] == "RuntimeError"
    assert "chromium-down" in (failed_task.error_summary.get("detail") or "")
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_failed == 1
    assert refreshed.combo_succeeded == 0
    assert refreshed.combo_skipped == 0
    assert refreshed.status == "running"
    rows = _classifications(db, run.id)
    assert all(row.fetch_status == "not_attempted" for row in rows)


def test_late_combo_attempt_fenced_does_not_duplicate_guide(
    db, session_factory, monkeypatch
):
    run, task = _seed_combo(db)
    nested_outcome: list[str] = []
    runtime = RecordingRuntime()
    provider_started = False
    _install_analyze(monkeypatch, result=_success_result())

    def _provider():
        nonlocal provider_started
        if not provider_started:
            provider_started = True
            write = session_factory()
            try:
                live = write.get(SkeletonTask, task.id)
                assert live is not None and live.lease_expires_at is not None
                expired_now = live.lease_expires_at + timedelta(seconds=1)
                tasks_repo.reset_expired_to_pending(
                    write, task.id, now=expired_now
                )
                write.commit()
            finally:
                write.close()
            nested_outcome.append(
                execute_combo_task(
                    session_factory,
                    task.id,
                    agent_model=object(),
                    fetcher_factory=lambda **_k: SuccessFetcher(),
                    chromium_provider=_provider,
                    settings=_live_settings(),
                )
            )
        return runtime

    outcome = execute_combo_task(
        session_factory,
        task.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=_provider,
        settings=_live_settings(),
    )

    assert nested_outcome == ["succeeded"]
    assert outcome == "skipped"
    assert len(_guides(db, run.id)) == 1
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_failed == 0
    assert _refresh_task(db, task.id).attempt_count == 2


def test_duplicate_terminal_soft_deleted_combo_returns_skipped(
    db, session_factory, monkeypatch
):
    run, pending = _seed_combo(
        db,
        extra_combos=[
            (URL_B, CODE_FAQ, "问答类"),
            ("https://gone.example/x", CODE_HOWTO, "攻略类"),
        ],
    )
    terminal = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()
    terminal.status = "succeeded"
    deleted = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == "gone.example",
        )
    ).scalar_one()
    deleted.is_deleted = True
    db.commit()
    _install_analyze(monkeypatch, result=_success_result())

    first = execute_combo_task(
        session_factory,
        pending.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )
    second = execute_combo_task(
        session_factory,
        pending.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )
    terminal_outcome = execute_combo_task(
        session_factory,
        terminal.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )
    deleted_outcome = execute_combo_task(
        session_factory,
        deleted.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )

    assert first == "succeeded"
    assert second == "skipped"
    assert terminal_outcome == "skipped"
    assert deleted_outcome == "skipped"
    assert len(_guides(db, run.id)) == 1


def test_two_combos_success_and_failure_are_independent(
    db, session_factory, monkeypatch
):
    run, first_task = _seed_combo(
        db, extra_combos=[(URL_B, CODE_FAQ, "问答类")]
    )
    second_task = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()

    _install_analyze(monkeypatch, result=_success_result())
    first_outcome = execute_combo_task(
        session_factory,
        first_task.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )
    _install_analyze(
        monkeypatch, result=_success_result(), raise_exc=RuntimeError("lease-exhausted")
    )
    second_outcome = execute_combo_task(
        session_factory,
        second_task.id,
        agent_model=object(),
        fetcher_factory=lambda **_k: SuccessFetcher(),
        chromium_provider=lambda: RecordingRuntime(),
        settings=_live_settings(),
    )

    assert first_outcome == "succeeded"
    assert second_outcome == "failed"
    guides = _guides(db, run.id)
    assert len(guides) == 1
    assert guides[0].status == "succeeded"
    assert guides[0].skeleton_task_id == first_task.id
    assert _refresh_task(db, first_task.id).status == "succeeded"
    assert _refresh_task(db, second_task.id).status == "failed"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_failed == 1
    assert refreshed.combo_skipped == 0
    assert refreshed.status == "partial_success"


def test_chromium_provider_reuses_runtime_with_per_combo_allowlist(
    db, session_factory, monkeypatch
):
    run, first_task = _seed_combo(
        db, extra_combos=[(URL_B, CODE_FAQ, "问答类")]
    )
    second_task = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()
    runtime = RecordingRuntime()
    seen_runtimes: list[Any] = []
    seen_policies: list[set[str]] = []
    _install_analyze(monkeypatch, result=_success_result())

    def _factory(*, runtime: Any, security_policy: UrlSecurityPolicy, **_kwargs):
        seen_runtimes.append(runtime)
        seen_policies.append(set(security_policy._allowed_urls))
        return SuccessFetcher(runtime=runtime, security_policy=security_policy)

    def _provider():
        return runtime

    first = execute_combo_task(
        session_factory,
        first_task.id,
        agent_model=object(),
        fetcher_factory=_factory,
        chromium_provider=_provider,
        settings=_live_settings(),
    )
    second = execute_combo_task(
        session_factory,
        second_task.id,
        agent_model=object(),
        fetcher_factory=_factory,
        chromium_provider=_provider,
        settings=_live_settings(),
    )

    assert first == "succeeded"
    assert second == "succeeded"
    assert seen_runtimes == [runtime, runtime]
    assert seen_policies[0] == {URL_A}
    assert seen_policies[1] == {URL_B}
    assert runtime.urls == [URL_A, URL_B]
    assert runtime.policies[0] == {URL_A}
    assert runtime.policies[1] == {URL_B}
    assert runtime.closed is False
    db.expire_all()
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.status == "succeeded"
    assert refreshed.combo_succeeded == 2


def test_two_combos_reuse_process_loop_chromium(db, session_factory, monkeypatch):
    """真实 PlaywrightRuntime + Fake Chromium：两条 combo 共用同一 loop，只 launch 一次。"""
    reset_process_playwright_runtime_for_tests()
    fake = FakePlaywrightFactory()
    running_loops: list[asyncio.AbstractEventLoop] = []

    monkeypatch.setattr(
        "app.geo_generate.agents.chromium_process_runtime._build_runtime",
        lambda _settings: PlaywrightRuntime(
            timeout_seconds=5,
            concurrency=1,
            max_html_bytes=1_000,
            factory=fake,
        ),
    )

    async def _public_resolver(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._default_dns_resolver",
        _public_resolver,
    )
    _install_analyze(monkeypatch, result=_success_result())
    run, first_task = _seed_combo(db, extra_combos=[(URL_B, CODE_FAQ, "问答类")])
    second_task = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()

    class _LoopProbeRuntime:
        def __init__(self, inner: PlaywrightRuntime) -> None:
            self._inner = inner

        async def render_html(self, url: str, *, security_policy: UrlSecurityPolicy):
            running_loops.append(asyncio.get_running_loop())
            return await self._inner.render_html(url, security_policy=security_policy)

    def _factory(*, runtime: Any, security_policy: UrlSecurityPolicy, **_kwargs):
        return SuccessFetcher(runtime=runtime, security_policy=security_policy)

    def _provider():
        return _LoopProbeRuntime(get_process_playwright_runtime(settings=_live_settings()))

    try:
        first = execute_combo_task(
            session_factory,
            first_task.id,
            agent_model=object(),
            fetcher_factory=_factory,
            chromium_provider=_provider,
            settings=_live_settings(),
        )
        second = execute_combo_task(
            session_factory,
            second_task.id,
            agent_model=object(),
            fetcher_factory=_factory,
            chromium_provider=_provider,
            settings=_live_settings(),
        )
    finally:
        reset_process_playwright_runtime_for_tests()

    assert first == "succeeded"
    assert second == "succeeded"
    assert fake.browser_launches == 1
    assert fake.browser_closed is False
    assert len(running_loops) == 2
    assert running_loops[0] is running_loops[1]
    assert not running_loops[0].is_closed()


def test_combo_task_without_settings_builds_llm_from_global_config(
    db, session_factory, monkeypatch
):
    """回归：actor 无参调用（settings=None）时组合任务须用全局配置构建 synthesize LLM。

    修复前 _cfg(None) 返回空 SimpleNamespace，GenerateLlm.from_settings 访问
    GEO_GENERATE_LLM_BASE_URL 抛 AttributeError，任务落库 combo_failed。
    """
    run, task = _seed_combo(db)
    captured_cfg: dict[str, Any] = {}

    async def _fake_analyze(
        **kwargs: Any,
    ) -> tuple[ComboResult, list[FetchOutcome], list[str]]:
        combo = kwargs["combo"]
        allowed = {item.url for item in combo.urls}
        fetcher = kwargs["fetcher_factory"](
            runtime=kwargs["runtime"],
            security_policy=UrlSecurityPolicy(
                allowed, combo_execution_mod._default_dns_resolver
            ),
            http_client=None,
            allowed_urls=allowed,
        )
        outcomes = [
            await fetcher.fetch_once(
                item.url, quoted_texts=tuple(item.quoted_texts)
            )
            for item in combo.urls
        ]
        return _success_result(), outcomes, []

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._analyze_combo_async",
        _fake_analyze,
    )

    def _fake_from_settings(cls, cfg, **kwargs: Any) -> Any:
        captured_cfg["cfg"] = cfg
        return SimpleNamespace(model=FROZEN_AGENT)

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution.GenerateLlm.from_settings",
        classmethod(_fake_from_settings),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        agent_model=object(),
        fetcher_factory=SuccessFetcher,
        chromium_provider=lambda: RecordingRuntime(),
    )

    assert outcome == "succeeded"
    assert hasattr(captured_cfg["cfg"], "GEO_GENERATE_LLM_BASE_URL")


def test_build_fetch_http_client_carries_browser_headers():
    """抓取 httpx 客户端必须携带浏览器 UA：trip.com 系站点由 Whaleguard WAF
    防护，无 UA 请求直接 432 拦截导致 all_urls_fetch_failed。"""
    import asyncio

    async def _check() -> None:
        client = combo_execution_mod._build_fetch_http_client(httpx.Timeout(20.0))
        try:
            ua = client.headers.get("User-Agent", "")
            assert "Mozilla/5.0" in ua, f"缺少浏览器 UA: {ua!r}"
            assert "Chrome/" in ua, f"UA 不含 Chrome 标识: {ua!r}"
        finally:
            await client.aclose()

    asyncio.run(_check())

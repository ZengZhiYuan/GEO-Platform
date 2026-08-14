"""骨架分析 Pipeline：状态机、事务边界与 Playwright 资源关闭。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.geo_generate.agents.skeleton_agent import ComboResult, FetchSummary
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services import skeleton_pipeline as pipeline_mod
from app.geo_generate.services.skeleton_citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton_classification import (
    CLASSIFICATION_PROMPT_VERSION,
)
from app.geo_generate.services.skeleton_pipeline import (
    _url_hash,
    create_skeleton_run,
    run_skeleton_pipeline,
)
from app.geo_monitoring.models import MonitorProject

MD_OK = "# 骨架\n\n内容"

NOW = datetime(2026, 8, 9, 12, 0, 0)
URL_A = "https://example.com/a"
URL_B = "https://example.com/b"
TENANT_ID = 9


class ExpectedPipelineError(RuntimeError):
    """测试用：模拟组合阶段未捕获异常。"""


class TimeLimitExceeded(BaseException):
    """测试用：模拟 Dramatiq Actor 墙钟超时（继承 BaseException，非 Exception）。"""


class FakePlaywrightRuntime:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True

    async def render_html(self, url: str) -> Any:
        raise AssertionError("pipeline tests must not render via real Playwright")


class CountingLlm:
    def __init__(self, mapping: dict[str, str | None]) -> None:
        self.mapping = mapping
        self.calls = 0

    def generate_parsed(self, **kwargs: Any) -> Any:
        self.calls += 1
        # classify_source_urls 会按批调用；本测试用 monkeypatch 覆盖 classify，不依赖本方法。
        raise AssertionError("classify_source_urls should be monkeypatched in these tests")


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_SELECT_K=30,
        GEO_GENERATE_SKELETON_TOP_SOURCES=30,
        GEO_GENERATE_SKELETON_WINDOW_DAYS=30,
        GEO_GENERATE_SKELETON_AGENT_CONCURRENCY=5,
        GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE=20,
        GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS=20,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS=30,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY=2,
        GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH="",
        GEO_GENERATE_SKELETON_FETCH_MAX_BYTES=2_000_000,
        GEO_GENERATE_SKELETON_FETCH_MAX_CHARS=8000,
        GEO_GENERATE_SKELETON_AGENT_MAX_STEPS=60,
        GEO_GENERATE_SKELETON_LLM_MODEL="skeleton-agent-model",
        GEO_GENERATE_LLM_MODEL="classify-model",
        GEO_GENERATE_LLM_BASE_URL="http://llm.test",
        GEO_GENERATE_LLM_API_KEY="test-key",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )


def _two_url_source() -> list[SourceGroup]:
    return [
        SourceGroup(
            normalized_domain="example.com",
            site_name="示例站",
            citation_count=3,
            urls=[
                CitedUrl(
                    url=URL_A,
                    normalized_url=URL_A,
                    title="标题 A",
                    citation_count=2,
                    ai_platform_counts={"deepseek": 2},
                    quoted_texts=["片段A"],
                ),
                CitedUrl(
                    url=URL_B,
                    normalized_url=URL_B,
                    title="标题 B",
                    citation_count=1,
                    ai_platform_counts={"doubao": 1},
                    quoted_texts=["片段B"],
                ),
            ],
        )
    ]


@pytest.fixture
def project(db) -> MonitorProject:
    row = MonitorProject(
        project_name="骨架 pipeline",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_create_skeleton_run_allows_null_tenant_id(db):
    """项目未配置 tenant_id 时可创建 run，快照为 None。"""
    row = MonitorProject(
        project_name="骨架无租户",
        status="active",
        tenant_id=None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    run = create_skeleton_run(
        db,
        project_id=row.id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()
    db.refresh(run)

    assert run.project_id == row.id
    assert run.tenant_id is None
    assert run.status == "pending"


def test_create_skeleton_run_freeze_select_k(db, project):
    run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=_settings(),
    )
    assert run.params["select_k"] == 30


def test_create_skeleton_run_uses_current_defaults_for_incomplete_settings(db, project):
    run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=SimpleNamespace(),
    )

    assert run.top_n == 20
    assert run.params["agent_max_steps"] == 100
    assert run.params["playwright_concurrency"] == 3
    assert run.params["select_k"] == 30


def test_create_skeleton_run_snapshots_select_k_immune_to_later_env_change(db, project):
    """params.select_k 是创建 run 时的快照：运行中改环境变量不影响已创建 run。"""
    run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SELECT_K=17,
            GEO_GENERATE_LLM_MODEL="",
            GEO_GENERATE_SKELETON_LLM_MODEL="",
        ),
    )
    db.commit()
    db.refresh(run)
    assert run.params["select_k"] == 17

    # 模拟运行中环境变量变化：新 run 用新值，历史 run 参数保持冻结
    new_run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SELECT_K=88,
            GEO_GENERATE_LLM_MODEL="",
            GEO_GENERATE_SKELETON_LLM_MODEL="",
        ),
    )
    db.commit()
    db.refresh(new_run)
    assert new_run.params["select_k"] == 88

    db.expire_all()
    assert db.get(SkeletonAnalysisRun, run.id).params["select_k"] == 17


@pytest.fixture
def pending_run(db, project) -> SkeletonAnalysisRun:
    run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()
    db.refresh(run)
    return run


@pytest.fixture
def external_call_counter() -> dict[str, int]:
    return {"classify": 0, "analyze": 0}


def _install_sources(monkeypatch, sources: list[SourceGroup]) -> None:
    monkeypatch.setattr(
        pipeline_mod,
        "load_top_source_groups",
        lambda *args, **kwargs: list(sources),
    )


def _install_classify(
    monkeypatch,
    *,
    code_by_url: dict[str, str | None],
    counter: dict[str, int] | None = None,
) -> None:
    def _fake_classify(llm, *, source, batch_size, max_attempts=None, sleep=None):
        if counter is not None:
            counter["classify"] += 1
        return {item.url: code_by_url.get(item.url) for item in source.urls}

    monkeypatch.setattr(pipeline_mod, "classify_source_urls", _fake_classify)


def _install_runtime(monkeypatch) -> FakePlaywrightRuntime:
    runtime = FakePlaywrightRuntime()

    def _factory(**kwargs: Any) -> FakePlaywrightRuntime:
        runtime.kwargs = kwargs
        return runtime

    monkeypatch.setattr(pipeline_mod, "PlaywrightRuntime", _factory)
    return runtime


def _success_combo_result() -> ComboResult:
    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown=MD_OK,
        fetch_summary=FetchSummary(
            total=2,
            attempted=2,
            succeeded=1,
            skipped=1,
            method_counts={"trafilatura": 0, "playwright": 1},
        ),
    )


def _install_analyze(
    monkeypatch,
    *,
    result: ComboResult | None = None,
    raise_exc: BaseException | None = None,
    counter: dict[str, int] | None = None,
) -> None:
    """Stub 组合执行中间层 ``_execute_combo``（ReAct analyze_combo 已删除）。

    返回的 outcome 不带最终 URL 集（llm_url_hashes=[]），用于验证
    pipeline 状态机、日志与短事务落库边界，不验证两阶段合成内容。
    """
    async def _fake_execute(
        work,
        *,
        select_k: int,
        fetcher: Any,
        llm: Any,
        max_attempts: int,
        max_prompt_chars: int,
        agent_model_name: str | None,
        run_id: int,
        sleep: Any = None,
    ) -> pipeline_mod._ComboOutcome:
        if counter is not None:
            counter["analyze"] += 1
        if raise_exc is not None:
            raise raise_exc
        assert result is not None
        return pipeline_mod._ComboOutcome(
            work=work,
            result=result,
            fetch_outcomes=[],
            model_name=agent_model_name,
            llm_url_hashes=[],
        )

    monkeypatch.setattr(pipeline_mod, "_execute_combo", _fake_execute)


def _load_run(db, run_id: int) -> SkeletonAnalysisRun:
    db.expire_all()
    row = db.get(SkeletonAnalysisRun, run_id)
    assert row is not None
    return row


def _load_only_guide(db, run_id: int) -> SkeletonArticleGuide:
    db.expire_all()
    rows = list(
        db.execute(
            select(SkeletonArticleGuide).where(SkeletonArticleGuide.run_id == run_id)
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    return rows[0]


def test_happy_path_persists_authoritative_fetch_counts(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    guide = _load_only_guide(db, pending_run.id)
    assert guide.fetch_total == guide.fetch_attempted == 2
    assert guide.fetch_succeeded == 1 and guide.fetch_skipped == 1
    assert guide.fetch_method_counts == {"trafilatura": 0, "playwright": 1}
    assert guide.guide_markdown is not None
    assert guide.guide_markdown.startswith("# 骨架")
    assert guide.status == "succeeded"
    assert "guide" not in SkeletonArticleGuide.__table__.c
    assert "evidence_summary" not in SkeletonArticleGuide.__table__.c
    assert "guide_markdown" in SkeletonArticleGuide.__table__.c
    assert _load_run(db, pending_run.id).status == "succeeded"


def test_pipeline_emits_stage_progress_logs(
    db, session_factory, pending_run, monkeypatch, external_call_counter, caplog
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    with caplog.at_level("INFO", logger="app.geo_generate.services.skeleton_pipeline"):
        run_skeleton_pipeline(
            session_factory=session_factory,
            run_id=pending_run.id,
            settings=_settings(),
            classify_llm=CountingLlm({}),
            agent_model=object(),
        )

    text = "\n".join(caplog.messages)
    assert f"[骨架分析] 开始执行 run_id={pending_run.id}" in text
    assert "骨架阶段A完成" in text
    assert "骨架阶段B开始" in text
    assert "骨架阶段B分类中" in text
    assert "骨架阶段C开始" in text
    assert "骨架阶段C组合完成" in text
    assert "skip_reason=-" in text
    assert "fetch_ok=1/2/2" in text
    assert "骨架分析结束" in text
    assert "状态=succeeded" in text


def test_all_classification_failed_marks_run_failed(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: None, URL_B: None},
        counter=external_call_counter,
    )
    runtime = _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    outcome = run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert outcome == "failed"
    run = _load_run(db, pending_run.id)
    assert run.status == "failed"
    assert run.url_classification_failed == run.url_total == 2
    assert run.error_summary is not None
    assert run.error_summary["message"] == "all_url_classification_failed"
    assert run.error_summary["stage"] == "pipeline"
    assert run.error_summary["exc_type"] is None
    assert external_call_counter["analyze"] == 0
    assert runtime.closed is False  # 未进入 combo 阶段，不应创建 runtime


def test_no_combo_succeeded_writes_json_error_summary(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=ComboResult(
            status="skipped",
            skip_reason="all_urls_fetch_failed",
            markdown=None,
            fetch_summary=FetchSummary(
                total=2,
                attempted=2,
                succeeded=0,
                skipped=2,
                method_counts={"trafilatura": 0, "playwright": 0},
            ),
        ),
        counter=external_call_counter,
    )

    outcome = run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert outcome == "failed"
    run = _load_run(db, pending_run.id)
    assert run.status == "failed"
    assert run.combo_total == 1
    assert run.combo_succeeded == 0
    assert run.error_summary is not None
    assert run.error_summary["message"] == "no_combo_succeeded"
    assert run.error_summary["stage"] == "pipeline"
    assert run.error_summary["exc_type"] is None


def test_partial_classification_failure_marks_partial_success(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: None},
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=ComboResult(
            status="succeeded",
            skip_reason=None,
            markdown=MD_OK,
            fetch_summary=FetchSummary(
                total=1,
                attempted=1,
                succeeded=1,
                skipped=0,
                method_counts={"trafilatura": 0, "playwright": 1},
            ),
        ),
        counter=external_call_counter,
    )

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert _load_run(db, pending_run.id).status == "partial_success"


def test_duplicate_actor_claim_does_no_external_work(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )
    first = dict(external_call_counter)

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert external_call_counter == first
    assert _load_run(db, pending_run.id).status == "succeeded"


def test_playwright_runtime_closes_when_agent_raises(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        counter=external_call_counter,
    )
    runtime = _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        raise_exc=ExpectedPipelineError("boom"),
        counter=external_call_counter,
    )

    with pytest.raises(ExpectedPipelineError):
        run_skeleton_pipeline(
            session_factory=session_factory,
            run_id=pending_run.id,
            settings=_settings(),
            classify_llm=CountingLlm({}),
            agent_model=object(),
        )

    assert runtime.closed is True
    run = _load_run(db, pending_run.id)
    assert run.status == "failed"
    assert run.completed_at is not None
    assert run.error_summary is not None
    assert run.error_summary["message"].startswith("ExpectedPipelineError")
    assert run.error_summary["stage"] == "pipeline"
    assert run.error_summary["exc_type"] == "ExpectedPipelineError"
    assert "boom" in (run.error_summary["detail"] or "")


def test_time_limit_exceeded_marks_run_failed(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    """Dramatiq TimeLimitExceeded（BaseException）须落库 failed，不得卡在 running。"""
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        raise_exc=TimeLimitExceeded("actor time limit exceeded"),
        counter=external_call_counter,
    )

    with pytest.raises(TimeLimitExceeded):
        run_skeleton_pipeline(
            session_factory=session_factory,
            run_id=pending_run.id,
            settings=_settings(),
            classify_llm=CountingLlm({}),
            agent_model=object(),
        )

    run = _load_run(db, pending_run.id)
    assert run.status == "failed"
    assert run.completed_at is not None
    assert run.error_summary is not None
    assert run.error_summary["message"] == "骨架分析执行超时"
    assert run.error_summary["stage"] == "pipeline"
    assert run.error_summary["exc_type"] == "TimeLimitExceeded"
    classified_rows = list(
        db.execute(
            select(SkeletonUrlClassification).where(
                SkeletonUrlClassification.run_id == pending_run.id
            )
        )
        .scalars()
        .all()
    )
    assert len(classified_rows) == 2
    assert run.source_count == 1
    assert run.url_total == 2
    assert run.url_classified == 2
    assert run.url_classification_failed == 0
    assert run.combo_total == 0
    assert run.combo_succeeded == 0
    assert run.combo_skipped == 0


def test_shared_runtime_closes_only_after_all_combo_workers_finish(
    db, session_factory, pending_run, monkeypatch, external_call_counter
):
    """多 combo 其一中途失败时，须等兄弟 worker 结束后再 aclose 共享 runtime。"""
    _install_sources(monkeypatch, _two_url_source())
    _install_classify(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_explainer"},
        counter=external_call_counter,
    )
    runtime = _install_runtime(monkeypatch)

    worker_finished: dict[str, bool] = {
        "form_howto": False,
        "form_explainer": False,
    }
    finished_at_close: dict[str, bool] = {}

    original_aclose = runtime.aclose

    async def _tracking_aclose() -> None:
        finished_at_close.update(worker_finished)
        await original_aclose()

    runtime.aclose = _tracking_aclose  # type: ignore[method-assign]

    async def _fake_execute(
        work,
        *,
        select_k: int,
        fetcher: Any,
        llm: Any,
        max_attempts: int,
        max_prompt_chars: int,
        agent_model_name: str | None,
        run_id: int,
        sleep: Any = None,
    ) -> pipeline_mod._ComboOutcome:
        if external_call_counter is not None:
            external_call_counter["analyze"] += 1
        code = work.article_type_code
        try:
            if code == "form_howto":
                await asyncio.sleep(0.05)
                raise ExpectedPipelineError("boom")
            await asyncio.sleep(0.2)
            return pipeline_mod._ComboOutcome(
                work=work,
                result=_success_combo_result(),
                fetch_outcomes=[],
                model_name=agent_model_name,
                llm_url_hashes=[],
            )
        finally:
            worker_finished[code] = True

    monkeypatch.setattr(pipeline_mod, "_execute_combo", _fake_execute)

    with pytest.raises(ExpectedPipelineError):
        run_skeleton_pipeline(
            session_factory=session_factory,
            run_id=pending_run.id,
            settings=_settings(),
            classify_llm=CountingLlm({}),
            agent_model=object(),
        )

    assert worker_finished == {"form_howto": True, "form_explainer": True}
    assert finished_at_close == {"form_howto": True, "form_explainer": True}
    assert runtime.closed is True
    assert _load_run(db, pending_run.id).status == "failed"


def _insert_prior_classification(
    db,
    *,
    project_id: int,
    tenant_id: int | None,
    url: str,
    article_type_code: str | None,
    model_name: str | None,
    prompt_version: int = CLASSIFICATION_PROMPT_VERSION,
) -> SkeletonAnalysisRun:
    prior = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=_settings(),
    )
    db.flush()
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": prior.id,
                "project_id": project_id,
                "tenant_id": tenant_id,
                "normalized_domain": "example.com",
                "site_name": "示例站",
                "url": url,
                "normalized_url": url,
                "url_hash": _url_hash(url),
                "citation_count": 1,
                "article_type_code": article_type_code,
                "model_name": model_name,
                "classification_prompt_version": prompt_version,
            }
        ],
    )
    db.commit()
    db.refresh(prior)
    return prior


def _install_classify_tracking(
    monkeypatch,
    *,
    code_by_url: dict[str, str | None],
    seen_urls: list[str],
    counter: dict[str, int] | None = None,
) -> None:
    def _fake_classify(llm, *, source, batch_size, max_attempts=None, sleep=None):
        if counter is not None:
            counter["classify"] += 1
        for item in source.urls:
            seen_urls.append(item.url)
        return {item.url: code_by_url.get(item.url) for item in source.urls}

    monkeypatch.setattr(pipeline_mod, "classify_source_urls", _fake_classify)


def test_stage_b_reuses_prior_successful_classification_skips_llm(
    db, session_factory, project, pending_run, monkeypatch, external_call_counter
):
    _insert_prior_classification(
        db,
        project_id=project.id,
        tenant_id=TENANT_ID,
        url=URL_A,
        article_type_code="form_howto",
        model_name="history-model",
    )
    _install_sources(monkeypatch, _two_url_source())
    seen_urls: list[str] = []
    _install_classify_tracking(
        monkeypatch,
        code_by_url={URL_A: "form_list", URL_B: "form_howto"},
        seen_urls=seen_urls,
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert URL_A not in seen_urls
    assert URL_B in seen_urls
    rows = {
        row.url: row
        for row in db.execute(
            select(SkeletonUrlClassification).where(
                SkeletonUrlClassification.run_id == pending_run.id
            )
        )
        .scalars()
        .all()
    }
    assert rows[URL_A].article_type_code == "form_howto"
    assert rows[URL_A].model_name == "history-model"
    assert rows[URL_B].article_type_code == "form_howto"
    assert rows[URL_B].model_name == "classify-model"
    assert _load_run(db, pending_run.id).status == "succeeded"


def test_stage_b_does_not_reuse_null_or_other_project_or_old_prompt_version(
    db, session_factory, project, pending_run, monkeypatch, external_call_counter
):
    other = MonitorProject(
        project_name="其他项目",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(other)
    db.commit()
    db.refresh(other)

    _insert_prior_classification(
        db,
        project_id=project.id,
        tenant_id=TENANT_ID,
        url=URL_A,
        article_type_code=None,
        model_name="null-model",
    )
    _insert_prior_classification(
        db,
        project_id=other.id,
        tenant_id=TENANT_ID,
        url=URL_B,
        article_type_code="form_news",
        model_name="other-project-model",
    )
    # 另建旧 version 成功行（同 project、同 URL_A）
    prior_old = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=_settings(),
    )
    db.flush()
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": prior_old.id,
                "project_id": project.id,
                "tenant_id": TENANT_ID,
                "normalized_domain": "example.com",
                "site_name": "示例站",
                "url": URL_A,
                "normalized_url": URL_A,
                "url_hash": _url_hash(URL_A),
                "citation_count": 1,
                "article_type_code": "form_qa",
                "model_name": "old-ver-model",
                "classification_prompt_version": 0,
            }
        ],
    )
    db.commit()

    _install_sources(monkeypatch, _two_url_source())
    seen_urls: list[str] = []
    _install_classify_tracking(
        monkeypatch,
        code_by_url={URL_A: "form_howto", URL_B: "form_howto"},
        seen_urls=seen_urls,
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert set(seen_urls) == {URL_A, URL_B}
    rows = {
        row.url: row
        for row in db.execute(
            select(SkeletonUrlClassification).where(
                SkeletonUrlClassification.run_id == pending_run.id
            )
        )
        .scalars()
        .all()
    }
    assert rows[URL_A].article_type_code == "form_howto"
    assert rows[URL_A].model_name == "classify-model"
    assert rows[URL_B].article_type_code == "form_howto"
    assert rows[URL_B].model_name == "classify-model"


def test_stage_b_all_reused_still_reaches_stage_c(
    db, session_factory, project, pending_run, monkeypatch, external_call_counter
):
    for url in (URL_A, URL_B):
        _insert_prior_classification(
            db,
            project_id=project.id,
            tenant_id=TENANT_ID,
            url=url,
            article_type_code="form_howto",
            model_name="history-model",
        )

    _install_sources(monkeypatch, _two_url_source())
    seen_urls: list[str] = []
    _install_classify_tracking(
        monkeypatch,
        code_by_url={URL_A: "form_list", URL_B: "form_list"},
        seen_urls=seen_urls,
        counter=external_call_counter,
    )
    _install_runtime(monkeypatch)
    _install_analyze(
        monkeypatch,
        result=_success_combo_result(),
        counter=external_call_counter,
    )

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    assert seen_urls == []
    assert external_call_counter["classify"] == 0
    assert external_call_counter["analyze"] == 1
    assert _load_run(db, pending_run.id).status == "succeeded"
    rows = list(
        db.execute(
            select(SkeletonUrlClassification).where(
                SkeletonUrlClassification.run_id == pending_run.id
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert all(row.model_name == "history-model" for row in rows)
    assert all(row.article_type_code == "form_howto" for row in rows)

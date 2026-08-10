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
from app.geo_generate.schemas.skeleton import SkeletonAgentOutput
from app.geo_generate.services import skeleton_pipeline as pipeline_mod
from app.geo_generate.services.skeleton_citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton_pipeline import (
    create_skeleton_run,
    run_skeleton_pipeline,
)
from app.geo_monitoring.models import MonitorProject
from tests.geo_generate.skeleton.test_skeleton_schemas import valid_output_payload

NOW = datetime(2026, 8, 9, 12, 0, 0)
URL_A = "https://example.com/a"
URL_B = "https://example.com/b"
TENANT_ID = 9


class ExpectedPipelineError(RuntimeError):
    """测试用：模拟组合阶段未捕获异常。"""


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
    def _fake_classify(llm, *, source, batch_size):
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
        output=SkeletonAgentOutput.model_validate(valid_output_payload()),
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
    async def _fake_analyze(**kwargs: Any) -> ComboResult:
        if counter is not None:
            counter["analyze"] += 1
        if raise_exc is not None:
            raise raise_exc
        assert result is not None
        return result

    monkeypatch.setattr(pipeline_mod, "analyze_combo", _fake_analyze)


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
    assert f"骨架分析开始 run_id={pending_run.id}" in text
    assert "骨架阶段A完成" in text
    assert "骨架阶段B开始" in text
    assert "骨架阶段B分类中" in text
    assert "骨架阶段C开始" in text
    assert "骨架阶段C组合完成" in text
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

    run_skeleton_pipeline(
        session_factory=session_factory,
        run_id=pending_run.id,
        settings=_settings(),
        classify_llm=CountingLlm({}),
        agent_model=object(),
    )

    run = _load_run(db, pending_run.id)
    assert run.status == "failed"
    assert run.url_classification_failed == run.url_total == 2
    assert external_call_counter["analyze"] == 0
    assert runtime.closed is False  # 未进入 combo 阶段，不应创建 runtime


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
            output=SkeletonAgentOutput.model_validate(valid_output_payload()),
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

    async def _fake_analyze(**kwargs: Any) -> ComboResult:
        if external_call_counter is not None:
            external_call_counter["analyze"] += 1
        code = kwargs["combo"].article_type.code
        try:
            if code == "form_howto":
                await asyncio.sleep(0.05)
                raise ExpectedPipelineError("boom")
            await asyncio.sleep(0.2)
            return _success_combo_result()
        finally:
            worker_finished[code] = True

    monkeypatch.setattr(pipeline_mod, "analyze_combo", _fake_analyze)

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

"""骨架 URL 分类默认 GenerateLlm 工厂：必须携带 failure_context。"""

from __future__ import annotations

from types import SimpleNamespace

from app.core.llm_failure_log import LLMFailureSource
from app.geo_generate.services.skeleton.classification_execution import (
    _build_default_skeleton_classify_llm,
    _resolve_classify_llm,
)
from app.geo_generate.services.llm import GenerateLlm


def test_build_default_skeleton_classify_llm_passes_failure_context(monkeypatch):
    captured: dict = {}

    class _StubLlm:
        model = "skeleton-classify"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["failure_context"] = failure_context
        captured["failure_sink"] = failure_sink
        captured["settings"] = settings
        return _StubLlm()

    monkeypatch.setattr(GenerateLlm, "from_settings", classmethod(_from_settings))
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "skeleton-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="skeleton-classify",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    llm = _build_default_skeleton_classify_llm(
        settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
    )
    assert llm.model == "skeleton-classify"
    ctx = captured["failure_context"]
    assert ctx.source is LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY
    assert ctx.operation == "classify_skeleton_urls"
    assert ctx.biz_type == "skeleton_analysis_run"
    assert ctx.biz_id == "9"
    assert ctx.project_id == 3
    assert ctx.run_id == 9
    assert ctx.tenant_id == 7
    assert captured["failure_sink"] == "skeleton-sink"
    assert captured["settings"].GEO_GENERATE_LLM_MODEL == "skeleton-classify"


def test_build_default_skeleton_classify_llm_overlays_frozen_classify_model(
    monkeypatch,
):
    captured: dict = {}

    class _StubLlm:
        model = "frozen-classify"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["settings"] = settings
        return _StubLlm()

    monkeypatch.setattr(GenerateLlm, "from_settings", classmethod(_from_settings))
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "skeleton-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="runtime-classify",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    llm = _build_default_skeleton_classify_llm(
        settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
        classify_model="frozen-classify",
    )
    received = captured["settings"]
    assert llm.model == "frozen-classify"
    assert received.GEO_GENERATE_LLM_MODEL == "frozen-classify"
    assert received.GEO_GENERATE_LLM_BASE_URL == "https://llm.example/v1"
    assert received.GEO_GENERATE_LLM_API_KEY == "sk-fake"
    assert received.GEO_GENERATE_LLM_TIMEOUT_SECONDS == 30


def test_resolve_classify_llm_default_path_overlays_frozen_classify_model(monkeypatch):
    captured: dict = {}

    class _StubLlm:
        model = "frozen-classify"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["settings"] = settings
        return _StubLlm()

    monkeypatch.setattr(GenerateLlm, "from_settings", classmethod(_from_settings))
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "skeleton-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="runtime-classify",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    llm = _resolve_classify_llm(
        None,
        settings=settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
        classify_model="frozen-classify",
    )
    received = captured["settings"]
    assert llm.model == "frozen-classify"
    assert received.GEO_GENERATE_LLM_MODEL == "frozen-classify"

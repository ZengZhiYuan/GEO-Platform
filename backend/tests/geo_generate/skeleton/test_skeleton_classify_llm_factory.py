"""骨架 URL 分类默认工厂（async）：failure_context 透传与失败审计 sink。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.core.llm_failure_log as failure_log
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_generate.services import skeleton_pipeline as pipeline
from app.geo_generate.services.llm import AsyncGenerateLlm


class _StubLlm:
    """from_settings 成功的最小替身：model 可直接访问。"""

    model = "skeleton-classify"


@pytest.mark.anyio
async def test_build_default_skeleton_classify_llm_passes_failure_context(monkeypatch):
    captured: dict = {}

    async def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["failure_context"] = failure_context
        captured["failure_sink"] = failure_sink
        return _StubLlm()

    monkeypatch.setattr(AsyncGenerateLlm, "from_settings", classmethod(_from_settings))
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
    ctx = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY,
        operation="classify_skeleton_urls",
        biz_type="skeleton_analysis_run",
        biz_id="9",
        project_id=3,
        run_id=9,
        tenant_id=7,
    )
    llm = await pipeline._build_default_skeleton_classify_llm(
        settings,
        failure_context=ctx,
    )
    assert llm.model == "skeleton-classify"
    # 透传同一 context 对象，不重复构造
    assert captured["failure_context"] is ctx
    assert captured["failure_sink"] == "skeleton-sink"

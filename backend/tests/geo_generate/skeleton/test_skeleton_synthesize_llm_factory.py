"""骨架合成 LLM 默认工厂（async）：模型解析语义（SKELETON_LLM_MODEL 优先）与失败审计。

覆盖：
- SKELETON_LLM_MODEL 与 GEO_GENERATE_LLM_MODEL 不同值时，取 SKELETON 优先；
- GEO_GENERATE_LLM_MODEL 为空但 SKELETON_LLM_MODEL 非空时仍可用；
- model_name 解析（_skeleton_synthesize_model_name）与工厂 model 一致；
- 缺 model / 缺 base_url / 缺 api_key 时抛 GenerateLlmNotConfiguredError
  （prod 强制配置语义），并在 failure_sink 记录 missing_configuration。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.core.llm_failure_log as failure_log
from app.geo_generate.services import skeleton_pipeline as pipeline
from app.geo_generate.services.llm import GenerateLlmNotConfiguredError


class _StubLlm:
    """构造成功的最小替身：记录构造参数，model 可直接访问。"""

    def __init__(self, **kwargs) -> None:  # noqa: ANN003
        self.kwargs = kwargs
        self.model = kwargs["model"]


def _settings(
    *,
    skeleton_model: str = "skeleton-model",
    generic_model: str = "generic-model",
    base_url: str = "https://llm.example/v1",
    api_key: str = "sk-fake",
    timeout: int = 30,
) -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_LLM_MODEL=skeleton_model,
        GEO_GENERATE_LLM_MODEL=generic_model,
        GEO_GENERATE_LLM_BASE_URL=base_url,
        GEO_GENERATE_LLM_API_KEY=api_key,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=timeout,
    )


@pytest.mark.anyio
async def test_synthesize_llm_prefers_skeleton_model_when_both_set(monkeypatch):
    monkeypatch.setattr(pipeline, "AsyncGenerateLlm", _StubLlm)
    monkeypatch.setattr(
        failure_log, "build_llm_failure_sink", lambda settings=None: "synth-sink"
    )

    settings = _settings(skeleton_model="skeleton-7b", generic_model="generic-7b")
    llm = await pipeline._build_default_skeleton_synthesize_llm(
        settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
    )

    assert llm.model == "skeleton-7b"
    kwargs = llm.kwargs
    assert kwargs["base_url"] == "https://llm.example/v1"
    assert kwargs["api_key"] == "sk-fake"
    assert kwargs["timeout_seconds"] == 30
    ctx = kwargs["failure_context"]
    assert ctx.source is failure_log.LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE
    assert ctx.operation == "synthesize_combo"
    assert ctx.biz_type == "skeleton_analysis_run"
    assert ctx.biz_id == "9"
    assert ctx.project_id == 3
    assert ctx.run_id == 9
    assert ctx.tenant_id == 7
    assert kwargs["failure_sink"] == "synth-sink"


@pytest.mark.anyio
async def test_synthesize_llm_usable_when_generic_model_empty_but_skeleton_set(monkeypatch):
    monkeypatch.setattr(pipeline, "AsyncGenerateLlm", _StubLlm)
    monkeypatch.setattr(failure_log, "build_llm_failure_sink", lambda settings=None: None)

    settings = _settings(skeleton_model="skeleton-7b", generic_model="")
    llm = await pipeline._build_default_skeleton_synthesize_llm(
        settings,
        run_id=1,
        project_id=1,
        tenant_id=None,
    )

    # 构造成功即表示该组合可用（历史语义：SKELETON 单独配置可用）
    assert llm.model == "skeleton-7b"


@pytest.mark.anyio
async def test_synthesize_model_name_matches_factory_model(monkeypatch):
    monkeypatch.setattr(pipeline, "AsyncGenerateLlm", _StubLlm)
    monkeypatch.setattr(failure_log, "build_llm_failure_sink", lambda settings=None: None)

    settings = _settings(skeleton_model="skeleton-7b", generic_model="generic-7b")
    factory_model = (
        await pipeline._build_default_skeleton_synthesize_llm(
            settings,
            run_id=1,
            project_id=1,
            tenant_id=None,
        )
    ).model
    # guide 行 model_name 与工厂解析同一 helper，保证记录 = 实际调用模型
    assert pipeline._skeleton_synthesize_model_name(settings) == factory_model == "skeleton-7b"


@pytest.mark.anyio
async def test_synthesize_llm_raises_when_model_missing(monkeypatch):
    sink_calls: list = []
    monkeypatch.setattr(
        failure_log, "build_llm_failure_sink", lambda settings=None: sink_calls.append
    )

    settings = _settings(skeleton_model="", generic_model="")
    with pytest.raises(GenerateLlmNotConfiguredError, match="must be configured"):
        await pipeline._build_default_skeleton_synthesize_llm(
            settings,
            run_id=1,
            project_id=1,
            tenant_id=None,
        )
    assert sink_calls and sink_calls[0].error_code == "missing_configuration"


@pytest.mark.anyio
async def test_synthesize_llm_raises_when_base_url_or_key_missing(monkeypatch):
    monkeypatch.setattr(failure_log, "build_llm_failure_sink", lambda settings=None: None)

    for settings in (
        _settings(base_url=""),
        _settings(api_key=""),
    ):
        with pytest.raises(GenerateLlmNotConfiguredError, match="must be configured"):
            await pipeline._build_default_skeleton_synthesize_llm(
                settings,
                run_id=1,
                project_id=1,
                tenant_id=None,
            )

"""文章生成流水线：认领 → 实时上下文 → agent（模型 + KB 客户端）→ 条件收尾。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage
from openai import APIConnectionError
from sqlalchemy import select
from sqlalchemy.orm import Session

import logging

from app.geo_generate.models import (
    GenerateArticle,
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
)
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.schemas.articles import ArticleCreateRequest
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.article_generation.prompt import GeneratedArticleOutput
from app.geo_generate.services.knowledge.client import (
    FakeKnowledgeBaseClient,
    KnowledgeBaseNotConfiguredError,
)
from app.geo_generate.services.llm import (
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
)
from app.geo_monitoring.models import Brand, MonitorProject

# 导入目标在实现后可用；RED 阶段期望 ModuleNotFoundError
from app.geo_generate.services.article_generation.service import (  # noqa: E402
    _sanitize_article_generation_error,
    run_article_generation,
)
from tests.geo_generate.conftest import (
    FakeToolCallingChatModel,
    _article_snapshot_fields,
    _load_article,
    _load_article_including_deleted,
    _seed_usable_guide,
    live_target_brand,
    pending_article_with_live_context,
    pending_article_without_guide,
    seed_valid_generation_selection,
)

SENSITIVE_PROMPT = "SENSITIVE_PROMPT_DO_NOT_LEAK"
SENSITIVE_KEY = "sk-secret-key-should-not-appear"
SENSITIVE_UPSTREAM = "upstream raw body with secrets"


def _final_output_md(
    *, title: str = "适合发布的标题", content: str = "## 直接回答\n\n正文"
) -> str:
    return f"# {title}\n\n{content}"


class RecordingSessionFactory:
    """包装 session_factory，记录打开中的会话，供断言 LLM 调用时事务已关闭。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.open_sessions: list[Session] = []
        self.events: list[str] = []
        self.open_count_at_llm: int | None = None

    def __call__(self) -> Session:
        session = self._inner()
        self.open_sessions.append(session)
        self.events.append("open")
        original_close = session.close

        def _close() -> None:
            if session in self.open_sessions:
                self.open_sessions.remove(session)
            self.events.append("close")
            original_close()

        session.close = _close  # type: ignore[method-assign]
        return session


class RecordingModel(FakeToolCallingChatModel):
    """模型调用时记录打开中的会话，供断言生成期间无活动 DB 会话/事务。"""

    def __init__(self, script, recording: RecordingSessionFactory) -> None:
        super().__init__(script)
        self._recording = recording

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self._recording.open_count_at_llm = len(self._recording.open_sessions)
        for session in list(self._recording.open_sessions):
            assert not session.in_transaction()
        return super()._generate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )


class CloseRecordingKnowledgeBaseClient(FakeKnowledgeBaseClient):
    """记录 close() 调用次数，可配置 close 抛错，供测试 close 收尾路径。"""

    def __init__(self, close_error: Exception | None = None) -> None:
        super().__init__()
        self.close_error = close_error
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


def test_pipeline_claims_generates_and_completes(
    session_factory, pending_article_with_live_context
):
    recording = RecordingSessionFactory(session_factory)
    model = RecordingModel([AIMessage(content=_final_output_md())], recording)
    kb = FakeKnowledgeBaseClient()

    outcome = run_article_generation(
        session_factory=recording,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: kb,
    )
    assert outcome == "succeeded"

    row = _load_article(session_factory, pending_article_with_live_context)
    assert row.status == "completed"
    assert row.title == "适合发布的标题"
    assert row.content_markdown.startswith("## 直接回答")
    assert row.generation_started_at is not None
    assert row.generation_completed_at is not None
    assert row.error_summary is None

    assert len(model.seen_messages) == 1
    assert recording.open_count_at_llm == 0

    # 重复消费：再次执行认领跳过，不再调用模型
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: kb,
    )
    assert outcome == "skipped"
    assert len(model.seen_messages) == 1


def test_kb_client_close_called_once_on_success(
    session_factory, pending_article_with_live_context
):
    """成功生成时，注入的 KB 客户端 close() 恰好调用一次。"""
    kb = CloseRecordingKnowledgeBaseClient()
    model = FakeToolCallingChatModel([AIMessage(content=_final_output_md())])
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: kb,
    )
    assert outcome == "succeeded"
    assert kb.close_calls == 1
    assert _load_article(session_factory, pending_article_with_live_context).status == "completed"


def test_kb_client_close_error_does_not_fail_generation(
    session_factory, pending_article_with_live_context
):
    """close() 抛错（如 httpx transport teardown）不得把已成功的生成翻转成 failed。"""
    kb = CloseRecordingKnowledgeBaseClient(close_error=RuntimeError("close teardown boom"))
    model = FakeToolCallingChatModel(
        [AIMessage(content=_final_output_md(title="close 后仍成功", content="## 直接回答\n\n正文"))]
    )
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: kb,
    )
    assert kb.close_calls == 1
    assert outcome == "succeeded"
    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "completed"
    assert article.error_summary is None
    assert article.title == "close 后仍成功"


def test_agent_parse_error_does_not_retry(
    session_factory, pending_article_with_live_context
):
    model = FakeToolCallingChatModel([AIMessage(content="不是 JSON 的结果")])
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert outcome == "failed"
    assert len(model.seen_messages) == 1
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成结果格式无效"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"
    assert article.error_summary["detail"] is not None
    assert article.generation_completed_at is not None


def test_agent_openai_transport_error_fails_with_controlled_summary(
    session_factory, pending_article_with_live_context
):
    request = httpx.Request("POST", "https://llm.test/v1/chat/completions")

    class TransportErrorModel(FakeToolCallingChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise APIConnectionError(request=request)

    model = TransportErrorModel()
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert outcome == "failed"
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成模型调用失败"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"


def test_agent_budget_exceeded_fails_with_controlled_summary(
    session_factory, pending_article_with_live_context, monkeypatch
):
    from app.geo_generate.services.article_generation import service as pipeline

    monkeypatch.setattr(
        pipeline,
        "get_settings",
        lambda: SimpleNamespace(
            GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS=3,
            GEO_GENERATE_AGENT_TRACE_ENABLED=False,
        ),
    )
    model = FakeToolCallingChatModel(loop_tool_call=True)
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert outcome == "failed"
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成超出步数预算"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"
    assert len(model.seen_messages) >= 2


def test_kb_not_configured_fails_with_controlled_summary(
    session_factory, pending_article_with_live_context
):
    def boom() -> Any:
        raise KnowledgeBaseNotConfiguredError(
            f"missing config {SENSITIVE_KEY} {SENSITIVE_PROMPT}"
        )

    model = FakeToolCallingChatModel([AIMessage(content=_final_output_md())])
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=boom,
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert outcome == "failed"
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成知识库未配置"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "KnowledgeBaseNotConfiguredError"
    assert SENSITIVE_KEY not in article.error_summary["message"]
    assert SENSITIVE_PROMPT not in article.error_summary["message"]
    assert SENSITIVE_KEY not in (article.error_summary.get("detail") or "")
    assert len(model.seen_messages) == 0


def test_missing_live_guide_fails_with_public_message(
    session_factory, pending_article_without_guide
):
    model = FakeToolCallingChatModel([AIMessage(content=_final_output_md())])
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_without_guide,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )
    article = _load_article(session_factory, pending_article_without_guide)
    assert model.seen_messages == []
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "当前发布配置缺少可用文章骨架"
    assert article.error_summary["stage"] == "context"
    assert article.error_summary["exc_type"] == "ArticleGenerationContextError"


def test_unknown_exception_uses_generic_message_without_secrets(
    session_factory, pending_article_with_live_context
):
    class BoomModel(FakeToolCallingChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise RuntimeError(
                f"{SENSITIVE_PROMPT} {SENSITIVE_KEY} {SENSITIVE_UPSTREAM}"
            )

    model = BoomModel()
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成失败"
    assert article.error_summary["stage"] == "pipeline"
    assert article.error_summary["exc_type"] == "RuntimeError"
    assert SENSITIVE_PROMPT not in article.error_summary["message"]
    assert SENSITIVE_KEY not in article.error_summary["message"]
    assert SENSITIVE_UPSTREAM not in article.error_summary["message"]
    # detail 经脱敏；API Key 形态不得残留
    assert SENSITIVE_KEY not in (article.error_summary.get("detail") or "")


def test_soft_delete_during_generation_leaves_cas_false(
    session_factory, pending_article_with_live_context, db: Session
):
    article_id = pending_article_with_live_context

    class SoftDeleteThenSucceedModel(FakeToolCallingChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            row = db.execute(
                select(GenerateArticle).where(GenerateArticle.id == article_id)
            ).scalar_one()
            article_repo.soft_delete_article(db, row)
            db.commit()
            return super()._generate(
                messages, stop=stop, run_manager=run_manager, **kwargs
            )

    model = SoftDeleteThenSucceedModel(
        [AIMessage(content=_final_output_md(title="不应写入", content="不应写入正文"))]
    )
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=article_id,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )

    assert outcome == "succeeded"
    assert len(model.seen_messages) == 1
    row = _load_article_including_deleted(session_factory, article_id)
    assert row.is_deleted is True
    assert row.status == "generating"
    assert row.title is None
    assert row.content_markdown is None
    assert article_repo.get_by_id(db, article_id) is None


def test_sanitize_error_mapping_stable_and_truncated():
    from app.geo_generate.services.article_generation.context import (
        ArticleGenerationContextError,
    )

    assert (
        _sanitize_article_generation_error(
            ArticleGenerationContextError("当前发布配置缺少可用文章骨架")
        )
        == "当前发布配置缺少可用文章骨架"
    )
    long_msg = "x" * 600
    assert (
        len(
            _sanitize_article_generation_error(
                ArticleGenerationContextError(long_msg)
            )
        )
        == 500
    )
    assert (
        _sanitize_article_generation_error(GenerateLlmNotConfiguredError("cfg"))
        == "文章生成模型未配置"
    )
    assert (
        _sanitize_article_generation_error(
            GenerateLlmError("bad", retryable=False, code="parse_error")
        )
        == "文章生成结果格式无效"
    )
    assert (
        _sanitize_article_generation_error(
            GenerateLlmError("budget", retryable=False, code="budget_exceeded")
        )
        == "文章生成超出步数预算"
    )
    assert (
        _sanitize_article_generation_error(
            GenerateLlmError("timeout", retryable=True, code="timeout")
        )
        == "文章生成模型调用失败"
    )
    assert (
        _sanitize_article_generation_error(KnowledgeBaseNotConfiguredError("kb cfg"))
        == "文章生成知识库未配置"
    )
    assert (
        _sanitize_article_generation_error(
            RuntimeError(f"{SENSITIVE_PROMPT} {SENSITIVE_KEY}")
        )
        == "文章生成失败"
    )


def test_expected_failures_do_not_raise(
    session_factory, pending_article_with_live_context
):
    model = FakeToolCallingChatModel([AIMessage(content="不是 JSON 的结果")])
    # 预期生成失败收尾后不再抛出
    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )
    assert outcome == "failed"
    assert (
        _load_article(session_factory, pending_article_with_live_context).status
        == "failed"
    )


def test_default_factories_build_model_and_kb(
    session_factory, pending_article_with_live_context, monkeypatch
):
    """回归：默认路径经 Task 1 模型工厂与 KB from_settings 构建，无需注入。"""
    from app.geo_generate.services.article_generation import service as pipeline

    captured = {"model_calls": 0, "kb_calls": 0}

    def fake_build_model(settings=None):
        captured["model_calls"] += 1
        return FakeToolCallingChatModel(
            [AIMessage(content=_final_output_md(title="默认工厂标题", content="默认工厂正文"))]
        )

    def fake_from_settings(cls, settings=None):
        captured["kb_calls"] += 1
        return FakeKnowledgeBaseClient()

    monkeypatch.setattr(pipeline, "build_article_chat_model", fake_build_model)
    monkeypatch.setattr(
        pipeline.HttpKnowledgeBaseClient,
        "from_settings",
        classmethod(fake_from_settings),
    )

    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
    )

    article = _load_article(session_factory, pending_article_with_live_context)
    assert outcome == "succeeded"
    assert article.status == "completed"
    assert article.title == "默认工厂标题"
    assert article.error_summary is None
    assert captured["model_calls"] == 1
    assert captured["kb_calls"] == 1


def test_run_article_generation_logs_claim_skip(session_factory, caplog):
    with caplog.at_level(logging.INFO):
        outcome = run_article_generation(
            session_factory=session_factory,
            article_id=999999,
        )
    assert outcome == "skipped"
    assert any("[文章生成] 认领跳过" in r.message for r in caplog.records)


def test_run_article_generation_logs_success_milestones(
    session_factory, pending_article_with_live_context, caplog
):
    model = FakeToolCallingChatModel(
        [
            AIMessage(content="# 日志标题\n\n日志正文")
        ]
    )
    with caplog.at_level(logging.INFO):
        outcome = run_article_generation(
            session_factory=session_factory,
            article_id=pending_article_with_live_context,
            model_factory=lambda: model,
            kb_client_factory=lambda: FakeKnowledgeBaseClient(),
        )
    assert outcome == "succeeded"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[文章生成] 开始执行" in joined
    assert "[文章生成] 认领成功" in joined
    assert "[文章生成] 终态 succeeded" in joined


def test_agent_failure_writes_llm_failure_audit(
    session_factory, pending_article_with_live_context, monkeypatch, caplog
):
    """agent 外层失败写共享 LLM 失败审计：不泄露 Prompt 全文/检索原文/密钥。"""
    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services.article_generation import service as pipeline

    captured: list = []
    request = httpx.Request("POST", "https://llm.test/v1/chat/completions")

    class TransportErrorModel(FakeToolCallingChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise APIConnectionError(request=request)

    monkeypatch.setattr(
        pipeline,
        "build_llm_failure_sink",
        lambda settings=None: captured.append,
    )

    with caplog.at_level(logging.INFO):
        outcome = run_article_generation(
            session_factory=session_factory,
            article_id=pending_article_with_live_context,
            model_factory=lambda: TransportErrorModel(),
            kb_client_factory=lambda: FakeKnowledgeBaseClient(),
        )

    assert outcome == "failed"
    assert len(captured) == 1
    record = captured[0]
    assert record.source == LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION.value
    assert record.operation == "generate_article_agent"
    assert record.biz_type == "article"
    assert record.biz_id == str(pending_article_with_live_context)
    assert record.project_id is not None
    assert record.tenant_id == 100
    assert record.failure_stage == "invoke"
    assert record.error_category == "network"
    assert record.error_code == "connection_error"
    assert record.attempts == 1
    assert record.started_at is not None
    assert record.finished_at is not None
    # 不保存 Prompt 全文 / 检索原文 / 密钥
    assert record.rendered_prompt is None
    assert record.raw_response is None
    assert "sk-" not in (record.error_message or "")
    assert any("[文章生成] 终态 failed" in r.message for r in caplog.records)


def test_create_generated_articles_logs_dispatch_success(db, target_brand, caplog):
    analysis, issue = seed_valid_generation_selection(db, target_brand)
    db.commit()
    dispatched: list[int] = []

    def dispatch(article_id: int) -> None:
        dispatched.append(article_id)

    with caplog.at_level(logging.INFO):
        result = article_service.create_generated_articles(
            db,
            project_id=target_brand.project_id,
            payload=ArticleCreateRequest(
                optimization_analysis_id=analysis.id,
                optimization_issue_ids=[issue.id],
                articles=[
                    {
                        "publication_source_id": "keep.example",
                        "article_type_code": "form_howto",
                        "image_ids": [],
                    }
                ],
            ),
            dispatch=dispatch,
        )

    assert len(result.items) == 1
    assert dispatched == [result.items[0].id]
    joined = "\n".join(r.message for r in caplog.records)
    assert "[文章生成] 批量创建受理" in joined
    assert "[文章生成] 投递成功" in joined
    assert "队列=article_generation" in joined

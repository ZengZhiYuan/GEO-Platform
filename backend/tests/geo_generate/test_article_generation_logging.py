"""文章生成流水线中文运维日志表征测试。"""

from __future__ import annotations

import json
import logging

import httpx
from langchain_core.messages import AIMessage
from openai import APIConnectionError

from app.geo_generate.schemas.articles import ArticleCreateRequest
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.article_generation.service import run_article_generation
from app.geo_generate.services.knowledge_base import FakeKnowledgeBaseClient
from tests.geo_generate.test_article_closure_api import _seed_valid_generation_selection
from tests.geo_generate.test_article_generation_agent import (  # noqa: F401
    FakeToolCallingChatModel,
)
from tests.geo_generate.test_article_generation_pipeline import (  # noqa: F401
    live_target_brand,
    pending_article_with_live_context,
)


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
            AIMessage(
                content=json.dumps(
                    {"title": "日志标题", "content_markdown": "日志正文"},
                    ensure_ascii=False,
                )
            )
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
    assert record.error_category == "connection_error"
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
    analysis, issue = _seed_valid_generation_selection(db, target_brand)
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

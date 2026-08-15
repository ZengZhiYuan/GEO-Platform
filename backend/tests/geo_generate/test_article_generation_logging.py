"""文章生成流水线中文运维日志表征测试。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app.geo_generate.schemas.articles import ArticleCreateRequest
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.article_generation import run_article_generation
from tests.geo_generate.test_article_closure_api import _seed_valid_generation_selection
from tests.geo_generate.test_article_generation_pipeline import (  # noqa: F401
    FakeLlm,
    live_target_brand,
    pending_article_with_live_context,
)


def _async_llm_factory(fake: Any):
    async def _build() -> Any:
        return fake

    return _build


@pytest.mark.anyio
async def test_run_article_generation_logs_claim_skip(session_factory, caplog):
    with caplog.at_level(logging.INFO):
        outcome = await run_article_generation(
            session_factory=session_factory,
            article_id=999999,
        )
    assert outcome == "skipped"
    assert any("[文章生成] 认领跳过" in r.message for r in caplog.records)


@pytest.mark.anyio
async def test_run_article_generation_logs_success_milestones(
    session_factory, pending_article_with_live_context, caplog
):
    fake = FakeLlm()
    with caplog.at_level(logging.INFO):
        outcome = await run_article_generation(
            session_factory=session_factory,
            article_id=pending_article_with_live_context,
            llm_factory=_async_llm_factory(fake),
        )
    assert outcome == "succeeded"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[文章生成] 开始执行" in joined
    assert "[文章生成] 认领成功" in joined
    assert "[文章生成] 终态 succeeded" in joined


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

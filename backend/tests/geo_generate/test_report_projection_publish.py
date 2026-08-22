"""报告投影发布器测试：生成域成功落库后写入监测域只读投影表。

覆盖：优化分析投影 / 文章投影发布、幂等 upsert、非终态不发布、
投影失败不影响生成业务、快照不含禁止字段。
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.timezone import now_store
from app.geo_generate.models import OptimizationAnalysis, OptimizationIssue
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import optimization_analyses
from app.geo_generate.services.optimization.analysis import run_analysis_pipeline
from app.geo_generate.services.report_projection import (
    publish_article_projection,
    publish_optimization_analysis_projection,
)
from app.geo_monitoring.models import GeoReportGenerationProjection, MonitorProject
from tests.geo_generate.conftest import _article_snapshot_fields
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_PERIOD_END,
    create_analysis,
    create_issue,
    create_organic_mention_cohort,
    seed_project_graph,
)

TENANT_ID = 9

_PIPELINE_PROMPT_SPECS = (
    {
        "prompt_code": "p1",
        "prompt_text": "文旅景区怎么选？",
        "contains_brand": False,
        "prompt_type": "decision",
    },
)


class FakeReasonGenerator:
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        return (
            f"reason-for-{issue_context['prompt_id']}",
            {"system": "sys", "user": issue_context["prompt_text"]},
            "fake-reason-model",
        )


def _create_project(db) -> int:
    project = MonitorProject(project_name="投影发布测试项目", status="active")
    db.add(project)
    db.flush()
    return int(project.id)


def _count_projections(db) -> int:
    return int(
        db.execute(
            select(func.count()).select_from(GeoReportGenerationProjection)
        ).scalar_one()
    )


def _seed_succeeded_analysis_with_issue(db) -> int:
    project_id = _create_project(db)
    analysis = create_analysis(
        db,
        project_id=project_id,
        target_brand_id=1,
        period_end=DEFAULT_PERIOD_END,
        monitor_run_ids=[11, 12],
        status="succeeded",
        tenant_id=TENANT_ID,
    )
    create_issue(
        db,
        analysis_id=analysis.id,
        project_id=project_id,
        prompt_id=7,
        platform_results=[
            {"platform_code": "deepseek", "platform_name": "DeepSeek"},
            {"platform_code": "deepseek", "platform_name": "DeepSeek"},
            {"platform_code": "doubao", "platform_name": "豆包"},
            {"platform_code": "qwen", "platform_name": "通义"},
        ],
        tenant_id=TENANT_ID,
    )
    db.commit()
    return int(analysis.id)


def _seed_completed_article(db, *, content_markdown: str = "# 正文") -> int:
    project_id = _create_project(db)
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=project_id,
            target_brand_id=1,
            status="generating",
        ),
    )
    db.commit()
    assert (
        article_repo.complete_generating_article(
            db,
            int(row.id),
            title="适合发布的标题",
            content_markdown=content_markdown,
            completed_at=now_store(),
        )
        is True
    )
    db.commit()
    return int(row.id)


def _create_pending_analysis(db, *, project_id: int, target_brand_id: int):
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=DEFAULT_PERIOD_END - timedelta(days=7),
        period_end=DEFAULT_PERIOD_END,
        monitor_run_ids=[],
        status="pending",
        tenant_id=TENANT_ID,
    )


def _seed_pipeline_analysis(db) -> int:
    """装配单 prompt eligible cohort 的 pending 分析，供流水线集成用例。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_PIPELINE_PROMPT_SPECS
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=prompt_ids[0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="PROJ",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()
    return int(analysis.id)


def _projection_row(db, *, source_type: str, source_id: int):
    return db.execute(
        select(GeoReportGenerationProjection).where(
            GeoReportGenerationProjection.source_type == source_type,
            GeoReportGenerationProjection.source_id == source_id,
        )
    ).scalar_one_or_none()


# ---------------------------------------------------------------------------
# 优化分析投影
# ---------------------------------------------------------------------------


def test_publish_optimization_analysis_projection_writes_row(db, session_factory):
    analysis_id = _seed_succeeded_analysis_with_issue(db)

    assert publish_optimization_analysis_projection(session_factory, analysis_id) is True

    with session_factory() as session:
        row = _projection_row(
            session,
            source_type="optimization_analysis",
            source_id=analysis_id,
        )
        assert row is not None
        assert row.source_status == "succeeded"
        assert row.effective_at == DEFAULT_PERIOD_END
        snap = row.snapshot_json
        assert snap["analysis_id"] == analysis_id
        assert snap["period_start"] == (DEFAULT_PERIOD_END - timedelta(days=7)).isoformat()
        assert snap["period_end"] == DEFAULT_PERIOD_END.isoformat()
        assert snap["monitor_run_ids"] == [11, 12]
        assert snap["reason_model"] is None
        assert snap["completed_at"] == DEFAULT_PERIOD_END.isoformat()
        assert len(snap["issues"]) == 1
        issue = snap["issues"][0]
        assert issue["prompt_id"] == 7
        assert issue["prompt_type_label"] == "品类推荐"
        assert issue["priority"] == "high"
        # platform_results → platform_codes：顺序保留、去重
        assert issue["platform_codes"] == ["deepseek", "doubao", "qwen"]
        assert issue["optimization_reason"] == "需要补充权威信源"
        assert issue["analyzed_at"] is not None


def test_publish_twice_is_idempotent(db, session_factory):
    analysis_id = _seed_succeeded_analysis_with_issue(db)

    assert publish_optimization_analysis_projection(session_factory, analysis_id) is True
    assert publish_optimization_analysis_projection(session_factory, analysis_id) is True

    with session_factory() as session:
        assert _count_projections(session) == 1


def test_upsert_failure_returns_false_without_raising(db, session_factory, monkeypatch):
    analysis_id = _seed_succeeded_analysis_with_issue(db)

    def _boom(*args, **kwargs):
        raise RuntimeError("upsert boom")

    monkeypatch.setattr(
        "app.geo_generate.services.report_projection"
        ".upsert_generation_report_projection",
        _boom,
    )

    assert publish_optimization_analysis_projection(session_factory, analysis_id) is False

    with session_factory() as session:
        assert _count_projections(session) == 0


@pytest.mark.parametrize("status", ["pending", "running", "failed"])
def test_non_succeeded_analysis_not_published(db, session_factory, status):
    project_id = _create_project(db)
    analysis = create_analysis(
        db,
        project_id=project_id,
        target_brand_id=1,
        period_end=DEFAULT_PERIOD_END,
        monitor_run_ids=[],
        status=status,
        tenant_id=TENANT_ID,
    )
    db.commit()

    assert (
        publish_optimization_analysis_projection(session_factory, analysis.id) is False
    )

    with session_factory() as session:
        assert _count_projections(session) == 0


def test_missing_analysis_returns_false_without_raising(session_factory):
    assert publish_optimization_analysis_projection(session_factory, 424242) is False


# ---------------------------------------------------------------------------
# 文章投影
# ---------------------------------------------------------------------------


def test_publish_article_projection_writes_row(db, session_factory):
    article_id = _seed_completed_article(db)

    assert publish_article_projection(session_factory, article_id) is True

    with session_factory() as session:
        row = _projection_row(session, source_type="article", source_id=article_id)
        assert row is not None
        assert row.source_status == "completed"
        snap = row.snapshot_json
        assert snap["article_id"] == article_id
        assert snap["title"] == "适合发布的标题"
        assert snap["status"] == "completed"
        assert snap["article_type"] == {
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
        }
        assert snap["publication_source"]["source_id"] == "example.com"
        assert snap["optimization_issue_ids"] == [101]
        assert snap["adapted_platform"] == [
            {"platform_code": "deepseek", "platform_name": "DeepSeek"}
        ]
        assert snap["generation_completed_at"] is not None


@pytest.mark.parametrize("status", ["pending", "generating", "failed"])
def test_non_completed_article_not_published(db, session_factory, status):
    project_id = _create_project(db)
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=project_id,
            target_brand_id=1,
            status=status,
        ),
    )
    db.commit()

    assert publish_article_projection(session_factory, int(row.id)) is False

    with session_factory() as session:
        assert _count_projections(session) == 0


# ---------------------------------------------------------------------------
# 快照脱敏契约
# ---------------------------------------------------------------------------


def test_snapshot_excludes_forbidden_fields(db, session_factory):
    secret_prompt = "SECRET_FULL_PROMPT_9f8e"
    secret_reason_prompt = "SECRET_REASON_PROMPT_9f8e"
    secret_md = "SECRET_CONTENT_MARKDOWN_9f8e"
    project_id = _create_project(db)
    analysis = create_analysis(
        db,
        project_id=project_id,
        target_brand_id=1,
        period_end=DEFAULT_PERIOD_END,
        monitor_run_ids=[],
        status="succeeded",
        tenant_id=TENANT_ID,
    )
    issue = create_issue(
        db,
        analysis_id=analysis.id,
        project_id=project_id,
        prompt_id=5,
        platform_results=[{"platform_code": "deepseek"}],
        tenant_id=TENANT_ID,
    )
    issue.prompt_text = secret_prompt
    issue.reason_prompt = {"system": secret_reason_prompt}
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=project_id,
            target_brand_id=1,
            status="completed",
            title="脱敏测试",
            content_markdown=secret_md,
        ),
    )
    db.commit()

    assert publish_optimization_analysis_projection(session_factory, analysis.id) is True
    assert publish_article_projection(session_factory, int(row.id)) is True

    with session_factory() as session:
        analysis_row = _projection_row(
            session, source_type="optimization_analysis", source_id=analysis.id
        )
        article_row = _projection_row(
            session, source_type="article", source_id=row.id
        )
    analysis_dump = json.dumps(analysis_row.snapshot_json, ensure_ascii=False)
    article_dump = json.dumps(article_row.snapshot_json, ensure_ascii=False)
    assert secret_prompt not in analysis_dump
    assert secret_reason_prompt not in analysis_dump
    assert "reason_prompt" not in analysis_dump
    assert secret_md not in article_dump
    # 源行中的优化快照（含内部理由提示词）不得进入文章快照
    assert "内部理由提示词" not in article_dump


# ---------------------------------------------------------------------------
# 流水线集成：成功落库后发布、投影失败不影响生成结果
# ---------------------------------------------------------------------------


def test_pipeline_succeeded_publishes_projection(db, session_factory):
    analysis_id = _seed_pipeline_analysis(db)

    outcome = run_analysis_pipeline(
        session_factory,
        analysis_id,
        reason_generator=FakeReasonGenerator(),
    )

    assert outcome == "succeeded"
    with session_factory() as session:
        analysis = session.get(OptimizationAnalysis, analysis_id)
        assert analysis is not None
        assert analysis.status == "succeeded"
        row = _projection_row(
            session, source_type="optimization_analysis", source_id=analysis_id
        )
        assert row is not None
        assert row.source_status == "succeeded"
        assert row.snapshot_json["analysis_id"] == analysis_id
        assert row.snapshot_json["issues"][0]["platform_codes"] == ["deepseek"]


def test_pipeline_succeeded_despite_projection_failure(db, session_factory, monkeypatch):
    analysis_id = _seed_pipeline_analysis(db)

    def _boom(*args, **kwargs):
        raise RuntimeError("upsert boom")

    monkeypatch.setattr(
        "app.geo_generate.services.report_projection"
        ".upsert_generation_report_projection",
        _boom,
    )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis_id,
        reason_generator=FakeReasonGenerator(),
    )

    assert outcome == "succeeded"
    with session_factory() as session:
        analysis = session.get(OptimizationAnalysis, analysis_id)
        assert analysis is not None
        assert analysis.status == "succeeded"
        assert _count_projections(session) == 0


# ---------------------------------------------------------------------------
# 文章生成流水线集成：completed 落库后发布
# ---------------------------------------------------------------------------


def _final_output_md(
    *, title: str = "适合发布的标题", content: str = "## 直接回答\n\n正文"
) -> str:
    return f"# {title}\n\n{content}"


def test_article_pipeline_completed_publishes_projection(
    session_factory, pending_article_with_live_context
):
    from langchain_core.messages import AIMessage

    from app.geo_generate.services.article_generation.service import (
        run_article_generation,
    )
    from app.geo_generate.services.knowledge.client import FakeKnowledgeBaseClient
    from tests.geo_generate.conftest import FakeToolCallingChatModel

    model = FakeToolCallingChatModel([AIMessage(content=_final_output_md())])

    outcome = run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        model_factory=lambda: model,
        kb_client_factory=lambda: FakeKnowledgeBaseClient(),
    )

    assert outcome == "succeeded"
    with session_factory() as session:
        row = _projection_row(
            session, source_type="article", source_id=pending_article_with_live_context
        )
        assert row is not None
        assert row.source_status == "completed"
        assert row.snapshot_json["article_id"] == pending_article_with_live_context
        assert row.snapshot_json["title"] == "适合发布的标题"
        assert row.snapshot_json["status"] == "completed"

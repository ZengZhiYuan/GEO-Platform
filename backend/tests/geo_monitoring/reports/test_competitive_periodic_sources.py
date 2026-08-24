"""二期竞争周期报告第 3 章：信源优化分析的确定性事实来源契约。

生成域投影（geo_report_generation_projection）不再是本模板的事实来源：
- context 构建只产生占位 section，不读取生成域投影、不导入报告 LLM service；
- Worker 注入已校验的 source_optimization_section 后，确定性列只来自事实快照；
- 无候选时按固定提示文案渲染。
"""

from __future__ import annotations

from datetime import datetime

from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
)
from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
    upsert_generation_report_projection,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)


def _seed_generation_projection(db, project_id: int) -> None:
    """写入生成域优化分析 / 文章投影（新契约下不应影响报告第 3 章）。"""
    upsert_generation_report_projection(
        db,
        project_id=project_id,
        source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=100,
        source_status="succeeded",
        effective_at=datetime(2026, 8, 10, 2, 0, 0),
        snapshot={
            "analysis_id": 100,
            "issues": [
                {
                    "issue_id": 501,
                    "prompt_id": 1,
                    "priority": "high",
                    "platform_codes": ["qwen"],
                    "optimization_reason": "生成域优化理由",
                    "analyzed_at": "2026-08-10T01:00:00Z",
                }
            ],
        },
    )
    upsert_generation_report_projection(
        db,
        project_id=project_id,
        source_type=PROJECTION_SOURCE_ARTICLE,
        source_id=200,
        source_status="completed",
        effective_at=datetime(2026, 8, 11, 2, 0, 0),
        snapshot={"article_id": 200, "title": "生成域文章", "status": "completed"},
    )


def test_generation_projection_does_not_affect_context(session_factory):
    """生成域投影存在与否都不影响 context 第 3 章（不再读取该表）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        _seed_generation_projection(db, seed["project_id"])
        db.commit()
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    section = context["source_optimization"]
    assert section["status"]["status"] == "not_configured"
    assert section["status"]["reason_code"] == "report_llm_not_run"
    assert section["priority_rows"] == []
    assert section["strategy_cards"] == []
    assert section["note"] == "正式报告生成时形成信源优化分析"
    html = render_competitive_html(context)
    assert "生成域优化投影" not in html
    assert "生成域优化理由" not in html


def test_context_accepts_validated_section_via_options(session_factory):
    """Worker 注入已校验的第 3 章 section：确定性列与 LLM 分析原样进入 context。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    section = {
        "status": {
            "status": "complete",
            "reason_code": "complete",
            "reason": "信源优化分析完整",
        },
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "priority_rows": [
            {
                "source_key": "travel.example",
                "source_name": "旅行站",
                "source_type": "ota_travel",
                "source_type_name": "OTA/旅行平台",
                "citation_count": 3,
                "priority": "P0",
                "core_problem": "引用集中",
                "expected_platforms": ["qwen"],
                "expected_metric": "建议目标",
            }
        ],
        "strategy_cards": [],
        "note": "「建议目标」不是已实现指标",
    }
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            options={"source_optimization_section": section},
        )
    assert context["source_optimization"]["overall_analysis"] == (
        "基于第 1、2 章事实的总体判断"
    )
    row = context["source_optimization"]["priority_rows"][0]
    assert row["source_key"] == "travel.example"
    assert row["citation_count"] == 3


def test_preview_context_does_not_import_report_llm_service(session_factory):
    """预览构建 context 不导入报告 LLM service（无 LLM 副作用）。"""
    import app.geo_monitoring.reports.competitive_periodic_context as ctx_module

    assert "report_source_optimization" not in ctx_module.__dict__
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert context["source_optimization"]["status"]["reason_code"] == "report_llm_not_run"
    assert context["source_optimization"]["note"] == "正式报告生成时形成信源优化分析"


def test_context_build_never_calls_report_llm(session_factory, monkeypatch):
    """context 构建路径调用报告 LLM 即失败（预览无副作用契约）。"""
    import app.geo_monitoring.reports.report_source_optimization as rso_module

    def _forbid(*_args, **_kwargs):
        raise AssertionError("context 构建不得调用报告 LLM service")

    monkeypatch.setattr(rso_module, "generate_report_source_optimization", _forbid)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert context["source_optimization"]["status"]["reason_code"] == "report_llm_not_run"

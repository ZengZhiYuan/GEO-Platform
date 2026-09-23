"""二期竞争周期报告第 3 章：信源优化分析的确定性事实来源契约。

- context 构建只产生占位 section，不读取生成域、不导入报告 LLM service；
- Worker 注入已校验的 source_optimization_section 后，确定性列只来自事实快照；
- 无候选时按固定提示文案渲染。
"""

from __future__ import annotations

import json

from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    HISTORY_PROMPT_SPECS,
    seed_competitive_periodic_project,
    seed_history_cited_works,
)
def test_context_accepts_validated_section_via_options(session_factory):
    """Worker 注入已校验的第 3 章 section（v2 issues）：确定性列与 LLM 分析原样进入 context。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    section = {
        "status": {
            "status": "complete",
            "reason_code": "complete",
            "reason": "信源优化分析完整",
        },
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "issues": [
            {
                "source_key": "travel.example",
                "source_name": "旅行站",
                "source_type": "ota_travel",
                "source_type_name": "OTA/旅行平台",
                "citation_count": 3,
                "priority": "P0",
                "problem": "travel.example 引用集中，覆盖不足",
                "how_to_optimize": "建议在 travel.example 补齐专题内容",
                "article_plan": ["发布目的地选择方法文章"],
                "expected_platforms": ["qwen"],
                "expected_platforms_text": "通义千问",
                "recommendation": "建议优先补齐高频问题对应内容",
            }
        ],
        "note": "信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于第 1、2 章事实生成；建议仅供后续优化执行参考。",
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
    row = context["source_optimization"]["issues"][0]
    assert row["source_key"] == "travel.example"
    assert row["citation_count"] == 3
    assert row["recommendation"]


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

    monkeypatch.setattr(
        rso_module, "generate_report_source_optimization_plan", _forbid
    )
    monkeypatch.setattr(
        rso_module, "generate_report_source_optimization_issue", _forbid
    )
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert context["source_optimization"]["status"]["reason_code"] == "report_llm_not_run"


def test_fact_snapshot_excludes_work_citation_history_section(session_factory):
    """2.6 章节、完整文章 URL 与完整历史问题一律不进入报告 LLM 事实包。"""
    from datetime import datetime

    from app.geo_monitoring.reports.report_source_optimization import (
        build_report_source_optimization_fact_snapshot,
    )
    from app.geo_monitoring.reports.storage import GeoReport

    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", prompt_specs=HISTORY_PROMPT_SPECS
    )
    seed_history_cited_works(session_factory, seed, count=2)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
        report = GeoReport(
            project_id=seed["project_id"],
            run_id=None,
            status="generating",
            format="pdf",
            file_name="fact-snapshot.pdf",
            relative_storage_path=None,
            report_type="weekly",
            template_code="competitive_periodic_v2",
            period_start=datetime(2026, 8, 10, 0, 0, 0),
            period_end=datetime(2026, 8, 17, 0, 0, 0),
        )
        db.add(report)
        db.commit()
        # 2.6 章节确实已进入渲染 context（并非因为缺数据而缺席）
        assert context["work_citation_history"]["historically_cited_work_count"] == 2
        fact_snapshot = build_report_source_optimization_fact_snapshot(
            report=report, context=context
        )
    serialized = json.dumps(fact_snapshot, ensure_ascii=False)
    assert "work_citation_history" not in fact_snapshot
    assert "work_citation_history" not in serialized
    assert "完整历史问题" not in serialized
    # 长中文历史问题、完整 URL 与历史文章标题不得作为 LLM 输入出现
    assert "请比较各文旅品牌在夏季亲子游场景下的服务体验" not in serialized
    assert "https://example.com/very/long/path" not in serialized
    assert "历史被引文章1" not in serialized

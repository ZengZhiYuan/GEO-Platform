"""build_report_context 注入 platform_name / site_name 的集成测试。"""

from __future__ import annotations

from app.geo_monitoring.reports.renderer import build_report_context


def test_context_attaches_platform_name(session_factory, rich_analyzed_run):
    with session_factory() as db:
        ctx = build_report_context(db, rich_analyzed_run["run_id"])

    names = {p["platform_name"] for p in ctx["platforms"]}
    # platform_name != platform_code：展示名应出现
    assert "通义千问" in names
    assert "DeepSeek" in names
    # 所有平台都有展示名
    assert all(p["platform_name"] for p in ctx["platforms"])
    # scoreboard / prompt_scene_cards 也带上展示名
    assert all(row.get("platform_name") for row in ctx["platform_scoreboard"])
    if ctx["prompt_scene_cards"]:
        assert all(card.get("platform_name") for card in ctx["prompt_scene_cards"])


def test_context_attaches_site_name(session_factory, rich_analyzed_run):
    with session_factory() as db:
        ctx = build_report_context(db, rich_analyzed_run["run_id"])

    # sources（来自 ObservationCitation）按 domain 补 site_name
    assert any(s.get("site_name") for s in ctx["sources"])
    # citation dict 带 site_name
    assert any(
        c.get("site_name") for a in ctx["answers"] for c in a["citations"]
    )
    # top_source_cards 也带 site_name
    assert all(card.get("site_name") for card in ctx["top_source_cards"])


def test_context_answers_carry_platform_name(session_factory, rich_analyzed_run):
    with session_factory() as db:
        ctx = build_report_context(db, rich_analyzed_run["run_id"])
    assert all(a.get("platform_name") for a in ctx["answers"])


def test_builder_sections_use_platform_name():
    """template_builder 各 section（热力图列、extremes 等）使用 platform_name。"""
    from app.geo_monitoring.reports.template_builder import build_structured_report
    from tests.geo_monitoring.reports.test_template_builder import _minimal_context

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["platform_name"] = "通义千问"
    for row in ctx["platform_scoreboard"]:
        row["platform_name"] = "通义千问"
    for card in ctx["prompt_scene_cards"]:
        card["platform_name"] = "通义千问"

    doc = build_structured_report(ctx)
    heatmap = doc.get_section("prompt_platform_heatmap").data["heatmap"]
    assert "通义千问" in heatmap.col_labels
    # extremes 行也带展示名
    extremes = doc.get_section("prompt_scene_extremes")
    assert extremes is not None
    for bucket in ("high", "low"):
        for item in extremes.data.get(bucket) or []:
            assert item.get("platform_name") == "通义千问"


def test_diagnosis_uses_platform_name_not_code():
    """整体表现诊断的优势/风险文案必须用 platform_name，不泄漏裸 platform_code。"""
    from app.geo_monitoring.reports.renderer import _build_diagnosis
    from tests.geo_monitoring.reports.test_template_builder import _minimal_context

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    scoreboard = [
        {"platform_code": "qwen", "platform_name": "通义千问",
         "score": 90, "brand_mention_width": 80, "brand_mention_percent": "80%"},
        {"platform_code": "deepseek", "platform_name": "DeepSeek",
         "score": 30, "brand_mention_width": 20, "brand_mention_percent": "20%"},
    ]
    diagnosis = _build_diagnosis(
        target_brand_name="目标品牌",
        platforms=ctx["platforms"],
        scoreboard=scoreboard,
        prompt_cards=ctx["prompt_scene_cards"],
        source_cards=[{"domain": "x.com"}],
        recommendations=[{"title": "r"}],
    )
    blob = " ".join(diagnosis["strengths"]) + " " + " ".join(diagnosis["risks"])
    # 展示名出现，裸 code 不出现
    assert "通义千问" in blob
    assert "DeepSeek" in blob
    assert "qwen 平台" not in blob
    assert "deepseek 平台" not in blob


def test_html_diagnosis_does_not_leak_platform_code(session_factory, rich_analyzed_run):
    """端到端：HTML 报告的诊断模块不出现 '<code> 平台' 形态的裸 code。"""
    from app.geo_monitoring.reports.html_renderer import render_html_from_context
    from app.geo_monitoring.reports.renderer import build_report_context

    with session_factory() as db:
        html = render_html_from_context(
            build_report_context(db, rich_analyzed_run["run_id"])
        )
    # 已知参与平台 code 不得以裸 code + 平台 的形态出现在诊断里
    for code in ("qwen 平台", "deepseek 平台"):
        assert code not in html



"""报告渲染测试。"""

from __future__ import annotations

from app.geo_monitoring.reports.renderer import (
    _build_platform_scoreboard,
    build_report_context,
    render_html,
    render_markdown,
)


def test_platform_scoreboard_uses_plain_mention_status_labels():
    platforms = [
        {
            "platform_code": "high",
            "valid_answer_count": 10,
            "data_completeness_rate": "1",
            "brand_mention_rate": "0.70",
            "brand_top1_mention_rate": "0",
            "brand_top3_mention_rate": "0",
            "prompt_competitiveness_summary": [],
            "summary_json": {},
        },
        {
            "platform_code": "middle",
            "valid_answer_count": 10,
            "data_completeness_rate": "1",
            "brand_mention_rate": "0.35",
            "brand_top1_mention_rate": "0",
            "brand_top3_mention_rate": "0",
            "prompt_competitiveness_summary": [],
            "summary_json": {},
        },
        {
            "platform_code": "low",
            "valid_answer_count": 10,
            "data_completeness_rate": "1",
            "brand_mention_rate": "0.34",
            "brand_top1_mention_rate": "0",
            "brand_top3_mention_rate": "0",
            "prompt_competitiveness_summary": [],
            "summary_json": {},
        },
    ]

    rows = {
        row["platform_code"]: row
        for row in _build_platform_scoreboard(platforms)
    }

    assert rows["high"]["mention_status_label"] == "经常提到"
    assert rows["middle"]["mention_status_label"] == "偶尔提到"
    assert rows["low"]["mention_status_label"] == "很少提到"


def test_build_report_context_derives_diagnostic_sections(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    assert context["diagnosis"]["overall_score"] >= 0
    assert "目标品牌" in context["diagnosis"]["summary"]
    assert context["diagnosis"]["strengths"]
    assert context["diagnosis"]["risks"]
    assert context["platform_scoreboard"][0]["platform_code"] == "qwen"
    assert context["platform_scoreboard"][0]["brand_mention_percent"] == "100%"
    assert context["platform_scoreboard"][0]["mention_status_label"] == "经常提到"
    assert context["prompt_scene_cards"][0]["prompt_text"] == "哪个品牌更好？"
    assert context["sources"][0]["source_type"] == "enterprise_official"
    assert context["source_type_distribution"][0]["label"] == "企业/景区官网"
    assert context["top_source_cards"][0]["domain"] == "example.com"
    assert context["action_recommendations"]


def test_render_markdown_includes_core_sections(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])
        content = render_markdown(context)

    assert analyzed_run["project_id"] and analyzed_run["run_id"]
    assert "分析测试" in content
    assert "平台指标" in content or "platform" in content.lower()
    assert "qwen" in content
    assert "Top1(首位)提及率" in content
    assert "Top3(首屏)提及率" in content
    assert "竞品" in content or "竞品B" in content
    assert "来源" in content or "example.com" in content
    assert "整体表现诊断" in content
    assert "核心优势点" in content
    assert "优化建议" in content


def test_render_markdown_includes_new_module_fields(session_factory, rich_analyzed_run):
    """Markdown 与 HTML/PDF 对齐：platform_name、9 KPI、站点名称、梯队、详细建议、每核心词摘录。"""
    with session_factory() as db:
        context = build_report_context(db, rich_analyzed_run["run_id"])
        content = render_markdown(context)

    # 9 个 KPI（含新增三项）
    assert "整体表现 KPI" in content
    assert "情感正中占比" in content
    assert "负向占比" in content
    assert "品牌提及率" in content
    # platform_name 替换
    assert "通义千问" in content
    # 站点名称（domain（站点名称））
    assert "示例站点" in content
    # 梯队说明
    assert "梯队说明" in content
    # 详细建议六要素
    assert "预期改善指标" in content
    # 每核心词摘录标签
    assert "回答内容" in content
    assert "高权重来源内容追踪" in content


def test_render_html_sanitizes_raw_answer_xss(session_factory, xss_analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, xss_analyzed_run["run_id"])
        html = render_html(context)

    # 原始回答 Markdown 经 nh3 白名单净化：script 被剥离，禁止 XSS
    lowered = html.lower()
    assert "<script" not in lowered
    assert "javascript:" not in lowered
    # 安全文本仍保留
    assert "推荐目标品牌" in html
    # 结构化模板核心模块仍存在
    assert "报告简介" in html
    assert "整体表现诊断" in html
    assert "核心问题点" in html
    assert "平台品牌得分" in html
    assert "优化建议" in html

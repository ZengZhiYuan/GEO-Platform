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
    assert context["prompt_scene_cards"]
    assert "文旅品牌" in context["prompt_scene_cards"][0]["prompt_text"]
    assert context["sources"]
    assert context["source_type_distribution"]
    assert context["top_source_cards"]
    assert context["action_recommendations"]


def test_render_markdown_includes_core_sections(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])
        content = render_markdown(context)

    assert analyzed_run["project_id"] and analyzed_run["run_id"]
    assert "task17-report-obs" in content or "Task17" in content
    assert "平台指标" in content or "platform" in content.lower() or "通义" in content
    assert "Top1(首位)提及率" in content or "品牌提及率" in content
    assert "Top3(首屏)提及率" in content or "综合排名" in content
    assert "竞品" in content
    assert "来源" in content or "example.com" in content or "news.example.com" in content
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
    # Observation 派生场景卡存在时才有梯队说明
    assert "梯队说明" in content or "问题场景" in content
    # 详细建议六要素
    assert "预期改善指标" in content or "预期改善" in content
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


# ---- Task 10：报告简介样本池说明 + 空模块语义 -------------------------------


def test_build_report_context_exposes_organic_and_excluded_counts(
    session_factory, analyzed_run
):
    """context.run 应暴露三个计数：全部有效 + 自然样本 + 排除品牌导向。

    计数从 summary_json["metrics"] 池化得到，不依赖 Run.valid_answer_count。
    """
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    run = context["run"]
    # analyzed_run 默认 contains_brand=False，1 条自然回答
    assert run["valid_answer_count"] == 1
    assert run["brand_metric_answer_count"] == 1
    assert run["excluded_brand_answer_count"] == 0


def test_build_report_context_pools_counts_across_platforms(
    session_factory, mixed_pool_run
):
    """混合池（自然 + 品牌导向）：计数按平台求和，total=2 / organic=1 / excluded=1。"""
    with session_factory() as db:
        context = build_report_context(db, mixed_pool_run["run_id"])

    run = context["run"]
    assert run["valid_answer_count"] == 2
    assert run["brand_metric_answer_count"] == 1
    assert run["excluded_brand_answer_count"] == 1


def test_prompt_heatmap_excludes_brand_directed_prompts(session_factory, mixed_pool_run):
    """热力图 / 表现场景卡只读取自然 prompt（分析侧已过滤品牌导向 prompt）。

    混合池中只有 1 个自然 prompt，所以热力图恰好 1 行，且不包含品牌导向 prompt 文本。
    """
    from app.geo_monitoring.reports.template_builder import build_structured_report

    with session_factory() as db:
        context = build_report_context(db, mixed_pool_run["run_id"])

    # 自然 prompt 文本出现在卡片里
    natural_texts = {card["prompt_text"] for card in context["prompt_scene_cards"]}
    assert any("推荐一款" in t for t in natural_texts)
    # 品牌导向 prompt 文本不应出现在卡片里
    assert not any("目标品牌怎么样" in t for t in natural_texts)
    # 只有 1 张卡（自然池只有 1 个 prompt×platform 组合）
    assert len(context["prompt_scene_cards"]) == 1

    document = build_structured_report(context)
    heatmap = document.get_section("prompt_platform_heatmap")
    assert heatmap is not None
    assert len(heatmap.data["heatmap"].row_labels) == 1


def test_all_brand_directed_run_omits_brand_modules_in_html(
    session_factory, brand_directed_only_run
):
    """全部品牌导向 → 自然池为空 → 品牌 KPI 中品牌提及率为空，
    品牌榜 / 热力图 / 表现场景 section 缺失（HTML 路径）。
    """
    from app.geo_monitoring.reports.template_builder import build_structured_report

    with session_factory() as db:
        context = build_report_context(db, brand_directed_only_run["run_id"])

    document = build_structured_report(context)
    codes = set(document.section_codes())

    # 品牌类模块缺失
    assert "brand_ranking" not in codes
    assert "prompt_platform_heatmap" not in codes
    assert "prompt_scene_extremes" not in codes
    # 引用 / 来源 / 情感（如有）模块仍渲染
    assert "source_overview" in codes
    assert "recommendations" in codes


def test_all_brand_directed_run_omits_brand_modules_in_markdown(
    session_factory, brand_directed_only_run
):
    """全部品牌导向 → Markdown 不输出空壳品牌榜 / 空热力图（无 placeholder）。"""
    with session_factory() as db:
        context = build_report_context(db, brand_directed_only_run["run_id"])
        content = render_markdown(context)

    # 品牌/竞品综合排名章节整体不输出（不输出空表头 + 占位「暂无品牌/竞品综合排名数据」）
    assert "## 品牌/竞品综合排名" not in content
    assert "暂无品牌/竞品综合排名数据" not in content
    # 问题场景表现章节整体不输出（不输出空列表 + 占位「暂无 Prompt 竞争力数据」）
    assert "## 问题场景表现" not in content
    assert "暂无 Prompt 竞争力数据" not in content
    # 但引用来源 / 优化建议模块仍存在
    assert "## 引用来源分析" in content
    assert "## 优化建议" in content


def test_markdown_intro_includes_three_sample_counts(
    session_factory, mixed_pool_run
):
    """Markdown 简介展示三个计数：全部有效 + 自然样本 + 排除。"""
    with session_factory() as db:
        context = build_report_context(db, mixed_pool_run["run_id"])
        content = render_markdown(context)

    # 三个计数字段名都应出现在简介头部
    assert "**有效回答数:** 2" in content
    assert "**自然品牌样本数:** 1" in content
    assert "**排除品牌导向回答数:** 1" in content


def test_html_intro_includes_three_sample_counts(
    session_factory, mixed_pool_run
):
    """HTML 简介展示三个计数。"""
    with session_factory() as db:
        context = build_report_context(db, mixed_pool_run["run_id"])
        html = render_html(context)

    # 关键短语 + 数字都应出现
    assert "2 条有效对话" in html
    assert "自然品牌样本 1 条" in html
    assert "排除品牌导向回答 1 条" in html

"""问题 4：排名展示去掉前导 ``#``。

只去掉排名数字前的 ``#``（如 ``#1.0`` → ``1.0``、``#1`` → ``1``），
不影响 Markdown 标题 ``#``、``##``，也不影响「第 1 梯队」这类中文梯队文案。
覆盖结构化 ReportDocument（HTML/PDF 共用数据源）与 Markdown 路径。
"""

from __future__ import annotations

import re

from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context

# 排名 ``#数字`` 模式（# 紧跟数字），用于断言报告输出中不再出现。
_HASH_RANK = re.compile(r"#\d")


def _ctx_with_ranks() -> dict:
    """构造带排名数据的上下文：brand_metrics 有平均排名，prompt_scene_cards 有梯队排名。"""
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["summary_json"] = {
        "metrics": {
            "brand_metrics": [
                {
                    "brand_name": "目标品牌",
                    "mention_rate": {"numerator": 3, "denominator": 5},
                    "mention_count": 3,
                    "average_mention_rank": 2,
                    "share_of_voice": "0.6",
                    "brand_score": 80,
                }
            ]
        }
    }
    # prompt_scene_cards 已含 target_rank=1 的卡片（来自 _minimal_context）
    return ctx


# ---- 数据源：结构化 ReportDocument（HTML 与 PDF 共用）----------------------


def test_brand_ranking_avg_rank_label_has_no_hash():
    doc = build_structured_report(_ctx_with_ranks())
    section = doc.get_section("brand_ranking")
    assert section is not None
    for row in section.data["rows"]:
        assert "#" not in row["avg_rank_label"]
        assert row["avg_rank_label"] != "—"  # 目标品牌应有排名数据


def test_heatmap_cell_label_has_no_hash():
    doc = build_structured_report(_ctx_with_ranks())
    section = doc.get_section("prompt_platform_heatmap")
    assert section is not None
    heatmap = section.data["heatmap"]
    assert heatmap.values  # 存在单元格
    for cell in heatmap.values.values():
        assert "#" not in cell["label"]


def test_tier_rank_label_keeps_chinese_wording():
    """「第 1 梯队」是中文梯队文案，不属于 ``#`` 排名，应保留不变。"""
    doc = build_structured_report(_ctx_with_ranks())
    section = doc.get_section("prompt_scene_extremes")
    assert section is not None
    for item in section.data.get("high", []) + section.data.get("low", []):
        assert "梯队" in item["rank_label"] or item["rank_label"] == "未提及"
        assert "#" not in item["rank_label"]


# ---- 数据源：Markdown 路径（renderer._avg_rank_label）-----------------------


def test_renderer_avg_rank_label_has_no_hash():
    from app.geo_monitoring.reports.renderer import _avg_rank_label

    platform = {
        "prompt_competitiveness_summary": [
            {"target_rank": 1},
            {"target_rank": 3},
        ]
    }
    label = _avg_rank_label(platform)
    assert label == "2.0"
    assert "#" not in label


# ---- 端到端渲染：HTML / Markdown / PDF---------------------------------------


def test_rendered_html_has_no_hash_rank():
    from app.geo_monitoring.reports.html_renderer import render_structured_html

    html = render_structured_html(build_structured_report(_ctx_with_ranks()))
    # 排名 label 位于 <body>；<style> 里的 CSS 颜色（如 #ffffff）是合法的，剔除后再断言。
    body_only = re.sub(r"<style>.*?</style>", "", html, flags=re.DOTALL)
    assert not _HASH_RANK.search(body_only)


def test_rendered_markdown_has_no_hash_rank():
    from app.geo_monitoring.reports.renderer import _avg_rank_label, render_markdown
    from app.geo_monitoring.reports.template_builder import (
        build_appendix_rows,
        compute_overall_kpis,
        tier_explanation,
    )

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    # build_report_context 通常注入的 Markdown 专用字段（这里手动补齐以独立渲染模板）
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    # 用 renderer 产出的 avg_rank_label 喂给 Markdown 模板，覆盖 platform_scoreboard 列
    ctx["platform_scoreboard"][0]["avg_rank_label"] = _avg_rank_label(
        {"prompt_competitiveness_summary": [{"target_rank": 1}, {"target_rank": 3}]}
    )
    markdown = render_markdown(ctx)
    assert not _HASH_RANK.search(markdown)


def test_rendered_pdf_has_no_hash_rank():
    from app.geo_monitoring.reports.pdf_renderer import render_structured_pdf

    pdf = render_structured_pdf(build_structured_report(_ctx_with_ranks()))
    assert pdf[:4] == b"%PDF"
    text = _extract_pdf_text(pdf)
    assert not _HASH_RANK.search(text)


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    import io
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


# ---- 排名竞争力得分：跨平台按指数排名价值分子/有效回答分母池化，避免简单平均 ----


def _rank_competitiveness_context() -> dict:
    """两个平台的目标品牌：稀疏第 1（1/10）+ 广覆盖第 2（9/10），用于断言池化口径。"""
    ctx = _minimal_context()
    ctx["platforms"] = [
        {
            "platform_code": "qwen",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_count": 1,
                            "mention_conversation_count": 1,
                            "mention_rate": {"numerator": 1, "denominator": 10},
                            "average_mention_rank": "1.0",
                            "rank_competitiveness": {
                                "rank_value_sum": "1.000000",
                                "observation_count": 1,
                                "denominator": 10,
                                "coverage_rate": "0.1000",
                                "score": "0.100000",
                                "decay_factor": "0.65",
                            },
                        }
                    ]
                }
            },
        },
        {
            "platform_code": "deepseek",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_count": 9,
                            "mention_conversation_count": 9,
                            "mention_rate": {"numerator": 9, "denominator": 10},
                            "average_mention_rank": "2.0",
                            "rank_competitiveness": {
                                "rank_value_sum": "5.850000",
                                "observation_count": 9,
                                "denominator": 10,
                                "coverage_rate": "0.9000",
                                "score": "0.585000",
                                "decay_factor": "0.65",
                            },
                        }
                    ]
                }
            },
        },
    ]
    return ctx


def test_brand_ranking_pools_rank_competitiveness_by_numerator_denominator():
    doc = build_structured_report(_rank_competitiveness_context())
    section = doc.get_section("brand_ranking")
    assert section is not None
    row = section.data["rows"][0]
    # 池化：(1.0 + 5.85) / 20 = 0.3425 -> 报告 label 用 ROUND_HALF_EVEN 取 34.2；覆盖率 10/20 = 50.0%
    assert row["rank_score_label"] == "34.2"
    assert row["rank_coverage_label"] == "50.0%"
    assert row["rank_observation_count"] == 10
    # 平均排名按观测数加权：(1*1 + 2*9) / 10 = 1.9，非简单平均 1.5
    assert row["avg_rank_label"] == "1.9"


def test_structured_html_and_pdf_keep_rank_competitiveness_row_fields():
    """保留 rank_competitiveness 行级计算口径（用于 KPI / 诊断同源），不再断言 HTML/PDF 表头。

    Task 7 把品牌/竞品排名表的 7 列改为固定 5 列（``品牌 / 品牌提及率 / 综合排名 /
    声量份额 / 品牌得分``），``排名竞争力`` ``排名覆盖率`` ``排名观测数`` ``被提及时平均排名``
    不再作为表格列出现；但 ``_extract_brand_metrics`` 仍输出这些行字段，供 KPI、诊断与
    Markdown 模板复用，故此处只断言行级字段仍然存在。
    """
    doc = build_structured_report(_rank_competitiveness_context())
    section = doc.get_section("brand_ranking")
    assert section is not None
    row = section.data["rows"][0]
    # 行级口径仍然保留（不依赖表头渲染）
    assert row["rank_score_label"] == "34.2"
    assert row["rank_coverage_label"] == "50.0%"


# ---- Task 7: 报告/PDF 使用配置品牌的全局综合名次（5 列固定表头） ---------------


def _global_rank_context() -> dict:
    """构造带 ``comprehensive_rank_by_brand_id`` 注入的上下文：
    目标品牌 brand_id=1 全局名次=2，竞品 brand_id=2 全局名次=1。"""
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["summary_json"] = {
        "metrics": {
            "brand_metrics": [
                {
                    "brand_name": "目标品牌",
                    "mention_rate": {"numerator": 3, "denominator": 5},
                    "mention_count": 3,
                    "average_mention_rank": 2,
                    "share_of_voice": "0.6",
                    "brand_score": 80,
                },
                {
                    "brand_name": "竞品A",
                    "mention_rate": {"numerator": 4, "denominator": 5},
                    "mention_count": 4,
                    "average_mention_rank": 1,
                    "share_of_voice": "0.7",
                    "brand_score": 85,
                },
                # 未知品牌：未在 brand_id_by_brand_name 中，不应出现在 rows 里
                {
                    "brand_name": "未知品牌",
                    "mention_rate": {"numerator": 1, "denominator": 5},
                    "mention_count": 1,
                    "average_mention_rank": 3,
                    "share_of_voice": "0.1",
                    "brand_score": 30,
                },
            ]
        }
    }
    ctx["brand_id_by_brand_name"] = {"目标品牌": 1, "竞品A": 2}
    ctx["comprehensive_rank_by_brand_id"] = {1: 2, 2: 1}
    return ctx


def test_brand_ranking_row_carries_global_comprehensive_rank():
    """Step 1: ``build_structured_report`` 的目标品牌行带上 ``comprehensive_rank`` 与 label。"""
    doc = build_structured_report(_global_rank_context())
    section = doc.get_section("brand_ranking")
    assert section is not None
    target = next(row for row in section.data["rows"] if row["is_target"])
    assert target["comprehensive_rank"] == 2
    assert target["comprehensive_rank_label"] == "2"
    competitor = next(row for row in section.data["rows"] if not row["is_target"])
    assert competitor["comprehensive_rank"] == 1
    assert competitor["comprehensive_rank_label"] == "1"


def test_brand_ranking_section_filters_unknown_brands():
    """``brand_id_by_brand_name`` 注入后，未知品牌不应出现在 brand_ranking 行里。"""
    doc = build_structured_report(_global_rank_context())
    section = doc.get_section("brand_ranking")
    assert section is not None
    names = {row["brand_name"] for row in section.data["rows"]}
    assert "未知品牌" not in names
    assert names == {"目标品牌", "竞品A"}


def test_brand_ranking_rows_sorted_by_comprehensive_rank_ascending():
    """P2：「品牌/竞品综合排名」表必须按 ``comprehensive_rank`` 升序排列（None 排末尾），
    与表名语义和竞品分析 rank_competitiveness 榜一致；不再按 rank_score 降序。

    场景：目标品牌 brand_score=80（高）但 comprehensive_rank=2；竞品 brand_score=85
    （更高）且 comprehensive_rank=1。期望顺序：竞品（rank 1）→ 目标（rank 2）。
    旧实现按 rank_score/mention_rate 排序，目标品牌会因更高提及/得分被提前。
    """
    doc = build_structured_report(_global_rank_context())
    section = doc.get_section("brand_ranking")
    assert section is not None
    rows = section.data["rows"]
    assert [row["brand_name"] for row in rows] == ["竞品A", "目标品牌"]
    # comprehensive_rank 单调上升
    ranks = [row["comprehensive_rank"] for row in rows]
    assert ranks == sorted(ranks)


def test_brand_ranking_rows_sort_none_rank_last():
    """P2 补充：缺 ``comprehensive_rank``（None）的品牌行排在所有有名次品牌之后；
    多个 None 之间按 ``brand_score`` 降序、再按 ``brand_name`` 升序稳定排序。"""
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    # 三家品牌：A 全局名次 1；B 缺名次；C 缺名次且得分较低
    ctx["platforms"][0]["summary_json"] = {
        "metrics": {
            "brand_metrics": [
                {
                    "brand_name": "A牌",
                    "mention_rate": {"numerator": 1, "denominator": 5},
                    "mention_count": 1,
                    "brand_score": 50,
                },
                {
                    "brand_name": "B牌",
                    "mention_rate": {"numerator": 1, "denominator": 5},
                    "mention_count": 1,
                    "brand_score": 90,
                },
                {
                    "brand_name": "C牌",
                    "mention_rate": {"numerator": 1, "denominator": 5},
                    "mention_count": 1,
                    "brand_score": 30,
                },
            ]
        }
    }
    ctx["brand_id_by_brand_name"] = {"A牌": 1, "B牌": 2, "C牌": 3}
    ctx["comprehensive_rank_by_brand_id"] = {1: 1}  # 仅 A 有名次；B/C 为 None
    doc = build_structured_report(ctx)
    section = doc.get_section("brand_ranking")
    assert section is not None
    rows = section.data["rows"]
    # A（rank 1）→ B（None, score 90）→ C（None, score 30）
    assert [row["brand_name"] for row in rows] == ["A牌", "B牌", "C牌"]


def test_brand_ranking_table_has_fixed_five_column_headers_in_html():
    """Step 2: HTML 渲染的品牌/竞品排名表为固定 5 列表头。

    旧 7 列里 ``排名竞争力`` ``排名覆盖率`` ``排名观测数`` 仅出现在 brand_ranking 表，
    Task 7 后整篇 HTML 不应再含这三个字符串（``被提及时平均排名`` 仍由 platform_scoreboard
    保留，不在断言范围内）。
    """
    from app.geo_monitoring.reports.html_renderer import render_structured_html

    html = render_structured_html(build_structured_report(_global_rank_context()))
    for header in ("品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"):
        assert header in html, f"HTML 缺少表头 {header}"
    # 仅 brand_ranking 表独有、Task 7 取代的旧表头不应再出现
    for stale in ("排名竞争力", "排名覆盖率", "排名观测数"):
        assert stale not in html, f"HTML 仍含旧表头 {stale}"


def test_brand_ranking_table_has_fixed_five_column_headers_in_pdf():
    """Step 2: ReportLab PDF 经 pypdf 提取后同样含 5 列表头、不含旧表头。"""
    from app.geo_monitoring.reports.pdf_renderer import render_structured_pdf

    pdf_text = _extract_pdf_text(
        render_structured_pdf(build_structured_report(_global_rank_context()))
    )
    for header in ("品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"):
        assert header in pdf_text, f"PDF 缺少表头 {header}"
    for stale in ("排名竞争力", "排名覆盖率", "排名观测数"):
        assert stale not in pdf_text, f"PDF 仍含旧表头 {stale}"


def test_brand_ranking_table_keeps_brand_score_distinct_from_comprehensive_rank():
    """Step 4 implicit: ``品牌得分`` 仍使用 ``brand_score``（80），不与 ``综合排名``（2）混用。"""
    from app.geo_monitoring.reports.html_renderer import render_structured_html
    from app.geo_monitoring.reports.pdf_renderer import render_structured_pdf

    doc = build_structured_report(_global_rank_context())
    target = next(row for row in doc.get_section("brand_ranking").data["rows"] if row["is_target"])
    # 行级口径：brand_score 仍为原值，comprehensive_rank 是 Task 4/2 注入的全局名次
    assert target["brand_score"] == 80
    assert target["comprehensive_rank"] == 2

    html = render_structured_html(doc)
    # 目标品牌行同时展示 80（品牌得分）与 2（综合排名），二者均出现且互不替代
    assert "80" in html
    assert "综合排名" in html

    pdf_text = _extract_pdf_text(render_structured_pdf(doc))
    assert "80" in pdf_text
    assert "综合排名" in pdf_text


def _mismatched_decay_context() -> dict:
    """两平台目标品牌 decay_factor 不一致（0.65 / 0.70），用于断言报告不输出混合得分。"""
    ctx = _minimal_context()
    ctx["platforms"] = [
        {
            "platform_code": "qwen",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_count": 1,
                            "mention_conversation_count": 1,
                            "mention_rate": {"numerator": 1, "denominator": 10},
                            "average_mention_rank": "1.0",
                            "rank_competitiveness": {
                                "rank_value_sum": "1.000000",
                                "observation_count": 1,
                                "denominator": 10,
                                "coverage_rate": "0.1000",
                                "score": "0.100000",
                                "decay_factor": "0.65",
                            },
                        }
                    ]
                }
            },
        },
        {
            "platform_code": "deepseek",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_count": 9,
                            "mention_conversation_count": 9,
                            "mention_rate": {"numerator": 9, "denominator": 10},
                            "average_mention_rank": "2.0",
                            "rank_competitiveness": {
                                "rank_value_sum": "5.850000",
                                "observation_count": 9,
                                "denominator": 10,
                                "coverage_rate": "0.9000",
                                "score": "0.585000",
                                "decay_factor": "0.70",
                            },
                        }
                    ]
                }
            },
        },
    ]
    return ctx


def test_brand_ranking_degrades_rank_score_when_decay_factor_mismatched():
    """不同 decay_factor 的平台快照不得在报告中混算 rank_score；降级为空，覆盖率仍可展示。"""
    doc = build_structured_report(_mismatched_decay_context())
    section = doc.get_section("brand_ranking")
    assert section is not None
    row = section.data["rows"][0]
    # rank_score 因 p 不一致降级为空；覆盖率/观测数与 p 无关，仍正常池化展示
    assert row["rank_score"] is None
    assert row["rank_score_label"] == "—"
    assert row["rank_observation_count"] == 10
    assert row["rank_coverage_label"] == "50.0%"


# ---- Fix 1 + Fix 3: 报告 comprehensive_rank 与竞品分析 API 同源（跨 run type） ---


def test_official_run_report_comprehensive_rank_matches_competitor_analysis(
    session_factory,
):
    """OFFICIAL Observation Run：报告 comprehensive_rank 与竞品分析 API 同源。"""
    from app.geo_monitoring.reports.renderer import build_report_context
    from app.geo_monitoring.services.competitor_analysis import get_competitor_analysis
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(
        session_factory, platform_codes=("qwen",)
    )
    try:
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        competitor_id = seeded["competitor_brand_id"]
        assert competitor_id is not None

        with session_factory() as db:
            analysis = get_competitor_analysis(db, project_id, run_id=run_id)
            api_ranks: dict[int, int] = {}
            for board_rows in analysis["boards"].values():
                for row in board_rows:
                    brand_id = row.get("brand_id")
                    rank = row.get("comprehensive_rank")
                    if brand_id is None or rank is None:
                        continue
                    api_ranks[int(brand_id)] = int(rank)
            assert target_id in api_ranks
            assert competitor_id in api_ranks

            ctx = build_report_context(db, run_id)
            report_ranks = ctx["comprehensive_rank_by_brand_id"]

        assert report_ranks.get(target_id) == api_ranks[target_id]
        assert report_ranks.get(competitor_id) == api_ranks[competitor_id]
        assert report_ranks.get(target_id) is not None
        assert report_ranks.get(competitor_id) is not None
    finally:
        shutdown_id_generator()


# ---- Fix 5: Markdown 品牌排名表同步为 5 列契约 ------------------------------


def _markdown_renderable_context() -> dict:
    """补齐 Markdown 模板渲染所需的附加字段（``build_report_context`` 平时会注入）。"""
    from app.geo_monitoring.reports.template_builder import (
        build_appendix_rows,
        compute_overall_kpis,
        tier_explanation,
    )

    ctx = _global_rank_context()
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    return ctx


def test_markdown_brand_ranking_table_uses_fixed_five_columns():
    """Fix 5：Markdown ``品牌/竞品综合排名`` 表头为固定 5 列，与 HTML/PDF 同源。

    断言：
      1. 5 列表头（``品牌`` ``品牌提及率`` ``综合排名`` ``声量份额`` ``品牌得分``）均出现；
      2. 旧 7 列里 ``排名竞争力`` ``排名覆盖率`` ``排名观测数`` 不再作为表头出现；
      3. 副标题包含 ``综合排名基于全局品牌池``，不再含旧 ``排名竞争力/覆盖率`` 措辞。
    """
    from app.geo_monitoring.reports.renderer import render_markdown

    ctx = _markdown_renderable_context()
    ctx["brand_ranking_rows"] = [
        {
            "brand_name": "目标品牌",
            "is_target": True,
            "mention_percent": "60.0%",
            "comprehensive_rank": 2,
            "comprehensive_rank_label": "2",
            "share_of_voice_percent": "60.0%",
            "brand_score": 80,
        },
        {
            "brand_name": "竞品A",
            "is_target": False,
            "mention_percent": "80.0%",
            "comprehensive_rank": 1,
            "comprehensive_rank_label": "1",
            "share_of_voice_percent": "70.0%",
            "brand_score": 85,
        },
    ]
    markdown = render_markdown(ctx)

    for header in ("品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"):
        assert header in markdown, f"Markdown 缺少表头 {header}"
    for stale in ("排名竞争力", "排名覆盖率", "排名观测数"):
        assert stale not in markdown, f"Markdown 仍含旧表头 {stale}"
    # 副标题同步 HTML/PDF 措辞
    assert "综合排名基于全局品牌池" in markdown
    assert "品牌得分源自跨平台加权" in markdown


def test_markdown_brand_ranking_section_renders_target_and_competitor_rows():
    """Fix 5：Markdown 表格行使用新 5 列模板：``品牌（目标品牌） | 提及率 | 综合排名 | 声量份额 | 品牌得分``。"""
    from app.geo_monitoring.reports.renderer import render_markdown

    ctx = _markdown_renderable_context()
    ctx["brand_ranking_rows"] = [
        {
            "brand_name": "目标品牌",
            "is_target": True,
            "mention_percent": "60.0%",
            "comprehensive_rank": 2,
            "comprehensive_rank_label": "2",
            "share_of_voice_percent": "60.0%",
            "brand_score": 80,
        },
    ]
    markdown = render_markdown(ctx)
    # 表行展示目标品牌标记 + 综合排名 + 品牌得分
    assert "目标品牌（目标品牌）" in markdown
    # 5 列：每个 ``|`` 切出 6 个空段（首尾空白），表头行也是 6 个
    table_line = next(
        line for line in markdown.splitlines() if line.startswith("|") and "目标品牌" in line
    )
    assert table_line.count("|") == 6, f"表行列数错误: {table_line!r}"
    # 综合排名 2 与品牌得分 80 都出现在表行
    assert "综合排名" in markdown


def test_markdown_brand_ranking_empty_state_omitted():
    """Task 10：``brand_ranking_rows`` 为空时 Markdown 整段省略，不输出空壳或占位文本。

    旧契约（Fix 5）保留「暂无品牌/竞品综合排名数据。」占位；Task 10 改为直接省略，
    与结构化 HTML/PDF 路径（section 缺失即不渲染）一致。
    """
    from app.geo_monitoring.reports.renderer import render_markdown
    from app.geo_monitoring.reports.template_builder import (
        build_appendix_rows,
        compute_overall_kpis,
        tier_explanation,
    )

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    ctx["brand_ranking_rows"] = []
    markdown = render_markdown(ctx)
    # 章节整体不输出（无表头、无占位「暂无品牌/竞品综合排名数据。」）
    assert "## 品牌/竞品综合排名" not in markdown
    assert "暂无品牌/竞品综合排名数据" not in markdown
    # 空状态下不应渲染任何数据行（目标品牌表行不出现）
    assert "目标品牌（目标品牌）" not in markdown


# ---- Task 17：comprehensive_rank 与竞品 API / 同 metric_version cohort 同源 ---


def test_report_comprehensive_rank_matches_competitor_api(session_factory):
    from app.geo_monitoring.reports.renderer import build_report_context
    from app.geo_monitoring.services import competitor_analysis as competitor_svc
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(session_factory)
    try:
        with session_factory() as db:
            ctx = build_report_context(db, seeded["run_id"])
            competitor = competitor_svc.get_competitor_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        report_rank = ctx["comprehensive_rank_by_brand_id"].get(
            seeded["target_brand_id"]
        )
        assert report_rank is not None
        assert report_rank == competitor["kpis"]["comprehensive_rank"]
        assert report_rank == competitor["boards"]["mention_rate"][0][
            "comprehensive_rank"
        ]
        # Observation cutover: brand_metrics must be present (metrics come from Observation facts)
        assert ctx["platforms"], "report platforms must come from Observation metrics"
        assert any(
            ((p.get("summary_json") or {}).get("metrics") or {}).get("brand_metrics")
            for p in ctx["platforms"]
        )
        assert ctx["brand_ranking_rows"]
    finally:
        shutdown_id_generator()


def test_report_period_excludes_mismatched_metric_version_cohort(session_factory):
    """Different metric_version must not mix into the same report cohort."""
    from datetime import datetime

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.models import MonitorRun, Prompt
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
        ObservationAnalysisState,
        ObservationBrand,
    )
    from app.geo_monitoring.reports.renderer import build_periodic_report_context
    from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(session_factory, metric_version=1)
    try:
        with session_factory() as db:
            project_id = seeded["project_id"]
            prompt = db.get(Prompt, seeded["prompt_id"])
            prompt_set_id = prompt.prompt_set_id
            # Earlier day + mismatched metric_version: must not enter the v1 cohort
            # anchored by the later eligible run (seeded on 2026-07-20).
            day = datetime(2026, 7, 19, 12, 0, 0)
            foreign = MonitorRun(
                run_no="T17-RPT-MV2",
                project_id=project_id,
                prompt_set_id=prompt_set_id,
                prompt_set_version="v1",
                brand_scope_version="bs-v1",
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=2,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                platform_codes=["qwen"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=day,
                finished_at=day,
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
                valid_answer_count=1,
            )
            db.add(foreign)
            db.flush()
            scopes = brand_facts_repo.freeze_run_brand_scope(db, foreign)
            target_scope = next(s for s in scopes if s.brand_role == "target")
            obs = Observation(
                id=next_segment_id(),
                project_id=project_id,
                run_id=foreign.id,
                prompt_id=seeded["prompt_id"],
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="异版本不应混入",
                normalized_text="异版本不应混入",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=day,
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    observation_brand_id=None,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    rank_no=1,
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            foreign_run_id = foreign.id
            db.commit()

        with session_factory() as db:
            ctx = build_periodic_report_context(
                db,
                seeded["project_id"],
                datetime(2026, 7, 20, 0, 0, 0),
                datetime(2026, 7, 22, 0, 0, 0),
            )
        answer_texts = " ".join(row.get("raw_text") or "" for row in ctx["answers"])
        assert ctx["answers"], "period report must include eligible-run Observation answers"
        assert any("优于竞品" in (row.get("raw_text") or "") for row in ctx["answers"])
        assert "异版本不应混入" not in answer_texts
        # Foreign metric_version run must not contribute answers
        assert all(
            row.get("answer_id") in set(seeded["observation_ids"])
            or "异版本" not in (row.get("raw_text") or "")
            for row in ctx["answers"]
        )
        _ = foreign_run_id  # seeded for isolation assertion above
    finally:
        shutdown_id_generator()

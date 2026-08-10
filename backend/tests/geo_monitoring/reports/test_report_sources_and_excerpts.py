"""引用 Top5 / 高权重来源 / 信源机会 / 原始回答摘录 测试。"""

from __future__ import annotations

from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


# ---- 各平台引用 Top5（问题 3）---------------------------------------------


def test_platform_top5_one_table_per_platform_with_site_name():
    ctx = _minimal_context(with_sources=False)
    ctx["sources"] = [
        {"platform_code": "qwen", "platform_name": "通义千问",
         "domain": "a.com", "source_name": "A站", "site_name": "A站点",
         "citation_count": 5, "brand_related_count": 1, "share_rate": "0.5"},
        {"platform_code": "deepseek", "platform_name": "DeepSeek",
         "domain": "b.com", "source_name": "B站", "site_name": "B站点",
         "citation_count": 3, "brand_related_count": 0, "share_rate": "0.3"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("platform_source_top10")
    assert sec is not None
    platform_codes = {t["platform_code"] for t in sec.data["tables"]}
    assert platform_codes == {"qwen", "deepseek"}
    # 每张表行带 site_name
    for table in sec.data["tables"]:
        assert table["platform_name"]
        for row in table["rows"]:
            assert row["site_name"]


def test_platform_top5_handles_null_platform_group():
    ctx = _minimal_context(with_sources=False)
    ctx["sources"] = [
        {"platform_code": None, "domain": "c.com", "source_name": "C站",
         "site_name": "C站点", "citation_count": 2, "brand_related_count": 0,
         "share_rate": "0.2"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("platform_source_top10")
    assert sec is not None
    assert len(sec.data["tables"]) == 1


# ---- 各平台引用 Top5（问题 3：Top10→Top5 + 展示所有平台）----------------------


def test_platform_source_top5_limits_rows_and_keeps_all_platforms():
    """问题 3：每个平台只取引用 Top5，且所有有来源数据的平台都生成一张表。"""
    ctx = _minimal_context(with_sources=False)
    sources = []
    for code, name in (("qwen", "通义千问"), ("deepseek", "DeepSeek")):
        # 每个平台 >5 条来源，验证只截取 Top5
        for index in range(7):
            sources.append(
                {
                    "platform_code": code,
                    "platform_name": name,
                    "domain": f"{code}{index}.com",
                    "source_name": f"{code}{index}",
                    "site_name": f"站点{code}{index}",
                    "citation_count": 10 - index,
                    "brand_related_count": 1,
                    "share_rate": "0.5",
                }
            )
    ctx["sources"] = sources

    doc = build_structured_report(ctx)
    sec = doc.get_section("platform_source_top10")
    assert sec is not None
    # 用户可见标题改为「各平台引用 Top5」
    assert sec.title == "各平台引用 Top5"
    # 所有有来源数据的平台都生成一张表（不只第一张）
    assert len(sec.data["tables"]) == 2
    assert {t["platform_code"] for t in sec.data["tables"]} == {"qwen", "deepseek"}
    # 每张表只取 Top5
    for table in sec.data["tables"]:
        assert len(table["rows"]) == 5
        # 按 citation_count 降序，Top5 即 10,9,8,7,6
        counts = [row["citation_count"] for row in table["rows"]]
        assert counts == [10, 9, 8, 7, 6]


# ---- 高权重来源内容追踪 Top5（需求 6）--------------------------------------


def test_source_tracking_top5_with_site_name():
    ctx = _minimal_context(with_sources=False)
    ctx["top_source_cards"] = [
        {"domain": f"d{i}.com", "source_name": f"S{i}", "site_name": f"站点{i}",
         "source_type": "web", "citation_count": 10 - i,
         "share_percent": f"{10 - i}%", "prompts": [], "platforms": [], "examples": []}
        for i in range(8)
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("source_tracking")
    assert sec is not None
    assert len(sec.data["cards"]) == 5
    assert all(card.site_name for card in sec.data["cards"])


# ---- 高价值信源机会 site_name（需求 7）-------------------------------------


def test_source_opportunities_carry_site_name():
    ctx = _minimal_context(with_sources=False)
    ctx["sources"] = [
        {"platform_code": "qwen", "platform_name": "通义千问",
         "domain": "x.com", "source_name": "X站", "site_name": "X站点",
         "citation_count": 4, "brand_related_count": 1, "share_rate": "0.4"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("source_opportunities")
    assert sec is not None
    assert sec.data["rows"][0]["site_name"] == "X站点"


# ---- 原始回答摘录：每核心词一条、不截断（需求 9）---------------------------


def test_appendix_strips_inline_citation_markers():
    """预览/导出附录只保留正文，剥离 [citation:N] / [reference:N] 下标。"""
    ctx = _minimal_context(with_sources=False)
    ctx["answers"] = [
        {
            "platform_code": "qwen",
            "platform_name": "通义千问",
            "prompt_id": 1,
            "prompt_text": "Q1",
            "raw_text": (
                "以历史为脉络[citation:20][citation:21]，"
                "展开壮阔画卷[reference:24][citation:25]。"
            ),
            "collected_at": "2026-07-01T00:00:00",
        },
    ]
    doc = build_structured_report(ctx)
    rows = doc.get_section("appendix_answers").data["rows"]
    assert len(rows) == 1
    assert rows[0]["raw_text"] == "以历史为脉络，展开壮阔画卷。"
    assert "[citation:" not in rows[0]["raw_text"]
    assert "[reference:" not in rows[0]["raw_text"]


def test_appendix_one_excerpt_per_prompt_not_truncated():
    long_text = "回答内容" * 300  # 远超旧 800 字符截断
    ctx = _minimal_context(with_sources=False)
    ctx["answers"] = [
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": long_text,
         "collected_at": "2026-07-01T00:00:00"},
        {"platform_code": "deepseek", "platform_name": "DeepSeek", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": "另一条",
         "collected_at": "2026-07-02T00:00:00"},
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 2,
         "prompt_text": "Q2", "raw_text": "Q2回答",
         "collected_at": "2026-07-01T00:00:00"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("appendix_answers")
    rows = sec.data["rows"]
    assert {r["prompt_id"] for r in rows} == {1, 2}
    q1 = next(r for r in rows if r["prompt_id"] == 1)
    # 稳定选择：取 collected_at 最早的（通义千问）
    assert q1["platform_name"] == "通义千问"
    # 不截断
    assert q1["raw_text"] == long_text


def test_appendix_skips_empty_raw_text():
    ctx = _minimal_context(with_sources=False)
    ctx["answers"] = [
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": "",
         "collected_at": "2026-07-01T00:00:00"},
        {"platform_code": "deepseek", "platform_name": "DeepSeek", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": "有效回答",
         "collected_at": "2026-07-02T00:00:00"},
    ]
    doc = build_structured_report(ctx)
    rows = doc.get_section("appendix_answers").data["rows"]
    assert len(rows) == 1
    assert rows[0]["raw_text"] == "有效回答"


def test_appendix_groups_by_core_keyword():
    """同一核心词下多个 Prompt 只摘一条；无核心词时 fallback 到 prompt 粒度。"""
    ctx = _minimal_context(with_sources=False)
    ctx["answers"] = [
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": "A1",
         "core_keyword_id": 10, "core_keyword": "核心词X",
         "collected_at": "2026-07-01T00:00:00"},
        {"platform_code": "deepseek", "platform_name": "DeepSeek", "prompt_id": 2,
         "prompt_text": "Q2", "raw_text": "A2",
         "core_keyword_id": 10, "core_keyword": "核心词X",
         "collected_at": "2026-07-02T00:00:00"},
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 3,
         "prompt_text": "Q3", "raw_text": "A3",
         "core_keyword_id": None, "core_keyword": "",
         "collected_at": "2026-07-01T00:00:00"},
    ]
    doc = build_structured_report(ctx)
    rows = doc.get_section("appendix_answers").data["rows"]
    # 核心词 10 合并 1 条 + 无核心词的 prompt 3 单独 1 条 = 2 条
    assert len(rows) == 2
    ck_rows = [r for r in rows if r.get("core_keyword_id") == 10]
    assert len(ck_rows) == 1
    # 稳定选择：collected_at 最早的（prompt 1）
    assert ck_rows[0]["prompt_id"] == 1
    assert ck_rows[0]["core_keyword"] == "核心词X"


# ---- Task 17：报告信源 / 摘录与 Observation 页面服务同源 --------------------


def test_report_sources_match_page_source_analysis(session_factory):
    from app.geo_monitoring.reports.renderer import build_report_context
    from app.geo_monitoring.services import source_analysis as source_svc
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(session_factory)
    try:
        with session_factory() as db:
            ctx = build_report_context(db, seeded["run_id"])
            page = source_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"], page_size=100
            )
        report_domains = {row["domain"] for row in ctx["sources"]}
        page_domains = {row["domain"] for row in page["sites"]["items"]}
        assert report_domains == page_domains
        assert "news.example.com" in report_domains
        assert "example.com" in report_domains
        report_counts: dict[str, int] = {}
        for row in ctx["sources"]:
            domain = row["domain"]
            report_counts[domain] = report_counts.get(domain, 0) + int(
                row["citation_count"]
            )
        page_counts = {
            row["domain"]: int(row["link_count"]) for row in page["sites"]["items"]
        }
        assert report_counts == page_counts
    finally:
        shutdown_id_generator()


def test_report_answers_come_from_observations_not_answers_table(session_factory):
    from app.geo_monitoring.reports.renderer import build_report_context
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(session_factory)
    try:
        with session_factory() as db:
            ctx = build_report_context(db, seeded["run_id"])
        texts = {row.get("raw_text") for row in ctx["answers"]}
        assert any("优于竞品" in (text or "") for text in texts)
        assert {row["answer_id"] for row in ctx["answers"]} == set(
            seeded["observation_ids"]
        )
    finally:
        shutdown_id_generator()


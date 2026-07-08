"""引用 Top10 / 高权重来源 / 信源机会 / 原始回答摘录 测试。"""

from __future__ import annotations

from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


# ---- 各平台引用 Top10（需求 5）---------------------------------------------


def test_platform_top10_one_table_per_platform_with_site_name():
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


def test_platform_top10_handles_null_platform_group():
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


"""二期竞争周期报告第 3 章：作品引用追踪 context 测试。

覆盖：发布窗口过滤（published_at ∈ 报告周期）、引用窗口（business_at 左闭右开）、
来源统计、作品明细、有效引用样例、query_scope 传播（complete / unavailable）、
未配置作品状态；partial 不显示为零。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

SH = ZoneInfo("Asia/Shanghai")

from app.geo_monitoring.models import TrackedWork, WorkCitationEvent
from app.geo_monitoring.reports.competitive_periodic_work_citations import (
    _trend_from_day_counts,
    build_work_citation_section,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)


def _set_projection_read(monkeypatch, enabled: bool) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_READ_ENABLED", str(enabled).lower()
    )
    # 读投影需要投影功能开启（配置校验约束）
    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_ENABLED", str(enabled).lower()
    )
    get_settings.cache_clear()


def _seed_works_and_events(session_factory, project_id: int) -> dict:
    """两篇作品：一篇本期发布（含 2 条引用），一篇上期发布（含 1 条引用）。"""
    with session_factory() as db:
        in_work = TrackedWork(
            project_id=project_id,
            title="本期发布作品",
            source_url="https://example.com/in-period",
            normalized_url="https://example.com/in-period",
            url_match_version=1,
            url_match_hash="hash-in",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        out_work = TrackedWork(
            project_id=project_id,
            title="上期发布作品",
            source_url="https://example.com/out-period",
            normalized_url="https://example.com/out-period",
            url_match_version=1,
            url_match_hash="hash-out",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 3, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add_all([in_work, out_work])
        db.flush()
        in_id, out_id = in_work.id, out_work.id

        def event(work_id: int, platform_code: str, prompt_id: int, when: datetime) -> None:
            db.add(
                WorkCitationEvent(
                    project_id=project_id,
                    work_id=work_id,
                    observation_id=work_id * 1000 + prompt_id,
                    run_id=1,
                    prompt_id=prompt_id,
                    platform_code=platform_code,
                    business_at=when,
                    stat_date=when.date(),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )

        event(in_id, "qwen", 1, datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI))
        event(in_id, "deepseek", 2, datetime(2026, 8, 14, 9, 0, 0, tzinfo=SHANGHAI))
        event(out_id, "qwen", 1, datetime(2026, 8, 5, 9, 0, 0, tzinfo=SHANGHAI))
        db.commit()
        return {"in_work_id": in_id, "out_work_id": out_id}


def test_work_citation_section_counts_published_works(
    session_factory, monkeypatch
):
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_and_events(session_factory, seed["project_id"])
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "complete"
    overview = section["overview"]
    assert overview["work_count"] == 1  # 只有本期发布的作品
    assert overview["citation_count"] == 2  # 该作品 2 条引用
    assert overview["query_scope"]["status"] == "complete"
    assert len(section["works"]) == 1
    work = section["works"][0]
    assert work["title"] == "本期发布作品"
    assert work["citation_count"] == 2
    assert "通义千问" in work["platforms"]
    assert "DeepSeek" in work["platforms"]
    # 发布来源统计
    assert len(section["source_stats"]) == 1
    source = section["source_stats"][0]
    assert source["work_count"] == 1
    assert source["cited_work_count"] == 1
    assert source["citation_count"] == 2
    # 有效引用样本：按作品聚合——1 个作品（2 条事件）→ 1 条样本
    assert len(section["samples"]) == 1
    sample = section["samples"][0]
    assert sample["url"] == "https://example.com/in-period"
    assert sample["work_title"] == "本期发布作品"
    assert sample["query_scope"] == "complete"
    assert sample["citation_count"] == 2
    assert sample["publish_platform"] == "示例站点"
    assert sample["not_published_this_period"] is False
    assert sample["citing_platforms"] == ["DeepSeek", "通义千问"]
    assert sample["question_count"] == 2
    # seed 的 Prompt p1 真实存在 → 完整文本；prompt_id=2 无行 → 回退占位
    assert sample["questions"] == ["哪个文旅品牌更值得推荐？", "Prompt #2"]


def _fake_scope(status: str, *, through=None):
    from app.geo_monitoring.services.work_citation_projection_read import (
        ResolvedCitationQueryScope,
    )

    unavailable = status == "unavailable"
    return ResolvedCitationQueryScope(
        requested_start=WEEK_START,
        requested_end=WEEK_END,
        calculated_start=None if unavailable else WEEK_START,
        calculated_end=None if unavailable else (through or WEEK_END),
        status=status,
        reason="projection_unavailable" if unavailable else "projection_range_incomplete",
        calculated_through=through,
    )


def test_work_citation_section_projection_unavailable(session_factory, monkeypatch):
    """投影范围不可用：章节 unavailable，不显示为零。"""
    _set_projection_read(monkeypatch, True)
    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.resolve_citation_query_scope",
        lambda *a, **k: _fake_scope("unavailable"),
    )
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_and_events(session_factory, seed["project_id"])
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "unavailable"
    assert section["status"]["reason_code"] == "projection_unavailable"
    assert section["overview"] is None
    assert section["source_stats"] == []
    assert section["query_scope"]["status"] == "unavailable"


def test_work_citation_section_partial_scope_keeps_status(session_factory, monkeypatch):
    """投影范围部分可用：章节 partial，统计仅覆盖已计算前缀。"""
    _set_projection_read(monkeypatch, True)
    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.resolve_citation_query_scope",
        lambda *a, **k: _fake_scope("partial", through=datetime(2026, 8, 13, 18, 0, 0, tzinfo=SHANGHAI)),
    )
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_and_events(session_factory, seed["project_id"])
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "partial"
    assert section["overview"]["query_scope"]["status"] == "partial"
    assert section["works"][0]["citation_count"] == 1  # 仅 8-13 的一条引用


def test_source_stats_group_by_domain_with_stable_key(session_factory, monkeypatch):
    """同域多作品按 normalized_domain 聚合：source_key 为稳定键，展示名/类型来自作品。

    修复前按可变展示名（source_name）聚合，同域名不同名称会被拆成多行。
    """
    from app.geo_monitoring.services.metadata import resolve_display_source_type

    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        first = TrackedWork(
            project_id=seed["project_id"], title="旅行站作品一",
            source_url="https://travel.example/a", normalized_url="https://travel.example/a",
            url_match_version=1, url_match_hash="h1",
            normalized_domain="travel.example", source_name="旅行站", source_type="ota_travel",
            published_at=datetime(2026, 8, 11, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record", link_status="normal",
        )
        second = TrackedWork(
            project_id=seed["project_id"], title="旅行站作品二",
            source_url="https://travel.example/b", normalized_url="https://travel.example/b",
            url_match_version=1, url_match_hash="h2",
            normalized_domain="travel.example", source_name=None, source_type="ota_travel",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record", link_status="normal",
        )
        other = TrackedWork(
            project_id=seed["project_id"], title="资讯站作品",
            source_url="https://news.example/a", normalized_url="https://news.example/a",
            url_match_version=1, url_match_hash="h3",
            normalized_domain="news.example", source_name="资讯站", source_type="news_media",
            published_at=datetime(2026, 8, 11, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record", link_status="normal",
        )
        db.add_all([first, second, other])
        db.flush()
        obs_seq = [0]

        def event(work_id: int, platform_code: str, prompt_id: int, when: datetime) -> None:
            obs_seq[0] += 1
            db.add(
                WorkCitationEvent(
                    project_id=seed["project_id"], work_id=work_id,
                    observation_id=work_id * 100 + obs_seq[0], run_id=1,
                    prompt_id=prompt_id, platform_code=platform_code,
                    business_at=when, stat_date=when.date(), matched_citation_count=1,
                    projection_version=1, source_fact_schema_version=1,
                )
            )

        event(first.id, "qwen", 1, datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI))
        event(first.id, "deepseek", 2, datetime(2026, 8, 14, 9, 0, 0, tzinfo=SHANGHAI))
        event(first.id, "qwen", 1, datetime(2026, 8, 15, 9, 0, 0, tzinfo=SHANGHAI))
        event(other.id, "qwen", 1, datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI))
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    row = next(
        item for item in section["source_stats"] if item["source_key"] == "travel.example"
    )
    assert row["source_name"] == "旅行站"
    assert row["source_type"] == "ota_travel"
    assert row["source_type_name"] == resolve_display_source_type("ota_travel")[1]
    assert row["work_count"] == 2
    assert row["cited_work_count"] == 1
    assert row["citation_count"] == 3
    assert row["platform_codes"] == ["deepseek", "qwen"]
    assert row["citing_prompt_count"] == 2
    assert row["data_scope"] == "complete"
    # 展示名不同域独立成行，且不暴露完整 URL
    other_row = next(
        item for item in section["source_stats"] if item["source_key"] == "news.example"
    )
    assert other_row["work_count"] == 1
    assert other_row["citation_count"] == 1


def test_source_stats_citation_counts_none_for_partial_scope(session_factory, monkeypatch):
    """投影范围 partial：source_stats 引用计数保持 None（不转换为 0）。"""
    _set_projection_read(monkeypatch, True)
    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.resolve_citation_query_scope",
        lambda *a, **k: _fake_scope("partial", through=datetime(2026, 8, 13, 18, 0, 0, tzinfo=SHANGHAI)),
    )
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_and_events(session_factory, seed["project_id"])
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    row = section["source_stats"][0]
    assert row["citation_count"] is None
    assert row["cited_work_count"] is None
    assert row["citation_rate"] is None
    assert row["citing_prompt_count"] is None
    assert row["work_count"] == 1  # 发布事实不受引用范围影响
    assert row["data_scope"] == "partial"


def test_work_citation_section_no_works_not_configured(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "not_configured"
    assert section["status"]["reason_code"] == "no_works_configured"
    assert section["overview"] is None


def test_work_citation_section_works_outside_period_zero_fact(session_factory, monkeypatch):
    """有作品但无本期发布：work_count=0 是事实，章节仍 complete。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        db.add(
            TrackedWork(
                project_id=seed["project_id"],
                title="上期作品",
                source_url="https://example.com/old",
                normalized_url="https://example.com/old",
                url_match_version=1,
                url_match_hash="hash-old",
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=datetime(2026, 8, 3, 10, 0, 0, tzinfo=SHANGHAI),
                published_at_source="article_record",
                link_status="normal",
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "complete"
    assert section["overview"]["work_count"] == 0
    assert section["overview"]["citation_count"] == 0


def test_work_citation_event_range_is_half_open(session_factory, monkeypatch):
    """business_at == period_end 的事件不计入（左闭右开）。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="边界作品",
            source_url="https://example.com/boundary",
            normalized_url="https://example.com/boundary",
            url_match_version=1,
            url_match_hash="hash-boundary",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.flush()
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work.id,
                observation_id=999001,
                run_id=1,
                prompt_id=1,
                platform_code="qwen",
                business_at=WEEK_END,  # 恰好在期末，不计入
                stat_date=WEEK_END.date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["overview"]["work_count"] == 1
    assert section["overview"]["citation_count"] == 0


def test_work_citation_sample_facts_platforms_limited_to_window(session_factory, monkeypatch):
    """P1-2：样本「引用平台」与 citation_count 同口径（business_at 计算窗口内）。

    窗口外平台引用事件不得进入样本的 citing_platforms。
    """
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="窗口作品",
            source_url="https://example.com/window",
            normalized_url="https://example.com/window",
            url_match_version=1,
            url_match_hash="hash-window",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.flush()

        obs_seq = [0]

        def event(platform_code: str, when: datetime) -> None:
            obs_seq[0] += 1
            db.add(
                WorkCitationEvent(
                    project_id=seed["project_id"],
                    work_id=work.id,
                    observation_id=work.id * 100 + obs_seq[0],
                    run_id=1,
                    prompt_id=1,
                    platform_code=platform_code,
                    business_at=when,
                    stat_date=when.date(),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )

        event("qwen", datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI))   # 窗口内
        event("deepseek", datetime(2026, 8, 5, 9, 0, 0, tzinfo=SHANGHAI))  # 窗口外（WEEK_START 之前）
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert len(section["samples"]) == 1
    sample = section["samples"][0]
    assert sample["citing_platforms"] == ["通义千问"]
    assert "DeepSeek" not in sample["citing_platforms"]


# ---------- 3.4 作品引用总结与行动建议（自动计算） ----------


def test_summary_section_auto_generated_from_citation_data(session_factory, monkeypatch):
    """3.4 总结与建议全部来自引用计算数据，非人工录入。"""
    _set_projection_read(monkeypatch, False)
    from app.geo_monitoring.reports.competitive_periodic_work_citations import (
        build_work_citation_summary_section,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_and_events(session_factory, seed["project_id"])
    with session_factory() as db:
        section = build_work_citation_summary_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "complete"
    assert any("发布作品 1 篇" in s and "被引用 2 次" in s for s in section["summary"])
    assert section["basis"] == "作品引用追踪计算数据（summary / 趋势），非人工录入"
    # 引用率 = 1/1 = 100% → 不触发低引用率建议；趋势无（单日数据点不足 → flat）
    assert section["trend"]["direction"] in ("flat", "up", "down")
    # 建议必须存在且可追溯到事实
    assert section["suggestions"]


def test_summary_section_zero_citations_suggestion(session_factory, monkeypatch):
    """引用为零：给出“均未被引用，建议核查收录”的规则化建议。"""
    _set_projection_read(monkeypatch, False)
    from app.geo_monitoring.reports.competitive_periodic_work_citations import (
        build_work_citation_summary_section,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        db.add(
            TrackedWork(
                project_id=seed["project_id"],
                title="未被引用作品",
                source_url="https://example.com/uncited",
                normalized_url="https://example.com/uncited",
                url_match_version=1,
                url_match_hash="hash-uncited",
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
                published_at_source="article_record",
                link_status="normal",
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_summary_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert any("均未被引用" in s and "核查作品收录状态" in s for s in section["suggestions"])
    assert any("被引用 0 次" in s for s in section["summary"])


def test_summary_section_trend_up(session_factory, monkeypatch):
    """引用趋势：前半 1 次 → 后半 3 次 → 上升。"""
    _set_projection_read(monkeypatch, False)
    from app.geo_monitoring.reports.competitive_periodic_work_citations import (
        build_work_citation_summary_section,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="趋势作品",
            source_url="https://example.com/trend",
            normalized_url="https://example.com/trend",
            url_match_version=1,
            url_match_hash="hash-trend",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 11, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.flush()
        # 前半 8-11 一条，后半 8-14/8-15 两条
        for day, count in ((11, 1), (14, 1), (15, 2)):
            for _ in range(count):
                db.add(
                    WorkCitationEvent(
                        project_id=seed["project_id"],
                        work_id=work.id,
                        observation_id=work.id * 100 + day + _,
                        run_id=1,
                        prompt_id=1,
                        platform_code="qwen",
                        business_at=datetime(2026, 8, day, 10, 0, 0, tzinfo=SHANGHAI),
                        stat_date=datetime(2026, 8, day).date(),
                        matched_citation_count=1,
                        projection_version=1,
                        source_fact_schema_version=1,
                    )
                )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_summary_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["trend"]["direction"] == "up"
    assert any("趋势上升" in s for s in section["summary"])
    assert any("上升趋势" in s and "维持当前投放节奏" in s for s in section["suggestions"])

def test_p14_trend_counts_full_window_with_zero_days():
    """引用趋势按完整窗口切半：前半全为零 → 判为上升而非持平（P1-4 修复验证）。"""
    start = datetime(2026, 8, 10, 0, 0, tzinfo=SH)
    end = datetime(2026, 8, 17, 0, 0, tzinfo=SH)
    # 仅后半有引用（8-14/8-15），前半（8-10~8-13）为零
    day_counts = [
        (datetime(2026, 8, 14).date(), 1),
        (datetime(2026, 8, 15).date(), 2),
    ]
    trend = _trend_from_day_counts(day_counts, window_start=start, window_end=end)
    assert trend["direction"] == "up"
    assert trend["first_half"] == 0
    assert trend["second_half"] == 3
    assert trend["window_days"] == 7


def _build_section(session_factory, monkeypatch):
    """本文件既有结构：关闭投影读取，构建完整作品引用章节（含引用事件夹具）。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_and_events(session_factory, seed["project_id"])
    with session_factory() as db:
        return build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )


def test_overview_cited_count_and_rate(session_factory, monkeypatch):
    result = _build_section(session_factory, monkeypatch)
    overview = result["overview"]
    assert overview["cited_work_count"] >= 0
    if overview["work_count"] > 0:
        assert overview["citation_rate"] is not None
        assert "%" in overview["citation_rate"]


def test_sample_card_fields_are_data_derived(session_factory, monkeypatch):
    result = _build_section(session_factory, monkeypatch)
    if not result["samples"]:
        pytest.skip("夹具未含引用事件")
    sample = result["samples"][0]
    assert sample["work_title"]
    assert sample["publish_platform"]
    assert sample["url"]
    assert sample["citing_platforms"]
    assert sample["question_count"] >= 1
    assert sample["questions"]
    assert sample["citation_count"] >= 1
    assert sample["last_cited_at"] != "—"


def _seed_works_with_citation_scale(
    session_factory, project_id: int, *, with_daily: bool = False
) -> None:
    """三篇本期作品 + 引用差异：A 2 条事件、B 1 条事件、C 无事件；可选补 daily 行。"""
    from app.geo_monitoring.models import WorkCitationDaily

    def work(title: str, days_ago: int) -> TrackedWork:
        return TrackedWork(
            project_id=project_id,
            title=title,
            source_url=f"https://example.com/{title}",
            normalized_url=f"https://example.com/{title}",
            url_match_version=1,
            url_match_hash=f"hash-{title}",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI)
            - timedelta(days=days_ago),
            published_at_source="article_record",
            link_status="normal",
        )

    def event(work_id: int, prompt_id: int, when: datetime) -> None:
        db.add(
            WorkCitationEvent(
                project_id=project_id,
                work_id=work_id,
                observation_id=work_id * 1000 + prompt_id,
                run_id=1,
                prompt_id=prompt_id,
                platform_code="qwen",
                business_at=when,
                stat_date=when.date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )

    def daily(work_id: int, count: int, stat_date: datetime.date) -> None:
        when = datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI)
        db.add(
            WorkCitationDaily(
                project_id=project_id,
                work_id=work_id,
                stat_date=stat_date,
                platform_code="qwen",
                citation_count=count,
                matched_citation_count=count,
                daily_citing_prompt_count=1,
                first_cited_at=when,
                last_cited_at=when,
                projection_version=1,
                rebuilt_at=when,
            )
        )

    with session_factory() as db:
        # 故意乱序插入（C、A、B），保证排序断言真正由排序逻辑产生
        work_c = work("作品C", days_ago=0)
        work_a = work("作品A", days_ago=2)
        work_b = work("作品B", days_ago=1)
        db.add_all([work_c, work_a, work_b])
        db.flush()
        event(work_a.id, 1, datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI))
        event(work_a.id, 2, datetime(2026, 8, 14, 9, 0, 0, tzinfo=SHANGHAI))
        event(work_b.id, 3, datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI))
        if with_daily:
            # A：事件 2 条 + daily 3 条 → 取较大值 3；B：事件 1 条 + daily 0 → 1；
            # C：无事件 + daily 2 条 → 2（仅日汇总表有数据）
            daily(work_a.id, 3, date(2026, 8, 13))
            daily(work_c.id, 2, date(2026, 8, 14))
        db.commit()


def test_work_rows_sorted_by_citation_count_desc(session_factory, monkeypatch):
    """2.3 作品明细按引用次数降序：有引用次数的作品排在前面。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_with_citation_scale(session_factory, seed["project_id"])
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert [w["title"] for w in section["works"]] == ["作品A", "作品B", "作品C"]
    assert [w["citation_count"] for w in section["works"]] == [2, 1, 0]


def test_work_citation_daily_rows_merged(session_factory, monkeypatch):
    """作品引用计数合并日汇总表：daily 与 event 取较大值，无事件作品也能拿到 daily 计数。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_works_with_citation_scale(session_factory, seed["project_id"], with_daily=True)
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    by_title = {w["title"]: w for w in section["works"]}
    assert by_title["作品A"]["citation_count"] == 3   # max(事件 2, daily 3)
    assert by_title["作品B"]["citation_count"] == 1   # max(事件 1, daily 0)
    assert by_title["作品C"]["citation_count"] == 2   # 仅 daily 有数据
    assert section["overview"]["citation_count"] == 6
    assert section["overview"]["cited_work_count"] == 3
    # 排序仍按合并后引用次数降序
    assert [w["title"] for w in section["works"]] == ["作品A", "作品C", "作品B"]


# ---------- 2.4 有效引用样本（按作品聚合，含非本周新发作品） ----------


def test_sample_includes_previously_published_work_cited_this_week(session_factory, monkeypatch):
    """2.4 口径：只限制本周有引用，不限制本周发布——上周发布作品本周被引也进样本。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        old_work = TrackedWork(
            project_id=seed["project_id"],
            title="上周发布作品",
            source_url="https://example.com/old",
            normalized_url="https://example.com/old",
            url_match_version=1,
            url_match_hash="hash-old",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 3, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(old_work)
        db.flush()
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=old_work.id,
                observation_id=old_work.id * 1000 + 1,
                run_id=1,
                prompt_id=1,
                platform_code="qwen",
                business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI),
                stat_date=date(2026, 8, 13),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert len(section["samples"]) == 1
    sample = section["samples"][0]
    assert sample["work_title"] == "上周发布作品"
    assert sample["not_published_this_period"] is True
    assert sample["published_at"] == "2026-08-03 10:00:00"


def test_sample_questions_list_full_prompt_text(session_factory, monkeypatch):
    """问题清单：窗口内去重后的完整 prompt_text。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        prompt_specs=[
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？"},
            {"code": "p2", "text": "哪个主题乐园更值得去？"},
        ],
    )
    p1, p2 = seed["prompt_ids"]
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="双问题作品",
            source_url="https://example.com/two",
            normalized_url="https://example.com/two",
            url_match_version=1,
            url_match_hash="hash-two",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.flush()
        for prompt_id, platform, day in ((p1, "qwen", 13), (p2, "deepseek", 14), (p1, "qwen", 15)):
            db.add(
                WorkCitationEvent(
                    project_id=seed["project_id"],
                    work_id=work.id,
                    observation_id=work.id * 1000 + day,
                    run_id=1,
                    prompt_id=prompt_id,
                    platform_code=platform,
                    business_at=datetime(2026, 8, day, 9, 0, 0, tzinfo=SHANGHAI),
                    stat_date=date(2026, 8, day),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    sample = section["samples"][0]
    assert sample["question_count"] == 2
    assert sample["questions"] == ["哪个文旅品牌更值得推荐？", "哪个主题乐园更值得去？"]


def test_samples_sorted_by_citation_count_desc_and_limited(session_factory, monkeypatch):
    """样本最多 5 条，引用次数降序。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        obs_seq = [0]
        works: list[TrackedWork] = []
        for i in range(6):
            w = TrackedWork(
                project_id=seed["project_id"],
                title=f"作品{i}",
                source_url=f"https://example.com/w{i}",
                normalized_url=f"https://example.com/w{i}",
                url_match_version=1,
                url_match_hash=f"hash-w{i}",
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
                published_at_source="article_record",
                link_status="normal",
            )
            db.add(w)
            works.append(w)
        db.flush()
        for i, w in enumerate(works):
            for _ in range(6 - i):  # 作品0 被引 6 次 … 作品5 被引 1 次
                obs_seq[0] += 1
                db.add(
                    WorkCitationEvent(
                        project_id=seed["project_id"],
                        work_id=w.id,
                        observation_id=w.id * 1000 + obs_seq[0],
                        run_id=1,
                        prompt_id=1,
                        platform_code="qwen",
                        business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI),
                        stat_date=date(2026, 8, 13),
                        matched_citation_count=1,
                        projection_version=1,
                        source_fact_schema_version=1,
                    )
                )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    samples = section["samples"]
    assert len(samples) == 5
    assert [s["work_title"] for s in samples] == ["作品0", "作品1", "作品2", "作品3", "作品4"]
    assert [s["citation_count"] for s in samples] == [6, 5, 4, 3, 2]


def test_sample_missing_published_at_renders_dash(session_factory, monkeypatch):
    """发布时间缺失：显示「—」，不标注非上周新发。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="无发布时间作品",
            source_url="https://example.com/no-pub",
            normalized_url="https://example.com/no-pub",
            url_match_version=1,
            url_match_hash="hash-no-pub",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=None,
            link_status="normal",
        )
        db.add(work)
        db.flush()
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work.id,
                observation_id=work.id * 1000 + 1,
                run_id=1,
                prompt_id=1,
                platform_code="qwen",
                business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI),
                stat_date=date(2026, 8, 13),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    sample = section["samples"][0]
    assert sample["published_at"] == "—"
    assert sample["not_published_this_period"] is False

"""二期竞争周期报告第 2 章：信源优化投影只读接入测试。

覆盖：优化投影 -> 优先级行（高/中/低标签、批次锚点、预期指标=暂无运营目标）；
文章投影 -> 策略卡；无投影 -> not_configured；不写敏感字段；不编造引用数。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import Prompt, PromptSet
from app.geo_monitoring.observation_models import Observation, ObservationCitation
from app.geo_monitoring.reports.competitive_periodic_sources import (
    build_source_optimization_section,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)
from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
    upsert_generation_report_projection,
)


def _seed_optimization_projection(
    db,
    *,
    project_id: int,
    analysis_id: int = 100,
    priority: str = "high",
    article: bool = True,
    effective_at=None,
) -> None:
    snapshot = {
        "analysis_id": analysis_id,
        "period_start": "2026-08-03T16:00:00Z",
        "period_end": "2026-08-10T16:00:00Z",
        "monitor_run_ids": [1],
        "reason_model": "llm",
        "completed_at": "2026-08-10T02:00:00Z",
        "issues": [
            {
                "issue_id": 500 + analysis_id,
                "prompt_id": 1,
                "prompt_type_label": "品牌推荐类",
                "priority": priority,
                "platform_codes": ["qwen", "deepseek"],
                "optimization_reason": "目标品牌在文旅推荐场景提及率偏低",
                "analyzed_at": "2026-08-10T01:00:00Z",
            }
        ],
    }
    upsert_generation_report_projection(
        db,
        project_id=project_id,
        source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=analysis_id,
        source_status="succeeded",
        effective_at=effective_at or datetime(2026, 8, 10, 2, 0, 0),
        snapshot=snapshot,
    )
    if article:
        upsert_generation_report_projection(
            db,
            project_id=project_id,
            source_type=PROJECTION_SOURCE_ARTICLE,
            source_id=200,
            source_status="completed",
            effective_at=datetime(2026, 8, 11, 2, 0, 0),
            snapshot={
                "article_id": 200,
                "title": "文旅品牌推荐指南",
                "status": "completed",
                "article_type": {"article_type_code": "form_howto", "article_type_name": "指南类"},
                "publication_source": {"name": "示例信源站"},
                # 关联的是优化问题主键（issue_id），与 prompt_id 不同（P1 修复验证）
                "optimization_issue_ids": [500 + analysis_id],
                "adapted_platform": {"platform_codes": ["qwen"]},
                "generation_completed_at": "2026-08-11T02:00:00Z",
            },
        )
    db.commit()


def test_source_section_priority_rows_with_batch_anchor(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        _seed_optimization_projection(db, project_id=seed["project_id"])
        section = build_source_optimization_section(
            db, seed["project_id"], datetime(2026, 8, 10, 0, 0, 0), datetime(2026, 8, 17, 0, 0, 0)
        )
    assert section["status"]["status"] == "complete"
    rows = section["priority_rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["priority"] == "高"
    # 信源列来自监测信源事实（来源类型 + 域名数），非 Prompt 类型
    assert "域名" in row["source"]
    assert row["source"] != "品牌推荐类"
    assert "文旅推荐场景提及率偏低" in row["reason"]
    assert "分析批次 100" in row["reason_batch"]  # 批次锚点
    assert row["target_platforms"] == "qwen, deepseek"
    assert row["expected_metric"] == "暂无运营目标"
    # 信源事实接入后：引用数来自周期内信源分析（seed 有引用事实，为整数）
    assert isinstance(row["citation_count"], int)
    assert row["citation_count"] > 0


def test_source_section_priority_mapping_medium_low(db):
    project_id = 2
    for analysis_id, priority in ((101, "medium"), (102, "low")):
        _seed_optimization_projection(
            db, project_id=project_id, analysis_id=analysis_id, priority=priority, article=False
        )
    section = build_source_optimization_section(
        db, project_id, datetime(2026, 8, 10, 0, 0, 0), datetime(2026, 8, 17, 0, 0, 0)
    )
    labels = [row["priority"] for row in section["priority_rows"]]
    assert sorted(labels) == ["中", "低"]


def test_source_section_strategy_cards_from_articles(db):
    project_id = 3
    _seed_optimization_projection(db, project_id=project_id)
    section = build_source_optimization_section(
        db, project_id, datetime(2026, 8, 10, 0, 0, 0), datetime(2026, 8, 17, 0, 0, 0)
    )
    cards = section["strategy_cards"]
    assert len(cards) == 1
    card = cards[0]
    assert card["title"] == "文旅品牌推荐指南"
    assert card["source"] == "示例信源站"
    assert card["target_platforms"] == "qwen"
    assert card["expected_metric"] == "暂无运营目标"
    assert card["priority"] == "高"


def test_source_section_not_configured_without_projections(db):
    section = build_source_optimization_section(
        db, 99, datetime(2026, 8, 10, 0, 0, 0), datetime(2026, 8, 17, 0, 0, 0)
    )
    assert section["status"]["status"] == "not_configured"
    assert section["status"]["reason_code"] == "no_optimization_projection"
    assert section["priority_rows"] == []
    assert section["strategy_cards"] == []


def test_source_section_snapshot_forbids_sensitive_fields(db):
    """快照契约：完整提示词 / LLM trace / 密钥不得进入投影与报告行。"""
    project_id = 4
    _seed_optimization_projection(db, project_id=project_id)
    section = build_source_optimization_section(
        db, project_id, datetime(2026, 8, 10, 0, 0, 0), datetime(2026, 8, 17, 0, 0, 0)
    )
    raw = str(section)
    for forbidden in ("prompt_text", "reason_prompt", "trace", "api_key", "token"):
        assert forbidden not in raw


def test_source_section_filters_projections_by_period(session_factory):
    """周期外（历史）投影不进入当前报告（P1-1 修复验证）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        _seed_optimization_projection(
            db,
            project_id=seed["project_id"],
            analysis_id=100,
            article=False,
            effective_at=datetime(2026, 7, 1, 2, 0, 0),
        )
        section = build_source_optimization_section(
            db,
            seed["project_id"],
            datetime(2026, 8, 10, 0, 0, 0),
            datetime(2026, 8, 17, 0, 0, 0),
        )
    assert section["status"]["status"] == "not_configured"
    assert section["priority_rows"] == []

def test_p11_source_failure_keeps_null_and_partial(session_factory, monkeypatch):
    """信源聚合失败：引用数保持 null，章节 partial（不伪装为 0/complete）。"""

    def _boom(*_a, **_k):
        raise RuntimeError("信源服务不可用")

    monkeypatch.setattr(
        "app.geo_monitoring.services.source_analysis.get_source_facts_by_prompt",
        _boom,
    )
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        upsert_generation_report_projection(
            db,
            project_id=seed["project_id"],
            source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
            source_id=100,
            source_status="succeeded",
            effective_at=datetime(2026, 8, 10, 2, 0, 0),
            snapshot={
                "analysis_id": 100,
                "issues": [{
                    "issue_id": 501, "prompt_id": 1, "priority": "high",
                    "platform_codes": ["qwen"],
                    "optimization_reason": "理由",
                    "analyzed_at": "2026-08-10T01:00:00Z",
                }],
            },
        )
        db.commit()
        section = build_source_optimization_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "partial"
    assert section["status"]["reason_code"] == "source_analysis_unavailable"
    assert section["priority_rows"][0]["citation_count"] is None


def test_strategy_card_links_issue_from_later_batch_same_prompt(session_factory):
    """同 Prompt 跨多个分析批次：文章关联第二批次的 issue 仍能取到优先级。

    旧实现按 prompt_id+setdefault 建索引只保留首个 issue，第二个批次的
    issue 无法被文章关联；修复后按 issue_id 建索引。
    """
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        for analysis_id, issue_id, priority in (
            (110, 610, "high"),
            (111, 611, "medium"),
        ):
            upsert_generation_report_projection(
                db,
                project_id=seed["project_id"],
                source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
                source_id=analysis_id,
                source_status="succeeded",
                effective_at=datetime(2026, 8, 10, 2, 0, 0),
                snapshot={
                    "analysis_id": analysis_id,
                    "completed_at": "2026-08-10T02:00:00Z",
                    "issues": [
                        {
                            "issue_id": issue_id,
                            "prompt_id": seed["prompt_id"],
                            "prompt_type_label": "品牌推荐类",
                            "priority": priority,
                            "platform_codes": ["qwen"],
                            "optimization_reason": f"批次 {analysis_id} 的优化理由",
                            "analyzed_at": "2026-08-10T01:00:00Z",
                        }
                    ],
                },
            )
        upsert_generation_report_projection(
            db,
            project_id=seed["project_id"],
            source_type=PROJECTION_SOURCE_ARTICLE,
            source_id=210,
            source_status="completed",
            effective_at=datetime(2026, 8, 11, 2, 0, 0),
            snapshot={
                "article_id": 210,
                "title": "第二批次优化文章",
                "status": "completed",
                "article_type": {"article_type_code": "form_howto", "article_type_name": "指南类"},
                "publication_source": {"name": "示例信源站"},
                # 关联的是第二个批次（同一 Prompt）的 issue_id=611
                "optimization_issue_ids": [611],
                "adapted_platform": {"platform_codes": ["qwen"]},
                "generation_completed_at": "2026-08-11T02:00:00Z",
            },
        )
        db.commit()
        section = build_source_optimization_section(
            db,
            seed["project_id"],
            datetime(2026, 8, 10, 0, 0, 0),
            datetime(2026, 8, 17, 0, 0, 0),
        )
    assert len(section["priority_rows"]) == 2
    assert len(section["strategy_cards"]) == 1
    # 旧实现只能关联首个 issue（610），611 关联失败 → 优先级退回 “—”；
    # 修复后按 issue_id 命中第二个批次 issue → “中”
    assert section["strategy_cards"][0]["priority"] == "中"


def test_source_section_known_zero_citations_shows_zero(session_factory):
    """批量查询成功但 Prompt 无引用：引用数显示 0、来源 —，章节仍 complete。

    旧实现查询成功时无引用 Prompt 不在结果中，行保留 citation_count=None 与
    Prompt 类型标签；修复后按已知零展示。
    """
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        prompt_set = db.execute(
            select(PromptSet).where(PromptSet.project_id == seed["project_id"])
        ).scalar_one()
        empty_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p-no-citations",
            prompt_text="未采集的提示词",
            prompt_type="brand_recommendation",
            contains_brand=False,
            enabled=True,
            sort_order=1,
        )
        db.add(empty_prompt)
        db.flush()
        upsert_generation_report_projection(
            db,
            project_id=seed["project_id"],
            source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
            source_id=120,
            source_status="succeeded",
            effective_at=datetime(2026, 8, 10, 2, 0, 0),
            snapshot={
                "analysis_id": 120,
                "completed_at": "2026-08-10T02:00:00Z",
                "issues": [
                    {
                        "issue_id": 620,
                        "prompt_id": empty_prompt.id,
                        "prompt_type_label": "品牌推荐类",
                        "priority": "high",
                        "platform_codes": ["qwen"],
                        "optimization_reason": "无引用场景的优化理由",
                        "analyzed_at": "2026-08-10T01:00:00Z",
                    }
                ],
            },
        )
        db.commit()
        section = build_source_optimization_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert section["status"]["status"] == "complete"
    row = section["priority_rows"][0]
    assert row["citation_count"] == 0
    assert row["source"] == "—"


def test_strategy_card_links_by_issue_id_not_prompt_id(session_factory):
    """策略卡按 issue_id 关联文章（optimization_issue_ids），prompt_id 不同也可关联。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        _seed_optimization_projection(db, project_id=seed["project_id"])
        section = build_source_optimization_section(
            db, seed["project_id"], datetime(2026, 8, 10, 0, 0, 0), datetime(2026, 8, 17, 0, 0, 0)
        )
    cards = section["strategy_cards"]
    assert len(cards) == 1
    # issue_id=501（≠ prompt_id=1）仍关联到高优先级
    assert cards[0]["priority"] == "高"


def test_source_facts_by_prompt_domain_resolution_matches_source_analysis(session_factory):
    """批量信源事实与信源分析接口同口径：域名回退归一化，不可解析引用跳过。

    normalized_domain 为空但原始 domain / URL 主机名可恢复的引用计入；
    完全无效引用不计入引用数与域名数（不产生空域名）。
    """
    from app.geo_monitoring.services.source_analysis import get_source_facts_by_prompt

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        obs = (
            db.execute(
                select(Observation)
                .where(
                    Observation.project_id == seed["project_id"],
                    Observation.platform_code == "qwen",
                    Observation.run_id.in_(seed["current_run_ids"]),
                )
                .order_by(Observation.id)
            )
            .scalars()
            .first()
        )
        # A：normalized_domain 为空，原始 domain 可恢复
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=2,
                title="raw-src",
                url="https://raw.example.org/a",
                domain="raw.example.org",
                normalized_url="https://raw.example.org/a",
                normalized_domain=None,
                source_type="media",
                site_name="原始站点",
                is_citation=True,
            )
        )
        # B：normalized_domain / domain 均为空，URL 主机名可恢复
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=3,
                title="url-src",
                url="https://host.example.net/b",
                domain=None,
                normalized_url=None,
                normalized_domain=None,
                source_type="official",
                site_name="URL站点",
                is_citation=True,
            )
        )
        # C：完全无效（无域名且无 URL）→ 不计入
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=4,
                title="bad-src",
                url=None,
                domain=None,
                normalized_url=None,
                normalized_domain=None,
                source_type="media",
                site_name="坏站点",
                is_citation=True,
            )
        )
        db.commit()
        facts = get_source_facts_by_prompt(
            db,
            seed["project_id"],
            prompt_ids=[seed["prompt_id"]],
            start_at=seed["current_start"],
            end_at=seed["period_end"],
        )
    assert facts is not None
    fact = facts[seed["prompt_id"]]
    # 种子 2 条（news.example.com / example.com）+ A + B = 4；坏引用 C 不计入
    assert fact["citation_count"] == 4
    # 去重域名 4 个；空 normalized_domain 不产生空域名条目
    assert fact["site_count"] == 4


def test_source_facts_by_prompt_tied_source_types_deterministic(session_factory):
    """主要来源类型引用数并列时以来源类型代码为次级排序键，结果确定。"""
    from app.geo_monitoring.services.metadata import resolve_display_source_type
    from app.geo_monitoring.services.source_analysis import get_source_facts_by_prompt

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        facts = get_source_facts_by_prompt(
            db,
            seed["project_id"],
            prompt_ids=[seed["prompt_id"]],
            start_at=seed["current_start"],
            end_at=seed["period_end"],
        )
    assert facts is not None
    fact = facts[seed["prompt_id"]]
    # 种子同 Prompt 下 media / official 各 1 条引用并列：
    # 修复前按数据库返回顺序取首个最大，可能随行序变化；修复后按代码次级排序
    assert fact["source_type_label"] == resolve_display_source_type("official")[1]


def test_prompt_source_facts_single_batch_call(session_factory, monkeypatch):
    """信源事实一次批量聚合，不逐 Prompt 重复调用（N+1 修复验证）。"""
    from app.geo_monitoring.reports.competitive_periodic_sources import (
        _prompt_source_facts,
    )

    calls = {"n": 0}
    fake = {"1": {"citation_count": 5, "site_count": 2, "source_type_label": "新闻媒体"}}

    def fake_batch(db, project_id, **kwargs):
        calls["n"] += 1
        return dict(fake)

    monkeypatch.setattr(
        "app.geo_monitoring.services.source_analysis.get_source_facts_by_prompt",
        fake_batch,
    )
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        facts = _prompt_source_facts(
            db, seed["project_id"], seed["current_start"], seed["period_end"], [1, 2, 3]
        )
    assert calls["n"] == 1  # 多个 Prompt 只调用一次
    assert facts["1"]["citation_count"] == 5

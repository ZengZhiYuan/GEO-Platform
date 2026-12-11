"""周报运营复盘确定性事实：基准、交叉统计、发布台账与专项口径。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorRun, TrackedWork, WorkCitationEvent
from app.geo_monitoring.observation_models import Observation, ObservationCitation
from app.geo_monitoring.reports.competitive_periodic_scope import (
    build_fresh_periodic_scope_snapshot,
)
from app.geo_monitoring.reports.storage import GeoReport
from app.geo_monitoring.services.weekly_report_inputs import (
    append_weekly_report_input,
)
from app.geo_monitoring.weekly_report_input_schemas import WeeklyReportInputSubmit
from app.geo_monitoring.reports.weekly_operations_facts import (
    WeeklyOperationsScope,
    build_weekly_operations_facts,
    freeze_weekly_operations_scope,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
    shutdown_id_generator,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)
UTC_START = WEEK_START.astimezone(timezone.utc)
UTC_END = WEEK_END.astimezone(timezone.utc)


@pytest.fixture
def facts_seed(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["夜游"],
        prompt_specs=[
            {"code": "p1", "text": "杭州夜游怎么安排？", "core_keyword": "夜游"},
        ],
        current_runs=[
            {
                "completed_at": WEEK_START + timedelta(days=1, hours=12),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 1,
            },
            {
                "completed_at": WEEK_START + timedelta(days=3, hours=12),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 5,
            },
        ],
        previous_runs=[
            {
                "completed_at": WEEK_START - timedelta(days=3),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 2,
            },
            {
                "completed_at": WEEK_START - timedelta(days=1),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 5,
            },
        ],
    )
    try:
        yield seed
    finally:
        shutdown_id_generator()


def _payload(**overrides):
    payload = {
        "baseline_refs": [],
        "publication_coverage": "complete",
        "publications": [],
        "campaigns": [],
        "legacy_promoted_work_ids": [],
        "observations": [],
        "confirmed_actions": [],
        "previous_action_updates": [],
    }
    payload.update(overrides)
    return payload


def _submit(seed, payload, *, key="k1", base_revision=0, period_start=None, period_end=None):
    return WeeklyReportInputSubmit.model_validate(
        {
            "period_start": (period_start or UTC_START).isoformat(),
            "period_end": (period_end or UTC_END).isoformat(),
            "base_revision": base_revision,
            "submission_key": key,
            "schema_version": 1,
            "payload": payload,
        }
    )


def _create_input(session_factory, seed, payload, **kwargs):
    with session_factory() as db:
        return append_weekly_report_input(db, seed["project_id"], _submit(seed, payload, **kwargs))


def _create_report(session_factory, seed):
    with session_factory() as db:
        snapshot = build_fresh_periodic_scope_snapshot(
            db,
            project_id=seed["project_id"],
            period_start=WEEK_START.date(),
            period_end=WEEK_END.date(),
            timezone="Asia/Shanghai",
            template_code="competitive_periodic_v2",
        )
        report = GeoReport(
            project_id=seed["project_id"],
            run_id=None,
            status="pending",
            format="html",
            file_name="weekly.html",
            report_type="weekly",
            template_code="competitive_periodic_v2",
            period_start=UTC_START,
            period_end=UTC_END,
            generation_no=1,
            data_scope_snapshot=snapshot,
        )
        db.add(report)
        db.commit()
        db.refresh(report)
        return report.id


def _facts(session_factory, seed, report_id, input_row):
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report, input_row)
        facts = build_weekly_operations_facts(db, report, scope, {})
        return scope, facts.to_payload()


@pytest.fixture
def extended_facts_seed(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["夜游", "目标品牌"],
        prompt_specs=[
            {"code": "p1", "text": "杭州夜游怎么安排？", "core_keyword": "夜游"},
            {"code": "p2", "text": "目标品牌怎么样？", "core_keyword": "目标品牌"},
        ],
        current_runs=[
            {
                "completed_at": WEEK_START + timedelta(days=1, hours=12),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 5,
            },
            {
                "completed_at": WEEK_START + timedelta(days=3, hours=12),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 5,
            },
        ],
        previous_runs=[
            {
                "completed_at": WEEK_START - timedelta(days=3),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 2,
            },
            {
                "completed_at": WEEK_START - timedelta(days=1),
                "platform_codes": ("qwen", "deepseek"),
                "target_rank": 2,
            },
        ],
    )
    try:
        yield seed
    finally:
        shutdown_id_generator()


def test_top3_matrix_excludes_brand_keywords_and_compares_previous_week(
    session_factory, extended_facts_seed
):
    report_id = _create_report(session_factory, extended_facts_seed)
    _scope, facts = _facts(session_factory, extended_facts_seed, report_id, None)
    matrix = facts["chapter4"]["top3_matrix"]
    assert [entry["core_keyword"] for entry in matrix] == ["夜游"]
    brand_rows = [
        row for row in facts["chapter4"]["baseline_metrics"] if row["is_brand_keyword"]
    ]
    assert {row["core_keyword"] for row in brand_rows} == {"目标品牌"}
    assert all(
        not row["is_brand_keyword"]
        for row in facts["chapter4"]["baseline_metrics"]
        if row["core_keyword"] == "夜游"
    )
    platforms = {item["platform_code"]: item for item in matrix[0]["platforms"]}
    assert set(platforms) == {"qwen", "deepseek"}
    for item in platforms.values():
        assert item["current_top3_rate"] == "0.0000"
        assert item["baseline_top3_rate"] == "1.0000"
        assert item["delta_top3_pp"] == "-100.00"


def test_source_shares_group_citations_by_platform_and_source_type(
    session_factory, extended_facts_seed
):
    report_id = _create_report(session_factory, extended_facts_seed)
    _scope, facts = _facts(session_factory, extended_facts_seed, report_id, None)
    shares = {
        item["platform_code"]: item for item in facts["chapter5"]["source_shares"]
    }
    assert shares["qwen"]["current_total"] == 4
    assert shares["qwen"]["baseline_total"] == 4
    assert shares["qwen"]["rows"][0]["source_type"] == "news_media"
    assert shares["qwen"]["rows"][0]["current_rate"] == "1.0000"
    assert shares["deepseek"]["rows"][0]["source_type"] == "enterprise_official"
    assert shares["deepseek"]["rows"][0]["current_rate"] == "1.0000"


def test_citation_content_and_platform_findings_keep_only_non_brand_keywords(
    session_factory, extended_facts_seed
):
    report_id = _create_report(session_factory, extended_facts_seed)
    _scope, facts = _facts(session_factory, extended_facts_seed, report_id, None)
    content = facts["chapter5"]["citation_content"]
    assert [item["core_keyword"] for item in content] == ["夜游"]
    assert content[0]["current_titles"]
    assert content[0]["baseline_titles"]
    findings = {
        item["platform_code"]: item for item in facts["chapter5"]["platform_findings"]
    }
    assert set(findings) == {"qwen", "deepseek"}
    assert findings["qwen"]["weak_keywords"]
    assert "Top3提及率较上周下降" in findings["qwen"]["weak_keywords"][0]["reason"]


def test_publication_titles_are_sanitized_without_urls():
    from app.geo_monitoring.reports.weekly_operations_facts import (
        _publication_title_facts,
    )

    titles = _publication_title_facts(
        {
            "publications": [
                {
                    "status": "published",
                    "title": "杭州夜游攻略 https://private.example.com/a 路线",
                    "channel_code": "wechat",
                },
                {
                    "status": "published",
                    "title": "杭州夜游攻略 https://private.example.com/a 路线",
                    "channel_code": "wechat",
                },
                {"status": "draft", "title": "未发布文章", "channel_code": "wechat"},
            ]
        }
    )
    assert len(titles) == 1
    assert "https://" not in titles[0]["title"]
    assert "杭州夜游攻略" in titles[0]["title"]


@pytest.mark.parametrize("domain,is_citation,has_reference", [
    ("map.baidu.com", True, True), ("map.baidu.com.evil.example", True, False),
    ("map.baidu.com", False, False),
])
def test_automatic_answer_elements_scan_full_answers_and_effective_citations(
    session_factory, facts_seed, domain, is_citation, has_reference
):
    with session_factory() as db:
        rows = db.scalars(select(Observation).where(
            Observation.run_id.in_(facts_seed["current_run_ids"]), Observation.platform_code == "qwen",
        )).all()
        for row in rows:
            row.normalized_text = "普通推荐内容。" * 100 + "回答补充了百度地图 POI 地点信息。"
        citation = db.scalar(select(ObservationCitation).where(ObservationCitation.observation_id == rows[0].id))
        citation.normalized_domain = domain
        citation.is_citation = is_citation
        db.commit()
    report_id = _create_report(session_factory, facts_seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report)
        facts = build_weekly_operations_facts(db, report, scope, {}).to_payload()
    hints = facts["chapter4"]["answer_elements"]
    assert any(item["key"] == "baidu_poi_text" for item in hints)
    assert any(item["key"] == "baidu_map_reference" for item in hints) == has_reference
    hint = next(item for item in hints if item["key"] == "baidu_poi_text")
    assert hint["change_type"] == "newly_observed"
    assert all(len(item["excerpt"]) <= 160 for item in hint["evidence"])


def test_deleted_frozen_baseline_fails_before_element_comparison(session_factory, facts_seed):
    with session_factory() as db:
        for row in db.scalars(select(Observation).where(
            Observation.run_id.in_(facts_seed["current_run_ids"]),
        )).all():
            row.normalized_text = "回答出现百度地图 POI 地点信息。"
        db.commit()
    report_id = _create_report(session_factory, facts_seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report)
        for run_id in facts_seed["previous_run_ids"]:
            db.get(MonitorRun, run_id).is_deleted = True
        db.commit()
        # 沿用报告已有的冻结范围完整性失败，不回退为实时/缺上期比较。
        with pytest.raises(BusinessException):
            build_weekly_operations_facts(db, report, scope, {})


def test_automatic_source_freezes_project_works_without_confirmation(
    session_factory, facts_seed
):
    report_id = _create_report(session_factory, facts_seed)
    with session_factory() as db:
        works = []
        for index, (published_at, deleted, project_id) in enumerate([
            (UTC_START, False, facts_seed["project_id"]),
            (UTC_START - timedelta(days=2), False, facts_seed["project_id"]),
            (None, False, facts_seed["project_id"]),
            (UTC_END, False, facts_seed["project_id"]),
            (UTC_START, True, facts_seed["project_id"]),
            (UTC_START, False, facts_seed["project_id"] + 999),
        ]):
            url = f"https://example.com/automatic-{index}"
            work = TrackedWork(
                project_id=project_id, title=f"登记作品{index}",
                source_url=url, normalized_url=url, normalized_domain="example.com",
                url_match_hash=str(index).ljust(64, "0"), url_match_version=1,
                source_type="news_media", link_status="normal",
                published_at=published_at, is_deleted=deleted,
            )
            db.add(work)
            works.append(work)
        db.commit()
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report)
        assert scope.input_revision_id is None
        restored = WeeklyOperationsScope.from_payload(scope.to_payload())
        assert restored == scope
        # 排队期间修改不能进入已经受理的这一代。
        works[0].published_at = UTC_END
        works[0].title = "受理之后的修改"
        db.commit()
        facts = build_weekly_operations_facts(db, report, restored, {}).to_payload()
        assert facts["input"]["source"] == "database"
        pubs = facts["chapter4"]["publications"]
        assert pubs["published_total"] == 1
        assert pubs["promoted_work_count"] == 2
        assert pubs["headline"] == "本周已登记追踪作品 1 篇"
        assert pubs["undated_work_count"] == 1
        assert not facts["chapter6"]["confirmed_actions"]
        assert facts["chapter5"]["groups"]


def test_automatic_source_hash_mismatch_is_rejected(session_factory, facts_seed):
    from app.geo_monitoring.reports.weekly_operations_facts import WeeklyOperationsScopeError

    report_id = _create_report(session_factory, facts_seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report)
        tampered = scope.to_payload()
        tampered["automatic_payload"]["publication_coverage"] = "complete"
        with pytest.raises(WeeklyOperationsScopeError, match="hash"):
            build_weekly_operations_facts(
                db, report, WeeklyOperationsScope.from_payload(tampered), {}
            )


def test_automatic_source_without_previous_period_keeps_current_samples(
    session_factory, facts_seed
):
    with session_factory() as db:
        for run_id in facts_seed["previous_run_ids"]:
            db.get(MonitorRun, run_id).is_deleted = True
        db.commit()
    report_id = _create_report(session_factory, facts_seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report)
        facts = build_weekly_operations_facts(db, report, scope, {}).to_payload()
    groups = facts["chapter5"]["groups"]
    assert groups
    assert all(group["samples"]["current"] for group in groups)
    assert all(not group["samples"]["baseline"] for group in groups)
    assert all(group["delta_mention_pp"] is None for group in groups)
    assert all(not group["direction_conclusion_allowed"] for group in groups)


def test_automatic_incomparable_group_disallows_direction_with_paired_samples(
    session_factory, facts_seed, monkeypatch
):
    from app.geo_monitoring.reports import weekly_operations_facts as facts_mod

    with session_factory() as db:
        for run_id in facts_seed["previous_run_ids"]:
            db.get(MonitorRun, run_id).prompt_set_version = 99
        db.commit()
    report_id = _create_report(session_factory, facts_seed)
    # 配对数量充足也不能越过统计范围不可比的边界。
    monkeypatch.setattr(facts_mod, "_group_samples", lambda *args, **kwargs: (
        {"current": [], "baseline": []}, {"current": 6, "baseline": 6, "paired": 6},
    ))
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        scope = freeze_weekly_operations_scope(db, report)
        facts = build_weekly_operations_facts(db, report, scope, {}).to_payload()
    groups = facts["chapter5"]["groups"]
    assert groups
    assert all(not group["comparable"] for group in groups)
    assert all(not group["direction_conclusion_allowed"] for group in groups)


def test_overlapping_baselines_aggregate_independently(
    session_factory, facts_seed
):
    seed = facts_seed
    prev1, prev2 = seed["previous_run_ids"]
    report_id = _create_report(session_factory, seed)
    payload = _payload(
        baseline_refs=[
            {
                "key": "b1",
                "label": "基准一",
                "kind": "milestone",
                "selector": "fixed_runs",
                "start_at": (UTC_START - timedelta(days=14)).isoformat(),
                "end_at": UTC_START.isoformat(),
                "run_ids": [prev1],
            },
            {
                "key": "b2",
                "label": "基准二",
                "kind": "milestone",
                "selector": "fixed_runs",
                "start_at": (UTC_START - timedelta(days=14)).isoformat(),
                "end_at": UTC_START.isoformat(),
                "run_ids": [prev1, prev2],
            },
        ]
    )
    input_row = _create_input(session_factory, seed, payload)
    scope, facts = _facts(session_factory, seed, report_id, input_row)

    baselines = {item["key"]: item for item in facts["baselines"]}
    assert set(baselines) >= {"previous", "b1", "b2"}
    assert baselines["b1"]["run_ids"] == [prev1]
    assert baselines["b2"]["run_ids"] == [prev1, prev2]

    rows = facts["chapter4"]["baseline_metrics"]
    b1 = {r["platform_code"]: r for r in rows if r["baseline_key"] == "b1"}
    b2 = {r["platform_code"]: r for r in rows if r["baseline_key"] == "b2"}
    for platform in ("qwen", "deepseek"):
        b1_den = b1[platform]["denominator"]
        b2_den = b2[platform]["denominator"]
        assert b1_den == 1
        assert b2_den == 2
        assert b2_den == 2 * b1_den

    # 单 Prompt 场景：可配对样本仅 1 条，只展示样例、不下方向性结论
    groups = facts["chapter5"]["groups"]
    assert groups
    assert groups[0]["sample_counts"]["paired"] == 1
    assert groups[0]["direction_conclusion_allowed"] is False


def test_incomparable_baseline_retains_values_without_delta(
    session_factory, facts_seed
):
    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    prev1 = seed["previous_run_ids"][0]
    # 把紧邻上期首 Run 的 Prompt 集版本改为 v2，制造版本不可比
    with session_factory() as db:
        db.get(MonitorRun, prev1).prompt_set_version = "v2"
        db.commit()
    payload = _payload(
        baseline_refs=[
            {
                "key": "old",
                "label": "历史里程碑",
                "kind": "milestone",
                "selector": "fixed_runs",
                "start_at": (UTC_START - timedelta(days=14)).isoformat(),
                "end_at": UTC_START.isoformat(),
                "run_ids": [prev1],
            }
        ]
    )
    input_row = _create_input(session_factory, seed, payload)
    _, facts = _facts(session_factory, seed, report_id, input_row)
    baselines = {item["key"]: item for item in facts["baselines"]}
    assert baselines["old"]["comparable"] is False
    assert baselines["old"]["reason_code"] == "prompt_set_version_changed"
    rows = [r for r in facts["chapter4"]["baseline_metrics"] if r["baseline_key"] == "old"]
    assert rows
    assert all(r["delta_mention_pp"] is None for r in rows)
    assert all(r["mention_rate"] is not None for r in rows)


def test_answer_join_deduplicates_multi_work_matches(
    session_factory, facts_seed
):
    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    with session_factory() as db:
        run_id = seed["current_run_ids"][0]
        observation_id = db.execute(
            select(Observation.id)
            .where(
                Observation.run_id == run_id,
                Observation.platform_code == "qwen",
            )
        ).scalar_one()
        work_ids = []
        for index in range(2):
            work = TrackedWork(
                project_id=seed["project_id"],
                title=f"投放稿{index}",
                source_url=f"https://example.com/w{index}",
                normalized_url=f"https://example.com/w{index}",
                url_match_version=1,
                url_match_hash=f"w{index}".ljust(64, "0"),
                normalized_domain="example.com",
                source_type="news_media",
                link_status="normal",
                published_at=WEEK_START + timedelta(hours=index + 1),
            )
            db.add(work)
            db.flush()
            work_ids.append(work.id)
            db.add(
                WorkCitationEvent(
                    project_id=seed["project_id"],
                    work_id=work.id,
                    observation_id=observation_id,
                    run_id=run_id,
                    prompt_id=seed["prompt_id"],
                    platform_code="qwen",
                    business_at=WEEK_START + timedelta(days=1, hours=2),
                    stat_date=WEEK_START.date() + timedelta(days=1),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )
        db.commit()
    payload = _payload(legacy_promoted_work_ids=work_ids)
    input_row = _create_input(session_factory, seed, payload)
    _, facts = _facts(session_factory, seed, report_id, input_row)
    cross = facts["chapter4"]["cross_stats"]
    assert cross["denominator"] == 4
    assert cross["matched_top3"] + cross["matched_not_top3"] == 1
    assert (
        cross["matched_top3"]
        + cross["matched_not_top3"]
        + cross["unmatched_top3"]
        + cross["unmatched_not_top3"]
        == cross["denominator"]
    )
    assert cross["matched_top3"] + cross["unmatched_top3"] == cross["top3_numerator"]


def test_partial_projection_recomputes_on_shared_scope(
    session_factory, facts_seed, monkeypatch
):
    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    payload = _payload()
    input_row = _create_input(session_factory, seed, payload)

    from app.geo_monitoring.reports import weekly_operations_facts as facts_mod
    from app.geo_monitoring.services.work_citation_projection_read import (
        ResolvedCitationQueryScope,
    )

    calculated_end = UTC_START + timedelta(days=2)
    monkeypatch.setattr(facts_mod, "_projection_read_enabled", lambda: True)
    monkeypatch.setattr(
        facts_mod,
        "resolve_citation_query_scope",
        lambda *args, **kwargs: ResolvedCitationQueryScope(
            requested_start=UTC_START,
            requested_end=UTC_END,
            calculated_start=UTC_START,
            calculated_end=calculated_end,
            status="partial",
            reason="projection_range_incomplete",
            calculated_through=calculated_end,
        ),
    )
    _, facts = _facts(session_factory, seed, report_id, input_row)
    cross = facts["chapter4"]["cross_stats"]
    assert cross["projection_status"] == "partial"
    assert cross["coverage"] == "partial"
    # 仅覆盖第一场（2 个平台）回答，独立分母为 2，不使用完整 4 条
    assert cross["denominator"] == 2
    assert cross["top3_numerator"] + (
        cross["denominator"] - cross["top3_numerator"]
    ) == cross["denominator"]
    assert cross["calculated_through"]


def test_campaign_counts_by_week_with_as_of_revisions(
    session_factory, facts_seed
):
    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    previous_start = UTC_START - timedelta(days=7)
    previous_end = UTC_START
    # 上一周的两次修订：冻结时只能使用最新修订
    _create_input(
        session_factory,
        seed,
        _payload(
            publications=[{
                "entry_key": "old-pub",
                "channel_code": "wechat",
                "platform_post_id": "old",
                "title": "旧发布",
                "published_at": (previous_start + timedelta(days=1)).isoformat(),
                "status": "published",
                "campaign_keys": ["summer"],
                "evidence_ref": "e-old",
            }],
            campaigns=[{
                "campaign_key": "summer",
                "name": "夏日专项",
                "start_at": previous_start.isoformat(),
                "end_at": UTC_END.isoformat(),
            }],
        ),
        key="prev-v1",
        period_start=previous_start,
        period_end=previous_end,
    )
    _create_input(
        session_factory,
        seed,
        _payload(
            publications=[
                {
                    "entry_key": "old-pub",
                    "channel_code": "wechat",
                    "platform_post_id": "old",
                    "title": "旧发布",
                    "published_at": (previous_start + timedelta(days=1)).isoformat(),
                    "status": "published",
                    "campaign_keys": ["summer"],
                    "evidence_ref": "e-old",
                },
                {
                    "entry_key": "old-pub-2",
                    "channel_code": "weibo",
                    "platform_post_id": "old-2",
                    "title": "旧发布二",
                    "published_at": (previous_start + timedelta(days=2)).isoformat(),
                    "status": "published",
                    "campaign_keys": ["summer"],
                    "evidence_ref": "e-old-2",
                },
            ],
            campaigns=[{
                "campaign_key": "summer",
                "name": "夏日专项",
                "start_at": previous_start.isoformat(),
                "end_at": UTC_END.isoformat(),
            }],
        ),
        key="prev-v2",
        base_revision=1,
        period_start=previous_start,
        period_end=previous_end,
    )
    payload = _payload(
        publication_coverage="complete",
        publications=[{
            "entry_key": "cur-pub",
            "channel_code": "douyin",
            "platform_post_id": "cur",
            "title": "本周发布",
            "published_at": (UTC_START + timedelta(days=1)).isoformat(),
            "status": "published",
            "campaign_keys": ["summer"],
            "evidence_ref": "e-cur",
        }],
        campaigns=[{
            "campaign_key": "summer",
            "name": "夏日专项",
            "start_at": previous_start.isoformat(),
            "end_at": UTC_END.isoformat(),
        }],
    )
    input_row = _create_input(session_factory, seed, payload)
    _, facts = _facts(session_factory, seed, report_id, input_row)
    campaigns = facts["chapter4"]["publications"]["campaign_distribution"]
    summer = next(item for item in campaigns if item["campaign_key"] == "summer")
    assert summer["count"] == 1  # 本周只按本周发布记录计入
    assert summer["cross_week_count"] == 3  # 1 本周 + 上期最新修订 2
    assert summer["range_complete"] is True

    # 缺相交周材料时显示范围不完整，不把缺失当零
    input_row_v2 = _create_input(
        session_factory, seed,
        _payload(
            publications=[{
                "entry_key": "cur-pub",
                "channel_code": "douyin",
                "platform_post_id": "cur",
                "title": "本周发布",
                "published_at": (UTC_START + timedelta(days=1)).isoformat(),
                "status": "published",
                "campaign_keys": ["summer"],
                "evidence_ref": "e-cur",
            }],
            campaigns=[{
                "campaign_key": "summer",
                "name": "夏日专项",
                "start_at": (UTC_START - timedelta(days=30)).isoformat(),
                "end_at": UTC_END.isoformat(),
            }],
        ),
        key="cur-v2",
        base_revision=1,
    )
    _, facts2 = _facts(session_factory, seed, report_id, input_row_v2)
    summer2 = next(
        item
        for item in facts2["chapter4"]["publications"]["campaign_distribution"]
        if item["campaign_key"] == "summer"
    )
    assert summer2["range_complete"] is False
    assert summer2["cross_week_count"] is None


def test_fixed_run_never_falls_back(session_factory, facts_seed):
    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    # 直接构造带非法固定 Run 的输入行：冻结必须保留显式 Run 并标记不可用，
    # 不能降级成选择最近 Run。
    with session_factory() as db:
        bad_run = MonitorRun(
            run_no="bad-baseline-run",
            project_id=seed["project_id"],
            prompt_set_id=seed["prompt_set_id"],
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=WEEK_START - timedelta(days=2),
            fact_schema_version=1,
            fact_integrity_status="failed",
        )
        db.add(bad_run)
        db.commit()
        bad_run_id = bad_run.id
    from app.geo_monitoring.weekly_report_input_models import WeeklyReportInput
    from app.geo_monitoring.reports.report_source_optimization import canonical_json_hash

    payload = _payload(baseline_refs=[{
        "key": "bad",
        "label": "坏基准",
        "kind": "milestone",
        "selector": "fixed_runs",
        "start_at": (UTC_START - timedelta(days=7)).isoformat(),
        "end_at": UTC_START.isoformat(),
        "run_ids": [bad_run_id],
    }])
    with session_factory() as db:
        row = WeeklyReportInput(
            project_id=seed["project_id"],
            period_start=UTC_START,
            period_end=UTC_END,
            revision_no=1,
            base_revision=0,
            submission_key="bypass",
            payload_hash=canonical_json_hash({"schema_version": 1, "payload": payload}),
            schema_version=1,
            payload=payload,
            confirmed_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        input_row = row
    scope, facts = _facts(session_factory, seed, report_id, input_row)
    baseline = next(item for item in facts["baselines"] if item["key"] == "bad")
    assert baseline["run_ids"] == [bad_run_id]
    assert baseline["comparable"] is False
    assert baseline["reason_code"] == "baseline_unavailable"


def test_project_isolation_for_input_revision(session_factory, facts_seed):
    seed = facts_seed
    other = seed_competitive_periodic_project(session_factory, report_type="weekly")
    other_input = _create_input(session_factory, other, _payload())
    report_id = _create_report(session_factory, seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        with pytest.raises(BusinessException):
            freeze_weekly_operations_scope(db, report, other_input)


def test_missing_baseline_denominator_is_null_not_zero(
    session_factory, facts_seed
):
    from tests.geo_monitoring.reports._competitive_periodic_seeds import (
        append_competitive_periodic_run,
    )

    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    qwen_only = append_competitive_periodic_run(
        session_factory,
        seed,
        period="previous",
        completed_at=WEEK_START - timedelta(days=2),
        platform_codes=("qwen",),
    )
    payload = _payload(
        baseline_refs=[{
            "key": "qwen-only",
            "label": "单端点基准",
            "kind": "milestone",
            "selector": "fixed_runs",
            "start_at": (UTC_START - timedelta(days=14)).isoformat(),
            "end_at": UTC_START.isoformat(),
            "run_ids": [qwen_only],
        }]
    )
    input_row = _create_input(session_factory, seed, payload)
    _, facts = _facts(session_factory, seed, report_id, input_row)
    rows = [
        row
        for row in facts["chapter4"]["baseline_metrics"]
        if row["baseline_key"] == "qwen-only"
    ]
    qwen = next(row for row in rows if row["platform_code"] == "qwen")
    deepseek = next(row for row in rows if row["platform_code"] == "deepseek")
    assert qwen["denominator"] == 1
    assert qwen["mention_rate"] is not None
    assert deepseek["denominator"] is None
    assert deepseek["mention_rate"] is None
    assert deepseek["delta_mention_pp"] is None


def test_publication_coverage_headlines_differ(session_factory, facts_seed):
    seed = facts_seed
    report_id = _create_report(session_factory, seed)
    complete = _create_input(
        session_factory, seed,
        _payload(publication_coverage="complete", publications=[]),
        key="c1",
    )
    _, facts_complete = _facts(session_factory, seed, report_id, complete)
    assert facts_complete["chapter4"]["publications"]["headline"] == "本周发布 0 篇"

    partial = _create_input(
        session_factory, seed,
        _payload(publication_coverage="partial", publications=[]),
        key="c2", base_revision=1,
    )
    _, facts_partial = _facts(session_factory, seed, report_id, partial)
    assert facts_partial["chapter4"]["publications"]["headline"] == "已登记 0 篇"

    unknown = _create_input(
        session_factory, seed,
        _payload(publication_coverage="unknown", publications=[]),
        key="c3", base_revision=2,
    )
    _, facts_unknown = _facts(session_factory, seed, report_id, unknown)
    assert facts_unknown["chapter4"]["publications"]["headline"] == "投放量待核实"


def test_sample_cap_keeps_representative_buckets():
    from app.geo_monitoring.reports.weekly_operations_facts import _cap_samples

    samples = []
    for index in range(20):
        mentioned = index < 10
        top3 = index < 5
        samples.append(
            {
                "evidence_key": f"observation:{index + 1}",
                "mentioned": mentioned,
                "top3": top3,
            }
        )
    capped = _cap_samples(samples)
    assert len(capped) == 12
    assert any(s["mentioned"] and s["top3"] for s in capped)
    assert any(s["mentioned"] and not s["top3"] for s in capped)
    assert any(not s["mentioned"] for s in capped)


def test_weekly_facts_v3_expose_published_matching_policy(
    session_factory, extended_facts_seed
):
    report_id = _create_report(session_factory, extended_facts_seed)
    _scope, facts = _facts(session_factory, extended_facts_seed, report_id, None)

    assert facts["schema_version"] == 3
    assert facts["matching_policy"] == {"code": "url_v1", "generation": 0}

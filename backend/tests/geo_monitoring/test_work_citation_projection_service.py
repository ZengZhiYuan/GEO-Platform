"""作品引用投影服务：事件匹配、Run 替换、日桶确定性重建、作品行锁原子交换。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, event, func, select, update

from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
    ProjectionBuildError,
    purge_work_projection,
    replace_run_projection,
    replace_run_projection_claim,
    replace_work_projection,
    replace_work_projection_claim,
)
from app.geo_monitoring.services.work_citation_projection_state import (
    WorkProjectionClaim,
)
from app.geo_monitoring.services.work_citation_matching import (
    WorkCitationMatchPolicy,
    build_work_citation_matches,
)


def _xhs_policy(
    project_id: int,
    code: str = "xhs_title_v1",
    *,
    expected_code: str | None = None,
    generation: int = 0,
    published_generation: int = 0,
) -> WorkCitationMatchPolicy:
    return WorkCitationMatchPolicy(
        project_id=project_id,
        code=code,  # type: ignore[arg-type]
        expected_code=(expected_code or code),  # type: ignore[arg-type]
        generation=generation,
        published_generation=published_generation,
    )


def _add_title_work(
    db,
    *,
    project_id: int,
    title_value: str | None,
    tenant_id: int | None = None,
    domain: str = "www.xiaohongshu.com",
    is_deleted: bool = False,
    suffix: str,
) -> TrackedWork:
    key = build_citation_url_match_key(
        f"https://{domain}/explore/{suffix}"
    )
    assert key is not None
    work = TrackedWork(
        project_id=project_id,
        tenant_id=tenant_id,
        title=title_value or "空标题",
        title_match_value=title_value,
        source_url=key.normalized_url,
        normalized_url=key.normalized_url,
        url_match_version=key.version,
        url_match_hash=key.sha256,
        normalized_domain=domain,
        is_deleted=is_deleted,
    )
    db.add(work)
    db.flush()
    return work


def _match_rows(db, seeded: dict, policy: WorkCitationMatchPolicy, **kwargs):
    return db.execute(
        build_work_citation_matches(
            seeded["project_id"], policy=policy, **kwargs
        )
    ).all()


def _seed_scenario(
    db,
    *,
    integrity: str = "passed",
    completed_at: datetime | None = datetime(2026, 8, 10, 18, 30, 0),
    fact_schema_version: int = CURRENT_FACT_SCHEMA_VERSION,
    with_match_hash: bool = True,
    xhs: bool = False,
    citation_urls_differ: bool = False,
) -> dict:
    project = MonitorProject(
        project_name="投影测试",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="问题集",
        version_no="v1",
        status="active",
        prompt_count=2,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="哪个作品更好？",
        enabled=True,
    )
    prompt2 = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p2",
        prompt_text="作品讲了什么？",
        enabled=True,
    )
    db.add_all([prompt, prompt2])
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问网页",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-PROJECTION",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=fact_schema_version,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status=integrity,
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()

    work_url = (
        "https://www.xiaohongshu.com/explore/a"
        if xhs
        else "https://example.com/articles/a"
    )
    alias_url = "https://xhslink.com/b" if xhs else "https://example.com/articles/b"
    citation_primary_url = (
        "https://www.xiaohongshu.com/explore/c"
        if xhs and citation_urls_differ
        else work_url
    )
    citation_secondary_url = (
        "https://www.xiaohongshu.com/explore/d"
        if xhs and citation_urls_differ
        else alias_url
    )
    key_a = build_citation_url_match_key(work_url)
    key_b = build_citation_url_match_key(alias_url)
    citation_key_a = build_citation_url_match_key(citation_primary_url)
    citation_key_b = build_citation_url_match_key(citation_secondary_url)
    assert (
        key_a is not None
        and key_b is not None
        and citation_key_a is not None
        and citation_key_b is not None
    )
    work = TrackedWork(
        project_id=project.id,
        title="测试文章",
        title_match_value="测试文章" if xhs else None,
        source_url=key_a.normalized_url,
        normalized_url=key_a.normalized_url,
        url_match_version=key_a.version,
        url_match_hash=key_a.sha256,
        normalized_domain="www.xiaohongshu.com" if xhs else "example.com",
    )
    db.add(work)
    db.flush()
    db.add_all(
        [
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="submitted",
                url=key_a.normalized_url,
                normalized_url=key_a.normalized_url,
                url_match_version=key_a.version,
                url_match_hash=key_a.sha256,
                discovered_at=datetime(2026, 8, 1),
            ),
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="canonical",
                url=key_b.normalized_url,
                normalized_url=key_b.normalized_url,
                url_match_version=key_b.version,
                url_match_hash=key_b.sha256,
                discovered_at=datetime(2026, 8, 1),
            ),
        ]
    )
    db.flush()

    obs1 = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen_web",
        status="success",
        is_valid=True,
        contains_brand=True,
        collected_at=datetime(2026, 8, 10, 10, 0, 0),
    )
    obs2 = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt2.id,
        platform_code="qwen_web",
        status="success",
        is_valid=True,
        contains_brand=True,
        collected_at=datetime(2026, 8, 10, 11, 0, 0),
    )
    db.add_all([obs1, obs2])
    db.flush()

    version_a = citation_key_a.version if with_match_hash else None
    hash_a = citation_key_a.sha256 if with_match_hash else None
    citation_domain = "www.xiaohongshu.com" if xhs else None
    citation_title = "测试文章" if xhs else None
    citation_title_value = "测试文章" if xhs else None
    db.add_all(
        [
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs1.id,
                citation_no=1,
                title=citation_title,
                title_match_value=citation_title_value,
                url=citation_key_a.normalized_url,
                normalized_url=citation_key_a.normalized_url,
                normalized_domain=citation_domain,
                url_match_version=version_a,
                url_match_hash=hash_a,
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs1.id,
                citation_no=2,
                title=citation_title,
                title_match_value=citation_title_value,
                url=citation_key_b.normalized_url,
                normalized_url=citation_key_b.normalized_url,
                normalized_domain=citation_domain,
                url_match_version=(
                    citation_key_b.version if with_match_hash else None
                ),
                url_match_hash=(
                    citation_key_b.sha256 if with_match_hash else None
                ),
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs2.id,
                citation_no=1,
                title=citation_title,
                title_match_value=citation_title_value,
                url=citation_key_a.normalized_url,
                normalized_url=citation_key_a.normalized_url,
                normalized_domain=citation_domain,
                url_match_version=version_a,
                url_match_hash=hash_a,
                is_citation=True,
            ),
        ]
    )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "work_id": work.id,
        "observation_ids": [obs1.id, obs2.id],
    }


def _event_count(db, run_id: int) -> int:
    return int(
        db.scalar(
            select(func.count()).select_from(WorkCitationEvent).where(
                WorkCitationEvent.run_id == run_id
            )
        )
        or 0
    )


def test_replace_run_projection_builds_events_and_daily(db) -> None:
    seeded = _seed_scenario(db)

    built = replace_run_projection(db, seeded["run_id"])

    assert built == 2
    events = list(
        db.execute(
            select(WorkCitationEvent)
            .where(WorkCitationEvent.run_id == seeded["run_id"])
            .order_by(WorkCitationEvent.observation_id)
        ).scalars()
    )
    assert [event.matched_citation_count for event in events] == [2, 1]
    # SQLite 落库读回不保留 tzinfo；断言 business_at 为 store_to_utc 换算后的
    # UTC 墙钟值（seed completed_at 为 UTC 18:30），验证写入前已完成 aware UTC 转换。
    assert [event.business_at for event in events] == [
        datetime(2026, 8, 10, 18, 30, 0),
        datetime(2026, 8, 10, 18, 30, 0),
    ]
    # business_at 18:30 UTC 按项目时区 Asia/Shanghai 折算为次日 02:30 → stat_date 8-11
    assert all(
        event.stat_date == datetime(2026, 8, 11).date() for event in events
    )
    assert all(
        event.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
        for event in events
    )

    daily = db.execute(
        select(WorkCitationDaily).where(
            WorkCitationDaily.work_id == seeded["work_id"]
        )
    ).scalars().all()
    assert len(daily) == 1
    bucket = daily[0]
    assert bucket.citation_count == 2
    assert bucket.matched_citation_count == 3
    assert bucket.daily_citing_prompt_count == 2
    assert bucket.stat_date == datetime(2026, 8, 11).date()


def test_replace_run_projection_missing_completed_at_raises(db) -> None:
    seeded = _seed_scenario(db, completed_at=None)

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_run_projection(db, seeded["run_id"])

    assert exc_info.value.code == "missing_run_completed_at"


def test_replace_run_projection_skips_when_integrity_not_passed(db) -> None:
    seeded = _seed_scenario(db, integrity="failed")

    assert replace_run_projection(db, seeded["run_id"]) == 0
    assert _event_count(db, seeded["run_id"]) == 0


def test_replace_run_projection_skips_non_current_fact_schema(db) -> None:
    seeded = _seed_scenario(db, fact_schema_version=99)

    assert replace_run_projection(db, seeded["run_id"]) == 0
    assert _event_count(db, seeded["run_id"]) == 0


def test_replace_run_projection_is_idempotent(db) -> None:
    seeded = _seed_scenario(db)

    first = replace_run_projection(db, seeded["run_id"])
    db.commit()
    second = replace_run_projection(db, seeded["run_id"])
    db.commit()

    assert first == second == 2
    assert _event_count(db, seeded["run_id"]) == 2
    daily = db.execute(
        select(WorkCitationDaily).where(
            WorkCitationDaily.work_id == seeded["work_id"]
        )
    ).scalars().all()
    assert len(daily) == 1
    assert daily[0].citation_count == 2


def test_legacy_hashless_citations_match_via_exact_normalized_url(db) -> None:
    seeded = _seed_scenario(db, with_match_hash=False)

    assert replace_run_projection(db, seeded["run_id"]) == 2
    assert _event_count(db, seeded["run_id"]) == 2


def test_xhs_title_matching_matches_same_title_across_different_urls(db) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)

    rows = _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    )

    assert len(rows) == 3
    assert {row.matched_alias_type for row in rows} == {"title"}
    assert {row.work_id for row in rows} == {seeded["work_id"]}

    # 相同数据在 url_v1 下仍按旧 URL 规则：没有 URL 相等，因此无命中。
    assert _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"], code="url_v1")
    ) == []


def test_xhs_same_url_with_empty_or_different_title_does_not_fallback(db) -> None:
    seeded = _seed_scenario(db, xhs=True)
    db.execute(
        update(ObservationCitation).values(
            title_match_value=None, title="不同标题"
        )
    )
    db.commit()

    assert _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    ) == []

    # 作品侧派生标题为空同样不命中，即使 URL 相等。
    db.execute(
        update(ObservationCitation).values(
            title_match_value="测试文章", title="测试文章"
        )
    )
    db.execute(update(TrackedWork).values(title_match_value=None))
    db.commit()
    assert _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    ) == []


def test_xhs_duplicate_title_ignores_work_id_filter(db) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    duplicate = _add_title_work(
        db,
        project_id=seeded["project_id"],
        title_value="测试文章",
        suffix="duplicate-b",
    )
    db.commit()
    policy = _xhs_policy(seeded["project_id"])

    assert _match_rows(db, seeded, policy, work_ids=[seeded["work_id"]]) == []
    assert _match_rows(db, seeded, policy, work_ids=[duplicate.id]) == []
    assert _match_rows(db, seeded, policy) == []


def test_xhs_equally_titled_work_in_other_tenant_or_soft_deleted_is_not_ambiguous(
    db,
) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    _add_title_work(
        db,
        project_id=seeded["project_id"],
        title_value="测试文章",
        tenant_id=200,
        suffix="other-tenant",
    )
    _add_title_work(
        db,
        project_id=seeded["project_id"],
        title_value="测试文章",
        is_deleted=True,
        suffix="deleted",
    )
    db.commit()

    rows = _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    )
    assert len(rows) == 3


def test_xhs_non_xhs_same_title_does_not_create_ambiguity(db) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    _add_title_work(
        db,
        project_id=seeded["project_id"],
        title_value="测试文章",
        domain="example.com",
        suffix="non-xhs",
    )
    db.commit()

    rows = _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    )
    assert len(rows) == 3


def test_xhs_long_common_prefix_still_requires_full_title_equal(db) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    prefix = "长" * 200
    db.execute(
        update(TrackedWork).values(title_match_value=prefix + "甲")
    )
    db.execute(
        update(ObservationCitation).values(title_match_value=prefix + "乙")
    )
    db.commit()

    assert _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    ) == []


def test_xhs_quoted_text_does_not_affect_matching(db) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    baseline = _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    )
    db.execute(
        update(ObservationCitation).values(quoted_text="完全不同的引文")
    )
    db.commit()
    changed = _match_rows(
        db, seeded, _xhs_policy(seeded["project_id"]), work_ids=[seeded["work_id"]]
    )

    assert len(baseline) == len(changed) == 3
    assert {(row.work_id, row.citation_id) for row in baseline} == {
        (row.work_id, row.citation_id) for row in changed
    }


def _enable_xhs_matching_state(db, project_id: int) -> None:
    from app.geo_monitoring.models import WorkCitationProjectProjectionState

    db.add(
        WorkCitationProjectProjectionState(
            project_id=project_id,
            matching_policy_code="xhs_title_v1",
            matching_generation=1,
            matching_published_generation=1,
        )
    )
    db.commit()


def test_xhs_title_matching_builds_projection_events_and_daily(db) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    _enable_xhs_matching_state(db, seeded["project_id"])

    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()

    events = list(
        db.execute(
            select(WorkCitationEvent)
            .where(WorkCitationEvent.run_id == seeded["run_id"])
            .order_by(WorkCitationEvent.observation_id)
        ).scalars()
    )
    assert [event.matched_citation_count for event in events] == [2, 1]
    assert all(
        event.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
        for event in events
    )
    daily = db.execute(
        select(WorkCitationDaily).where(
            WorkCitationDaily.work_id == seeded["work_id"]
        )
    ).scalars().all()
    assert len(daily) == 1
    assert daily[0].citation_count == 2


def test_xhs_work_claim_uses_frozen_matching_policy(db, session_factory) -> None:
    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    _enable_xhs_matching_state(db, seeded["project_id"])
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-xhs",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    assert claim.matching_policy_code == "xhs_title_v1"
    assert claim.matching_generation == 1

    built = replace_work_projection_claim(session_factory, claim)

    assert built == 2
    with session_factory() as s:
        events = s.execute(
            select(WorkCitationEvent).where(
                WorkCitationEvent.work_id == seeded["work_id"]
            )
        ).scalars().all()
    assert len(events) == 2


def test_xhs_matching_generation_changed_after_freeze_rejects_swap(
    db, session_factory
) -> None:
    from app.geo_monitoring.services.work_citation_projection_state import (
        begin_work_citation_matching_change,
    )

    seeded = _seed_scenario(db, xhs=True, citation_urls_differ=True)
    _enable_xhs_matching_state(db, seeded["project_id"])
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-xhs-g",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    begin_work_citation_matching_change(
        db,
        seeded["project_id"],
        policy_code="xhs_title_v1",
        expected_generation=1,
        force_new_generation=True,
    )
    db.commit()

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(session_factory, claim)
    assert exc_info.value.code == "projection_generation_superseded"
    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 2


def test_failed_observation_is_excluded(db) -> None:
    seeded = _seed_scenario(db)
    from app.geo_monitoring.observation_models import Observation

    with db.begin_nested():
        failed = db.execute(
            select(Observation).where(
                Observation.id == seeded["observation_ids"][1]
            )
        ).scalar_one()
        failed.status = "failed"
        failed.is_valid = False

    assert replace_run_projection(db, seeded["run_id"]) == 1
    assert _event_count(db, seeded["run_id"]) == 1


def test_non_citation_rows_are_kept_as_reference_only_events(db) -> None:
    """总口径包含 false 来源；实际口径只统计 true，事件仍按作品×回答唯一。"""
    seeded = _seed_scenario(db)
    with db.begin_nested():
        citations = list(
            db.execute(select(ObservationCitation)).scalars()
        )
        for citation in citations[1:]:
            citation.is_citation = False

    assert replace_run_projection(db, seeded["run_id"]) == 2
    events = list(
        db.execute(
            select(WorkCitationEvent)
            .where(WorkCitationEvent.run_id == seeded["run_id"])
            .order_by(WorkCitationEvent.observation_id)
        ).scalars()
    )
    assert [event.matched_citation_count for event in events] == [2, 1]
    assert [event.actual_matched_citation_count for event in events] == [1, 0]


def test_replace_work_projection_builds_historical_events(db) -> None:
    seeded = _seed_scenario(db)

    built = replace_work_projection(
        db,
        seeded["work_id"],
        start_at=datetime(2026, 8, 1, 0, 0, 0),
    )

    assert built == 2
    events = list(
        db.execute(
            select(WorkCitationEvent).where(
                WorkCitationEvent.work_id == seeded["work_id"]
            )
        ).scalars()
    )
    assert len(events) == 2
    daily = db.execute(
        select(WorkCitationDaily).where(
            WorkCitationDaily.work_id == seeded["work_id"]
        )
    ).scalars().all()
    assert len(daily) == 1
    assert daily[0].citation_count == 2


def test_replace_work_projection_respects_start_at_boundary(db) -> None:
    seeded = _seed_scenario(db)

    built = replace_work_projection(
        db,
        seeded["work_id"],
        start_at=datetime(2026, 8, 11, 0, 0, 0),
    )

    assert built == 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == seeded["work_id"])
        )
        or 0
    ) == 0


def test_purge_work_projection_removes_events_and_daily(db) -> None:
    seeded = _seed_scenario(db)
    replace_run_projection(db, seeded["run_id"])
    db.commit()
    assert _event_count(db, seeded["run_id"]) == 2

    purged = purge_work_projection(db, seeded["work_id"])
    db.commit()

    assert purged == 2
    assert (
        db.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == seeded["work_id"])
        )
        or 0
    ) == 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(WorkCitationDaily)
            .where(WorkCitationDaily.work_id == seeded["work_id"])
        )
        or 0
    ) == 0


def test_replace_work_projection_is_idempotent(db) -> None:
    seeded = _seed_scenario(db)

    first = replace_work_projection(
        db, seeded["work_id"], start_at=datetime(2026, 8, 1, 0, 0, 0)
    )
    db.commit()
    second = replace_work_projection(
        db, seeded["work_id"], start_at=datetime(2026, 8, 1, 0, 0, 0)
    )
    db.commit()

    assert first == second == 2
    assert (
        db.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == seeded["work_id"])
        )
        or 0
    ) == 2


def test_purge_work_projection_is_idempotent(db) -> None:
    seeded = _seed_scenario(db)
    replace_run_projection(db, seeded["run_id"])
    db.commit()

    assert purge_work_projection(db, seeded["work_id"]) == 2
    db.commit()
    assert purge_work_projection(db, seeded["work_id"]) == 0
    db.commit()


def test_replace_work_projection_preserves_events_before_start_at(db) -> None:
    """P0-2 回归：回算起点前已存在的事件不得被删除。"""
    seeded = _seed_scenario(db)
    replace_run_projection(db, seeded["run_id"])
    db.commit()
    assert _event_count(db, seeded["run_id"]) == 2

    # 回算起点晚于事件业务时间（20:00 UTC > business_at 18:30 UTC）
    replace_work_projection(
        db,
        seeded["work_id"],
        start_at=datetime(2026, 8, 10, 20, 0, 0),
    )
    db.commit()

    # 范围外旧事件必须保留，且范围外不会被误删
    assert _event_count(db, seeded["run_id"]) == 2


# ---------------------------------------------------------------------------
# Task 3：SQL 时间下推、集合式暂存与作品行锁原子交换（claim 写协议）
# ---------------------------------------------------------------------------


def _seed_works_with_runs(db, *, completed_ats_by_work: dict) -> dict:
    """每件作品一件独立 URL，每个时间点一个 Run（1 obs + 1 citation 命中作品 URL）。"""
    project = MonitorProject(
        project_name="窗口测试",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="问题集",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="哪个作品更好？",
        enabled=True,
    )
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问网页",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    works = {}
    run_index = 0
    for label, completed_ats in completed_ats_by_work.items():
        key = build_citation_url_match_key(f"https://example.com/w/{label}")
        assert key is not None
        work = TrackedWork(
            project_id=project.id,
            title=f"窗口作品 {label}",
            source_url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            normalized_domain="example.com",
        )
        db.add(work)
        db.flush()
        db.add(
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="submitted",
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                discovered_at=datetime(2026, 8, 1),
            )
        )
        runs = []
        for completed_at in completed_ats:
            run = MonitorRun(
                run_no=f"RUN-W{run_index}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_integrity_status="passed",
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(run)
            db.flush()
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen_web",
                status="success",
                is_valid=True,
                contains_brand=True,
                collected_at=completed_at,
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    citation_no=1,
                    url=key.normalized_url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    is_citation=True,
                )
            )
            runs.append({"work_id": work.id, "run_id": run.id, "obs_id": obs.id})
            run_index += 1
        works[label] = runs
    db.commit()
    return {"project_id": project.id, "works": works}


def _seed_multi_work_run(db, *, work_count: int, completed_at: datetime) -> dict:
    """一个 Run 命中多件作品：每个作品独立 URL，各 1 obs + 1 citation 属于同一 Run。"""
    project = MonitorProject(
        project_name="扇形测试",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="问题集",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    # 一件作品一个 Prompt：geo_observation 唯一约束为 (run_id, prompt_id,
    # platform_code)，同一 Run 内多件作品必须用不同 prompt 才可各建观察。
    prompts: list[Prompt] = []
    for index in range(work_count):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index}",
            prompt_text=f"哪个作品更好？{index}",
            enabled=True,
        )
        db.add(prompt)
        db.flush()
        prompts.append(prompt)
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问网页",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-FANOUT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()
    work_ids = []
    for index in range(work_count):
        key = build_citation_url_match_key(f"https://example.com/f/{index}")
        assert key is not None
        work = TrackedWork(
            project_id=project.id,
            title=f"扇形作品 {index}",
            source_url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            normalized_domain="example.com",
        )
        db.add(work)
        db.flush()
        work_ids.append(work.id)
        db.add(
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="submitted",
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                discovered_at=datetime(2026, 8, 1),
            )
        )
        obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompts[index].id,
            platform_code="qwen_web",
            status="success",
            is_valid=True,
            contains_brand=True,
            collected_at=completed_at,
        )
        db.add(obs)
        db.flush()
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=1,
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                is_citation=True,
            )
        )
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "work_ids": work_ids}


def _freeze_run_claim(db, run_id: int, token: str) -> None:
    """构造 running + token + 执行中标记 的 RunState（模拟 Scheduler 预留 + Actor 执行认领）。"""
    from app.geo_monitoring.services.work_citation_projection import (
        claim_run_execution,
        claim_run_projection,
        mark_run_projection_pending,
    )

    db.expire_all()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one()
    mark_run_projection_pending(db, run)
    db.commit()
    assert claim_run_projection(db, run_id, token) is True
    db.commit()
    assert claim_run_execution(db, run_id, token) is True
    db.commit()


def _freeze_work_claim(
    db,
    work_id: int,
    token: str,
    *,
    operation: str = "rebuild",
    window_start_at: datetime,
    requested_at: datetime,
) -> WorkProjectionClaim:
    """建 WorkState 第 1 代并完成执行认领，返回冻结输入（窗口由调用方指定）。"""
    from app.geo_monitoring.services.work_citation_projection_state import (
        claim_work_execution,
        request_work_projection,
    )

    db.expire_all()
    work = db.execute(
        select(TrackedWork).where(TrackedWork.id == work_id)
    ).scalar_one()
    request_work_projection(
        db,
        work,
        reason="alias_changed",
        operation=operation,
        priority=2,
    )
    db.commit()
    db.execute(
        update(WorkCitationWorkProjectionState)
        .where(WorkCitationWorkProjectionState.work_id == work_id)
        .values(
            status="dispatched",
            dispatch_token=token,
            lease_until=now_utc()
            + timedelta(seconds=60),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    claim = claim_work_execution(db, work_id, 1, token)
    db.commit()
    assert claim is not None
    return WorkProjectionClaim(
        work_id=work_id,
        project_id=work.project_id,
        generation=1,
        operation=operation,
        window_start_at=window_start_at,
        requested_at=requested_at,
        projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
        dispatch_token=token,
        source_generation=claim.source_generation,
        matching_policy_code=claim.matching_policy_code,
        matching_generation=claim.matching_generation,
    )


def _work_state(db, work_id: int) -> WorkCitationWorkProjectionState | None:
    return db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work_id
        )
    ).scalar_one_or_none()


def _run_state(db, run_id: int) -> WorkCitationProjectionState | None:
    return db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run_id
        )
    ).scalar_one_or_none()


def _event_snapshot(db, run_id: int) -> list[tuple]:
    rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.observation_id,
            WorkCitationEvent.prompt_id,
            WorkCitationEvent.platform_code,
            WorkCitationEvent.business_at,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.matched_citation_count,
            WorkCitationEvent.source_collected_at,
            WorkCitationEvent.projection_version,
            WorkCitationEvent.source_fact_schema_version,
        )
        .where(WorkCitationEvent.run_id == run_id)
        .order_by(WorkCitationEvent.observation_id)
    ).all()
    return [tuple(row) for row in rows]


def _daily_snapshot(db, work_id: int) -> list[tuple]:
    rows = db.execute(
        select(
            WorkCitationDaily.stat_date,
            WorkCitationDaily.platform_code,
            WorkCitationDaily.citation_count,
            WorkCitationDaily.matched_citation_count,
            WorkCitationDaily.daily_citing_prompt_count,
            WorkCitationDaily.first_cited_at,
            WorkCitationDaily.last_cited_at,
        )
        .where(WorkCitationDaily.work_id == work_id)
        .order_by(WorkCitationDaily.stat_date, WorkCitationDaily.platform_code)
    ).all()
    return [tuple(row) for row in rows]


def _reset_projection_tables(session_factory) -> None:
    with session_factory() as s:
        s.execute(delete(WorkCitationEvent))
        s.execute(delete(WorkCitationDaily))
        s.commit()


# --- Step 1: 半开区间 SQL 边界 -------------------------------------------------


def test_work_claim_half_open_window_boundaries(db, session_factory) -> None:
    """只生成 [window_start_at, requested_at) 内事件：边界前/右边界排除，左/右边界前包含。"""
    before = datetime(2026, 7, 11, 23, 59, 59)  # 左边界前（排除）
    left = datetime(2026, 7, 12, 0, 0, 0)  # 左边界（包含）
    right_minus = datetime(2026, 8, 10, 23, 59, 59)  # 右边界前（包含）
    right = datetime(2026, 8, 11, 0, 0, 0)  # 右边界（排除）
    seeded = _seed_works_with_runs(
        db,
        completed_ats_by_work={
            "a": [before, left, right_minus, right],
        },
    )
    runs = seeded["works"]["a"]
    run_by_at = {runs[0]["run_id"]: before, runs[1]["run_id"]: left, runs[2]["run_id"]: right_minus, runs[3]["run_id"]: right}
    claim = _freeze_work_claim(
        db,
        runs[0]["work_id"],
        token="tok-window",
        window_start_at=datetime(2026, 7, 12, 0, 0, 0),
        requested_at=datetime(2026, 8, 11, 0, 0, 0),
    )
    db.commit()

    built = replace_work_projection_claim(session_factory, claim)

    assert built == 2
    with session_factory() as s:
        event_rows = s.execute(
            select(WorkCitationEvent.run_id, WorkCitationEvent.business_at)
            .where(WorkCitationEvent.work_id == runs[0]["work_id"])
            .order_by(WorkCitationEvent.run_id)
        ).all()
    assert [row[0] for row in event_rows] == [
        runs[1]["run_id"],
        runs[2]["run_id"],
    ]
    # SQLite 落库读回不带 tzinfo；两侧统一为 naive UTC 墙钟值比较
    assert all(
        store_to_utc(run_by_at[row[0]]).replace(tzinfo=None) == row[1]
        for row in event_rows
    )


def test_work_claim_time_bounds_live_in_sql_where(db, session_factory) -> None:
    """completed_at 上下界必须位于数据库 WHERE，不再由 Python 循环过滤。"""
    seeded = _seed_scenario(db)
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-sql",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    db.commit()

    captured: list[str] = []
    engine = session_factory().get_bind()

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        captured.append(str(statement))

    event.listen(engine, "before_cursor_execute", _before)
    try:
        built = replace_work_projection_claim(session_factory, claim)
    finally:
        event.remove(engine, "before_cursor_execute", _before)

    assert built == 2
    run_sqls = [sql for sql in captured if "geo_monitor_run" in sql]
    assert run_sqls, "未捕获到引用 geo_monitor_run 的 SQL"
    joined = "\n".join(run_sqls)
    assert "completed_at >=" in joined
    assert "completed_at <" in joined
    delete_sqls = [sql for sql in captured if "DELETE FROM geo_work_citation_event" in sql]
    assert delete_sqls, "未捕获到事件删除 SQL"
    assert "business_at >=" in delete_sqls[0]
    assert "business_at <" in delete_sqls[0]


# --- Step 2: 锁与回滚 ----------------------------------------------------------


def test_work_claim_different_works_commit_independently(db, session_factory) -> None:
    seeded = _seed_works_with_runs(
        db,
        completed_ats_by_work={
            "a": [datetime(2026, 8, 10, 12, 0, 0)],
            "b": [datetime(2026, 8, 10, 13, 0, 0)],
        },
    )
    work_a = seeded["works"]["a"][0]
    work_b = seeded["works"]["b"][0]
    claim_a = _freeze_work_claim(
        db, work_a["work_id"], token="tok-a",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    claim_b = _freeze_work_claim(
        db, work_b["work_id"], token="tok-b",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    db.commit()

    assert replace_work_projection_claim(session_factory, claim_a) == 1
    assert replace_work_projection_claim(session_factory, claim_b) == 1

    with session_factory() as s:
        count_a = s.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == work_a["work_id"])
        )
        count_b = s.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == work_b["work_id"])
        )
        assert count_a == 1
        assert count_b == 1
        assert _work_state(s, work_a["work_id"]).status == "completed"
        assert _work_state(s, work_b["work_id"]).status == "completed"


def test_work_claim_generation_bumped_after_freeze_leaves_old_events(
    db, session_factory
) -> None:
    """暂存后新一代请求覆盖：旧事件不得被替换，claim 抛 generation_superseded。"""
    from app.geo_monitoring.services.work_citation_projection_state import (
        request_work_projection,
    )

    seeded = _seed_scenario(db)
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-g1",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    # 模拟暂存后事实变化触发的新一代请求
    work = db.execute(
        select(TrackedWork).where(TrackedWork.id == seeded["work_id"])
    ).scalar_one()
    request_work_projection(
        db, work, reason="alias_changed", operation="rebuild", priority=2
    )
    db.commit()

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(session_factory, claim)
    assert exc_info.value.code == "projection_generation_superseded"

    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 2
        state = _work_state(s, seeded["work_id"])
        assert state.requested_generation == 2
        assert state.status == "pending"
        assert state.dispatch_token is None


def test_work_claim_source_generation_changed_after_freeze(db, session_factory) -> None:
    from app.geo_monitoring.services.work_citation_projection_state import (
        bump_project_source_generation,
    )

    seeded = _seed_scenario(db)
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-sg",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    bump_project_source_generation(db, seeded["project_id"])
    db.commit()

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(session_factory, claim)
    assert exc_info.value.code == "projection_source_generation_changed"

    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 2


def test_work_claim_alias_set_changed_after_staging_aborts_swap(
    db, session_factory, monkeypatch
) -> None:
    """暂存后别名集合变化：复核指纹不一致 → 丢弃暂存，旧事件不替换。"""
    from app.geo_monitoring.services import work_citation_projection as svc

    seeded = _seed_scenario(db)
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-alias",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    db.commit()
    real = svc._load_alias_fingerprint
    calls = {"n": 0}

    def _changing(db_, project_id, work_id):
        calls["n"] += 1
        value = real(db_, project_id, work_id)
        return value + "-staged" if calls["n"] == 1 else value

    monkeypatch.setattr(svc, "_load_alias_fingerprint", _changing)

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(session_factory, claim)
    assert exc_info.value.code == "projection_scope_mismatch"

    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 2


def test_work_claim_daily_rebuild_failure_rolls_back_events_daily_and_status(
    db, session_factory, monkeypatch
) -> None:
    """Daily 重建失败：Event、Daily、状态完成标记必须整体回滚。"""
    from sqlalchemy.exc import OperationalError

    from app.geo_monitoring.services import work_citation_projection as svc

    seeded = _seed_scenario(db)
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    daily_before = _daily_snapshot(db, seeded["work_id"])
    assert len(daily_before) == 1
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-rb",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    db.commit()

    def _boom(db_, keys):
        raise OperationalError("stmt", {}, Exception("daily boom"))

    monkeypatch.setattr(svc, "rebuild_daily_buckets", _boom)

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(session_factory, claim)
    assert exc_info.value.code == "projection_database_error"

    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 2
        assert _daily_snapshot(s, seeded["work_id"]) == daily_before
        state = _work_state(s, seeded["work_id"])
        assert state.status == "running"
        assert state.dispatch_token == "tok-rb"
        assert state.error_code is None


def test_work_claim_purge_removes_all_events_and_completes(db, session_factory) -> None:
    seeded = _seed_scenario(db)
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="tok-purge",
        operation="purge",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    db.commit()

    assert replace_work_projection_claim(session_factory, claim) == 0

    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 0
        assert _daily_snapshot(s, seeded["work_id"]) == []
        assert _work_state(s, seeded["work_id"]).status == "completed"


def test_run_claim_token_superseded_after_freeze_leaves_old_events(
    db, session_factory
) -> None:
    seeded = _seed_scenario(db)
    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    _freeze_run_claim(db, seeded["run_id"], "run-tok-1")
    # 模拟 Scheduler 用新 token 重新认领（原 token 已失效）
    with session_factory() as s:
        s.execute(
            update(WorkCitationProjectionState)
            .where(WorkCitationProjectionState.run_id == seeded["run_id"])
            .values(dispatch_token="run-tok-2")
            .execution_options(synchronize_session=False)
        )
        s.commit()

    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_run_projection_claim(
            session_factory, seeded["run_id"], "run-tok-1", 0
        )
    assert exc_info.value.code == "projection_generation_superseded"

    with session_factory() as s:
        assert _event_count(s, seeded["run_id"]) == 2
        assert _run_state(s, seeded["run_id"]).dispatch_token == "run-tok-2"


def test_run_claim_fanout_exceeds_max_works_raises(db, session_factory, monkeypatch) -> None:
    monkeypatch.setenv("WORK_CITATION_RUN_MAX_AFFECTED_WORKS", "3")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        seeded = _seed_multi_work_run(
            db,
            work_count=4,
            completed_at=datetime(2026, 8, 10, 18, 30, 0),
        )
        _freeze_run_claim(db, seeded["run_id"], "run-tok-fanout")

        with pytest.raises(ProjectionBuildError) as exc_info:
            replace_run_projection_claim(
                session_factory, seeded["run_id"], "run-tok-fanout", 0
            )
        assert exc_info.value.code == "projection_run_fanout_exceeded"

        with session_factory() as s:
            assert _run_state(s, seeded["run_id"]).status == "running"
            assert (
                s.scalar(
                    select(func.count()).select_from(WorkCitationEvent).where(
                        WorkCitationEvent.run_id == seeded["run_id"]
                    )
                )
                or 0
            ) == 0
    finally:
        get_settings.cache_clear()


# --- Step 2: 集合式路径与 SQLite 兼容路径结果等价 ---------------------------------


def test_replace_run_projection_claim_builds_events_and_completes_state(
    db, session_factory
) -> None:
    seeded = _seed_scenario(db)
    _freeze_run_claim(db, seeded["run_id"], "run-tok")
    db.commit()

    built = replace_run_projection_claim(
        session_factory, seeded["run_id"], "run-tok", 0
    )

    assert built == 2
    with session_factory() as s:
        events = list(
            s.execute(
                select(WorkCitationEvent)
                .where(WorkCitationEvent.run_id == seeded["run_id"])
                .order_by(WorkCitationEvent.observation_id)
            ).scalars()
        )
        assert [e.matched_citation_count for e in events] == [2, 1]
        assert all(e.business_at == datetime(2026, 8, 10, 18, 30, 0) for e in events)
        state = _run_state(s, seeded["run_id"])
        assert state.status == "completed"
        assert state.projected_event_count == 2
        assert state.lease_until is None


def test_run_claim_matches_legacy_replace_run_projection(db, session_factory) -> None:
    seeded = _seed_scenario(db)

    assert replace_run_projection(db, seeded["run_id"]) == 2
    db.commit()
    legacy_events = _event_snapshot(db, seeded["run_id"])
    legacy_daily = _daily_snapshot(db, seeded["work_id"])
    assert len(legacy_events) == 2

    _reset_projection_tables(session_factory)
    _freeze_run_claim(db, seeded["run_id"], "run-tok-eq")
    db.commit()

    built = replace_run_projection_claim(
        session_factory, seeded["run_id"], "run-tok-eq", 0
    )

    assert built == 2
    with session_factory() as s:
        assert _event_snapshot(s, seeded["run_id"]) == legacy_events
        assert _daily_snapshot(s, seeded["work_id"]) == legacy_daily


def _seed_total_actual_scenario(db) -> dict:
    """设计第 3 节固定样本：A 总 4/实际 2，B 总 1/实际 0，C 无命中。

    A 额外挂一条同 URL、不同匹配版本的别名；o1 使用历史无哈希 citation，
    使同一 citation 通过两条别名连接重复命中，验证按 citation_id 去重。
    """
    project = MonitorProject(
        project_name="总实际投影", status="active", timezone="Asia/Shanghai"
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="问题集",
        version_no="v1",
        status="active",
        prompt_count=3,
    )
    db.add(prompt_set)
    db.flush()
    prompts = [
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index}",
            prompt_text=f"问题 {index}",
            enabled=True,
        )
        for index in (1, 2, 3)
    ]
    db.add_all(prompts)
    db.flush()
    db.add_all(
        [
            AIPlatform(
                platform_code="qwen_web",
                platform_name="通义千问网页",
                adapter_type="openai_compatible",
                enabled=True,
                citation_supported=True,
            ),
            AIPlatform(
                platform_code="doubao_app",
                platform_name="豆包手机",
                adapter_type="openai_compatible",
                enabled=True,
                citation_supported=True,
            ),
        ]
    )
    run_specs = [
        ("RUN-D1", datetime(2026, 8, 10, 18, 30, 0)),
        ("RUN-D2", datetime(2026, 8, 11, 18, 30, 0)),
        ("RUN-D3", datetime(2026, 8, 12, 18, 30, 0)),
    ]
    runs = []
    for run_no, completed_at in run_specs:
        run = MonitorRun(
            run_no=run_no,
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web", "doubao_app"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
            completed_at=completed_at,
            finished_at=completed_at,
        )
        db.add(run)
        db.flush()
        runs.append(run)

    def _work(title: str, url: str) -> tuple[TrackedWork, object]:
        key = build_citation_url_match_key(url)
        assert key is not None
        work = TrackedWork(
            project_id=project.id,
            title=title,
            source_url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            normalized_domain="example.com",
        )
        db.add(work)
        db.flush()
        db.add(
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="submitted",
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                discovered_at=datetime(2026, 8, 1),
            )
        )
        return work, key

    work_a, key_a1 = _work("作品 A", "https://example.com/articles/a")
    key_a2 = build_citation_url_match_key("https://example.com/articles/a-canonical")
    assert key_a2 is not None
    db.add(
        TrackedWorkUrlAlias(
            project_id=project.id,
            work_id=work_a.id,
            alias_type="canonical",
            url=key_a2.normalized_url,
            normalized_url=key_a2.normalized_url,
            url_match_version=key_a2.version,
            url_match_hash=key_a2.sha256,
            discovered_at=datetime(2026, 8, 1),
        )
    )
    # 同 URL、不同匹配版本的重复别名：历史无哈希 citation 会同时连接两条别名
    db.add(
        TrackedWorkUrlAlias(
            project_id=project.id,
            work_id=work_a.id,
            alias_type="redirect",
            url=key_a1.normalized_url,
            normalized_url=key_a1.normalized_url,
            url_match_version=key_a1.version + 1,
            url_match_hash=key_a1.sha256,
            discovered_at=datetime(2026, 8, 1),
        )
    )
    work_b, key_b1 = _work("作品 B", "https://example.com/articles/b")
    _work("作品 C", "https://example.com/articles/c")
    db.flush()

    observations: dict[str, Observation] = {}
    for name, run, prompt, platform, collected_at in (
        ("o1", runs[0], prompts[0], "qwen_web", datetime(2026, 8, 10, 10, 0, 0)),
        ("o2", runs[0], prompts[1], "doubao_app", datetime(2026, 8, 10, 11, 0, 0)),
        ("o3", runs[1], prompts[0], "qwen_web", datetime(2026, 8, 11, 10, 0, 0)),
        ("o4", runs[2], prompts[2], "doubao_app", datetime(2026, 8, 12, 10, 0, 0)),
    ):
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform,
            status="success",
            is_valid=True,
            contains_brand=True,
            collected_at=collected_at,
        )
        db.add(observation)
        db.flush()
        observations[name] = observation

    def _citation(
        observation: Observation,
        key,
        *,
        is_citation: bool,
        citation_no: int,
        legacy: bool = False,
    ) -> None:
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=citation_no,
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=None if legacy else key.version,
                url_match_hash=None if legacy else key.sha256,
                is_citation=is_citation,
            )
        )

    _citation(observations["o1"], key_a1, is_citation=True, citation_no=1, legacy=True)
    _citation(observations["o2"], key_a1, is_citation=False, citation_no=1)
    _citation(observations["o2"], key_b1, is_citation=False, citation_no=2)
    _citation(observations["o3"], key_a1, is_citation=True, citation_no=1)
    _citation(observations["o3"], key_a2, is_citation=False, citation_no=2)
    _citation(observations["o4"], key_a1, is_citation=False, citation_no=1)
    _citation(observations["o4"], key_a1, is_citation=False, citation_no=2)
    db.commit()
    return {
        "project_id": project.id,
        "run_ids": [run.id for run in runs],
        "work_a": work_a.id,
        "work_b": work_b.id,
        "observations": {name: obs.id for name, obs in observations.items()},
    }


def test_projection_includes_reference_only_and_preserves_actual_counts(
    db, session_factory
) -> None:
    seeded = _seed_total_actual_scenario(db)

    for run_id in seeded["run_ids"]:
        replace_run_projection(db, run_id)
    db.commit()

    events = list(
        db.execute(
            select(WorkCitationEvent).order_by(
                WorkCitationEvent.work_id, WorkCitationEvent.business_at
            )
        ).scalars()
    )
    by_work: dict[int, list[WorkCitationEvent]] = {}
    for event in events:
        by_work.setdefault(event.work_id, []).append(event)

    assert len(events) == 5
    assert len(by_work[seeded["work_a"]]) == 4
    assert len(by_work[seeded["work_b"]]) == 1
    assert sum(event.matched_citation_count for event in events) == 7
    assert sum(event.actual_matched_citation_count for event in events) == 2
    assert sum(1 for event in events if event.actual_matched_citation_count > 0) == 2
    assert all(
        event.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
        for event in events
    )

    daily = {
        (row.work_id, row.stat_date, row.platform_code): row
        for row in db.execute(select(WorkCitationDaily)).scalars()
    }
    a_buckets = {
        (key[1], key[2]): (
            row.citation_count,
            row.matched_citation_count,
            row.actual_citation_count,
            row.actual_matched_citation_count,
        )
        for key, row in daily.items()
        if key[0] == seeded["work_a"]
    }
    assert len(a_buckets) == 4
    # run 完成时刻 18:30 UTC 在项目时区为次日；不同平台形成独立日桶
    assert {date for date, _platform in a_buckets} == {
        datetime(2026, 8, 11).date(),
        datetime(2026, 8, 12).date(),
        datetime(2026, 8, 13).date(),
    }
    assert a_buckets[(datetime(2026, 8, 11).date(), "qwen_web")] == (1, 1, 1, 1)
    assert a_buckets[(datetime(2026, 8, 11).date(), "doubao_app")] == (1, 1, 0, 0)
    assert a_buckets[(datetime(2026, 8, 12).date(), "qwen_web")] == (1, 2, 1, 1)
    assert a_buckets[(datetime(2026, 8, 13).date(), "doubao_app")] == (1, 2, 0, 0)
    day3 = daily[
        (seeded["work_a"], datetime(2026, 8, 13).date(), "doubao_app")
    ]
    assert day3.actual_first_cited_at is None
    assert day3.actual_last_cited_at is None
    b_key = next(key for key in daily if key[0] == seeded["work_b"])
    b_daily = daily[b_key]
    assert (
        b_daily.citation_count,
        b_daily.matched_citation_count,
        b_daily.actual_citation_count,
        b_daily.actual_matched_citation_count,
    ) == (1, 1, 0, 0)
    assert b_daily.actual_first_cited_at is None
    assert b_daily.actual_last_cited_at is None


def test_projection_mixed_sources_deduplicates_alias_joins(db, session_factory) -> None:
    seeded = _seed_total_actual_scenario(db)

    replace_work_projection(
        db, seeded["work_a"], start_at=datetime(2026, 8, 1, 0, 0, 0)
    )
    db.commit()

    a_events = list(
        db.execute(
            select(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == seeded["work_a"])
            .order_by(WorkCitationEvent.business_at)
        ).scalars()
    )
    assert len(a_events) == 4
    assert [event.matched_citation_count for event in a_events] == [1, 1, 2, 2]
    assert [event.actual_matched_citation_count for event in a_events] == [1, 0, 1, 0]


def test_work_claim_matches_legacy_replace_work_projection(db, session_factory) -> None:
    seeded = _seed_scenario(db)

    assert (
        replace_work_projection(
            db, seeded["work_id"], start_at=datetime(2026, 8, 1, 0, 0, 0)
        )
        == 2
    )
    db.commit()
    legacy_events = _event_snapshot(db, seeded["run_id"])
    legacy_daily = _daily_snapshot(db, seeded["work_id"])

    _reset_projection_tables(session_factory)
    claim = _freeze_work_claim(
        db,
        seeded["work_id"],
        token="work-tok-eq",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )
    db.commit()

    built = replace_work_projection_claim(session_factory, claim)

    assert built == 2
    with session_factory() as s:
        assert _event_snapshot(s, seeded["run_id"]) == legacy_events
        assert _daily_snapshot(s, seeded["work_id"]) == legacy_daily

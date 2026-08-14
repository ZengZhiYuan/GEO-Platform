"""作品引用投影服务：事件匹配、Run 替换、日桶确定性重建。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.core.id_generator_runtime import next_segment_id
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
    replace_work_projection,
)


def _seed_scenario(
    db,
    *,
    integrity: str = "passed",
    completed_at: datetime | None = datetime(2026, 8, 10, 18, 30, 0),
    fact_schema_version: int = CURRENT_FACT_SCHEMA_VERSION,
    with_match_hash: bool = True,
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

    key_a = build_citation_url_match_key("https://example.com/articles/a")
    key_b = build_citation_url_match_key("https://example.com/articles/b")
    assert key_a is not None and key_b is not None
    work = TrackedWork(
        project_id=project.id,
        title="测试文章",
        source_url=key_a.normalized_url,
        normalized_url=key_a.normalized_url,
        url_match_version=key_a.version,
        url_match_hash=key_a.sha256,
        normalized_domain="example.com",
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

    version_a = key_a.version if with_match_hash else None
    hash_a = key_a.sha256 if with_match_hash else None
    db.add_all(
        [
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs1.id,
                citation_no=1,
                url=key_a.normalized_url,
                normalized_url=key_a.normalized_url,
                url_match_version=version_a,
                url_match_hash=hash_a,
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs1.id,
                citation_no=2,
                url=key_b.normalized_url,
                normalized_url=key_b.normalized_url,
                url_match_version=key_b.version if with_match_hash else None,
                url_match_hash=key_b.sha256 if with_match_hash else None,
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs2.id,
                citation_no=1,
                url=key_a.normalized_url,
                normalized_url=key_a.normalized_url,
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


def test_non_citation_rows_are_excluded(db) -> None:
    seeded = _seed_scenario(db)
    with db.begin_nested():
        citations = list(
            db.execute(select(ObservationCitation)).scalars()
        )
        for citation in citations[1:]:
            citation.is_citation = False

    assert replace_run_projection(db, seeded["run_id"]) == 1
    events = list(
        db.execute(
            select(WorkCitationEvent).where(
                WorkCitationEvent.run_id == seeded["run_id"]
            )
        ).scalars()
    )
    assert events[0].matched_citation_count == 1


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

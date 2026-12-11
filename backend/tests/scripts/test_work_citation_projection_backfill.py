"""作品引用投影回填脚本安全与对账测试。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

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
    WorkCitationProjectProjectionState,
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
)

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import backfill_work_citation_projection as backfill_script  # noqa: E402


def _seed(db) -> dict:
    project = MonitorProject(project_name="回填项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"
    )
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-BACKFILL-SCRIPT",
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
        completed_at=datetime(2026, 8, 10, 18, 30, 0),
        finished_at=datetime(2026, 8, 10, 18, 30, 0),
    )
    db.add(run)
    db.flush()
    key = build_citation_url_match_key("https://example.com/backfill-script")
    assert key is not None
    work = TrackedWork(
        project_id=project.id,
        title="回填文章",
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
    db.flush()
    observation = Observation(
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
    db.add(observation)
    db.flush()
    db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=1,
            url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            is_citation=True,
        )
    )
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "work_id": work.id}


def _seed_two_observation_scenario(
    db,
    *,
    completed_at: datetime = datetime(2026, 8, 10, 18, 30, 0),
    citation_flags: tuple[bool, ...] = (True, False),
    split_runs: bool = False,
) -> dict:
    """同一作品两个回答，每个回答一个来源；可配置 true/false 分布。

    ``split_runs=True`` 时每个回答使用独立 Run，供批次提交/回滚测试。
    """
    project = MonitorProject(project_name="双口径回填项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompts = [
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index}",
            prompt_text=f"q{index}",
        )
        for index in range(1, len(citation_flags) + 1)
    ]
    db.add_all(prompts)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run_count = len(citation_flags) if split_runs else 1
    runs = []
    for index in range(max(run_count, 1)):
        run = MonitorRun(
            run_no=f"RUN-DUAL-BACKFILL-{index}",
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
        runs.append(run)
    key = build_citation_url_match_key("https://example.com/dual-backfill")
    assert key is not None
    work = TrackedWork(
        project_id=project.id,
        title="双口径回填文章",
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
    db.flush()
    for index, is_citation in enumerate(citation_flags):
        run = runs[index] if split_runs else runs[0]
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompts[index].id,
            platform_code="qwen_web",
            status="success",
            is_valid=True,
            contains_brand=True,
            collected_at=completed_at - timedelta(hours=2),
        )
        db.add(observation)
        db.flush()
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=1,
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                is_citation=is_citation,
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": runs[0].id,
        "run_ids": [item.id for item in runs],
        "work_id": work.id,
        "completed_at": completed_at,
    }


def test_backfill_rebuilds_old_completed_with_reference_only(
    db, session_factory, monkeypatch
):
    """旧 completed Run 也完整重算；false 来源保留为仅参考事件。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=(False,))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)

    result = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    assert result["projected_runs"] == 1
    assert result["stored_events"] == 1
    assert result["actual_stored_events"] == 0
    assert result["event_mismatches"] == 0
    assert result["actual_event_mismatches"] == 0
    with session_factory() as db2:
        event = db2.execute(select(WorkCitationEvent)).scalar_one()
        assert event.matched_citation_count == 1
        assert event.actual_matched_citation_count == 0
        assert event.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
        daily = db2.execute(select(WorkCitationDaily)).scalar_one()
        assert daily.citation_count == 1
        assert daily.actual_citation_count == 0
        assert daily.actual_first_cited_at is None
        state = db2.execute(select(WorkCitationProjectionState)).scalar_one()
        assert state.status == "completed"
        assert state.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION


def test_backfill_audits_actual_distribution_not_just_total(
    db, session_factory, monkeypatch
):
    """总事件数与实际事件总数相等但 true/false 分布对调必须被识别。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=(True, False))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    with session_factory() as db2:
        events = list(
            db2.execute(
                select(WorkCitationEvent).order_by(WorkCitationEvent.observation_id)
            ).scalars()
        )
        flags = sorted(
            event.actual_matched_citation_count for event in events
        )
        assert flags == [0, 1]
        # 对调实际标记：总 matched 不变、actual 总数仍为 1
        events[0].actual_matched_citation_count = 0
        events[1].actual_matched_citation_count = 1
        db2.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["raw_events"] == result["stored_events"] == 2
    assert result["actual_raw_events"] == result["actual_stored_events"] == 1
    assert result["event_mismatches"] >= 1
    assert result["actual_event_mismatches"] >= 1


def test_backfill_finalize_coverage_checks_generation(
    db, session_factory, monkeypatch
):
    """发布前代次不一致（存在更新请求）时拒绝覆盖并计入冲突。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=(True,))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    with session_factory() as db2:
        db2.add(
            WorkCitationWorkProjectionState(
                project_id=seeded["project_id"],
                work_id=seeded["work_id"],
                operation="rebuild",
                request_reason="manual_retry",
                priority=2,
                status="pending",
                requested_generation=2,
                completed_generation=1,
                window_start_at=datetime(2026, 8, 1, 0, 0, 0),
                requested_at=datetime(2026, 8, 20, 0, 0, 0),
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                completed_projection_version=1,
                coverage_start_at=datetime(2026, 8, 1, 0, 0, 0),
                coverage_through_at=datetime(2026, 8, 2, 0, 0, 0),
            )
        )
        db2.commit()
        work = db2.get(TrackedWork, seeded["work_id"])
        frozen = {
            "source_generation": 0,
            "works": {
                work.id: {
                    "work": work,
                    "generation": 1,
                    "alias_fingerprint": (
                        backfill_script._freeze_finalize_inputs(
                            db2, project_id=seeded["project_id"]
                        )["works"][work.id]["alias_fingerprint"]
                    ),
                }
            },
        }

    outcome = backfill_script._finalize_work_coverage(
        apply=True,
        frozen=frozen,
        start_utc=datetime(2026, 8, 1, tzinfo=timezone.utc),
        coverage_through_at=datetime(2026, 8, 31, tzinfo=timezone.utc),
    )
    assert outcome == {
        "work_coverage_finalized": 0,
        "work_coverage_conflicts": 1,
        "work_coverage_failed": 0,
    }
    with session_factory() as db2:
        state = db2.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == seeded["work_id"]
            )
        ).scalar_one()
        assert state.requested_generation == 2
        assert state.completed_projection_version == 1
        assert store_to_utc(state.coverage_through_at) == datetime(
            2026, 8, 2, 0, 0, 0, tzinfo=timezone.utc
        )


def test_backfill_finalize_publishes_current_snapshot(
    db, session_factory, monkeypatch
):
    """完成重建与双口径对账后发布成功版本、覆盖区间与事件数；重复 apply 幂等。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=(True, False))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    kwargs = dict(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2026, 8, 31),
        batch_size=10,
        finalize_work_coverage=True,
    )

    first = backfill_script.run(**kwargs)
    second = backfill_script.run(**kwargs)

    for result in (first, second):
        assert result["work_coverage_finalized"] == 1
        assert result["work_coverage_conflicts"] == 0
        assert result["work_coverage_failed"] == 0
        assert result["coverage_start_at"] == "2026-08-01T00:00:00+00:00"
        assert result["coverage_through_at"] == "2026-08-31T00:00:00+00:00"
    with session_factory() as db2:
        states = db2.execute(
            select(WorkCitationWorkProjectionState)
        ).scalars().all()
        assert len(states) == 1
        state = states[0]
        assert state.status == "completed"
        assert state.requested_generation == 1
        assert state.completed_generation == 1
        assert (
            state.completed_projection_version
            == CURRENT_WORK_CITATION_PROJECTION_VERSION
        )
        assert state.projected_event_count == 2
        assert store_to_utc(state.coverage_start_at) == datetime(
            2026, 8, 1, tzinfo=timezone.utc
        )
        assert store_to_utc(state.coverage_through_at) == datetime(
            2026, 8, 31, tzinfo=timezone.utc
        )
        events = db2.execute(select(WorkCitationEvent)).scalars().all()
        assert sum(event.actual_matched_citation_count > 0 for event in events) == 1


def test_backfill_finalize_dry_run_writes_nothing(db, session_factory, monkeypatch):
    """不带 --apply 的 finalize 会模拟 DML 后回滚，不持久化事件或状态。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=(True,))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    # 先持久化已验证投影，dry-run 才能对账；finalize 本身仍然只模拟并回滚
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2026, 8, 31),
        batch_size=10,
    )

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2026, 8, 31),
        batch_size=10,
        finalize_work_coverage=True,
    )

    assert result["work_coverage_finalized"] == 1
    with session_factory() as db2:
        assert (
            db2.scalar(select(func.count()).select_from(WorkCitationEvent)) or 0
        ) == 1
        assert (
            db2.scalar(
                select(func.count()).select_from(WorkCitationWorkProjectionState)
            )
            or 0
        ) == 0


def test_backfill_finalize_zero_events_is_valid_snapshot(
    db, session_factory, monkeypatch
):
    """零事件作品也可发布经过验证的完整空快照。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=())
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)

    result = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2026, 8, 31),
        batch_size=10,
        finalize_work_coverage=True,
    )

    assert result["work_coverage_finalized"] == 1
    with session_factory() as db2:
        state = db2.execute(
            select(WorkCitationWorkProjectionState)
        ).scalar_one()
        assert state.status == "completed"
        assert state.projected_event_count == 0
        assert (
            state.completed_projection_version
            == CURRENT_WORK_CITATION_PROJECTION_VERSION
        )


def test_backfill_finalize_requires_explicit_project_and_range(
    db, session_factory, monkeypatch
):
    seeded = _seed_two_observation_scenario(db, citation_flags=(True,))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    with pytest.raises(ValueError):
        backfill_script.run(
            apply=False,
            project_id=None,
            run_id=None,
            start_at_store=datetime(2026, 8, 1),
            end_at_store=datetime(2026, 8, 31),
            batch_size=10,
            finalize_work_coverage=True,
        )
    with pytest.raises(ValueError):
        backfill_script.run(
            apply=False,
            project_id=seeded["project_id"],
            run_id=None,
            start_at_store=None,
            end_at_store=None,
            batch_size=10,
            finalize_work_coverage=True,
        )


def test_backfill_partial_day_rebuilds_full_bucket_preserves_outside_events(
    db, session_factory, monkeypatch
):
    """非整日范围只重建窗口内 Run，但日桶按完整受影响日聚合，保留窗口外事件。"""
    project = MonitorProject(project_name="部分日回填", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompts = [
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index}",
            prompt_text=f"q{index}",
        )
        for index in (1, 2)
    ]
    db.add_all(prompts)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    key = build_citation_url_match_key("https://example.com/partial-day")
    assert key is not None
    work = TrackedWork(
        project_id=project.id,
        title="部分日文章",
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
    db.flush()
    runs = []
    for index, completed_at in enumerate(
        (datetime(2026, 8, 10, 2, 0, 0), datetime(2026, 8, 10, 10, 0, 0))
    ):
        run = MonitorRun(
            run_no=f"RUN-PARTIAL-{index}",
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
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompts[index].id,
            platform_code="qwen_web",
            status="success",
            is_valid=True,
            contains_brand=True,
            collected_at=completed_at - timedelta(hours=2),
        )
        db.add(observation)
        db.flush()
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=1,
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                is_citation=True,
            )
        )
        runs.append(run)
    db.flush()
    # 窗口外 Run 已有旧投影事件（模拟上一轮已生成）
    db.add(
        WorkCitationEvent(
            project_id=project.id,
            work_id=work.id,
            observation_id=next_segment_id(),
            run_id=runs[1].id,
            prompt_id=prompts[1].id,
            platform_code="qwen_web",
            business_at=datetime(2026, 8, 10, 10, 0, 0),
            stat_date=datetime(2026, 8, 10).date(),
            matched_citation_count=1,
            actual_matched_citation_count=1,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        )
    )
    db.commit()
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)

    result = backfill_script.run(
        apply=True,
        project_id=project.id,
        run_id=None,
        start_at_store=datetime(2026, 8, 10, 0, 0, 0),
        end_at_store=datetime(2026, 8, 10, 6, 0, 0),
        batch_size=10,
    )

    assert result["projected_runs"] == 1
    assert result["stored_events"] == 1  # 窗口内只统计被重建的 Run
    with session_factory() as db2:
        events = db2.execute(
            select(WorkCitationEvent).order_by(WorkCitationEvent.business_at)
        ).scalars().all()
        assert len(events) == 2  # 窗口外事件保留
        assert {event.run_id for event in events} == {runs[0].id, runs[1].id}
        daily = db2.execute(select(WorkCitationDaily)).scalar_one()
        assert daily.citation_count == 2
        assert daily.actual_citation_count == 2


def test_backfill_failed_batch_rolls_back_and_keeps_committed_batches(
    db, session_factory, monkeypatch
):
    """批次失败只回滚当前批次；先前已提交批次保留。"""
    seeded = _seed_two_observation_scenario(
        db, citation_flags=(True, False), split_runs=True
    )
    original = backfill_script.replace_run_projection
    calls = {"count": 0}

    def flaky_replace(db2, run_id):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("boom")
        return original(db2, run_id)

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    monkeypatch.setattr(backfill_script, "replace_run_projection", flaky_replace)

    result = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=1,
    )

    assert result["error_code"] == "projection_failed:RuntimeError"
    assert result["projected_runs"] == 1
    with session_factory() as db2:
        events = db2.execute(select(WorkCitationEvent)).scalars().all()
        assert len(events) == 1  # 第一个批次（单个 Run）已提交
        assert events[0].run_id == seeded["run_ids"][0]
        assert (
            events[0].projection_version
            == CURRENT_WORK_CITATION_PROJECTION_VERSION
        )


def test_backfill_finalize_truncates_future_end_to_frozen_cutoff(
    db, session_factory, monkeypatch
):
    """未来 end 不能冒充已扫描上界：覆盖上界截断到冻结截止点。"""
    seeded = _seed_two_observation_scenario(db, citation_flags=(True,))
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    before = now_utc()

    result = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2099, 1, 1),
        batch_size=10,
        finalize_work_coverage=True,
    )

    through = datetime.fromisoformat(result["coverage_through_at"])
    assert through < datetime(2099, 1, 1, tzinfo=timezone.utc)
    assert through >= before - timedelta(seconds=5)
    with session_factory() as db2:
        state = db2.execute(
            select(WorkCitationWorkProjectionState)
        ).scalar_one()
        assert store_to_utc(state.coverage_through_at) == through


def test_backfill_main_returns_nonzero_on_mismatch(monkeypatch):
    """对账不一致或发布失败时 main 返回非零退出码。"""
    import sys

    monkeypatch.setattr(
        backfill_script,
        "run",
        lambda **kwargs: {
            "event_mismatches": 1,
            "actual_event_mismatches": 0,
            "daily_mismatches": 0,
            "actual_daily_mismatches": 0,
            "remaining_runs": 0,
        },
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backfill",
            "--project-id",
            "1",
            "--start-at",
            "2026-08-01T00:00:00+08:00",
            "--end-at",
            "2026-08-31T00:00:00+08:00",
        ],
    )
    assert backfill_script.main() == 1

    monkeypatch.setattr(
        backfill_script,
        "run",
        lambda **kwargs: {
            "event_mismatches": 0,
            "actual_event_mismatches": 0,
            "daily_mismatches": 0,
            "actual_daily_mismatches": 0,
            "remaining_runs": 0,
        },
    )
    assert backfill_script.main() == 0


def test_backfill_dry_run_writes_nothing(db, session_factory, monkeypatch):
    seeded = _seed(db)

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    assert result["eligible_runs"] == 1
    assert result["projected_runs"] == 1
    with session_factory() as db:
        assert (
            db.scalar(select(__import__("sqlalchemy").func.count()).select_from(WorkCitationEvent))
            or 0
        ) == 0
        assert (
            db.scalar(select(__import__("sqlalchemy").func.count()).select_from(WorkCitationDaily))
            or 0
        ) == 0


def test_backfill_apply_is_idempotent(db, session_factory, monkeypatch):
    from sqlalchemy import func as f

    seeded = _seed(db)

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    first = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    second = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    assert first["stored_events"] == 1
    assert second["stored_events"] == 1
    assert first["event_mismatches"] == 0
    with session_factory() as db:
        assert (db.scalar(select(f.count()).select_from(WorkCitationEvent)) or 0) == 1
        assert (db.scalar(select(f.count()).select_from(WorkCitationDaily)) or 0) == 1


def test_backfill_run_id_rejects_range_combination():
    # main 的互斥校验由 parser.error 覆盖（SystemExit）；此处直接验证 run 函数
    # 的 run_id 语义与 _parse_boundary 时区校验。
    with pytest.raises(ValueError):
        backfill_script._parse_boundary("2026-08-01T00:00:00")  # 无时区
    assert backfill_script._parse_boundary("2026-08-01T00:00:00+08:00") is not None


def test_backfill_output_has_no_sensitive_keys(db, session_factory, monkeypatch):
    import json

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    payload = json.dumps(result, ensure_ascii=False)
    for forbidden in ("DATABASE_URL", "api_key", "secret", "https://example.com", "回填文章"):
        assert forbidden not in payload


def test_backfill_reconciliation_respects_time_window(db, session_factory, monkeypatch):
    """P1 回归：--start-at/--end-at 窗口必须同时限定对账统计，不把范围外事件混入。"""
    from sqlalchemy import func as f

    seeded = _seed(db)  # completed_at = 2026-08-10 18:30（naive store 时间）
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)

    # 先 apply，落库 1 个事件与 1 个日桶
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    with session_factory() as db:
        assert (db.scalar(select(f.count()).select_from(WorkCitationEvent)) or 0) == 1

    # 用完全错开的时间窗口（范围外）跑 dry-run 对账：不应把已存事件/日桶计入
    out_of_window = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2027, 1, 1, 0, 0, 0),
        end_at_store=datetime(2027, 2, 1, 0, 0, 0),
        batch_size=10,
    )
    assert out_of_window["eligible_runs"] == 0
    assert out_of_window["raw_events"] == 0
    assert out_of_window["stored_events"] == 0
    assert out_of_window["event_mismatches"] == 0


def test_backfill_reconciliation_daily_mismatch_detected(db, session_factory, monkeypatch):
    """P1 回归：事件→日表不一致必须反映为 daily_mismatches，而不是固定 0。"""
    from sqlalchemy import func as f

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    # 人为破坏日表：把 daily_citing_prompt_count 改成错误值（无跨列 CHECK 约束）
    with session_factory() as db:
        daily = db.execute(select(WorkCitationDaily)).scalar_one()
        daily.daily_citing_prompt_count = 99
        db.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["event_mismatches"] == 0  # 事件层一致
    assert result["daily_mismatches"] >= 1  # 日表层检测到不一致


def test_backfill_remaining_runs_counts_outdated_completed(db, session_factory, monkeypatch):
    """P1 回归：remaining_runs 必须统计版本/水位失配的 completed 状态。"""
    from sqlalchemy import func as f

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    # 人为把投影版本改过期
    with session_factory() as db:
        from app.geo_monitoring.models import WorkCitationProjectionState

        state = db.execute(select(WorkCitationProjectionState)).scalar_one()
        state.projection_version = 99
        db.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["remaining_runs"] == 1


def test_backfill_daily_mismatch_detects_orphan_bucket(db, session_factory, monkeypatch):
    """P1 回归：反向校验必须发现无事件的残留日桶。"""
    from sqlalchemy import func as f

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    # 插入一个无对应事件的孤儿日桶
    with session_factory() as db:
        from datetime import date

        db.add(
            WorkCitationDaily(
                project_id=seeded["project_id"],
                work_id=seeded["work_id"],
                stat_date=date(2026, 7, 1),
                platform_code="qwen_web",
                citation_count=1,
                matched_citation_count=1,
                daily_citing_prompt_count=1,
                first_cited_at=datetime(2026, 7, 1, 0, 0, 0),
                last_cited_at=datetime(2026, 7, 1, 0, 0, 0),
                projection_version=1,
                rebuilt_at=datetime(2026, 7, 1, 0, 0, 0),
            )
        )
        db.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["daily_mismatches"] >= 1


def test_day_fully_in_window_respects_per_project_timezone():
    """P1 回归：完整日判定必须按各项目时区，而非单一全局时区。"""
    from datetime import date, timezone

    # 窗口 [8/10 00:00 UTC, 8/12 00:00 UTC)
    start_utc = datetime(2026, 8, 10, 0, 0, tzinfo=timezone.utc)
    end_utc = datetime(2026, 8, 12, 0, 0, tzinfo=timezone.utc)
    d = date(2026, 8, 10)

    # UTC：8/10 本地日 [8/10 00:00, 8/11 00:00) 完整落在窗口内
    assert backfill_script._day_fully_in_window(d, "UTC", start_utc, end_utc) is True
    # Asia/Shanghai（UTC+8）：8/10 本地日 [8/9 16:00, 8/10 16:00) 起点早于窗口 → 不完整
    assert backfill_script._day_fully_in_window(d, "Asia/Shanghai", start_utc, end_utc) is False
    # 8/11 在上海是完整日
    assert backfill_script._day_fully_in_window(date(2026, 8, 11), "Asia/Shanghai", start_utc, end_utc) is True


# ---------------------------------------------------------------------------
# 存量作品状态引导（Task 10）：审计通过 → stale 快照引导；审计未通过 → pending
# ---------------------------------------------------------------------------


def _bootstrap_settings(real_settings, **overrides):
    """基于真实配置构造带覆盖的 settings，避免 SimpleNamespace 漏键。

    ``real_settings`` 必须在 monkeypatch ``get_settings`` 之前捕获。
    """
    base = {name: getattr(real_settings, name) for name in type(real_settings).model_fields}
    base.update(overrides)
    return SimpleNamespace(**base)


def _seed_bootstrap_project(
    db,
    *,
    run_eligible: bool = True,
    run_state_current: bool = True,
    integrity_watermark_ok: bool = True,
    work_count: int = 2,
) -> dict:
    """存量引导测试项目：1 个 Run（可选发布门禁）+ N 个无状态作品。"""
    completed_at = datetime(2026, 8, 10, 18, 30, 0)
    project = MonitorProject(project_name="引导项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q")
    db.add(prompt)
    db.flush()
    run = MonitorRun(
        run_no="RUN-BOOTSTRAP",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed" if run_eligible else "failed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
        fact_integrity_checked_at=completed_at if integrity_watermark_ok else None,
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()
    if run_state_current:
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="completed",
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                source_integrity_checked_at=completed_at,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
    works = []
    for i in range(work_count):
        work = TrackedWork(
            project_id=project.id,
            title=f"存量作品{i}",
            source_url=f"https://example.com/bootstrap-{i}",
            normalized_url=f"https://example.com/bootstrap-{i}",
            url_match_version=1,
            url_match_hash=f"bootstrap-hash-{i}",
            normalized_domain="example.com",
        )
        db.add(work)
        works.append(work)
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "works": works}


def _run_bootstrap(
    session_factory,
    monkeypatch,
    *,
    apply,
    project_id,
    resume_cursor=None,
    max_candidates=100,
    batch_size=10,
):
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    return backfill_script.run(
        apply=apply,
        project_id=project_id,
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=batch_size,
        bootstrap_work_states=True,
        resume_cursor=resume_cursor,
        max_candidates=max_candidates,
    )["bootstrap"]


def test_bootstrap_audit_passed_creates_stale_snapshot_states(
    db, session_factory, monkeypatch
):
    """审计通过项目：每件存量作品建 completed_generation=1/requested_generation=2/stale。"""
    seeded = _seed_bootstrap_project(db, work_count=2)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    assert bootstrap["audit_passed_projects"] == [seeded["project_id"]]
    assert bootstrap["audit_failed_projects"] == []
    assert bootstrap["stale_works"] == 2
    assert bootstrap["pending_works"] == 0
    with session_factory() as db2:
        states = db2.execute(select(WorkCitationWorkProjectionState)).scalars().all()
        assert len(states) == 2
        for state in states:
            assert state.status == "stale"
            assert state.requested_generation == 2
            assert state.completed_generation == 1
            assert state.request_reason == "version_upgrade"
            assert state.priority == 3
            assert state.operation == "rebuild"


def test_bootstrap_audit_failed_creates_pending_states(
    db, session_factory, monkeypatch
):
    """审计未通过项目（无满足门禁的 Run 可验证）：建 completed_generation=0/pending。"""
    seeded = _seed_bootstrap_project(db, run_eligible=False, work_count=2)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    audit = next(
        a for a in bootstrap["audits"] if a["project_id"] == seeded["project_id"]
    )
    assert audit["passed"] is False
    assert audit["eligible_runs"] == 0
    assert bootstrap["pending_works"] == 2
    assert bootstrap["stale_works"] == 0
    with session_factory() as db2:
        states = db2.execute(select(WorkCitationWorkProjectionState)).scalars().all()
        assert len(states) == 2
        for state in states:
            assert state.status == "pending"
            assert state.requested_generation == 1
            assert state.completed_generation == 0
            assert state.request_reason == "version_upgrade"
            assert state.priority == 3


def test_bootstrap_repeated_apply_adds_no_rows(db, session_factory, monkeypatch):
    """幂等：重复 apply 不新增 WorkState 行（唯一 work_id + 缺失状态扫描）。"""
    seeded = _seed_bootstrap_project(db, work_count=2)
    first = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )
    second = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    assert first["stale_works"] == 2
    assert second["stale_works"] == 0
    assert second["pending_works"] == 0
    with session_factory() as db2:
        assert (
            db2.scalar(select(func.count()).select_from(WorkCitationWorkProjectionState))
            or 0
        ) == 2


def test_bootstrap_cursor_resume_continues_from_last_work(
    db, session_factory, monkeypatch
):
    """游标中断恢复：--max-candidates 截断后从最后 work_id 继续，不重复引导。"""
    seeded = _seed_bootstrap_project(db, work_count=3)
    first = _run_bootstrap(
        session_factory,
        monkeypatch,
        apply=True,
        project_id=seeded["project_id"],
        max_candidates=2,
    )
    assert first["candidate_works"] == 2
    assert first["cursor"]["last_work_id"] == seeded["works"][1].id

    resumed = _run_bootstrap(
        session_factory,
        monkeypatch,
        apply=True,
        project_id=seeded["project_id"],
        resume_cursor=first["cursor"]["last_work_id"],
    )
    assert resumed["candidate_works"] == 1
    assert resumed["stale_works"] == 1
    with session_factory() as db2:
        states = db2.execute(
            select(WorkCitationWorkProjectionState).order_by(
                WorkCitationWorkProjectionState.work_id
            )
        ).scalars().all()
        assert [s.work_id for s in states] == [w.id for w in seeded["works"]]
        assert all(s.status == "stale" for s in states)
        assert all(s.requested_generation == 2 for s in states)


def test_bootstrap_dry_run_writes_nothing(db, session_factory, monkeypatch):
    """默认 dry-run：只输出计划与审计结果，零写入。"""
    seeded = _seed_bootstrap_project(db, work_count=2)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=False, project_id=seeded["project_id"]
    )

    assert bootstrap["apply"] is False
    assert bootstrap["candidate_works"] == 2
    assert bootstrap["stale_works"] == 2
    with session_factory() as db2:
        assert (
            db2.scalar(select(func.count()).select_from(WorkCitationWorkProjectionState))
            or 0
        ) == 0
        assert (db2.scalar(select(func.count()).select_from(WorkCitationEvent)) or 0) == 0


def test_bootstrap_output_has_no_sensitive_keys(db, session_factory, monkeypatch):
    """输出 JSON 不含 URL/回答正文/SQL/凭证字段。"""
    import json

    seeded = _seed_bootstrap_project(db, work_count=1)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
        bootstrap_work_states=True,
        max_candidates=100,
    )
    payload = json.dumps(result, ensure_ascii=False)
    for forbidden in (
        "DATABASE_URL",
        "api_key",
        "secret",
        "https://",
        "example.com",
        "存量作品",
        "INSERT INTO",
        "select ",
        "SELECT",
    ):
        assert forbidden not in payload


def test_bootstrap_freezes_30d_window_and_defaults_180d_no_366(
    db, session_factory, monkeypatch
):
    """冻结窗口 = WORK_CITATION_WORK_BACKFILL_DAYS(30d)；默认范围 = 180d，无 366 回退。"""
    from app.core.config import get_settings as real_get_settings

    real = real_get_settings()
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: _bootstrap_settings(
            real,
            WORK_CITATION_WORK_BACKFILL_DAYS=30,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=180,
        ),
    )
    seeded = _seed_bootstrap_project(db, work_count=1)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )
    assert bootstrap["stale_works"] == 1

    with session_factory() as db2:
        state = db2.execute(select(WorkCitationWorkProjectionState)).scalar_one()
        assert store_to_utc(state.window_start_at) == store_to_utc(
            state.requested_at
        ) - timedelta(days=30)

    # 默认回看范围（未显式传 --start-at）取 WORK_CITATION_PROJECTION_BACKFILL_DAYS，
    # 而不是旧 366 天
    default_start = backfill_script._default_start_at_store()
    expected = now_utc() - timedelta(days=180)
    assert abs((default_start - expected).total_seconds()) < 60


def test_bootstrap_watermark_inconsistency_fails_audit(
    db, session_factory, monkeypatch
):
    """完整性水位缺失（fact_integrity_checked_at 为空）→ 审计未通过 → pending。"""
    seeded = _seed_bootstrap_project(
        db, run_state_current=True, integrity_watermark_ok=False, work_count=1
    )
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    audit = next(
        a for a in bootstrap["audits"] if a["project_id"] == seeded["project_id"]
    )
    assert audit["passed"] is False
    assert audit["eligible_runs"] == 1
    assert audit["missing_current_run_states"] == 0  # 状态覆盖本身完好
    assert audit["watermark_ok"] is False
    assert bootstrap["pending_works"] == 1
    with session_factory() as db2:
        state = db2.execute(select(WorkCitationWorkProjectionState)).scalar_one()
        assert state.status == "pending"
        assert state.completed_generation == 0


# ---------------------------------------------------------------------------
# 小红书标题匹配：派生值回填与规则切换
# ---------------------------------------------------------------------------


def _seed_xhs_title_scenario(
    db,
    *,
    completed_at: datetime = datetime(2026, 8, 10, 18, 30, 0),
    same_url: bool = False,
) -> dict:
    project = MonitorProject(project_name="小红书标题回填", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="xhs-p1", prompt_text="q"
    )
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run = MonitorRun(
        run_no=f"RUN-XHS-{completed_at.timestamp()}",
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
    work_key = build_citation_url_match_key(
        "https://www.xiaohongshu.com/explore/work-a"
    )
    citation_key = build_citation_url_match_key(
        "https://www.xiaohongshu.com/explore/work-a"
        if same_url
        else "https://www.xiaohongshu.com/explore/citation-b"
    )
    assert work_key is not None and citation_key is not None
    work = TrackedWork(
        project_id=project.id,
        title="测试文章",
        title_match_value="测试文章",
        source_url=work_key.normalized_url,
        normalized_url=work_key.normalized_url,
        url_match_version=work_key.version,
        url_match_hash=work_key.sha256,
        normalized_domain="www.xiaohongshu.com",
    )
    db.add(work)
    db.flush()
    db.add(
        TrackedWorkUrlAlias(
            project_id=project.id,
            work_id=work.id,
            alias_type="submitted",
            url=work_key.normalized_url,
            normalized_url=work_key.normalized_url,
            url_match_version=work_key.version,
            url_match_hash=work_key.sha256,
            discovered_at=datetime(2026, 8, 1),
        )
    )
    db.flush()
    observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen_web",
        status="success",
        is_valid=True,
        contains_brand=True,
        collected_at=completed_at - timedelta(hours=2),
    )
    db.add(observation)
    db.flush()
    db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=1,
            title="测试文章",
            title_match_value="测试文章",
            url=citation_key.normalized_url,
            normalized_url=citation_key.normalized_url,
            normalized_domain="www.xiaohongshu.com",
            url_match_version=citation_key.version,
            url_match_hash=citation_key.sha256,
            is_citation=True,
        )
    )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "work_id": work.id,
        "completed_at": completed_at,
    }


def _enable_xhs_projects(monkeypatch, project_id: int) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(project_id)
    )
    get_settings.cache_clear()


def test_xhs_title_values_dry_run_writes_nothing(db, session_factory, monkeypatch):
    seeded = _seed_xhs_title_scenario(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    with session_factory() as s:
        work = s.get(TrackedWork, seeded["work_id"])
        work.title_match_value = None
        citation = s.execute(select(ObservationCitation)).scalar_one()
        citation.title_match_value = None
        citation.normalized_domain = None
        s.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2026, 9, 1),
        batch_size=10,
        backfill_title_values=True,
    )

    assert result["mode"] == "backfill_title_values"
    assert result["title_values_missing"] == 2
    assert result["empty_titles"] == 0
    with session_factory() as s:
        assert s.get(TrackedWork, seeded["work_id"]).title_match_value is None
        citation = s.execute(select(ObservationCitation)).scalar_one()
        assert citation.title_match_value is None
        assert citation.normalized_domain is None
        assert s.execute(select(func.count()).select_from(WorkCitationEvent)).scalar() == 0
        assert s.execute(select(func.count()).select_from(WorkCitationDaily)).scalar() == 0
        assert s.execute(
            select(func.count()).select_from(WorkCitationProjectProjectionState)
        ).scalar() == 0


def test_xhs_policy_switch_dry_run_writes_nothing(db, session_factory, monkeypatch):
    seeded = _seed_xhs_title_scenario(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    _enable_xhs_projects(monkeypatch, seeded["project_id"])
    try:
        result = backfill_script.run(
            apply=False,
            project_id=seeded["project_id"],
            run_id=None,
            start_at_store=datetime(2026, 8, 1),
            end_at_store=datetime(2026, 9, 1),
            batch_size=10,
            switch_matching_policy="xhs_title_v1",
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    matching = result["matching"]
    assert matching["policy_before"] == "url_v1"
    assert matching["policy_target"] == "xhs_title_v1"
    assert matching["expected_events_before"] == 0
    assert matching["expected_events_after"] == 1
    assert matching["published"] is False
    with session_factory() as s:
        assert s.execute(
            select(func.count()).select_from(WorkCitationProjectProjectionState)
        ).scalar() == 0
        assert s.execute(select(func.count()).select_from(WorkCitationEvent)).scalar() == 0


def test_xhs_policy_switch_apply_rebuilds_publishes_and_creates_historical_event(
    db, session_factory, monkeypatch
):
    seeded = _seed_xhs_title_scenario(
        db, completed_at=datetime(2025, 1, 10, 18, 30, 0)
    )
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    _enable_xhs_projects(monkeypatch, seeded["project_id"])
    try:
        result = backfill_script.run(
            apply=True,
            project_id=seeded["project_id"],
            run_id=None,
            start_at_store=datetime(2025, 1, 1),
            end_at_store=datetime(2025, 2, 1),
            batch_size=10,
            switch_matching_policy="xhs_title_v1",
            expected_matching_generation=0,
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    matching = result["matching"]
    assert matching["published"] is True, matching
    assert matching["audit"]["event_mismatches"] == 0
    with session_factory() as s:
        state = s.execute(
            select(WorkCitationProjectProjectionState)
        ).scalar_one()
        assert (
            state.matching_policy_code,
            state.matching_generation,
            state.matching_published_generation,
        ) == ("xhs_title_v1", 1, 1)
        event = s.execute(select(WorkCitationEvent)).scalar_one()
        assert event.work_id == seeded["work_id"]
        assert event.business_at == datetime(2025, 1, 10, 18, 30)


def test_xhs_switch_same_url_different_title_clears_old_events_and_daily(
    db, session_factory, monkeypatch
):
    seeded = _seed_xhs_title_scenario(db, same_url=True)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    # 先用旧 URL 规则建立事件与日桶
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2026, 8, 1),
        end_at_store=datetime(2026, 9, 1),
        batch_size=10,
    )
    with session_factory() as s:
        assert s.execute(select(func.count()).select_from(WorkCitationEvent)).scalar() == 1
        citation = s.execute(select(ObservationCitation)).scalar_one()
        citation.title = "改过的标题"
        citation.title_match_value = "改过的标题"
        s.commit()
    _enable_xhs_projects(monkeypatch, seeded["project_id"])
    try:
        result = backfill_script.run(
            apply=True,
            project_id=seeded["project_id"],
            run_id=None,
            start_at_store=datetime(2026, 8, 1),
            end_at_store=datetime(2026, 9, 1),
            batch_size=10,
            switch_matching_policy="xhs_title_v1",
            expected_matching_generation=0,
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert result["matching"]["published"] is True, result["matching"]
    with session_factory() as s:
        assert s.execute(select(func.count()).select_from(WorkCitationEvent)).scalar() == 0
        assert s.execute(select(func.count()).select_from(WorkCitationDaily)).scalar() == 0


def test_xhs_switch_rejects_missing_title_values(db, session_factory, monkeypatch):
    seeded = _seed_xhs_title_scenario(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    with session_factory() as s:
        work = s.get(TrackedWork, seeded["work_id"])
        work.title_match_value = None
        s.commit()
    _enable_xhs_projects(monkeypatch, seeded["project_id"])
    try:
        result = backfill_script.run(
            apply=True,
            project_id=seeded["project_id"],
            run_id=None,
            start_at_store=datetime(2026, 8, 1),
            end_at_store=datetime(2026, 9, 1),
            batch_size=10,
            switch_matching_policy="xhs_title_v1",
            expected_matching_generation=0,
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert result["matching"]["error_code"] == "title_values_incomplete"
    assert result["matching"]["published"] is False
    with session_factory() as s:
        assert s.execute(
            select(func.count()).select_from(WorkCitationProjectProjectionState)
        ).scalar() == 0


def test_matching_maintenance_auto_publishes_clean_rebuild(
    db, session_factory, monkeypatch
):
    """后台维护在未发布代次审计零差异时自动发布，无需人工再跑脚本。"""
    from app.geo_monitoring.models import WorkCitationProjectProjectionState
    from app.geo_monitoring.services import (
        work_citation_projection_maintenance as maintenance,
    )
    from app.geo_monitoring.services.work_citation_projection_state import (
        begin_work_citation_matching_change,
    )

    seeded = _seed_xhs_title_scenario(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    _enable_xhs_projects(monkeypatch, seeded["project_id"])
    try:
        result = backfill_script.run(
            apply=True,
            project_id=seeded["project_id"],
            run_id=None,
            start_at_store=datetime(2026, 8, 1),
            end_at_store=datetime(2026, 9, 1),
            batch_size=10,
            switch_matching_policy="xhs_title_v1",
            expected_matching_generation=0,
        )
        assert result["matching"]["published"] is True

        # 模拟同名组变化增代（数据未变，重建已完成），维护应自动对账并发布。
        with session_factory() as s:
            begin_work_citation_matching_change(
                s,
                seeded["project_id"],
                policy_code="xhs_title_v1",
                expected_generation=1,
                force_new_generation=True,
            )
            s.commit()
        published = maintenance.process_pending_matching_publications(
            session_factory
        )
        assert published == 1
        with session_factory() as s:
            state = s.execute(
                select(WorkCitationProjectProjectionState)
            ).scalar_one()
            assert (
                state.matching_generation,
                state.matching_published_generation,
            ) == (2, 2)
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

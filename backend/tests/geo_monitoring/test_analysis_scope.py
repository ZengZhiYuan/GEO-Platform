"""Task 1: AnalysisScope resolvers and data_scope schema."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorProject, MonitorRun, PromptSet
from app.geo_monitoring.schemas import (
    AnalysisDataScopeRead,
    ConversationQuestionsOut,
    DashboardOverviewOut,
)
from app.geo_monitoring.services.analysis_scope import (
    resolve_history_scope,
    resolve_metric_scope,
    scope_payload,
)


def _seed_project(
    db,
    *,
    name: str = "scope-project",
    timezone_name: str = "Asia/Shanghai",
) -> tuple[MonitorProject, PromptSet]:
    project = MonitorProject(
        project_name=name,
        status="active",
        timezone=timezone_name,
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    return project, prompt_set


def _add_run(
    db,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    run_no: str,
    completed_at: datetime | None,
    analysis_status: str = "completed",
    status: str = "completed",
    prompt_set_version: str = "v1",
    collection_source: str = "official",
    is_deleted: bool = False,
    updated_at: datetime | None = None,
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set_version,
        collection_source=collection_source,
        platform_codes=["qwen"],
        status=status,
        collection_status="completed",
        analysis_status=analysis_status,
        completed_at=completed_at,
        finished_at=completed_at,
        is_deleted=is_deleted,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1 if analysis_status != "failed" else 0,
        valid_answer_count=1 if analysis_status in {"completed", "partial_success"} else 0,
    )
    db.add(run)
    db.flush()
    if updated_at is not None:
        run.updated_at = updated_at
        db.flush()
    return run


def test_metric_scope_daily_latest_picks_late_runs_and_filters_ineligible(db):
    project, prompt_set = _seed_project(db)

    day1_early = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D1-EARLY",
        completed_at=datetime(2026, 7, 1, 9, 0, 0),
    )
    day1_late = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D1-LATE",
        completed_at=datetime(2026, 7, 1, 18, 0, 0),
    )
    day2_early = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D2-EARLY",
        completed_at=datetime(2026, 7, 2, 8, 0, 0),
    )
    day2_late = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D2-LATE",
        completed_at=datetime(2026, 7, 2, 20, 0, 0),
    )
    failed_run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="FAILED",
        completed_at=datetime(2026, 7, 2, 21, 0, 0),
        analysis_status="failed",
        status="failed",
    )
    other_version = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="OTHER-VER",
        completed_at=datetime(2026, 7, 1, 22, 0, 0),
        prompt_set_version="v2",
    )
    soft_deleted = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="SOFT-DEL",
        completed_at=datetime(2026, 7, 2, 22, 0, 0),
        is_deleted=True,
    )
    db.commit()

    metric_scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=datetime(2026, 7, 1, 0, 0, 0),
        end_at=datetime(2026, 7, 2, 23, 59, 59),
    )
    assert metric_scope.mode == "daily_latest"
    assert metric_scope.run_ids == (day1_late.id, day2_late.id)
    assert metric_scope.anchor_run_id == day2_late.id
    assert failed_run.id not in metric_scope.run_ids
    assert other_version.id not in metric_scope.run_ids
    assert soft_deleted.id not in metric_scope.run_ids
    assert day1_early.id not in metric_scope.run_ids
    assert day2_early.id not in metric_scope.run_ids
    assert metric_scope.prompt_set_version == "v1"
    assert metric_scope.collection_source == "official"
    assert metric_scope.answer_start_at is None
    assert metric_scope.answer_end_at is None

    history_scope = resolve_history_scope(
        db,
        project.id,
        start_at=datetime(2026, 7, 1, 0, 0, 0),
        end_at=datetime(2026, 7, 2, 23, 59, 59),
    )
    assert history_scope.mode == "daily_latest"
    assert history_scope.run_ids == (day1_late.id, day2_late.id)
    assert history_scope.anchor_run_id == day2_late.id


def test_history_scope_provider_anchor_outside_range_keeps_version(db):
    project, prompt_set = _seed_project(db)
    anchor_run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="ANCHOR-OUT",
        completed_at=datetime(2026, 6, 15, 12, 0, 0),
        prompt_set_version="v1",
        collection_source="molizhishu",
    )
    in_range_same = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="IN-RANGE",
        completed_at=datetime(2026, 7, 3, 12, 0, 0),
        prompt_set_version="v1",
        collection_source="molizhishu",
    )
    in_range_other_version = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="IN-RANGE-V2",
        completed_at=datetime(2026, 7, 3, 13, 0, 0),
        prompt_set_version="v2",
        collection_source="molizhishu",
    )
    db.commit()

    provider_scope = resolve_history_scope(
        db,
        project.id,
        start_at=datetime(2026, 7, 1, 0, 0, 0),
        end_at=datetime(2026, 7, 5, 23, 59, 59),
        anchor_run_id=anchor_run.id,
        required_collection_source="molizhishu",
    )
    assert provider_scope.prompt_set_version == anchor_run.prompt_set_version
    assert provider_scope.collection_source == "molizhishu"
    assert provider_scope.anchor_run_id == anchor_run.id
    assert provider_scope.run_ids == (in_range_same.id,)
    assert in_range_other_version.id not in provider_scope.run_ids
    assert anchor_run.id not in provider_scope.run_ids


def test_metric_scope_one_sided_start_and_end(db):
    project, prompt_set = _seed_project(db)
    early = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="EARLY",
        completed_at=datetime(2026, 7, 1, 10, 0, 0),
    )
    mid = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="MID",
        completed_at=datetime(2026, 7, 3, 10, 0, 0),
    )
    late = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="LATE",
        completed_at=datetime(2026, 7, 5, 10, 0, 0),
    )
    db.commit()

    from_start = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=datetime(2026, 7, 3, 0, 0, 0),
        end_at=None,
    )
    assert from_start.mode == "daily_latest"
    assert from_start.run_ids == (mid.id, late.id)
    assert early.id not in from_start.run_ids

    until_end = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=None,
        end_at=datetime(2026, 7, 3, 23, 59, 59),
    )
    assert until_end.mode == "daily_latest"
    assert until_end.run_ids == (early.id, mid.id)
    assert late.id not in until_end.run_ids


def test_inverted_times_raise_422(db):
    project, _prompt_set = _seed_project(db)
    db.commit()
    with pytest.raises(BusinessException) as exc_info:
        resolve_metric_scope(
            db,
            project.id,
            run_id=None,
            start_at=datetime(2026, 7, 5, 0, 0, 0),
            end_at=datetime(2026, 7, 1, 0, 0, 0),
        )
    assert exc_info.value.code == 422
    assert exc_info.value.message == "start_at 不能晚于 end_at"

    with pytest.raises(BusinessException) as exc_info:
        resolve_history_scope(
            db,
            project.id,
            start_at=datetime(2026, 7, 5, 0, 0, 0),
            end_at=datetime(2026, 7, 1, 0, 0, 0),
        )
    assert exc_info.value.code == 422
    assert exc_info.value.message == "start_at 不能晚于 end_at"


def test_project_timezone_cross_day_boundary(db):
    project, prompt_set = _seed_project(db, timezone_name="America/New_York")
    # Store (Asia/Shanghai) 2026-07-02 02:30 → NY local still 2026-07-01
    ny_day1 = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="NY-D1",
        completed_at=datetime(2026, 7, 2, 2, 30, 0),
    )
    # Store 2026-07-02 14:00 → NY local 2026-07-02
    ny_day2 = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="NY-D2",
        completed_at=datetime(2026, 7, 2, 14, 0, 0),
    )
    db.commit()

    # Naive bounds interpreted as project local (America/New_York)
    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=datetime(2026, 7, 1, 0, 0, 0),
        end_at=datetime(2026, 7, 1, 23, 59, 59),
    )
    assert scope.timezone == "America/New_York"
    assert scope.run_ids == (ny_day1.id,)
    assert ny_day2.id not in scope.run_ids


def test_same_completed_at_breaks_ties_by_id_desc(db):
    project, prompt_set = _seed_project(db)
    stamp = datetime(2026, 7, 4, 12, 0, 0)
    first = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="TIE-1",
        completed_at=stamp,
    )
    second = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="TIE-2",
        completed_at=stamp,
    )
    db.commit()
    assert second.id > first.id

    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=datetime(2026, 7, 4, 0, 0, 0),
        end_at=datetime(2026, 7, 4, 23, 59, 59),
    )
    assert scope.run_ids == (second.id,)
    assert scope.anchor_run_id == second.id


def test_partial_success_is_eligible(db):
    project, prompt_set = _seed_project(db)
    partial = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="PARTIAL",
        completed_at=datetime(2026, 7, 6, 12, 0, 0),
        analysis_status="partial_success",
        status="partial_success",
    )
    db.commit()

    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=datetime(2026, 7, 6, 0, 0, 0),
        end_at=datetime(2026, 7, 6, 23, 59, 59),
    )
    assert scope.run_ids == (partial.id,)


def test_foreign_project_run_id_raises_404(db):
    project_a, prompt_set_a = _seed_project(db, name="proj-a")
    project_b, prompt_set_b = _seed_project(db, name="proj-b")
    foreign_run = _add_run(
        db,
        project=project_b,
        prompt_set=prompt_set_b,
        run_no="FOREIGN",
        completed_at=datetime(2026, 7, 7, 12, 0, 0),
    )
    db.commit()

    with pytest.raises(BusinessException) as exc_info:
        resolve_metric_scope(
            db,
            project_a.id,
            run_id=foreign_run.id,
            start_at=None,
            end_at=None,
        )
    assert exc_info.value.code == 40400

    with pytest.raises(BusinessException) as exc_info:
        resolve_history_scope(
            db,
            project_a.id,
            start_at=None,
            end_at=None,
            anchor_run_id=foreign_run.id,
        )
    assert exc_info.value.code == 40400


def test_single_run_keeps_answer_time_filters(db):
    project, prompt_set = _seed_project(db)
    run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="SINGLE",
        completed_at=datetime(2026, 7, 8, 12, 0, 0),
    )
    db.commit()

    start = datetime(2026, 7, 8, 8, 0, 0)
    end = datetime(2026, 7, 8, 16, 0, 0)
    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=run.id,
        start_at=start,
        end_at=end,
    )
    assert scope.mode == "single_run"
    assert scope.run_ids == (run.id,)
    assert scope.anchor_run_id == run.id
    assert scope.requested_start_at == start
    assert scope.requested_end_at == end
    assert scope.answer_start_at == start
    assert scope.answer_end_at == end


def test_latest_run_fallback_without_time_bounds(db):
    project, prompt_set = _seed_project(db)
    # No analyzed run; terminal failed should still be selectable as latest fallback.
    failed = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="TERM-FAIL",
        completed_at=datetime(2026, 7, 9, 12, 0, 0),
        analysis_status="failed",
        status="failed",
    )
    db.commit()

    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=None,
        end_at=None,
    )
    assert scope.mode == "latest_run"
    assert scope.run_ids == (failed.id,)
    assert scope.anchor_run_id == failed.id


def test_history_scope_without_time_still_daily_latest_same_version(db):
    project, prompt_set = _seed_project(db)
    day1 = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="H-D1",
        completed_at=datetime(2026, 7, 10, 10, 0, 0),
        prompt_set_version="v1",
    )
    day1_old_version = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="H-D1-V0",
        completed_at=datetime(2026, 7, 10, 11, 0, 0),
        prompt_set_version="v0",
    )
    day2 = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="H-D2",
        completed_at=datetime(2026, 7, 11, 10, 0, 0),
        prompt_set_version="v1",
    )
    db.commit()

    scope = resolve_history_scope(
        db,
        project.id,
        start_at=None,
        end_at=None,
    )
    assert scope.mode == "daily_latest"
    assert scope.anchor_run_id == day2.id
    assert scope.run_ids == (day1.id, day2.id)
    assert day1_old_version.id not in scope.run_ids


def test_aware_bounds_normalize_via_project_timezone(db):
    project, prompt_set = _seed_project(db, timezone_name="Asia/Shanghai")
    run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="AWARE",
        completed_at=datetime(2026, 7, 12, 8, 0, 0),  # Shanghai store
    )
    db.commit()

    # 2026-07-11 20:00 UTC == 2026-07-12 04:00 Shanghai → should include run
    start = datetime(2026, 7, 11, 20, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 7, 12, 10, 0, 0, tzinfo=timezone.utc)
    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=start,
        end_at=end,
    )
    assert scope.run_ids == (run.id,)
    assert scope.requested_start_at == start
    assert scope.requested_end_at == end


def test_scope_payload_and_typed_response_schemas():
    from app.geo_monitoring.services.analysis_scope import AnalysisScope
    from datetime import date

    scope = AnalysisScope(
        mode="daily_latest",
        project_id=1,
        tenant_id=9,
        anchor_run_id=22,
        run_ids=(11, 22),
        run_dates=((11, date(2026, 7, 1)), (22, date(2026, 7, 2))),
        requested_start_at=datetime(2026, 7, 1, 0, 0, 0),
        requested_end_at=datetime(2026, 7, 2, 23, 59, 59),
        answer_start_at=None,
        answer_end_at=None,
        timezone="Asia/Shanghai",
        prompt_set_version="v1",
        collection_source="official",
        selection_fingerprint="abc",
    )
    payload = scope_payload(scope)
    assert payload == {
        "mode": "daily_latest",
        "anchor_run_id": 22,
        "run_ids": [11, 22],
        "run_count": 2,
        "start_at": datetime(2026, 7, 1, 0, 0, 0),
        "end_at": datetime(2026, 7, 2, 23, 59, 59),
        "timezone": "Asia/Shanghai",
        "prompt_set_version": "v1",
        "collection_source": "official",
    }
    parsed = AnalysisDataScopeRead.model_validate(payload)
    assert parsed.run_count == 2
    assert parsed.mode == "daily_latest"

    overview = DashboardOverviewOut.model_validate(
        {
            "project_id": 1,
            "run_id": 22,
            "kpis": {},
            "platforms": [],
            "competitor_preview": {
                "boards": {
                    "average_rank": [],
                    "rank_competitiveness": [],
                    "mention_count": [],
                }
            },
            "source_preview": {"total": 0, "items": []},
            "recent_questions": {"total": 0, "items": []},
            "data_scope": payload,
        }
    )
    assert overview.data_scope is not None
    assert overview.data_scope.anchor_run_id == 22

    questions = ConversationQuestionsOut.model_validate(
        {
            "run_id": 22,
            "items": [],
            "total": 0,
            "page": 1,
            "page_size": 20,
            "data_scope": payload,
        }
    )
    assert questions.data_scope is not None
    assert questions.data_scope.run_ids == [11, 22]


def test_selection_fingerprint_stable_sha_input(db):
    import hashlib

    project, prompt_set = _seed_project(db)
    run_a = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="FP-A",
        completed_at=datetime(2026, 7, 13, 10, 0, 0),
        updated_at=datetime(2026, 7, 13, 11, 0, 0),
    )
    run_b = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="FP-B",
        completed_at=datetime(2026, 7, 14, 10, 0, 0),
        updated_at=datetime(2026, 7, 14, 11, 0, 0),
    )
    db.commit()

    start = datetime(2026, 7, 13, 0, 0, 0)
    end = datetime(2026, 7, 14, 23, 59, 59)
    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=start,
        end_at=end,
    )
    tuples = sorted(
        [
            (
                run_a.id,
                run_a.completed_at.isoformat(sep="T", timespec="seconds"),
                run_a.analysis_status,
                run_a.updated_at.isoformat(sep="T", timespec="seconds"),
            ),
            (
                run_b.id,
                run_b.completed_at.isoformat(sep="T", timespec="seconds"),
                run_b.analysis_status,
                run_b.updated_at.isoformat(sep="T", timespec="seconds"),
            ),
        ],
        key=lambda item: item[0],
    )
    runs_part = "|".join(
        f"{run_id}:{completed}:{status}:{updated}"
        for run_id, completed, status, updated in tuples
    )
    expected_input = (
        f"{project.id}|daily_latest|"
        f"{start.isoformat(sep='T', timespec='seconds')}|"
        f"{end.isoformat(sep='T', timespec='seconds')}|"
        f"Asia/Shanghai|v1|official|{runs_part}"
    )
    assert scope.selection_fingerprint == hashlib.sha256(
        expected_input.encode("utf-8")
    ).hexdigest()

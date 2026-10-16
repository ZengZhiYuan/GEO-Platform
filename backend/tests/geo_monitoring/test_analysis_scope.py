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
    target_scope_version: str | None = "tsv-v1",
    fact_schema_version: int | None = 1,
    normalization_version: int | None = 1,
    metric_version: int | None = 1,
    fact_integrity_status: str | None = "passed",
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set_version,
        target_scope_version=target_scope_version,
        fact_schema_version=fact_schema_version,
        normalization_version=normalization_version,
        metric_version=metric_version,
        fact_integrity_status=fact_integrity_status,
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


def test_metric_scope_includes_all_compatible_same_day_runs(db):
    project, prompt_set = _seed_project(db)

    day1_early = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D1-EARLY",
        # SQLite fixture 按 UTC 存储；对应 09:00 上海。
        completed_at=datetime(2026, 7, 1, 1, 0, 0),
    )
    day1_late = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D1-LATE",
        completed_at=datetime(2026, 7, 1, 10, 0, 0),
    )
    day2_early = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D2-EARLY",
        completed_at=datetime(2026, 7, 2, 0, 0, 0),
    )
    day2_late = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="D2-LATE",
        completed_at=datetime(2026, 7, 2, 12, 0, 0),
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
    assert metric_scope.mode == "compatible_cohort"
    assert metric_scope.run_ids == (
        day1_early.id,
        day1_late.id,
        day2_early.id,
        day2_late.id,
    )
    assert metric_scope.anchor_run_id == day2_late.id
    assert failed_run.id not in metric_scope.run_ids
    assert other_version.id not in metric_scope.run_ids
    assert soft_deleted.id not in metric_scope.run_ids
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
    assert history_scope.mode == "compatible_cohort"
    assert history_scope.run_ids == (
        day1_early.id,
        day1_late.id,
        day2_early.id,
        day2_late.id,
    )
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
    assert provider_scope.mode == "compatible_cohort"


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
    assert from_start.mode == "compatible_cohort"
    assert from_start.run_ids == (mid.id, late.id)
    assert early.id not in from_start.run_ids

    until_end = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=None,
        end_at=datetime(2026, 7, 3, 23, 59, 59),
    )
    assert until_end.mode == "compatible_cohort"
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


def test_same_completed_at_includes_all_compatible_runs(db):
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
    assert scope.run_ids == (first.id, second.id)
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
    assert scope.answer_start_at == datetime(2026, 7, 8, 0, 0, tzinfo=timezone.utc)
    assert scope.answer_end_at == datetime(2026, 7, 8, 8, 0, tzinfo=timezone.utc)


def test_latest_run_without_bounds_picks_eligible_current_schema(db):
    project, prompt_set = _seed_project(db)
    eligible = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="ELIGIBLE",
        completed_at=datetime(2026, 7, 9, 10, 0, 0),
    )
    _add_run(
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
    assert scope.mode == "compatible_cohort"
    assert scope.run_ids == (eligible.id,)
    assert scope.anchor_run_id == eligible.id


def test_history_scope_without_time_still_compatible_cohort(db):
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
    assert scope.mode == "compatible_cohort"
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
        mode="compatible_cohort",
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
        excluded_in_progress_run_count=0,
        excluded_incompatible_run_count=1,
        excluded_integrity_failed_run_count=0,
    )
    payload = scope_payload(scope)
    assert payload == {
        "mode": "compatible_cohort",
        "anchor_run_id": 22,
        "run_ids": [11, 22],
        "run_count": 2,
        "start_at": datetime(2026, 7, 1, 0, 0, 0),
        "end_at": datetime(2026, 7, 2, 23, 59, 59),
        "timezone": "Asia/Shanghai",
        "prompt_set_version": "v1",
        "collection_source": "official",
        "excluded_in_progress_run_count": 0,
        "excluded_incompatible_run_count": 1,
        "excluded_integrity_failed_run_count": 0,
    }
    parsed = AnalysisDataScopeRead.model_validate(payload)
    assert parsed.run_count == 2
    assert parsed.mode == "compatible_cohort"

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


def test_selection_fingerprint_stable_across_resolution(db):
    project, prompt_set = _seed_project(db)
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="FP-A",
        completed_at=datetime(2026, 7, 13, 10, 0, 0),
        updated_at=datetime(2026, 7, 13, 11, 0, 0),
    )
    _add_run(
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
    first = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=start,
        end_at=end,
    )
    second = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=start,
        end_at=end,
    )
    assert first.selection_fingerprint
    assert first.selection_fingerprint == second.selection_fingerprint
    assert len(first.selection_fingerprint) == 64


def test_legacy_null_version_window_returns_empty_compatible_cohort(db):
    """读取回退单一化后：仅有 NULL fact_schema_version 的旧 Run 窗口返回空 cohort。"""
    project, prompt_set = _seed_project(db, name="legacy-only")
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="LEGACY-D1",
        completed_at=datetime(2026, 6, 1, 12, 0, 0),
        target_scope_version=None,
        fact_schema_version=None,
        normalization_version=None,
        metric_version=None,
        fact_integrity_status=None,
    )
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="LEGACY-D2",
        completed_at=datetime(2026, 6, 2, 12, 0, 0),
        target_scope_version=None,
        fact_schema_version=None,
        normalization_version=None,
        metric_version=None,
        fact_integrity_status=None,
    )
    db.commit()

    metric_scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=datetime(2026, 6, 1, 0, 0, 0),
        end_at=datetime(2026, 6, 2, 23, 59, 59),
    )
    assert metric_scope.mode == "compatible_cohort"
    assert metric_scope.run_ids == ()
    assert metric_scope.anchor_run_id is None

    history_scope = resolve_history_scope(
        db,
        project.id,
        start_at=datetime(2026, 6, 1, 0, 0, 0),
        end_at=datetime(2026, 6, 2, 23, 59, 59),
    )
    assert history_scope.mode == "compatible_cohort"
    assert history_scope.run_ids == ()


def test_legacy_only_window_returns_empty_cohort_even_with_new_schema_outside(db):
    """查询窗内仅有 legacy 时，即使项目别处有新 schema Run，也不回退旧表读取。"""
    project, prompt_set = _seed_project(db, name="mixed-window")
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="MIX-LEGACY-JUN",
        completed_at=datetime(2026, 6, 15, 12, 0, 0),
        target_scope_version=None,
        fact_schema_version=None,
        normalization_version=None,
        metric_version=None,
        fact_integrity_status=None,
    )
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="MIX-NEW-JUL",
        completed_at=datetime(2026, 7, 20, 12, 0, 0),
        fact_schema_version=1,
        fact_integrity_status="passed",
        metric_version=1,
        normalization_version=1,
        target_scope_version="tsv-v1",
    )
    db.commit()

    june_start = datetime(2026, 6, 1, 0, 0, 0)
    june_end = datetime(2026, 6, 30, 23, 59, 59)

    metric_scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=june_start,
        end_at=june_end,
    )
    assert metric_scope.mode == "compatible_cohort"
    assert metric_scope.run_ids == ()
    assert metric_scope.anchor_run_id is None

    history_scope = resolve_history_scope(
        db,
        project.id,
        start_at=june_start,
        end_at=june_end,
    )
    assert history_scope.mode == "compatible_cohort"
    assert history_scope.run_ids == ()


def test_scope_payload_exposes_excluded_incompatible_run_count(db):
    project, prompt_set = _seed_project(db, name="excl-payload")
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="EXCL-V2",
        completed_at=datetime(2026, 7, 1, 10, 0, 0),
        metric_version=2,
        prompt_set_version="v2",
    )
    keep = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="EXCL-V1",
        completed_at=datetime(2026, 7, 2, 10, 0, 0),
        metric_version=1,
        prompt_set_version="v1",
    )
    db.commit()

    scope = resolve_history_scope(
        db,
        project.id,
        start_at=datetime(2026, 7, 1, 0, 0, 0),
        end_at=datetime(2026, 7, 2, 23, 59, 59),
    )
    assert scope.run_ids == (keep.id,)
    assert scope.excluded_incompatible_run_count == 1
    payload = scope_payload(scope)
    assert payload["excluded_incompatible_run_count"] == 1
    assert payload["excluded_in_progress_run_count"] == 0
    assert payload["excluded_integrity_failed_run_count"] == 0
    parsed = AnalysisDataScopeRead.model_validate(payload)
    assert parsed.excluded_incompatible_run_count == 1

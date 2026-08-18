"""作品引用投影读路径 API 等价性测试。"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
)
from app.geo_monitoring.services.work_citation_projection import replace_run_projection
from tests.geo_monitoring.test_work_citation_tracking_api import (
    _create_project,
    _create_work,
    _enable_work_projection,
    _seed_citation_facts,
    _seed_works_citation_facts,
)


def _projection_settings(monkeypatch, *, read_enabled: bool):
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_CITATION_TRACKING_ENABLED", "true")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_READ_ENABLED", "true" if read_enabled else "false"
    )
    get_settings.cache_clear()


def _build_projection(session_factory, run_id: int) -> None:
    with session_factory() as db:
        replace_run_projection(db, run_id)
        # 标记 completed 状态，使投影水位为 completed
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one_or_none()
        if state is None:
            from app.geo_monitoring.models import MonitorProject

            run = db.get(MonitorRun, run_id)
            project = db.get(MonitorProject, run.project_id)
            state = WorkCitationProjectionState(
                project_id=project.id,
                run_id=run_id,
                status="completed",
                projection_version=1,
                source_fact_schema_version=run.fact_schema_version,
                project_timezone_snapshot=project.timezone,
                processed_at=datetime.now(),
            )
            db.add(state)
        else:
            state.status = "completed"
            state.processed_at = datetime.now()
        db.commit()


@pytest.fixture
def seeded_projection(client, session_factory, project_id):
    url = "https://example.com/projection-read"
    work = _create_work(client, project_id, url=url, title="投影读作品")
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _build_projection(session_factory, run_id)
    return {"work_id": work["id"], "run_id": run_id}


def _common_params():
    return {
        "start_at": "2026-08-01T00:00:00+08:00",
        "end_at": "2026-08-08T00:00:00+08:00",
    }


def _seed_run_state(
    session_factory,
    run_id: int,
    *,
    status: str = "completed",
    processed_at: datetime,
) -> None:
    """确定性 Run 级投影状态：processed_at 显式给定，保证水位可复现。"""
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        project = db.get(MonitorProject, run.project_id)
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one_or_none()
        if state is None:
            state = WorkCitationProjectionState(
                project_id=project.id,
                run_id=run_id,
                status=status,
                projection_version=1,
                source_fact_schema_version=run.fact_schema_version,
                project_timezone_snapshot=project.timezone,
                processed_at=processed_at,
            )
            db.add(state)
        else:
            state.status = status
            state.processed_at = processed_at
        db.commit()


def _seed_work_state(
    session_factory,
    *,
    project_id: int,
    work_id: int,
    status: str = "completed",
    requested_generation: int = 1,
    completed_generation: int = 1,
    operation: str = "rebuild",
    priority: int = 1,
    request_reason: str = "new_work",
    window_start_at: datetime = datetime(2026, 7, 17, 10, 0, 0),
    requested_at: datetime = datetime(2026, 8, 16, 10, 0, 0),
    completed_at: datetime | None = datetime(2026, 8, 16, 10, 5, 0),
    processed_at: datetime | None = None,
    projected_event_count: int = 0,
    coverage_start_at: datetime | None = datetime(2026, 7, 17, 10, 0, 0),
    error_code: str | None = None,
    dispatch_token: str | None = None,
) -> None:
    """播种/改写作品投影状态行：已存在（如 create_works 已建行）则原地更新，否则插入。"""
    with session_factory() as db:
        existing = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.project_id == project_id,
                WorkCitationWorkProjectionState.work_id == work_id,
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.operation = operation
            existing.request_reason = request_reason
            existing.priority = priority
            existing.status = status
            existing.requested_generation = requested_generation
            existing.completed_generation = completed_generation
            existing.window_start_at = window_start_at
            existing.requested_at = requested_at
            existing.dispatch_token = dispatch_token
            existing.projected_event_count = projected_event_count
            existing.coverage_start_at = coverage_start_at
            existing.processed_at = (
                processed_at if processed_at is not None else completed_at
            )
            existing.completed_at = completed_at
            existing.error_code = error_code
        else:
            db.add(
                WorkCitationWorkProjectionState(
                    project_id=project_id,
                    work_id=work_id,
                    operation=operation,
                    request_reason=request_reason,
                    priority=priority,
                    status=status,
                    requested_generation=requested_generation,
                    completed_generation=completed_generation,
                    window_start_at=window_start_at,
                    requested_at=requested_at,
                    projection_version=1,
                    dispatch_not_before=requested_at,
                    dispatch_token=dispatch_token,
                    projected_event_count=projected_event_count,
                    coverage_start_at=coverage_start_at,
                    processed_at=(
                        processed_at if processed_at is not None else completed_at
                    ),
                    completed_at=completed_at,
                    error_code=error_code,
                )
            )
        db.commit()


def _assert_projection_state_shape(projection: dict) -> None:
    assert set(projection) == {
        "status",
        "operation",
        "has_snapshot",
        "is_current",
        "is_complete",
        "window_start_at",
        "coverage_start_at",
        "coverage_through_at",
        "requested_at",
        "completed_at",
        "projected_event_count",
        "error_code",
    }


# ---------------------------------------------------------------- 状态映射矩阵


@pytest.mark.parametrize(
    (
        "state_status",
        "requested_generation",
        "completed_generation",
        "has_events",
        "expected_status",
        "expected_summary_count",
        "expected_is_current",
        "expected_is_complete",
        "expected_error_code",
    ),
    [
        ("pending", 1, 0, False, "processing", None, False, False, None),
        ("dispatched", 1, 0, False, "processing", None, False, False, None),
        ("running", 1, 0, False, "processing", None, False, False, None),
        ("pending", 2, 1, True, "stale", 2, False, True, None),
        ("dispatched", 2, 1, True, "stale", 2, False, True, None),
        ("running", 2, 1, True, "stale", 2, False, True, None),
        ("stale", 2, 1, True, "stale", 2, False, True, None),
        ("failed", 1, 0, False, "failed", None, False, False, "projection_actor_timeout"),
        ("failed", 2, 1, True, "failed_stale", 2, False, True, "projection_actor_timeout"),
        ("completed", 1, 1, True, "completed", 2, True, True, None),
    ],
)
def test_works_projection_status_mapping(
    client,
    session_factory,
    project_id,
    monkeypatch,
    state_status,
    requested_generation,
    completed_generation,
    has_events,
    expected_status,
    expected_summary_count,
    expected_is_current,
    expected_is_complete,
    expected_error_code,
):
    """设计 §13.1 状态矩阵：无快照→null summary；有旧快照→旧 summary+stale/failed_stale。"""
    url = f"https://example.com/status-{state_status}"
    work = _create_work(client, project_id, url=url)
    if has_events:
        _seed_citation_facts(
            session_factory, project_id=project_id, work_id=work["id"], url=url
        )
        with session_factory() as db:
            run = db.execute(
                select(MonitorRun).where(MonitorRun.project_id == project_id)
            ).scalars().first()
            run_id = run.id
        _replace_run_projection(session_factory, run_id)
        _seed_run_state(
            session_factory,
            run_id=run_id,
            processed_at=datetime(2026, 8, 7, 16, 0, 0),
        )
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        status=state_status,
        requested_generation=requested_generation,
        completed_generation=completed_generation,
        projected_event_count=2 if completed_generation else 0,
        error_code=expected_error_code,
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    projection = item["projection"]
    _assert_projection_state_shape(projection)
    assert projection["status"] == expected_status, projection
    assert projection["has_snapshot"] is (completed_generation > 0)
    assert projection["is_current"] is expected_is_current
    assert projection["is_complete"] is expected_is_complete
    assert projection["error_code"] == expected_error_code
    assert projection["operation"] == "rebuild"
    assert projection["window_start_at"] == "2026-07-17T10:00:00+00:00"
    assert projection["requested_at"] == "2026-08-16T10:00:00+00:00"
    if completed_generation:
        assert projection["coverage_start_at"] == "2026-07-17T10:00:00+00:00"
        assert projection["coverage_through_at"] == "2026-08-07T16:00:00+00:00"
        assert projection["completed_at"] == "2026-08-16T10:05:00+00:00"
        assert projection["projected_event_count"] == 2
        assert item["citation_summary"]["citation_count"] == expected_summary_count
    else:
        # 无快照：旧统计不得伪装为零，摘要为 null
        assert projection["coverage_start_at"] is None
        assert projection["coverage_through_at"] is None
        assert projection["completed_at"] is None
        assert projection["projected_event_count"] is None
        assert item["citation_summary"] is None


def _replace_run_projection(session_factory, run_id: int) -> None:
    """事件表落库（RED 阶段占位；GREEN 阶段直接调用 replace_run_projection）。"""
    with session_factory() as db:
        replace_run_projection(db, run_id)
        db.commit()


def test_works_projection_completed_zero_events_returns_real_zero(
    client, session_factory, project_id, monkeypatch
):
    """completed 且 event_count=0：返回真实零值摘要，而不是 null。"""
    work = _create_work(client, project_id, url="https://example.com/zero-events")
    _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    assert item["projection"]["status"] == "completed"
    assert item["projection"]["is_current"] is True
    assert item["projection"]["is_complete"] is True
    assert item["projection"]["projected_event_count"] == 0
    assert item["citation_summary"] is not None
    assert item["citation_summary"]["citation_count"] == 0
    assert item["citation_summary"]["citing_prompt_count"] == 0


# ---------------------------------------------------------------- 覆盖范围窗口


def test_works_projection_out_of_range_defaults_to_null_and_range_incomplete(
    client, session_factory, project_id, monkeypatch
):
    """查询起始早于 coverage_start_at：默认 citation_summary=null、is_complete=false。"""
    url = "https://example.com/coverage-out-of-range"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                "start_at": "2026-06-01T00:00:00+08:00",
                "end_at": "2026-08-08T00:00:00+08:00",
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    projection = item["projection"]
    # coverage_start_at 来自最近成功 Work 初始化（window_start_at 不替代它）
    assert projection["coverage_start_at"] == "2026-07-17T10:00:00+00:00"
    assert projection["coverage_through_at"] == "2026-08-07T16:00:00+00:00"
    assert projection["is_current"] is True
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    # 越界默认不返回部分统计，也不伪装为零
    assert item["citation_summary"] is None
    assert item["calculated_period"] is None


def test_works_projection_allow_partial_returns_clipped_period(
    client, session_factory, project_id, monkeypatch
):
    """allow_partial=true：返回实际 calculated_period 内的部分统计，不得标记完整。"""
    url = "https://example.com/coverage-partial"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                "start_at": "2026-06-01T00:00:00+08:00",
                "end_at": "2026-08-08T00:00:00+08:00",
                "allow_partial": "true",
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    projection = item["projection"]
    assert projection["status"] == "completed"
    assert projection["is_current"] is True
    # 部分统计不得标记完整
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    # 部分统计按可信覆盖裁剪：事件 business_at=08-06 12:00Z 落入裁剪区间
    assert item["citation_summary"]["citation_count"] == 2
    assert item["calculated_period"] == {
        "start_at": "2026-07-17T10:00:00+00:00",
        "end_at": "2026-08-07T16:00:00+00:00",
    }


def test_works_projection_allow_partial_zero_overlap_before_coverage_returns_null(
    client, session_factory, project_id, monkeypatch
):
    """allow_partial=true 但查询完全在覆盖开始前：零重叠不得回退完整区间统计。"""
    url = "https://example.com/coverage-zero-before"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        projected_event_count=2,
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                "start_at": "2026-06-01T00:00:00+08:00",
                "end_at": "2026-06-30T00:00:00+08:00",
                "allow_partial": "true",
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    projection = item["projection"]
    assert projection["status"] == "completed"
    assert projection["has_snapshot"] is True
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    # 零重叠：不返回覆盖前的伪零统计，也不返回未投影计数
    assert item["citation_summary"] is None
    assert item.get("calculated_period") is None


def test_works_projection_allow_partial_zero_overlap_after_coverage_returns_null(
    client, session_factory, project_id, monkeypatch
):
    """allow_partial=true 但查询完全在覆盖截止后：同样返回 null 而非完整区间统计。"""
    url = "https://example.com/coverage-zero-after"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        projected_event_count=2,
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                "start_at": "2026-08-17T00:00:00+08:00",
                "end_at": "2026-08-30T00:00:00+08:00",
                "allow_partial": "true",
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    projection = item["projection"]
    assert projection["status"] == "completed"
    assert projection["has_snapshot"] is True
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    # 零重叠（查询完全在覆盖截止后）：不返回未投影计数
    assert item["citation_summary"] is None
    assert item.get("calculated_period") is None


def test_works_projection_coverage_through_stops_before_unfinished_run(
    client, session_factory, project_id, monkeypatch
):
    """coverage_through_at 在首个未完成/非当前 Run 前停止；查询越界视为不完整。"""
    url = "https://example.com/coverage-run2"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        _replace_run_projection(session_factory, run1.id)
        # 第二个可发布 Run：完成于 08-07 12:00 UTC，但 Run 级投影尚未完成
        run2 = MonitorRun(
            run_no="WORK-CITATION-RUN-2",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version=run1.prompt_set_version,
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
            completed_at=datetime(2026, 8, 7, 12, 0, 0),
            finished_at=datetime(2026, 8, 7, 12, 0, 0),
        )
        db.add(run2)
        db.flush()
        project = db.get(MonitorProject, project_id)
        db.add(
            WorkCitationProjectionState(
                project_id=project_id,
                run_id=run2.id,
                status="pending",
                projection_version=1,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                project_timezone_snapshot=project.timezone,
                processed_at=None,
            )
        )
        db.commit()
        run1_id = run1.id
    _seed_run_state(
        session_factory,
        run_id=run1_id,
        processed_at=datetime(2026, 8, 6, 12, 30, 0),
    )
    _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    item = response["data"]["items"][0]
    projection = item["projection"]
    # 水位停在首个未完成 Run 前：run1 processed_at=08-06 12:30Z，而非 run2 完成时间
    assert projection["coverage_through_at"] == "2026-08-06T12:30:00+00:00"
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    assert item["citation_summary"] is None


# ---------------------------------------------------------------- 批量读取防 N+1


def test_works_list_batch_reads_states_and_watermark_without_n_plus_1(
    client, session_factory, project_id, monkeypatch
):
    """列表页一次查询当前页 WorkState 与项目连续 Run 水位，禁止 N+1。"""
    url_a = "https://example.com/nplus1-a"
    url_b = "https://example.com/nplus1-b"
    work_a = _create_work(client, project_id, url=url_a)
    work_b = _create_work(client, project_id, url=url_b)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work_a["id"], url=url_a
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(session_factory, project_id=project_id, work_id=work_a["id"])
    _seed_work_state(session_factory, project_id=project_id, work_id=work_b["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    executed: list[str] = []
    engine = session_factory().get_bind()

    def _capture(conn, cursor, statement, parameters, context, executemany) -> None:
        executed.append(statement)

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    assert len(response["data"]["items"]) == 2
    assert all(
        item["projection"]["status"] == "completed"
        for item in response["data"]["items"]
    )
    work_state_selects = [
        statement
        for statement in executed
        if "geo_work_citation_work_projection_state" in statement
        and statement.strip().upper().startswith("SELECT")
    ]
    run_state_selects = [
        statement
        for statement in executed
        if "geo_work_citation_projection_state" in statement
        and "geo_work_citation_work_projection_state" not in statement
        and statement.strip().upper().startswith("SELECT")
    ]
    assert len(work_state_selects) == 1, work_state_selects
    assert len(run_state_selects) == 1, run_state_selects


# ---------------------------------------------------------------- 证据分页携带覆盖


def test_evidence_page_carries_projection_coverage(
    client, session_factory, project_id, monkeypatch
):
    """证据分页保持精确事实行，但响应同样携带 coverage 状态。"""
    url = "https://example.com/evidence-coverage"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        projected_event_count=2,
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/citations",
            params={**_common_params(), "page": 1, "page_size": 10},
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    projection = response["data"]["projection"]
    _assert_projection_state_shape(projection)
    assert projection["status"] == "completed"
    assert projection["is_complete"] is True
    assert projection["has_snapshot"] is True
    assert projection["projected_event_count"] == 2
    # 证据行不被覆盖状态裁剪，保持精确事实行
    assert len(response["data"]["items"]) == 2


# ---------------------------------------------------------------- 幂等重试


def test_retry_route_exposed_on_both_prefixes(client):
    paths = client.get("/openapi.json").json()["paths"]
    path = (
        "/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
        "{work_id}/projection/retry"
    )
    assert "post" in paths[path]
    v1_path = (
        "/api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/"
        "{work_id}/projection/retry"
    )
    assert "post" in paths[v1_path]


def test_retry_creates_manual_retry_priority2_locks_work_and_kicks_after_commit(
    client, session_factory, project_id, monkeypatch
):
    """重试：先锁作品行→更高代 manual_retry(P2)→提交后 kick；响应为 WorkProjectionRead。"""
    from datetime import timedelta

    from freezegun import freeze_time

    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        dispatch_available_projection_tasks,
    )

    _enable_work_projection(monkeypatch)
    frozen = datetime(2026, 8, 16, 6, 0, 0, tzinfo=timezone.utc)
    with freeze_time("2026-08-16T06:00:00+00:00"):
        created = _create_work(
            client,
            project_id,
            url="https://example.com/retry-1",
            title="手动重试作品",
        )
        work_id = created["id"]

        order: list[str] = []
        locked: list[bool] = []
        kicks: list[bool] = []

        def _record_kick() -> None:
            kicks.append(True)
            order.append("kick")

        monkeypatch.setattr(
            "app.geo_monitoring.services.work_citation_projection_dispatch."
            "kick_work_citation_projection_dispatch",
            _record_kick,
        )

        def _capture_row_lock(orm_state) -> None:
            if getattr(orm_state.statement, "_for_update_arg", None) is not None:
                locked.append(True)

        def _after_commit(_session) -> None:
            order.append("commit")

        event.listen(Session, "do_orm_execute", _capture_row_lock)
        event.listen(Session, "after_commit", _after_commit)
        try:
            response = client.post(
                f"/api/geo-monitoring/projects/{project_id}/citation-tracking/"
                f"works/{work_id}/projection/retry"
            )
        finally:
            event.remove(Session, "do_orm_execute", _capture_row_lock)
            event.remove(Session, "after_commit", _after_commit)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["code"] == 0, body
        projection = body["data"]
        _assert_projection_state_shape(projection)
        assert projection["status"] == "processing"
        assert projection["operation"] == "rebuild"
        assert projection["has_snapshot"] is False
        assert projection["is_current"] is False
        assert projection["is_complete"] is False
        assert projection["error_code"] is None
        assert projection["coverage_start_at"] is None
        assert projection["coverage_through_at"] is None
        assert projection["projected_event_count"] is None

        # 先 FOR UPDATE 锁作品行，提交后才补位
        assert locked, "retry_work_projection 必须先 SELECT ... FOR UPDATE 锁定作品行"
        assert order == ["commit", "kick"], order
        assert len(kicks) == 1

        with session_factory() as db:
            state = db.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id == work_id
                )
            ).scalar_one()
            assert state.requested_generation == 2
            assert state.request_reason == "manual_retry"
            assert state.priority == 2
            assert state.status == "pending"
            assert state.dispatch_token is None

        # 即使即时 kick 失败，新一代仍由 Dispatcher 以 generation + token 投递
        sent: list[tuple[int, int, str]] = []

        def work_sender(claimed_work_id: int, generation: int, token: str) -> None:
            sent.append((claimed_work_id, generation, token))

        claimed = dispatch_available_projection_tasks(
            session_factory,
            run_sender=lambda *args: None,
            work_sender=work_sender,
            now=frozen + timedelta(seconds=1),
        )
    assert claimed == 1
    assert sent == [(work_id, 2, sent[0][2])]


def test_retry_while_running_merges_higher_generation(
    client, session_factory, project_id, monkeypatch
):
    """运行中重复调用只合并为更高一代请求，不创建第二行、不启动第二个有效 Actor。"""
    from freezegun import freeze_time

    _enable_work_projection(monkeypatch)
    with freeze_time("2026-08-16T06:00:00+00:00"):
        created = _create_work(
            client,
            project_id,
            url="https://example.com/retry-running",
            title="运行中重试作品",
        )
        work_id = created["id"]
        # 模拟新一代已派发运行中且带旧快照
        _seed_work_state(
            session_factory,
            project_id=project_id,
            work_id=work_id,
            status="running",
            requested_generation=2,
            completed_generation=1,
            projected_event_count=2,
            dispatch_token="tok-inflight",
        )

        kicks: list[str] = []

        def _record_kick() -> None:
            kicks.append("kick")

        monkeypatch.setattr(
            "app.geo_monitoring.services.work_citation_projection_dispatch."
            "kick_work_citation_projection_dispatch",
            _record_kick,
        )

        for _ in range(2):
            response = client.post(
                f"/api/geo-monitoring/projects/{project_id}/citation-tracking/"
                f"works/{work_id}/projection/retry"
            )
            assert response.status_code == 200, response.text
            assert response.json()["data"]["status"] == "stale"
            assert response.json()["data"]["has_snapshot"] is True

        with session_factory() as db:
            rows = db.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id == work_id
                )
            ).scalars().all()
            assert len(rows) == 1
            state = rows[0]
            assert state.requested_generation == 4
            assert state.request_reason == "manual_retry"
            assert state.priority == 2
            assert state.status == "stale"
            # 旧代 token 清空，旧 Actor 的完成/失败 CAS 必然失效
            assert state.dispatch_token is None
        assert len(kicks) == 2


def test_retry_rejects_work_from_another_project_and_tenant(
    auth_enabled_client, session_factory, monkeypatch
):
    """重试同样执行项目/租户边界校验：跨项目与跨租户均 40400。"""
    _enable_work_projection(monkeypatch)
    headers = {"Authorization": "Bearer tenant-a-token"}
    tenant_project_id = _create_project(
        session_factory, name="重试隔离项目", tenant_id=100
    )
    work = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{tenant_project_id}"
        "/citation-tracking/works/batch",
        headers=headers,
        json={
            "items": [
                {
                    "title": "跨项目重试作品",
                    "url": "https://example.com/retry-cross-project",
                }
            ]
        },
    ).json()["data"]["items"][0]

    other_project_id = _create_project(
        session_factory, name="重试其他租户项目", tenant_id=200
    )
    forbidden = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{other_project_id}"
        f"/citation-tracking/works/{work['id']}/projection/retry",
        headers=headers,
    ).json()
    assert forbidden["code"] == 40400

    denied = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{tenant_project_id}/citation-tracking/works/"
        f"{work['id']}/projection/retry",
        headers={"Authorization": "Bearer tenant-b-token"},
    ).json()
    assert denied["code"] == 40400


def test_retry_returns_40400_when_projection_disabled(
    client, session_factory, project_id, monkeypatch
):
    work = _create_work(client, project_id, url="https://example.com/retry-disabled")
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
        f"{work['id']}/projection/retry"
    ).json()
    assert response["code"] == 40400


def test_summary_projection_read_matches_realtime(
    client, session_factory, project_id, monkeypatch
):
    url = "https://example.com/projection-summary"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    # 实时读路径期望值（开关关闭）
    realtime = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        params=_common_params(),
    ).json()
    assert realtime["code"] == 0

    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        projected = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert projected["code"] == 0, projected
    assert projected["data"]["overview"]["citation_count"] == realtime["data"][
        "overview"
    ]["citation_count"]
    assert projected["data"]["overview"]["cited_work_count"] == realtime["data"][
        "overview"
    ]["cited_work_count"]
    assert projected["data"]["overview"]["citing_prompt_count"] == realtime["data"][
        "overview"
    ]["citing_prompt_count"]
    assert projected["data"]["overview"]["tracked_work_count"] == realtime["data"][
        "overview"
    ]["tracked_work_count"]
    # 投影读路径新增投影水位字段
    assert "projection_status" in projected["data"]["data_scope"]


def test_summary_without_projection_read_preserves_legacy_shape(
    client, session_factory, project_id, monkeypatch
):
    url = "https://example.com/projection-off"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )

    _projection_settings(monkeypatch, read_enabled=False)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0
    # 开关关闭时投影水位字段为 null，数值仍走旧实时路径
    assert response["data"]["data_scope"]["projection_status"] is None
    assert response["data"]["overview"]["citation_count"] == 2


def test_works_projection_read_matches_realtime(
    client, session_factory, project_id, monkeypatch
):
    url = "https://example.com/projection-works"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    realtime = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params=_common_params(),
    ).json()
    assert realtime["data"]["items"][0]["citation_summary"]["citation_count"] == 2

    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        db.commit()
    _seed_run_state(
        session_factory,
        run_id=run.id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        projected = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert projected["code"] == 0
    item = projected["data"]["items"][0]
    assert item["citation_summary"]["citation_count"] == 2
    assert item["citation_summary"]["citing_prompt_count"] == 2
    # 作品级投影对象与 Run 水位共同标记当前完整
    assert item["projection"]["status"] == "completed"
    assert item["projection"]["is_current"] is True
    assert item["projection"]["is_complete"] is True


def test_works_sort_by_last_cited_at_and_citation_count_matches_realtime(
    client, session_factory, project_id, monkeypatch
) -> None:
    work_a = _create_work(
        client, project_id, url="https://example.com/sort/a", title="作品甲"
    )
    work_b = _create_work(
        client, project_id, url="https://example.com/sort/b", title="作品乙"
    )
    work_c = _create_work(
        client, project_id, url="https://example.com/sort/c", title="未引用作品丙"
    )
    _seed_works_citation_facts(
        session_factory,
        project_id=project_id,
        works=[
            {
                "work_id": work_a["id"],
                "url": "https://example.com/sort/a",
                "collected_times": [
                    datetime(2026, 8, 5, 9, 30, 0),
                    datetime(2026, 8, 6, 10, 15, 0),
                ],
            },
            {
                "work_id": work_b["id"],
                "url": "https://example.com/sort/b",
                "collected_times": [datetime(2026, 8, 6, 11, 0, 0)],
            },
        ],
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    with session_factory() as db:
        replace_run_projection(db, run_id)
        db.commit()
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    for work in (work_a, work_b):
        _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        last_cited = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                **_common_params(),
                "sort_by": "last_cited_at",
                "sort_order": "desc",
                "page_size": 10,
            },
        ).json()
        by_count = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                **_common_params(),
                "sort_by": "citation_count",
                "sort_order": "desc",
                "page_size": 10,
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert last_cited["code"] == 0, last_cited
    assert [item["id"] for item in last_cited["data"]["items"]] == [
        work_b["id"],
        work_a["id"],
        work_c["id"],
    ]
    assert by_count["code"] == 0, by_count
    assert [item["id"] for item in by_count["data"]["items"]] == [
        work_a["id"],
        work_b["id"],
        work_c["id"],
    ]


def test_evidence_projection_read_exposes_dual_time_semantics(
    client, session_factory, project_id, monkeypatch
):
    from app.geo_monitoring.observation_models import Observation

    url = "https://example.com/projection-evidence"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    # 将第一条 Observation 的 collected_at 设为晚于 Run 完成时间，模拟补录晚到
    with session_factory() as db:
        observations = list(
            db.execute(select(Observation)).scalars()
        )
        observations[0].collected_at = datetime(2026, 8, 13, 10, 0, 0)
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
        db.commit()

    with session_factory() as db:
        replace_run_projection(db, run_id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        evidence = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/citations",
            params={**_common_params(), "page": 1, "page_size": 10},
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert evidence["code"] == 0, evidence
    late_item = next(
        item for item in evidence["data"]["items"]
        if item["source_collected_at"] and item["source_collected_at"].startswith("2026-08-13")
    )
    # business_at 仍来自 Run 完成时间（2026-08-06），source_collected_at 为补录时间
    assert late_item["monitoring_at"].startswith("2026-08-06")
    assert late_item["is_late_arrival"] is True
    # 兼容字段 collected_at 仍表示 Observation 实际到达时间
    assert late_item["collected_at"] == late_item["source_collected_at"]


def test_export_projection_read_uses_monitoring_at(
    client, session_factory, project_id, monkeypatch
):
    url = "https://example.com/projection-export"
    work = _create_work(client, project_id, url=url, title="投影导出作品")
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
            params=_common_params(),
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response.status_code == 200
    import openpyxl
    from io import BytesIO

    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=True)
    details = list(workbook["引用明细"].iter_rows(values_only=True))
    header = {name: index for index, name in enumerate(details[0])}
    # 引用时间列改为监测业务时间；新增数据到达时间与是否晚到列
    assert "数据到达时间" in header
    assert "是否晚到" in header
    assert details[1][header["引用时间"]].startswith("2026-08-06")


def test_trend_route_exposed_on_both_prefixes(client):
    paths = client.get("/openapi.json").json()["paths"]
    base = "/api/geo-monitoring/projects/{project_id}/citation-tracking"
    trend = f"{base}/works/{{work_id}}/trend"
    assert "get" in paths[trend]
    # 兼容前缀同样注册（v1 前缀共用同一 router）
    v1_trend = "/api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/trend"
    assert "get" in paths[v1_trend]


def test_trend_zero_fill_and_prompt_dedup(
    client, session_factory, project_id, monkeypatch
):
    url = "https://example.com/projection-trend"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        from app.geo_monitoring.models import MonitorProject, WorkCitationProjectionState

        project = db.get(MonitorProject, project_id)
        db.add(
            WorkCitationProjectionState(
                project_id=project_id,
                run_id=run.id,
                status="completed",
                projection_version=1,
                source_fact_schema_version=run.fact_schema_version,
                project_timezone_snapshot=project.timezone,
                processed_at=datetime.now(),
            )
        )
        db.commit()
    _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    data = response["data"]
    assert data["work_id"] == work["id"]
    assert data["timezone"] == "Asia/Shanghai"
    assert len(data["items"]) == 7  # 8/1 .. 8/7
    # 两个 Observation 各命中同一作品，同一天 citation_count=2
    cited = [item for item in data["items"] if item["citation_count"] > 0]
    assert len(cited) == 1
    assert cited[0]["citation_count"] == 2
    # 两个不同 Prompt 命中，去重 Prompt 数=2
    assert cited[0]["citing_prompt_count"] == 2
    # 零值日期补齐
    zero = [item for item in data["items"] if item["citation_count"] == 0]
    assert len(zero) == 6
    # 趋势投影对象为作品级投影读状态（覆盖 Run 水位）
    assert data["projection"]["status"] == "completed"
    assert data["projection"]["is_current"] is True
    assert data["projection"]["is_complete"] is True
    assert data["projection"]["has_snapshot"] is True


def test_trend_returns_40400_when_read_disabled(
    client, session_factory, project_id, monkeypatch
):
    url = "https://example.com/projection-trend-off"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )

    _projection_settings(monkeypatch, read_enabled=False)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 40400


def test_trend_hour_boundary_uses_precise_event_time(
    client, session_factory, project_id, monkeypatch
):
    """P1 回归：任意小时边界必须按 business_at 精确计算，不截断成整自然日。"""
    url = "https://example.com/projection-trend-hour"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        # 事件 business_at=2026-08-06 12:00 UTC（Run completed_at 12:00 UTC）。
        # 边界设为 08-06 13:00 UTC 之后：不应命中该事件。
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend",
            params={
                "start_at": "2026-08-06T13:00:00+00:00",
                "end_at": "2026-08-07T00:00:00+00:00",
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    assert all(item["citation_count"] == 0 for item in response["data"]["items"])


def test_trend_defaults_to_last_7_days(client, session_factory, project_id, monkeypatch):
    url = "https://example.com/projection-trend-default"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend"
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    assert len(response["data"]["items"]) == 7


def test_summary_excludes_soft_deleted_work_before_purge(
    client, session_factory, project_id, monkeypatch
):
    """P1-3 回归：作品软删除到异步 purge 完成前，概览不再计入其残留事件。"""
    url = "https://example.com/projection-soft-deleted"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        db.commit()

    # 软删除作品（不触发异步 purge）
    with session_factory() as db:
        from app.geo_monitoring.models import TrackedWork

        stored = db.get(TrackedWork, work["id"])
        stored.is_deleted = True
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    assert response["data"]["overview"]["citation_count"] == 0
    assert response["data"]["overview"]["cited_work_count"] == 0


def test_watermark_flags_stale_when_integrity_downgraded(
    client, session_factory, project_id, monkeypatch
):
    """P1-3 回归：完整性审计降级 Run 后，水位必须返回 stale 且 has_stale_projection=true。"""
    url = "https://example.com/projection-stale-watermark"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        from app.geo_monitoring.models import MonitorProject, WorkCitationProjectionState

        project = db.get(MonitorProject, project_id)
        db.add(
            WorkCitationProjectionState(
                project_id=project_id,
                run_id=run.id,
                status="completed",
                projection_version=1,
                source_fact_schema_version=run.fact_schema_version,
                project_timezone_snapshot=project.timezone,
                processed_at=datetime.now(),
            )
        )
        db.commit()
        run_id = run.id

    # 完整性审计把 Run 降级为 failed，并标记投影 stale
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.fact_integrity_status = "failed"
        from app.geo_monitoring.services.work_citation_projection import (
            mark_run_projection_stale,
        )

        mark_run_projection_stale(db, run_id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    scope = response["data"]["data_scope"]
    assert scope["projection_status"] == "stale"
    assert scope["has_stale_projection"] is True


def test_export_evidence_isolated_by_work_when_observation_hits_two_works(
    client, session_factory, project_id, monkeypatch
):
    """P1-4 回归：一条回答命中两件作品时，导出明细不得互相串 URL/标题/证据。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import Observation, ObservationCitation
    from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
    from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias

    url_a = "https://example.com/export-a"
    url_b = "https://example.com/export-b"
    work_a = _create_work(client, project_id, url=url_a, title="作品A")
    # 先用 work_a 建立 run + prompt + observation + citation 事实
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work_a["id"], url=url_a
    )
    work_b = _create_work(client, project_id, url=url_b, title="作品B")

    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        observation = db.execute(
            select(Observation).where(Observation.run_id == run.id).order_by(Observation.id)
        ).scalars().first()
        key_b = build_citation_url_match_key(url_b)
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=99,
                url=url_b,
                normalized_url=key_b.normalized_url,
                url_match_version=key_b.version,
                url_match_hash=key_b.sha256,
                is_citation=True,
            )
        )
        db.commit()
        replace_run_projection(db, run.id)
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
            params=_common_params(),
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    import openpyxl
    from io import BytesIO

    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=True)
    details = list(workbook["引用明细"].iter_rows(values_only=True))
    header = {name: index for index, name in enumerate(details[0])}
    # 每个事件行只有一件作品，证据必须只属于该作品（不串另一作品的 URL）
    for row in details[1:]:
        work_title = row[header["作品标题"]]
        urls = (row[header["命中引用链接"]] or "").split("\n")
        assert work_title in ("作品A", "作品B")
        expected_suffix = "export-a" if work_title == "作品A" else "export-b"
        assert urls and all(url.endswith(expected_suffix) for url in urls)


def test_watermark_flags_stale_on_old_projection_version(
    client, session_factory, project_id, monkeypatch
):
    """P1 回归：completed 状态但 projection_version 过期必须标 stale。"""
    url = "https://example.com/projection-old-version"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        replace_run_projection(db, run.id)
        from app.geo_monitoring.models import MonitorProject, WorkCitationProjectionState

        project = db.get(MonitorProject, project_id)
        db.add(
            WorkCitationProjectionState(
                project_id=project_id,
                run_id=run.id,
                status="completed",
                projection_version=99,  # 过期算法版本
                source_fact_schema_version=run.fact_schema_version,
                project_timezone_snapshot=project.timezone,
                processed_at=datetime.now(),
            )
        )
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert response["code"] == 0, response
    assert response["data"]["data_scope"]["projection_status"] == "stale"
    assert response["data"]["data_scope"]["has_stale_projection"] is True

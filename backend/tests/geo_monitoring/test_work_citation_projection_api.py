"""作品引用投影读路径 API 等价性测试。"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    TrackedWork,
    WorkCitationEvent,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
)
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
    replace_run_projection,
)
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


def _common_params():
    return {
        "start_at": "2026-08-01T00:00:00+08:00",
        "end_at": "2026-08-08T00:00:00+08:00",
    }


def _partial_range_params():
    """请求起始早于作品覆盖、结束晚于连续投影水位：构造 partial 共享范围。"""
    return {
        "start_at": "2026-06-01T00:00:00+08:00",
        "end_at": "2026-08-17T00:00:00+08:00",
    }


def _all_work_pages(client, project_id: int, params: dict, page_size: int) -> list[dict]:
    """循环取回 works 全部分页，证明跨接口不变量不只对首页成立。"""
    items: list[dict] = []
    page = 1
    while True:
        body = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={**params, "page": page, "page_size": page_size},
        ).json()
        assert body["code"] == 0, body
        data = body["data"]
        items.extend(data["items"])
        if page * page_size >= data["total"]:
            break
        page += 1
    return items


def _seed_completed_watermark(
    session_factory,
    project_id: int,
    *,
    work_ids: list[int],
    processed_at: datetime = datetime(2026, 8, 7, 16, 0, 0),
    pending_after: bool = False,
) -> None:
    """事件落库 + 项目连续 Run 水位（processed_at）+ 作品 completed 状态。"""
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    _replace_run_projection(session_factory, run_id)
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=processed_at,
    )
    for work_id in work_ids:
        _seed_work_state(session_factory, project_id=project_id, work_id=work_id)
    if pending_after:
        _seed_second_run_with_state(session_factory, project_id, status="pending")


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
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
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
    coverage_through_at: datetime | None = datetime(2026, 8, 16, 10, 0, 0),
    projection_version: int | None = None,
    completed_projection_version: int | None = None,
    error_code: str | None = None,
    dispatch_token: str | None = None,
) -> None:
    if projection_version is None:
        projection_version = CURRENT_WORK_CITATION_PROJECTION_VERSION
    if completed_projection_version is None:
        completed_projection_version = CURRENT_WORK_CITATION_PROJECTION_VERSION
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
            existing.coverage_through_at = coverage_through_at
            existing.projection_version = projection_version
            existing.completed_projection_version = completed_projection_version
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
                    projection_version=projection_version,
                    dispatch_not_before=requested_at,
                    dispatch_token=dispatch_token,
                    projected_event_count=projected_event_count,
                    coverage_start_at=coverage_start_at,
                    coverage_through_at=coverage_through_at,
                    completed_projection_version=completed_projection_version,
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
        ("pending", 1, 0, False, "processing", 0, False, False, None),
        ("dispatched", 1, 0, False, "processing", 0, False, False, None),
        ("running", 1, 0, False, "processing", 0, False, False, None),
        ("pending", 2, 1, True, "stale", 2, False, True, None),
        ("dispatched", 2, 1, True, "stale", 2, False, True, None),
        ("running", 2, 1, True, "stale", 2, False, True, None),
        ("stale", 2, 1, True, "stale", 2, False, True, None),
        ("failed", 1, 0, False, "failed", 0, False, False, "projection_actor_timeout"),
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
    """设计 §6.2 状态矩阵：投影状态只作行级诊断；无快照时共享范围内仍返回真实 0 对象。"""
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
        # 无快照：投影状态为 processing/failed 诊断提示，统计仍按共享范围返回真实 0
        assert projection["coverage_start_at"] is None
        assert projection["coverage_through_at"] is None
        assert projection["completed_at"] is None
        assert projection["projected_event_count"] is None
        assert item["citation_summary"] is not None
        assert item["citation_summary"]["citation_count"] == expected_summary_count
        assert item["citation_summary"]["citing_prompt_count"] == 0


def test_version_upgrade_request_does_not_relabel_old_snapshot(
    client, session_factory, project_id, monkeypatch
):
    """新请求只更新请求版本；旧成功快照必须保持 stale，不得宣称为新口径完成。"""
    work = _create_work(client, project_id, url="https://example.com/old-snapshot")
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        status="pending",
        requested_generation=2,
        completed_generation=1,
        projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
        completed_projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION - 1,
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

    projection = response["data"]["items"][0]["projection"]
    assert projection["has_snapshot"] is True
    assert projection["status"] == "stale"
    assert projection["is_current"] is False
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"


def test_coverage_uses_scanned_end_not_finished_time(
    client, session_factory, project_id, monkeypatch
):
    """覆盖上界取成功扫描冻结上界，不能用 completed_at（处理完成时间）冒充。"""
    work = _create_work(client, project_id, url="https://example.com/scanned-end")
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"],
        url="https://example.com/scanned-end",
    )
    with session_factory() as db:
        run_id = db.scalar(select(MonitorRun.id).where(MonitorRun.project_id == project_id))
    _seed_run_state(session_factory, run_id=run_id, status="pending", processed_at=None)
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        coverage_through_at=datetime(2026, 8, 1, 0, 0, 0),
        completed_at=datetime(2026, 8, 16, 10, 5, 0),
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

    projection = response["data"]["items"][0]["projection"]
    assert projection["coverage_through_at"] == "2026-08-01T00:00:00+00:00"
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"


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


def test_works_out_of_range_shared_partial_scope_reconciles_across_pages(
    client, session_factory, project_id, monkeypatch
):
    """请求起始早于作品覆盖、水位在请求结束前：summary 与 works 返回同一 partial 共享范围，
    作品 citation_summary 保持对象且全分页与概览可对账（旧实现把列表项改为 null）。"""
    created = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": f"范围外作品 {index}",
                    "url": f"https://example.com/coverage-out-of-range-{index}",
                }
                for index in range(12)
            ]
        },
    ).json()
    assert created["code"] == 0, created
    works = created["data"]["items"]
    work_a = works[0]
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work_a["id"],
        url="https://example.com/coverage-out-of-range-0",
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"] for work in works],
        pending_after=True,
    )
    with session_factory() as db:
        for work in works:
            # 加入追踪在引用水位之后，但在请求区间内，期间作品数仍须包含。
            db.get(TrackedWork, work["id"]).created_at = datetime(
                2026, 8, 10, tzinfo=timezone.utc
            )
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_partial_range_params(),
        ).json()
        works_first_page = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={**_partial_range_params(), "page": 1, "page_size": 10},
        ).json()
        pages = _all_work_pages(
            client, project_id, _partial_range_params(), page_size=10
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert summary["code"] == 0, summary
    assert works_first_page["code"] == 0, works_first_page
    assert len(pages) == 12
    summary_scope = summary["data"]["query_scope"]
    works_scope = works_first_page["data"]["query_scope"]
    # 作品级覆盖诊断保留（coverage_* 仍是行级提示），但不再裁剪共享统计
    projection = next(
        item["projection"] for item in pages if item["id"] == work_a["id"]
    )
    assert projection["coverage_start_at"] == "2026-07-17T10:00:00+00:00"
    assert projection["coverage_through_at"] == "2026-08-07T16:00:00+00:00"
    assert projection["is_current"] is False
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    assert summary_scope["status"] == "partial"
    assert summary["data"]["overview"]["period_tracked_work_count"] == 12
    assert works_scope["status"] == "partial"
    assert summary_scope["calculated_period"] == works_scope["calculated_period"]
    assert works_scope["calculated_through"] == "2026-08-07T16:00:00+00:00"
    assert summary["data"]["overview"]["citation_count"] == 2
    # 每页返回同一范围对象；作品统计不因覆盖诊断被改写为 null
    for item in pages:
        assert item["citation_summary"] is not None
        assert item["calculated_period"] == works_scope["calculated_period"]
    assert sum(item["citation_summary"]["citation_count"] for item in pages) == summary[
        "data"
    ]["overview"]["citation_count"]


def test_shared_scope_complete_when_watermark_covers_request_end(
    client, session_factory, project_id, monkeypatch
):
    """水位覆盖请求结束点：summary 与 works 均 status=complete、calculated_period 等于请求区间，
    概览与全分页列表引用数可对账。"""
    url = "https://example.com/complete-scope"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert summary["code"] == 0, summary
    assert works["code"] == 0, works
    summary_scope = summary["data"]["query_scope"]
    works_scope = works["data"]["query_scope"]
    assert summary_scope["status"] == "complete"
    assert summary_scope["is_complete"] is True
    assert summary_scope["reason"] is None
    assert summary_scope["calculated_period"] == summary_scope["requested_period"]
    assert works_scope == summary_scope
    assert summary["data"]["overview"]["citation_count"] == 2
    assert summary["data"]["overview"]["citation_count"] == sum(
        item["citation_summary"]["citation_count"]
        for item in works["data"]["items"]
    )


def test_shared_scope_unavailable_without_watermark_nulls_range_stats(
    client, session_factory, project_id, monkeypatch
):
    """无连续投影水位：summary 与 works 一致声明 unavailable；范围统计统一为 null，
    库存 total 仍为整数，不伪造零值。"""
    url = "https://example.com/unavailable-scope"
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
        status="pending",
        processed_at=None,
    )
    with session_factory() as db:
        db.get(TrackedWork, work["id"]).created_at = datetime(
            2026, 8, 2, tzinfo=timezone.utc
        )
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert summary["code"] == 0, summary
    assert works["code"] == 0, works
    for body in (summary, works):
        scope = body["data"]["query_scope"]
        assert scope["status"] == "unavailable"
        assert scope["is_complete"] is False
        assert scope["calculated_period"] is None
        assert scope["reason"] == "projection_unavailable"
    overview = summary["data"]["overview"]
    assert overview["tracked_work_count"] == 1
    assert overview["period_tracked_work_count"] == 1
    assert overview["cited_work_count"] is None
    assert overview["citation_count"] is None
    assert overview["citing_prompt_count"] is None
    source = summary["data"]["source_performance"][0]
    assert source["published_work_count"] == 1
    assert source["cited_work_count"] is None
    assert source["citation_count"] is None
    assert works["data"]["total"] == 1
    assert isinstance(works["data"]["total"], int)
    assert works["data"]["items"][0]["citation_summary"] is None


def test_shared_scope_complete_empty_when_no_qualified_run(
    client, session_factory, project_id, monkeypatch
):
    """请求范围内没有合格 Run：完整空集，status=complete 且范围统计为真实 0。"""
    _create_work(client, project_id, url="https://example.com/empty-scope")

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert summary["code"] == 0, summary
    assert works["code"] == 0, works
    scope = summary["data"]["query_scope"]
    assert scope["status"] == "complete"
    assert scope["is_complete"] is True
    assert scope["calculated_period"] == scope["requested_period"]
    assert works["data"]["query_scope"] == scope
    assert summary["data"]["overview"]["citation_count"] == 0
    assert summary["data"]["overview"]["actual_citation_count"] == 0
    assert summary["data"]["overview"]["cited_work_count"] == 0
    assert summary["data"]["overview"]["actual_cited_work_count"] == 0
    assert summary["data"]["overview"]["citing_prompt_count"] == 0
    assert summary["data"]["overview"]["actual_citing_prompt_count"] == 0
    item = works["data"]["items"][0]
    assert item["citation_summary"] is not None
    assert item["citation_summary"]["citation_count"] == 0
    assert item["citation_summary"]["actual_citation_count"] == 0
    assert item["citation_summary"]["citing_prompt_count"] == 0
    assert item["citation_summary"]["actual_citing_prompt_count"] == 0


def test_allow_partial_does_not_change_results_and_is_deprecated(
    client, session_factory, project_id, monkeypatch
):
    """allow_partial 兼容期接受但不再改变任何统计、范围与排序结果；OpenAPI 标记 deprecated。"""
    url = "https://example.com/allow-partial-deprecated"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    _projection_settings(monkeypatch, read_enabled=True)
    works_url = (
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works"
    )
    try:
        with_partial = client.get(
            works_url,
            params={**_partial_range_params(), "allow_partial": "true"},
        ).json()
        without_partial = client.get(
            works_url, params=_partial_range_params()
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert with_partial["code"] == 0, with_partial
    assert without_partial["code"] == 0, without_partial
    assert with_partial["data"] == without_partial["data"]

    paths = client.get("/openapi.json").json()["paths"]
    for path in (
        "/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        "/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}",
    ):
        parameters = paths[path]["get"]["parameters"]
        allow_partial_meta = next(
            parameter
            for parameter in parameters
            if parameter["name"] == "allow_partial"
        )
        assert allow_partial_meta["deprecated"] is True


def test_works_legacy_allow_partial_param_returns_shared_complete_scope(
    client, session_factory, project_id, monkeypatch
):
    """遗留 allow_partial=true：不再裁剪作品区间；共享范围覆盖请求结束点即为 complete，
    统计按请求区间返回，作品 calculated_period 镜像顶层 scope。"""
    url = "https://example.com/coverage-partial"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])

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
    data = response["data"]
    item = data["items"][0]
    projection = item["projection"]
    assert projection["status"] == "completed"
    assert projection["is_current"] is True
    # 作品覆盖诊断保留（起始早于 coverage_start_at），但共享范围已是 complete
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    assert data["query_scope"]["status"] == "complete"
    assert data["query_scope"]["calculated_period"] == {
        "start_at": "2026-05-31T16:00:00+00:00",
        "end_at": "2026-08-07T16:00:00+00:00",
    }
    # 事件 business_at=08-06 12:00Z 落入请求区间
    assert item["citation_summary"]["citation_count"] == 2
    assert item["calculated_period"] == data["query_scope"]["calculated_period"]


def test_works_zero_overlap_before_watermark_is_complete_empty_set(
    client, session_factory, project_id, monkeypatch
):
    """请求区间内没有任何 Run：完整空集，status=complete 且返回真实 0（非 null 非未投影计数）。"""
    url = "https://example.com/coverage-zero-before"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory,
        project_id,
        work_ids=[work["id"]],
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
    data = response["data"]
    item = data["items"][0]
    projection = item["projection"]
    assert projection["status"] == "completed"
    assert projection["has_snapshot"] is True
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    # 请求区间内无 Run：共享范围是完整空集，作品统计为真实 0
    assert data["query_scope"]["status"] == "complete"
    assert item["citation_summary"] is not None
    assert item["citation_summary"]["citation_count"] == 0
    assert item["calculated_period"] == data["query_scope"]["calculated_period"]


def test_works_zero_overlap_after_watermark_is_complete_empty_set(
    client, session_factory, project_id, monkeypatch
):
    """请求完全在最后 Run 之后（区间内无 Run）：同样是完整空集而非不可用。"""
    url = "https://example.com/coverage-zero-after"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory,
        project_id,
        work_ids=[work["id"]],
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
    data = response["data"]
    item = data["items"][0]
    projection = item["projection"]
    assert projection["status"] == "completed"
    assert projection["has_snapshot"] is True
    assert projection["is_complete"] is True
    assert projection["error_code"] is None
    assert data["query_scope"]["status"] == "complete"
    assert item["citation_summary"] is not None
    assert item["citation_summary"]["citation_count"] == 0
    assert item["calculated_period"] == data["query_scope"]["calculated_period"]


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
    data = response["data"]
    item = data["items"][0]
    projection = item["projection"]
    # 水位停在首个未完成 Run 前：run1 processed_at=08-06 12:30Z，而非 run2 完成时间
    assert projection["coverage_through_at"] == "2026-08-06T12:30:00+00:00"
    assert projection["is_complete"] is False
    assert projection["error_code"] == "projection_range_incomplete"
    # 共享范围 partial：统计截至水位，不因 pending Run 改写为 null
    assert data["query_scope"]["status"] == "partial"
    assert data["query_scope"]["reason"] == "projection_pending"
    assert data["query_scope"]["calculated_period"] == {
        "start_at": "2026-07-31T16:00:00+00:00",
        "end_at": "2026-08-06T12:30:00+00:00",
    }
    assert item["citation_summary"]["citation_count"] == 2
    assert item["calculated_period"] == data["query_scope"]["calculated_period"]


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
    # 一次初始化起点聚合 + 一次当前页状态，数量不随作品数增长。
    assert len(work_state_selects) == 2, work_state_selects
    assert sum("min(" in statement.lower() for statement in work_state_selects) == 1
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

    # 事件落库并推进连续 Run 水位（无 completed 状态时新语义为 unavailable）
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])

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
    # 推进连续 Run 水位：无 completed 状态时新语义为 unavailable
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )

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
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])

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
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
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
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])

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

    url_a = "https://example.com/export-a"
    url_b = "https://example.com/export-b"
    work_a = _create_work(client, project_id, url=url_a, title="作品A")
    # 先用 work_a 建立 run + prompt + observation + citation 事实
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work_a["id"], url=url_a
    )
    _create_work(client, project_id, url=url_b, title="作品B")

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


# ---------------------------------------------------------------- 共享范围解析器（service 级）


def _resolve_scope_for(
    session_factory,
    project_id: int,
    *,
    start_at: str,
    end_at: str,
):
    from app.geo_monitoring.services.work_citation_projection_read import (
        resolve_citation_query_scope,
    )

    with session_factory() as db:
        return resolve_citation_query_scope(
            db,
            project_id,
            requested_start=datetime.fromisoformat(start_at),
            requested_end=datetime.fromisoformat(end_at),
        )


def _seed_second_run_with_state(
    session_factory,
    project_id: int,
    *,
    status: str,
    completed_at: datetime = datetime(2026, 8, 10, 12, 0, 0),
) -> None:
    """第二个可发布 Run 带指定 Run 投影状态（pending/stale），用于验证水位截止。"""
    with session_factory() as db:
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run2 = MonitorRun(
            run_no="WORK-CITATION-SCOPE-RUN-2",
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
            completed_at=completed_at,
            finished_at=completed_at,
        )
        db.add(run2)
        db.flush()
        project = db.get(MonitorProject, project_id)
        db.add(
            WorkCitationProjectionState(
                project_id=project_id,
                run_id=run2.id,
                status=status,
                projection_version=1,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                project_timezone_snapshot=project.timezone,
                processed_at=None,
            )
        )
        db.commit()


def test_resolve_scope_complete_watermark_covers_request_end(
    client, session_factory, project_id, monkeypatch
):
    """合格 Run 连续水位覆盖请求结束点：complete，calculated_period 等于请求区间。"""
    url = "https://example.com/resolve-scope-complete"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])

    scope = _resolve_scope_for(
        session_factory,
        project_id,
        start_at="2026-08-01T00:00:00+08:00",
        end_at="2026-08-08T00:00:00+08:00",
    )
    assert scope.status == "complete"
    assert scope.is_complete is True
    assert scope.has_calculated_period is True
    assert scope.reason is None
    assert scope.calculated_through.isoformat() == "2026-08-07T16:00:00+00:00"
    payload = scope.to_payload()
    assert payload["status"] == "complete"
    assert payload["requested_period"] == {
        "start_at": "2026-07-31T16:00:00+00:00",
        "end_at": "2026-08-07T16:00:00+00:00",
    }
    # 左闭右开：calculated 与 requested 完全一致
    assert payload["calculated_period"] == payload["requested_period"]
    assert payload["calculated_through"] == "2026-08-07T16:00:00+00:00"


@pytest.mark.parametrize(
    ("state_status", "expected_reason"),
    [
        ("pending", "projection_pending"),
        ("stale", "projection_stale"),
    ],
)
def test_resolve_scope_partial_stops_at_first_unfinished_run(
    client,
    session_factory,
    project_id,
    monkeypatch,
    state_status,
    expected_reason,
):
    """首个 pending/stale Run 截止：partial，实际区间为请求前缀且不含右端点包含错误。"""
    url = "https://example.com/resolve-scope-partial"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])
    _seed_second_run_with_state(session_factory, project_id, status=state_status)

    scope = _resolve_scope_for(
        session_factory,
        project_id,
        start_at="2026-08-01T00:00:00+08:00",
        end_at="2026-08-17T00:00:00+08:00",
    )
    assert scope.status == "partial"
    assert scope.is_complete is False
    assert scope.reason == expected_reason
    assert scope.has_calculated_period is True
    # 内部区间与公共 payload 的 ISO 字符串一致
    assert scope.calculated_start.isoformat() == "2026-07-31T16:00:00+00:00"
    assert scope.calculated_end.isoformat() == "2026-08-07T16:00:00+00:00"
    payload = scope.to_payload()
    assert payload["calculated_period"] == {
        "start_at": "2026-07-31T16:00:00+00:00",
        "end_at": "2026-08-07T16:00:00+00:00",
    }


def test_resolve_scope_complete_empty_when_no_qualified_run(
    client, session_factory, project_id, monkeypatch
):
    """请求范围内没有合格 Run：完整空集，calculated_period 等于请求区间。"""
    _create_work(client, project_id, url="https://example.com/resolve-scope-empty")

    scope = _resolve_scope_for(
        session_factory,
        project_id,
        start_at="2026-08-01T00:00:00+08:00",
        end_at="2026-08-08T00:00:00+08:00",
    )
    assert scope.status == "complete"
    assert scope.is_complete is True
    assert scope.has_calculated_period is True
    payload = scope.to_payload()
    assert payload["calculated_period"] == payload["requested_period"]
    assert payload["calculated_through"] is None


def test_resolve_scope_unavailable_when_watermark_missing(
    client, session_factory, project_id, monkeypatch
):
    """范围内有 Run 但无连续水位：unavailable，无实际区间。"""
    url = "https://example.com/resolve-scope-unavailable"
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
        status="pending",
        processed_at=None,
    )

    scope = _resolve_scope_for(
        session_factory,
        project_id,
        start_at="2026-08-01T00:00:00+08:00",
        end_at="2026-08-08T00:00:00+08:00",
    )
    assert scope.status == "unavailable"
    assert scope.is_complete is False
    assert scope.has_calculated_period is False
    assert scope.calculated_start is None
    assert scope.calculated_end is None
    assert scope.reason == "projection_unavailable"
    payload = scope.to_payload()
    assert payload["calculated_period"] is None
    assert payload["calculated_through"] is None


def test_citation_query_scope_schema_serializes_complete_and_unavailable():
    """公共响应模型：三态、可空 calculated_period 与 ISO 字符串正确序列化。"""
    from app.geo_monitoring.work_citation_schemas import CitationQueryScope

    requested = {
        "start_at": "2026-07-31T16:00:00+00:00",
        "end_at": "2026-08-07T16:00:00+00:00",
    }
    complete = CitationQueryScope(
        requested_period=requested,
        calculated_period=requested,
        status="complete",
        is_complete=True,
        reason=None,
        calculated_through="2026-08-07T16:00:00+00:00",
    )
    dumped = complete.model_dump()
    assert dumped["status"] == "complete"
    assert dumped["is_complete"] is True
    assert dumped["calculated_period"] == requested

    unavailable = CitationQueryScope(
        requested_period=requested,
        calculated_period=None,
        status="unavailable",
        is_complete=False,
        reason="projection_unavailable",
        calculated_through=None,
    )
    dumped = unavailable.model_dump()
    assert dumped["status"] == "unavailable"
    assert dumped["calculated_period"] is None
    assert dumped["reason"] == "projection_unavailable"


def test_scope_resolution_logs_structured_event_without_sensitive_fields(
    client, session_factory, project_id, monkeypatch, caplog
):
    """解析器出口记录结构化范围事件：字段完整、含水位滞后秒数、无敏感字符串。"""
    import logging

    url = "https://example.com/scope-log"
    work = _create_work(client, project_id, url=url, title="日志范围作品")
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    caplog.set_level(
        logging.INFO,
        logger="app.geo_monitoring.services.work_citation_projection_read",
    )
    scope = _resolve_scope_for(
        session_factory,
        project_id,
        start_at="2026-08-01T00:00:00+08:00",
        end_at="2026-08-17T00:00:00+08:00",
    )
    assert scope.status == "partial"
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(
            "event=work_citation_query_scope_resolved"
        )
    ]
    assert messages, "缺少 work_citation_query_scope_resolved 结构化事件"
    message = messages[-1]
    for field in (
        "project_id=",
        "requested_start=",
        "requested_end=",
        "calculated_start=",
        "calculated_end=",
        "status=partial",
        "reason=projection_pending",
        "calculated_through=",
        "duration_ms=",
        "watermark_lag_seconds=",
    ):
        assert field in message, f"日志缺少字段: {field}"
    # 数值字段可被日志平台提取
    assert int(message.split("duration_ms=")[1].split()[0]) >= 0
    assert int(message.split("watermark_lag_seconds=")[1].split()[0]) >= 0
    # 敏感字符串与业务内容不进入事件
    assert url not in message
    assert "测试" not in message
    assert "Bearer" not in message
    assert "Authorization" not in message
    assert "sk-" not in message


# ---------------------------------------------------------------- 次级读取共享范围（详情/趋势/证据/导出）


def test_detail_shares_partial_scope_with_summary_and_works(
    client, session_factory, project_id, monkeypatch
):
    """详情使用同一共享范围：partial 时 query_scope 与 summary/works 完全一致。"""
    url = "https://example.com/detail-shared-scope"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_partial_range_params(),
        ).json()
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_partial_range_params(),
        ).json()
        detail = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}",
            params=_partial_range_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert detail["code"] == 0, detail
    assert (
        detail["data"]["query_scope"]
        == summary["data"]["query_scope"]
        == works["data"]["query_scope"]
    )
    assert detail["data"]["query_scope"]["status"] == "partial"
    summary = detail["data"]["citation_summary"]
    assert "citation_count" not in summary
    # 投影读路径按事件 business_at 折算自然日：单 run 事件共享 08-06 一个被引用日
    assert summary["citation_days"] == 1
    assert detail["data"]["calculated_period"] == detail["data"]["query_scope"][
        "calculated_period"
    ]


def test_detail_unavailable_returns_null_summary_and_shared_scope(
    client, session_factory, project_id, monkeypatch
):
    """详情在无水位时返回 unavailable：citation_summary 为 null，不伪造零值。"""
    url = "https://example.com/detail-unavailable"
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
        status="pending",
        processed_at=None,
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        detail = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert detail["code"] == 0, detail
    data = detail["data"]
    assert data["query_scope"]["status"] == "unavailable"
    assert data["query_scope"]["calculated_period"] is None
    assert data["citation_summary"] is None
    assert data["projection"] is not None


def test_detail_citation_days_ignore_time_filter_across_days(
    client, session_factory, project_id, monkeypatch
):
    """引用天数统计全历史被引用日：窗口收窄只缩小范围统计，不影响 citation_days。"""
    url = "https://example.com/detail-days-projection"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])
    # 追加 stat_date=08-05 的事件（run 完成日 08-06 之外的另一天），验证跨日累计
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        db.add(
            WorkCitationEvent(
                project_id=project_id,
                work_id=work["id"],
                observation_id=next_segment_id(),
                run_id=run.id,
                prompt_id=1,
                platform_code="qwen_web",
                business_at=datetime(2026, 8, 5, 12, 0, 0),
                stat_date=datetime(2026, 8, 5).date(),
                source_collected_at=datetime(2026, 8, 5, 12, 0, 0),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            )
        )
        db.commit()

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        wide = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}",
            params=_common_params(),
        ).json()
        narrow = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}",
            params={
                "start_at": "2026-08-06T00:00:00+08:00",
                "end_at": "2026-08-07T00:00:00+08:00",
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert wide["code"] == 0, wide
    wide_summary = wide["data"]["citation_summary"]
    assert wide_summary["citation_days"] == 2
    assert wide_summary["first_cited_at"] == "2026-08-05T12:00:00+00:00"

    assert narrow["code"] == 0, narrow
    narrow_summary = narrow["data"]["citation_summary"]
    assert narrow_summary is not None
    assert "citation_count" not in narrow_summary
    # 窗口只覆盖 08-06：范围统计收窄，但全历史引用天数不变
    assert narrow_summary["citation_days"] == 2
    assert narrow_summary["first_cited_at"] == "2026-08-06T12:00:00+00:00"


def test_trend_shares_partial_scope_and_zero_fills_only_calculated_period(
    client, session_factory, project_id, monkeypatch
):
    """趋势只对实际区间逐日补零：partial 时不给请求尾部未投影日期补 0。"""
    url = "https://example.com/trend-shared-scope"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_partial_range_params(),
        ).json()
        trend = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend",
            params=_partial_range_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert trend["code"] == 0, trend
    data = trend["data"]
    assert data["query_scope"] == works["data"]["query_scope"]
    assert data["query_scope"]["status"] == "partial"
    # 响应保留请求范围 period，日桶只覆盖实际区间 [06-01, 08-07]（项目时区）
    assert data["period"] == {
        "start_at": "2026-05-31T16:00:00+00:00",
        "end_at": "2026-08-16T16:00:00+00:00",
    }
    assert data["items"][0]["date"] == "2026-06-01"
    assert data["items"][-1]["date"] == "2026-08-07"
    cited = [item for item in data["items"] if item["citation_count"] > 0]
    assert len(cited) == 1
    assert cited[0]["date"] == "2026-08-06"
    assert cited[0]["citation_count"] == 2


def test_trend_unavailable_returns_empty_items_with_shared_scope(
    client, session_factory, project_id, monkeypatch
):
    """趋势在无水位时 items 为空，不生成全 0 日期桶。"""
    url = "https://example.com/trend-unavailable"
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
        status="pending",
        processed_at=None,
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        trend = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert trend["code"] == 0, trend
    data = trend["data"]
    assert data["query_scope"]["status"] == "unavailable"
    assert data["items"] == []


def test_trend_complete_empty_zero_fills_requested_range(
    client, session_factory, project_id, monkeypatch
):
    """完整空集时趋势生成请求区间内真实全 0 日桶。"""
    work = _create_work(client, project_id, url="https://example.com/trend-empty")

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        trend = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/trend",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert trend["code"] == 0, trend
    data = trend["data"]
    assert data["query_scope"]["status"] == "complete"
    assert len(data["items"]) == 7
    assert all(item["citation_count"] == 0 for item in data["items"])


def test_evidence_shares_partial_scope_and_clips_rows_to_calculated_period(
    client, session_factory, project_id, monkeypatch
):
    """证据分页只返回实际区间内的事件，query_scope 与 works 一致。"""
    url = "https://example.com/evidence-shared-scope"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_partial_range_params(),
        ).json()
        evidence = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/citations",
            params={**_partial_range_params(), "page": 1, "page_size": 10},
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert evidence["code"] == 0, evidence
    data = evidence["data"]
    assert data["query_scope"] == works["data"]["query_scope"]
    assert data["query_scope"]["status"] == "partial"
    assert data["total"] == 2
    assert len(data["items"]) == 2
    # 证据行只出现在实际区间内
    assert all(
        item["monitoring_at"] < data["query_scope"]["calculated_period"]["end_at"]
        for item in data["items"]
    )


def test_evidence_platform_filter_keeps_scope_and_filters_rows(
    client, session_factory, project_id, monkeypatch
):
    """平台筛选只过滤事件行，不改变共享范围。"""
    url = "https://example.com/evidence-platform-filter"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={**_partial_range_params(), "platform_codes": "qwen_web"},
        ).json()
        evidence = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work['id']}/citations",
            params={
                **_partial_range_params(),
                "platform_codes": "qwen_web",
                "page": 1,
                "page_size": 10,
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert evidence["code"] == 0, evidence
    data = evidence["data"]
    assert data["query_scope"] == works["data"]["query_scope"]
    assert data["total"] == 1
    assert {item["platform"]["platform_code"] for item in data["items"]} == {
        "qwen_web"
    }


def test_evidence_unavailable_returns_empty_items_and_null_total(
    client, session_factory, project_id, monkeypatch
):
    """证据在无水位时 items 为空、范围 total 为 null，保留 projection 诊断信息。"""
    url = "https://example.com/evidence-unavailable"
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
        status="pending",
        processed_at=None,
    )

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
    data = evidence["data"]
    assert data["query_scope"]["status"] == "unavailable"
    assert data["total"] is None
    assert data["items"] == []
    assert data["projection"] is not None


def test_export_partial_range_details_only_actual_period(
    client, session_factory, project_id, monkeypatch
):
    """partial 范围导出不含查询范围表；明细只含实际区间数据。"""
    url = "https://example.com/export-query-scope"
    work = _create_work(client, project_id, url=url, title="范围导出作品")
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory, project_id, work_ids=[work["id"]], pending_after=True
    )

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
            params=_partial_range_params(),
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    import openpyxl
    from io import BytesIO

    assert response.status_code == 200, response.text
    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=True)
    assert workbook.sheetnames == ["作品汇总", "引用明细"]
    details = list(workbook["引用明细"].iter_rows(values_only=True))
    header = {name: index for index, name in enumerate(details[0])}
    assert all(
        str(row[header["引用时间"]]).startswith("2026-08-06")
        for row in details[1:]
    )


def test_export_unavailable_leaves_stats_cells_empty(
    client, session_factory, project_id, monkeypatch
):
    """unavailable 导出：作品统计与引用明细为空，不写伪零。"""
    url = "https://example.com/export-unavailable"
    work = _create_work(client, project_id, url=url, title="不可用导出作品")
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
        status="pending",
        processed_at=None,
    )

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

    assert response.status_code == 200, response.text
    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=True)
    assert workbook.sheetnames == ["作品汇总", "引用明细"]
    summary = list(workbook["作品汇总"].iter_rows(values_only=True))
    header = {name: index for index, name in enumerate(summary[0])}
    assert summary[1][header["引用次数"]] in ("", None)
    assert len(list(workbook["引用明细"].iter_rows(values_only=True))) == 1


def test_complete_zero_events_summary_actual_citation_count_is_zero_not_null(
    client, session_factory, project_id, monkeypatch
):
    """complete 且区间内无任何事件：全部范围统计必须是真实 0，不得为 null。

    回归：投影读路径概览用 ``SUM(CASE ...)`` 聚合，空结果集时 SQL 返回 NULL，
    曾把 ``actual_citation_count`` 原样透出为 null，违反接口文档「仅 unavailable
    时为 null」的契约；同响应的其他实际口径字段（count/distinct 聚合）都为 0。
    """
    _create_work(client, project_id, url="https://example.com/zero-events-summary")

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert summary["code"] == 0, summary
    scope = summary["data"]["query_scope"]
    assert scope["status"] == "complete"
    assert scope["is_complete"] is True

    overview = summary["data"]["overview"]
    # 两个口径都必须是数字 0；只有 unavailable 才允许 null
    assert overview["citation_count"] == 0
    assert overview["actual_citation_count"] == 0
    assert isinstance(overview["actual_citation_count"], int)
    assert overview["cited_work_count"] == 0
    assert overview["actual_cited_work_count"] == 0
    assert overview["citing_prompt_count"] == 0
    assert overview["actual_citing_prompt_count"] == 0

    # 信源排行里的同名实际口径字段也必须是数字（此前已正确）
    source = summary["data"]["source_performance"][0]
    assert source["citation_count"] == 0
    assert source["actual_citation_count"] == 0
    assert isinstance(source["actual_citation_count"], int)


# ---------------------------------------------------------------------------
# 匹配规则/代次读取门禁
# ---------------------------------------------------------------------------


def _set_matching_state(
    session_factory,
    project_id: int,
    *,
    code: str,
    generation: int,
    published: int,
) -> None:
    from app.geo_monitoring.models import WorkCitationProjectProjectionState

    with session_factory() as db:
        db.add(
            WorkCitationProjectProjectionState(
                project_id=project_id,
                matching_policy_code=code,
                matching_generation=generation,
                matching_published_generation=published,
            )
        )
        db.commit()


def _enable_xhs_config(monkeypatch, project_id: int) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(project_id)
    )
    get_settings.cache_clear()


def test_matching_policy_mismatch_makes_all_matching_stats_unavailable(
    client, session_factory, project_id, monkeypatch
):
    from app.core.config import get_settings

    url = "https://example.com/matching-mismatch"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _enable_xhs_config(monkeypatch, project_id)
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()["data"]
        assert summary["overview"]["citation_count"] is None
        assert summary["overview"]["cited_work_count"] is None
        assert summary["overview"]["tracked_work_count"] == 1
        assert summary["query_scope"]["status"] == "unavailable"
        assert summary["query_scope"]["reason"] == "matching_policy_mismatch"
        assert summary["query_scope"]["calculated_period"] is None

        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()["data"]
        assert works["items"][0]["citation_summary"] is None
        assert works["query_scope"]["reason"] == "matching_policy_mismatch"

        detail = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
            params=_common_params(),
        ).json()["data"]
        assert detail["citation_summary"] is None
        assert detail["query_scope"]["reason"] == "matching_policy_mismatch"

        evidence = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/citations",
            params=_common_params(),
        ).json()["data"]
        assert evidence["items"] == []
        assert evidence["total"] is None
        assert evidence["query_scope"]["reason"] == "matching_policy_mismatch"
    finally:
        get_settings.cache_clear()


def test_matching_rebuild_pending_blocks_projection_and_realtime_reads(
    client, session_factory, project_id, monkeypatch
):
    from app.core.config import get_settings

    url = "https://example.com/matching-pending"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(session_factory, project_id, work_ids=[work["id"]])
    _set_matching_state(
        session_factory,
        project_id,
        code="xhs_title_v1",
        generation=2,
        published=1,
    )
    _enable_xhs_config(monkeypatch, project_id)
    try:
        realtime = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()["data"]
        assert realtime["query_scope"]["reason"] == "matching_rebuild_pending"
        assert realtime["overview"]["citation_count"] is None

        _projection_settings(monkeypatch, read_enabled=True)
        projected = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()["data"]
        assert projected["query_scope"]["reason"] == "matching_rebuild_pending"
        assert projected["query_scope"]["calculated_period"] is None
        assert projected["overview"]["citation_count"] is None

        trend = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/trend",
            params=_common_params(),
        ).json()["data"]
        assert trend["items"] == []
        assert trend["query_scope"]["reason"] == "matching_rebuild_pending"
    finally:
        get_settings.cache_clear()


def test_unconfigured_project_with_url_policy_stays_available(
    client, session_factory, project_id, monkeypatch
):
    from app.core.config import get_settings

    url = "https://example.com/matching-default"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    monkeypatch.setenv("WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", "")
    get_settings.cache_clear()
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()["data"]
        assert summary["query_scope"]["status"] == "complete"
        assert summary["query_scope"]["reason"] is None
        assert summary["overview"]["citation_count"] == 2
    finally:
        get_settings.cache_clear()


def test_xhs_title_projection_reads_are_consistent_across_endpoints(
    client, session_factory, project_id, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectProjectionState
    from app.geo_monitoring.observation_models import ObservationCitation
    from sqlalchemy import update as sa_update

    _enable_xhs_config(monkeypatch, project_id)
    title = "投影同名文章"
    try:
        work = _create_work(
            client,
            project_id,
            title=title,
            url="https://www.xiaohongshu.com/explore/projected-a",
        )
        _seed_citation_facts(
            session_factory,
            project_id=project_id,
            work_id=work["id"],
            url="https://www.xiaohongshu.com/explore/projected-b",
        )
        with session_factory() as db:
            db.execute(
                sa_update(ObservationCitation).values(
                    title=title,
                    title_match_value=title,
                    normalized_domain="www.xiaohongshu.com",
                )
            )
            db.add(
                WorkCitationProjectProjectionState(
                    project_id=project_id,
                    matching_policy_code="xhs_title_v1",
                    matching_generation=1,
                    matching_published_generation=1,
                )
            )
            db.commit()
        _seed_completed_watermark(
            session_factory, project_id, work_ids=[work["id"]]
        )
        _projection_settings(monkeypatch, read_enabled=True)

        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=_common_params(),
        ).json()["data"]
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params=_common_params(),
        ).json()["data"]
        evidence = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/citations",
            params=_common_params(),
        ).json()["data"]
        trend = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/trend",
            params=_common_params(),
        ).json()["data"]

        assert summary["query_scope"]["status"] == "complete"
        assert summary["overview"]["citation_count"] == 2
        assert works["items"][0]["citation_summary"]["citation_count"] == 2
        matched = [
            citation
            for item in evidence["items"]
            for citation in item["matched_citations"]
        ]
        assert matched
        assert {value["matched_alias_type"] for value in matched} == {"title"}
        assert evidence["total"] == 2
        assert sum(item["citation_count"] for item in trend["items"]) == 2
    finally:
        get_settings.cache_clear()

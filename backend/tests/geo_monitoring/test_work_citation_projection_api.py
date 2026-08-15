"""作品引用投影读路径 API 等价性测试。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    MonitorRun,
    WorkCitationProjectionState,
)
from app.geo_monitoring.services.work_citation_projection import replace_run_projection
from tests.geo_monitoring.test_work_citation_tracking_api import (
    _create_work,
    _seed_citation_facts,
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
    assert data["projection"]["status"] == "completed"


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

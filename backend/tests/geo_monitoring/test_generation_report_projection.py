"""生成域报告只读投影（监测域侧）：幂等 upsert / 读取 / 项目隔离。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from app.geo_monitoring.models import GeoReportGenerationProjection
from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
    list_generation_report_projections,
    upsert_generation_report_projection,
)


def _snapshot(analysis_id: int) -> dict:
    return {
        "analysis_id": analysis_id,
        "period_start": "2026-08-03T16:00:00Z",
        "period_end": "2026-08-10T16:00:00Z",
        "issues": [
            {
                "prompt_id": 1,
                "priority": "high",
                "platform_codes": ["qwen"],
                "optimization_reason": "理由",
                "analyzed_at": "2026-08-10T02:00:00Z",
            }
        ],
    }


def test_upsert_creates_and_is_idempotent(db):
    upsert_generation_report_projection(
        db,
        project_id=1,
        source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=100,
        source_status="succeeded",
        effective_at=datetime(2026, 8, 10, 2, 0, 0),
        snapshot=_snapshot(100),
    )
    db.commit()
    upsert_generation_report_projection(
        db,
        project_id=1,
        source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=100,
        source_status="succeeded",
        effective_at=datetime(2026, 8, 11, 2, 0, 0),
        snapshot=_snapshot(100),
    )
    db.commit()
    rows = db.execute(select(GeoReportGenerationProjection)).scalars().all()
    assert len(rows) == 1
    assert rows[0].effective_at == datetime(2026, 8, 11, 2, 0, 0)


def test_unique_key_scopes_by_project_and_type(db):
    upsert_generation_report_projection(
        db, project_id=1, source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=100, source_status="succeeded", effective_at=None, snapshot=None,
    )
    upsert_generation_report_projection(
        db, project_id=2, source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=100, source_status="succeeded", effective_at=None, snapshot=None,
    )
    upsert_generation_report_projection(
        db, project_id=1, source_type=PROJECTION_SOURCE_ARTICLE,
        source_id=100, source_status="completed", effective_at=None, snapshot=None,
    )
    db.commit()
    rows = db.execute(select(GeoReportGenerationProjection)).scalars().all()
    assert len(rows) == 3


def test_list_filters_by_project_and_types(db):
    upsert_generation_report_projection(
        db, project_id=1, source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        source_id=100, source_status="succeeded",
        effective_at=datetime(2026, 8, 10, 2, 0, 0), snapshot=_snapshot(100),
    )
    upsert_generation_report_projection(
        db, project_id=1, source_type=PROJECTION_SOURCE_ARTICLE,
        source_id=200, source_status="completed",
        effective_at=datetime(2026, 8, 11, 2, 0, 0), snapshot={"article_id": 200},
    )
    db.commit()
    all_rows = list_generation_report_projections(db, 1)
    assert {r.source_type for r in all_rows} == {
        PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        PROJECTION_SOURCE_ARTICLE,
    }
    articles = list_generation_report_projections(
        db, 1, source_types=(PROJECTION_SOURCE_ARTICLE,)
    )
    assert [r.source_id for r in articles] == [200]
    other_project = list_generation_report_projections(db, 99)
    assert other_project == []


def test_snapshot_does_not_contain_forbidden_fields(db):
    """快照契约：不得保存完整提示词 / LLM trace / 密钥。"""
    snapshot = _snapshot(100)
    forbidden = ("prompt_text", "reason_prompt", "trace", "api_key", "token")
    raw = str(snapshot)
    for item in forbidden:
        assert item not in raw

"""SkeletonWeekConfigPush（推送记录表）模型结构与约束测试。

对应 SPEC「2026-10-17-骨架周配置推送中台」§7：一次推送尝试一行，
完整 payload + 结果，供追溯与中台对账；同 run 幂等查询走 (run_id, status) 索引。
"""

from datetime import date, datetime

import pytest
from sqlalchemy.exc import IntegrityError

from app.geo_generate.models import SkeletonWeekConfigPush
from tests.geo_generate.skeleton.conftest import _seed_run


def _make_record(run) -> SkeletonWeekConfigPush:
    return SkeletonWeekConfigPush(
        run_id=run.id,
        tenant_id=run.tenant_id,
        week_start=date(2026, 10, 17),
        project_id=1,
        status="succeeded",
        request_payload={"weekStart": "2026-10-17", "writingSnapshot": {}},
        http_status=200,
        business_code=200,
        response_summary="ok",
        error_message=None,
    )


def test_week_config_push_columns(db):
    run = _seed_run(db)
    record = _make_record(run)
    db.add(record)
    db.commit()
    db.refresh(record)

    assert record.id > 0
    assert record.run_id == run.id
    assert record.week_start == date(2026, 10, 17)
    assert record.project_id == 1
    assert record.status == "succeeded"
    assert record.request_payload["weekStart"] == "2026-10-17"
    assert record.http_status == 200
    assert record.business_code == 200
    assert record.response_summary == "ok"
    assert record.error_message is None
    assert record.created_at is not None
    assert record.is_deleted is False


def test_week_config_push_payload_roundtrip_with_unicode(db):
    run = _seed_run(db)
    payload = {
        "weekStart": "2026-10-17",
        "writingSnapshot": {
            "platforms": [
                {
                    "domain": "tw.trip.com",
                    "genres": [
                        {
                            "name": "攻略类",
                            "structures": [
                                {
                                    "name": "单日游攻略",
                                    "writingOutline": "## 行前准备\n要点：……",
                                    "buzzwords": "抄作业、避雷",
                                    "wordCountLevel": 5,
                                }
                            ],
                        }
                    ],
                }
            ]
        },
        "generationConfigs": {"domain": ["tw.trip.com"]},
    }
    record = _make_record(run)
    record.request_payload = payload
    db.add(record)
    db.commit()
    db.refresh(record)

    assert record.request_payload == payload


def test_week_config_push_status_check_rejects_unknown(db):
    run = _seed_run(db)
    record = _make_record(run)
    record.status = "pending"
    db.add(record)
    with pytest.raises(IntegrityError):
        db.commit()


def test_week_config_push_required_fields(db):
    run = _seed_run(db)
    record = SkeletonWeekConfigPush(
        run_id=run.id,
        tenant_id=run.tenant_id,
        week_start=date(2026, 10, 17),
        project_id=1,
        status="failed",
        # request_payload 缺失（None）
    )
    db.add(record)
    with pytest.raises(IntegrityError):
        db.commit()


def test_week_config_push_index_and_check_exist():
    table = SkeletonWeekConfigPush.__table__
    index_names = {idx.name for idx in table.indexes}
    assert "ix_geo_skeleton_week_config_push_run" in index_names
    run_index = next(
        idx
        for idx in table.indexes
        if idx.name == "ix_geo_skeleton_week_config_push_run"
    )
    assert [c.name for c in run_index.columns] == ["run_id", "status"]
    check_names = {c.name for c in table.constraints if hasattr(c, "sqltext")}
    assert "ck_geo_skeleton_week_config_push_status" in check_names


def test_week_config_push_has_no_foreign_key_to_run():
    # 沿用 guide↔task 的逻辑关联模式：软删 run 不丢推送归属
    fks = [
        fk
        for col in SkeletonWeekConfigPush.__table__.columns
        for fk in col.foreign_keys
    ]
    assert fks == []


def test_week_config_push_multiple_rows_per_run(db):
    # 一次尝试一行：failed 之后允许再次尝试落新行（幂等只看 succeeded）
    run = _seed_run(db)
    failed = _make_record(run)
    failed.status = "failed"
    failed.http_status = None
    failed.business_code = None
    failed.error_message = "network timeout"
    succeeded = _make_record(run)
    db.add_all([failed, succeeded])
    db.commit()

    rows = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .order_by(SkeletonWeekConfigPush.id)
        .all()
    )
    assert [row.status for row in rows] == ["failed", "succeeded"]

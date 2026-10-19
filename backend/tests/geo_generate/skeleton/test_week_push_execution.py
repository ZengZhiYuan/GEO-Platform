"""push_week_config_for_run 编排测试：幂等、落库、失败隔离。

SPEC「2026-10-17-骨架周配置推送中台」§5 / §7：
- 同 run 已有 succeeded 推送记录 → 跳过（不调客户端、不落新行）；
- failed 记录不阻断（reconciliation 等后续路径可再试）；
- 客户端任何异常 → 落 failed 记录且不向上抛；落库失败也不向上抛。
"""

from datetime import date, datetime

import pytest

from app.geo_generate.models import SkeletonTask, SkeletonWeekConfigPush
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.copywriting_client import CopywritingPushError
from app.geo_generate.services.skeleton.week_push import push_week_config_for_run
from tests.geo_generate.skeleton.conftest import _seed_run

_NOW = datetime(2026, 10, 17, 12, 0, 0)

_V4_GUIDE = {
    "schema_version": 4,
    "sections": "## 大纲\n要点：写什么。",
    "buzzwords": ["避雷"],
}


class FakeClient:
    """可编程 fake：put_week_config 返回 (http_status, body) 或抛异常。"""

    def __init__(self, *, result=None, exc=None):
        self.result = result or (200, {"code": 200, "msg": "ok"})
        self.exc = exc
        self.calls: list[dict] = []

    def put_week_config(self, *, project_id: int, payload: dict):
        self.calls.append({"project_id": project_id, "payload": payload})
        if self.exc is not None:
            raise self.exc
        return self.result


def _seed_run_with_v4_guide(db):
    run = _seed_run(db, status="succeeded", combo_total=1, combo_succeeded=1)
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain="tw.trip.com",
        article_type_code="form_howto",
        article_subtype_code="guide_single_day",
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    from app.geo_generate.models import SkeletonArticleGuide

    db.add(
        SkeletonArticleGuide(
            skeleton_task_id=task.id,
            run_id=run.id,
            tenant_id=run.tenant_id,
            article_type_code="form_howto",
            article_subtype_code="guide_single_day",
            status="succeeded",
            guide_json=_V4_GUIDE,
        )
    )
    db.commit()
    return run


def test_push_success_writes_succeeded_record(db):
    run = _seed_run_with_v4_guide(db)
    client = FakeClient(result=(200, {"code": 200, "msg": "success"}))

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    record = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .one()
    )
    assert record.status == "succeeded"
    assert record.http_status == 200
    assert record.business_code == 200
    assert record.response_summary == "success"
    assert record.error_message is None
    # _NOW=2026-10-17（周六）→ week_start 取当周周一 2026-10-12
    assert record.week_start == date(2026, 10, 12)
    assert record.project_id == 1  # 中台 projectId（配置默认）
    assert record.request_payload["weekStart"] == "2026-10-12"
    # 发出的 payload 与落库一致
    assert client.calls[0]["payload"] == record.request_payload
    assert client.calls[0]["project_id"] == 1


def test_push_failure_writes_failed_record_and_swallows(db):
    run = _seed_run_with_v4_guide(db)
    client = FakeClient(
        exc=CopywritingPushError(
            "copywriting step=put_week_config business_code=500",
            http_status=200,
            business_code=500,
            upstream_message="客群ID数组必须填写且至少包含一项，通用客群请传[\"\"]",
        )
    )

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    record = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .one()
    )
    assert record.status == "failed"
    assert record.http_status == 200
    assert record.business_code == 500
    assert "business_code=500" in record.error_message
    # 失败路径同样落上游 msg（对账事实源，此前只进日志不进库）
    assert "客群ID数组必须填写" in record.response_summary
    # run 终态不受影响
    db.refresh(run)
    assert run.status == "succeeded"


def test_push_unexpected_error_writes_failed_record_and_swallows(db):
    run = _seed_run_with_v4_guide(db)
    client = FakeClient(exc=RuntimeError("boom"))

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    record = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .one()
    )
    assert record.status == "failed"
    assert "boom" in record.error_message


def test_push_skips_when_successful_record_exists(db):
    run = _seed_run_with_v4_guide(db)
    db.add(
        SkeletonWeekConfigPush(
            run_id=run.id,
            tenant_id=run.tenant_id,
            week_start=_NOW.date(),
            project_id=1,
            status="succeeded",
            request_payload={"weekStart": "2026-10-17"},
        )
    )
    db.commit()
    client = FakeClient()

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    assert client.calls == []
    assert (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .count()
        == 1
    )


def test_push_failed_record_does_not_block_retry(db):
    run = _seed_run_with_v4_guide(db)
    db.add(
        SkeletonWeekConfigPush(
            run_id=run.id,
            tenant_id=run.tenant_id,
            week_start=_NOW.date(),
            project_id=1,
            status="failed",
            request_payload={"weekStart": "2026-10-17"},
            error_message="network timeout",
        )
    )
    db.commit()
    client = FakeClient()

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    assert len(client.calls) == 1
    assert (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .count()
        == 2
    )


def test_push_skips_silently_without_client_config(db, monkeypatch):
    run = _seed_run_with_v4_guide(db)

    def _none_factory():
        return None

    monkeypatch.setattr(week_push, "build_copywriting_client_from_settings", _none_factory)

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=None)

    assert (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .count()
        == 0
    )


def test_push_skips_without_payload(db):
    # run 无 v4 guide → payload None → 不落记录、不调客户端
    run = _seed_run(db, status="succeeded")
    client = FakeClient()

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    assert client.calls == []
    assert (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .count()
        == 0
    )


def test_push_record_write_failure_swallows(db, monkeypatch):
    run = _seed_run_with_v4_guide(db)
    client = FakeClient()

    def _broken_add(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(db, "add", _broken_add)

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    # 不向上抛即通过（客户端已调用，落库失败只吞掉）
    assert len(client.calls) == 1

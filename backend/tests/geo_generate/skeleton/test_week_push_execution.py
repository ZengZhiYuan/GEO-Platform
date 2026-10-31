"""push_week_config_for_run 编排测试：幂等、落库、失败隔离、跳过可追溯。

SPEC「2026-10-17-骨架周配置推送中台」§5 / §7：
- 同 run 已有 succeeded 推送记录 → 跳过（不调客户端）；
- failed 记录不阻断（reconciliation 等后续路径可再试）；
- 客户端任何异常 → 落 failed 记录且不向上抛；落库失败也不向上抛。
- 2026-10-19 起所有跳过分支也落 failed 记录（`error_message` 前缀
  `skipped:`），并写入缺失配置键名或跳过原因，保证线上可追溯。
"""

import logging
from datetime import date, datetime

from app.geo_generate.models import SkeletonTask, SkeletonWeekConfigPush
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.copywriting_client import CopywritingPushError
from app.geo_generate.services.skeleton.week_push import push_week_config_for_run
from tests.geo_generate.skeleton.conftest import _seed_run

_NOW = datetime(2026, 10, 17, 12, 0, 0)

_GUIDE = {
    "schema_version": 7,
    "title": "阅读场景与核心体验结合，突出读者收益。",
    "sections": "## 大纲\n要点：写什么。",
    "buzzwords": ["避雷"],
    "maxDestinationCount": 0,
    "perspective": "third",
    "emotion": "low",
    "emoji": "none",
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


def _seed_run_with_guide(db, *, project_id: int = 1):
    run = _seed_run(
        db,
        project_id=project_id,
        status="succeeded",
        combo_total=1,
        combo_succeeded=1,
        params={"week_start": "2026-10-19"},
    )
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
            guide_json=_GUIDE,
        )
    )
    db.commit()
    return run


def test_push_success_writes_succeeded_record(db):
    # 2026-10-19 修订：中台 projectId 取 run.project_id（本平台监测项目 ID），200 为工单样例项目号
    run = _seed_run_with_guide(db, project_id=200)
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
    # week_start 使用 run 创建时冻结值，不受推送时刻影响
    assert record.week_start == date(2026, 10, 19)
    assert record.project_id == 200
    assert record.request_payload["weekStart"] == "2026-10-19"
    structure = record.request_payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]
    assert structure["title"] == "阅读场景与核心体验结合，突出读者收益。"
    # 发出的 payload 与落库一致
    assert client.calls[0]["payload"] == record.request_payload
    assert client.calls[0]["project_id"] == 200


def test_push_failure_writes_failed_record_and_swallows(db):
    run = _seed_run_with_guide(db)
    long_upstream = "GEO项目未绑定当前租户的有效景区" + "详情" * 200
    client = FakeClient(
        exc=CopywritingPushError(
            "copywriting step=put_week_config business_code=500",
            http_status=200,
            business_code=500,
            upstream_message=long_upstream,
            response_body='{"code":500,"msg":"GEO项目未绑定当前租户的有效景区"}',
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
    # 失败路径落上游 msg 原文（不截断）与完整响应体
    assert record.response_summary == long_upstream
    assert '"msg":"GEO项目未绑定当前租户的有效景区"' in record.error_message
    # run 终态不受影响
    db.refresh(run)
    assert run.status == "succeeded"


def test_push_unexpected_error_writes_failed_record_and_swallows(db):
    run = _seed_run_with_guide(db)
    client = FakeClient(exc=RuntimeError("boom"))

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    record = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .one()
    )
    assert record.status == "failed"
    assert "boom" in record.error_message


def test_push_skips_when_successful_record_exists(db, caplog):
    run = _seed_run_with_guide(db)
    existing = SkeletonWeekConfigPush(
        run_id=run.id,
        tenant_id=run.tenant_id,
        week_start=_NOW.date(),
        project_id=1,
        status="succeeded",
        request_payload={"weekStart": "2026-10-17"},
        http_status=200,
        business_code=200,
        response_summary="操作成功",
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)
    client = FakeClient()

    with caplog.at_level(logging.INFO, logger=week_push.logger.name):
        push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    assert client.calls == []
    assert (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .count()
        == 1
    )
    # 幂等跳过不新增行，但日志必须给出已有成功记录 id 与上游原文
    message = " ".join(record.getMessage() for record in caplog.records)
    assert f"record_id={existing.id}" in message
    assert "操作成功" in message


def test_push_failed_record_does_not_block_retry(db):
    run = _seed_run_with_guide(db)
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


def test_push_records_skip_when_client_config_incomplete(db, monkeypatch, caplog):
    """配置未配齐：必须落 failed 记录并写明缺失的配置键名。"""
    run = _seed_run_with_guide(db, project_id=200)

    monkeypatch.setattr(
        week_push,
        "build_copywriting_client_from_settings",
        lambda: None,
    )
    monkeypatch.setattr(
        week_push,
        "missing_copywriting_config_keys",
        lambda: [
            "GEO_GENERATE_COPYWRITING_PASSWORD",
            "GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY",
        ],
    )

    with caplog.at_level(logging.WARNING, logger=week_push.logger.name):
        push_week_config_for_run(db, run_id=run.id, now=_NOW, client=None)

    record = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .one()
    )
    assert record.status == "failed"
    assert record.error_message.startswith("skipped: copywriting_config_incomplete")
    assert "GEO_GENERATE_COPYWRITING_PASSWORD" in record.error_message
    assert "GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY" in record.error_message
    # 跳过记录同样以 run.project_id 记中台 projectId
    assert record.project_id == 200
    # 已组装出的 payload 一并落库，便于核对当时会推什么
    assert record.request_payload["weekStart"] == "2026-10-19"
    message = " ".join(r.getMessage() for r in caplog.records)
    assert "copywriting_config_incomplete" in message
    assert "GEO_GENERATE_COPYWRITING_PASSWORD" in message


def test_push_skip_record_is_deduplicated(db, monkeypatch):
    """同一 run 同一跳过原因只落一行，避免 reconciliation 反复触发刷表。"""
    run = _seed_run_with_guide(db)
    monkeypatch.setattr(
        week_push, "build_copywriting_client_from_settings", lambda: None
    )
    monkeypatch.setattr(
        week_push,
        "missing_copywriting_config_keys",
        lambda: ["GEO_GENERATE_COPYWRITING_PASSWORD"],
    )

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=None)
    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=None)
    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=None)

    assert (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .count()
        == 1
    )


def test_push_records_skip_without_payload(db):
    # run 无 v7 guide → payload None → 不调客户端，但落 failed 记录写明原因
    run = _seed_run(db, project_id=200, status="succeeded")
    client = FakeClient()

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    assert client.calls == []
    record = (
        db.query(SkeletonWeekConfigPush)
        .filter(SkeletonWeekConfigPush.run_id == run.id)
        .one()
    )
    assert record.status == "failed"
    assert record.error_message.startswith("skipped: no_usable_payload")
    assert "status=succeeded" in record.error_message
    assert record.project_id == 200
    assert record.request_payload == {}


def test_push_record_write_failure_swallows(db, monkeypatch):
    run = _seed_run_with_guide(db)
    client = FakeClient()

    def _broken_add(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(db, "add", _broken_add)

    push_week_config_for_run(db, run_id=run.id, now=_NOW, client=client)

    # 不向上抛即通过（客户端已调用，落库失败只吞掉）
    assert len(client.calls) == 1


def test_push_missing_run_returns_without_record(db, caplog):
    """run 不存在时无 projectId 可取：不推送、不落记录、不抛异常。"""
    client = FakeClient()

    with caplog.at_level(logging.WARNING, logger=week_push.logger.name):
        push_week_config_for_run(db, run_id=999999, now=_NOW, client=client)

    assert client.calls == []
    assert db.query(SkeletonWeekConfigPush).count() == 0
    message = " ".join(r.getMessage() for r in caplog.records)
    assert "run missing" in message

"""周报运营复盘输入：追加修订、幂等、授权、引用校验与输入上限。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorProject, TrackedWork
from app.geo_monitoring.weekly_report_input_models import WeeklyReportInput
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
    shutdown_id_generator,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)
UTC_START = WEEK_START.astimezone(timezone.utc)
UTC_END = WEEK_END.astimezone(timezone.utc)
API = "/api/geo-monitoring/projects/{project_id}/reports/weekly-inputs"


@pytest.fixture(autouse=True)
def _enable_confirmation(monkeypatch):
    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ENABLED", "true")
    from app.core.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def weekly_seed(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    try:
        yield seed
    finally:
        shutdown_id_generator()


def _payload(**overrides):
    payload = {
        "baseline_refs": [],
        "publication_coverage": "complete",
        "publications": [],
        "campaigns": [],
        "legacy_promoted_work_ids": [],
        "observations": [],
        "confirmed_actions": [
            {
                "action_key": "a1",
                "finding_key": "f1",
                "owner_role": "optimization_team",
                "deliverable": "补齐西湖串联路线资料",
                "retest_metric": "固定问题的准确路线提及率",
                "confirmation_status": "confirmed",
            }
        ],
        "previous_action_updates": [],
    }
    payload.update(overrides)
    return payload


def _submit(project_id: int, *, base_revision=0, key="k1", payload=None):
    return {
        "period_start": UTC_START.isoformat(),
        "period_end": UTC_END.isoformat(),
        "base_revision": base_revision,
        "submission_key": key,
        "schema_version": 1,
        "payload": payload if payload is not None else _payload(),
    }


def _post(client, project_id: int, body, headers=None):
    return client.post(API.format(project_id=project_id), json=body, headers=headers)


def _get(client, project_id: int, *, headers=None, **params):
    return client.get(API.format(project_id=project_id), params=params, headers=headers)


def test_revision_replay_precedes_base_revision_check(
    client, session_factory, weekly_seed
):
    project_id = weekly_seed["project_id"]
    body = _submit(project_id)
    first = _post(client, project_id, body)
    assert first.json()["code"] == 0
    first_data = first.json()["data"]
    assert first_data["revision_no"] == 1
    assert first_data["base_revision"] == 0
    assert first_data["can_generate"] is True
    assert first_data["confirmed_at"]

    # 客户端丢失响应后用旧 base_revision 重试：同键同内容必须返回原修订
    replay = _post(client, project_id, {**body, "base_revision": 0})
    assert replay.json()["code"] == 0
    replay_data = replay.json()["data"]
    assert replay_data["revision_no"] == 1
    assert replay_data["confirmed_at"] == first_data["confirmed_at"]
    with session_factory() as db:
        rows = db.execute(select(WeeklyReportInput)).scalars().all()
        assert len(rows) == 1


def test_same_key_different_content_conflicts(client, weekly_seed):
    project_id = weekly_seed["project_id"]
    body = _submit(project_id)
    assert _post(client, project_id, body).json()["code"] == 0
    changed = _submit(
        project_id,
        payload=_payload(publication_coverage="partial"),
    )
    resp = _post(client, project_id, changed)
    assert resp.status_code == 409
    assert resp.json()["code"] == 40927


def test_stale_base_revision_conflicts(client, weekly_seed):
    project_id = weekly_seed["project_id"]
    assert _post(client, project_id, _submit(project_id)).json()["code"] == 0
    stale = _submit(project_id, base_revision=0, key="k2")
    resp = _post(client, project_id, stale)
    assert resp.status_code == 409
    assert resp.json()["code"] == 40926


def test_new_revision_appends(client, weekly_seed):
    project_id = weekly_seed["project_id"]
    first = _post(client, project_id, _submit(project_id))
    assert first.json()["data"]["revision_no"] == 1
    second = _post(
        client,
        project_id,
        _submit(project_id, base_revision=1, key="k2"),
    )
    assert second.json()["code"] == 0
    assert second.json()["data"]["revision_no"] == 2
    assert second.json()["data"]["base_revision"] == 1

    latest = _get(
        client,
        project_id,
        period_start=UTC_START.isoformat(),
        period_end=UTC_END.isoformat(),
    )
    assert latest.json()["data"]["revision_no"] == 2
    exact = _get(
        client,
        project_id,
        period_start=UTC_START.isoformat(),
        period_end=UTC_END.isoformat(),
        revision_no=1,
    )
    assert exact.json()["data"]["revision_no"] == 1
    missing = _get(
        client,
        project_id,
        period_start=UTC_START.isoformat(),
        period_end=UTC_END.isoformat(),
        revision_no=9,
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == 40421


def test_invalid_week_and_body_limit(client, weekly_seed):
    project_id = weekly_seed["project_id"]
    bad_week = _submit(project_id)
    bad_week["period_end"] = (UTC_END + timedelta(days=1)).isoformat()
    resp = _post(client, project_id, bad_week)
    assert resp.json()["code"] == 40066

    oversized = _submit(
        project_id,
        payload=_payload(observations=[
            {
                "observation_key": f"o{i}",
                "platform_code": "qwen",
                "observation_kind": "answer_behavior",
                "description": "x" * 1024,
                "claim_status": "observed",
            }
            for i in range(1100)
        ]),
    )
    body = json.dumps(oversized).encode("utf-8")
    assert len(body) > 1_048_576
    resp = client.post(
        API.format(project_id=project_id),
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413
    assert resp.json()["code"] == 41301


def test_references_are_scoped_to_project(client, session_factory, weekly_seed):
    from tests.geo_monitoring.reports._competitive_periodic_seeds import (
        seed_competitive_periodic_project as seed_other,
    )

    project_id = weekly_seed["project_id"]
    other = seed_other(session_factory, report_type="weekly")
    with session_factory() as db:
        other_run_id = other["current_run_ids"][0]
        other_prompt_id = other["prompt_ids"][0]
        work = TrackedWork(
            project_id=other["project_id"],
            title="其他项目作品",
            source_url="https://other.example.com/a",
            normalized_url="https://other.example.com/a",
            url_match_version=1,
            url_match_hash="f" * 64,
            normalized_domain="other.example.com",
            source_type="news_media",
            link_status="normal",
        )
        db.add(work)
        db.commit()
        other_work_id = work.id

    cases = [
        _payload(baseline_refs=[{
            "key": "fixed", "label": "固定基准", "kind": "milestone",
            "selector": "fixed_runs",
            "start_at": UTC_START.isoformat(), "end_at": UTC_END.isoformat(),
            "run_ids": [other_run_id],
        }]),
        _payload(legacy_promoted_work_ids=[other_work_id]),
        _payload(publications=[{
            "entry_key": "pub1", "channel_code": "wechat",
            "platform_post_id": "post-1", "title": "跨项目作品",
            "published_at": UTC_START.isoformat(), "status": "published",
            "tracked_work_id": other_work_id,
        }]),
        _payload(observations=[{
            "observation_key": "o1", "platform_code": "qwen",
            "observation_kind": "answer_behavior",
            "description": "跨项目问题", "claim_status": "observed",
            "prompt_id": other_prompt_id,
        }]),
    ]
    for index, payload in enumerate(cases):
        resp = _post(
            client,
            project_id,
            _submit(project_id, key=f"ref-{index}", payload=payload),
        )
        assert resp.json()["code"] == 40066, payload
        # 非法引用响应不得携带其他项目/资源元数据
        assert str(other["project_id"]) not in resp.text
        assert "other.example.com" not in resp.text


def test_cross_tenant_project_is_not_visible(
    auth_enabled_client, session_factory, monkeypatch
):
    from app.core.config import get_settings

    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS", "1001")
    get_settings.cache_clear()
    with session_factory() as db:
        project = MonitorProject(project_name="跨租户周报输入", status="active", tenant_id=100)
        db.add(project)
        db.commit()
        project_id = project.id

    tenant_b = {"Authorization": "Bearer tenant-b-token"}
    tenant_a = {"Authorization": "Bearer tenant-a-token"}
    body = _submit(project_id)
    assert _post(auth_enabled_client, project_id, body, headers=tenant_b).json()["code"] == 40400
    assert _post(auth_enabled_client, project_id, body, headers=tenant_a).json()["code"] == 0
    visible = _get(
        auth_enabled_client,
        project_id,
        headers=tenant_a,
        period_start=UTC_START.isoformat(),
        period_end=UTC_END.isoformat(),
    )
    assert visible.json()["code"] == 0
    assert visible.json()["data"]["revision_no"] == 1
    hidden = _get(
        auth_enabled_client,
        project_id,
        headers=tenant_b,
        period_start=UTC_START.isoformat(),
        period_end=UTC_END.isoformat(),
    )
    assert hidden.json()["code"] == 40400


def test_confirmation_permission_is_separate_from_project_access(
    auth_enabled_client, monkeypatch, session_factory, weekly_seed
):
    from app.core.config import get_settings

    project_id = weekly_seed["project_id"]
    with session_factory() as db:
        db.get(MonitorProject, project_id).tenant_id = 100
        db.commit()
    tenant_a = {"Authorization": "Bearer tenant-a-token"}
    # 先以具备确认权限的操作者写入一个修订，作为后续读取的既有材料
    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ENABLED", "true")
    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS", "1001")
    get_settings.cache_clear()
    first = _post(auth_enabled_client, project_id, _submit(project_id), headers=tenant_a)
    assert first.json()["code"] == 0

    # 仅项目访问权限不足：确认开关关闭
    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ENABLED", "false")
    get_settings.cache_clear()
    assert get_settings().WEEKLY_OPERATIONS_CONFIRM_ENABLED is False
    resp = _post(auth_enabled_client, project_id, _submit(project_id, key="k8"), headers=tenant_a)
    assert resp.status_code == 403
    assert resp.json()["code"] == 40305
    # GET 仍可读取（项目访问权限）
    visible = _get(
        auth_enabled_client,
        project_id,
        period_start=UTC_START.isoformat(),
        period_end=UTC_END.isoformat(),
        headers=tenant_a,
    )
    assert visible.json()["code"] == 0
    assert visible.json()["data"]["revision_no"] == 1

    # 开启开关但操作者不在确认名单 → 仍拒绝
    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ENABLED", "true")
    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS", "2001")
    get_settings.cache_clear()
    resp = _post(auth_enabled_client, project_id, _submit(project_id, key="k9"), headers=tenant_a)
    assert resp.status_code == 403
    assert resp.json()["code"] == 40305

    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS", "1001")
    get_settings.cache_clear()
    resp = _post(
        auth_enabled_client,
        project_id,
        _submit(project_id, base_revision=1, key="k10"),
        headers=tenant_a,
    )
    assert resp.json()["code"] == 0
    assert resp.json()["data"]["created_by"] == 1001


def test_publication_validation(client, weekly_seed):
    project_id = weekly_seed["project_id"]
    # 发布成功必须有时间和凭证
    missing_evidence = _payload(publications=[{
        "entry_key": "p1", "channel_code": "wechat", "title": "缺凭证",
        "published_at": UTC_START.isoformat(), "status": "published",
    }])
    resp = _post(client, project_id, _submit(project_id, key="p1", payload=missing_evidence))
    assert resp.json()["code"] == 40066

    # 发布成功必须落在提交周
    wrong_week = _payload(publications=[{
        "entry_key": "p2", "channel_code": "wechat", "platform_post_id": "x",
        "title": "错周", "status": "published",
        "published_at": (UTC_START - timedelta(days=3)).isoformat(),
        "evidence_ref": "screenshot-1",
    }])
    resp = _post(client, project_id, _submit(project_id, key="p2", payload=wrong_week))
    assert resp.json()["code"] == 40066

    # 相同渠道+发布物标识但时间冲突 → 拒绝
    conflict = _payload(publications=[
        {
            "entry_key": "p3a", "channel_code": "wechat", "platform_post_id": "same",
            "title": "A", "status": "published",
            "published_at": UTC_START.isoformat(), "evidence_ref": "e1",
        },
        {
            "entry_key": "p3b", "channel_code": "wechat", "platform_post_id": "same",
            "title": "B", "status": "failed",
            "published_at": (UTC_START + timedelta(days=1)).isoformat(),
        },
    ])
    resp = _post(client, project_id, _submit(project_id, key="p3", payload=conflict))
    assert resp.json()["code"] == 40066

    # 完全相同的重复条目按去重处理（不报错，只计一次由事实层负责）
    duplicate = _payload(publications=[
        {
            "entry_key": "p4a", "channel_code": "wechat", "platform_post_id": "dup",
            "title": "A", "status": "published",
            "published_at": UTC_START.isoformat(), "evidence_ref": "e1",
        },
        {
            "entry_key": "p4b", "channel_code": "wechat", "platform_post_id": "dup",
            "title": "A", "status": "published",
            "published_at": UTC_START.isoformat(), "evidence_ref": "e1",
        },
    ])
    resp = _post(client, project_id, _submit(project_id, key="p4", payload=duplicate))
    assert resp.json()["code"] == 0


def test_confirmed_zero_differs_from_unknown(client, session_factory, weekly_seed):
    project_id = weekly_seed["project_id"]
    zero = _post(
        client,
        project_id,
        _submit(project_id, key="zero",
                payload=_payload(publication_coverage="complete", publications=[])),
    )
    assert zero.json()["code"] == 0
    assert zero.json()["data"]["payload"]["publication_coverage"] == "complete"
    assert zero.json()["data"]["payload"]["publications"] == []

    unknown = _post(
        client,
        project_id,
        _submit(project_id, base_revision=1, key="unknown",
                payload=_payload(publication_coverage="unknown", publications=[])),
    )
    assert unknown.json()["code"] == 0
    assert unknown.json()["data"]["payload"]["publication_coverage"] == "unknown"


def test_concurrent_append_only_one_row(session_factory, weekly_seed):
    """两个会话同时以 base_revision=0 追加：只成功一个，败方 40926。

    SQLite 无行锁语义，由项目行锁 + 唯一约束兜底；PostgreSQL 并发验证见交付说明。
    """
    from app.geo_monitoring.services.weekly_report_inputs import (
        append_weekly_report_input,
    )
    from app.geo_monitoring.weekly_report_input_schemas import (
        WeeklyReportInputSubmit,
    )

    project_id = weekly_seed["project_id"]
    request = WeeklyReportInputSubmit.model_validate(_submit(project_id))

    with session_factory() as db1, session_factory() as db2:
        first = append_weekly_report_input(db1, project_id, request)
        assert first.revision_no == 1
        with pytest.raises(BusinessException) as exc:
            append_weekly_report_input(
                db2,
                project_id,
                request.model_copy(update={"submission_key": "k-other"}),
            )
        assert exc.value.code == 40926

    with session_factory() as db:
        rows = db.execute(select(WeeklyReportInput)).scalars().all()
        assert len(rows) == 1

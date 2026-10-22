"""手动触发骨架周配置推送中台：服务编排与 API 契约。

SPEC「2026-10-17-骨架周配置推送中台」D12 / §5.1（2026-10-22 新增）：

- 按 run_id 指定 run，固定绕过成功幂等强制重推，每次落新推送记录；
- 同步执行并返回本次推送记录摘要；
- run 不存在 / 跨项目 → 40400；非终态 / 无可推 payload → 40946；
  中台配置未配齐 → 50346；登录或 PUT 失败 → 50347（data 带记录摘要）。
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_generate.models import (
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonWeekConfigPush,
)
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.copywriting_client import CopywritingPushError
from app.geo_generate.services.skeleton.week_push import push_week_config_manually
from tests.geo_generate.skeleton.conftest import _create_project, _seed_run

_NOW = datetime(2026, 10, 22, 12, 0, 0)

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
        self.result = result or (200, {"code": 200, "msg": "操作成功"})
        self.exc = exc
        self.calls: list[dict] = []

    def put_week_config(self, *, project_id: int, payload: dict):
        self.calls.append({"project_id": project_id, "payload": payload})
        if self.exc is not None:
            raise self.exc
        return self.result


def _seed_guide(db, *, run, domain: str = "tw.trip.com") -> None:
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain=domain,
        article_type_code="form_howto",
        article_subtype_code="guide_single_day",
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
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


def _seed_manual_target(
    db,
    *,
    name: str = "push-manual",
    status: str = "succeeded",
    params: dict | None = None,
    with_guide: bool = True,
    analysis_reason: str | None = None,
):
    project = _create_project(db, name=name, tenant_id=9)
    run = _seed_run(
        db,
        project_id=project.id,
        tenant_id=9,
        status=status,
        combo_total=1,
        combo_succeeded=1,
        params=params or {"week_start": "2026-10-19"},
        analysis_reason=analysis_reason,
    )
    if with_guide:
        _seed_guide(db, run=run)
    return project, run


def _count_pushes(db, *, run_id: int) -> int:
    rows = db.execute(
        select(SkeletonWeekConfigPush).where(SkeletonWeekConfigPush.run_id == run_id)
    ).scalars()
    return len(list(rows))


def _url(project_id: int, run_id: int) -> str:
    return (
        f"/api/geo-generate/projects/{project_id}"
        f"/skeleton-analysis-runs/{run_id}/week-config-push"
    )


# ---- 服务层 -------------------------------------------------------------


def test_manual_push_repushes_succeeded_run(db):
    """已成功推送的 run 仍强制重推，并新增一条 succeeded 记录。"""
    project, run = _seed_manual_target(db)
    db.add(
        SkeletonWeekConfigPush(
            run_id=run.id,
            tenant_id=run.tenant_id,
            week_start=_NOW.date(),
            project_id=project.id,
            status="succeeded",
            request_payload={"weekStart": "2026-10-19"},
            http_status=200,
            business_code=200,
            response_summary="操作成功",
        )
    )
    db.commit()
    client = FakeClient()

    record = push_week_config_manually(
        db,
        run_id=run.id,
        project_id=project.id,
        now=_NOW,
        client=client,
    )

    assert record.status == "succeeded"
    assert record.project_id == project.id
    assert len(client.calls) == 1
    assert client.calls[0]["payload"] == record.request_payload
    assert _count_pushes(db, run_id=run.id) == 2


def test_manual_push_missing_run_maps_40400(db):
    project = _create_project(db, name="push-manual-missing", tenant_id=9)

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=999999, project_id=project.id, now=_NOW, client=FakeClient()
        )

    assert ei.value.code == 40400
    assert ei.value.message == "骨架分析任务不存在"


def test_manual_push_cross_project_maps_40400(db):
    """run 不属于路径项目时按不存在处理，防止跨项目推送。"""
    project, run = _seed_manual_target(db)
    other = _create_project(db, name="push-manual-other", tenant_id=9)

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=run.id, project_id=other.id, now=_NOW, client=FakeClient()
        )

    assert ei.value.code == 40400
    assert ei.value.data is None


def test_manual_push_non_terminal_maps_40946(db):
    project, run = _seed_manual_target(db, status="running")

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=run.id, project_id=project.id, now=_NOW, client=FakeClient()
        )

    assert ei.value.code == 40946
    assert ei.value.status_code == 409
    assert ei.value.data == {"id": run.id, "status": "running"}


def test_manual_push_without_payload_maps_40946(db):
    project, run = _seed_manual_target(db, with_guide=False)

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=run.id, project_id=project.id, now=_NOW, client=FakeClient()
        )

    assert ei.value.code == 40946
    assert ei.value.message == "暂无可推送的骨架分析结果"


def test_manual_push_analysis_reason_missing_maps_40946(db):
    project, run = _seed_manual_target(
        db,
        params={"week_start": "2026-10-19", "run_analysis_version": 1},
        analysis_reason=None,
    )

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=run.id, project_id=project.id, now=_NOW, client=FakeClient()
        )

    assert ei.value.code == 40946
    assert "分析理由" in ei.value.message


def test_manual_push_unconfigured_maps_50346(db, monkeypatch):
    project, run = _seed_manual_target(db)
    monkeypatch.setattr(
        week_push, "build_copywriting_client_from_settings", lambda: None
    )
    monkeypatch.setattr(
        week_push,
        "missing_copywriting_config_keys",
        lambda: ["GEO_GENERATE_COPYWRITING_PASSWORD"],
    )

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=run.id, project_id=project.id, now=_NOW
        )

    assert ei.value.code == 50346
    assert ei.value.status_code == 503
    assert ei.value.data == {"missing_keys": ["GEO_GENERATE_COPYWRITING_PASSWORD"]}
    assert _count_pushes(db, run_id=run.id) == 0


def test_manual_push_upstream_failure_maps_50347(db):
    project, run = _seed_manual_target(db)
    client = FakeClient(
        exc=CopywritingPushError(
            "copywriting step=put_week_config business_code=500",
            http_status=200,
            business_code=500,
            upstream_message="GEO项目未绑定当前租户的有效景区",
            response_body='{"code":500,"msg":"GEO项目未绑定当前租户的有效景区"}',
        )
    )

    with pytest.raises(BusinessException) as ei:
        push_week_config_manually(
            db, run_id=run.id, project_id=project.id, now=_NOW, client=client
        )

    assert ei.value.code == 50347
    assert ei.value.status_code == 503
    data = ei.value.data
    assert data["status"] == "failed"
    assert data["business_code"] == 500
    assert data["record_id"]
    assert "upstream_response" in data["error_message"]
    assert _count_pushes(db, run_id=run.id) == 1


# ---- API 层 -------------------------------------------------------------


def test_api_manual_push_success(client, db, monkeypatch):
    project, run = _seed_manual_target(db, name="push-manual-api")
    fake = FakeClient()
    monkeypatch.setattr(
        week_push, "build_copywriting_client_from_settings", lambda: fake
    )

    response = client.post(_url(project.id, run.id))

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == run.id
    assert data["project_id"] == project.id
    assert data["week_start"] == "2026-10-19"
    assert data["status"] == "succeeded"
    assert data["http_status"] == 200
    assert data["business_code"] == 200
    assert data["response_summary"] == "操作成功"
    assert data["error_message"] is None
    assert data["record_id"] > 0
    assert len(fake.calls) == 1


def test_api_manual_push_missing_run(client, db):
    project = _create_project(db, name="push-manual-api-missing", tenant_id=9)

    response = client.post(_url(project.id, 999999))

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 40400
    assert body["message"] == "骨架分析任务不存在"


def test_api_manual_push_non_terminal(client, db):
    project, run = _seed_manual_target(
        db, name="push-manual-api-running", status="running"
    )

    response = client.post(_url(project.id, run.id))

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40946
    assert body["data"] == {"id": run.id, "status": "running"}


def test_api_manual_push_unconfigured(client, db, monkeypatch):
    project, run = _seed_manual_target(db, name="push-manual-api-unconfigured")
    monkeypatch.setattr(
        week_push, "build_copywriting_client_from_settings", lambda: None
    )
    monkeypatch.setattr(
        week_push,
        "missing_copywriting_config_keys",
        lambda: ["GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY"],
    )

    response = client.post(_url(project.id, run.id))

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == 50346
    assert body["data"] == {
        "missing_keys": ["GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY"]
    }


def test_api_manual_push_upstream_failure(client, db, monkeypatch):
    project, run = _seed_manual_target(db, name="push-manual-api-failed")
    fake = FakeClient(
        exc=CopywritingPushError(
            "copywriting step=login network error",
            http_status=None,
            business_code=None,
        )
    )
    monkeypatch.setattr(
        week_push, "build_copywriting_client_from_settings", lambda: fake
    )

    response = client.post(_url(project.id, run.id))

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == 50347
    assert body["data"]["status"] == "failed"
    assert body["data"]["record_id"] > 0
    assert "login network error" in body["data"]["error_message"]

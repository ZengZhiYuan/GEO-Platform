from __future__ import annotations

from datetime import datetime, timedelta, timezone
import inspect
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import openpyxl
import pytest
import xlrd
import xlwt
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.core.exceptions import BusinessException
from app.geo_monitoring.api.work_citation_tracking import import_tracked_works
from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
from app.geo_monitoring.services import work_citation_files
from app.geo_monitoring.services import work_citation_tracking
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    DomainSourceType,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories.brand_facts import freeze_run_brand_scope
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key


def test_citation_tracking_openapi_exposes_typed_json_and_file_responses(
    client,
) -> None:
    """防止前端交接退化为任意 object，或文件接口丢失二进制媒体类型。"""
    paths = client.get("/openapi.json").json()["paths"]
    base = "/api/geo-monitoring/projects/{project_id}/citation-tracking"
    json_operations = (
        ("get", f"{base}/summary"),
        ("get", f"{base}/works"),
        ("post", f"{base}/works/batch"),
        ("post", f"{base}/works/status/batch"),
        ("patch", f"{base}/works/urls/batch"),
        ("post", f"{base}/works/import"),
        ("get", f"{base}/works/{{work_id}}"),
        ("get", f"{base}/works/{{work_id}}/citations"),
        ("delete", f"{base}/works/{{work_id}}"),
    )
    for method, path in json_operations:
        schema = paths[path][method]["responses"]["200"]["content"]["application/json"][
            "schema"
        ]
        assert "$ref" in schema, (method, path, schema)

    template_content = paths[f"{base}/works/import-template"]["get"]["responses"][
        "200"
    ]["content"]
    assert "application/vnd.ms-excel" in template_content
    assert (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        in template_content
    )
    export_content = paths[f"{base}/works/export"]["get"]["responses"]["200"]["content"]
    assert (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        in export_content
    )


def test_import_handler_runs_blocking_parser_and_database_work_in_threadpool() -> None:
    assert not inspect.iscoroutinefunction(import_tracked_works)


def test_mentioned_brand_identity_is_required_in_openapi(client) -> None:
    schema = client.get("/openapi.json").json()["components"]["schemas"][
        "MentionedBrandRead"
    ]
    assert "brand_identity_id" in schema["required"]
    assert schema["properties"]["brand_identity_id"] == {
        "type": "integer",
        "title": "Brand Identity Id",
    }


def _xlsx_bytes(rows: list[tuple[str, str]]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题"])
    for url, title in rows:
        sheet.append([url, title])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _upload_import_xlsx(client, project_id: int, rows: list[tuple[str, str]]):
    return client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "works.xlsx",
                _xlsx_bytes(rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def _create_work(client, project_id: int, *, url: str, title: str = "测试文章") -> dict:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={"items": [{"title": title, "url": url}]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    return body["data"]["items"][0]


def _seed_domain_source_type(db, *, domain: str, source_type: str) -> None:
    from app.geo_monitoring.services.domain_source_types import CLASSIFIER_VERSION

    db.add(
        DomainSourceType(
            domain=domain,
            source_type=source_type,
            classification_source="llm",
            classifier_version=CLASSIFIER_VERSION,
            model_name="test-model",
            classified_at=datetime.now(timezone.utc),
        )
    )
    db.commit()


# ---------------------------------------------------------------------------
# Task 1：批量作品状态查询
# ---------------------------------------------------------------------------


def test_batch_work_status_returns_requested_order_and_exact_fields(
    client, project_id, session_factory
) -> None:
    first = _create_work(
        client, project_id, url="https://example.com/status/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://example.com/status/second", title="作品二"
    )
    with session_factory() as db:
        db.get(TrackedWork, first["id"]).link_status = "invalid"
        db.get(TrackedWork, second["id"]).link_status = "normal"
        db.commit()

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/status/batch",
        json={"work_ids": [second["id"], first["id"]]},
    )
    body = response.json()
    assert body["code"] == 0, body
    assert [item["work_id"] for item in body["data"]["items"]] == [
        second["id"], first["id"]
    ]
    assert body["data"]["items"][0] == {
        "work_id": second["id"],
        "title": "作品二",
        "url": "https://example.com/status/second",
        "link_status": "normal",
    }
    assert set(body["data"]["items"][1]) == {
        "work_id", "title", "url", "link_status"
    }


def test_batch_work_status_rejects_partial_result(client, project_id) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/status/visible"
    )
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/status/batch",
        json={"work_ids": [work["id"], work["id"] + 10_000]},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 40400
    assert response.json()["data"] is None


# ---------------------------------------------------------------------------
# Task 2：批量修改作品 URL 的核心原子事务
# ---------------------------------------------------------------------------


def test_batch_update_work_urls_replaces_primary_urls_and_active_aliases(
    client, project_id, session_factory, monkeypatch
) -> None:
    first = _create_work(
        client, project_id, url="https://old.example.com/works/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://old.example.com/works/second", title="作品二"
    )
    redirect_key = build_citation_url_match_key(
        "https://redirect.example.com/works/first"
    )
    assert redirect_key is not None
    with session_factory() as db:
        work = db.get(TrackedWork, first["id"])
        work.link_status = "normal"
        work.last_http_status = 200
        work.last_checked_at = datetime.now(timezone.utc)
        work.consecutive_failures = 2
        work.resolved_url = redirect_key.normalized_url
        work.canonical_url = redirect_key.normalized_url
        db.add(
            TrackedWorkUrlAlias(
                project_id=project_id,
                work_id=first["id"],
                alias_type="redirect",
                url=redirect_key.normalized_url,
                normalized_url=redirect_key.normalized_url,
                url_match_version=redirect_key.version,
                url_match_hash=redirect_key.sha256,
                discovered_at=datetime.now(timezone.utc),
            )
        )
        db.commit()

    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda _work_id: None,
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={
            "items": [
                {"work_id": second["id"], "url": "https://new.example.com/works/second"},
                {"work_id": first["id"], "url": "https://new.example.com/works/first"},
            ]
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["updated_count"] == 2
    assert [item["work_id"] for item in body["data"]["items"]] == [
        second["id"],
        first["id"],
    ]
    assert all(item["link_status"] == "checking" for item in body["data"]["items"])
    assert body["data"]["items"][1]["url"] == "https://new.example.com/works/first"

    with session_factory() as db:
        stored = db.get(TrackedWork, first["id"])
        assert stored.source_url == "https://new.example.com/works/first"
        assert stored.normalized_url == "https://new.example.com/works/first"
        assert stored.normalized_domain == "new.example.com"
        assert stored.source_name == "new.example.com"
        assert stored.link_status == "checking"
        assert stored.last_http_status is None
        assert stored.last_checked_at is None
        assert stored.next_check_at is None
        assert stored.link_check_dispatch_token is None
        assert stored.consecutive_failures == 0
        assert stored.check_error_code is None
        assert stored.resolved_url is None
        assert stored.canonical_url is None
        aliases = list(
            db.execute(
                select(TrackedWorkUrlAlias).where(
                    TrackedWorkUrlAlias.work_id == first["id"]
                )
            ).scalars()
        )
        active = [alias for alias in aliases if not alias.is_deleted]
        assert len(active) == 1
        assert active[0].alias_type == "submitted"
        assert active[0].url == "https://new.example.com/works/first"
        assert active[0].normalized_url == "https://new.example.com/works/first"
        assert all(alias.deleted_at is not None for alias in aliases if alias.is_deleted)


def test_batch_update_work_url_reclassifies_changed_domain_without_llm(
    client, project_id, session_factory, monkeypatch
) -> None:
    work = _create_work(
        client, project_id, url="https://old.example.com/classify", title="分类作品"
    )
    with session_factory() as db:
        _seed_domain_source_type(
            db,
            domain="cached.example.com",
            source_type="news_media",
        )
    monkeypatch.setattr(
        work_citation_tracking,
        "create_agent_llm_client",
        lambda *args, **kwargs: pytest.fail("URL 更新接口不得同步调用 LLM"),
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={
            "items": [
                {
                    "work_id": work["id"],
                    "url": "https://cached.example.com/new-location",
                }
            ]
        },
    ).json()
    assert response["code"] == 0, response
    with session_factory() as db:
        stored = db.get(TrackedWork, work["id"])
        assert stored.source_type == "news_media"
        assert stored.source_classifier_version is not None
        assert stored.normalized_domain == "cached.example.com"


# ---------------------------------------------------------------------------
# Task 3：链接检查投递与引用投影代际
# ---------------------------------------------------------------------------


def test_batch_url_update_advances_projection_only_when_match_key_changes(
    client, project_id, session_factory, monkeypatch
) -> None:
    from app.geo_monitoring.models import WorkCitationWorkProjectionState

    _enable_work_projection(monkeypatch)
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda _work_id: None,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_dispatch."
        "kick_work_citation_projection_dispatch",
        lambda: None,
    )
    try:
        created = _create_work(
            client, project_id, url="https://example.com/projection/original"
        )
        work_id = created["id"]
        changed = client.patch(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
            json={
                "items": [
                    {
                        "work_id": work_id,
                        "url": "https://example.com/projection/changed",
                    }
                ]
            },
        ).json()
        assert changed["code"] == 0, changed
        assert changed["data"]["projection_pending_count"] == 1
        with session_factory() as db:
            state = db.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id == work_id
                )
            ).scalar_one()
            assert state.requested_generation == 2
            assert state.request_reason == "url_updated"
            assert state.operation == "rebuild"
            assert state.priority == 2
            generation = state.requested_generation

        same_key = client.patch(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
            json={
                "items": [
                    {
                        "work_id": work_id,
                        "url": "https://EXAMPLE.com/projection/changed#display",
                    }
                ]
            },
        ).json()
        assert same_key["code"] == 0, same_key
        assert same_key["data"]["projection_pending_count"] == 0
        with session_factory() as db:
            state = db.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id == work_id
                )
            ).scalar_one()
            assert state.requested_generation == generation
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()


def test_batch_url_update_link_check_send_failure_keeps_committed_change(
    client, project_id, session_factory, monkeypatch
) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/update/send-old"
    )

    def _send_fails(_work_id: int) -> None:
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        _send_fails,
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={
            "items": [
                {
                    "work_id": work["id"],
                    "url": "https://example.com/update/send-new",
                }
            ]
        },
    ).json()
    assert response["code"] == 0, response
    assert response["data"]["link_check_queued"] is False
    with session_factory() as db:
        stored = db.get(TrackedWork, work["id"])
        assert stored.source_url == "https://example.com/update/send-new"
        assert stored.link_status == "checking"


# ---------------------------------------------------------------------------
# Task 4：批量校验、隔离、并发与 OpenAPI 契约
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "method", "payload", "expected_code", "expected_reason"),
    [
        ("status/batch", "post", {"work_ids": []}, 422, None),
        ("status/batch", "post", {"work_ids": [1, 1]}, 42215, "duplicate_work_id"),
        (
            "urls/batch",
            "patch",
            {"items": [{"work_id": 1, "url": "ftp://example.com/a"}]},
            42215,
            "invalid_url",
        ),
        (
            "urls/batch",
            "patch",
            {
                "items": [
                    {"work_id": 1, "url": "https://example.com/a"},
                    {"work_id": 1, "url": "https://example.com/b"},
                ]
            },
            42215,
            "duplicate_work_id",
        ),
        (
            "urls/batch",
            "patch",
            {
                "items": [
                    {"work_id": 1, "url": "https://EXAMPLE.com/a#one"},
                    {"work_id": 2, "url": "https://example.com/a#two"},
                ]
            },
            42215,
            "duplicate_url_in_batch",
        ),
    ],
)
def test_work_batch_endpoints_validate_payloads(
    client,
    project_id,
    path,
    method,
    payload,
    expected_code,
    expected_reason,
) -> None:
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    body = response.json()
    assert body["code"] == expected_code, body
    if expected_reason is not None:
        assert body["data"]["errors"][0]["reason"] == expected_reason


@pytest.mark.parametrize("path", ["status/batch", "urls/batch"])
def test_work_batch_endpoints_reject_more_than_100_items(
    client, project_id, path
) -> None:
    if path == "status/batch":
        method = "post"
        payload = {"work_ids": list(range(1, 102))}
    else:
        method = "patch"
        payload = {
            "items": [
                {"work_id": index, "url": f"https://example.com/{index}"}
                for index in range(1, 102)
            ]
        }
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    assert response.json()["code"] == 422, response.json()


def test_batch_url_update_rejects_swap_and_rolls_back_all_items(
    client, project_id, session_factory
) -> None:
    first = _create_work(
        client, project_id, url="https://example.com/swap/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://example.com/swap/second", title="作品二"
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={
            "items": [
                {"work_id": first["id"], "url": second["source_url"]},
                {"work_id": second["id"], "url": first["source_url"]},
            ]
        },
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40944
    assert body["data"]["errors"][0]["reason"] == "duplicate_in_project"
    assert body["data"]["errors"][0]["row_no"] == 1
    with session_factory() as db:
        assert db.get(TrackedWork, first["id"]).source_url == first["source_url"]
        assert db.get(TrackedWork, second["id"]).source_url == second["source_url"]


def test_batch_url_update_rejects_url_occupied_by_other_work_alias(
    client, project_id, session_factory
) -> None:
    first = _create_work(
        client, project_id, url="https://example.com/occupied/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://example.com/occupied/second", title="作品二"
    )
    holder = _create_work(
        client, project_id, url="https://example.com/occupied/holder", title="作品三"
    )
    occupied_key = build_citation_url_match_key(
        "https://example.com/occupied/redirect-target"
    )
    assert occupied_key is not None
    with session_factory() as db:
        db.add(
            TrackedWorkUrlAlias(
                project_id=project_id,
                work_id=holder["id"],
                alias_type="redirect",
                url=occupied_key.normalized_url,
                normalized_url=occupied_key.normalized_url,
                url_match_version=occupied_key.version,
                url_match_hash=occupied_key.sha256,
                discovered_at=datetime.now(timezone.utc),
            )
        )
        db.commit()

    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={
            "items": [
                {"work_id": first["id"], "url": "https://example.com/occupied/moved"},
                {"work_id": second["id"], "url": occupied_key.normalized_url},
            ]
        },
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40944
    assert body["data"]["errors"][0]["reason"] == "duplicate_in_project"
    assert body["data"]["errors"][0]["row_no"] == 2
    with session_factory() as db:
        # 整批回滚：同批次中先出现的合法项也不得落库
        assert db.get(TrackedWork, first["id"]).source_url == first["source_url"]
        assert db.get(TrackedWork, second["id"]).source_url == second["source_url"]


@pytest.mark.parametrize("method", ["post", "patch"])
def test_work_batch_endpoints_reject_cross_project_work(
    client, project_id, session_factory, method
) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/batch-isolation/source"
    )
    other_project_id = _create_project(session_factory, name="批量接口隔离项目")
    if method == "post":
        path = "status/batch"
        payload = {"work_ids": [work["id"]]}
    else:
        path = "urls/batch"
        payload = {
            "items": [
                {
                    "work_id": work["id"],
                    "url": "https://example.com/batch-isolation/changed",
                }
            ]
        }
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{other_project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    assert response.json()["code"] == 40400, response.json()
    with session_factory() as db:
        assert db.get(TrackedWork, work["id"]).source_url == work["source_url"]


@pytest.mark.parametrize("method", ["post", "patch"])
def test_work_batch_endpoints_reject_soft_deleted_work(
    client, project_id, session_factory, method
) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/batch-deleted/source"
    )
    deleted = client.delete(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}"
    )
    assert deleted.json()["code"] == 0, deleted.json()

    if method == "post":
        path = "status/batch"
        payload = {"work_ids": [work["id"]]}
    else:
        path = "urls/batch"
        payload = {
            "items": [
                {
                    "work_id": work["id"],
                    "url": "https://example.com/batch-deleted/changed",
                }
            ]
        }
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    assert response.json()["code"] == 40400, response.json()
    with session_factory() as db:
        assert db.get(TrackedWork, work["id"]).source_url == work["source_url"]


@pytest.mark.parametrize("method", ["post", "patch"])
def test_work_batch_endpoints_ignore_work_owned_by_another_tenant(
    auth_enabled_client, session_factory, method
) -> None:
    headers = {"Authorization": "Bearer tenant-a-token"}
    project_id = _create_project(session_factory, name="批量接口租户隔离", tenant_id=100)
    created = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        headers=headers,
        json={
            "items": [
                {
                    "title": "被篡改租户的作品",
                    "url": "https://example.com/batch-tenant/source",
                }
            ]
        },
    ).json()
    work_id = created["data"]["items"][0]["id"]
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        aliases = db.execute(
            select(TrackedWorkUrlAlias).where(TrackedWorkUrlAlias.work_id == work_id)
        ).scalars()
        work.tenant_id = 200
        for alias in aliases:
            alias.tenant_id = 200
        db.commit()

    if method == "post":
        path = "status/batch"
        payload = {"work_ids": [work_id]}
    else:
        path = "urls/batch"
        payload = {
            "items": [
                {
                    "work_id": work_id,
                    "url": "https://example.com/batch-tenant/changed",
                }
            ]
        }
    response = getattr(auth_enabled_client, method)(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{path}",
        headers=headers,
        json=payload,
    )
    assert response.json()["code"] == 40400, response.json()
    with session_factory() as db:
        assert (
            db.get(TrackedWork, work_id).source_url
            == "https://example.com/batch-tenant/source"
        )


def test_work_batch_endpoints_available_on_v1_prefix_only(client, project_id) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/batch-prefix/source", title="前缀作品"
    )
    status_response = client.post(
        f"/api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/status/batch",
        json={"work_ids": [work["id"]]},
    )
    assert status_response.status_code == 200, status_response.text
    assert status_response.json()["code"] == 0, status_response.json()

    update_response = client.patch(
        f"/api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={
            "items": [
                {"work_id": work["id"], "url": "https://example.com/batch-prefix/moved"}
            ]
        },
    )
    assert update_response.status_code == 200, update_response.text
    assert update_response.json()["code"] == 0, update_response.json()

    for method, path, payload in (
        ("post", "status/batch", {"work_ids": [work["id"]]}),
        (
            "patch",
            "urls/batch",
            {"items": [{"work_id": work["id"], "url": "https://example.com/x"}]},
        ),
    ):
        removed = getattr(client, method)(
            f"/api/geo-generate/projects/{project_id}/citation-tracking/works/{path}",
            json=payload,
        )
        assert removed.status_code == 404, (method, path, removed.text)


def test_work_batch_openapi_uses_explicit_models(client) -> None:
    openapi = client.get("/openapi.json").json()
    paths = openapi["paths"]
    base = "/api/geo-monitoring/projects/{project_id}/citation-tracking/works"
    status_operation = paths[f"{base}/status/batch"]["post"]
    update_operation = paths[f"{base}/urls/batch"]["patch"]
    assert status_operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TrackedWorkBatchStatusRequest"
    }
    assert update_operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TrackedWorkBatchUrlUpdateRequest"
    }
    item_schema = openapi["components"]["schemas"]["TrackedWorkBatchStatusItem"]
    assert set(item_schema["properties"]) == {
        "work_id", "title", "url", "link_status"
    }


def test_batch_url_update_maps_concurrent_unique_conflict(
    db, project_id, monkeypatch
) -> None:
    from sqlalchemy.exc import IntegrityError

    from app.geo_monitoring.work_citation_schemas import (
        TrackedWorkCreateInput,
        TrackedWorkUrlUpdateItem,
    )

    created = work_citation_tracking.create_works(
        db,
        project_id,
        [
            TrackedWorkCreateInput(
                title="并发冲突作品",
                url="https://example.com/concurrent/original",
            )
        ],
    )
    work_id = created["items"][0]["work_id"]
    original_commit = type(db).commit

    def _raise_integrity_error(_session) -> None:
        raise IntegrityError("INSERT", {}, RuntimeError("duplicate"))

    monkeypatch.setattr(type(db), "commit", _raise_integrity_error)
    try:
        with pytest.raises(BusinessException) as exc_info:
            work_citation_tracking.update_work_urls_batch(
                db,
                project_id,
                [
                    TrackedWorkUrlUpdateItem(
                        work_id=work_id,
                        url="https://example.com/concurrent/changed",
                    )
                ],
            )
    finally:
        monkeypatch.setattr(type(db), "commit", original_commit)

    assert exc_info.value.code == 40944
    assert exc_info.value.status_code == 409
    assert exc_info.value.data["errors"][0]["reason"] == "duplicate_concurrent"
    db.expire_all()
    assert (
        db.get(TrackedWork, work_id).source_url
        == "https://example.com/concurrent/original"
    )


def test_batch_create_persists_normalized_title_match_value(
    client, project_id, session_factory
) -> None:
    created = _create_work(
        client,
        project_id,
        title=" 宋城（杭州）\n攻略 ",
        url="https://example.com/title-derived",
    )
    with session_factory() as db:
        work = db.get(TrackedWork, created["work_id"])
        assert work.title == "宋城（杭州）\n攻略"
        assert work.title_match_value == "宋城(杭州) 攻略"


def test_batch_create_classifies_source_type_from_cache(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    created = _create_work(client, project_id, url="https://cached.example.com/article")
    assert created["source_type"] == "news_media"
    assert created["source_type_label"] == "新闻/行业媒体"


def test_batch_create_writes_classifier_version_from_cache(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    _create_work(client, project_id, url="https://cached.example.com/article")
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(TrackedWork.project_id == project_id)
        ).scalar_one()
        assert work.source_type == "news_media"
        assert work.source_classifier_version is not None


def test_batch_create_classifies_project_official_domain(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        project = db.execute(
            select(MonitorProject).where(MonitorProject.id == project_id)
        ).scalar_one()
        project.official_domain = "brand.example.com"
        db.commit()
    created = _create_work(client, project_id, url="https://brand.example.com/article")
    assert created["source_type"] == "enterprise_official"
    assert created["source_type_label"] == "企业/景区官网"


def test_batch_create_classifies_rule_domain(client, project_id) -> None:
    created = _create_work(client, project_id, url="https://www.bilibili.com/video/1")
    assert created["source_type"] == "content_social"


def test_batch_create_defaults_other_when_no_classification(
    client, project_id
) -> None:
    created = _create_work(
        client, project_id, url="https://unknown-example-xyz.com/article"
    )
    assert created["source_type"] == "other"


def test_batch_create_ignores_soft_deleted_cache(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        from app.geo_monitoring.services.domain_source_types import CLASSIFIER_VERSION

        row = DomainSourceType(
            domain="deleted.example.com",
            source_type="news_media",
            classification_source="llm",
            classifier_version=CLASSIFIER_VERSION,
            model_name="test-model",
            classified_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.flush()
        row.is_deleted = True
        db.commit()
    created = _create_work(client, project_id, url="https://deleted.example.com/a")
    assert created["source_type"] == "other"


def test_batch_create_classifies_mixed_domains(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "缓存命中", "url": "https://cached.example.com/a"},
                {"title": "规则命中", "url": "https://bilibili.com/v"},
                {"title": "未命中", "url": "https://unknown-example-xyz.com/c"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["created_count"] == 3
    types = {
        item["source_url"]: item["source_type"]
        for item in body["data"]["items"]
    }
    assert types["https://cached.example.com/a"] == "news_media"
    assert types["https://bilibili.com/v"] == "content_social"
    assert types["https://unknown-example-xyz.com/c"] == "other"


def test_import_classifies_source_type(client, project_id, session_factory) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    response = _upload_import_xlsx(
        client,
        project_id,
        [("https://cached.example.com/imported", "导入作品")],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["created_count"] == 1
    assert body["data"]["items"][0]["source_type"] == "news_media"


def test_import_classifies_unknown_domain_via_llm(client, project_id, monkeypatch) -> None:
    """导入链路：未命中域名经 LLM 分类，响应 source_type 为分类后最终值。"""
    import json

    from app.core.config import get_settings
    from app.geo_monitoring.agents.llm import AgentLLMResult
    from app.geo_monitoring.agents.schemas import (
        DomainSourceTypeLLMItem,
        DomainSourceTypeLLMOutput,
    )
    from app.geo_monitoring.services import work_citation_tracking

    monkeypatch.setenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", "true")
    get_settings.cache_clear()

    class FakeLLM:
        async def generate_structured(self, request):
            items = [
                DomainSourceTypeLLMItem(domain=item["domain"], source_type="content_social")
                for item in json.loads(request.variables["items_json"])
            ]
            return AgentLLMResult(
                parsed=DomainSourceTypeLLMOutput(items=items),
                prompt_version="1.2.0",
                input_metadata={},
                model="fake-model",
                prompt_tokens=None,
                completion_tokens=None,
                raw_text="",
            )

    monkeypatch.setattr(
        work_citation_tracking, "create_agent_llm_client", lambda *a, **k: FakeLLM()
    )
    response = _upload_import_xlsx(
        client, project_id, [("https://llm-import.example.com/p", "导入作品")]
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["created_count"] == 1
    assert body["data"]["items"][0]["source_type"] == "content_social"


def test_import_creates_works_with_default_checking_link_status(
    client, project_id
) -> None:
    """批量导入新建作品默认 link_status=checking（与手动新增一致，待检查）。"""
    response = _upload_import_xlsx(
        client,
        project_id,
        [("https://example.com/import-default-checking", "导入作品")],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    item = body["data"]["items"][0]
    assert item["link_status"] == "checking"
    assert item["link_status_label"] == "待检查"


def test_create_keeps_checking_and_recovery_scan_repairs_enqueue_failure(
    db, session_factory, project_id, monkeypatch
) -> None:
    """直接投递失败时作品已提交并保持 checking；恢复扫描可补派首次检查。"""
    from app.geo_monitoring.services import work_link_checker
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput
    from app.worker.actors.work_link_check import check_tracked_work_link

    runtime_settings = SimpleNamespace(
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_CITATION_PROJECTION_ENABLED=False,
        WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED=False,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
    )

    def _send_fails(_work_id):
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(work_citation_tracking, "get_settings", lambda: runtime_settings)
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: runtime_settings)
    monkeypatch.setattr(check_tracked_work_link, "send", _send_fails)

    result = work_citation_tracking.create_works(
        db,
        project_id,
        [TrackedWorkCreateInput(title="待补派作品", url="https://example.com/pending")],
    )

    assert result["link_check_queued"] is False
    assert result["items"][0]["link_status"] == "checking"
    db.expire_all()
    stored = db.get(TrackedWork, result["items"][0]["work_id"])
    assert stored.link_status == "checking"
    assert stored.last_checked_at is None

    repaired_messages = []
    monkeypatch.setattr(
        check_tracked_work_link,
        "send",
        lambda *args, **kwargs: repaired_messages.append((args, kwargs)),
    )
    dispatched = work_link_checker.work_link_check_scan_callback(
        session_factory=session_factory
    )
    assert dispatched == 1
    assert repaired_messages[0][0][0] == stored.id


def _create_project(
    session_factory,
    *,
    name: str,
    tenant_id: int | None = None,
) -> int:
    """直接构造项目测试前置，避免依赖已封闭的旧 POST /projects。"""
    with session_factory() as db:
        project = MonitorProject(
            project_name=name,
            status="active",
            tenant_id=tenant_id,
        )
        db.add(project)
        db.commit()
        return project.id


def _seed_citation_facts(
    session_factory,
    *,
    project_id: int,
    work_id: int,
    url: str,
    with_match_hash: bool = True,
) -> None:
    with session_factory() as db:
        target = Brand(
            project_id=project_id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project_id,
            brand_name="竞品品牌",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()

        prompt_set = PromptSet(
            project_id=project_id,
            set_name="作品引用测试问题集",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code="work-citation-1",
                prompt_text="测试文章在哪里查看？",
                prompt_type="generic",
                enabled=True,
                sort_order=1,
            ),
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code="work-citation-2",
                prompt_text="测试文章讲了什么？",
                prompt_type="generic",
                enabled=True,
                sort_order=2,
            ),
        ]
        db.add_all(prompts)
        db.add_all(
            [
                AIPlatform(
                    platform_code="qwen_web",
                    platform_name="通义千问网页",
                    adapter_type="openai_compatible",
                    enabled=True,
                    citation_supported=True,
                    extra_config={
                        "base_platform": "qwen",
                        "base_platform_label": "通义千问",
                        "endpoint_type": "web",
                        "endpoint_label": "网页",
                    },
                ),
                AIPlatform(
                    platform_code="doubao_app",
                    platform_name="豆包手机",
                    adapter_type="openai_compatible",
                    enabled=True,
                    citation_supported=True,
                    extra_config={
                        "base_platform": "doubao",
                        "base_platform_label": "豆包",
                        "endpoint_type": "app",
                        "endpoint_label": "手机",
                    },
                ),
            ]
        )
        db.flush()

        run = MonitorRun(
            run_no="WORK-CITATION-RUN-1",
            project_id=project_id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web", "doubao_app"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 6, 12, 0, 0),
            finished_at=datetime(2026, 8, 6, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        freeze_run_brand_scope(db, run)
        scopes = list(
            db.execute(
                select(RunBrandScope).where(RunBrandScope.run_id == run.id)
            ).scalars()
        )
        target_scope = next(scope for scope in scopes if scope.brand_role == "target")
        competitor_scope = next(
            scope for scope in scopes if scope.brand_role == "competitor"
        )

        collected_times = [
            datetime(2026, 8, 5, 9, 30, 0),
            datetime(2026, 8, 6, 10, 15, 0),
        ]
        observations: list[Observation] = []
        for prompt, platform_code, collected_at in zip(
            prompts,
            ("qwen_web", "doubao_app"),
            collected_times,
            strict=True,
        ):
            observation = Observation(
                id=next_segment_id(),
                project_id=project_id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text="测试回答",
                normalized_text="测试回答",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=collected_at,
            )
            db.add(observation)
            db.flush()
            observations.append(observation)

        key = build_citation_url_match_key(url)
        assert key is not None
        db.add_all(
            [
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=observations[0].id,
                    citation_no=1,
                    title="测试文章",
                    url=url,
                    domain="example.com",
                    normalized_url=key.normalized_url,
                    normalized_domain="example.com",
                    url_match_version=key.version if with_match_hash else None,
                    url_match_hash=key.sha256 if with_match_hash else None,
                    source_type="enterprise_official",
                    site_name="示例官网",
                    quoted_text="引用证据一",
                    is_citation=True,
                ),
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=observations[0].id,
                    citation_no=2,
                    title="同回答重复引用",
                    url=url,
                    domain="example.com",
                    normalized_url=key.normalized_url,
                    normalized_domain="example.com",
                    url_match_version=key.version if with_match_hash else None,
                    url_match_hash=key.sha256 if with_match_hash else None,
                    source_type="enterprise_official",
                    site_name="示例官网",
                    quoted_text="重复证据",
                    is_citation=True,
                ),
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=observations[1].id,
                    citation_no=1,
                    title="测试文章",
                    url=url,
                    domain="example.com",
                    normalized_url=key.normalized_url,
                    normalized_domain="example.com",
                    url_match_version=key.version if with_match_hash else None,
                    url_match_hash=key.sha256 if with_match_hash else None,
                    source_type="enterprise_official",
                    site_name="示例官网",
                    quoted_text="引用证据二",
                    is_citation=True,
                ),
            ]
        )
        db.add_all(
            [
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=observations[0].id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=1,
                    rank_no=1,
                ),
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=observations[0].id,
                    run_brand_scope_id=competitor_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=8,
                    rank_no=2,
                ),
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=observations[1].id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=2,
                    rank_no=1,
                ),
            ]
        )
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.published_at = datetime(2026, 7, 23, 0, 0, 0)
        work.published_at_source = "json_ld"
        work.source_name = "示例官网"
        work.source_type = "enterprise_official"
        work.link_status = "normal"
        db.commit()


def _seed_total_actual_facts(
    session_factory,
    *,
    project_id: int,
    work_ids: dict[str, int],
    projection: bool,
) -> dict:
    """设计第 3 节固定样本：项目总 5/实际 2，作品 A 总 4/实际 2，B 总 1/实际 0。

    ``projection=True`` 时同时写入 Run/作品投影事件与成功状态，供投影读路径。
    """
    with session_factory() as db:
        prompt_set = PromptSet(
            project_id=project_id,
            set_name="总实际双口径问题集",
            version_no="v1",
            status="active",
            prompt_count=3,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"total-actual-{index}",
                prompt_text=f"双口径问题 {index}",
                prompt_type="generic",
                enabled=True,
                sort_order=index,
            )
            for index in (1, 2, 3)
        ]
        db.add_all(prompts)
        db.add_all(
            [
                AIPlatform(
                    platform_code="qwen_web",
                    platform_name="通义千问网页",
                    adapter_type="openai_compatible",
                    enabled=True,
                    citation_supported=True,
                    extra_config={
                        "base_platform": "qwen",
                        "base_platform_label": "通义千问",
                    },
                ),
                AIPlatform(
                    platform_code="doubao_app",
                    platform_name="豆包手机",
                    adapter_type="openai_compatible",
                    enabled=True,
                    citation_supported=True,
                    extra_config={
                        "base_platform": "doubao",
                        "base_platform_label": "豆包",
                    },
                ),
            ]
        )
        db.flush()
        runs: list[MonitorRun] = []
        for run_no, completed_at in (
            ("TOTAL-ACTUAL-RUN-1", datetime(2026, 8, 16, 18, 30, 0)),
            ("TOTAL-ACTUAL-RUN-2", datetime(2026, 8, 17, 18, 30, 0)),
            ("TOTAL-ACTUAL-RUN-3", datetime(2026, 8, 18, 18, 30, 0)),
        ):
            run = MonitorRun(
                run_no=run_no,
                project_id=project_id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web", "doubao_app"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_integrity_status="passed",
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(run)
            db.flush()
            runs.append(run)

        observation_specs = (
            ("o1", runs[0], prompts[0], "qwen_web", datetime(2026, 8, 16, 10, 0, 0)),
            ("o2", runs[0], prompts[1], "doubao_app", datetime(2026, 8, 16, 11, 0, 0)),
            ("o3", runs[1], prompts[0], "qwen_web", datetime(2026, 8, 17, 10, 0, 0)),
            ("o4", runs[2], prompts[2], "doubao_app", datetime(2026, 8, 18, 10, 0, 0)),
        )
        observations: dict[str, Observation] = {}
        for name, run, prompt, platform, collected_at in observation_specs:
            observation = Observation(
                id=next_segment_id(),
                project_id=project_id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform,
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text="测试回答",
                normalized_text="测试回答",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=collected_at,
            )
            db.add(observation)
            db.flush()
            observations[name] = observation

        with db.no_autoflush:
            work_a = db.get(TrackedWork, work_ids["a"])
            work_b = db.get(TrackedWork, work_ids["b"])
            assert work_a is not None and work_b is not None
            key_a = build_citation_url_match_key(work_a.source_url)
            key_b = build_citation_url_match_key(work_b.source_url)
        assert key_a is not None and key_b is not None

        def _add_citation(
            observation: Observation,
            key,
            *,
            is_citation: bool,
            citation_no: int,
        ) -> None:
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    citation_no=citation_no,
                    title="双口径来源",
                    url=key.normalized_url,
                    domain="example.com",
                    normalized_url=key.normalized_url,
                    normalized_domain="example.com",
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    source_type="enterprise_official",
                    site_name="示例官网",
                    quoted_text="引用证据",
                    is_citation=is_citation,
                )
            )

        _add_citation(observations["o1"], key_a, is_citation=True, citation_no=1)
        _add_citation(observations["o2"], key_a, is_citation=False, citation_no=1)
        _add_citation(observations["o3"], key_a, is_citation=True, citation_no=1)
        _add_citation(observations["o3"], key_a, is_citation=False, citation_no=2)
        _add_citation(observations["o4"], key_a, is_citation=False, citation_no=1)
        _add_citation(observations["o4"], key_a, is_citation=False, citation_no=2)
        _add_citation(observations["o2"], key_b, is_citation=False, citation_no=2)
        for work in (work_a, work_b):
            work.published_at = datetime(2026, 8, 1, 0, 0, 0)
            work.published_at_source = "json_ld"
            work.source_name = "示例官网"
            work.source_type = "enterprise_official"
            work.link_status = "normal"
        db.commit()

        if projection:
            from app.geo_monitoring.services.work_citation_projection import (
                replace_run_projection,
            )

            for run in runs:
                replace_run_projection(db, run.id)
            from app.geo_monitoring.models import (
                WorkCitationProjectionState,
                WorkCitationWorkProjectionState,
            )
            from app.geo_monitoring.services.work_citation_projection import (
                CURRENT_WORK_CITATION_PROJECTION_VERSION,
            )

            for run in runs:
                db.add(
                    WorkCitationProjectionState(
                        project_id=project_id,
                        run_id=run.id,
                        status="completed",
                        projection_version=(
                            CURRENT_WORK_CITATION_PROJECTION_VERSION
                        ),
                        source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                        project_timezone_snapshot="Asia/Shanghai",
                        processed_at=datetime(2026, 8, 20, 0, 0, 0),
                    )
                )
            for work_id in work_ids.values():
                db.add(
                    WorkCitationWorkProjectionState(
                        project_id=project_id,
                        work_id=work_id,
                        operation="rebuild",
                        request_reason="backfill",
                        priority=3,
                        status="completed",
                        requested_generation=1,
                        completed_generation=1,
                        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
                        requested_at=datetime(2026, 8, 20, 0, 0, 0),
                        projection_version=(
                            CURRENT_WORK_CITATION_PROJECTION_VERSION
                        ),
                        completed_projection_version=(
                            CURRENT_WORK_CITATION_PROJECTION_VERSION
                        ),
                        coverage_start_at=datetime(2026, 8, 1, 0, 0, 0),
                        coverage_through_at=datetime(2026, 8, 20, 0, 0, 0),
                        source_generation_snapshot=0,
                        completed_at=datetime(2026, 8, 20, 0, 0, 0),
                        processed_at=datetime(2026, 8, 20, 0, 0, 0),
                    )
                )
            db.commit()
    return {"work_ids": work_ids, "project_id": project_id}


@pytest.mark.parametrize("projection_read", [False, True])
def test_total_and_actual_metrics_across_five_json_interfaces(
    client, session_factory, project_id, monkeypatch, projection_read
) -> None:
    """设计第 3 节固定样本在实时/投影两条读路径上的双口径契约。"""
    created = {
        key: _create_work(
            client,
            project_id,
            url=f"https://example.com/total-actual/{key}",
            title=f"作品 {key.upper()}",
        )
        for key in ("a", "b", "c")
    }
    work_ids = {key: item["id"] for key, item in created.items()}
    _seed_total_actual_facts(
        session_factory,
        project_id=project_id,
        work_ids=work_ids,
        projection=projection_read,
    )
    _enable_work_projection(monkeypatch)
    from app.core.config import get_settings

    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_READ_ENABLED",
        "true" if projection_read else "false",
    )
    get_settings.cache_clear()
    params = {
        "start_at": "2026-08-16T00:00:00+08:00",
        "end_at": "2026-08-20T00:00:00+08:00",
    }
    try:
        summary = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
            params=params,
        ).json()
        works = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={**params, "page_size": 10},
        ).json()
        detail = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work_ids['a']}",
            params=params,
        ).json()
        detail_b = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work_ids['b']}",
            params=params,
        ).json()
        evidence = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
            f"{work_ids['a']}/citations",
            params={**params, "page": 1, "page_size": 1},
        ).json()
        trend = None
        if projection_read:
            trend = client.get(
                f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
                f"{work_ids['a']}/trend",
                params=params,
            ).json()
        export = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
            params=params,
        )
    finally:
        get_settings.cache_clear()

    assert summary["code"] == 0, summary
    overview = summary["data"]["overview"]
    assert overview["tracked_work_count"] == 3
    assert overview["cited_work_count"] == 2, overview
    assert overview["actual_cited_work_count"] == 1
    assert overview["citation_count"] == 5
    assert overview["actual_citation_count"] == 2
    assert overview["citing_prompt_count"] == 3
    assert overview["actual_citing_prompt_count"] == 1
    scope = summary["data"]["data_scope"]
    assert scope["has_citation_data"] is True
    assert scope["actual_has_citation_data"] is True
    source = summary["data"]["source_performance"][0]
    assert (
        source["published_work_count"],
        source["cited_work_count"],
        source["actual_cited_work_count"],
        source["citation_count"],
        source["actual_citation_count"],
    ) == (3, 2, 1, 5, 2)

    assert works["code"] == 0, works
    assert works["data"]["total"] == 3
    assert "actual_total" not in works["data"]
    by_id = {item["id"]: item for item in works["data"]["items"]}
    summary_a = by_id[work_ids["a"]]["citation_summary"]
    summary_b = by_id[work_ids["b"]]["citation_summary"]
    summary_c = by_id[work_ids["c"]]["citation_summary"]
    assert (
        summary_a["citation_count"],
        summary_a["actual_citation_count"],
        summary_a["citing_prompt_count"],
        summary_a["actual_citing_prompt_count"],
    ) == (4, 2, 3, 1)
    assert summary_a["remaining_prompt_count"] == 2
    assert summary_a["actual_remaining_prompt_count"] == 0
    platforms_a = {
        platform["base_platform"]: (
            platform["citation_count"],
            platform["actual_citation_count"],
        )
        for platform in summary_a["platforms"]
    }
    assert platforms_a["qwen"] == (2, 2)
    assert platforms_a["doubao"] == (2, 0)
    assert (
        summary_b["citation_count"],
        summary_b["actual_citation_count"],
        summary_b["citing_prompt_count"],
        summary_b["actual_citing_prompt_count"],
    ) == (1, 0, 1, 0)
    assert summary_b["actual_first_cited_at"] is None
    assert summary_b["actual_last_cited_at"] is None
    assert summary_b["actual_citing_prompts_preview"] == []
    assert summary_c is not None
    assert (
        summary_c["citation_count"],
        summary_c["actual_citation_count"],
    ) == (0, 0)
    assert summary_c["actual_first_cited_at"] is None

    assert detail["code"] == 0, detail
    detail_summary = detail["data"]["citation_summary"]
    assert "citation_count" not in detail_summary
    assert "actual_citation_count" not in detail_summary
    assert detail_summary["citation_days"] == 3
    assert detail_summary["actual_citation_days"] == 2
    assert detail_summary["actual_citing_prompt_count"] == 1
    assert len(detail_summary["actual_citing_prompts_preview"]) == 1
    detail_b_summary = detail_b["data"]["citation_summary"]
    assert detail_b_summary["citation_days"] == 1
    assert detail_b_summary["actual_citation_days"] == 0
    assert detail_b_summary["actual_citing_prompt_count"] == 0
    assert detail_b_summary["actual_first_cited_at"] is None
    assert detail_b_summary["actual_citing_prompts_preview"] == []

    assert evidence["code"] == 0, evidence
    assert evidence["data"]["total"] == 4
    assert evidence["data"]["actual_total"] == 2
    first_page_item = evidence["data"]["items"][0]
    assert len(first_page_item["matched_citations"]) == 2
    assert all(
        citation["is_citation"] is False
        for citation in first_page_item["matched_citations"]
    )

    if trend is not None:
        assert trend["code"] == 0, trend
        trend_items = trend["data"]["items"]
        assert sum(item["citation_count"] for item in trend_items) == 4
        assert sum(item["actual_citation_count"] for item in trend_items) == 2
        # 日粒度 Prompt 数只在单日内去重；跨日精确去重由概览/作品摘要承担
        assert max(item["citing_prompt_count"] for item in trend_items) == 2
        assert max(item["actual_citing_prompt_count"] for item in trend_items) == 1
        assert sum(item["matched_citation_count"] for item in trend_items) == 6
        assert sum(
            item["actual_matched_citation_count"] for item in trend_items
        ) == 2

    assert export.status_code == 200, export.text
    workbook = openpyxl.load_workbook(BytesIO(export.content), read_only=True)
    summary_rows = list(workbook["作品汇总"].iter_rows(values_only=True))
    detail_rows = list(workbook["引用明细"].iter_rows(values_only=True))
    summary_headers = list(summary_rows[0])
    detail_headers = list(detail_rows[0])
    assert summary_headers[:14] == [
        "作品标题",
        "作品链接",
        "作者",
        "发布信源",
        "链接状态",
        "发布时间",
        "发布时间来源",
        "创建追踪时间",
        "引用次数",
        "引用问题数",
        "首次引用时间",
        "末次引用时间",
        "引用平台",
        "引用问题预览",
    ]
    assert summary_headers[14:] == [
        "实际引用次数",
        "实际引用问题数",
        "首次实际引用时间",
        "末次实际引用时间",
        "实际引用平台",
        "实际引用问题预览",
    ]
    assert detail_headers[:12] == [
        "作品标题",
        "作品链接",
        "引用时间",
        "数据到达时间",
        "是否晚到",
        "AI 平台",
        "引用问题",
        "回答ID",
        "命中引用链接",
        "引用标题",
        "引用证据",
        "提及品牌",
    ]
    assert detail_headers[12:] == [
        "实际命中引用链接",
        "实际引用标题",
        "实际引用证据",
        "是否实际引用",
    ]
    summary_by_title = {row[0]: row for row in summary_rows[1:]}
    actual_header = {name: index for index, name in enumerate(summary_headers)}
    row_a = summary_by_title["作品 A"]
    row_b = summary_by_title["作品 B"]
    assert row_a[actual_header["引用次数"]] == 4
    assert row_a[actual_header["实际引用次数"]] == 2
    assert row_a[actual_header["引用问题数"]] == 3
    assert row_a[actual_header["实际引用问题数"]] == 1
    assert row_a[actual_header["实际引用平台"]] == "通义千问"
    assert row_a[actual_header["实际引用问题预览"]]
    assert row_b[actual_header["引用次数"]] == 1
    assert row_b[actual_header["实际引用次数"]] == 0
    assert row_b[actual_header["实际引用平台"]] in ("", None)
    detail_header = {name: index for index, name in enumerate(detail_headers)}
    actual_flags = [row[detail_header["是否实际引用"]] for row in detail_rows[1:]]
    assert actual_flags.count("是") == 2
    assert actual_flags.count("否") == 3
    actual_rows = [
        row for row in detail_rows[1:] if row[detail_header["是否实际引用"]] == "是"
    ]
    assert all(
        row[detail_header["实际命中引用链接"]] for row in actual_rows
    )
    assert all(
        row[detail_header["实际引用证据"]] for row in actual_rows
    )


def _seed_works_citation_facts(
    session_factory,
    *,
    project_id: int,
    works: list[dict],
) -> None:
    """单 run 内为多个作品播种引用事实（作品列表排序测试用）。

    works 每项: {"work_id": int, "url": str, "collected_times": list[datetime]}
    每个 collected_time 生成一条引用该作品的 observation 与 1 条 citation。
    每条 observation 独占一个 prompt（平台统一 qwen_web），满足
    geo_observation 的 (run_id, prompt_id, platform_code) 唯一约束。
    不播种品牌/RunBrandScope/ObservationBrand：列表与投影事件构造均不依赖。
    """
    total_observations = sum(len(work["collected_times"]) for work in works)
    with session_factory() as db:
        prompt_set = PromptSet(
            project_id=project_id,
            set_name="作品引用排序测试问题集",
            version_no="v1",
            status="active",
            prompt_count=total_observations,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"work-citation-sort-{index}",
                prompt_text=f"排序测试问题 {index}",
                prompt_type="generic",
                enabled=True,
                sort_order=index,
            )
            for index in range(total_observations)
        ]
        db.add_all(prompts)
        db.flush()
        run = MonitorRun(
            run_no="WORK-CITATION-SORT-RUN-1",
            project_id=project_id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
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
            completed_at=datetime(2026, 8, 6, 12, 0, 0),
            finished_at=datetime(2026, 8, 6, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        prompt_index = 0
        for work in works:
            key = build_citation_url_match_key(work["url"])
            assert key is not None
            for collected_at in work["collected_times"]:
                observation = Observation(
                    id=next_segment_id(),
                    project_id=project_id,
                    run_id=run.id,
                    prompt_id=prompts[prompt_index].id,
                    platform_code="qwen_web",
                    status="success",
                    is_valid=True,
                    contains_brand=True,
                    raw_text="测试回答",
                    normalized_text="测试回答",
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                    collected_at=collected_at,
                )
                prompt_index += 1
                db.add(observation)
                db.flush()
                db.add(
                    ObservationCitation(
                        id=next_segment_id(),
                        observation_id=observation.id,
                        citation_no=1,
                        title="测试文章",
                        url=work["url"],
                        domain="example.com",
                        normalized_url=key.normalized_url,
                        normalized_domain="example.com",
                        url_match_version=key.version,
                        url_match_hash=key.sha256,
                        source_type="enterprise_official",
                        site_name="示例官网",
                        quoted_text="引用证据",
                        is_citation=True,
                    )
                )
        db.commit()


def test_batch_add_list_duplicate_and_route_domain_contract(client, project_id) -> None:
    created = _create_work(
        client,
        project_id,
        url="https://EXAMPLE.com/articles/test#fragment",
    )

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works"
    )
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["id"] == created["id"]
    assert body["data"]["items"][0]["source_url"].endswith("#fragment")
    assert body["data"]["items"][0]["link_status"] == "checking"
    assert body["data"]["items"][0]["link_status_label"] == "待检查"

    monitoring_v1_route = client.get(
        f"/api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works"
    )
    assert monitoring_v1_route.status_code == 200
    assert monitoring_v1_route.json()["data"]["total"] == 1

    removed_generate_route = client.get(
        f"/api/geo-generate/projects/{project_id}/citation-tracking/works"
    )
    assert removed_generate_route.status_code == 404

    duplicate = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "重复文章",
                    "url": "https://example.com/articles/test",
                }
            ]
        },
    )
    assert duplicate.status_code == 200
    duplicate_data = duplicate.json()["data"]
    assert duplicate_data["created_count"] == 0
    assert [item["work_id"] for item in duplicate_data["items"]] == [created["id"]]


def test_batch_create_accepts_title_longer_than_255_characters(
    client, project_id
) -> None:
    title = "长标题" * 130
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={"items": [{"title": title, "url": "https://example.com/long-title"}]},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["items"][0]["title"] == title


def test_work_citation_openapi_does_not_publish_a_title_max_length(client) -> None:
    schema = client.get("/openapi.json").json()["components"]["schemas"][
        "TrackedWorkCreateInput"
    ]

    assert schema["properties"]["title"]["minLength"] == 1
    assert "maxLength" not in schema["properties"]["title"]


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("get", "summary", {}),
        ("get", "works", {}),
        (
            "post",
            "works/batch",
            {
                "json": {
                    "items": [{"title": "关闭状态", "url": "https://example.com/off"}]
                }
            },
        ),
        (
            "post",
            "works/import",
            {
                "files": {
                    "file": ("works.xlsx", b"disabled", "application/octet-stream")
                }
            },
        ),
        ("post", "works/status/batch", {"json": {"work_ids": [1]}}),
        (
            "patch",
            "works/urls/batch",
            {"json": {"items": [{"work_id": 1, "url": "https://example.com/a"}]}},
        ),
        ("get", "works/import-template", {}),
        ("get", "works/export", {}),
        ("get", "works/1", {}),
        ("get", "works/1/citations", {}),
        ("delete", "works/1", {}),
        ("post", "works/1/projection/retry", {}),
    ],
)
def test_feature_flag_hides_all_citation_tracking_routes(
    client, project_id, monkeypatch, method, path, kwargs
) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_CITATION_TRACKING_ENABLED", "false")
    get_settings.cache_clear()
    try:
        response = getattr(client, method)(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/{path}",
            **kwargs,
        )
    finally:
        get_settings.cache_clear()
    assert response.status_code == 200
    assert response.json()["code"] == 40400


def test_delete_soft_deletes_work_aliases_and_allows_readding_url(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/delete-and-readd"
    work = _create_work(client, project_id, url=url, title="待删除作品")

    deleted = client.delete(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}"
    )
    assert deleted.status_code == 200
    assert deleted.json()["data"] == {"work_id": work["id"], "deleted": True}

    with session_factory() as db:
        stored = db.get(TrackedWork, work["id"])
        aliases = list(
            db.execute(
                select(TrackedWorkUrlAlias).where(
                    TrackedWorkUrlAlias.work_id == work["id"]
                )
            ).scalars()
        )
        assert stored is not None
        assert stored.is_deleted is True
        assert stored.deleted_at is not None
        assert aliases
        assert all(
            alias.is_deleted and alias.deleted_at is not None for alias in aliases
        )

    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works"
    ).json()
    assert listed["data"]["total"] == 0

    detail = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}"
    ).json()
    assert detail["code"] == 40400

    second_delete = client.delete(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}"
    ).json()
    assert second_delete["code"] == 40400

    recreated = _create_work(client, project_id, url=url, title="重新追踪作品")
    assert recreated["id"] != work["id"]


def test_delete_rejects_work_from_another_project(
    client, session_factory, project_id
) -> None:
    work = _create_work(
        client,
        project_id,
        url="https://example.com/articles/cross-project-delete",
    )
    other_project_id = _create_project(
        session_factory,
        name="删除隔离项目",
    )

    forbidden = client.delete(
        f"/api/geo-monitoring/projects/{other_project_id}"
        f"/citation-tracking/works/{work['id']}"
    ).json()
    assert forbidden["code"] == 40400

    visible = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}"
    ).json()
    assert visible["code"] == 0


def test_historical_citations_without_hash_use_exact_normalized_url_fallback(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/legacy"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
        with_match_hash=False,
    )

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )
    assert response.json()["data"]["overview"]["citation_count"] == 2


def test_hashless_citation_with_explicit_version_does_not_use_legacy_fallback(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/versioned-without-hash"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
        with_match_hash=False,
    )
    with session_factory() as db:
        citations = list(db.execute(select(ObservationCitation)).scalars())
        for citation in citations:
            citation.url_match_version = 2
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )

    assert response.json()["data"]["overview"]["citation_count"] == 0


def test_historical_hashless_citation_reports_the_matched_alias_type(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/legacy-canonical"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
        with_match_hash=False,
    )
    with session_factory() as db:
        alias = db.execute(
            select(TrackedWorkUrlAlias).where(TrackedWorkUrlAlias.work_id == work["id"])
        ).scalar_one()
        alias.alias_type = "canonical"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/"
        f"{work['id']}/citations",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    ).json()

    matched = [
        citation
        for item in response["data"]["items"]
        for citation in item["matched_citations"]
    ]
    assert matched
    assert {citation["matched_alias_type"] for citation in matched} == {"canonical"}


def test_hash_candidate_requires_full_normalized_url_match(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/hash-candidate"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    with session_factory() as db:
        citations = list(db.execute(select(ObservationCitation)).scalars())
        for citation in citations:
            citation.normalized_url = "https://example.com/articles/different"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )

    assert response.json()["data"]["overview"]["citation_count"] == 0


def test_summary_ignores_alias_whose_work_belongs_to_another_project(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/cross-project-alias"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    other_project_id = _create_project(
        session_factory,
        name="引用隔离项目",
    )
    with session_factory() as db:
        tracked_work = db.get(TrackedWork, work["id"])
        assert tracked_work is not None
        tracked_work.project_id = other_project_id
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )

    assert response.json()["data"]["overview"]["tracked_work_count"] == 0
    assert response.json()["data"]["overview"]["citation_count"] == 0


def test_list_only_aggregates_the_requested_page(
    client, project_id, monkeypatch
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": f"分页作品 {index}",
                    "url": f"https://example.com/paging/{index}",
                }
                for index in range(25)
            ]
        },
    )
    assert response.json()["code"] == 0
    original = work_citation_tracking._load_work_analytics
    loaded_sizes: list[int] = []

    def capture_page(db, works, **kwargs):
        loaded_sizes.append(len(works))
        return original(db, works, **kwargs)

    monkeypatch.setattr(work_citation_tracking, "_load_work_analytics", capture_page)
    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params={"page": 2, "page_size": 10},
    )
    body = listed.json()
    assert body["code"] == 0, body
    assert body["data"]["total"] == 25
    assert loaded_sizes == [10]


def test_list_and_detail_aggregate_without_loading_all_event_rows(
    client,
    session_factory,
    project_id,
    monkeypatch,
) -> None:
    url = "https://example.com/articles/sql-aggregate"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )

    def fail_if_materialized(*args, **kwargs):
        raise AssertionError("列表与详情不应将全部引用事件加载到 Python")

    monkeypatch.setattr(
        work_citation_tracking,
        "_eligible_events",
        fail_if_materialized,
    )
    params = {
        "start_at": "2026-08-01T00:00:00+08:00",
        "end_at": "2026-08-08T00:00:00+08:00",
    }
    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params=params,
    ).json()
    detail = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params=params,
    ).json()

    assert listed["code"] == 0, listed
    assert listed["data"]["items"][0]["citation_summary"]["citation_count"] == 2
    assert detail["code"] == 0, detail
    assert detail["data"]["citation_summary"]["citation_days"] == 2


@pytest.mark.parametrize("read_enabled", [False, True])
@pytest.mark.parametrize("platform_codes", [None, ["molizhishu_doubao_mobile"]])
def test_summary_period_tracked_work_count_uses_created_at(
    client, session_factory, project_id, monkeypatch, read_enabled, platform_codes
) -> None:
    from app.core.config import get_settings

    other_project_id = _create_project(session_factory, name="其他项目")
    start = datetime.fromisoformat("2026-10-15T00:00:00+08:00")
    end = datetime.fromisoformat("2026-10-21T23:59:59.999999+08:00")
    long_start = datetime.fromisoformat("2026-07-24T00:00:00+08:00")
    entries = [
        (project_id, long_start - timedelta(microseconds=1), False),
        (project_id, long_start, False),
        (project_id, start, False),
        (project_id, end - timedelta(microseconds=1), False),
        (project_id, end, False),
        (project_id, start, True),
        (other_project_id, start, False),
    ]
    for index, (owner_id, created_at, deleted) in enumerate(entries):
        work = _create_work(
            client, owner_id, url=f"https://example.com/period-count/{index}"
        )
        with session_factory() as db:
            stored = db.get(TrackedWork, work["id"])
            stored.created_at = created_at.astimezone(timezone.utc)
            # 发布时间刻意与加入追踪时间不同，防止误用 published_at。
            stored.published_at = start if index == 0 else long_start - timedelta(days=1)
            stored.is_deleted = deleted
            db.commit()

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_READ_ENABLED", str(read_enabled).lower())
    get_settings.cache_clear()
    try:
        for period_start, period_end, expected in (
            (start, end, 2),
            (long_start, end, 3),
            (start + timedelta(microseconds=1), end - timedelta(microseconds=1), 0),
            (end + timedelta(days=1), end + timedelta(days=2), 0),
        ):
            params = {"start_at": period_start.isoformat(), "end_at": period_end.isoformat()}
            if platform_codes:
                params["platform_codes"] = platform_codes
            body = client.get(
                f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
                params=params,
            ).json()
            assert body["code"] == 0, body
            overview = body["data"]["overview"]
            assert overview["period_tracked_work_count"] == expected
            assert overview["tracked_work_count"] == 5
            assert overview["citation_count"] == 0
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("read_enabled", [False, True])
def test_summary_period_tracked_work_count_uses_default_window(
    client, session_factory, project_id, monkeypatch, read_enabled
) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_READ_ENABLED", str(read_enabled).lower())
    get_settings.cache_clear()
    try:
        endpoint = f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary"
        initial = client.get(endpoint).json()["data"]
        assert initial["overview"]["period_tracked_work_count"] == 0
        start = datetime.fromisoformat(initial["period"]["start_at"])
        end = datetime.fromisoformat(initial["period"]["end_at"])
        for index, created_at in enumerate((start - timedelta(microseconds=1), start, end)):
            work = _create_work(
                client, project_id, url=f"https://example.com/default-period-count/{index}"
            )
            with session_factory() as db:
                db.get(TrackedWork, work["id"]).created_at = created_at
                db.commit()
        body = client.get(endpoint).json()
        assert body["code"] == 0, body
        assert body["data"]["overview"]["period_tracked_work_count"] == 1
        assert body["data"]["overview"]["tracked_work_count"] == 3
    finally:
        get_settings.cache_clear()


def test_summary_openapi_exposes_period_tracked_work_count(client) -> None:
    schema = client.get("/openapi.json").json()["components"]["schemas"][
        "CitationTrackingOverview"
    ]
    assert "period_tracked_work_count" in schema["required"]
    assert schema["properties"]["period_tracked_work_count"]["type"] == "integer"


def test_summary_list_detail_and_citations_use_observation_facts(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/cited"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    common_params = {
        "start_at": "2026-08-01T00:00:00+08:00",
        "end_at": "2026-08-08T00:00:00+08:00",
    }

    summary = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        params=common_params,
    ).json()
    assert summary["code"] == 0, summary
    assert summary["data"]["overview"] == {
        "tracked_work_count": 1,
        "period_tracked_work_count": 0,
        "cited_work_count": 1,
        "actual_cited_work_count": 1,
        "citation_count": 2,
        "actual_citation_count": 2,
        "citing_prompt_count": 2,
        "actual_citing_prompt_count": 2,
    }
    assert summary["data"]["source_performance"][0]["citation_count"] == 2
    assert summary["data"]["source_performance"][0]["actual_citation_count"] == 2
    assert summary["data"]["data_scope"]["actual_has_citation_data"] is True

    works = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params=common_params,
    ).json()
    assert works["code"] == 0, works
    item = works["data"]["items"][0]
    assert item["citation_summary"]["citation_count"] == 2
    assert item["citation_summary"]["citing_prompt_count"] == 2
    assert item["citation_summary"]["remaining_prompt_count"] == 1
    assert len(item["citation_summary"]["citing_prompts_preview"]) == 1
    assert {
        platform["base_platform"] for platform in item["citation_summary"]["platforms"]
    } == {
        "qwen",
        "doubao",
    }

    detail = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params=common_params,
    ).json()
    assert detail["code"] == 0, detail
    assert detail["data"]["published_at"].startswith("2026-07-23")
    assert detail["data"]["published_at_source"] == "json_ld"
    assert detail["data"]["citation_summary"]["citation_days"] == 2

    citations = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/citations",
        params={**common_params, "page": 1, "page_size": 10},
    ).json()
    assert citations["code"] == 0, citations
    assert citations["data"]["total"] == 2
    assert (
        citations["data"]["items"][0]["answer_id"]
        == citations["data"]["items"][0]["observation_id"]
    )
    brand_names = {
        brand["brand_name"]
        for event in citations["data"]["items"]
        for brand in event["mentioned_brands"]
    }
    assert brand_names == {"目标品牌", "竞品品牌"}
    assert len(citations["data"]["items"][1]["matched_citations"]) == 2

    _create_work(
        client,
        project_id,
        url="https://example.com/articles/not-cited",
        title="未引用作品",
    )
    sorted_works = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params={
            **common_params,
            "sort_by": "first_cited_at",
            "sort_order": "desc",
            "page_size": 10,
        },
    ).json()
    assert sorted_works["code"] == 0, sorted_works
    assert sorted_works["data"]["items"][0]["id"] == work["id"]
    assert (
        sorted_works["data"]["items"][-1]["citation_summary"]["first_cited_at"] is None
    )


def test_work_detail_citation_summary_replaces_count_with_citation_days(
    client, session_factory, project_id
) -> None:
    """详情 citation_summary 去掉 citation_count，新增全历史引用天数（实时读路径）。"""
    url = "https://example.com/articles/detail-days"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    detail = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    ).json()
    assert detail["code"] == 0, detail
    summary = detail["data"]["citation_summary"]
    assert summary is not None
    assert "citation_count" not in summary
    assert summary["citation_days"] == 2  # 08-05 与 08-06 两个被引用日
    # 其余范围统计字段保持不变
    assert summary["citing_prompt_count"] == 2
    assert summary["remaining_prompt_count"] == 1
    assert len(summary["citing_prompts_preview"]) == 1
    assert {
        platform["base_platform"] for platform in summary["platforms"]
    } == {"qwen", "doubao"}
    assert summary["first_cited_at"] is not None
    assert summary["last_cited_at"] is not None


def test_work_detail_citation_days_ignore_time_and_platform_filters(
    client, session_factory, project_id
) -> None:
    """引用天数是作品全历史统计：时间与平台筛选只影响范围统计，不影响 citation_days。"""
    url = "https://example.com/articles/detail-days-filters"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    # 窗口只覆盖 08-06 且平台限定 qwen_web：范围内无事件，但全历史仍有 2 个被引用日
    detail = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={
            "start_at": "2026-08-06T00:00:00+08:00",
            "end_at": "2026-08-07T00:00:00+08:00",
            "platform_codes": ["qwen_web"],
        },
    ).json()
    assert detail["code"] == 0, detail
    summary = detail["data"]["citation_summary"]
    assert summary is not None
    assert summary["citation_days"] == 2
    assert summary["citing_prompt_count"] == 0
    assert summary["first_cited_at"] is None
    assert summary["platforms"] == []


def test_work_detail_citation_days_zero_when_never_cited(
    client, project_id
) -> None:
    """从未被引用的作品：citation_days 为真实零值。"""
    work = _create_work(client, project_id, url="https://example.com/never-cited")
    detail = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    ).json()
    assert detail["code"] == 0, detail
    summary = detail["data"]["citation_summary"]
    assert summary is not None
    assert "citation_count" not in summary
    assert summary["citation_days"] == 0


def test_works_list_sorts_by_last_cited_at_and_citation_count(
    client, session_factory, project_id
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
    common_params = {
        "start_at": "2026-08-01T00:00:00+08:00",
        "end_at": "2026-08-08T00:00:00+08:00",
    }
    base = f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works"

    def _ids(**overrides) -> list[int]:
        body = client.get(
            base, params={**common_params, "page_size": 10, **overrides}
        ).json()
        assert body["code"] == 0, body
        return [item["id"] for item in body["data"]["items"]]

    # last_cited_at desc：乙(8/6 11:00) > 甲(8/6 10:15)，未引用丙最后
    assert _ids(sort_by="last_cited_at", sort_order="desc") == [
        work_b["id"],
        work_a["id"],
        work_c["id"],
    ]
    # last_cited_at asc：未引用丙仍最后（nullslast）
    assert _ids(sort_by="last_cited_at", sort_order="asc") == [
        work_a["id"],
        work_b["id"],
        work_c["id"],
    ]
    # citation_count desc：甲 2 次 > 乙 1 次 > 丙 0 次
    assert _ids(sort_by="citation_count", sort_order="desc") == [
        work_a["id"],
        work_b["id"],
        work_c["id"],
    ]
    # citation_count asc：0 次在前
    assert _ids(sort_by="citation_count", sort_order="asc") == [
        work_c["id"],
        work_b["id"],
        work_a["id"],
    ]


def test_works_list_rejects_unknown_sort_by(client, project_id) -> None:
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params={"sort_by": "bogus", "page_size": 10},
    )
    # 校验错误按项目惯例返回 HTTP 200 + body code=422
    assert response.status_code == 200
    assert response.json()["code"] == 422


def test_citation_evidence_orders_target_brand_before_ranked_competitors(
    client,
    project_id,
    session_factory,
) -> None:
    work = _create_work(
        client,
        project_id,
        url="https://example.com/articles/brand-order",
    )
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url="https://example.com/articles/brand-order",
    )
    with session_factory() as db:
        rows = db.execute(
            select(ObservationBrand, RunBrandScope.brand_role)
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(ObservationBrand.is_mentioned.is_(True))
        ).all()
        for observation_brand, brand_role in rows:
            if brand_role == "target":
                observation_brand.rank_no = 99
                observation_brand.first_position = 99
            else:
                observation_brand.rank_no = 1
                observation_brand.first_position = 1
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/citations",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-10T00:00:00+08:00",
            "page": 1,
            "page_size": 10,
        },
    ).json()

    assert response["code"] == 0, response
    multi_brand_event = next(
        item for item in response["data"]["items"] if len(item["mentioned_brands"]) == 2
    )
    assert [brand["brand_role"] for brand in multi_brand_event["mentioned_brands"]] == [
        "target",
        "competitor",
    ]


def test_source_performance_uses_published_count_then_domain_for_ties(
    client, project_id
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": f"Z 站作品 {index}",
                    "url": f"https://z.example/articles/{index}",
                }
                for index in range(2)
            ]
            + [
                {
                    "title": "A 站作品",
                    "url": "https://a.example/articles/1",
                }
            ]
        },
    )
    assert response.json()["code"] == 0

    summary = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary"
    ).json()

    sources = summary["data"]["source_performance"]
    assert [item["normalized_domain"] for item in sources] == [
        "z.example",
        "a.example",
    ]
    assert [item["published_work_count"] for item in sources] == [2, 1]


def test_source_performance_prefers_extracted_name_over_recent_domain_fallback(
    client,
    project_id,
    session_factory,
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "已提取站点名",
                    "url": "https://source.example/articles/known",
                },
                {
                    "title": "域名回退",
                    "url": "https://source.example/articles/fallback",
                },
            ]
        },
    ).json()
    assert response["code"] == 0, response
    with session_factory() as db:
        works = list(
            db.execute(
                select(TrackedWork)
                .where(TrackedWork.project_id == project_id)
                .order_by(TrackedWork.id)
            ).scalars()
        )
        works[0].source_name = "可信站点名称"
        works[0].last_checked_at = datetime(2026, 8, 1, 0, 0, 0)
        works[1].source_name = "source.example"
        works[1].last_checked_at = datetime(2026, 8, 2, 0, 0, 0)
        db.commit()

    summary = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary"
    ).json()

    assert summary["code"] == 0, summary
    assert summary["data"]["source_performance"][0]["source_name"] == "可信站点名称"


@pytest.mark.parametrize("file_format", ["xls", "xlsx"])
def test_import_template_is_served_from_frozen_asset(
    file_format: str,
    monkeypatch,
) -> None:
    def reject_workbook_generation(*args, **kwargs):
        raise AssertionError("import template must not be generated at request time")

    if file_format == "xls":
        monkeypatch.setattr(
            work_citation_files,
            "xlwt",
            SimpleNamespace(Workbook=reject_workbook_generation),
            raising=False,
        )
    else:
        monkeypatch.setattr(
            work_citation_files.openpyxl,
            "Workbook",
            reject_workbook_generation,
        )

    content, filename, _ = work_citation_files.build_import_template(file_format)
    asset_path = (
        Path(work_citation_files.__file__).resolve().parent.parent / "assets" / filename
    )

    assert content == asset_path.read_bytes()


@pytest.mark.parametrize(
    ("file_format", "filename", "media_type"),
    [
        ("xls", "works-import-template.xls", "application/vnd.ms-excel"),
        (
            "xlsx",
            "works-import-template.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    ],
)
def test_downloaded_import_template_is_fixed_real_format_and_structurally_valid(
    client,
    project_id,
    file_format,
    filename,
    media_type,
) -> None:
    template = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import-template",
        params={"format": file_format},
    )
    assert template.status_code == 200
    assert template.headers["content-type"] == media_type
    assert template.headers["content-disposition"] == (
        f'attachment; filename="{filename}"'
    )
    if file_format == "xls":
        assert template.content.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
        book = xlrd.open_workbook(file_contents=template.content)
        sheet = book.sheet_by_index(0)
        assert sheet.row_values(0)[:4] == ["文章链接", "文章标题", "发稿时间", "作者"]
    else:
        assert template.content.startswith(b"PK")
        book = openpyxl.load_workbook(BytesIO(template.content), read_only=True)
        sheet = book["Sheet1"]
        assert [
            sheet["A1"].value,
            sheet["B1"].value,
            sheet["C1"].value,
            sheet["D1"].value,
        ] == ["文章链接", "文章标题", "发稿时间", "作者"]

    # 模板当前产品形态：表头 + 一行示例数据（示例行 E 列含表头外的提示文字）。
    # 解析器按业务列校验，对示例行返回 unexpected_column_data（code=42215）。
    with pytest.raises(BusinessException) as exc_info:
        work_citation_files.parse_import_file(
            template.content,
            filename=filename,
        )
    assert exc_info.value.code == 42215
    assert exc_info.value.data == {
        "errors": [
            {
                "field": "file",
                "reason": "unexpected_column_data",
                "message": "第 2 行：不允许表头之外的业务列",
                "row_no": 2,
            }
        ]
    }

    # 仅表头、无数据的文件仍按「空导入」校验（示例行是上传引导，正式上传前应删除）
    header_only = BytesIO()
    if file_format == "xls":
        book = xlwt.Workbook()
        sheet = book.add_sheet("Sheet1")
        for column, value in enumerate(("文章链接", "文章标题", "发稿时间", "作者")):
            sheet.write(0, column, value)
        book.save(header_only)
    else:
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Sheet1"
        sheet.append(["文章链接", "文章标题", "发稿时间", "作者"])
        book.save(header_only)
    with pytest.raises(BusinessException) as exc_info:
        work_citation_files.parse_import_file(
            header_only.getvalue(),
            filename=filename,
        )
    assert exc_info.value.code == 42215
    assert exc_info.value.data == {
        "errors": [
            {"field": "file", "reason": "empty_import", "message": "导入文件没有作品数据"}
        ]
    }


def test_import_template_defaults_to_fixed_xlsx(client, project_id) -> None:
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import-template"
    )

    assert response.status_code == 200
    assert response.headers["content-disposition"] == (
        'attachment; filename="works-import-template.xlsx"'
    )
    assert (
        response.content
        == (
            work_citation_files.IMPORT_TEMPLATE_DIR / "works-import-template.xlsx"
        ).read_bytes()
    )


@pytest.mark.parametrize("file_format", ["xls", "xlsx"])
def test_missing_import_template_does_not_fallback_to_dynamic_generation(
    tmp_path,
    monkeypatch,
    file_format,
) -> None:
    def reject_workbook_generation(*args, **kwargs):
        raise AssertionError("missing fixed asset must not trigger workbook generation")

    monkeypatch.setattr(work_citation_files, "IMPORT_TEMPLATE_DIR", tmp_path)
    monkeypatch.setattr(
        work_citation_files,
        "xlwt",
        SimpleNamespace(Workbook=reject_workbook_generation),
        raising=False,
    )
    monkeypatch.setattr(
        work_citation_files.openpyxl,
        "Workbook",
        reject_workbook_generation,
    )

    with pytest.raises(FileNotFoundError):
        work_citation_files.build_import_template(file_format)


@pytest.mark.parametrize("file_format", ["xls", "xlsx"])
def test_import_real_xls_and_xlsx_atomically(client, project_id, file_format) -> None:
    if file_format == "xls":
        output = BytesIO()
        book = xlwt.Workbook()
        sheet = book.add_sheet("Sheet1")
        for column, value in enumerate(("文章链接", "文章标题")):
            sheet.write(0, column, value)
        sheet.write(1, 0, "https://example.com/imported-xls")
        sheet.write(1, 1, "XLS 导入作品")
        book.add_sheet("Sheet2")
        book.add_sheet("Sheet3")
        book.save(output)
        content_type = "application/vnd.ms-excel"
    else:
        output = BytesIO()
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Sheet1"
        sheet.append(["文章链接", "文章标题"])
        sheet.append(["https://example.com/imported-xlsx", "XLSX 导入作品"])
        book.save(output)
        content_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={"file": (f"works.{file_format}", output.getvalue(), content_type)},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["parsed_row_count"] == 1
    assert body["data"]["created_count"] == 1


def test_xlsx_import_accepts_more_than_manual_batch_limit(client, project_id) -> None:
    """文件导入上限是 1000 行，不能复用手工接口的 100 条请求限制。"""
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append(["文章链接", "文章标题"])
    for index in range(101):
        sheet.append(
            [
                f"https://example.com/import-capacity/{index}",
                f"批量导入作品 {index}",
            ]
        )
    book.save(output)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "capacity.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["parsed_row_count"] == 101
    assert body["data"]["created_count"] == 101


def test_parse_import_file_preserves_physical_excel_row_numbers() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题"])
    sheet.append(["https://example.com/one", "第一篇"])
    sheet.append(["", ""])
    sheet.append(["https://example.com/two", "第二篇"])
    output = BytesIO()
    workbook.save(output)

    rows = work_citation_files.parse_import_file(
        output.getvalue(), filename="rows.xlsx"
    )

    assert [(row.row_no, row.title, row.url) for row in rows] == [
        (2, "第一篇", "https://example.com/one"),
        (4, "第二篇", "https://example.com/two"),
    ]


def test_import_parser_error_exposes_reason(client, project_id) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题"])
    sheet["A2"] = "https://example.com/formula"
    sheet["B2"] = '=CONCAT("不允许", "公式")'
    output = BytesIO()
    workbook.save(output)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "formula.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    error = response.json()["data"]["errors"][0]
    assert error["field"] == "file"
    assert error["reason"] == "formula_not_allowed"
    assert error["message"] == "不允许公式单元格"


def test_import_missing_url_message_prefixes_physical_row(client, project_id) -> None:
    response = _upload_import_xlsx(client, project_id, [("", "缺链接")])

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["field"] == "url"
    assert error["reason"] == "required_url"
    assert error["message"] == "第 2 行：文章链接不能为空"


def test_import_extra_column_message_prefixes_physical_row(client, project_id) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "", "文章标题"])
    sheet.append(["https://example.com/extra", "多余值", "标题"])
    output = BytesIO()
    workbook.save(output)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "extra.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["reason"] == "unexpected_column_data"
    assert error["message"] == "第 2 行：不允许表头之外的业务列"


def test_import_row_limit_exceeded_reports_triggering_row(monkeypatch) -> None:
    monkeypatch.setattr(
        work_citation_files,
        "get_settings",
        lambda: SimpleNamespace(
            WORK_TRACKING_IMPORT_MAX_BYTES=1024 * 1024,
            WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES=1024 * 1024,
            WORK_TRACKING_IMPORT_MAX_ROWS=3,
        ),
    )
    with pytest.raises(BusinessException) as exc_info:
        work_citation_files.parse_import_file(
            _xlsx_bytes(
                [(f"https://example.com/{index}", f"标题{index}") for index in range(5)]
            ),
            filename="many.xlsx",
        )
    error = exc_info.value.data["errors"][0]
    assert error["row_no"] == 5
    assert error["reason"] == "workbook_limit_exceeded"
    assert error["message"] == "第 5 行：导入数据不能超过 3 行"


def test_import_skips_file_and_project_duplicate_urls(client, project_id) -> None:
    existing = _create_work(client, project_id, url="https://example.com/already")

    response = _upload_import_xlsx(
        client,
        project_id,
        [
            ("https://EXAMPLE.com/new#fragment", "首次保留"),
            ("https://example.com/new", "文件内重复"),
            ("https://example.com/already", "库内重复"),
            ("https://example.com/created", "新建作品"),
        ],
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["parsed_row_count"] == 4
    assert data["unique_row_count"] == 3
    assert data["created_count"] == 2
    assert data["skipped_count"] == 2
    assert data["skipped_items"] == [
        {
            "row_no": 3,
            "title": "文件内重复",
            "url": "https://example.com/new",
            "reason": "duplicate_in_file",
            "message": "作品链接与文件第 2 行重复，已跳过",
            "duplicate_of_row_no": 2,
            "existing_work_id": None,
        },
        {
            "row_no": 4,
            "title": "库内重复",
            "url": "https://example.com/already",
            "reason": "duplicate_in_project",
            "message": "作品链接已在当前项目追踪，未重复创建",
            "duplicate_of_row_no": None,
            "existing_work_id": existing["id"],
        },
    ]


def test_import_with_only_project_duplicates_succeeds_without_creating_work(
    client, project_id
) -> None:
    _create_work(client, project_id, url="https://example.com/existing-only")

    response = _upload_import_xlsx(
        client,
        project_id,
        [("https://example.com/existing-only", "已存在")],
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["created_count"] == 0
    assert data["items"] == []
    assert data["projection_pending_count"] == 0
    assert data["link_check_queued"] is False
    assert data["skipped_items"][0]["reason"] == "duplicate_in_project"


def test_import_rechecks_concurrent_duplicate_and_creates_other_rows(
    db, session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput

    original_create_works = work_citation_tracking.create_works
    injected = False

    def create_with_one_competitor(database, target_project_id, items):
        nonlocal injected
        if not injected:
            injected = True
            with session_factory() as competitor_db:
                original_create_works(
                    competitor_db,
                    target_project_id,
                    [TrackedWorkCreateInput(title="竞争写入", url=items[0].url)],
                )
        return original_create_works(database, target_project_id, items)

    monkeypatch.setattr(
        work_citation_tracking, "create_works", create_with_one_competitor
    )
    result = work_citation_files.import_works(
        db,
        project_id,
        content=_xlsx_bytes(
            [
                ("https://example.com/race-a", "A"),
                ("https://example.com/race-b", "B"),
            ]
        ),
        filename="race.xlsx",
    )

    assert result["created_count"] == 1
    assert result["skipped_items"][0]["reason"] == "duplicate_in_project"
    assert result["skipped_items"][0]["url"] == "https://example.com/race-a"


def test_import_invalid_url_fails_atomically_with_physical_row(client, project_id) -> None:
    response = _upload_import_xlsx(
        client,
        project_id,
        [
            ("not-a-valid-url", "无效链接"),
            ("https://example.com/valid-b", "有效二"),
        ],
    )

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["field"] == "url"
    assert error["reason"] == "invalid_url"
    assert error["message"] == "第 2 行：作品链接无效"

    works = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works"
    ).json()["data"]
    assert works["total"] == 0


def test_import_empty_title_message_prefixes_physical_row(client, project_id) -> None:
    response = _upload_import_xlsx(
        client, project_id, [("https://example.com/no-title", "")]
    )

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["field"] == "title"
    assert error["reason"] == "required_title"
    assert error["message"] == "第 2 行：文章标题不能为空"


def test_batch_create_reuses_tracked_url_without_inserting(
    client, project_id, session_factory
) -> None:
    """表中已存在的 URL 不再整批失败，也不重复写入，按正常出参返回已有作品。"""
    existing = _create_work(
        client, project_id, url="https://example.com/already", title="已有作品"
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "重复提交", "url": "https://example.com/already"},
                {"title": "新作品", "url": "https://example.com/fresh"},
            ]
        },
    )

    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    # created_count 只计实际新建行；items 仍按请求行号返回全部行
    assert data["created_count"] == 1
    reused, created = data["items"]
    assert [item["row_no"] for item in data["items"]] == [1, 2]
    assert reused["row_no"] == 1
    assert reused["work_id"] == existing["id"]
    # 返回库内记录，不用提交内容覆盖已有作品
    assert reused["title"] == "已有作品"
    assert reused["source_url"] == "https://example.com/already"
    assert reused["projection"] is None
    assert created["work_id"] != existing["id"]
    assert created["title"] == "新作品"

    with session_factory() as db:
        works = (
            db.execute(
                select(TrackedWork).where(
                    TrackedWork.project_id == project_id,
                    TrackedWork.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert sorted(work.id for work in works) == sorted(
            [existing["id"], created["work_id"]]
        )
        aliases = (
            db.execute(
                select(TrackedWorkUrlAlias).where(
                    TrackedWorkUrlAlias.project_id == project_id,
                    TrackedWorkUrlAlias.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert len(aliases) == 2


def test_batch_create_all_tracked_urls_writes_nothing(
    client, project_id, session_factory
) -> None:
    """整批都已追踪时响应仍为成功，且不产生任何写入。"""
    first = _create_work(client, project_id, url="https://example.com/exists-a")
    second = _create_work(client, project_id, url="https://example.com/exists-b")

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "重复甲", "url": "https://example.com/exists-a"},
                {"title": "重复乙", "url": "https://example.com/exists-b"},
            ]
        },
    )

    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["created_count"] == 0
    assert [item["work_id"] for item in data["items"]] == [first["id"], second["id"]]
    assert data["projection_pending_count"] == 0
    assert data["link_check_queued"] is False

    with session_factory() as db:
        works = (
            db.execute(
                select(TrackedWork).where(
                    TrackedWork.project_id == project_id,
                    TrackedWork.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert sorted(work.id for work in works) == sorted([first["id"], second["id"]])


def test_batch_create_reuses_work_inserted_by_concurrent_request(
    client, project_id, session_factory, monkeypatch
) -> None:
    """唯一索引冲突时回滚并复用并发写入的作品，其余行继续创建。"""
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput

    original_lookup = work_citation_tracking._existing_work_ids_by_url_key
    lookups: list[int] = []

    def lookup_with_competitor(database, target_project_id, keys):
        lookups.append(1)
        if len(lookups) == 1:
            # 预检查窗口内竞争请求提交同一 URL，本次预检查看不到它
            with session_factory() as competitor_db:
                work_citation_tracking.create_works(
                    competitor_db,
                    target_project_id,
                    [
                        TrackedWorkCreateInput(
                            title="竞争写入",
                            url="https://example.com/race-existing",
                        )
                    ],
                )
            return {}
        return original_lookup(database, target_project_id, keys)

    monkeypatch.setattr(
        work_citation_tracking, "_existing_work_ids_by_url_key", lookup_with_competitor
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "竞态行", "url": "https://example.com/race-existing"},
                {"title": "独立行", "url": "https://example.com/race-fresh"},
            ]
        },
    )

    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    # 预检查看不到竞争行，因此成功响应只能来自「回滚后重新查询并复用」的重试
    assert len(lookups) >= 2
    assert data["created_count"] == 1
    assert data["items"][0]["title"] == "竞争写入"
    assert data["items"][1]["title"] == "独立行"

    with session_factory() as db:
        works = (
            db.execute(
                select(TrackedWork).where(
                    TrackedWork.project_id == project_id,
                    TrackedWork.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert len(works) == 2


def test_batch_duplicate_in_batch_message_prefixes_row_no(client, project_id) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "新作品", "url": "https://example.com/fresh"},
                {"title": "重复", "url": "https://example.com/fresh"},
            ]
        },
    )

    body = response.json()
    assert body["code"] == 40944, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["reason"] == "duplicate_in_batch"
    assert error["message"] == "第 2 行：作品链接在本批次内重复"


def test_citation_tracking_openapi_exposes_import_dedup_fields(client) -> None:
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    import_result = schemas["TrackedWorkImportResult"]
    assert import_result["properties"]["unique_row_count"]["type"] == "integer"
    assert import_result["properties"]["skipped_count"]["type"] == "integer"
    skipped_items = import_result["properties"]["skipped_items"]
    assert skipped_items["type"] == "array"
    skipped = schemas[skipped_items["items"]["$ref"].split("/")[-1]]
    assert skipped["properties"]["duplicate_of_row_no"]["anyOf"][0]["type"] == "integer"
    assert skipped["properties"]["existing_work_id"]["anyOf"][0]["type"] == "integer"
    assert skipped["required"] == ["row_no", "title", "url", "reason", "message"]


def test_export_contains_summary_and_citation_detail_sheets(
    client, session_factory, project_id
) -> None:
    url = "https://example.com/articles/exported"
    work = _create_work(client, project_id, url=url, title="导出测试作品")
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"PK")
    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=True)
    # 导出只含作品汇总与引用明细两张表，不再包含查询范围元数据表
    assert workbook.sheetnames == ["作品汇总", "引用明细"]
    summary = list(workbook["作品汇总"].iter_rows(values_only=True))
    details = list(workbook["引用明细"].iter_rows(values_only=True))
    summary_header = {name: index for index, name in enumerate(summary[0])}
    detail_header = {name: index for index, name in enumerate(details[0])}
    assert summary[1][summary_header["作品标题"]] == "导出测试作品"
    assert summary[1][summary_header["引用次数"]] == 2
    assert str(summary[1][summary_header["发布时间"]]).startswith("2026-07-23")
    assert summary[1][summary_header["发布时间来源"]] == "JSON-LD"
    assert summary[1][summary_header["末次引用时间"]] is not None
    assert summary[1][summary_header["引用平台"]] == "豆包、通义千问"
    assert len(details) == 3
    assert details[1][detail_header["引用标题"]] == "测试文章"
    assert details[1][detail_header["提及品牌"]] == "目标品牌"
    # 导出文本不含 URL/Prompt 以外的敏感信息（无凭证、无鉴权头）
    all_text = "\n".join(
        str(cell)
        for sheet in workbook.worksheets
        for row in sheet.iter_rows(values_only=True)
        for cell in row
        if cell is not None
    )
    assert "sk-" not in all_text
    assert "Authorization" not in all_text
    assert "Bearer" not in all_text


@pytest.mark.parametrize(
    "value",
    [" =1+1", "\t=1+1", "\r+1", "\n@payload"],
)
def test_export_escapes_formula_text_after_leading_whitespace(value: str) -> None:
    assert work_citation_files._safe_excel_text(value).startswith("'")


def test_export_escapes_platform_name_formula(
    client,
    session_factory,
    project_id,
) -> None:
    url = "https://example.com/articles/platform-formula"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    with session_factory() as db:
        platform = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "qwen_web")
        ).scalar_one()
        platform.extra_config = {
            **(platform.extra_config or {}),
            "base_platform_label": "=1+1",
        }
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )
    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=False)
    sheet = workbook["引用明细"]
    platform_column = next(cell.column for cell in sheet[1] if cell.value == "AI 平台")
    platform_cells = [
        sheet.cell(row=row, column=platform_column)
        for row in range(2, sheet.max_row + 1)
    ]

    assert any(cell.value == "'=1+1" for cell in platform_cells)
    assert all(cell.data_type != "f" for cell in platform_cells)


def test_import_xls_rejects_formula_records(client, project_id) -> None:
    output = BytesIO()
    book = xlwt.Workbook()
    sheet = book.add_sheet("Sheet1")
    sheet.write(0, 0, "文章链接")
    sheet.write(0, 1, "文章标题")
    sheet.write(1, 0, "https://example.com/formula")
    sheet.write(1, 1, xlwt.Formula('"公式标题"'))
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={"file": ("formula.xls", output.getvalue(), "application/vnd.ms-excel")},
    )
    body = response.json()
    assert body["code"] == 42215
    assert body["data"]["errors"][0]["message"] == "不允许公式单元格"


def test_xlsx_rejects_archive_exceeding_uncompressed_budget(monkeypatch) -> None:
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"A" * 4096)
    monkeypatch.setattr(
        work_citation_files,
        "get_settings",
        lambda: SimpleNamespace(
            WORK_TRACKING_IMPORT_MAX_BYTES=1024 * 1024,
            WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES=1024,
            WORK_TRACKING_IMPORT_MAX_ROWS=1000,
        ),
    )
    with pytest.raises(BusinessException) as exc_info:
        work_citation_files.parse_import_file(
            output.getvalue(), filename="oversized.xlsx"
        )
    assert "解压" in exc_info.value.data["errors"][0]["message"]


def test_summary_excludes_same_project_work_owned_by_another_tenant(
    db,
    auth_enabled_client,
    session_factory,
) -> None:
    headers = {"Authorization": "Bearer tenant-a-token"}
    project_id = _create_project(
        session_factory,
        name="作品脏租户隔离",
        tenant_id=100,
    )
    url = "https://example.com/tenant-dirty/summary"
    created = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        headers=headers,
        json={"items": [{"title": "被篡改租户的作品", "url": url}]},
    ).json()
    work_id = created["data"]["items"][0]["id"]
    from app.core.id_generator_runtime import initialize_id_generator

    initialize_id_generator(session_factory)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work_id,
        url=url,
    )
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        aliases = db.execute(
            select(TrackedWorkUrlAlias).where(TrackedWorkUrlAlias.work_id == work_id)
        ).scalars()
        work.tenant_id = 200
        work.created_at = datetime(2026, 8, 2, tzinfo=timezone.utc)
        for alias in aliases:
            alias.tenant_id = 200
        db.commit()

    response = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/summary",
        headers=headers,
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    ).json()

    assert response["code"] == 0, response
    assert response["data"]["overview"]["tracked_work_count"] == 0
    assert response["data"]["overview"]["period_tracked_work_count"] == 0
    assert response["data"]["overview"]["citation_count"] == 0
    assert response["data"]["overview"]["cited_work_count"] == 0


def test_detail_and_delete_ignore_alias_owned_by_another_tenant(
    auth_enabled_client,
    session_factory,
) -> None:
    headers = {"Authorization": "Bearer tenant-a-token"}
    project_id = _create_project(
        session_factory,
        name="作品别名脏租户隔离",
        tenant_id=100,
    )
    created = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        headers=headers,
        json={
            "items": [
                {
                    "title": "当前租户作品",
                    "url": "https://example.com/tenant-dirty/current",
                }
            ]
        },
    ).json()
    work_id = created["data"]["items"][0]["id"]
    dirty_key = build_citation_url_match_key(
        "https://example.com/tenant-dirty/foreign-alias"
    )
    assert dirty_key is not None
    with session_factory() as db:
        dirty_alias = TrackedWorkUrlAlias(
            project_id=project_id,
            work_id=work_id,
            tenant_id=200,
            alias_type="redirect",
            url=dirty_key.normalized_url,
            normalized_url=dirty_key.normalized_url,
            url_match_version=dirty_key.version,
            url_match_hash=dirty_key.sha256,
            discovered_at=datetime(2026, 8, 1),
        )
        db.add(dirty_alias)
        db.commit()
        dirty_alias_id = dirty_alias.id

    detail = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}",
        headers=headers,
    ).json()
    assert detail["code"] == 0, detail
    assert len(detail["data"]["aliases"]) == 1

    deleted = auth_enabled_client.delete(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}",
        headers=headers,
    ).json()
    assert deleted["code"] == 0, deleted
    with session_factory() as db:
        assert db.get(TrackedWorkUrlAlias, dirty_alias_id).is_deleted is False


def test_eligible_events_applies_sql_limit_before_materializing(
    client,
    session_factory,
    project_id,
) -> None:
    url = "https://example.com/export/sql-limit"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        url=url,
    )
    with session_factory() as db:
        events = work_citation_tracking._eligible_events(
            db,
            project_id,
            policy=work_citation_tracking.load_work_citation_match_policy(
                db, project_id
            ),
            start_at=datetime.fromisoformat("2026-08-01T00:00:00+08:00"),
            end_at=datetime.fromisoformat("2026-08-08T00:00:00+08:00"),
            platform_codes=None,
            work_ids=[work["id"]],
            limit=1,
        )

    assert len(events) == 1


# ---------------------------------------------------------------------------
# Task 6：作品导入/删除与投影状态的原子触发
# ---------------------------------------------------------------------------


def _enable_work_projection(monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()


def test_batch_create_returns_processing_projection_and_pending_count(
    client, project_id, monkeypatch
) -> None:
    """批量创建每个 item 返回 projection.status=processing，批次响应带 pending 计数。"""
    _enable_work_projection(monkeypatch)
    try:
        response = client.post(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
            json={
                "items": [
                    {"title": "批量作品甲", "url": "https://example.com/batch-proj/a"},
                    {"title": "批量作品乙", "url": "https://example.com/batch-proj/b"},
                ]
            },
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["created_count"] == 2
    assert data["projection_pending_count"] == 2
    for item in data["items"]:
        projection = item["projection"]
        assert projection["status"] == "processing"
        assert projection["operation"] == "rebuild"
        assert projection["has_snapshot"] is False
        assert projection["is_current"] is False
        assert projection["is_complete"] is False
        assert projection["coverage_start_at"] is None
        assert projection["projected_event_count"] is None
        assert projection["error_code"] is None


def test_import_items_show_processing_and_projection_pending_count(
    client, project_id, monkeypatch
) -> None:
    """导入每个 item 返回 projection.status=processing，批次响应带 pending 计数。"""
    _enable_work_projection(monkeypatch)
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append(["文章链接", "文章标题"])
    sheet.append(["https://example.com/import-proj/1", "导入作品一"])
    sheet.append(["https://example.com/import-proj/2", "导入作品二"])
    book.save(output)
    try:
        response = client.post(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
            files={
                "file": (
                    "import-proj.xlsx",
                    output.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["parsed_row_count"] == 2
    assert data["created_count"] == 2
    assert data["projection_pending_count"] == 2
    for item in data["items"]:
        assert item["projection"]["status"] == "processing"
        assert item["projection"]["has_snapshot"] is False
        assert item["projection"]["is_complete"] is False


def test_import_300_works_creates_projection_states_atomically(
    db, project_id, monkeypatch
) -> None:
    """300 件导入在单次事务内为每件作品创建 generation=1/P1/new_work WorkState。"""
    from datetime import timedelta, timezone

    from freezegun import freeze_time
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.core.timezone import from_store
    from app.geo_monitoring.models import WorkCitationWorkProjectionState
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput

    _enable_work_projection(monkeypatch)
    frozen = datetime(2026, 8, 16, 6, 0, 0, tzinfo=timezone.utc)
    commits: list[int] = []

    def _after_commit(_session) -> None:
        commits.append(1)

    event.listen(Session, "after_commit", _after_commit)
    try:
        with freeze_time("2026-08-16T06:00:00+00:00"):
            items = [
                TrackedWorkCreateInput(
                    title=f"批量作品 {index}",
                    url=f"https://example.com/bulk/{index}",
                )
                for index in range(300)
            ]
            result = work_citation_tracking.create_works(db, project_id, items)
            assert result["created_count"] == 300
            states = list(
                db.execute(
                    select(WorkCitationWorkProjectionState).where(
                        WorkCitationWorkProjectionState.project_id == project_id
                    )
                ).scalars()
            )
            assert len(states) == 300
            for state in states:
                assert state.requested_generation == 1
                assert state.priority == 1
                assert state.request_reason == "new_work"
                assert state.operation == "rebuild"
                assert state.status == "pending"
                assert state.completed_generation == 0
                assert state.dispatch_token is None
                assert from_store(state.requested_at) == frozen
                assert from_store(state.dispatch_not_before) == frozen + timedelta(
                    seconds=120
                )
                assert from_store(state.window_start_at) == frozen - timedelta(days=30)
    finally:
        event.remove(Session, "after_commit", _after_commit)
        from app.core.config import get_settings

        get_settings.cache_clear()
    # 全部作品、别名与状态必须由同一事务提交
    assert commits == [1]


def test_import_broker_kick_failure_keeps_works_and_state_dispatcher_recoverable(
    db, session_factory, project_id, monkeypatch
) -> None:
    """Broker 唤醒失败不影响作品创建；防抖到期后 Dispatcher 可从状态表恢复。"""
    from datetime import timedelta, timezone

    from freezegun import freeze_time

    from app.geo_monitoring.models import WorkCitationWorkProjectionState
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        dispatch_available_projection_tasks,
    )
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput

    _enable_work_projection(monkeypatch)

    def _broker_down():
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_dispatch."
        "kick_work_citation_projection_dispatch",
        _broker_down,
    )
    frozen = datetime(2026, 8, 16, 6, 0, 0, tzinfo=timezone.utc)
    with freeze_time("2026-08-16T06:00:00+00:00"):
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [
                TrackedWorkCreateInput(
                    title="唤醒失败作品", url="https://example.com/kick-fail/1"
                )
            ],
        )
        work_id = result["items"][0]["work_id"]
        # 创建未受影响，状态仍 pending 且未被消耗尝试次数
        state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )
        ).scalar_one()
        assert state.status == "pending"
        assert state.attempt_count == 0

        sent: list[tuple[int, int, str]] = []

        def work_sender(claimed_work_id: int, generation: int, token: str) -> None:
            sent.append((claimed_work_id, generation, token))

        claimed = dispatch_available_projection_tasks(
            session_factory,
            run_sender=lambda *args: None,
            work_sender=work_sender,
            now=frozen + timedelta(seconds=121),
        )
    assert claimed == 1
    assert len(sent) == 1
    assert sent[0][0] == work_id
    assert sent[0][1] == 1
    db.refresh(state)
    assert state.status == "dispatched"
    assert state.dispatch_token == sent[0][2]


def test_delete_locks_work_row_writes_higher_generation_purge_recoverable_after_kick_failure(
    db, session_factory, project_id, monkeypatch
) -> None:
    """删除先锁作品行，同事务写更高代 purge（P2）；无直接无 token Actor 发送。"""
    from datetime import timedelta, timezone

    from freezegun import freeze_time
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.core.timezone import from_store
    from app.geo_monitoring.models import WorkCitationWorkProjectionState
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        dispatch_available_projection_tasks,
    )
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput

    _enable_work_projection(monkeypatch)
    frozen = datetime(2026, 8, 16, 6, 0, 0, tzinfo=timezone.utc)
    with freeze_time("2026-08-16T06:00:00+00:00"):
        created = work_citation_tracking.create_works(
            db,
            project_id,
            [
                TrackedWorkCreateInput(
                    title="待清理作品", url="https://example.com/delete-purge/1"
                )
            ],
        )
        work_id = created["items"][0]["work_id"]
        first_state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )
        ).scalar_one()
        assert first_state.requested_generation == 1

        locked: list[bool] = []

        def _capture_row_lock(orm_state) -> None:
            if getattr(orm_state.statement, "_for_update_arg", None) is not None:
                locked.append(True)

        event.listen(Session, "do_orm_execute", _capture_row_lock)
        try:

            def _broker_down():
                raise RuntimeError("broker unavailable")

            monkeypatch.setattr(
                "app.geo_monitoring.services.work_citation_projection_dispatch."
                "kick_work_citation_projection_dispatch",
                _broker_down,
            )
            work_citation_tracking.delete_work(db, project_id, work_id)
        finally:
            event.remove(Session, "do_orm_execute", _capture_row_lock)

        # 删除路径必须先以 FOR UPDATE 锁定作品行（§7.2/§7.3）
        assert locked, "delete_work 必须先 SELECT ... FOR UPDATE 锁定作品行"

        purge_state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )
        ).scalar_one()
        assert purge_state.requested_generation == 2
        assert purge_state.operation == "purge"
        assert purge_state.request_reason == "delete"
        assert purge_state.priority == 2
        assert purge_state.status == "pending"
        assert purge_state.dispatch_token is None
        # purge 立即可派发（非 new_work 原因缺省即为请求时刻）
        assert from_store(purge_state.dispatch_not_before) == frozen

        sent: list[tuple[int, int, str]] = []

        def work_sender(claimed_work_id: int, generation: int, token: str) -> None:
            sent.append((claimed_work_id, generation, token))

        claimed = dispatch_available_projection_tasks(
            session_factory,
            run_sender=lambda *args: None,
            work_sender=work_sender,
            now=frozen + timedelta(seconds=1),
        )
    # 即使即时 kick 失败，purge 仍由 Dispatcher 以 generation + token 投递
    assert claimed == 1
    assert sent == [(work_id, 2, sent[0][2])]
    db.refresh(purge_state)
    assert purge_state.status == "dispatched"


def test_manual_batch_create_with_author_and_published_at(
    client, project_id, session_factory
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "手工作品",
                    "url": "https://example.com/manual-author",
                    "author": "张三",
                    "published_at": "2026-08-20 09:30",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0, response.json()
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/manual-author"
            )
        ).scalar_one()
        assert work.author == "张三"
        # SQLite 不保留 tzinfo，读回 naive UTC：09:30 上海 = 01:30 UTC
        assert work.published_at == datetime(2026, 8, 20, 1, 30)
        assert work.published_at_source == "article_record"


def test_manual_batch_create_blank_author_stored_as_null(
    client, project_id, session_factory
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "无作者",
                    "url": "https://example.com/manual-no-author",
                    "author": "   ",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/manual-no-author"
            )
        ).scalar_one()
        assert work.author is None
        assert work.published_at is None
        assert work.published_at_source is None


def test_manual_batch_create_invalid_published_at_rejected(
    client, project_id, session_factory
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "坏时间",
                    "url": "https://example.com/manual-bad-time",
                    "published_at": "2026-08-20",
                }
            ]
        },
    )
    # 校验错误按项目惯例返回 HTTP 200 + body code=422
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 422, response.json()
    with session_factory() as db:
        count = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/manual-bad-time"
            )
        ).scalar_one_or_none()
        assert count is None


def _xlsx_bytes_4col(rows: list[tuple[str, str, str, str]]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题", "发稿时间", "作者"])
    for url, title, published_at, author in rows:
        sheet.append([url, title, published_at, author])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _upload_import_xlsx_4col(
    client, project_id: int, rows: list[tuple[str, str, str, str]]
):
    return client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "works.xlsx",
                _xlsx_bytes_4col(rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def test_import_author_and_published_at_stored(
    client, project_id, session_factory
) -> None:
    response = _upload_import_xlsx_4col(
        client,
        project_id,
        [("https://example.com/import-author", "导入作品", "2026-08-20 09:30:15", "李四")],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/import-author"
            )
        ).scalar_one()
        assert work.author == "李四"
        assert work.published_at == datetime(2026, 8, 20, 1, 30, 15)
        assert work.published_at_source == "article_record"


def test_import_legacy_two_column_template_still_works(client, project_id) -> None:
    response = _upload_import_xlsx(
        client, project_id, [("https://example.com/legacy", "旧模板")]
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0, response.json()


def test_import_invalid_published_at_fails_atomically_with_physical_row(
    client, project_id, session_factory
) -> None:
    response = _upload_import_xlsx_4col(
        client,
        project_id,
        [
            ("https://example.com/ok-row", "正常行", "", ""),
            ("https://example.com/bad-row", "坏行", "2026-08-20", ""),
        ],
    )
    body = response.json()
    assert body["code"] == 42215, body
    assert body["data"]["errors"] == [
        {
            "row_no": 3,
            "field": "published_at",
            "reason": "invalid_published_at",
            "message": (
                "第 3 行：发稿时间格式应为 yyyy-MM-dd HH:mm "
                "或 yyyy-MM-dd HH:mm:ss"
            ),
        }
    ]
    with session_factory() as db:
        count = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url.in_(
                    ["https://example.com/ok-row", "https://example.com/bad-row"]
                )
            )
        ).scalar_one_or_none()
        assert count is None


def test_works_list_and_detail_return_author(client, project_id) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "带作者作品",
                    "url": "https://example.com/list-author",
                    "author": "王五",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    work_id = response.json()["data"]["items"][0]["id"]
    list_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params={"keyword": "带作者作品"},
    )
    assert list_response.status_code == 200, list_response.text
    item = list_response.json()["data"]["items"][0]
    assert item["author"] == "王五"
    detail_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}"
    )
    assert detail_response.status_code == 200, detail_response.text
    assert detail_response.json()["data"]["author"] == "王五"


def test_export_summary_includes_author_column(client, project_id) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "导出作者作品",
                    "url": "https://example.com/export-author",
                    "author": "赵六",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    export_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )
    assert export_response.status_code == 200, export_response.text
    workbook = openpyxl.load_workbook(BytesIO(export_response.content), read_only=True)
    summary = list(workbook["作品汇总"].iter_rows(values_only=True))
    header = {name: index for index, name in enumerate(summary[0])}
    assert "作者" in header
    assert summary[1][header["作者"]] == "赵六"


# ---------------------------------------------------------------------------
# 小红书同名组成员变化：登记代次并重建受影响历史
# ---------------------------------------------------------------------------


def test_xhs_adding_duplicate_clears_existing_history_and_deleting_restores(
    client, project_id, session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import (
        WorkCitationEvent,
        WorkCitationProjectProjectionState,
    )
    from app.geo_monitoring.services.work_citation_matching import (
        load_work_citation_match_policy,
    )
    from app.geo_monitoring.services.work_citation_projection import (
        replace_run_projection,
        replace_work_projection,
    )
    from sqlalchemy import func as sa_func, update as sa_update

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(project_id)
    )
    get_settings.cache_clear()
    title = "同名作品"
    try:
        work_a = _create_work(
            client,
            project_id,
            title=title,
            url="https://www.xiaohongshu.com/explore/member-a",
        )
        _seed_citation_facts(
            session_factory,
            project_id=project_id,
            work_id=work_a["id"],
            url="https://www.xiaohongshu.com/explore/citation-c",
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
        with session_factory() as db:
            run_id = db.scalar(select(Observation.run_id).limit(1))
            replace_run_projection(db, int(run_id))
            db.commit()
        with session_factory() as db:
            assert db.scalar(
                select(sa_func.count()).select_from(WorkCitationEvent)
            ) == 2

        work_b = _create_work(
            client,
            project_id,
            title=title,
            url="https://www.xiaohongshu.com/explore/member-b",
        )
        with session_factory() as db:
            state = db.execute(
                select(WorkCitationProjectProjectionState)
            ).scalar_one()
            assert state.matching_generation == 2
            from app.geo_monitoring.models import WorkCitationWorkProjectionState

            work_state = db.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id == work_a["id"]
                )
            ).scalar_one()
            assert work_state.request_reason == "matching_changed"
            assert work_state.requested_generation >= 2

        # 后台重建 A：完整库存含 A/B 同名 → A 旧事件清除。
        with session_factory() as db:
            policy = load_work_citation_match_policy(db, project_id)
            replace_work_projection(
                db,
                work_a["id"],
                start_at=datetime(2026, 8, 1),
                policy=policy,
            )
            db.commit()
        with session_factory() as db:
            assert db.scalar(
                select(sa_func.count())
                .select_from(WorkCitationEvent)
                .where(WorkCitationEvent.work_id == work_a["id"])
            ) == 0

        response = client.delete(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_b['id']}"
        )
        assert response.status_code == 200, response.text
        with session_factory() as db:
            state = db.execute(
                select(WorkCitationProjectProjectionState)
            ).scalar_one()
            assert state.matching_generation == 3

        # 删除 B 后 A 恢复唯一，重新扫描历史来源恢复事件。
        with session_factory() as db:
            policy = load_work_citation_match_policy(db, project_id)
            replace_work_projection(
                db,
                work_a["id"],
                start_at=datetime(2026, 8, 1),
                policy=policy,
            )
            db.commit()
        with session_factory() as db:
            assert db.scalar(
                select(sa_func.count())
                .select_from(WorkCitationEvent)
                .where(WorkCitationEvent.work_id == work_a["id"])
            ) == 2
    finally:
        get_settings.cache_clear()


def test_xhs_title_evidence_reports_title_alias_type_without_url_alias(
    client, project_id, session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectProjectionState
    from sqlalchemy import update as sa_update

    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(project_id)
    )
    get_settings.cache_clear()
    title = "证据文章"
    try:
        work = _create_work(
            client,
            project_id,
            title=title,
            url="https://www.xiaohongshu.com/explore/evidence-a",
        )
        _seed_citation_facts(
            session_factory,
            project_id=project_id,
            work_id=work["id"],
            url="https://www.xiaohongshu.com/explore/evidence-b",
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

        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}/citations",
            params={
                "start_at": "2026-08-01T00:00:00+08:00",
                "end_at": "2026-08-08T00:00:00+08:00",
            },
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["total"] == 2
        matched = [
            citation
            for item in data["items"]
            for citation in item["matched_citations"]
        ]
        assert matched
        assert {citation["matched_alias_type"] for citation in matched} == {
            "title"
        }
        with session_factory() as db:
            from app.geo_monitoring.models import TrackedWorkUrlAlias

            aliases = db.execute(
                select(TrackedWorkUrlAlias).where(
                    TrackedWorkUrlAlias.work_id == work["id"]
                )
            ).scalars().all()
            assert {alias.alias_type for alias in aliases} == {"submitted"}
    finally:
        get_settings.cache_clear()


def test_xhs_title_export_uses_same_title_matches(
    client, project_id, session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationEvent, WorkCitationProjectProjectionState
    from sqlalchemy import update as sa_update

    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(project_id)
    )
    get_settings.cache_clear()
    title = "导出同名文章"
    try:
        work = _create_work(
            client,
            project_id,
            title=title,
            url="https://www.xiaohongshu.com/explore/export-a",
        )
        _seed_citation_facts(
            session_factory,
            project_id=project_id,
            work_id=work["id"],
            url="https://www.xiaohongshu.com/explore/export-b",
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

        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
            params={
                "start_at": "2026-08-01T00:00:00+08:00",
                "end_at": "2026-08-08T00:00:00+08:00",
            },
        )
        assert response.status_code == 200, response.text
        workbook = openpyxl.load_workbook(
            BytesIO(response.content), read_only=True
        )
        summary = list(workbook["作品汇总"].iter_rows(values_only=True))
        details = list(workbook["引用明细"].iter_rows(values_only=True))
        summary_header = {name: index for index, name in enumerate(summary[0])}
        detail_header = {name: index for index, name in enumerate(details[0])}
        assert summary[1][summary_header["作品标题"]] == title
        assert summary[1][summary_header["引用次数"]] == 2
        assert len(details) == 3
        assert details[1][detail_header["引用标题"]] == title
        assert "xiaohongshu.com/explore/export-b" in (
            details[1][detail_header["命中引用链接"]]
            + details[2][detail_header["命中引用链接"]]
        )
    finally:
        get_settings.cache_clear()


def test_xhs_unavailable_export_leaves_stats_blank(
    client, project_id, session_factory, monkeypatch
):
    from app.core.config import get_settings

    _create_work(
        client,
        project_id,
        title="不可用导出文章",
        url="https://www.xiaohongshu.com/explore/unavailable-export",
    )
    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(project_id)
    )
    get_settings.cache_clear()
    try:
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
            params={
                "start_at": "2026-08-01T00:00:00+08:00",
                "end_at": "2026-08-08T00:00:00+08:00",
            },
        )
        assert response.status_code == 200, response.text
        workbook = openpyxl.load_workbook(
            BytesIO(response.content), read_only=True
        )
        summary = list(workbook["作品汇总"].iter_rows(values_only=True))
        details = list(workbook["引用明细"].iter_rows(values_only=True))
        header = {name: index for index, name in enumerate(summary[0])}
        assert summary[1][header["引用次数"]] in (None, "")
        assert summary[1][header["实际引用次数"]] in (None, "")
        assert len(details) == 1  # 仅表头，不显示假 0 明细
    finally:
        get_settings.cache_clear()

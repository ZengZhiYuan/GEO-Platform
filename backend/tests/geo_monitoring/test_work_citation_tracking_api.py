from __future__ import annotations

from datetime import datetime
import inspect
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import openpyxl
import pytest
import xlrd
import xlwt
from sqlalchemy import func, select

from app.core.id_generator_runtime import next_segment_id
from app.core.exceptions import BusinessException
from app.geo_monitoring.api.work_citation_tracking import import_tracked_works
from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
from app.geo_monitoring.services import work_citation_files
from app.geo_monitoring.services import work_citation_tracking
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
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


def _create_work(client, project_id: int, *, url: str, title: str = "测试文章") -> dict:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={"items": [{"title": title, "url": url}]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    assert body["data"]["total_count"] == 1
    return body["data"]["items"][0]


def _assert_create_skip_summary(
    data: dict,
    *,
    total_count: int,
    created_count: int,
    already_exists: int = 0,
    duplicate: int = 0,
    invalid: int = 0,
    summary_text: str,
) -> None:
    skipped_count = already_exists + duplicate + invalid
    assert data["total_count"] == total_count
    assert data["created_count"] == created_count
    assert data["skipped_count"] == skipped_count
    assert data["skipped"] == {
        "already_exists": already_exists,
        "duplicate": duplicate,
        "invalid": invalid,
    }
    assert data["summary_text"] == summary_text
    assert len(data["items"]) == created_count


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
            brand_scope_version="v1",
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
    body = duplicate.json()
    assert body["code"] == 0, body
    _assert_create_skip_summary(
        body["data"],
        total_count=1,
        created_count=0,
        already_exists=1,
        summary_text="共 1 条，本次导入 0 条（已存在 1）",
    )


def test_batch_skips_duplicate_existing_and_invalid_rows(client, project_id) -> None:
    """Break caught: a single invalid/duplicate/existing row still fails the whole batch."""
    _create_work(
        client,
        project_id,
        url="https://example.com/already-tracked",
        title="库中已有",
    )
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "保留首次", "url": "https://example.com/keep-first"},
                {"title": "同URL不同标题", "url": "https://example.com/keep-first"},
                {"title": "同URL同标题", "url": "https://example.com/keep-first"},
                {"title": "", "url": "https://example.com/missing-title"},
                {"title": "缺链接", "url": ""},
                {"title": "非法链接", "url": "not-a-url"},
                {"title": "x" * 256, "url": "https://example.com/overlong-title"},
                {
                    "title": "库中已有",
                    "url": "https://example.com/already-tracked",
                },
                {"title": "合法第二件", "url": "https://example.com/second-kept"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    _assert_create_skip_summary(
        data,
        total_count=9,
        created_count=2,
        already_exists=1,
        duplicate=2,
        invalid=4,
        summary_text="共 9 条，本次导入 2 条（已存在 1，重复 2，无效 4）",
    )
    assert [item["source_url"] for item in data["items"]] == [
        "https://example.com/keep-first",
        "https://example.com/second-kept",
    ]
    assert data["items"][0]["title"] == "保留首次"
    assert data["items"][0]["row_no"] == 1
    assert data["items"][1]["row_no"] == 9


def test_batch_skips_overlong_url_and_keeps_valid_row(client, project_id) -> None:
    overlong = "https://example.com/" + ("a" * 2048)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "超长链接", "url": overlong},
                {"title": "保留", "url": "https://example.com/kept-after-overlong"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    _assert_create_skip_summary(
        body["data"],
        total_count=2,
        created_count=1,
        invalid=1,
        summary_text="共 2 条，本次导入 1 条（无效 1）",
    )


def test_batch_all_skipped_rows_still_succeeds(
    client, session_factory, project_id, monkeypatch
) -> None:
    _create_work(
        client,
        project_id,
        url="https://example.com/only-existing",
        title="已有",
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("all-skipped batch must not load analytics or enqueue")

    monkeypatch.setattr(
        work_citation_tracking,
        "_load_work_analytics",
        fail_if_called,
    )
    monkeypatch.setattr(work_citation_tracking, "get_settings", fail_if_called)

    with session_factory() as db:
        work_count_before = db.scalar(select(func.count()).select_from(TrackedWork))
        alias_count_before = db.scalar(
            select(func.count()).select_from(TrackedWorkUrlAlias)
        )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "已有", "url": "https://example.com/only-existing"},
                {"title": "已有重复", "url": "https://example.com/only-existing"},
                {"title": "", "url": "https://example.com/bad"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    _assert_create_skip_summary(
        body["data"],
        total_count=3,
        created_count=0,
        already_exists=1,
        duplicate=1,
        invalid=1,
        summary_text="共 3 条，本次导入 0 条（已存在 1，重复 1，无效 1）",
    )
    assert body["data"]["items"] == []
    assert body["data"]["link_check_queued"] is False

    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(TrackedWork)) == (
            work_count_before
        )
        assert db.scalar(select(func.count()).select_from(TrackedWorkUrlAlias)) == (
            alias_count_before
        )


def test_batch_rejects_missing_work_fields(client, project_id) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={"items": [{"url": "https://example.com/missing-title-key"}]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", None),
        ("title", 123),
        ("url", None),
        ("url", False),
    ],
)
def test_batch_rejects_non_string_work_fields(client, project_id, field, value) -> None:
    item = {
        "title": "字段类型测试",
        "url": "https://example.com/non-string-field",
    }
    item[field] = value
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={"items": [item]},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 422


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
        ("get", "works/import-template", {}),
        ("get", "works/export", {}),
        ("get", "works/1", {}),
        ("get", "works/1/citations", {}),
        ("delete", "works/1", {}),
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
    assert detail["data"]["citation_summary"]["citation_count"] == 2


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
        "cited_work_count": 1,
        "citation_count": 2,
        "citing_prompt_count": 2,
    }
    assert summary["data"]["source_performance"][0]["citation_count"] == 2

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
    assert detail["data"]["citation_summary"]["citation_count"] == 2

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
        assert sheet.row_values(0)[:2] == ["文章链接", "文章标题"]
    else:
        assert template.content.startswith(b"PK")
        book = openpyxl.load_workbook(BytesIO(template.content), read_only=True)
        sheet = book["Sheet1"]
        assert [sheet["A1"].value, sheet["B1"].value] == ["文章链接", "文章标题"]

    with pytest.raises(BusinessException) as exc_info:
        work_citation_files.parse_import_file(
            template.content,
            filename=filename,
        )
    assert exc_info.value.code == 42215
    assert exc_info.value.data == {
        "errors": [{"field": "file", "message": "导入文件没有作品数据"}]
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


def test_xlsx_import_accepts_export_summary_headers(client, project_id) -> None:
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "作品汇总"
    sheet.append(
        [
            "作品标题",
            "作品链接",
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
    )
    sheet.append(
        [
            "导出汇总再导入作品",
            "https://example.com/import-from-export-summary",
            "example.com",
            "正常",
            "2026-08-01",
            "JSON-LD",
            "2026-08-12",
            0,
            0,
            "",
            "",
            "",
            "",
        ]
    )
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "export-summary.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    assert body["data"]["items"][0]["title"] == "导出汇总再导入作品"


def test_xlsx_import_accepts_publisher_delivery_headers(client, project_id) -> None:
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["标签", "标题", "网站名称", "平台", "链接", "发稿时间", "状态"])
    sheet.append(
        [
            "宋城",
            "返稿链接导入作品",
            "示例网站",
            "网页",
            "https://example.com/publisher-delivery",
            "2026-07-29 13:31:37",
            "已发布",
        ]
    )
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "publisher-delivery.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    assert body["data"]["items"][0]["title"] == "返稿链接导入作品"


def test_xlsx_import_skips_duplicate_existing_and_invalid_rows(
    client, project_id
) -> None:
    _create_work(
        client,
        project_id,
        url="https://example.com/import-already",
        title="库中已有",
    )
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["标题", "链接"])
    sheet.append(["保留首次", "https://example.com/import-keep"])
    sheet.append(["同URL不同标题", "https://example.com/import-keep"])
    sheet.append(["", "https://example.com/import-missing-title"])
    sheet.append(["缺链接", ""])
    sheet.append(["库中已有", "https://example.com/import-already"])
    sheet.append(["合法第二件", "https://example.com/import-second"])
    sheet.append([None, None])
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "mixed.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["parsed_row_count"] == 6
    _assert_create_skip_summary(
        data,
        total_count=6,
        created_count=2,
        already_exists=1,
        duplicate=1,
        invalid=2,
        summary_text="共 6 条，本次导入 2 条（已存在 1，重复 1，无效 2）",
    )
    assert [item["row_no"] for item in data["items"]] == [2, 7]


def test_xlsx_import_accepts_file_when_required_headers_present_with_empty_header_data(
    client, project_id
) -> None:
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["标题", None, "链接"])
    sheet.append(
        ["空表头旁的作品", "备注列数据", "https://example.com/empty-header-ok"]
    )
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "empty-header.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    assert body["data"]["items"][0]["title"] == "空表头旁的作品"


def test_xlsx_import_uses_first_required_columns_when_headers_are_duplicated(
    client, project_id
) -> None:
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["标题", "链接", "标题", "作品链接"])
    sheet.append(
        [
            "首次标题",
            "https://example.com/first-required",
            "第二标题",
            "https://example.com/second-required",
        ]
    )
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "duplicate-headers.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["items"][0]["title"] == "首次标题"
    assert body["data"]["items"][0]["source_url"] == (
        "https://example.com/first-required"
    )


def test_xlsx_import_fails_only_when_required_header_column_is_missing(
    client, project_id
) -> None:
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["标题", "备注"])
    sheet.append(["缺链接列表头", "https://example.com/not-a-url-column"])
    book.save(output)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "missing-url-header.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 42215
    assert body["data"]["errors"][0]["message"] == (
        "表头必须包含链接和标题列：文章链接/作品链接、文章标题/作品标题"
    )


def test_xlsx_import_all_skipped_rows_still_succeeds(
    client, session_factory, project_id, monkeypatch
) -> None:
    _create_work(
        client,
        project_id,
        url="https://example.com/import-only-existing",
        title="库中已有",
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("all-skipped import must not load analytics or enqueue")

    monkeypatch.setattr(
        work_citation_tracking,
        "_load_work_analytics",
        fail_if_called,
    )

    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["标题", "链接"])
    sheet.append(["库中已有", "https://example.com/import-only-existing"])
    sheet.append(["同URL重复", "https://example.com/import-only-existing"])
    sheet.append(["", "https://example.com/import-invalid"])
    book.save(output)

    with session_factory() as db:
        work_count_before = db.scalar(select(func.count()).select_from(TrackedWork))
        alias_count_before = db.scalar(
            select(func.count()).select_from(TrackedWorkUrlAlias)
        )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "all-skipped.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["file_name"] == "all-skipped.xlsx"
    assert body["data"]["parsed_row_count"] == 3
    _assert_create_skip_summary(
        body["data"],
        total_count=3,
        created_count=0,
        already_exists=1,
        duplicate=1,
        invalid=1,
        summary_text="共 3 条，本次导入 0 条（已存在 1，重复 1，无效 1）",
    )

    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(TrackedWork)) == (
            work_count_before
        )
        assert db.scalar(select(func.count()).select_from(TrackedWorkUrlAlias)) == (
            alias_count_before
        )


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
            start_at=datetime.fromisoformat("2026-08-01T00:00:00+08:00"),
            end_at=datetime.fromisoformat("2026-08-08T00:00:00+08:00"),
            platform_codes=None,
            work_ids=[work["id"]],
            limit=1,
        )

    assert len(events) == 1

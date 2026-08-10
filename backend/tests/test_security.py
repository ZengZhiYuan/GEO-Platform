"""Security regression tests for API, reports and logging."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.logging import StructuredJsonFormatter, redact_sensitive_text
from app.core.exceptions import register_exception_handlers
from app.main import create_app


TEST_SECRET = "sk-e2e-test-secret-do-not-leak"


@pytest.fixture
def production_client(session_factory, monkeypatch):
    monkeypatch.setenv("APP_DEBUG", "false")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://monitor.example.test")
    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.core.database import get_db
    from app.geo_monitoring.services import collection as collection_service

    app = create_app()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(session_factory=session_factory)
    )

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        get_settings.cache_clear()


def test_invalid_pagination_rejected(client, project_id):
    response = client.get(
        "/api/geo-monitoring/runs",
        params={"page": 0, "project_id": project_id},
    ).json()
    assert response["code"] == 422


def test_page_size_upper_bound_enforced(client, project_id):
    response = client.get(
        "/api/geo-monitoring/runs",
        params={"page": 1, "page_size": 1000, "project_id": project_id},
    ).json()
    assert response["code"] == 422


def test_report_download_rejects_unknown_report_id(client):
    response = client.get("/api/geo-monitoring/reports/999999/download")
    if response.status_code == 200:
        assert response.json()["code"] != 0
    else:
        assert response.status_code in {404, 422}


def test_report_create_rejects_invalid_format(client, session_factory, monkeypatch):
    from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run
    import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401

    llm = FakeLLMClient()
    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis.create_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
    with session_factory() as db:
        from app.geo_monitoring.services.analysis import run_analysis

        run_analysis(db, seeded["run_id"], llm_client=llm)

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/reports",
        json={"formats": ["exe"]},
    )
    body = response.json()
    assert body["code"] != 0


def test_cors_allows_configured_origin_only(production_client):
    allowed = production_client.options(
        "/api/geo-monitoring/health",
        headers={
            "Origin": "https://monitor.example.test",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "https://monitor.example.test"

    blocked = production_client.options(
        "/api/geo-monitoring/health",
        headers={
            "Origin": "https://evil.example.test",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert blocked.headers.get("access-control-allow-origin") != "https://evil.example.test"


def test_unhandled_exception_handler_hides_internal_details():
    from fastapi import FastAPI

    app = FastAPI(debug=False)
    register_exception_handlers(app)

    @app.get("/api/_security_probe_fail")
    async def _probe_fail() -> None:
        raise RuntimeError("sensitive internal detail")

    with TestClient(app, raise_server_exceptions=False) as probe_client:
        response = probe_client.get("/api/_security_probe_fail")

    body = response.json()
    assert response.status_code == 500
    assert body["code"] == 500
    assert body["message"] == "服务器内部错误"
    assert "sensitive internal detail" not in response.text
    assert "Traceback" not in response.text


def test_api_responses_do_not_leak_test_secrets(client, project_id, monkeypatch):
    monkeypatch.setenv("QWEN_API_KEYS", TEST_SECRET)
    from app.core.config import get_settings

    get_settings.cache_clear()
    response = client.get(f"/api/geo-monitoring/projects/{project_id}")
    assert TEST_SECRET not in response.text


def test_log_formatter_redacts_secrets_from_fixture_messages():
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="failed with %s",
        args=(TEST_SECRET,),
        exc_info=None,
    )
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert TEST_SECRET not in payload["message"]


def test_redact_sensitive_text_covers_bearer_tokens():
    sanitized = redact_sensitive_text(f"auth failed Bearer {TEST_SECRET}")
    assert TEST_SECRET not in sanitized


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_APP = REPO_ROOT / "backend" / "app"
MANUAL_SCRIPTS = REPO_ROOT / "backend" / "scripts" / "manual"

_FORBIDDEN_APP_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\s*JWT\s*=\s*\(", re.MULTILINE), "hardcoded JWT assignment"),
    (re.compile(r"kimi-auth=eyJ"), "hardcoded kimi-auth cookie"),
    (re.compile(r"Bearer eyJ[A-Za-z0-9_-]{20,}"), "hardcoded Bearer JWT token"),
    (re.compile(r"ChatService/Chat"), "Kimi web private protocol manual script"),
)

_FORBIDDEN_MANUAL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\s*JWT\s*=\s*\(", re.MULTILINE), "hardcoded JWT assignment"),
    (re.compile(r"kimi-auth=eyJ"), "hardcoded kimi-auth cookie"),
    (re.compile(r"Bearer eyJ[A-Za-z0-9_-]{20,}"), "hardcoded Bearer JWT token"),
)


def _collect_pattern_violations(
    root: Path,
    patterns: tuple[tuple[re.Pattern[str], str], ...],
) -> list[str]:
    if not root.exists():
        return []

    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)
        for pattern, label in patterns:
            if pattern.search(text):
                violations.append(f"{rel}: {label}")
    return violations


def test_backend_app_has_no_hardcoded_credentials_or_manual_scripts():
    violations = _collect_pattern_violations(BACKEND_APP, _FORBIDDEN_APP_PATTERNS)
    assert not violations, ";\n".join(violations)


def test_manual_scripts_have_no_hardcoded_web_credentials():
    violations = _collect_pattern_violations(MANUAL_SCRIPTS, _FORBIDDEN_MANUAL_PATTERNS)
    assert not violations, ";\n".join(violations)


def test_backend_app_test_package_is_not_shipped_under_app():
    assert not (BACKEND_APP / "test").exists(), (
        "backend/app/test must be migrated to backend/scripts/manual"
    )


_AUTH_TOKEN_MAP = (
    '[{"token":"tenant-a-token","tenant_id":100,"actor_id":1001},'
    '{"token":"tenant-b-token","tenant_id":200,"actor_id":2001}]'
)


@pytest.fixture
def auth_enabled_client(session_factory, monkeypatch):
    monkeypatch.setenv("APP_DEBUG", "false")
    monkeypatch.setenv("API_AUTH_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_TOKEN_MAP_JSON", _AUTH_TOKEN_MAP)
    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.core.database import get_db
    from app.geo_monitoring.services import collection as collection_service
    from app.main import create_app

    app = create_app()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(session_factory=session_factory)
    )

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        get_settings.cache_clear()


def test_api_auth_disabled_allows_anonymous_project_access(client, project_id):
    response = client.get(f"/api/geo-monitoring/projects/{project_id}")
    assert response.status_code == 200
    assert response.json()["code"] == 0


def test_api_auth_enabled_rejects_missing_bearer(auth_enabled_client):
    response = auth_enabled_client.get("/api/geo-monitoring/projects")
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == 401
    assert "Authorization" in body["message"]


def test_api_auth_enabled_accepts_valid_bearer(auth_enabled_client):
    response = auth_enabled_client.get(
        "/api/geo-monitoring/projects",
        headers={"Authorization": "Bearer tenant-a-token"},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 0


def test_api_auth_tenant_isolation_hides_other_tenant_project(auth_enabled_client):
    create_a = auth_enabled_client.post(
        "/api/geo-monitoring/projects",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={"project_name": "租户A项目", "industry": "文旅"},
    )
    assert create_a.json()["code"] == 0
    project_id = create_a.json()["data"]["id"]

    forbidden = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}",
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert forbidden.status_code == 200
    assert forbidden.json()["code"] == 40400

    allowed = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}",
        headers={"Authorization": "Bearer tenant-a-token"},
    )
    assert allowed.json()["code"] == 0


def test_citation_tracking_hides_other_tenant_project(auth_enabled_client):
    created = auth_enabled_client.post(
        "/api/geo-monitoring/projects",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={"project_name": "租户A作品追踪", "industry": "文旅"},
    )
    assert created.json()["code"] == 0
    project_id = created.json()["data"]["id"]

    forbidden = auth_enabled_client.get(
        f"/api/geo-generate/projects/{project_id}/citation-tracking/summary",
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert forbidden.status_code == 200
    assert forbidden.json()["code"] == 40400


def test_citation_tracking_delete_hides_other_tenant_work(auth_enabled_client):
    headers_a = {"Authorization": "Bearer tenant-a-token"}
    headers_b = {"Authorization": "Bearer tenant-b-token"}
    created_project = auth_enabled_client.post(
        "/api/geo-monitoring/projects",
        headers=headers_a,
        json={"project_name": "租户A删除隔离", "industry": "文旅"},
    ).json()
    assert created_project["code"] == 0
    project_id = created_project["data"]["id"]

    created_work = auth_enabled_client.post(
        f"/api/geo-generate/projects/{project_id}/citation-tracking/works/batch",
        headers=headers_a,
        json={
            "items": [
                {
                    "title": "租户A作品",
                    "url": "https://example.com/tenant-a/delete-protected",
                }
            ]
        },
    ).json()
    assert created_work["code"] == 0
    work_id = created_work["data"]["items"][0]["id"]

    forbidden = auth_enabled_client.delete(
        f"/api/geo-generate/projects/{project_id}/citation-tracking/works/{work_id}",
        headers=headers_b,
    )
    assert forbidden.status_code == 200
    assert forbidden.json()["code"] == 40400

    visible = auth_enabled_client.get(
        f"/api/geo-generate/projects/{project_id}/citation-tracking/works/{work_id}",
        headers=headers_a,
    ).json()
    assert visible["code"] == 0


def test_api_auth_setup_project_stamps_tenant_and_is_readable(auth_enabled_client):
    response = auth_enabled_client.post(
        "/api/geo-monitoring/projects:setup",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={
            "project": {"project_name": "Setup租户A", "industry": "文旅"},
            "monitor_setup": {
                "brand": {"brand_name": "SetupBrand", "brand_words": ["Setup"]},
            },
            "run_after_create": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    project_id = body["data"]["project"]["id"]

    monitor_setup = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        headers={"Authorization": "Bearer tenant-a-token"},
    )
    assert monitor_setup.json()["code"] == 0

    forbidden = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert forbidden.json()["code"] == 40400


def test_api_auth_tenant_isolation_hides_sub_resources_by_id(auth_enabled_client):
    create_a = auth_enabled_client.post(
        "/api/geo-monitoring/projects",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={"project_name": "子资源租户A", "industry": "文旅"},
    )
    project_id = create_a.json()["data"]["id"]
    prompt_set = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={"set_name": "租户A集", "version_no": "v-a-1"},
    )
    prompt_set_id = prompt_set.json()["data"]["id"]
    schedule = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={
            "name": "租户A调度",
            "cron_expr": "0 9 * * *",
            "timezone": "Asia/Shanghai",
            "enabled": True,
            "misfire_policy": "fire_once",
        },
    )
    schedule_id = schedule.json()["data"]["id"]
    keyword = auth_enabled_client.post(
        f"/api/geo-monitoring/projects/{project_id}/core-keywords",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={"keyword": "租户A词", "enabled": True},
    )
    keyword_id = keyword.json()["data"]["id"]

    for method, url, json_body in [
        ("GET", f"/api/geo-monitoring/prompt-sets/{prompt_set_id}", None),
        ("GET", f"/api/geo-monitoring/schedules/{schedule_id}", None),
        (
            "PUT",
            f"/api/geo-monitoring/core-keywords/{keyword_id}",
            {"keyword": "租户A词改", "enabled": True},
        ),
    ]:
        response = auth_enabled_client.request(
            method,
            url,
            headers={"Authorization": "Bearer tenant-b-token"},
            json=json_body,
        )
        assert response.json()["code"] == 40400, url


def test_provider_brand_rankings_isolated_by_tenant(
    auth_enabled_client, session_factory
):
    """新排名接口必须按 project_id 做租户归属校验，禁止跨租户读取。"""
    from datetime import datetime, timezone

    from app.core.id_generator_runtime import next_segment_id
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
        ObservationAnalysisState,
        ObservationBrand,
    )
    from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
    from tests.geo_monitoring.observation_factories import (
        ensure_fact_tables,
        init_segment_ids,
    )

    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="租户A排名项目", status="active", tenant_id=100
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
            tenant_id=100,
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="q")
        db.add(prompt)
        db.flush()
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="molizhishu_doubao_web",
                    platform_name="豆包",
                    model_name="molizhishu:doubao",
                    adapter_type="molizhishu",
                    extra_config={"molizhishu_platform": "doubao"},
                    enabled=True,
                )
            )
        now = datetime.now(timezone.utc)
        # Cutover 后排名榜读 eligible Observation 事实；seed 需满足就绪条件
        run = MonitorRun(
            run_no="RUN-TENANT-A",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="molizhishu",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=now,
            finished_at=now,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
            tenant_id=100,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            status="success",
            is_valid=True,
            contains_brand=False,  # Task 5：自然结果快照
            raw_text="目标品牌",
            normalized_text="目标品牌",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=now,
        )
        db.add(obs)
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationBrand(
                id=next_segment_id(),
                observation_id=obs.id,
                run_brand_scope_id=target_scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                rank_source="provider",
                rank_source_detail="all_rankings",
                in_provider_global_ranking=True,
                source_rank_json={"all_rank": 1},
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.commit()
        project_id = project.id
        run_id = run.id

    headers_b = {"Authorization": "Bearer tenant-b-token"}
    # 租户 B 访问租户 A 的排名榜 / 趋势 → 拒绝
    forbidden_list = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        params={"run_id": run_id},
        headers=headers_b,
    )
    assert forbidden_list.json()["code"] == 40400
    forbidden_trends = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌"},
        headers=headers_b,
    )
    assert forbidden_trends.json()["code"] == 40400
    # 缺省 run_id（_select_latest_run）同样受租户校验保护
    forbidden_default = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        headers=headers_b,
    )
    assert forbidden_default.json()["code"] == 40400

    # 租户 A 访问自己的排名榜 → 放行
    headers_a = {"Authorization": "Bearer tenant-a-token"}
    allowed = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        params={"run_id": run_id},
        headers=headers_a,
    )
    assert allowed.json()["code"] == 0


def test_delete_project_respects_tenant_isolation(auth_enabled_client, session_factory):
    from app.geo_monitoring.models import MonitorProject, MonitorRun, PromptSet

    create_a = auth_enabled_client.post(
        "/api/geo-monitoring/projects",
        headers={"Authorization": "Bearer tenant-a-token"},
        json={"project_name": "租户A待删", "industry": "文旅"},
    )
    assert create_a.json()["code"] == 0
    project_id = create_a.json()["data"]["id"]

    with session_factory() as db:
        prompt_set = PromptSet(
            project_id=project_id,
            set_name="租户A集",
            version_no="v1",
            status="active",
            prompt_count=0,
        )
        db.add(prompt_set)
        db.flush()
        db.add(
            MonitorRun(
                run_no=f"RUN-TENANT-DEL-{project_id}",
                project_id=project_id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                platform_codes=["doubao"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
            )
        )
        db.commit()

    forbidden = auth_enabled_client.delete(
        f"/api/geo-monitoring/projects/{project_id}",
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert forbidden.json()["code"] == 40400

    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        assert project is not None
        assert project.is_deleted is False
        run = (
            db.query(MonitorRun)
            .filter(MonitorRun.project_id == project_id)
            .one()
        )
        assert run.is_deleted is False

    allowed = auth_enabled_client.delete(
        f"/api/geo-monitoring/projects/{project_id}",
        headers={"Authorization": "Bearer tenant-a-token"},
    )
    assert allowed.json()["code"] == 0

    missing = auth_enabled_client.get(
        f"/api/geo-monitoring/projects/{project_id}",
        headers={"Authorization": "Bearer tenant-a-token"},
    )
    assert missing.json()["code"] == 40400


def test_provider_callback_does_not_require_bearer_auth(
    auth_enabled_client,
    monkeypatch,
):
    from app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "MOLIZHISHU_CALLBACK_TOKEN", "callback-secret")

    response = auth_enabled_client.post(
        "/api/geo-monitoring/provider-callbacks/molizhishu",
        json={"taskId": "missing-task"},
        headers={"X-Callback-Token": "callback-secret"},
    )
    assert response.status_code == 200
    assert response.json()["code"] != 401


def test_prod_allows_api_auth_disabled(monkeypatch, tmp_path):
    from tests.test_config import (
        _apply_prod_baseline_env,
        _prod_required_overrides,
        make_settings,
    )

    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides["API_AUTH_ENABLED"] = False
    overrides["API_AUTH_BEARER_TOKENS"] = ""
    overrides["API_AUTH_TOKEN_MAP_JSON"] = "[]"
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)

    assert settings.APP_ENV == "prod"
    assert settings.API_AUTH_ENABLED is False
    assert settings.parsed_api_auth_token_entries() == []

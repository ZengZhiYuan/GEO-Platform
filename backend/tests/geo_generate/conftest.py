"""生成域共享测试夹具：鉴权 client、fake OSS、样例任务。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.security import AuthContext

_AUTH_TOKEN_MAP = (
    '[{"token":"tenant-a-token","tenant_id":100,"actor_id":1001},'
    '{"token":"tenant-b-token","tenant_id":200,"actor_id":2001}]'
)


@pytest.fixture
def fake_oss(client):
    """可断言的 Fake OSS，并注入到 geo-generate OSS 依赖。"""
    from unittest.mock import Mock

    from app.geo_generate.api.deps import get_oss_confirmer, get_oss_deleter
    from app.main import app

    oss = Mock()
    app.dependency_overrides[get_oss_confirmer] = lambda: oss
    app.dependency_overrides[get_oss_deleter] = lambda: oss
    return oss


@pytest.fixture
def failing_oss(client):
    """delete 失败的 OSS，注入依赖供删除失败用例。"""
    from unittest.mock import Mock

    from app.geo_generate.api.deps import get_oss_confirmer, get_oss_deleter
    from app.main import app

    oss = Mock()
    oss.delete.side_effect = RuntimeError("delete failed")
    app.dependency_overrides[get_oss_confirmer] = lambda: oss
    app.dependency_overrides[get_oss_deleter] = lambda: oss
    return oss


@pytest.fixture
def auth_enabled_client(session_factory, monkeypatch):
    """等价于 test_security.auth_enabled_client，供 geo_generate 目录注入。"""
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


@pytest.fixture
def sample_kb_task(db, project_id, target_brand_id):
    from app.geo_generate.repositories import kb_tasks as kb_task_repo

    task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=target_brand_id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash="c" * 64,
        source_material_ids=[1, 2],
        status="pending",
    )
    db.commit()
    db.refresh(task)
    return task


@pytest.fixture
def auth_context(monkeypatch):
    """服务层租户上下文：auth_context(tenant_id=...) 启用鉴权后写入当前租户。"""
    state: dict[str, AuthContext] = {"ctx": AuthContext.anonymous()}

    def _set(*, tenant_id: int | None = None, actor_id: int | None = None) -> AuthContext:
        state["ctx"] = AuthContext(
            enabled=True,
            tenant_id=tenant_id,
            actor_id=actor_id if actor_id is not None else tenant_id,
        )
        return state["ctx"]

    monkeypatch.setattr(
        "app.geo_monitoring.services.tenant_access.get_current_auth",
        lambda: state["ctx"],
    )
    return _set


@pytest.fixture
def project_a(db):
    """租户 100 下的监测项目，并预置目标品牌。"""
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(
        project_name="租户A项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌A",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(project)
    return project


@pytest.fixture
def target_brand(db):
    """返回目标品牌 ORM（含 project_id / id）。"""
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(
        project_name="KB作用域项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(brand)
    return brand


@pytest.fixture
def ready_material(db, target_brand):
    """status=ready 且 oss_id=OSS-1 的素材，供 OSS 删除回滚测试。"""
    from app.geo_generate.models import BrandMaterial

    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="ready.docx",
        material_type="word",
        file_size_bytes=128,
        oss_id="OSS-1",
        status="ready",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row

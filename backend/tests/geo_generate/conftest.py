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
    """可断言的 Fake OSS，并注入到 geo-generate OSS 依赖。

    图片 / 素材 / logo 创建均经 confirm_oss_entities 走 confirm_batch。
    """
    from unittest.mock import Mock

    from app.geo_generate.core.deps import get_oss_confirmer, get_oss_deleter
    from app.main import app

    oss = Mock()
    # 显式可调用，避免误用时 AttributeError 掩盖断言
    oss.confirm = Mock()
    oss.confirm_batch = Mock()
    app.dependency_overrides[get_oss_confirmer] = lambda: oss
    app.dependency_overrides[get_oss_deleter] = lambda: oss
    return oss


@pytest.fixture
def fake_llm(client):
    """注入 Fake GenerateLlm 懒工厂；默认返回含全部模板标题的整份 md。"""
    from unittest.mock import Mock

    from app.geo_generate.core.deps import get_generate_llm_factory
    from app.geo_generate.knowledge.template import KNOWLEDGE_TEMPLATE
    from app.geo_generate.knowledge.markdown import render_knowledge_markdown
    from app.main import app

    content_by_key = {
        leaf.kb_key: f"AI-{leaf.title}" for leaf in KNOWLEDGE_TEMPLATE
    }
    llm = Mock()
    llm.generate_text = Mock(
        return_value=render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    )
    # 覆盖返回懒工厂（外层无参），避免 FastAPI 把 factory 的 context 参数分析成 query 参数
    app.dependency_overrides[get_generate_llm_factory] = lambda: (
        lambda context: llm
    )
    return llm


@pytest.fixture
def fake_kb(client):
    """注入 FakeKnowledgeBaseClient；记录 ingest/delete，不连真实 KB。"""
    from app.geo_generate.core.deps import get_knowledge_base_client
    from app.geo_generate.core.kb_client import FakeKnowledgeBaseClient
    from app.main import app

    kb = FakeKnowledgeBaseClient()
    app.dependency_overrides[get_knowledge_base_client] = lambda: kb
    return kb


@pytest.fixture(autouse=True)
def _auto_fake_kb_for_client(request):
    """解析/竞品/删除 API 已 Depends KB 客户端；有 client 时默认注入 Fake。"""
    if "client" not in request.fixturenames:
        return
    request.getfixturevalue("fake_kb")


@pytest.fixture
def failing_oss(client):
    """delete 失败的 OSS，注入依赖供删除失败用例。"""
    from unittest.mock import Mock

    from app.geo_generate.core.deps import get_oss_confirmer, get_oss_deleter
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

    from app.geo_generate.core.deps import get_knowledge_base_client
    from app.geo_generate.core.kb_client import FakeKnowledgeBaseClient

    app.dependency_overrides[get_db] = override_get_db
    # 独立 create_app() 实例，不共享 client 的 Fake KB 覆盖
    app.dependency_overrides[get_knowledge_base_client] = (
        lambda: FakeKnowledgeBaseClient()
    )
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        get_settings.cache_clear()


@pytest.fixture
def sample_kb_task(db, project_id, target_brand_id):
    from app.geo_generate.tasks import repo as kb_task_repo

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
    from app.geo_generate.materials.models import BrandMaterial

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


class _AuthedClient:
    """给 TestClient 固定 Authorization，便于跨租户参数化请求。"""

    def __init__(self, client: TestClient, token: str):
        self._client = client
        self._headers = {"Authorization": f"Bearer {token}"}

    def _merge_headers(self, kwargs: dict) -> dict:
        headers = dict(self._headers)
        headers.update(kwargs.pop("headers", None) or {})
        kwargs["headers"] = headers
        return kwargs

    def get(self, url, **kwargs):
        return self._client.get(url, **self._merge_headers(kwargs))

    def post(self, url, **kwargs):
        return self._client.post(url, **self._merge_headers(kwargs))

    def put(self, url, **kwargs):
        return self._client.put(url, **self._merge_headers(kwargs))

    def delete(self, url, **kwargs):
        return self._client.delete(url, **self._merge_headers(kwargs))


@pytest.fixture
def tenant_b_client(auth_enabled_client):
    """租户 200 的鉴权 client。"""
    return _AuthedClient(auth_enabled_client, "tenant-b-token")


@pytest.fixture
def tenant_a_resources(db):
    """租户 100 下可被跨租户探测的素材/任务/图片/竞品资源。"""
    from app.geo_generate.materials.models import BrandMaterial
    from app.geo_generate.tasks.models import BrandKbTask
    from app.geo_generate.competitors.models import CompetitorKb
    from app.geo_generate.assets.models import KbImage
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(
        project_name="跨租户探测项目A",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id,
        brand_name="目标品牌A",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品品牌A",
        brand_type="competitor",
        status="active",
        tenant_id=100,
    )
    db.add_all([target, competitor])
    db.flush()

    material = BrandMaterial(
        project_id=project.id,
        brand_id=target.id,
        name="cross-tenant.pdf",
        material_type="pdf",
        file_size_bytes=64,
        oss_id="OSS-CROSS-TENANT",
        status="ready",
        content_hash="a" * 64,
    )
    task = BrandKbTask(
        project_id=project.id,
        brand_id=target.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash="b" * 64,
        source_material_ids=[],
        status="pending",
    )
    image = KbImage(
        project_id=project.id,
        brand_id=target.id,
        group_id=None,
        file_name="cross.webp",
        oss_id="OSS-CROSS-IMG",
        sort_order=0,
    )
    kb = CompetitorKb(
        project_id=project.id,
        brand_id=competitor.id,
        aliases=None,
        description=None,
        url="https://competitor-a.test",
        vector_content="竞品名称：竞品品牌A\n竞品URL：https://competitor-a.test",
        content_hash="c" * 64,
    )
    db.add_all([material, task, image, kb])
    db.commit()
    db.refresh(material)
    db.refresh(task)
    db.refresh(image)
    db.refresh(competitor)
    return {
        "project_id": project.id,
        "brand_id": target.id,
        "material_id": material.id,
        "task_id": task.id,
        "image_id": image.id,
        "competitor_brand_id": competitor.id,
    }

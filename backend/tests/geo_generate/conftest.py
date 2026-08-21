"""生成域共享测试夹具：鉴权 client、fake OSS、样例任务、文章生成测试符号。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import AuthContext
from app.core.timezone import now_store
from app.geo_generate.models import (
    BrandMaterial,
    GenerateArticle,
    OptimizationAnalysis,
    OptimizationIssue,
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
)
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.knowledge.client import (
    FakeKnowledgeBaseClient,
    KbDocument,
    KnowledgeBaseError,
)
from app.geo_generate.services.knowledge.markdown import render_knowledge_markdown
from app.geo_generate.services.knowledge.template import KNOWLEDGE_TEMPLATE
from app.geo_generate.services.task_inputs import sha256_text
from app.geo_monitoring.models import Brand, MonitorProject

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

    from app.geo_generate.api.deps import get_oss_confirmer, get_oss_deleter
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

    from app.geo_generate.api.deps import get_generate_llm_factory
    from app.geo_generate.services.knowledge.template import KNOWLEDGE_TEMPLATE
    from app.geo_generate.services.knowledge.markdown import render_knowledge_markdown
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
    from app.geo_generate.api.deps import get_knowledge_base_client
    from app.geo_generate.services.knowledge.client import FakeKnowledgeBaseClient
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

    from app.geo_generate.api.deps import get_knowledge_base_client
    from app.geo_generate.services.knowledge.client import FakeKnowledgeBaseClient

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
    from app.geo_generate.models import BrandMaterial, BrandKbTask, CompetitorKb, KbImage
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


# ---------------------------------------------------------------------------
# 文章生成测试符号（跨文件 import 下沉；测试精简治理 Task 7）
# ---------------------------------------------------------------------------


class FakeToolCallingChatModel(BaseChatModel):
    """脚本式 tool-calling chat model：按序返回队列消息并记录收到的 messages。

    脚本耗尽后可通过 ``loop_tool_call=True`` 持续返回新的 ``search_knowledge``
    工具调用（每次唯一 id），用于步数预算测试。
    """

    _script: list[AIMessage] = PrivateAttr(default_factory=list)
    _seen: list[list[object]] = PrivateAttr(default_factory=list)
    _loop_tool_call: bool = PrivateAttr(default=False)

    def __init__(
        self, script: list[AIMessage] = (), *, loop_tool_call: bool = False
    ) -> None:
        super().__init__()
        self._script = list(script)
        self._loop_tool_call = loop_tool_call

    @property
    def seen_messages(self) -> list[list[object]]:
        return list(self._seen)

    def _generate(
        self, messages, stop=None, run_manager=None, **kwargs
    ) -> ChatResult:
        self._seen.append(list(messages))
        if self._script:
            message = self._script.pop(0)
        elif self._loop_tool_call:
            message = self._new_loop_tool_call_message()
        else:
            raise AssertionError("FakeToolCallingChatModel script exhausted")
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _new_loop_tool_call_message(self) -> AIMessage:
        call_id = f"loop-call-{len(self._seen)}"
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "search_knowledge",
                    "args": {"query": "持续检索"},
                    "id": call_id,
                }
            ],
        )

    def bind_tools(self, tools, *, tool_choice=None, strict=None, **kwargs):
        # 脚本式模型自行决定 tool_calls，绑定直接返回自身即可
        return self

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling"


def _seed_analysis_with_issue(
    db,
    *,
    project_id: int,
    tenant_id: int,
    platforms: list[dict],
    status: str = "succeeded",
    prompt_id: int = 1,
):
    now = now_store()
    analysis = OptimizationAnalysis(
        project_id=project_id,
        tenant_id=tenant_id,
        target_brand_id=1,
        period_start=now - timedelta(days=7),
        period_end=now,
        monitor_run_ids=[],
        status=status,
        completed_at=now if status == "succeeded" else None,
    )
    db.add(analysis)
    db.flush()
    issue = OptimizationIssue(
        analysis_id=analysis.id,
        project_id=project_id,
        tenant_id=tenant_id,
        prompt_id=prompt_id,
        prompt_text="q",
        prompt_type="ask",
        prompt_type_label="询问",
        contains_brand=True,
        platform_results=platforms,
        reason_prompt={},
        optimization_reason="r",
        priority="high",
        analyzed_at=now,
    )
    db.add(issue)
    db.flush()
    return analysis, issue


def _seed_skeleton_run_with_guides(db, *, project_id: int, tenant_id: int, guides: list[dict]):
    now = now_store()
    run = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=tenant_id,
        status="succeeded",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    db.add(run)
    db.flush()
    for guide in guides:
        combo_tasks = tasks_repo.insert_combo_tasks(
            db,
            [
                {
                    "run_id": run.id,
                    "tenant_id": tenant_id,
                    "kind": "combo",
                    "normalized_domain": guide["normalized_domain"],
                    "site_name": guide.get("site_name") or guide["normalized_domain"],
                    "article_type_code": guide["article_type_code"],
                    "article_type_name": guide.get("article_type_name")
                    or guide["article_type_code"],
                    "input_snapshot": {"urls": []},
                    "status": "succeeded",
                }
            ],
        )
        db.add(
            SkeletonArticleGuide(
                skeleton_task_id=combo_tasks[0].id,
                run_id=run.id,
                tenant_id=tenant_id,
                article_type_code=guide["article_type_code"],
                article_subtype_code=guide.get("article_subtype_code", ""),
                **{
                    key: value
                    for key, value in guide.items()
                    if key
                    not in {
                        "normalized_domain",
                        "site_name",
                        "article_type_code",
                        "article_subtype_code",
                        "article_type_name",
                    }
                },
            )
        )
    db.flush()
    return run


def seed_valid_generation_selection(db, target_brand):
    """生成闭环有效选择：succeeded analysis + issue + 可用骨架（closure 用例用）。"""
    analysis, issue = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
    )
    _seed_skeleton_run_with_guides(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        guides=[
            {
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_howto",
                "article_type_name": "攻略类",
                "status": "succeeded",
                "citation_count": 5,
                "ai_platform_counts": {"deepseek": 2, "doubao": 1},
            }
        ],
    )
    return analysis, issue


def _article_snapshot_fields(**overrides: dict) -> dict:
    fields = dict(
        optimization_analysis_id=10,
        optimization_issue_ids=[101],
        optimization_snapshot={
            "analysis": {"id": 10, "status": "succeeded"},
            "issues": [
                {
                    "id": 101,
                    "issue_text": "选题问题",
                    "reason_prompt": "内部理由提示词-不得出现",
                }
            ],
        },
        publication_source={
            "source_id": "example.com",
            "source_name": "Example",
            "source_category_code": "media",
            "source_category_name": "媒体",
        },
        adapted_platform=[
            {"platform_code": "deepseek", "platform_name": "DeepSeek"},
        ],
        article_type={
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
        },
        image=[],
        status="pending",
        title=None,
        tenant_id=100,
    )
    fields.update(overrides)
    return fields


def _seed_usable_guide(
    db: Session,
    *,
    project_id: int,
    domain: str = "example.com",
    article_type_code: str = "form_howto",
    guide_markdown: str = "可用骨架 Markdown",
):
    """写入一条 succeeded 的骨架 guide，使流水线实时上下文有可用骨架。"""
    run = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=100,
        status="succeeded",
        window_start=now_store() - timedelta(days=30),
        window_end=now_store(),
        top_n=30,
        completed_at=now_store(),
    )
    db.add(run)
    db.flush()
    combo_tasks = tasks_repo.insert_combo_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": 100,
                "kind": "combo",
                "normalized_domain": domain,
                "site_name": "示例站",
                "article_type_code": article_type_code,
                "article_type_name": "攻略类",
                "input_snapshot": {"urls": []},
                "status": "succeeded",
            }
        ],
    )
    guide = SkeletonArticleGuide(
        skeleton_task_id=combo_tasks[0].id,
        run_id=run.id,
        tenant_id=100,
        article_type_code="form_howto",
        status="succeeded",
        url_count=1,
        citation_count=1,
        guide_markdown=guide_markdown,
        guide_json={
            "schema_version": 1,
            "sections": [{"order": 1, "heading_pattern": "标题", "guidance": "指导"}],
        },
    )
    db.add(guide)
    db.flush()
    return run


@pytest.fixture
def live_target_brand(db: Session) -> Brand:
    project = MonitorProject(
        project_name="文章生成流水线项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="流水线目标品牌",
        brand_type="target",
        status="active",
        official_domain="brand.test",
        description="目标品牌描述",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(brand)
    return brand


@pytest.fixture
def pending_article_with_live_context(db: Session, live_target_brand: Brand) -> int:
    _seed_usable_guide(db, project_id=live_target_brand.project_id)
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
        ),
    )
    db.commit()
    db.refresh(row)
    return int(row.id)


@pytest.fixture
def pending_article_without_guide(db: Session, live_target_brand: Brand) -> int:
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
        ),
    )
    db.commit()
    db.refresh(row)
    return int(row.id)


def _load_article(session_factory, article_id: int) -> GenerateArticle:
    with session_factory() as db:
        row = article_repo.get_by_id(db, article_id)
        assert row is not None
        # 脱离会话后仍可读属性
        db.expunge(row)
        return row


def _load_article_including_deleted(
    session_factory, article_id: int
) -> GenerateArticle:
    with session_factory() as db:
        row = db.execute(
            select(GenerateArticle).where(GenerateArticle.id == article_id)
        ).scalar_one_or_none()
        assert row is not None
        db.expunge(row)
        return row


# ---------------------------------------------------------------------------
# 知识 / 竞品运维日志相关测试符号（跨文件 import 下沉；测试精简治理 Task 7）
# ---------------------------------------------------------------------------

_AI_CONTENT_BY_KEY = {
    "brand.perspective": "AI 品牌视角",
    "brand.sales": "AI 销售视角",
    "brand.reviews": "AI 好评素材",
    "brand.official_materials": "AI 官方宣传物料",
    "brand.redlines": "AI 红线事件",
}


def _ai_md(*, clear_keys: set[str] | None = None) -> str:
    content = dict(_AI_CONTENT_BY_KEY)
    for key in clear_keys or ():
        content[key] = ""
    return render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content)


BASE_URL = "https://kb.example.test"
API_KEY = "kb-test-api-key"


def _sample_doc(**overrides: dict) -> KbDocument:
    data = {
        "resource_type": "brand",
        "brand_key": "42",
        "title": "素材标题",
        "content_markdown": "# 标题\n\n正文",
        "tags": {
            "content_type": "material",
            "project_id": "7",
            "material_id": "99",
            "content_hash": "abc",
            "tenant_id": "biz-tenant",
        },
    }
    data.update(overrides)
    return KbDocument(**data)


class _FailIngestClient(FakeKnowledgeBaseClient):
    """delete 成功，ingest 抛错，用于替换失败规则。"""

    def ingest(self, doc):  # noqa: ANN001
        raise KnowledgeBaseError("kb ingest failed status=500 code=1 message=boom")


def _ready_material(
    db,
    *,
    content: str = "# 素材正文\n\n解析全文",
    vector_raw_id: str | None = None,
    name: str = "brief.md",
) -> BrandMaterial:
    project = MonitorProject(
        project_name="向量化素材项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌-向量",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.flush()
    material = BrandMaterial(
        project_id=project.id,
        brand_id=brand.id,
        name=name,
        material_type="markdown",
        file_size_bytes=64,
        oss_id="OSS-VEC-1",
        parsed_content=content,
        content_hash=sha256_text(content),
        status="ready",
        vector_raw_id=vector_raw_id,
        tenant_id=100,
    )
    db.add(material)
    db.commit()
    db.refresh(material)
    return material


@pytest.fixture
def project(db):
    """竞品别名生成项目（下沉自 test_competitor_alias_generate；其他文件同名
    本地 fixture 优先遮蔽，不受影响）。"""
    row = MonitorProject(project_name="竞品别名生成项目", status="active", tenant_id=100)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row

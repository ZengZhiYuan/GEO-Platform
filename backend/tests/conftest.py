import os
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import BigInteger, Integer, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


os.environ["APP_DEBUG"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["APP_TIMEZONE"] = "UTC"
os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["REDIS_URL"] = "redis://test-redis.invalid:6379/15"
os.environ["DRAMATIQ_BROKER"] = "stub"
os.environ["NACOS_ENABLED"] = "false"
# 隔离测试命名空间；不得依赖开发机隐式 ID_SEGMENT_NAMESPACE。
os.environ["ID_SEGMENT_NAMESPACE"] = "12"

_AUTH_TOKEN_MAP = (
    '[{"token":"tenant-a-token","tenant_id":100,"actor_id":1001},'
    '{"token":"tenant-b-token","tenant_id":200,"actor_id":2001}]'
)

# 官方平台默认启用测试凭证；模力指数默认关闭，需 molizhishu_client fixture 覆盖启用路径。
for _env_key, _env_value in {
    "DOUBAO_ENABLED": "true",
    "DOUBAO_API_KEYS": "test-doubao-key",
    "DOUBAO_MODEL": "test-doubao-model",
    "QWEN_ENABLED": "true",
    "QWEN_API_KEYS": "test-qwen-key",
    "QWEN_MODEL": "test-qwen-model",
    "YUANBAO_ENABLED": "true",
    "YUANBAO_MODEL": "test-yuanbao-model",
    "YUANBAO_CREDENTIALS_JSON": '[{"secret_id":"test-sid","secret_key":"test-skey"}]',
    "DEEPSEEK_ENABLED": "true",
    "DEEPSEEK_API_KEYS": "test-deepseek-key",
    "DEEPSEEK_MODEL": "test-deepseek-model",
    "KIMI_ENABLED": "true",
    "KIMI_API_KEYS": "test-kimi-key",
    "KIMI_MODEL": "test-kimi-model",
    "AIDSO_ENABLED": "false",
    "AIDSO_API_TOKEN": "",
    "MOLIZHISHU_ENABLED": "false",
    "MOLIZHISHU_API_TOKEN": "",
    "AGENT_LLM_BASE_URL": "https://agent.test/v1",
    "AGENT_LLM_API_KEY": "test-agent-key",
    "AGENT_LLM_MODEL": "test-agent-model",
    "API_AUTH_ENABLED": "false",
    "WORK_CITATION_TRACKING_ENABLED": "true",
    # 测试默认关闭作品新增 LLM 域名分类，保护既有创建测试行为；新功能测试显式开启
    "WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED": "false",
    "API_AUTH_TOKEN_MAP_JSON": "[]",
    "NACOS_PASSWORD": "",
    "NACOS_ACCESS_TOKEN": "",
}.items():
    os.environ[_env_key] = _env_value


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "integration: requires reachable PostgreSQL (see MIGRATION_TEST_DATABASE_URL)",
    )


@compiles(BigInteger, "sqlite")
def compile_big_integer_for_sqlite(type_, compiler, **kw):
    return compiler.visit_INTEGER(Integer(), **kw)


@pytest.fixture
def session_factory():
    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401
    import app.geo_generate.models  # noqa: F401
    import app.geo_monitoring.reports.storage  # noqa: F401
    # 分析阶段实体（AgentExecution/PlatformAnalysis/...）注册在 Base.metadata，
    # 需随 create_all 建表，否则 stop-monitoring 级联软删除在单文件运行时缺表
    from app.geo_monitoring.services import analysis  # noqa: F401

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _do_connect(dbapi_connection, connection_record):
        # 禁用 sqlite3 自动 BEGIN，改由 do_begin 事件显式控制（官方
        # sqlite_enabling_transactions 模式），对齐 PostgreSQL 事务语义：
        # 默认隐式事务下 SAVEPOINT 会隐式 BEGIN、RELEASE SAVEPOINT 会把
        # 该隐式事务提交掉，此后 rollback 变 no-op——依赖回滚语义的代码
        # （如 sentiment 节点回滚 normalize 未提交写入）在测试中假绿。
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _do_begin(conn):
        # 官方 sqlite_enabling_transactions 模式：显式发送 BEGIN。
        # 嵌套事务（SAVEPOINT）直接执行 SAVEPOINT SQL，不触发 begin 事件。
        # 守卫检查 DBAPI 层状态：StaticPool 单连接被多 session 共享时，
        # 后续 session 复用已有事务，不重复 BEGIN（对齐旧隐式事务行为）。
        dbapi = conn.connection.dbapi_connection
        if not dbapi.in_transaction:
            conn.exec_driver_sql("BEGIN")
    Base.metadata.create_all(engine)
    # Observation 事实表不注册在 Base.metadata（观察模型未随 models/__init__ 导入），
    # 需显式建表；IdSegmentAllocation 与 NEW_FACT_TABLES 供事实 ID 号段生成使用。
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.geo_monitoring.source_article_models import (
        BrandSentimentPhraseCitation,
    )
    from app.models.id_segment import IdSegmentAllocation

    IdSegmentAllocation.__table__.create(engine, checkfirst=True)
    for table in NEW_FACT_TABLES:
        table.create(engine, checkfirst=True)
    BrandSentimentPhraseCitation.__table__.create(engine, checkfirst=True)
    from prompt_library_seed import seed_prompt_library

    with sessionmaker(bind=engine)() as seed_session:
        seed_prompt_library(seed_session)
        seed_session.commit()
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    from app.worker.actors import analysis as analysis_actor
    from app.worker.actors import analytics_cache as analytics_cache_actor
    from app.worker.actors import article_generation as article_generation_actor
    from app.worker.actors import optimization_analysis as optimization_analysis_actor
    from app.worker.actors import report as report_actor

    analysis_actor.configure_session_factory(factory)
    analytics_cache_actor.configure_session_factory(factory)
    optimization_analysis_actor.configure_session_factory(factory)
    report_actor.configure_session_factory(factory)
    article_generation_actor.configure_session_factory(factory)
    try:
        yield factory
    finally:
        article_generation_actor.reset_session_factory()
        report_actor.reset_session_factory()
        optimization_analysis_actor.reset_session_factory()
        analytics_cache_actor.reset_session_factory()
        analysis_actor.reset_session_factory()
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def db(session_factory) -> Generator[Session, None, None]:
    # 事实 ID 号段生成器绑定测试引擎（app.main lifespan 绑定的是 SessionLocal，
    # 对 :memory: 引擎失效）；调度等创建 Observation 矩阵的路径依赖进程级生成器。
    from app.core.id_generator_runtime import (
        initialize_id_generator,
        shutdown_id_generator,
    )

    initialize_id_generator(session_factory)
    # 预热号段缓冲：号段预留经独立会话提交共享连接（StaticPool 单连接），
    # 若发生在测试中途，会使外层会话已打开的事务失效、后续写入落入 sqlite
    # 自动提交并破坏回滚语义；fixture 期一次性领取，避免测试中途再预留。
    from app.core.id_generator_runtime import next_segment_ids as _warm_segment_ids

    _warm_segment_ids(1)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        shutdown_id_generator()


@pytest.fixture
def client(session_factory) -> Generator[TestClient, None, None]:
    from app.core.config import get_settings
    from app.core.database import get_db
    from app.geo_monitoring.services import collection as collection_service
    from app.main import app

    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            # lifespan 用 SessionLocal 初始化号段生成器，对 :memory: 测试引擎失效；
            # 进入应用上下文后以测试 session_factory 重绑，供 API 创建 Observation 矩阵使用。
            from app.core.id_generator_runtime import (
                initialize_id_generator,
                next_segment_ids,
            )

            initialize_id_generator(session_factory)
            # 重绑后同样预热号段缓冲（见 db fixture 注释：避免测试中途预留
            # 经独立会话提交共享连接破坏回滚语义）。
            next_segment_ids(1)
            yield test_client
    finally:
        from app.core.id_generator_runtime import shutdown_id_generator

        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        shutdown_id_generator()


@pytest.fixture
def auth_enabled_client(session_factory, monkeypatch):
    """启用 API 鉴权并提供隔离租户的公共测试客户端。"""
    monkeypatch.setenv("APP_DEBUG", "false")
    monkeypatch.setenv("API_AUTH_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_TOKEN_MAP_JSON", _AUTH_TOKEN_MAP)
    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.core.database import get_db
    from app.geo_generate.api.deps import get_knowledge_base_client
    from app.geo_generate.services.knowledge.client import FakeKnowledgeBaseClient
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
    app.dependency_overrides[get_knowledge_base_client] = (
        lambda: FakeKnowledgeBaseClient()
    )
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            from app.core.id_generator_runtime import initialize_id_generator

            initialize_id_generator(session_factory)
            yield test_client
    finally:
        from app.core.id_generator_runtime import shutdown_id_generator

        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        shutdown_id_generator()
        get_settings.cache_clear()


@pytest.fixture
def molizhishu_client(client, session_factory, monkeypatch):
    """启用模力指数运行时配置，供默认 molizhishu Run 创建成功路径测试。"""
    from app.core.config import get_settings
    from app.geo_monitoring.services import collection as collection_service

    # monkeypatch 负责在测试结束后还原 MOLIZHISHU 环境变量，避免污染后续测试。
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "test-molizhishu-token")
    get_settings.cache_clear()
    runtime_settings = get_settings()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=runtime_settings,
        )
    )
    yield client
    # 清空 Settings 缓存，避免残留「启用态」快照在环境变量还原后被读到；
    # 运行时由 client fixture 的 teardown reset_runtime() 复位。
    get_settings.cache_clear()


@pytest.fixture
def project_id(session_factory) -> int:
    # 直接构造测试项目，避免依赖已禁用的 POST /projects 建立测试前置数据
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        project = MonitorProject(project_name="测试监测项目", status="active")
        db.add(project)
        db.commit()
        return project.id


@pytest.fixture
def target_brand_id(client, project_id) -> int:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "目标品牌", "brand_type": "target"},
    )
    assert response.json()["code"] == 0
    return response.json()["data"]["id"]

# RabbitMQ Broker 与 Redis 专职缓存改造 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将生产异步任务 broker 从 Redis 迁移到 RabbitMQ，让 Redis 只承担缓存职责，并把原 Redis 凭证轮换运行态迁移到 PostgreSQL。

**Architecture:** 采用三层分工：RabbitMQ 只做 Dramatiq 消息 broker，Redis 只做可丢弃缓存，PostgreSQL 保存可审计、可事务保护的凭证运行态。业务事实源继续保留在 PostgreSQL，Dramatiq 消息仍只携带 `task_id`、`batch_id`、`run_id`、`report_id` 等轻量 ID，避免扩大 broker 迁移风险。

**Tech Stack:** Python 3.12、FastAPI、Pydantic Settings、SQLAlchemy 2.0、Alembic、Dramatiq RabbitMQ broker、RabbitMQ、Redis、PostgreSQL、Pytest、Docker Compose。

## Global Constraints

- 生产环境 `APP_ENV=prod` 下不得使用 `DRAMATIQ_BROKER=stub`。
- 目标生产 broker 为 `DRAMATIQ_BROKER=rabbitmq`，连接来自 `RABBITMQ_URL`。
- 测试服务器已部署 RabbitMQ，并已提供可用 `RABBITMQ_URL`；真实连接串只能写入测试服务器 `.env`、Nacos 或密钥系统，不得写入仓库、文档示例、测试 fixture、日志或 change-note。
- `REDIS_URL` 保留，但只用于缓存、缓存 ready 和缓存客户端，不再用于 Dramatiq broker 或凭证轮换状态。
- 凭证轮换状态不得存入 RabbitMQ；RabbitMQ 只承担消息投递、延迟重试和 worker 消费。
- 凭证运行态不得保存明文 API Key、secret_id 或 secret_key，只保存 `platform_code`、`fingerprint`、状态、冷却时间和游标。
- 业务状态继续以 PostgreSQL 为事实源；Dramatiq 消息只携带资源 ID。
- 测试继续使用 SQLite、Stub broker、mock HTTP 和 Fake Agent LLM，不连接真实 RabbitMQ、Redis 或真实平台。
- 新增数据库结构必须提供 Alembic migration，并验证 `alembic heads` 与 `alembic upgrade head --sql`。
- 接口、配置、ready 响应或部署契约变化必须新增 `docs/change-notes/<topic>.md`；当前功能分支不直接修改 `docs/API接口文档.md` 或 `docs/原型功能_API映射整合精简版.md`，除非用户明确指定文档集成。
- 未经用户明确授权，不创建或切换分支，不提交，不推送，不创建 PR。

---

## 0. 已知测试环境与密钥处理

RabbitMQ 已在测试服务器部署完成，本方案不再包含 RabbitMQ 服务安装任务。实施时直接复用测试服务器注入的 `RABBITMQ_URL`，并通过 `/ready`、Dramatiq worker 启动日志和一条低成本测试 Run 验证 broker 可用。

安全边界：

```text
真实 RABBITMQ_URL 已包含用户名、密码、主机和 vhost，只能存在于服务器 .env、Nacos 或密钥系统。
仓库内所有示例一律使用 amqp://<user>:<password>@<rabbitmq-host>:5672/<vhost>。
自动化测试只能使用 rabbitmq.example.test 这类假域名和假密码。
日志、ready 响应、preflight 输出和 release observability 输出必须使用脱敏 target。
```

实施前检查：

```powershell
# 在测试服务器上执行，不把连接串打印到终端日志；只确认变量存在。
if (-not $env:RABBITMQ_URL) { throw "RABBITMQ_URL is not configured" }

# 在仓库中执行，确认没有真实 RabbitMQ 连接串或真实凭证落入文件。
# 检查重点是：不要出现真实用户名、真实主机、真实密码片段或非占位 RABBITMQ_URL。
git diff -- .env.example README.md docs backend
```

Expected:

```text
第一条命令无输出且不抛错。
第二条命令只允许出现占位示例和脱敏 target；若出现真实连接信息，必须先移除再继续。
```

---

## 1. 最终职责边界

| 领域 | 改造前 | 改造后 |
| --- | --- | --- |
| Dramatiq broker | Redis `RedisBroker(REDIS_URL)` | RabbitMQ `RabbitmqBroker(url=RABBITMQ_URL)` |
| 测试 broker | Dramatiq `StubBroker` | 保持 `StubBroker` |
| 缓存 | 少量进程内缓存；Redis 被 broker/key-pool 复用 | Redis 专职缓存，统一 cache client |
| 凭证轮换游标 | Redis `INCR geo:cred:<platform>:cursor` | PostgreSQL 行级状态/事务更新 |
| 凭证健康状态 | Redis hash `healthy/cooling/disabled` | PostgreSQL `geo_credential_runtime_state` |
| ready | database + redis | database + broker + cache + platform_runtime |
| 队列深度观测 | Redis `LLEN dramatiq:<queue>` | RabbitMQ Management API 或 broker diagnostic fallback |

## 2. 文件结构与职责

### 配置与 broker

- Modify: `backend/requirements.txt`
  - 将 Dramatiq 依赖从 `dramatiq[redis]` 调整为同时支持 RabbitMQ 与 Redis 客户端。
- Modify: `backend/app/core/config.py`
  - 增加 `RABBITMQ_URL`。
  - 将 `DRAMATIQ_BROKER` 合法值扩展为 `stub`、`redis`、`rabbitmq`。
  - 生产环境要求 `DRAMATIQ_BROKER=rabbitmq`。
  - 将 runtime summary 拆分为 `broker` 与 `cache` 目标。
- Modify: `backend/app/worker/broker.py`
  - 支持 `RabbitmqBroker`。
  - 保留 `RedisBroker` 兼容路径用于灰度或回滚。
  - 保留 `StubBroker` 测试路径。
- Modify: `backend/tests/test_config.py`
  - 覆盖生产 broker 校验、`RABBITMQ_URL` 脱敏和 Redis cache URL 继续可用。
- Create: `backend/tests/worker/test_broker_factory.py`
  - 覆盖 `stub`、`redis`、`rabbitmq` 三种 broker factory 分支。

### ready、preflight 与观测

- Modify: `backend/app/core/readiness.py`
  - 增加 `check_broker_ready()`。
  - 将 Redis ready 语义改名为 cache ready。
- Modify: `backend/app/main.py`
  - `/api/geo-monitoring/ready` 使用 broker/cache/platform_runtime 三段诊断。
- Modify: `backend/app/api/router.py`
  - 全局 `/ready` 响应同步使用新 readiness payload。
- Modify: `backend/scripts/smoke_preflight.py`
  - 生产 preflight 阻断 `DRAMATIQ_BROKER!=rabbitmq`。
- Modify: `backend/scripts/release_observability.py`
  - 新增 RabbitMQ queue inspect。
  - Redis queue inspect 仅用于 `DRAMATIQ_BROKER=redis` 兼容路径。
- Modify: `backend/tests/test_readiness.py`
  - 覆盖 broker/cache ready。
- Modify: `backend/tests/scripts/test_release_observability.py`
  - 覆盖 RabbitMQ queue inspect、stub skip 和 Redis fallback。

### 凭证运行态

- Create: `backend/app/geo_monitoring/adapters/credential_state_store.py`
  - 定义 `CredentialStateStore` 协议。
  - 实现 `InMemoryCredentialStateStore` 供测试和降级使用。
  - 实现 `PostgresCredentialStateStore` 供生产使用。
- Modify: `backend/app/geo_monitoring/adapters/key_pool.py`
  - 将 Redis client 依赖替换为 `CredentialStateStore`。
  - 对外方法保持 `acquire()`、`report_failure()`、`report_success()`、`get_credential_state()` 不变。
- Modify: `backend/app/geo_monitoring/models.py`
  - 新增 `CredentialRuntimeState` ORM 模型。
- Create: `backend/alembic/versions/<revision>_add_credential_runtime_state.py`
  - 新增凭证运行态表、唯一约束与索引。
- Modify: `backend/app/geo_monitoring/services/collection.py`
  - `build_credential_key_pool()` 改为创建 `PostgresCredentialStateStore`。
  - 测试或 stub broker 下可注入 `InMemoryCredentialStateStore`。
- Modify: `backend/tests/geo_monitoring/adapters/test_key_pool.py`
  - 从 FakeRedis 测试改为 state store 测试。
- Modify: `backend/tests/geo_monitoring/services/test_collection_key_pool.py`
  - 覆盖生产使用 PostgreSQL store、测试可注入 in-memory store。

### Redis 缓存边界

- Create: `backend/app/core/cache.py`
  - 提供 `CacheClient` 协议、`RedisCacheClient`、`NullCacheClient` 和 `get_cache_client()`。
  - 支持 JSON `get_json()`、`set_json()`、`delete()`，默认 key prefix 为 `geo:cache`。
- Modify: `backend/app/geo_monitoring/services/metadata.py`
  - 将模力指数 regions 进程内缓存迁到 `CacheClient`。
  - 保留 `clear_molizhishu_regions_cache()`，实现为删除 Redis cache key 并清空进程内 fallback。
- Modify: `backend/tests/geo_monitoring/test_metadata_api.py`
  - 覆盖 Redis cache hit、cache miss、TTL 为 0 时跳过缓存、Redis 不可用时回退进程内缓存。

### 部署与文档

- Modify: `.env.example`
  - 增加 `RABBITMQ_URL`。
  - 标明 `REDIS_URL` 是缓存连接。
  - 只写占位符，不写测试服务器真实连接串。
  - 将生产 `DRAMATIQ_BROKER` 示例改为 `rabbitmq`。
- Modify: `docker-compose.yml`
  - 后端服务增加 `RABBITMQ_URL` 环境透传。
  - 如项目仍保持外部中间件策略，不默认启动 RabbitMQ；文档写清外部依赖。
- Modify: `README.md`
  - 更新基础设施表、启动命令、ready/preflight、发布验收和回滚说明。
- Modify: `docs/采集任务生命周期说明.md`
  - 更新 broker、队列观测、commit 后入队原则和 key-pool 状态说明。
- Create: `docs/change-notes/rabbitmq-broker-redis-cache.md`
  - 记录配置、ready payload、部署和测试影响。
- Modify: `backend/tests/test_deployment_contract.py`
  - 更新 compose 和 `.env.example` 部署契约测试。

---

## 3. 数据库设计

新增表：`geo_credential_runtime_state`

```text
id                      bigint primary key
platform_code           varchar(32) not null
fingerprint             varchar(64) not null
status                  varchar(20) not null default 'healthy'
cooldown_until          datetime null
cursor_value            bigint not null default 0
created_at              datetime not null
updated_at              datetime not null
tenant_id               bigint null
created_by              bigint null
updated_by              bigint null
deleted_at              datetime null
is_deleted              boolean not null default false
```

约束与索引：

```text
unique(platform_code, fingerprint, is_deleted)
check status in ('healthy', 'cooling', 'disabled')
index(platform_code, status)
index(platform_code, cooldown_until)
```

游标策略：

```text
每个平台使用一条 fingerprint='__cursor__' 的状态行保存 cursor_value。
acquire(platform_code) 在事务内递增 cursor_value，再按递增后的起点选择第一个可用凭证。
每个真实凭证使用 fingerprint=<credential fingerprint> 的状态行保存 status/cooldown_until。
```

生产一致性要求：

```text
初始化凭证时 upsert 状态行，不覆盖已有 disabled/cooling 状态。
UNAUTHORIZED 将状态置为 disabled。
RATE_LIMITED 将状态置为 cooling 并写入 cooldown_until。
report_success 将状态置为 healthy。
cooling 到期时读取侧视为 healthy，并可在下一次写入时归一化。
```

---

## 4. Task 1: 配置与依赖支持 RabbitMQ

**Files:**
- Modify: `backend/requirements.txt`
- Modify: `backend/app/core/config.py`
- Modify: `backend/tests/test_config.py`
- Modify: `.env.example`

**Interfaces:**
- Consumes: existing `Settings`, `settings.runtime_summary()`, `settings.connection_targets_summary()`
- Produces:
  - `Settings.RABBITMQ_URL: str`
  - `Settings.DRAMATIQ_BROKER: Literal-like str in {'stub', 'redis', 'rabbitmq'}`
  - `Settings.connection_targets_summary()['broker']`
  - `Settings.connection_targets_summary()['cache']`

- [ ] **Step 1: Write failing config tests**

Add tests to `backend/tests/test_config.py`:

```python
def test_prod_requires_rabbitmq_dramatiq_broker(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides["DRAMATIQ_BROKER"] = "redis"
    overrides["RABBITMQ_URL"] = "amqp://guest:guest@rabbitmq.example.test:5672/%2F"

    with pytest.raises(ValidationError, match="DRAMATIQ_BROKER must be rabbitmq"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_prod_accepts_rabbitmq_and_keeps_redis_as_cache(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides["DRAMATIQ_BROKER"] = "rabbitmq"
    overrides["RABBITMQ_URL"] = "amqp://guest:secret@rabbitmq.example.test:5672/%2F"
    overrides["REDIS_URL"] = "redis://:cache-secret@redis.example.test:6379/0"

    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)

    targets = settings.connection_targets_summary()
    assert settings.DRAMATIQ_BROKER == "rabbitmq"
    assert targets["broker"] == "amqp://rabbitmq.example.test:5672/%2F"
    assert targets["cache"] == "redis://redis.example.test:6379/0"
    assert "secret" not in repr(targets)
    assert "cache-secret" not in repr(targets)


@pytest.mark.parametrize("value", ["stub", "redis", "rabbitmq"])
def test_dramatiq_broker_accepts_supported_values(value):
    settings = make_settings(APP_ENV="test", DRAMATIQ_BROKER=value)
    assert settings.DRAMATIQ_BROKER == value
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py
```

Expected before implementation: failures mention missing `RABBITMQ_URL`, missing `broker` target, or production still accepting `redis`.

- [ ] **Step 3: Update dependencies**

Change `backend/requirements.txt`:

```text
# 异步任务 / MQ 基础设施
dramatiq[rabbitmq,redis]>=1.16,<3
```

This keeps Redis broker import available during rollback while adding RabbitMQ broker support.

- [ ] **Step 4: Update Settings fields and validators**

In `backend/app/core/config.py`, add:

```python
# Redis cache / RabbitMQ async task infrastructure
REDIS_URL: str = Field(...)
RABBITMQ_URL: str = "amqp://guest:guest@localhost:5672/%2F"
DRAMATIQ_BROKER: str = "rabbitmq"
```

Add validators:

```python
@field_validator("RABBITMQ_URL")
@classmethod
def validate_rabbitmq_url(cls, value: str) -> str:
    return _validate_url_scheme(value, "RABBITMQ_URL", ("amqp", "amqps"))

@field_validator("DRAMATIQ_BROKER")
@classmethod
def validate_dramatiq_broker(cls, value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in {"stub", "redis", "rabbitmq"}:
        raise ValueError("DRAMATIQ_BROKER must be one of: stub, redis, rabbitmq")
    return normalized
```

Update production validation:

```python
if _is_production_env(self.APP_ENV):
    if self.DRAMATIQ_BROKER != "rabbitmq":
        raise ValueError("DRAMATIQ_BROKER must be rabbitmq when APP_ENV=prod")
```

Update `connection_targets_summary()`:

```python
return {
    "database": _url_target_summary(self.DATABASE_URL),
    "broker": _url_target_summary(self.RABBITMQ_URL)
    if self.DRAMATIQ_BROKER == "rabbitmq"
    else _url_target_summary(self.REDIS_URL),
    "cache": _url_target_summary(self.REDIS_URL),
    "redis": _url_target_summary(self.REDIS_URL),
    "rabbitmq": _url_target_summary(self.RABBITMQ_URL),
    "nacos": {...},
}
```

Keep `redis` for backward-compatible diagnostics during one release, but document `cache` as the canonical name.

- [ ] **Step 5: Update `.env.example`**

Set:

```text
REDIS_URL=redis://:<password>@<redis-cache-host>:6379/0
RABBITMQ_URL=amqp://<user>:<password>@<rabbitmq-host>:5672/<vhost>
DRAMATIQ_BROKER=rabbitmq
```

Do not replace this placeholder with the test server's real `RABBITMQ_URL`.

- [ ] **Step 6: Run tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py
```

Expected: all `test_config.py` tests pass after updating old assertions from `redis` to `rabbitmq`.

---

## 5. Task 2: Broker factory 切换到 RabbitMQ

**Files:**
- Modify: `backend/app/worker/broker.py`
- Create: `backend/tests/worker/test_broker_factory.py`

**Interfaces:**
- Consumes: `settings.DRAMATIQ_BROKER`, `settings.REDIS_URL`, `settings.RABBITMQ_URL`
- Produces: `create_broker() -> dramatiq.Broker`

- [ ] **Step 1: Write failing broker factory tests**

Create `backend/tests/worker/test_broker_factory.py`:

```python
from dramatiq.brokers.rabbitmq import RabbitmqBroker
from dramatiq.brokers.redis import RedisBroker
from dramatiq.brokers.stub import StubBroker

from app.core.config import Settings
from app.worker import broker as broker_module


def _settings(dramatiq_broker: str) -> Settings:
    return Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://redis.example.test:6379/0",
        RABBITMQ_URL="amqp://guest:guest@rabbitmq.example.test:5672/%2F",
        DRAMATIQ_BROKER=dramatiq_broker,
        NACOS_ENABLED=False,
    )


def test_create_broker_returns_stub_for_tests(monkeypatch):
    monkeypatch.setattr(broker_module, "settings", _settings("stub"))

    broker = broker_module.create_broker()

    assert isinstance(broker, StubBroker)


def test_create_broker_returns_redis_for_compatibility(monkeypatch):
    monkeypatch.setattr(broker_module, "settings", _settings("redis"))

    broker = broker_module.create_broker()

    assert isinstance(broker, RedisBroker)


def test_create_broker_returns_rabbitmq_for_target_runtime(monkeypatch):
    monkeypatch.setattr(broker_module, "settings", _settings("rabbitmq"))

    broker = broker_module.create_broker()

    assert isinstance(broker, RabbitmqBroker)
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\worker\test_broker_factory.py
```

Expected before implementation: RabbitMQ test fails because `create_broker()` still returns Redis.

- [ ] **Step 3: Implement broker factory**

Update `backend/app/worker/broker.py`:

```python
from dramatiq.brokers.rabbitmq import RabbitmqBroker
from dramatiq.brokers.redis import RedisBroker
from dramatiq.brokers.stub import StubBroker


def create_broker() -> dramatiq.Broker:
    broker_name = settings.DRAMATIQ_BROKER.strip().lower()
    if broker_name == "stub":
        broker = StubBroker()
        broker.emit_after("process_boot")
        return broker
    if broker_name == "redis":
        return RedisBroker(url=settings.REDIS_URL)
    if broker_name == "rabbitmq":
        return RabbitmqBroker(url=settings.RABBITMQ_URL)
    raise RuntimeError(f"unsupported DRAMATIQ_BROKER: {settings.DRAMATIQ_BROKER}")
```

- [ ] **Step 4: Run tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\worker\test_broker_factory.py backend\tests\worker\test_collection_actor.py backend\tests\worker\test_analysis_actor.py
```

Expected: broker factory tests pass; existing actor tests continue passing with `StubBroker`.

---

## 6. Task 3: Ready、preflight 与队列观测改造

**Files:**
- Modify: `backend/app/core/readiness.py`
- Modify: `backend/app/main.py`
- Modify: `backend/app/api/router.py`
- Modify: `backend/scripts/smoke_preflight.py`
- Modify: `backend/scripts/release_observability.py`
- Modify: `backend/tests/test_readiness.py`
- Modify: `backend/tests/scripts/test_release_observability.py`

**Interfaces:**
- Consumes: `Settings.DRAMATIQ_BROKER`, `Settings.RABBITMQ_URL`, `Settings.REDIS_URL`
- Produces:
  - `check_broker_ready(...) -> dict[str, Any]`
  - `check_cache_ready(...) -> dict[str, Any]`
  - `/ready` payload keys: `database`, `broker`, `cache`, backward-compatible `redis`

- [ ] **Step 1: Write failing readiness tests**

Add to `backend/tests/test_readiness.py`:

```python
class FakeRabbitConnection:
    def __init__(self, url):
        self.url = url
        self.closed = False

    def close(self):
        self.closed = True


def test_broker_readiness_checks_rabbitmq_without_leaking_password():
    created = []

    def factory(url, **_kwargs):
        connection = FakeRabbitConnection(url)
        created.append(connection)
        return connection

    result = check_broker_ready(
        dramatiq_broker="rabbitmq",
        rabbitmq_url="amqp://guest:secret@rabbitmq.example.test:5672/%2F",
        rabbitmq_connection_factory=factory,
    )

    assert result == {
        "ok": True,
        "type": "rabbitmq",
        "target": "amqp://rabbitmq.example.test:5672/%2F",
    }
    assert created[0].closed is True
    assert "secret" not in repr(result)


def test_cache_readiness_checks_redis_without_broker_semantics():
    result = check_cache_ready(
        redis_url="redis://:secret@redis.example.test:6379/0",
        client_factory=lambda url, **_kwargs: FakeRedis(url),
    )

    assert result == {"ok": True, "type": "redis", "target": "redis://redis.example.test:6379/0"}
```

- [ ] **Step 2: Implement readiness helpers**

In `backend/app/core/readiness.py`, keep `check_redis_ready()` as compatibility wrapper and add:

```python
def check_cache_ready(
    *,
    redis_url: str | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    url = redis_url or settings.REDIS_URL
    if client_factory is None:
        from redis import Redis

        client_factory = Redis.from_url
    client = client_factory(url, socket_connect_timeout=2, socket_timeout=2)
    try:
        client.ping()
    finally:
        client.close()
    return {"ok": True, "type": "redis", "target": _url_target_summary(url)}


def check_broker_ready(
    *,
    dramatiq_broker: str | None = None,
    rabbitmq_url: str | None = None,
    redis_url: str | None = None,
    rabbitmq_connection_factory: Callable[..., Any] | None = None,
    redis_client_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    broker_name = (dramatiq_broker or settings.DRAMATIQ_BROKER).strip().lower()
    if broker_name == "stub":
        return {"ok": True, "type": "stub", "target": None}
    if broker_name == "redis":
        redis = check_cache_ready(redis_url=redis_url, client_factory=redis_client_factory)
        return {"ok": redis["ok"], "type": "redis", "target": redis["target"]}
    if broker_name == "rabbitmq":
        url = rabbitmq_url or settings.RABBITMQ_URL
        if rabbitmq_connection_factory is None:
            import pika

            def rabbitmq_connection_factory(url: str, **_kwargs: Any) -> Any:
                return pika.BlockingConnection(pika.URLParameters(url))

        connection = rabbitmq_connection_factory(url, socket_connect_timeout=2)
        try:
            return {"ok": True, "type": "rabbitmq", "target": _url_target_summary(url)}
        finally:
            connection.close()
    raise RuntimeError(f"unsupported DRAMATIQ_BROKER: {broker_name}")
```

Update `check_readiness()`:

```python
database = check_database_ready(engine=engine)
broker = check_broker_ready()
cache = check_cache_ready()
return {
    "status": "ready" if database["ok"] and broker["ok"] and cache["ok"] else "not_ready",
    "database": database,
    "broker": broker,
    "cache": cache,
    "redis": cache,
}
```

- [ ] **Step 3: Update platform runtime diagnostics**

In `backend/app/geo_monitoring/services/collection.py`, rename key-pool Redis wording after Task 4. For this task, make `/ready` check production broker availability:

```python
if settings.APP_ENV == "prod":
    if payload.get("broker", {}).get("type") != "rabbitmq":
        payload["status"] = "not_ready"
```

- [ ] **Step 4: Update release observability**

In `backend/scripts/release_observability.py`, add RabbitMQ inspect:

```python
def inspect_worker_queues(
    *,
    dramatiq_broker: str,
    redis_url: str | None = None,
    rabbitmq_url: str | None = None,
    rabbitmq_http_api_url: str | None = None,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    broker_name = dramatiq_broker.strip().lower()
    if broker_name == "stub":
        return {"skipped": True, "reason": "DRAMATIQ_BROKER=stub", "queues": {name: None for name in DRAMATIQ_QUEUE_NAMES}}
    if broker_name == "redis":
        return inspect_redis_worker_queues(redis_url or "", dramatiq_broker=broker_name)
    if broker_name == "rabbitmq":
        return inspect_rabbitmq_worker_queues(
            rabbitmq_url=rabbitmq_url or "",
            rabbitmq_http_api_url=rabbitmq_http_api_url,
            http_get=http_get,
        )
    return {"skipped": True, "reason": f"unsupported DRAMATIQ_BROKER={dramatiq_broker}", "queues": {name: None for name in DRAMATIQ_QUEUE_NAMES}}
```

For RabbitMQ Management API, use queue names `collection`, `analysis`, `report` and return:

```python
queues[name] = {
    "pending": int(payload.get("messages_ready") or 0),
    "delayed": int(payload.get("messages_unacknowledged") or 0),
}
```

If Management API is not configured, return `skipped=True` with reason `rabbitmq management api not configured`; ready remains authoritative for broker connectivity.

- [ ] **Step 5: Run readiness and observability tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_readiness.py backend\tests\scripts\test_release_observability.py backend\tests\geo_monitoring\test_runs.py
```

Expected: tests pass and ready payload no longer treats Redis as broker when `DRAMATIQ_BROKER=rabbitmq`.

---

## 7. Task 4: 凭证运行态从 Redis 迁到 PostgreSQL

**Files:**
- Create: `backend/app/geo_monitoring/adapters/credential_state_store.py`
- Modify: `backend/app/geo_monitoring/adapters/key_pool.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Create: `backend/alembic/versions/<revision>_add_credential_runtime_state.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`
- Modify: `backend/tests/geo_monitoring/adapters/conftest.py`
- Modify: `backend/tests/geo_monitoring/adapters/test_key_pool.py`
- Modify: `backend/tests/geo_monitoring/services/test_collection_key_pool.py`

**Interfaces:**
- Produces:
  - `CredentialStateStore.next_cursor(platform_code: str) -> int`
  - `CredentialStateStore.ensure_credentials(platform_code: str, fingerprints: Sequence[str]) -> None`
  - `CredentialStateStore.get_state(platform_code: str, fingerprint: str) -> dict[str, str]`
  - `CredentialStateStore.set_state(platform_code: str, fingerprint: str, status: CredentialState, cooldown_until: str | None = None) -> None`

- [ ] **Step 1: Write failing store contract tests**

Create tests in `backend/tests/geo_monitoring/adapters/test_credential_state_store.py`:

```python
from app.geo_monitoring.adapters.credential_state_store import InMemoryCredentialStateStore
from app.geo_monitoring.adapters.key_pool import CredentialState


def test_in_memory_store_rotates_cursor_per_platform():
    store = InMemoryCredentialStateStore()

    assert store.next_cursor("doubao") == 1
    assert store.next_cursor("doubao") == 2
    assert store.next_cursor("qwen") == 1


def test_in_memory_store_does_not_overwrite_existing_state():
    store = InMemoryCredentialStateStore()
    store.ensure_credentials("doubao", ["fp1"])
    store.set_state("doubao", "fp1", CredentialState.DISABLED)

    store.ensure_credentials("doubao", ["fp1", "fp2"])

    assert store.get_state("doubao", "fp1")["status"] == "disabled"
    assert store.get_state("doubao", "fp2")["status"] == "healthy"
```

- [ ] **Step 2: Implement store protocol and in-memory store**

Create `backend/app/geo_monitoring/adapters/credential_state_store.py`:

```python
from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Protocol

from app.geo_monitoring.adapters.key_pool import CredentialState


class CredentialStateStore(Protocol):
    def next_cursor(self, platform_code: str) -> int: ...
    def ensure_credentials(self, platform_code: str, fingerprints: Sequence[str]) -> None: ...
    def get_state(self, platform_code: str, fingerprint: str) -> dict[str, str]: ...
    def set_state(
        self,
        platform_code: str,
        fingerprint: str,
        status: CredentialState,
        *,
        cooldown_until: str | None = None,
    ) -> None: ...


class InMemoryCredentialStateStore:
    def __init__(self) -> None:
        self._cursor: dict[str, int] = {}
        self._state: dict[tuple[str, str], dict[str, str]] = {}

    def next_cursor(self, platform_code: str) -> int:
        cursor = self._cursor.get(platform_code, 0) + 1
        self._cursor[platform_code] = cursor
        return cursor

    def ensure_credentials(self, platform_code: str, fingerprints: Sequence[str]) -> None:
        for fingerprint in fingerprints:
            self._state.setdefault(
                (platform_code, fingerprint),
                {"status": CredentialState.HEALTHY.value, "cooldown_until": "0"},
            )

    def get_state(self, platform_code: str, fingerprint: str) -> dict[str, str]:
        return dict(
            self._state.get(
                (platform_code, fingerprint),
                {"status": CredentialState.HEALTHY.value, "cooldown_until": "0"},
            )
        )

    def set_state(
        self,
        platform_code: str,
        fingerprint: str,
        status: CredentialState,
        *,
        cooldown_until: str | None = None,
    ) -> None:
        self._state[(platform_code, fingerprint)] = {
            "status": status.value,
            "cooldown_until": cooldown_until or "0",
        }
```

If the import from `key_pool` creates a cycle, move `CredentialState` into `credential_state_store.py` and update imports.

- [ ] **Step 3: Update key pool to consume store**

Change `CredentialKeyPool.__init__` signature:

```python
def __init__(
    self,
    state_store: CredentialStateStore | None,
    *,
    key_prefix: str = "geo:cred",
    retry_base_seconds: int = 2,
) -> None:
    self._state_store = state_store or InMemoryCredentialStateStore()
    self._retry_base_seconds = retry_base_seconds
    self._credentials: dict[str, tuple[PlatformCredential, ...]] = {}
    self._degraded_logged = False
```

Update registration:

```python
self._credentials[platform_code] = tuple(normalized)
self._state_store.ensure_credentials(
    platform_code,
    [credential.fingerprint for credential in normalized],
)
```

Update acquire:

```python
cursor = self._state_store.next_cursor(platform_code)
return self._select_from_cursor(
    platform_code,
    credentials,
    start_index=(cursor - 1) % len(credentials),
    request_id=request_id,
)
```

Update `_read_state()` and `_set_state()` to call store directly. Keep existing behavior that store failures degrade to in-memory only if `PostgresCredentialStateStore` raises; emit warning once.

- [ ] **Step 4: Add ORM model and migration**

Add model to `backend/app/geo_monitoring/models.py`:

```python
class CredentialRuntimeState(BaseModel):
    __tablename__ = "geo_credential_runtime_state"
    __table_args__ = (
        CheckConstraint(
            "status IN ('healthy', 'cooling', 'disabled')",
            name="ck_geo_credential_runtime_state_status",
        ),
        UniqueConstraint(
            "platform_code",
            "fingerprint",
            "is_deleted",
            name="uq_geo_credential_runtime_state_identity",
        ),
        Index("ix_geo_credential_runtime_state_platform_status", "platform_code", "status"),
        Index("ix_geo_credential_runtime_state_cooldown", "platform_code", "cooldown_until"),
    )

    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="healthy", server_default="healthy", nullable=False)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cursor_value: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
```

Create Alembic migration with matching table and indexes.

- [ ] **Step 5: Implement PostgreSQL store**

In `credential_state_store.py`, add:

```python
class PostgresCredentialStateStore:
    CURSOR_FINGERPRINT = "__cursor__"

    def __init__(self, session_factory):
        self._session_factory = session_factory

    def next_cursor(self, platform_code: str) -> int:
        with self._session_factory() as db:
            row = self._get_or_create(db, platform_code, self.CURSOR_FINGERPRINT)
            row.cursor_value = int(row.cursor_value or 0) + 1
            value = row.cursor_value
            db.commit()
            return value

    def ensure_credentials(self, platform_code: str, fingerprints: Sequence[str]) -> None:
        with self._session_factory() as db:
            for fingerprint in fingerprints:
                self._get_or_create(db, platform_code, fingerprint)
            db.commit()

    def get_state(self, platform_code: str, fingerprint: str) -> dict[str, str]:
        with self._session_factory() as db:
            row = self._get_or_create(db, platform_code, fingerprint)
            db.commit()
            cooldown_until = row.cooldown_until.timestamp() if row.cooldown_until else 0
            return {"status": row.status, "cooldown_until": str(cooldown_until)}

    def set_state(
        self,
        platform_code: str,
        fingerprint: str,
        status: CredentialState,
        *,
        cooldown_until: str | None = None,
    ) -> None:
        with self._session_factory() as db:
            row = self._get_or_create(db, platform_code, fingerprint)
            row.status = status.value
            row.cooldown_until = (
                datetime.fromtimestamp(float(cooldown_until))
                if cooldown_until
                else None
            )
            db.commit()
```

For PostgreSQL production concurrency, implement `next_cursor()` with row lock:

```python
select(CredentialRuntimeState)
.where(...)
.with_for_update()
```

SQLite tests can exercise behavior without asserting lock SQL.

- [ ] **Step 6: Wire collection runtime**

In `backend/app/geo_monitoring/services/collection.py`, replace `_create_key_pool_redis_client()` with `_create_credential_state_store()`:

```python
def _create_credential_state_store(runtime_settings: Settings) -> CredentialStateStore:
    if runtime_settings.DRAMATIQ_BROKER == "stub":
        return InMemoryCredentialStateStore()
    return PostgresCredentialStateStore(SessionLocal)
```

Update `build_credential_key_pool()` parameter:

```python
state_store: CredentialStateStore | None = None
```

Construct:

```python
pool = CredentialKeyPool(
    state_store or _create_credential_state_store(runtime_settings),
    retry_base_seconds=runtime_settings.COLLECTION_RETRY_BASE_SECONDS,
)
```

- [ ] **Step 7: Run key-pool and migration tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\adapters\test_credential_state_store.py backend\tests\geo_monitoring\adapters\test_key_pool.py backend\tests\geo_monitoring\services\test_collection_key_pool.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: tests pass; Alembic reports one head and SQL contains `geo_credential_runtime_state`.

---

## 8. Task 5: Redis 专职缓存客户端与首个业务缓存迁移

**Files:**
- Create: `backend/app/core/cache.py`
- Modify: `backend/app/geo_monitoring/services/metadata.py`
- Modify: `backend/tests/geo_monitoring/test_metadata_api.py`
- Create: `backend/tests/test_cache.py`

**Interfaces:**
- Produces:
  - `CacheClient.get_json(key: str) -> Any | None`
  - `CacheClient.set_json(key: str, value: Any, ttl_seconds: int) -> None`
  - `CacheClient.delete(key: str) -> None`
  - `get_cache_client() -> CacheClient`

- [ ] **Step 1: Write cache client tests**

Create `backend/tests/test_cache.py`:

```python
from app.core.cache import NullCacheClient


def test_null_cache_client_is_safe_noop():
    cache = NullCacheClient()

    assert cache.get_json("missing") is None
    cache.set_json("key", {"value": 1}, ttl_seconds=60)
    assert cache.get_json("key") is None
    cache.delete("key")
```

- [ ] **Step 2: Implement cache module**

Create `backend/app/core/cache.py`:

```python
from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from app.core.config import settings

logger = logging.getLogger(__name__)


class CacheClient(Protocol):
    def get_json(self, key: str) -> Any | None: ...
    def set_json(self, key: str, value: Any, *, ttl_seconds: int) -> None: ...
    def delete(self, key: str) -> None: ...


class NullCacheClient:
    def get_json(self, key: str) -> Any | None:
        return None

    def set_json(self, key: str, value: Any, *, ttl_seconds: int) -> None:
        return None

    def delete(self, key: str) -> None:
        return None


class RedisCacheClient:
    def __init__(self, redis_client: Any, *, key_prefix: str = "geo:cache") -> None:
        self._redis = redis_client
        self._key_prefix = key_prefix.rstrip(":")

    def _key(self, key: str) -> str:
        return f"{self._key_prefix}:{key}"

    def get_json(self, key: str) -> Any | None:
        raw = self._redis.get(self._key(key))
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw)

    def set_json(self, key: str, value: Any, *, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        self._redis.setex(
            self._key(key),
            ttl_seconds,
            json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        )

    def delete(self, key: str) -> None:
        self._redis.delete(self._key(key))


def get_cache_client() -> CacheClient:
    try:
        from redis import Redis

        redis_client = Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        return RedisCacheClient(redis_client)
    except Exception as exc:
        logger.warning("redis cache unavailable, using null cache: %s", exc)
        return NullCacheClient()
```

- [ ] **Step 3: Migrate molizhishu regions cache**

In `backend/app/geo_monitoring/services/metadata.py`, add cache key:

```python
_MOLIZHISHU_REGIONS_CACHE_KEY = "molizhishu:regions"
```

Update `list_molizhishu_regions()`:

```python
cached = _get_cached_molizhishu_regions()
if cached is not None:
    return cached
upstream = _fetch_molizhishu_regions_upstream()
items = _normalize_molizhishu_regions(upstream)
payload = {"items": items}
_store_molizhishu_regions_cache(payload)
return payload
```

Update `_get_cached_molizhishu_regions()`:

```python
ttl = max(int(settings.MOLIZHISHU_REGIONS_CACHE_SECONDS), 0)
if ttl <= 0:
    return None
try:
    cached = get_cache_client().get_json(_MOLIZHISHU_REGIONS_CACHE_KEY)
    if isinstance(cached, dict):
        return cached
except Exception as exc:
    logger.warning("molizhishu regions redis cache read failed: %s", exc)
```

Keep the existing `_regions_cache` fallback after Redis failure so tests and degraded local runs remain stable.

Update `_store_molizhishu_regions_cache()`:

```python
ttl = max(int(settings.MOLIZHISHU_REGIONS_CACHE_SECONDS), 0)
if ttl <= 0:
    return
try:
    get_cache_client().set_json(_MOLIZHISHU_REGIONS_CACHE_KEY, payload, ttl_seconds=ttl)
except Exception as exc:
    logger.warning("molizhishu regions redis cache write failed: %s", exc)
_regions_cache["payload"] = payload
_regions_cache["expires_at"] = time.monotonic() + ttl
```

Update `clear_molizhishu_regions_cache()`:

```python
try:
    get_cache_client().delete(_MOLIZHISHU_REGIONS_CACHE_KEY)
except Exception as exc:
    logger.warning("molizhishu regions redis cache delete failed: %s", exc)
_regions_cache["expires_at"] = 0.0
_regions_cache["payload"] = None
```

- [ ] **Step 4: Run metadata/cache tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_cache.py backend\tests\geo_monitoring\test_metadata_api.py
```

Expected: cache tests pass; metadata API still returns normalized regions and honors TTL.

---

## 9. Task 6: 部署、文档与 change-note

**Files:**
- Modify: `docker-compose.yml`
- Modify: `README.md`
- Modify: `docs/采集任务生命周期说明.md`
- Create: `docs/change-notes/rabbitmq-broker-redis-cache.md`
- Modify: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Produces documented deployment contract:
  - `RABBITMQ_URL` required for production async broker.
  - `REDIS_URL` required for cache.
  - `DRAMATIQ_BROKER=rabbitmq` required in production.
  - Test server connection details are referenced as external secrets, not committed text.

- [ ] **Step 1: Write failing deployment contract tests**

Update `backend/tests/test_deployment_contract.py`:

```python
def test_env_example_documents_rabbitmq_broker_and_redis_cache():
    text = Path(".env.example").read_text(encoding="utf-8")

    assert "RABBITMQ_URL=amqp://" in text
    assert "<rabbitmq-host>" in text
    assert "REDIS_URL=redis://" in text
    assert "DRAMATIQ_BROKER=rabbitmq" in text
    assert "Redis" in text and "缓存" in text
    assert "RABBITMQ_URL=amqp://<user>:<password>@<rabbitmq-host>:5672/<vhost>" in text


def test_compose_passes_rabbitmq_url_to_backend_services():
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")

    assert "RABBITMQ_URL" in compose
    assert "DRAMATIQ_BROKER=${DRAMATIQ_BROKER:-rabbitmq}" in compose
```

- [ ] **Step 2: Update docker compose**

In `x-backend-common.environment`, set:

```yaml
- DRAMATIQ_BROKER=${DRAMATIQ_BROKER:-rabbitmq}
- RABBITMQ_URL=${RABBITMQ_URL}
```

If the project continues to use external infrastructure, do not add a `rabbitmq:` service by default. Add a comment:

```yaml
# PostgreSQL、RabbitMQ、Redis、Nacos 均使用根目录 .env 指向的服务器服务，不在本地 compose 中默认启动。
```

- [ ] **Step 3: Update README and lifecycle doc**

Update infrastructure table:

```text
异步任务：RabbitMQ + Dramatiq；测试中使用 Stub broker
缓存：Redis；用于可丢弃业务缓存，不保存任务队列或凭证运行态
凭证运行态：PostgreSQL
```

Update startup/preflight:

```powershell
$env:DRAMATIQ_BROKER = "rabbitmq"
$env:RABBITMQ_URL = "amqp://<user>:<password>@<rabbitmq-host>:5672/<vhost>"
$env:REDIS_URL = "redis://:<password>@<redis-cache-host>:6379/0"
```

Add a note that the test server already has a real `RABBITMQ_URL`; engineers must copy it from the server secret source, not from this repository.

Update queue observability:

```text
RabbitMQ 队列：collection、analysis、report
如启用 RabbitMQ Management API，发布脚本读取 messages_ready / messages_unacknowledged。
未启用 Management API 时，以 /ready broker.ok 和 worker 日志作为队列连通性验收。
```

- [ ] **Step 4: Add change-note**

Create `docs/change-notes/rabbitmq-broker-redis-cache.md`:

```markdown
# RabbitMQ Broker 与 Redis 缓存职责拆分

## 契约变化

- `DRAMATIQ_BROKER` 生产值从 `redis` 调整为 `rabbitmq`。
- 新增 `RABBITMQ_URL`，用于 Dramatiq RabbitMQ broker。
- `REDIS_URL` 继续必填，但语义调整为缓存连接。
- `/ready` 返回 `broker` 与 `cache` 诊断；`redis` 字段暂保留为 `cache` 的兼容别名。

## 运行时变化

- 采集、分析、报告队列由 RabbitMQ 承载。
- 凭证轮换运行态由 PostgreSQL `geo_credential_runtime_state` 承载。
- Redis 只用于可丢弃缓存，首个迁移缓存为模力指数地区列表。

## 测试

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\test_readiness.py backend\tests\worker backend\tests\geo_monitoring\adapters backend\tests\geo_monitoring\services\test_collection_key_pool.py backend\tests\geo_monitoring\test_metadata_api.py backend\tests\scripts\test_release_observability.py backend\tests\test_deployment_contract.py`
- `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`
- `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`

## 部署影响

- 部署环境必须提供 RabbitMQ 服务和 `RABBITMQ_URL`。
- Redis 可采用缓存淘汰策略；不得与任务队列混用。
- 上线前执行 `/api/geo-monitoring/ready`，确认 `database.ok=true`、`broker.ok=true`、`cache.ok=true`。
```

- [ ] **Step 5: Run docs/deployment checks**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py
git diff --check
```

Expected: deployment contract tests pass and diff has no whitespace errors.

---

## 10. Task 7: 全量回归与上线验收

**Files:**
- Verify all files changed by Tasks 1-6

**Interfaces:**
- Produces final verified branch state ready for user review

- [ ] **Step 1: Run focused backend tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\test_readiness.py backend\tests\worker backend\tests\geo_monitoring\adapters backend\tests\geo_monitoring\services\test_collection_key_pool.py backend\tests\geo_monitoring\test_metadata_api.py backend\tests\scripts\test_release_observability.py backend\tests\test_deployment_contract.py
```

Expected: all focused tests pass.

- [ ] **Step 2: Run migration validation**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: one Alembic head; SQL includes credential runtime state migration.

- [ ] **Step 3: Run GEO monitoring regression**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
```

Expected: all GEO monitoring tests pass with Stub broker and no real RabbitMQ/Redis/provider calls.

- [ ] **Step 4: Run final backend regression if time permits**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
```

Expected: all backend tests pass.

- [ ] **Step 5: Sync CodeGraph after source changes**

Run:

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: index is clean after sync. If sync fails while tests pass, report CodeGraph failure separately.

- [ ] **Step 6: Review final diff**

Run:

```powershell
git status --short
git diff --check
git diff --stat
```

Expected:

```text
No whitespace errors.
Only planned files changed.
No credentials, tokens, passwords, provider secrets, or real hostnames committed.
```

---

## 11. Rollout Plan

1. 确认测试服务器 RabbitMQ 已部署，且 `RABBITMQ_URL` 已通过 `.env`、Nacos 或密钥系统注入；不要把真实连接串写入仓库。
2. 在测试服务器上确认连接变量存在：

```powershell
if (-not $env:RABBITMQ_URL) { throw "RABBITMQ_URL is not configured" }
```

3. 设置或确认环境变量：

```text
APP_ENV=prod
DRAMATIQ_BROKER=rabbitmq
RABBITMQ_URL=amqp://<user>:<password>@<rabbitmq-host>:5672/<vhost>
REDIS_URL=redis://:<password>@<redis-cache-host>:6379/0
```

4. 执行数据库备份。
5. 执行 Alembic upgrade。
6. 启动 API，调用 `/api/geo-monitoring/ready`。
7. 启动 `worker-collection`、`worker-analysis`、`worker-report`。
8. 创建一条低成本测试 Run，确认 collection queue 被消费，run 状态进入终态。
9. 触发分析，确认 analysis queue 被消费。
10. 调用 metadata regions 接口两次，确认第二次命中 Redis cache 或在 Redis 不可用时降级。
11. 检查 worker 日志无 Redis broker 连接尝试。

## 12. Rollback Plan

RabbitMQ broker 迁移保留 `DRAMATIQ_BROKER=redis` 兼容路径一个发布周期。若 RabbitMQ 生产异常：

1. 停止 API 和 worker，避免双 broker 消费。
2. 设置：

```text
DRAMATIQ_BROKER=redis
```

3. 确认 `REDIS_URL` 指向可作为 broker 的 Redis 实例。
4. 重启 API 和 worker。
5. 调用 `/api/geo-monitoring/ready`，确认 `broker.type=redis`、`broker.ok=true`。
6. 观察 `collection`、`analysis`、`report` 队列消费。

凭证运行态迁 PostgreSQL 后不需要回滚到 Redis；即使 broker 回滚到 Redis，key-pool 仍使用 PostgreSQL 状态表。

## 13. Acceptance Criteria

- `APP_ENV=prod` 且 `DRAMATIQ_BROKER!=rabbitmq` 时应用 fail-fast。
- `DRAMATIQ_BROKER=rabbitmq` 时 `create_broker()` 返回 `RabbitmqBroker`。
- Redis 不再用于 Dramatiq broker 的生产路径。
- Redis 不再保存 `geo:cred:*` 凭证轮换状态。
- `CredentialKeyPool` 在多 worker 下通过 PostgreSQL 状态协调游标和 credential 状态。
- `/api/geo-monitoring/ready` 返回 database、broker、cache、platform_runtime 诊断。
- Redis cache 不可用不会破坏采集主链路，但 `/ready cache.ok=false` 会反映缓存不可用。
- 发布观测支持 RabbitMQ 队列，未配置 Management API 时返回可解释的 skip reason。
- `.env.example`、README、生命周期文档和 change-note 均说明 RabbitMQ/Redis/PostgreSQL 新职责。
- 文档、测试和示例中不包含测试服务器真实 RabbitMQ 用户名、密码、主机或完整连接串。
- 自动化测试不连接真实 RabbitMQ、Redis、Provider 或付费 LLM。

## 14. Self-Review Notes

- Spec coverage: broker replacement, Redis cache-only boundary, PostgreSQL credential state, readiness, observability, deployment, rollback, and tests are each mapped to tasks.
- Placeholder scan: no unfinished requirement is left for implementers; revision file name is intentionally described as generated Alembic revision because the exact revision id is produced by Alembic at implementation time.
- Type consistency: `CredentialStateStore` method names are used consistently by key-pool and service wiring tasks.
- Scope check: this is one coherent infrastructure migration. It should be implemented task-by-task, not as one large commit.

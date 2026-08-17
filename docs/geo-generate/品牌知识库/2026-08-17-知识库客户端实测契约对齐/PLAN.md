# 知识库客户端实测契约对齐 · 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 使 GEO 知识库客户端与实测契约一致：完整移除外部 `tenant_id` 配置与传输，修复裸 JSON health 解析，移除 slice/delete 多余参数，并关闭请求级 HTTP 客户端。

**Architecture:** 保持 `KnowledgeBaseClient` Protocol 和业务编排边界不变，仅收敛 `HttpKnowledgeBaseClient` 的网络契约。业务接口继续严格解析 `{code,msg,data}`，health 通过显式模式返回裸 JSON object；FastAPI 依赖使用 `yield/finally` 管理自建 `httpx.Client`。

**Tech Stack:** Python 3.14、FastAPI、httpx、Pydantic Settings、pytest、pytest-timeout、CodeGraph。

## Global Constraints

- 契约真源是用户提供的实测结果与已批准的 [`SPEC.md`](./SPEC.md)，不使用旧外部 API 文档覆盖实测事实。
- 任何外部知识库请求都不得传顶层 `tenant_id`；服务端默认租户 `1` 是唯一行为。
- 保留 `KbDocument.tags` 中的业务 `tenant_id` 元数据，不把它解释为外部租户参数。
- 继续假定当前 `DELETE /raw-data/{id}` 已实现平台需要的向量清理语义，不增加清理轮询或补偿。
- 不改 `KnowledgeBaseClient` Protocol 方法签名，不改素材/竞品向量化编排顺序，不改数据库结构。
- 业务行为变更采用 Red-Green TDD；所有 pytest 使用 `backend/.venv/bin/python` 并设置 `--timeout=60`。
- 自动测试使用 MockTransport / Fake，不请求真实知识库服务。
- 不创建、切换、合并分支，不提交、推送或创建 PR，除非用户另行明确要求。
- 保护当前工作树中的用户改动；只修改本计划列出的文件。

---

## File Structure

| 路径 | 职责 | 动作 |
| --- | --- | --- |
| `backend/app/geo_generate/services/knowledge_base.py` | HTTP 客户端、DTO、Protocol 与 Fake | 修改 HTTP 实现，保持 Protocol/Fake 边界 |
| `backend/tests/geo_generate/test_knowledge_base_client.py` | KnowledgeBaseClient 契约单测 | 重写旧 tenant/resource_type/health 断言，增加边界测试 |
| `backend/app/core/config.py` | 运行配置与生产 fail-fast | 删除 KB tenant Settings 字段与校验 |
| `backend/tests/test_config.py` | Settings 默认、白名单和 prod 校验 | 删除 KB tenant 用例，保留 base URL 校验 |
| `backend/app/geo_generate/api/deps.py` | KB 客户端 FastAPI 依赖 | 改为 `yield/finally` 释放资源 |
| `backend/tests/geo_generate/test_knowledge_ops_logging.py` | KB 与向量化日志回归 | 移除构造客户端时的 tenant 参数 |
| `.env.example` | 部署环境变量示例 | 删除 `GEO_GENERATE_KB_TENANT_ID` |
| `README.md` | 生产配置和 fail-fast 说明 | 改为 KB base URL 单项必填 |
| `docs/geo-generate/API接口文档.md` | 生成域当前契约 | 替换旧 tenant UUID 描述，记录默认租户语义 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 生成域唯一面向用户变更记录 | 新增实测契约对齐条目 |

---

### Task 1: 以实测契约重写 HTTP 客户端测试

**Files:**
- Modify: `backend/tests/geo_generate/test_knowledge_base_client.py`

**Interfaces:**
- Consumes: 现有 `HttpKnowledgeBaseClient`、`DocumentRef`、`KnowledgeBaseError`、`make_settings`。
- Produces: 客户端实测契约的失败测试，供 Task 2 实现通过。

- [ ] **Step 1: 移除测试中的外部 tenant 构造参数**

删除 `TENANT_ID` 常量，将 `_http_client` 改为：

```python
def _http_client(
    transport: httpx.MockTransport,
    *,
    base_url: str = BASE_URL,
    api_key: str = "",
) -> HttpKnowledgeBaseClient:
    return HttpKnowledgeBaseClient(
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=5.0,
        http_client=httpx.Client(transport=transport),
    )
```

- [ ] **Step 2: 将 ingest 测试改为断言不传顶层 tenant，slice 无 query**

在 upload handler 中使用 multipart field name 断言，不用普通字节包含断言区分 tags 内的 tenant：

```python
body = request.content
assert b'name="tenant_id"' not in body
assert b'name="brand_id"' in body
assert b'name="resource_type"' in body
assert b'name="tags"' in body
assert b'"tenant_id":"biz-tenant"' in body
```

在 slice handler 中断言：

```python
assert request.url.params == {}
```

保留 `DocumentRef(raw_id="uuid-upload-1", resource_type="brand")` 断言，证明 DTO 边界不变。

- [ ] **Step 3: 将 delete 测试改为无 query**

将用例命名改为 `test_http_delete_sends_no_query_params`，handler 中断言：

```python
assert request.method == "DELETE"
assert request.url.path == "/api/v1/raw-data/rid-9"
assert request.url.params == {}
```

- [ ] **Step 4: 加强 search 实测契约断言**

在现有 `test_http_search_parses_data_results` handler 中增加：

```python
assert request.url.params.get("tenant_id") is None
assert request.url.params.get("q") == "查询词"
```

保留现有搜索响应映射断言；本主题没有新的实测 `data.results` 样本，不推测修改 DTO 映射。

- [ ] **Step 5: 将 health 测试改为裸 JSON**

把 API Key 与 service-root 两个 health handler 都改为返回：

```python
return httpx.Response(
    200,
    json={
        "status": "healthy",
        "app": "GEO Knowledge Base",
        "environment": "development",
    },
)
```

断言 `health()` 原样返回字典，并保留 Authorization Header 断言。

- [ ] **Step 6: 增加 health 边界测试**

在文件头增加 `from unittest.mock import Mock`，并增加三个用例：

```python
def test_http_health_rejects_non_object_json() -> None:
    client = _http_client(
        httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{"status": "healthy"}])
        )
    )
    with pytest.raises(KnowledgeBaseError, match="response is not an object"):
        client.health()


def test_http_business_response_still_requires_zero_code() -> None:
    client = _http_client(
        httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": {"results": []}})
        )
    )
    with pytest.raises(KnowledgeBaseError, match="code=None"):
        client.search(query="q")


def test_close_does_not_close_injected_http_client() -> None:
    injected = Mock(spec=httpx.Client)
    client = HttpKnowledgeBaseClient(
        base_url=BASE_URL,
        http_client=injected,
    )

    client.close()

    injected.close.assert_not_called()
```

- [ ] **Step 7: 更新 from_settings 测试预期**

将缺配置用例收敛为仅 base URL：

```python
def test_from_settings_raises_when_base_url_missing() -> None:
    with pytest.raises(KnowledgeBaseNotConfiguredError):
        HttpKnowledgeBaseClient.from_settings(
            make_settings(GEO_GENERATE_KB_BASE_URL="")
        )
```

构造成功用例不传 `GEO_GENERATE_KB_TENANT_ID`，删除 `_tenant_id` 断言，保留 API Key 和 timeout 断言。

- [ ] **Step 8: 运行单测确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  --timeout=60
```

Expected: FAIL；失败原因至少包含旧构造器要求 `tenant_id`、health 将裸 JSON 的 `code=None` 判为失败、slice/delete 仍携带 `resource_type`。

---

### Task 2: 最小实现 HTTP 契约对齐

**Files:**
- Modify: `backend/app/geo_generate/services/knowledge_base.py`
- Test: `backend/tests/geo_generate/test_knowledge_base_client.py`

**Interfaces:**
- Consumes: Task 1 产出的失败契约测试。
- Produces: `HttpKnowledgeBaseClient(*, base_url, api_key="", timeout_seconds=60.0, http_client=None)`；`_request_json(..., wrapped: bool = True)`；实测契约下的 `ingest/delete/search/health`。

- [ ] **Step 1: 删除构造器与 from_settings 的 tenant 逻辑**

构造器形态改为：

```python
def __init__(
    self,
    *,
    base_url: str,
    api_key: str = "",
    timeout_seconds: float = 60.0,
    http_client: httpx.Client | None = None,
) -> None:
    self._service_root, self._api_base = _normalize_kb_urls(base_url)
    self._api_key = (api_key or "").strip()
    self._timeout_seconds = float(timeout_seconds)
    self._owns_http = http_client is None
    self._http = http_client or httpx.Client(timeout=self._timeout_seconds)
```

`from_settings()` 仅当 base URL 为空时抛 `KnowledgeBaseNotConfiguredError`，构造时只映射 base URL、API Key 和 timeout。

- [ ] **Step 2: 为 `_request_json` 增加显式响应模式**

在关键字参数中增加：

```python
wrapped: bool = True,
```

解析顺序保持明确：

```python
if not isinstance(body, dict):
    raise KnowledgeBaseError(f"kb {step} response is not an object")

if response.status_code >= 400:
    message = body.get("message") or body.get("msg") or ""
    raise KnowledgeBaseError(
        f"kb {step} failed status={response.status_code} "
        f"code={body.get('code')} message={message}"
    )

if not wrapped:
    return body

code = body.get("code")
if code != 0:
    message = body.get("message") or body.get("msg") or ""
    raise KnowledgeBaseError(
        f"kb {step} failed status={response.status_code} "
        f"code={code} message={message}"
    )
return body.get("data")
```

保留现有受控 warning 日志；不把完整 response body 写入日志或异常。

- [ ] **Step 3: 移除外部 tenant 与多余 resource_type 参数**

upload form 中删除：

```python
"tenant_id": self._tenant_id,
```

slice 和 delete 调用中删除：

```python
params={"resource_type": ...},
```

`KbDocument.tags` 序列化原样保留。`DocumentRef.resource_type` 和成功日志原样保留。

- [ ] **Step 4: 仅让 health 使用裸 JSON 模式**

```python
def health(self) -> dict[str, Any]:
    data = self._request_json(
        "GET",
        f"{self._service_root}/health",
        step="health",
        wrapped=False,
    )
    assert isinstance(data, dict)
    return data
```

`ingest` / `delete` / `search` 不传 `wrapped`，继续使用默认业务包装模式。

- [ ] **Step 5: 运行客户端单测确认 GREEN**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  --timeout=60
```

Expected: PASS，且没有真实网络请求。

---

### Task 3: 移除 Settings 配置并收口依赖生命周期

**Files:**
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/geo_generate/test_knowledge_base_client.py`
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/geo_generate/api/deps.py`

**Interfaces:**
- Consumes: Task 2 产出的无 tenant `HttpKnowledgeBaseClient.from_settings()` 和 `close()`。
- Produces: 不声明 `GEO_GENERATE_KB_TENANT_ID` 的 Settings；`get_knowledge_base_client() -> Generator[HttpKnowledgeBaseClient, None, None]`。

- [ ] **Step 1: 先更新 Settings 测试为新契约**

在 `backend/tests/test_config.py` 执行以下精确调整：

1. 从可配置字段集合中删除 `GEO_GENERATE_KB_TENANT_ID`。
2. 从 `_prod_required_overrides()` 和其他 prod 基线参数中删除该字段。
3. 在 `test_geo_generate_kb_settings_defaults` 中删除 tenant 默认值断言，增加：

```python
assert "GEO_GENERATE_KB_TENANT_ID" not in type(settings).model_fields
```

4. 将 prod KB 必填用例收敛为仅验证 base URL：

```python
def test_prod_requires_geo_generate_kb_base_url(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides["GEO_GENERATE_KB_BASE_URL"] = ""
    with pytest.raises(ValidationError, match="GEO_GENERATE_KB_BASE_URL"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)
```

- [ ] **Step 2: 增加 FastAPI 依赖关闭测试**

在 `test_knowledge_base_client.py` 中增加：

```python
def test_get_knowledge_base_client_closes_owned_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.geo_generate.api import deps
    from app.geo_generate.services import knowledge_base as kb_module

    client = FakeKnowledgeBaseClient()
    client.close = Mock()  # type: ignore[attr-defined]
    monkeypatch.setattr(
        kb_module.HttpKnowledgeBaseClient,
        "from_settings",
        lambda: client,
    )

    dependency = deps.get_knowledge_base_client()
    assert next(dependency) is client
    with pytest.raises(StopIteration):
        next(dependency)
    client.close.assert_called_once_with()
```

再增加一个请求未正常消耗完依赖时的收口用例：

```python
def test_get_knowledge_base_client_closes_when_dependency_is_aborted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.geo_generate.api import deps
    from app.geo_generate.services import knowledge_base as kb_module

    client = FakeKnowledgeBaseClient()
    client.close = Mock()  # type: ignore[attr-defined]
    monkeypatch.setattr(
        kb_module.HttpKnowledgeBaseClient,
        "from_settings",
        lambda: client,
    )

    dependency = deps.get_knowledge_base_client()
    assert next(dependency) is client
    dependency.close()
    client.close.assert_called_once_with()
```

`Mock` 已在 Task 1 导入，本任务不重复导入。

将现有配置错误映射测试改为驱动生成器：

```python
dependency = deps.get_knowledge_base_client()
with pytest.raises(BusinessException) as exc_info:
    next(dependency)
assert exc_info.value.code == 50340
assert exc_info.value.status_code == 503
```

- [ ] **Step 3: 运行定向测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/test_config.py \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  -k "geo_generate_kb or knowledge_base_client or from_settings" \
  --timeout=60
```

Expected: FAIL；Settings 仍声明 tenant 字段，依赖仍直接返回客户端而不是可收口的生成器。

- [ ] **Step 4: 从 Settings 与 prod validator 删除 tenant**

在 `backend/app/core/config.py` 中：

- 删除 `GEO_GENERATE_KB_TENANT_ID: str = ""`。
- 删除 `APP_ENV=prod` 中针对 `GEO_GENERATE_KB_TENANT_ID` 的非空校验与错误文本。
- 保留 `GEO_GENERATE_KB_BASE_URL` 的 prod 必填校验。
- 保留 KB timeout 正整数校验和其他生成域配置。

- [ ] **Step 5: 将 KB 依赖改为 `yield/finally`**

实现形态：

```python
def get_knowledge_base_client():
    from app.core.exceptions import BusinessException
    from app.geo_generate.services.knowledge_base import (
        HttpKnowledgeBaseClient,
        KnowledgeBaseNotConfiguredError,
    )

    try:
        client = HttpKnowledgeBaseClient.from_settings()
    except KnowledgeBaseNotConfiguredError as exc:
        raise BusinessException(
            message="知识库服务未配置", code=50340, status_code=503
        ) from exc

    try:
        yield client
    finally:
        client.close()
```

不在路由或业务服务中手动关闭，避免重复生命周期管理。

- [ ] **Step 6: 运行 Settings 与 Client 测试确认 GREEN**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/test_config.py \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  --timeout=60
```

Expected: PASS。

---

### Task 4: 更新日志回归与当前文档

**Files:**
- Modify: `backend/tests/geo_generate/test_knowledge_ops_logging.py`
- Modify: `.env.example`
- Modify: `README.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

**Interfaces:**
- Consumes: Task 2 的无 tenant 客户端构造器；Task 3 的无 tenant Settings。
- Produces: 与实现一致的日志测试、部署示例和生成域当前文档。

- [ ] **Step 1: 修正日志测试的客户端构造**

在 `test_knowledge_ops_logging.py` 中：

- 从 `test_knowledge_base_client` import 列表删除 `TENANT_ID`。
- 从 `HttpKnowledgeBaseClient(...)` 删除 `tenant_id=TENANT_ID`。
- 保留 upload -> slice 中文成功日志断言。

- [ ] **Step 2: 移除环境变量示例中的 tenant 配置**

在 `.env.example` 中：

- 删除 `GEO_GENERATE_KB_TENANT_ID=`。
- 将顶部和 KB 配置段注释改为“生产必须显式提供 `GEO_GENERATE_KB_BASE_URL`”。
- 保留 API Key 和 timeout 示例。

- [ ] **Step 3: 更新 README 生产配置契约**

将 KB 配置表改为：

```text
GEO_GENERATE_KB_BASE_URL / GEO_GENERATE_KB_API_KEY /
GEO_GENERATE_KB_TIMEOUT_SECONDS
```

生产 fail-fast 说明仅保留 `GEO_GENERATE_KB_BASE_URL` 非空要求，并说明客户端不传外部 tenant，使用知识库服务默认租户 `1`。

- [ ] **Step 4: 更新生成域 API 文档**

在 `docs/geo-generate/API接口文档.md` 附录 D：

- 删除 `GEO_GENERATE_KB_TENANT_ID` 行。
- 增加说明：`HttpKnowledgeBaseClient` 不传外部 `tenant_id`，由对方服务使用默认租户 `1`。
- 将 prod 必填描述改为仅 `GEO_GENERATE_KB_BASE_URL`。
- 记录 health 为裸 JSON object，slice/delete 不传 query。

- [ ] **Step 5: 在 FEATURE_CHANGES 文首附近新增当前变更条目**

条目至少包含：

```markdown
## 2026-08-17 知识库客户端实测契约对齐

### 变更摘要

- 移除 `GEO_GENERATE_KB_TENANT_ID`，外部请求不再传顶层 `tenant_id`，使用对方默认租户 `1`。
- `slice` / `delete` 不再传 `resource_type` query。
- `health()` 按实测解析裸 JSON，业务接口仍严格校验 `code == 0`。
- FastAPI 请求结束后关闭客户端自建的 HTTP 连接池。

### 影响范围

- 知识库 HTTP 客户端、生产配置、部署示例与相关测试。
- 素材/竞品向量化编排和 delete 向量清理语义不变。

### 验证方式

- Client、Settings、日志与素材/竞品向量化回归测试。
- `git diff --check` 与 CodeGraph 同步。
```

- [ ] **Step 6: 运行日志与客户端回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  backend/tests/geo_generate/test_knowledge_ops_logging.py \
  backend/tests/test_config.py \
  --timeout=60
```

Expected: PASS。

---

### Task 5: 业务回归、文档检查与 CodeGraph 收口

**Files:**
- Verify: `backend/app/geo_generate/services/vectorize.py`
- Verify: `backend/app/geo_generate/services/materials.py`
- Verify: `backend/app/geo_generate/services/competitors.py`
- Verify: `backend/tests/geo_generate/test_vectorize.py`
- Verify: `backend/tests/geo_generate/test_material_api.py`
- Verify: `backend/tests/geo_generate/test_competitor_api.py`
- Verify: `docs/geo-generate/品牌知识库/2026-08-17-知识库客户端实测契约对齐/`

**Interfaces:**
- Consumes: Task 1–4 的客户端、Settings、依赖和文档改动。
- Produces: 可交付的验证证据，以及与最终源码一致的 CodeGraph 索引。

- [ ] **Step 1: 运行向量化、素材和竞品专项回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_vectorize.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_competitor_api.py \
  --timeout=60
```

Expected: PASS；ingest/delete 调用顺序、`vector_raw_id`、任务终态和删除编排不变。

- [ ] **Step 2: 运行生成域完整回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate \
  --timeout=60
```

Expected: PASS。如完整回归暴露与本主题无关的既有失败，单独记录失败用例、输出和与本次 diff 的关系，不修改无关代码。

- [ ] **Step 3: 检查 tenant 配置是否仅残留在历史记录中**

Run:

```bash
rg -n "GEO_GENERATE_KB_TENANT_ID" \
  backend/app backend/tests .env.example README.md \
  docs/geo-generate/API接口文档.md
```

Expected: 无命中。

历史主题 `docs/geo-generate/品牌知识库/2026-08-06-向量服务接入/` 可保留当时配置记录；当前 API 文档、README 和环境示例不得残留。

- [ ] **Step 4: 执行生成域文档局部检查**

Run:

```bash
test -f 'docs/geo-generate/品牌知识库/2026-08-17-知识库客户端实测契约对齐/SPEC.md'
test -f 'docs/geo-generate/品牌知识库/2026-08-17-知识库客户端实测契约对齐/PLAN.md'
rg -n "2026-08-17 知识库客户端实测契约对齐" \
  docs/geo-generate/FEATURE_CHANGES.md
```

Expected: SPEC / PLAN 均存在，主题目录命名符合 `YYYY-MM-DD-中文功能名`，FEATURE_CHANGES 存在本主题条目。

- [ ] **Step 5: 检查 diff 、格式和敏感信息**

Run:

```bash
git diff --check
git diff --stat
git diff -- \
  backend/app/geo_generate/services/knowledge_base.py \
  backend/app/geo_generate/api/deps.py \
  backend/app/core/config.py \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  backend/tests/geo_generate/test_knowledge_ops_logging.py \
  backend/tests/test_config.py \
  .env.example README.md docs/geo-generate
```

Expected: 无空白错误、无无关改动、无真实 API Key/密码/token、无外部服务真实地址写入仓库。

- [ ] **Step 6: 同步并复核 CodeGraph**

Run:

```bash
codegraph status
codegraph sync
codegraph status
```

Expected: 索引同步成功且最终状态无待同步源码变更。如 CodeGraph 失败，单独报告失败输出，不推翻已通过的自动化测试。

- [ ] **Step 7: 复核最终工作树**

Run:

```bash
git status --short
```

Expected: 只包含本计划列出的客户端、配置、测试与生成域文档改动；不提交、不推送。

---

## Spec 覆盖对照

| SPEC 要求 | 实施任务 |
| --- | --- |
| 移除外部 tenant 构造参数与传输 | Task 1–2 |
| 保留 tags 业务 tenant 元数据 | Task 1–2 |
| 移除 Settings / prod tenant fail-fast | Task 3 |
| health 裸 JSON，业务包装仍严格 | Task 1–2 |
| slice/delete 不传 resource_type | Task 1–2 |
| FastAPI 依赖关闭自建 Client | Task 3 |
| delete 向量清理语义不变 | Task 2、5 回归 |
| README / env / API 文档 / FEATURE_CHANGES | Task 4 |
| 素材、竞品、向量化回归 | Task 5 |
| 文档局部检查、diff、CodeGraph | Task 5 |

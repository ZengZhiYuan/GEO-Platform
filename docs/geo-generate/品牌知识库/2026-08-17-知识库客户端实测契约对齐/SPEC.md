# 知识库客户端实测契约对齐 · 规格说明书

## 1. 背景

当前 `HttpKnowledgeBaseClient` 按旧版 GEO 知识库文档实现，客户端与运行配置中保留了外部 `tenant_id` 概念，`slice` / `delete` 还会携带已无实际用途的 `resource_type` 查询参数。经用户对实际服务环境人工测试，确认：

- `POST /raw-data/upload` 仅 `file` 和 `brand_id` 必填；`tenant_id` 可选，不传时由服务端使用默认值 `1`。
- `POST /raw-data/{id}/slice` 与 `DELETE /raw-data/{id}` 无请求参数。
- `GET /search` 仅 `q` 必填；`tenant_id` 可选，不传时使用默认值 `1`。
- `/health` 不使用 `{code,msg,data}` 包装，直接返回 JSON 对象。
- raw-data `id` 实际返回字符串。
- 中文搜索词需 URL 编码；当前 `httpx` `params` 机制可正确完成编码。

本主题以上述实测结果为当前外部契约真源，替代旧文档中与实测冲突的描述。

## 2. 目标

1. 完整移除 GEO 知识库客户端的外部 `tenant_id` 配置与顶层请求参数，始终使用服务端默认租户 `1`。
2. 使 `health()` 正确解析未包装的健康检查响应，不放宽其他业务接口的包装校验。
3. 移除 `slice` / `delete` 中多余的 `resource_type` 网络参数。
4. 保证 FastAPI 请求结束后释放客户端自建的 `httpx.Client`。
5. 保持素材、竞品的向量化与删除编排行为不变。

## 3. 范围

### 3.1 包含

- `backend/app/geo_generate/services/knowledge_base.py`：HTTP 请求与响应映射。
- `backend/app/geo_generate/api/deps.py`：KnowledgeBaseClient 依赖的资源释放。
- `backend/app/core/config.py`：移除 `GEO_GENERATE_KB_TENANT_ID` 及生产 fail-fast 校验。
- `.env.example` 与 `README.md`：移除已废弃配置。
- 知识库客户端、配置、日志及业务回归测试。
- `docs/geo-generate/API接口文档.md` 与 `docs/geo-generate/FEATURE_CHANGES.md`。

### 3.2 不包含

- 不修改外部知识库服务。
- 不新增、修改或调用向量清理接口。
- 按业务决策，继续假定当前 `DELETE /raw-data/{id}` 已满足平台需要的向量清理语义，不新增状态轮询或补偿流程。
- 不改造搜索结果 DTO；实测未提供成功搜索的 `data.results` 结构，本主题不基于旧文档推测映射。
- 不删除 `KbDocument.tags` 中的业务 `tenant_id`；该字段是业务追踪元数据，不是外部 API 的顶层租户选择参数，不会改变服务端默认租户。
- 不进行数据库结构变更。

## 4. 设计

### 4.1 客户端构造与配置

`HttpKnowledgeBaseClient.__init__` 调整为：

```python
HttpKnowledgeBaseClient(
    *,
    base_url: str,
    api_key: str = "",
    timeout_seconds: float = 60.0,
    http_client: httpx.Client | None = None,
)
```

删除：

- `tenant_id` 构造参数。
- `self._tenant_id`。
- `GEO_GENERATE_KB_TENANT_ID` Settings 字段。
- `from_settings()` 中的 tenant 读取与缺失校验。
- `APP_ENV=prod` 下 tenant 配置的 fail-fast 校验。

`APP_ENV=prod` 仍要求 `GEO_GENERATE_KB_BASE_URL` 非空。`GEO_GENERATE_KB_API_KEY` 和 `GEO_GENERATE_KB_TIMEOUT_SECONDS` 保持不变。

### 4.2 HTTP 请求映射

| 领域操作 | HTTP 映射 | 参数约束 |
| --- | --- | --- |
| `ingest` upload | `POST /api/v1/raw-data/upload` | multipart 仅含 `file` / `brand_id` / `resource_type` / `tags`；不传顶层 `tenant_id` |
| `ingest` slice | `POST /api/v1/raw-data/{id}/slice` | 不传查询参数或请求体 |
| `delete` | `DELETE /api/v1/raw-data/{id}` | 不传查询参数或请求体 |
| `search` | `GET /api/v1/search` | 传 `q` / `limit` / 可选 `brand_id` 与既有 filters；不传 `tenant_id` |
| `health` | `GET /health` | 不传业务参数，按裸 JSON 解析 |

`httpx` 继续通过 `params` 发送搜索词，保留其对中文和空格的自动 URL 编码。

### 4.3 响应解析

`_request_json` 增加显式的响应模式参数，默认保持业务包装校验：

```text
HTTP 业务接口
  -> 要求 JSON object
  -> 要求 code == 0
  -> 返回 body.data

HTTP health
  -> 要求 2xx
  -> 要求 JSON object
  -> 直接返回完整 body
```

建议参数命名为 `wrapped: bool = True`；仅 `health()` 传 `wrapped=False`。不使用“当 `code` 缺失时自动猜测”，避免业务接口的错误包装被误判为成功。

`health()` 仅接受 JSON object；如果是列表、纯文本或无效 JSON，继续抛 `KnowledgeBaseError`。

### 4.4 `DocumentRef.resource_type`

`slice` / `delete` 不再传输 `resource_type`，但本主题保留 `DocumentRef.resource_type`，原因是：

- 业务编排、Fake 记录和日志仍可用它表达文档类型。
- 删除该字段会扩大向量化、素材删除与竞品更新链路的改动，不产生当前业务收益。

该字段不得再影响 HTTP 请求。

### 4.5 FastAPI 依赖生命周期

`get_knowledge_base_client` 改为同步生成器依赖：

```text
构造 HttpKnowledgeBaseClient
  -> yield 给路由
  -> finally 调用 close()
```

`HttpKnowledgeBaseClient.close()` 仅关闭客户端自建的 `httpx.Client`；通过 `http_client=` 注入的连接继续由注入方管理。

配置错误仍映射为 `BusinessException(code=50340, status_code=503)`，但缺失判定仅剩 `GEO_GENERATE_KB_BASE_URL`。

## 5. 业务兼容性

### 5.1 保持不变

- `KnowledgeBaseClient` Protocol 的 `ingest` / `delete` / `search` / `health` 方法签名不变。
- `KbDocument`、`DocumentRef`、`SearchHit`、`SearchResult` 对外结构不变。
- Fake 的预设返回与调用记录能力不变。
- 素材和竞品的 upload -> slice、replace 和 delete 编排顺序不变。
- raw ID 继续使用字符串。
- 可选 API Key、Bearer Header 和超时行为不变。

### 5.2 配置兼容边界

`GEO_GENERATE_KB_TENANT_ID` 是被删除的废弃配置，不提供过渡开关。部署配置中即使暂时残留该环境变量，应用也不得读取或传输它；运维文档与 `.env.example` 必须移除它，避免继续配置无效值。

## 6. 错误处理与日志

- 传输异常、无效 JSON、HTTP 4xx/5xx 继续统一映射为 `KnowledgeBaseError`。
- 业务接口 `code != 0` 继续视为失败。
- health 不要求 `code`，但必须是 HTTP 2xx JSON object。
- 日志不记录 API Key、文档正文、完整 tags 或原始错误大包。
- 本主题不扩展 FastAPI 422 `detail` 解析，避免超出已确认范围。

## 7. 测试要求

业务行为变更采用 Red-Green TDD：先修改 MockTransport / 配置测试并证明旧实现失败，再做最小实现。

### 7.1 客户端契约测试

1. 构造 Http Client 不再需要 `tenant_id`。
2. upload multipart 包含 `file` / `brand_id` / `resource_type` / `tags`，且不包含顶层 `tenant_id` field。
3. slice URL 不包含 `resource_type` 或其他查询参数。
4. delete URL 不包含 `resource_type` 或其他查询参数。
5. search 不包含 `tenant_id`，中文 `q` 解码后与原值一致。
6. `/health` 返回裸 JSON object 时 `health()` 原样返回。
7. health 返回非 object 或 HTTP 错误时抛 `KnowledgeBaseError`。
8. upload/search 等业务接口缺少 `code` 时仍抛 `KnowledgeBaseError`。

### 7.2 配置测试

1. Settings 不再声明或导出 `GEO_GENERATE_KB_TENANT_ID`。
2. `APP_ENV=prod` 且 KB base URL 缺失时仍 fail-fast。
3. `APP_ENV=prod` 且 KB base URL 有效时，不再因 tenant 配置缺失失败。
4. `from_settings()` 仅映射 base URL、API Key 和 timeout。

### 7.3 资源生命周期测试

1. FastAPI 依赖正常结束后调用客户端 `close()`。
2. 路由处理抛异常时仍调用 `close()`。
3. 注入外部 `http_client` 时，`HttpKnowledgeBaseClient.close()` 不关闭注入对象。

### 7.4 回归测试

- `backend/tests/geo_generate/test_knowledge_base_client.py`
- `backend/tests/geo_generate/test_knowledge_ops_logging.py`
- `backend/tests/test_config.py`
- `backend/tests/geo_generate/test_vectorize.py`
- `backend/tests/geo_generate/test_material_api.py`
- `backend/tests/geo_generate/test_competitor_api.py`

所有 pytest 命令必须使用 `backend/.venv/bin/python` 并设置 `--timeout=60`。

## 8. 文档与发布影响

实施时同步：

- `docs/geo-generate/FEATURE_CHANGES.md`：记录实测契约对齐、tenant 配置删除、health 修复与验证方式。
- `docs/geo-generate/API接口文档.md`：修正 KnowledgeBaseClient 对外依赖配置与契约说明。
- `README.md`：修正生产必填配置。
- `.env.example`：删除 `GEO_GENERATE_KB_TENANT_ID`。

旧「2026-08-06-向量服务接入」SPEC / PLAN 保留为当时实施记录；本主题作为实测后的契约替代入口。

## 9. 验收标准

1. 代码、Settings、环境示例和当前文档不再存在 `GEO_GENERATE_KB_TENANT_ID`。
2. HttpKnowledgeBaseClient 构造与任何外部请求都不使用顶层 `tenant_id`。
3. `KbDocument.tags` 中的业务 tenant 元数据保持不变。
4. slice 和 delete 请求不再携带 `resource_type`。
5. 实测风格的裸 JSON health 响应可正确返回；业务接口仍严格校验 `code == 0`。
6. FastAPI 依赖在正常和异常结束后均关闭自建 HTTP 客户端。
7. 素材、竞品和向量化业务回归测试通过。
8. 无新增数据库迁移，无真实外部 API 付费或写入请求。

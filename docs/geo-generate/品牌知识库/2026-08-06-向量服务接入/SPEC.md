# 向量服务接入 · 规格说明书

## 1. 背景与目标

品牌知识库已定义 `material_vectorize` / `competitor_vectorize` 任务类型与状态机，但：

- 素材解析成功不创建、不执行向量化任务；
- 竞品 create/update/delete 只创建 `pending` 的 `competitor_vectorize`，从不执行；
- 素材删除联动 `kb_rebuild` 已落地；向量清理随本主题同步交付（见 [`../2026-08-06-素材删除联动kb_rebuild/SPEC.md`](../2026-08-06-素材删除联动kb_rebuild/SPEC.md)）。

外部已提供 GEO 知识库 HTTP API（`raw-data` 上传/切片/删除 + 统一搜索）。平台职责是：将待向量化正文经 API 传输，**不**在平台内做分片、Embedding 或索引写入。

本规格交付：

1. **通用知识库客户端**（Protocol + HTTP 实现 + Fake）：领域操作 `ingest` / `delete` / `search` / `health`，与具体 raw-data 两步 API 解耦，便于后续检索复用同一客户端。
2. **同步向量化执行器**（对齐 `/parse`、`/ai-summaries`）：任务 `pending → vectorizing → success/failed`，HTTP 在事务外。
3. **素材 / 竞品写入与删除清理**：落库对方 `raw-data` UUID（`vector_raw_id`）；替换先删后写；删除失败不假成功。

真源交叉引用：

- [`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md) §2.2 / §18
- [`../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`](../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md) KNW-016
- [`../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`](../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md) §8
- 外部 API：`api_reference.md`（`POST /api/v1/raw-data/upload`、`POST .../slice`、`DELETE /api/v1/raw-data/{id}`、`GET /api/v1/search`、`GET /health`）

## 2. 范围

### 2.1 包含

- `KnowledgeBaseClient` 协议与 `HttpKnowledgeBaseClient` / `FakeKnowledgeBaseClient`。
- 配置：`GEO_GENERATE_KB_*`、`GEO_GENERATE_VECTORIZE_STALE_SECONDS`；生产 fail-fast。
- Alembic：`geo_brand_material.vector_raw_id`、`geo_competitor_kb.vector_raw_id`。
- 素材：解析成功后创建并同步执行 `material_vectorize`（`trigger_type=material_parsed`）。
- 竞品：create/update/delete 后同步执行 `competitor_vectorize`。
- 素材删除：在现有 `kb_rebuild` 联动上增加向量 `delete`（有 `vector_raw_id` 时）；失败 → `deletion_failed`。
- `search`：**协议与 HTTP 映射落地**；本期无产品 API / 工作台调用。
- 测试全部使用 Fake / MockTransport，不连真实向量服务。

### 2.2 不包含

- 文章工作台或其它业务接口真实调用 `search`（后续主题只注入同一 Client）。
- 品牌知识正文（AI 归纳 / 人工编辑）向量化。
- 目标品牌图片、链接抓取与向量化。
- 异步 Dramatiq Worker / 调度领取。
- 任务阶段自动重试循环（`retry_count` 本版恒 `0`）。
- 要求对方提供「按 material_id / competitor_kb_id 删除」；一期按落库 UUID 删除。
- 模拟成功、伪造向量同步结果。

## 3. 总体设计

### 3.1 分层

```text
materials.parse / competitors mutate / materials.delete
        ↓
services/vectorize.py（认领任务、编排 replace/delete、写回 vector_raw_id）
        ↓
KnowledgeBaseClient（Protocol）
        ↓
HttpKnowledgeBaseClient | FakeKnowledgeBaseClient
```

业务层禁止直接拼 raw-data URL；后续检索与本期写入共用 Client。

### 3.2 客户端协议

```text
KbDocument
  resource_type: "brand" | "competitor"     # 对方 raw-data resource_type
  brand_key: str                            # 对方 brand_id 字符串，一期 = str(业务 brand_id)
  title: str                                # 用作 filename / title
  content_markdown: str
  tags: dict                                # 见 §3.3

DocumentRef
  raw_id: str                               # 对方 upload 返回的 UUID
  resource_type: str

SearchHit / SearchResult                    # search 返回结构，字段对齐对方 results[]

KnowledgeBaseClient
  ingest(doc: KbDocument) -> DocumentRef    # 内部：upload → slice
  delete(ref: DocumentRef) -> None          # DELETE /raw-data/{id}?resource_type=
  search(*, query, brand_id=None, limit=20, **filters) -> SearchResult
  health() -> dict                          # GET /health；可选用于 smoke
```

`ingest` 对执行器隐藏两步 HTTP；若对方日后「上传即切片」，只改 HTTP 客户端。

`search` 本期必须在 HTTP 客户端实现真实请求拼装与响应解析，并有单测；业务执行器与对外 API **不得**调用。未配置 base_url 时与其它方法一致抛配置错误（测试用 Fake）。

### 3.3 tags 约定（检索预留）

| 键 | 素材 | 竞品 |
| --- | --- | --- |
| `content_type` | `material` | `competitor_kb` |
| `project_id` | 业务 project_id（字符串） | 同左 |
| `material_id` | 有 | 无 |
| `competitor_kb_id` | 无 | 有 |
| `content_hash` | 规范化后全文 hash | `vector_content` hash |
| `tenant_id` | 业务租户标识（字符串，可与对方 UUID 配置不同） | 同左 |

对方 `tenant_id` 查询参数使用配置项 `GEO_GENERATE_KB_TENANT_ID`（UUID），与 tags 内业务 `tenant_id` 分离。

### 3.4 数据模型

| 表 | 字段 | 说明 |
| --- | --- | --- |
| `geo_brand_material` | `vector_raw_id VARCHAR(64) NULL` | 对方 raw-data id |
| `geo_competitor_kb` | `vector_raw_id VARCHAR(64) NULL` | 同上 |

不新建 `vector_index_record`。页面 API 默认不返回 `vector_raw_id`（与 `vector_content` 同为服务端派生/映射字段）。

替换：`delete(旧 ref)` → `ingest` → 短事务写新 `vector_raw_id`。  
`delete` 已成功但 `ingest` 失败：清空或保留旧 ID 的策略定为——**保留旧 ID 且任务 failed**（远端可能已无旧文档；允许删除重试路径再清）。更精确：替换流程中若旧 delete 成功、ingest 失败，将本地 `vector_raw_id` 置 `NULL` 并任务 `failed`（避免指向已删远端）；日志记录受控信息。

### 3.5 素材向量化链路

```text
POST /parse → ready（现有）
  → 短事务：按 input_hash 查找/创建 material_vectorize
       trigger_type=material_parsed, trigger_id=material_id
       input_hash = sha256(material_id + content_hash) 的既有/本规格确定规则
       认领 status=vectorizing，提交
  → [事务外] 若 vector_raw_id：delete(DocumentRef)
  → [事务外] ingest(KbDocument from parsed_content)
  → 短事务：写 vector_raw_id，任务 success + completed_at
  → 任一步失败：短事务任务 failed + 受控 error_message
```

约束：

- 素材保持 `ready`（向量失败不回退 `parse_failed`）；仍可勾选参与 AI 归纳。
- 同 `input_hash` 且任务 `success`：再次解析若内容未变（同 hash）不强制重跑；若解析产生新 `content_hash` 则新任务或按新 hash 执行。
- 同 `input_hash` 的 `failed`：本版与 AI 归纳对齐——**再次触发时允许新建任务再执行**（解析重跑会再次进入向量化；不要求「failed 直返」阻塞修复）。
- 非终态未超时：不双跑（解析请求内向量化若撞上进行中 → 受控冲突或附着等待策略见 §4；推荐：解析成功后若已有未超时 `vectorizing` 则跳过创建，返回素材 ready，向量任务由持有者完成）。
- 非终态已超时：按 `GEO_GENERATE_VECTORIZE_STALE_SECONDS` 回收认领后执行。

`input_hash` 计算（素材）：

```text
canonical_sha256({
  "material_id": <id>,
  "content_hash": <解析全文 sha256>
})
```

### 3.6 竞品向量化链路

```text
create / update（业务落库 + 现有 create pending 任务）
  → 改为：创建或认领后同步 vectorizing → [事务外] replace ingest → 写 vector_raw_id → success/failed

delete
  → 创建或认领 competitor_vectorize(trigger=competitor_deleted)
  → [事务外] 若 vector_raw_id：delete；无 ID：跳过远端（不假报已删）
  → 短事务：清空 vector_raw_id + 完成业务软删（若尚未完成）+ 任务终态
```

竞品 API 对外仍可先返回资源与任务信息；**同步执行在同一请求内完成到终态**（与删除联动 kb_rebuild 一致）。若执行失败，业务行已按现有规则写入时：任务 `failed`，`vector_task_status` 反映失败；不回滚已成功的业务字段写入（与当前「先写库再挂任务」兼容），但 `vector_raw_id` 按 §3.4 替换失败规则处理。

`input_hash`：继续使用现有竞品有效信息哈希（与创建任务时一致），禁止平行第二套。

### 3.7 素材删除与向量清理

在 [`素材删除联动 kb_rebuild`](../2026-08-06-素材删除联动kb_rebuild/SPEC.md) 链路上插入：

```text
OSS delete → 素材 deleting
  → [事务外] 若 vector_raw_id：client.delete；成功则短事务清空 vector_raw_id
  → 向量 delete 失败：素材 deletion_failed，不进入 kb_rebuild（或不开启 LLM）；accepted=true，任务若已建则按失败收敛
  → 向量无 ID 或 delete 成功：继续现有 kb_rebuild 同步执行
```

推荐顺序：**先向量清理，再 kb_rebuild**，避免知识已重构但向量残留且删除流程被标成功。

无 `vector_raw_id`：跳过远端 delete，直接 kb_rebuild（兼容历史未向量化素材）。

### 3.8 超时与并发

| 配置 | 默认 | 用途 |
| --- | --- | --- |
| `GEO_GENERATE_VECTORIZE_STALE_SECONDS` | 300 | `vectorizing` 超时回收 |
| `GEO_GENERATE_KB_TIMEOUT_SECONDS` | 60 | 单次 HTTP 超时 |

`vectorizing` 超时判定时钟：进入/回收认领时刷新的任务 `updated_at`（与解析/归纳一致）。

### 3.9 外部 API 映射

| 领域操作 | HTTP |
| --- | --- |
| ingest | `POST /api/v1/raw-data/upload`（multipart: file, tenant_id, brand_id, resource_type, tags）→ `POST /api/v1/raw-data/{id}/slice?resource_type=` |
| delete | `DELETE /api/v1/raw-data/{id}?resource_type=` |
| search | `GET /api/v1/search?q=&brand_id=&limit=` |
| health | `GET /health` |

Base URL 配置为服务根或含 `/api/v1` 的前缀；客户端负责规范化拼接，禁止业务层假设路径。

统一响应：`code == 0` 为成功；非 0 或 HTTP 错误 → 领域异常。

一期**不调用**：brand-facts、competitors CRUD、content-samples、intent、insights、templates、source-metadata、evolution-memory、raw-data 列表/详情、batch-slice（单条 slice 即可）。

## 4. 配置

| 项 | 说明 |
| --- | --- |
| `GEO_GENERATE_KB_BASE_URL` | 知识库服务根 URL |
| `GEO_GENERATE_KB_TENANT_ID` | 对方要求的 tenant UUID |
| `GEO_GENERATE_KB_TIMEOUT_SECONDS` | HTTP 超时，默认 60 |
| `GEO_GENERATE_KB_API_KEY` | 可选；有则 Authorization/约定 Header |
| `GEO_GENERATE_VECTORIZE_STALE_SECONDS` | 默认 300 |

`APP_ENV=prod`：`GEO_GENERATE_KB_BASE_URL` 与 `GEO_GENERATE_KB_TENANT_ID` 必填（非空）。  
测试 / 本地：可用空配置 + 测试注入 Fake；真实 Http 客户端在缺配置时构造失败（与 `GenerateLlm.from_settings` 同类）。

`.env.example` / README 配置段同步。

## 5. 错误与可观测性

- 领域异常类型：`KnowledgeBaseError` / `KnowledgeBaseNotConfiguredError`。
- 任务 `error_message`：短文本；不得含 API Key、素材全文、`vector_content` 全文、对方原始大包。
- 日志：可含 `material_id` / `competitor_kb_id` / `raw_id` / HTTP status / 对方 `code`；不含正文。

## 6. 与既有文档的边界修订

本主题落地后，下列「向量暂缓」表述失效，须在实施时同步：

- 主 SPEC §2.2 / §18：素材向量化执行器、竞品向量化、向量删除从「TODO/暂缓」改为已交付（检索产品调用仍暂缓）。
- 删除联动 SPEC：删除「向量清理仍暂缓」；改为按本规格执行。
- `FEATURE_CHANGES.md`：新增本主题变更条目。
- `API接口文档.md`：任务行为、删除副作用、配置项。
- 数据库设计说明书 §8：补充 `vector_raw_id` 字段说明。

## 7. 验收标准

1. 解析成功后存在终态 `material_vectorize`；成功时素材有 `vector_raw_id`；Fake 记录 ingest（及可选前置 delete）。
2. 竞品 create/update 后任务终态；成功有 `vector_raw_id`；update 时 Fake 先 delete 再 ingest。
3. 竞品 delete：有 ID 则 Fake.delete；任务 success；本地 ID 清空。
4. 素材删除：有 `vector_raw_id` 时先 delete；向量失败 → `deletion_failed` 且不假装清理成功；无 ID 时仍可完成 kb_rebuild。
5. `KnowledgeBaseClient.search` 有 Fake/HTTP 单测；无业务路由依赖 search。
6. 生产缺 KB 配置 fail-fast；测试不连真实服务。
7. 无自动重试循环；`retry_count == 0`。

## 8. 后续主题（非本 SPEC）

- 生成文章工作台注入 `search` 做 RAG。
- 对方若提供按业务 ID 删除，迁移删除路径并评估去掉对 `vector_raw_id` 的强依赖（字段可保留作缓存）。
- 多租户动态 `GEO_GENERATE_KB_TENANT_ID` 映射。
- `resource_type` 扩展（content / intent 等）时只扩展 `KbDocument`，不新建平行 Client。

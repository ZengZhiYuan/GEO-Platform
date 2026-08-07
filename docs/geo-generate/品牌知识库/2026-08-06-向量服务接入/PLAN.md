# 向量服务接入 · 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 同步接入外部知识库 `ingest/delete`（upload+slice / delete），落地素材与竞品向量化执行器及删除清理；Client 预留 `search` 供后续检索复用。

**Architecture:** `KnowledgeBaseClient` Protocol + HTTP/Fake；`services/vectorize.py` 认领任务并在事务外调 Client；`vector_raw_id` 落在素材/竞品表；解析成功、竞品变更、素材删除三条链路接入。

**Tech Stack:** Python 3、httpx、FastAPI、SQLAlchemy 2.0、Alembic、pytest、现有 `geo_brand_kb_task` 状态机。

**契约真源:** [`SPEC.md`](./SPEC.md)

## Global Constraints

- 平台不做分片 / Embedding / 索引写入；只调对方 API。
- 品牌知识正文不向量化；图片 / 链接不向量化。
- HTTP 不得在持有行锁的长事务内调用。
- 禁止模拟成功；测试只用 Fake / MockTransport。
- `retry_count` 本版恒 `0`；不引入 Dramatiq worker。
- 复用 `resolve_task_type`、`find_non_terminal_task`、`canonical_sha256` / `sha256_text`；禁止平行任务表或第二套哈希。
- 所有后端命令使用 `backend/.venv` 解释器。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/knowledge_base.py` | Protocol、DTO、Http/Fake 客户端 |
| `backend/app/geo_generate/services/vectorize.py` | 认领任务、编排 ingest/delete、写回 `vector_raw_id` |
| `backend/app/geo_generate/api/deps.py` | `get_knowledge_base_client` |
| `backend/app/geo_generate/services/materials.py` | parse 成功后触发向量化；删除链路插向量清理 |
| `backend/app/geo_generate/services/competitors.py` | 变更后同步执行向量化 |
| `backend/app/geo_generate/models.py` | `vector_raw_id` 字段 |
| `backend/app/core/config.py` | `GEO_GENERATE_KB_*` / stale |
| `backend/alembic/versions/*_geo_generate_*_vector_raw_id.py` | 迁移 |
| `backend/tests/geo_generate/test_knowledge_base_client.py` | Client 单测 |
| `backend/tests/geo_generate/test_vectorize.py` | 执行器编排单测 |
| `backend/tests/geo_generate/test_material_api.py` | 解析后向量化、删除清理 |
| `backend/tests/geo_generate/test_competitor_api.py`（或现有竞品测） | 竞品同步向量化 |
| `docs/geo-generate/FEATURE_CHANGES.md` 等 | 边界文档同步 |

---

### Task 1: 配置、模型与迁移

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/alembic/versions/<rev>-geo_generate_0002_vector_raw_id.py`（rev id 按仓库 heads 衔接）
- Modify: `.env.example`（若存在对应段）
- Test: `backend/tests/test_config.py`（生产 fail-fast / env 白名单，按现有模式）

- [ ] **Step 1: 写失败测试（生产缺 KB 配置）**

在现有 `test_config.py` 风格下断言：`APP_ENV=prod` 且缺少 `GEO_GENERATE_KB_BASE_URL` 或 `GEO_GENERATE_KB_TENANT_ID` 时 settings 校验失败。

- [ ] **Step 2: 跑测确认 RED**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/test_config.py -k "KB or kb or GEO_GENERATE_KB" --timeout=60
```

- [ ] **Step 3: 实现配置与模型字段**

```python
# config.py 新增（默认值示意）
GEO_GENERATE_KB_BASE_URL: str = ""
GEO_GENERATE_KB_TENANT_ID: str = ""
GEO_GENERATE_KB_API_KEY: str = ""
GEO_GENERATE_KB_TIMEOUT_SECONDS: int = Field(default=60, gt=0)
GEO_GENERATE_VECTORIZE_STALE_SECONDS: int = Field(default=300, gt=0)
```

生产校验：与 LLM 段相同，`prod` 下 base_url、tenant_id `strip()` 非空。

```python
# BrandMaterial / CompetitorKb
vector_raw_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
```

- [ ] **Step 4: Alembic migration**

为空库与升级路径添加两列 `vector_raw_id VARCHAR(64) NULL`。

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

- [ ] **Step 5: 跑配置测 PASS；提交（仅当用户要求提交时）**

---

### Task 2: KnowledgeBaseClient（含 search 契约）

**Files:**
- Create: `backend/app/geo_generate/services/knowledge_base.py`
- Create: `backend/tests/geo_generate/test_knowledge_base_client.py`
- Modify: `backend/app/geo_generate/api/deps.py`

**Interfaces:**
- Produces:
  - `KbDocument`, `DocumentRef`, `SearchHit`, `SearchResult`
  - `KnowledgeBaseError`, `KnowledgeBaseNotConfiguredError`
  - `KnowledgeBaseClient` Protocol: `ingest`, `delete`, `search`, `health`
  - `HttpKnowledgeBaseClient`, `FakeKnowledgeBaseClient`
  - `get_knowledge_base_client()` / `KnowledgeBaseClient.from_settings` 等价工厂

- [ ] **Step 1: 写 Client 失败测试**

覆盖：

1. Fake：`ingest` 返回递增 raw_id；`delete` 记录调用；`search` 返回预设 hits。
2. Http + `httpx.MockTransport`：`ingest` 依次打 upload（multipart 含 tenant_id/resource_type/tags）与 slice；`delete` 带 `resource_type` query；`search` 解析 `data.results`；对方 `code != 0` 抛 `KnowledgeBaseError`。
3. 缺配置构造 Http 客户端抛 `KnowledgeBaseNotConfiguredError`。

- [ ] **Step 2: RED**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_knowledge_base_client.py --timeout=60
```

- [ ] **Step 3: 最小实现**

要点：

- `ingest`：将 `content_markdown` 编码为 UTF-8 文件字段（filename=`{title}.md` 或安全文件名）→ upload → 取 `data.id` → slice → 返回 `DocumentRef`。
- tags JSON 序列化进 form 的 `tags` 字段。
- `brand_key` → form `brand_id`。
- Base URL 规范化：支持配置到 host 或已含 `/api/v1`。
- 可选 API Key Header（配置非空时）。

- [ ] **Step 4: PASS；deps 提供可覆盖的 `get_knowledge_base_client`**

测试可通过 dependency_overrides 或向 service 传 `kb_client=` 注入 Fake（优先显式参数，与 `parse_content` / LLM 注入一致）。

---

### Task 3: vectorize 执行器核心

**Files:**
- Create: `backend/app/geo_generate/services/vectorize.py`
- Create: `backend/tests/geo_generate/test_vectorize.py`
- Modify: `backend/app/geo_generate/repositories/kb_tasks.py`（若需按 trigger 查找）

**Interfaces:**
- Produces:
  - `material_vector_input_hash(material_id: int, content_hash: str) -> str`
  - `execute_material_vectorize(db, *, project_id, material_id, kb_client, ...) -> BrandKbTask`
  - `execute_competitor_vectorize(db, *, project_id, brand_id, trigger_type, kb_client, ...) -> BrandKbTask`
  - `clear_material_vector(db, *, material, kb_client) -> None`（删除联动用；无 ID 为 no-op）

- [ ] **Step 1: 写执行器单测（Fake）**

用例：

1. 素材：无旧 ID → ingest → success + `vector_raw_id`。
2. 素材：有旧 ID → delete + ingest → 新 ID。
3. ingest 失败 → task failed；素材行仍 ready；旧 ID 按 SPEC §3.4。
4. 竞品 update：delete + ingest。
5. 竞品 delete：delete + 清空 ID。
6. 竞品 delete 无 ID：不调 delete，task success。
7. 未超时 vectorizing 不双跑；超时可回收（测 stale 配置可注入很小秒数或直接改 `updated_at`）。

- [ ] **Step 2: RED → 实现 → PASS**

认领模式对齐 `knowledge.py`：短事务置 `vectorizing` 并 commit → 事务外 HTTP → 短事务终态。

```text
source_material_ids:
  material_vectorize → [material_id] 或 []（与库设「可空数组、以 input_hash 为准」一致；推荐 [material_id]）
  competitor_vectorize → []
```

---

### Task 4: 接入 parse / 竞品 / 删除

**Files:**
- Modify: `backend/app/geo_generate/services/materials.py`
- Modify: `backend/app/geo_generate/api/materials.py`（注入 kb_client）
- Modify: `backend/app/geo_generate/services/competitors.py`
- Modify: `backend/app/geo_generate/api/competitors.py`（若需注入）
- Modify: `backend/tests/geo_generate/test_material_api.py`
- Modify: 竞品相关测试（如 `test_competitor_api.py`）

- [ ] **Step 1: 改/增 API 级失败测试**

1. `POST .../parse` 成功后：存在 `material_vectorize` 终态；Fake.ingest 被调用；DB `vector_raw_id` 有值。
2. Fake.ingest 抛错：素材 `ready`，任务 `failed`。
3. 竞品创建/更新：任务终态非 `pending`；成功有 `vector_raw_id`。
4. 竞品删除：Fake.delete；`vector_raw_id is None`。
5. 素材删除：预设 `vector_raw_id` → Fake.delete 先于 kb_rebuild；delete 失败 → `deletion_failed` 且知识未因本次成功重构（若 Fake LLM 不应被调用或调用次数为 0）。

- [ ] **Step 2: RED**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_material_api.py backend/tests/geo_generate/test_vectorize.py -k "vector or parse or delet" --timeout=60
```

- [ ] **Step 3: 接线**

`parse_material`：在 `ready` commit 成功后调用 `execute_material_vectorize`（同一请求；kb_client 参数可注入）。  
注意：解析失败路径不调向量化。

`accept_material_deletion`：在进入 `kb_rebuild` 前调用 `clear_material_vector`；失败则 `_finalize_deleted_material(..., failed)` 语义，不跑 LLM。

竞品：`_ensure_competitor_task` 之后（或替代仅 pending）调用 `execute_competitor_vectorize`。同步关注竞品若不创建向量任务则保持现有「不同步向量」行为（见同步关注竞品 SPEC）。

- [ ] **Step 4: PASS 专项与回归**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate --timeout=60
```

---

### Task 5: 文档收口与局部检查

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（文首新增本主题）
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（§2.2 / §18）
- Modify: `docs/geo-generate/品牌知识库/2026-08-06-素材删除联动kb_rebuild/SPEC.md`（去掉向量清理暂缓）
- Modify: `docs/geo-generate/API接口文档.md`（任务/删除/配置）
- Modify: `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md` §8（`vector_raw_id`）
- Modify: `FEATURE_CHANGES` 中「素材删除联动」条：向量清理改为已由本主题交付（避免两处矛盾）

- [ ] **Step 1: 按 SPEC §6 改交叉引用**
- [ ] **Step 2: 局部目录检查**

```text
docs/geo-generate/品牌知识库/2026-08-06-向量服务接入/
  SPEC.md  ✓
  PLAN.md  ✓
FEATURE_CHANGES.md 已含本主题
内部链接可解析
```

- [ ] **Step 3: `git diff --check`**
- [ ] **Step 4: 若存在 `.codegraph/`：源码验收后 `codegraph sync`**

---

## 验收命令汇总

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  backend/tests/geo_generate/test_vectorize.py \
  backend/tests/geo_generate/test_material_api.py \
  --timeout=60

backend/.venv/bin/python -m pytest -q backend/tests/geo_generate --timeout=60
backend/.venv/bin/alembic -c backend/alembic.ini heads
```

## Spec 覆盖对照

| SPEC 条款 | Task |
| --- | --- |
| Client ingest/delete/search/health | Task 2 |
| 配置与 prod fail-fast | Task 1 |
| `vector_raw_id` 迁移 | Task 1 |
| material_vectorize 同步执行 | Task 3–4 |
| competitor_vectorize 同步执行 | Task 3–4 |
| 素材删除向量清理 | Task 4 |
| 文档边界修订 | Task 5 |
| 工作台真实 search | 明确不在本计划 |

## 执行方式

文档与计划就绪后，可选：

1. **Subagent-Driven**（推荐）— 每 Task 新开子代理，Task 间复核  
2. **Inline Execution** — 本会话按 Task 连续实施并设检查点  

需要实施时指定其一即可。

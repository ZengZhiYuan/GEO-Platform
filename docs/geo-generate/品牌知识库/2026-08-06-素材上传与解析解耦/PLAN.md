# 素材上传与解析解耦 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 将素材解析改为前端 `multipart` 传文件；创建接口保持不变；删除 `/parse-retry` 与 OSS 下载依赖，使真实环境可到达 `ready`。

**Architecture:** 创建链路不动。`parse_material` 入参由 `download_bytes(oss_id)` 改为调用方传入的 `content: bytes`（API 从 `UploadFile` 读取）。状态机、超时回收、解析器工厂沿用执行器实现。文档与 OpenAPI 同步收口。

**Tech Stack:** Python 3、FastAPI `UploadFile` / `File`、Pydantic v2、SQLAlchemy 2.0、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（macOS/Linux）或 Windows 等价 `backend\.venv\Scripts\python.exe`。
- Red-Green TDD：先改测试证明失败，再最小实现。
- 不修改前端代码；不新增 migration；不改 AI 归纳。
- 创建素材不自动解析；解析不触发 AI 归纳 / `material_parsed`。
- 弱校验：仅拒空文件；不校验 `file_size_bytes` / 扩展名一致性。
- 敏感信息不入库、不入日志全文、不入文档示例。
- 完成时同步 `FEATURE_CHANGES.md` 与局部目录检查。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/materials.py` | `parse_material` 改为接收 `content: bytes`；删除 `download_bytes` / `retry_parse` |
| `backend/app/geo_generate/api/materials.py` | `/parse` 接 `UploadFile`；删除 `/parse-retry` 路由 |
| `backend/app/geo_generate/api/deps.py` | 删除 `get_material_downloader` |
| `backend/app/geo_generate/services/oss_download.py` | **删除文件** |
| `backend/tests/geo_generate/test_material_parse_api.py` | multipart 用例；去掉 download fake / retry 专属语义 |
| `backend/tests/geo_generate/test_material_api.py` | 删除或改写 `parse-retry` 相关用例 |
| `backend/tests/geo_generate/test_oss_download.py` | **删除文件** |
| `docs/geo-generate/品牌知识库/2026-08-05-素材解析与AI归纳执行器/SPEC.md` | 字节来源改为 multipart；删 parse-retry / OSS 下载 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | §7.1 / §7.4 / §7.5 / §14 `40941` |
| `docs/geo-generate/API接口文档.md` | §4.4 multipart；删 §4.5；接口规模 29→28 |
| `docs/geo-generate/apifox/geo-generate.openapi.json` | 重导或手改 `/parse` + 移除 retry |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更 |
| 本目录 `SPEC.md` / `PLAN.md` | 契约与计划 |

---

### Task 1: 改写解析 API 测试为 multipart（Red）

**Files:**
- Modify: `backend/tests/geo_generate/test_material_parse_api.py`
- Modify: `backend/tests/geo_generate/test_material_api.py`（去掉 `fake_download_bytes` / `parse-retry` 用例）
- Delete later in Task 3: `backend/tests/geo_generate/test_oss_download.py`

**Interfaces:**
- Produces（测试约定）:
  - `POST .../parse` with `files={"file": ("brief.txt", b"hello parse content", "text/plain")}`
  - 空文件 / 缺文件 → `code == 422`
  - 不再依赖 `get_material_downloader`

- [ ] **Step 1: 增加 multipart 辅助函数，删 download fixture**

```python
def _parse(
    client,
    project_id: int,
    material_id: int,
    *,
    content: bytes = b"hello parse content",
    filename: str = "brief.txt",
    content_type: str = "text/plain",
    omit_file: bool = False,
):
    url = (
        f"/api/geo-generate/projects/{project_id}"
        f"/brand-kb/materials/{material_id}/parse"
    )
    if omit_file:
        return client.post(url)
    return client.post(
        url,
        files={"file": (filename, content, content_type)},
    )
```

删除 `fake_download` fixture 与全部 `_retry_url` / `parse-retry` 断言。

- [ ] **Step 2: 改写核心用例（保持状态机覆盖）**

| 用例 | 期望 |
| --- | --- |
| `test_parse_pending_to_ready` | multipart 非空 → `ready` + hash；无 `BrandKbTask` |
| `test_parse_failed_retry_via_parse` | `parse_failed` + 文件 → `ready`（原 retry 成功路径合并至此） |
| `test_parse_rejects_empty_file` | `content=b""` → `422`，素材仍 `pending` |
| `test_parse_rejects_missing_file` | 无 files → `422` |
| `test_parse_ready_rejected` | `ready` → `40941` |
| `test_parse_busy_parsing_rejected` | 未超时 `parsing` → `40941` |
| `test_parse_stale_parsing_reclaimed` | 超时 `parsing` + 文件 → `ready` |
| `test_parse_unsupported_type_parse_failed` | `material_type=pdf` → `parse_failed` |
| `test_parse_cross_project_404` | 跨项目 → `40400` |
| `test_parse_retry_route_gone` | `POST .../parse-retry` → HTTP 404 |

原「download 不可用 → parse_failed」「parse-retry 不回收超时 parsing」「parse-retry 拒 pending」删除或合并到上表。

- [ ] **Step 3: 清理 `test_material_api.py`**

删除 `fake_download_bytes`、`test_parse_retry_*`；若有创建「不自动解析」断言则保留/补强：创建后 `status=="pending"` 且 `parsed_content is None`。

- [ ] **Step 4: 运行确认失败（实现前）**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_material_parse_api.py \
  backend/tests/geo_generate/test_material_api.py
```

Expected: multipart 相关失败（当前 `/parse` 不接受 file / 仍走 download）或 retry 路由仍 200 导致 `test_parse_retry_route_gone` 失败。

---

### Task 2: 服务层改为接收字节（Green 核心）

**Files:**
- Modify: `backend/app/geo_generate/services/materials.py`

**Interfaces:**
- Consumes: `parse_material_content(material_type=..., content=bytes, file_name=...)`
- Produces:

```python
def parse_material(
    db: Session,
    *,
    project_id: int,
    material_id: int,
    content: bytes,
    file_name: str | None = None,
    parse_content: Callable[..., str] | None = None,
    allow_stale_reclaim: bool = True,
) -> BrandMaterial:
    ...
```

- [ ] **Step 1: 调整签名与执行体**

- 删除参数 `download_bytes`、`allow_pending`；删除整个 `retry_parse`。
- `_assert_can_enter_parse`：`pending` / `parse_failed` 始终可进；`parsing` 仅当 `allow_stale_reclaim` 且超时。
- 认领 `parsing` 并 `commit` 后，**不再**调用 download：

```python
try:
    if not content:
        error_message = "解析文件为空"
    else:
        text = parse_fn(
            material_type=material_type,
            content=content,
            file_name=file_name,
        )
        if not text:
            error_message = "解析全文为空"
        else:
            parsed_text = text
except (UnsupportedMaterialTypeError,) as exc:
    error_message = str(exc)
except Exception as exc:
    error_message = str(exc) or type(exc).__name__
```

- 删除对 `oss_download` / `UnsupportedMaterialSourceError` 的 import。
- 空 `content`：服务层可再防一层；API 层应在认领前用 `422` 拦截 0 字节（SPEC：不进入 `parsing`）。服务层若仍收到空字节，置 `parse_failed` 亦可作为兜底，但测试以 API `422` 为准。

- [ ] **Step 2: 单测可先对 service 直接调用（可选）**

若 API 尚未改完，可用 service 单测绿一部分；否则直接进 Task 3。

---

### Task 3: API multipart + 删除 retry / download

**Files:**
- Modify: `backend/app/geo_generate/api/materials.py`
- Modify: `backend/app/geo_generate/api/deps.py`
- Delete: `backend/app/geo_generate/services/oss_download.py`
- Delete: `backend/tests/geo_generate/test_oss_download.py`

**Interfaces:**
- Produces: FastAPI 路由

```python
from fastapi import File, UploadFile

@router.post(
    "/projects/{project_id}/brand-kb/materials/{material_id}/parse",
    summary="同步解析素材",
)
async def parse_material(
    project_id: int = Path(..., ge=1),
    material_id: int = Path(..., ge=1),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict:
    content = await file.read()
    if not content:
        raise BusinessException(message="解析文件不能为空", code=422, status_code=200)
        # 或项目惯用的请求校验方式：保证响应外壳 code=422
    row = material_service.parse_material(
        db,
        project_id=project_id,
        material_id=material_id,
        content=content,
        file_name=file.filename,
    )
    return success(MaterialDetail.model_validate(row).model_dump(mode="json"))
```

注意：生成域全局 `422` 外壳以现有 FastAPI / `BusinessException` 惯例为准；优先对齐「缺字段走框架 `422`、空文件显式 `code=422`」。实现前读一条现有空 body 用例的响应形状并照做。

- [ ] **Step 1: 改 `/parse` 路由为 multipart；删除 `retry_parse` 路由与 `get_material_downloader` 依赖**

- [ ] **Step 2: 从 `deps.py` 删除 `get_material_downloader`；删除 `oss_download.py` 与 `test_oss_download.py`**

- [ ] **Step 3: 全量跑解析相关测试**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_material_parse_api.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_parsers.py
```

Expected: PASS

- [ ] **Step 4: 生成域回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate
```

Expected: 全绿；且无 `test_oss_download` / `parse-retry` 残留引用（可 `rg parse-retry backend/` 应为空或仅历史文档）。

---

### Task 4: 回写规格与联调文档

**Files:**
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-素材解析与AI归纳执行器/SPEC.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/apifox/geo-generate.openapi.json`（或按 `apifox/README.md` 重导）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- 本目录已确认的 `SPEC.md` / `PLAN.md`

- [ ] **Step 1: 执行器 SPEC**

- §1 / §2：删除「OSS 下载 TODO / 下载端点验收前提」；改为前端 multipart。
- §3.1 流程图：`download_material_bytes` → `读取请求 file 字节`。
- §4.1：补充 `multipart` 与 `file` 字段；空文件 `422`。
- §4.2 整节删除（parse-retry）。
- §7 测试：去掉 download 不可用用例；增加空文件 / 缺文件；retry 合并为 `/parse`。

- [ ] **Step 2: 主 SPEC**

- §7.1：创建不触发解析；前端另调 `/parse` 传文件。
- §7.4：步骤 4 改为读 multipart；删除 download 描述。
- §7.5：删除整节；后续章节编号若被引用则改为「已删除，见解耦 SPEC」。
- 路由表：去掉 parse-retry 行。
- §14 `40941`：去掉「非 parse_failed 不可重试」措辞。

- [ ] **Step 3: `API接口文档.md`**

- 接口规模：**29 → 28**。
- 能力表「素材解析」行：同步 `/parse` + multipart；无 OSS 下载；无 parse-retry。
- §4.2 创建：强调不自动解析。
- §4.4：改为 multipart curl 示例，例如：

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/materials/101/parse" \
  -F "file=@./brief.txt;type=text/plain"
```

- 删除原 §4.5 parse-retry；后续小节顺延。
- 路由总览删 parse-retry 行。

- [ ] **Step 4: OpenAPI**

按 `docs/geo-generate/apifox/README.md` 重导，或手改：`/parse` 为 `multipart/form-data` + `file`；移除 parse-retry operation；`operations` 计数与文档 28 一致。

- [ ] **Step 5: `FEATURE_CHANGES.md` 置顶条目**

```markdown
## 2026-08-06 素材上传与解析解耦

### 变更摘要
- 创建素材接口不变（OSS confirm → pending，不自动解析）。
- `POST .../parse` 改为 multipart 字段 `file` 提交二进制；不再从 OSS 下载。
- 删除 `POST .../parse-retry`；失败重试与首次解析同一接口。
- 移除 `oss_download` 占位依赖。

### 影响范围
- 代码：`services/materials.py`、`api/materials.py`、`api/deps.py`；删除 `oss_download.py`
- 测试：`test_material_parse_api.py`、`test_material_api.py`；删除 `test_oss_download.py`
- 文档：本主题 SPEC/PLAN；执行器 SPEC；主 SPEC；API接口文档；OpenAPI；本文件

### 验证方式
- pytest geo_generate（含 multipart pending→ready、空文件 422、parse-retry 404）
- 局部目录检查；`git diff --check`
```

- [ ] **Step 6: 局部目录检查与 diff**

```bash
# 目录含 SPEC.md + PLAN.md；FEATURE_CHANGES 已同步；内部链接有效
git diff --check
rg -n "parse-retry|download_material_bytes|oss_download" \
  backend/app/geo_generate backend/tests/geo_generate docs/geo-generate \
  | rg -v "2026-08-06-素材上传与解析解耦|FEATURE_CHANGES|已删除|历史" || true
```

Expected: 实现路径无残留；历史变更记录中的旧描述可保留但须被本条目覆盖为当前事实。

---

## Verification

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate
git diff --check
```

- 创建 → `pending`；`/parse` + file → `ready` / `parse_failed`。
- 空文件 `422` 且不进入 `parsing`。
- `/parse-retry` 不存在。
- 文档接口数 28；OpenAPI 与之一致。

## Spec Coverage Checklist

| SPEC 要求 | Task |
| --- | --- |
| 创建接口不改 | 无代码任务；Task 4 文档澄清；Task 1 保留创建断言 |
| `/parse` multipart `file` | Task 1–3 |
| 弱校验 / 空文件 422 | Task 1、3 |
| 状态门禁与超时回收 | Task 1、2（沿用） |
| 删除 parse-retry | Task 1、3、4 |
| 删除 OSS 下载依赖 | Task 2、3、4 |
| 不自动归纳 / 无任务 | Task 1 断言 + 既有行为 |
| FEATURE_CHANGES / 联调文档 | Task 4 |

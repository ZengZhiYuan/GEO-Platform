# 生成文章工作台创作闭环 API 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: 使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 按任务逐条实现。步骤用 `- [ ]` 复选框跟踪。
> 日期：2026-08-08
> 关联：同目录 [SPEC.md](./SPEC.md)（契约真源）

**Goal:** 落地创作闭环剩余能力：候选与生成两个 API 骨架（未接入即受控失败），文章删除实装为纯数据库软删。

**Architecture:** 复用查询主题已有的 `schemas/articles.py` / `services/articles.py` / `api/articles.py` 与仓储 `soft_delete_article`；候选与生成骨架新建独立 router `api/article_generation.py`，删除路由并入既有 `api/articles.py`。骨架 service 在鉴权+Schema 校验通过后抛受控 `BusinessException(50342/50343, status_code=503)`，不写库、不调外部。

**Tech Stack:** FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest（SQLite）。所有 Python / pytest 使用 `backend/.venv` 显式可执行文件。

## Global Constraints

- API 前缀 `/api/geo-generate`，整组依赖 `require_api_auth`（既有 `build_router` 保证）。
- 统一 JSON 响应 `{"code":0,"message":"success","data":...}`；参数校验失败全局 `422`。
- Service 首步 `ensure_project_tenant_access(db, project_id)`；跨租户/跨项目/不存在统一 `40400`。
- 不向仓储传 `tenant_id`（与既有生成域一致）。
- 骨架失败码：候选 `50342`、生成 `50343`，均 `status_code=503`，无数据库副作用。
- 删除仅软删（`is_deleted=true` + `deleted_at`），**不调用 OSS**，不删品牌图片/分析/问题历史。
- DOCX 下载废弃：不新增路由、不实现、OpenAPI 不出现 download。
- 无 Alembic 迁移、无 `models.py` 改动、无 `frontend/` 改动、不改监测侧总文档。
- 依赖 `geo_generate → geo_monitoring` 允许（`ensure_project_tenant_access` / `stamp_updated_by`）。

---

## File Structure

| 文件 | 动作 | 责任 |
| --- | --- | --- |
| `backend/app/geo_generate/schemas/articles.py` | 修改 | 追加候选/生成/删除 Schema |
| `backend/app/geo_generate/services/articles.py` | 修改 | 追加 `get_publication_config_candidates`、`create_generated_articles`、`delete_article` |
| `backend/app/geo_generate/api/article_generation.py` | 新增 | 候选 POST + 生成 POST 骨架 router |
| `backend/app/geo_generate/api/articles.py` | 修改 | 追加 DELETE 路由 |
| `backend/app/geo_generate/api/__init__.py` | 修改 | 注册 `article_generation_router` |
| `backend/tests/geo_generate/test_article_closure_api.py` | 新增 | 候选/生成/删除契约与隔离测试 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 修改 | 落地后追加变更条目 |

不改动：`models.py`、`repositories/*`、`alembic/*`、`frontend/*`、监测侧两份总文档、`docs/geo-generate/API接口文档.md` / 总 OpenAPI。

---

## Task 1：候选/生成/删除 Schema

**Files:**
- Modify: `backend/app/geo_generate/schemas/articles.py`
- Test: `backend/tests/geo_generate/test_article_closure_api.py`

**Interfaces:**
- Produces（供 Task 2–4 使用）：
  - `ArticleConfigCandidatesRequest(optimization_analysis_id: int, optimization_issue_ids: list[int])`
  - `ArticleConfigCandidatesResult`、`PublicationSourceCandidate`、`PublicationPlatform`（已存在同名？否，新增）、`PublicationArticleType`
  - `ArticleCreateConfig(publication_source_id: str, article_type_code: str, image_ids: list[int])`
  - `ArticleCreateRequest(optimization_analysis_id: int, optimization_issue_ids: list[int], articles: list[ArticleCreateConfig])`
  - `ArticleCreatedItem(id: int, status: ArticleStatus, created_at: datetime)`、`ArticleCreateResult(items, total)`
  - `ArticleDeleted(article_id: int, deleted: bool)`

- [ ] **Step 1：写失败测试（Schema 校验行为）**

在新文件 `backend/tests/geo_generate/test_article_closure_api.py` 顶部加：

```python
"""生成文章工作台创作闭环 API（候选/生成骨架 + 删除）契约测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleCreateRequest,
)


def test_candidates_request_rejects_duplicate_issue_ids():
    with pytest.raises(ValidationError):
        ArticleConfigCandidatesRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101, 9101],
        )


def test_candidates_request_rejects_extra_field():
    with pytest.raises(ValidationError):
        ArticleConfigCandidatesRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101],
            prompt_text="不允许",
        )


def test_create_request_rejects_zero_articles():
    with pytest.raises(ValidationError):
        ArticleCreateRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101],
            articles=[],
        )


def test_create_request_rejects_more_than_five_articles():
    config = {
        "publication_source_id": "s",
        "article_type_code": "t",
        "image_ids": [],
    }
    with pytest.raises(ValidationError):
        ArticleCreateRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101],
            articles=[config] * 6,
        )
```

- [ ] **Step 2：运行确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v`
Expected: FAIL（`ImportError: cannot import name 'ArticleConfigCandidatesRequest'`）

- [ ] **Step 3：实现 Schema（追加到 `schemas/articles.py` 末尾）**

```python
def _validate_id_list(value: list[int], *, field: str) -> list[int]:
    if len(value) != len(set(value)):
        raise ValueError(f"{field} 不得重复")
    if any(v <= 0 for v in value):
        raise ValueError(f"{field} 必须为正整数")
    return value


class ArticleConfigCandidatesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    optimization_analysis_id: int = Field(gt=0)
    optimization_issue_ids: list[int] = Field(min_length=1, max_length=5)

    @field_validator("optimization_issue_ids")
    @classmethod
    def _check_issue_ids(cls, value: list[int]) -> list[int]:
        return _validate_id_list(value, field="optimization_issue_ids")


class PublicationPlatformCandidate(BaseModel):
    platform_code: str
    platform_name: str


class PublicationArticleType(BaseModel):
    article_type_code: str
    article_type_name: str


class PublicationSourceCandidate(BaseModel):
    source_id: str
    source_name: str
    source_category_code: str
    source_category_name: str
    adapted_platforms: list[PublicationPlatformCandidate]
    article_types: list[PublicationArticleType]


class ArticleConfigCandidatesResult(BaseModel):
    optimization_analysis_id: int
    optimization_issue_ids: list[int]
    publication_sources: list[PublicationSourceCandidate]


class ArticleCreateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publication_source_id: str = Field(min_length=1)
    article_type_code: str = Field(min_length=1)
    image_ids: list[int] = Field(default_factory=list)

    @field_validator("publication_source_id", "article_type_code", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("image_ids")
    @classmethod
    def _check_image_ids(cls, value: list[int]) -> list[int]:
        return _validate_id_list(value, field="image_ids")


class ArticleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    optimization_analysis_id: int = Field(gt=0)
    optimization_issue_ids: list[int] = Field(min_length=1, max_length=5)
    articles: list[ArticleCreateConfig] = Field(min_length=1, max_length=5)

    @field_validator("optimization_issue_ids")
    @classmethod
    def _check_issue_ids(cls, value: list[int]) -> list[int]:
        return _validate_id_list(value, field="optimization_issue_ids")


class ArticleCreatedItem(BaseModel):
    id: int
    status: ArticleStatus
    created_at: datetime


class ArticleCreateResult(BaseModel):
    items: list[ArticleCreatedItem]
    total: int


class ArticleDeleted(BaseModel):
    article_id: int
    deleted: bool
```

> 说明：`image_ids` 为空数组时 `_validate_id_list` 直接通过（长度/去重/正整数对空列表均成立）。`PublicationPlatformCandidate` 避免与既有 `OptimizationPlatform` 混用。

- [ ] **Step 4：运行确认通过**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v`
Expected: 4 passed

- [ ] **Step 5：提交**

```bash
git add backend/app/geo_generate/schemas/articles.py backend/tests/geo_generate/test_article_closure_api.py
git commit -m "feat(geo-generate): 新增创作闭环候选/生成/删除 Schema"
```

---

## Task 2：候选接口骨架（#5 → 50342）

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`
- Create: `backend/app/geo_generate/api/article_generation.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Test: `backend/tests/geo_generate/test_article_closure_api.py`

**Interfaces:**
- Consumes：`ArticleConfigCandidatesRequest`（Task 1）、`ensure_project_tenant_access`（既有）
- Produces：
  - `articles.get_publication_config_candidates(db, *, project_id: int, payload: ArticleConfigCandidatesRequest) -> ArticleConfigCandidatesResult`（本期恒抛 `50342`）
  - router 变量 `article_generation.router`（后续 Task 3 复用同文件）

- [ ] **Step 1：写失败测试**

追加到 `test_article_closure_api.py`：

```python
from app.core.timezone import now_store
from app.geo_generate.models import GenerateArticle
from app.geo_generate.repositories import articles as article_repo


def _candidates_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/article-config-candidates"


def test_candidates_skeleton_returns_50342(client, target_brand):
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={"optimization_analysis_id": 9001, "optimization_issue_ids": [9101]},
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == 50342


def test_candidates_invalid_schema_returns_422(client, target_brand):
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={"optimization_analysis_id": 9001, "optimization_issue_ids": []},
    )
    assert resp.status_code == 200
    assert resp.json()["code"] == 422


def test_candidates_cross_tenant_returns_40400(tenant_b_client, tenant_a_resources):
    project_id = tenant_a_resources["project_id"]
    resp = tenant_b_client.post(
        _candidates_url(project_id),
        json={"optimization_analysis_id": 9001, "optimization_issue_ids": [9101]},
    )
    assert resp.json()["code"] == 40400
```

> 确认 `tenant_a_resources` 返回含 `project_id` 键；若键名不同（如返回对象），改用 `tenant_a_resources.project.id` 等实际字段。实现前先读 `conftest.py:276` 的返回结构。

- [ ] **Step 2：运行确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k candidates`
Expected: FAIL（404 或路由不存在）

- [ ] **Step 3：实现 service（追加到 `services/articles.py`）**

先在导入区补：

```python
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleConfigCandidatesResult,
    ArticleCreateRequest,
    ArticleCreateResult,
    ArticleDeleted,
    OptimizationPlatform,
)
```

追加函数：

```python
def get_publication_config_candidates(
    db: Session,
    *,
    project_id: int,
    payload: ArticleConfigCandidatesRequest,
) -> ArticleConfigCandidatesResult:
    ensure_project_tenant_access(db, project_id)
    # get_publication_config_candidates_todo：候选事实源未接入，写库前受控失败
    raise BusinessException(
        message="发布配置候选能力未接入",
        code=50342,
        status_code=503,
    )
```

- [ ] **Step 4：实现 router `api/article_generation.py`**

```python
"""生成文章工作台创作闭环：发布配置候选与批量生成骨架 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.articles import ArticleConfigCandidatesRequest
from app.geo_generate.services import articles as article_service

router = APIRouter()


@router.post(
    "/projects/{project_id}/article-config-candidates",
    summary="获取发布配置候选（骨架，未接入返回 50342）",
)
def get_article_config_candidates(
    body: ArticleConfigCandidatesRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = article_service.get_publication_config_candidates(
        db, project_id=project_id, payload=body
    )
    return success(result.model_dump(mode="json"))
```

- [ ] **Step 5：注册 router（`api/__init__.py`）**

导入区加：

```python
from app.geo_generate.api.article_generation import router as article_generation_router
```

`_SUB_ROUTERS` 追加 `article_generation_router`：

```python
    optimization_issues_router,
    articles_router,
    article_generation_router,
)
```

- [ ] **Step 6：运行确认通过**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k candidates`
Expected: 3 passed

- [ ] **Step 7：提交**

```bash
git add backend/app/geo_generate/services/articles.py backend/app/geo_generate/api/article_generation.py backend/app/geo_generate/api/__init__.py backend/tests/geo_generate/test_article_closure_api.py
git commit -m "feat(geo-generate): 发布配置候选接口骨架返回 50342"
```

---

## Task 3：生成文章接口骨架（#6 → 50343）

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/api/article_generation.py`
- Test: `backend/tests/geo_generate/test_article_closure_api.py`

**Interfaces:**
- Consumes：`ArticleCreateRequest`（Task 1）
- Produces：`articles.create_generated_articles(db, *, project_id: int, payload: ArticleCreateRequest) -> ArticleCreateResult`（本期恒抛 `50343`）；路由 `POST /projects/{project_id}/generate-articles`

- [ ] **Step 1：写失败测试**

追加：

```python
def _generate_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/generate-articles"


def _valid_generate_body() -> dict:
    return {
        "optimization_analysis_id": 9001,
        "optimization_issue_ids": [9101],
        "articles": [
            {
                "publication_source_id": "official-website",
                "article_type_code": "brand_recommendation",
                "image_ids": [],
            }
        ],
    }


def test_generate_skeleton_returns_50343_and_writes_no_article(client, target_brand, db):
    before = db.query(GenerateArticle).count()
    resp = client.post(_generate_url(target_brand.project_id), json=_valid_generate_body())
    assert resp.status_code == 503
    assert resp.json()["code"] == 50343
    assert db.query(GenerateArticle).count() == before


def test_generate_invalid_schema_returns_422(client, target_brand):
    body = _valid_generate_body()
    body["articles"] = []
    resp = client.post(_generate_url(target_brand.project_id), json=body)
    assert resp.json()["code"] == 422


def test_generate_cross_tenant_returns_40400(tenant_b_client, tenant_a_resources):
    resp = tenant_b_client.post(
        _generate_url(tenant_a_resources["project_id"]), json=_valid_generate_body()
    )
    assert resp.json()["code"] == 40400
```

- [ ] **Step 2：运行确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k generate`
Expected: FAIL（404）

- [ ] **Step 3：实现 service（追加到 `services/articles.py`）**

```python
def create_generated_articles(
    db: Session,
    *,
    project_id: int,
    payload: ArticleCreateRequest,
) -> ArticleCreateResult:
    ensure_project_tenant_access(db, project_id)
    # validate_publication_config_todo / dispatch_article_generation_todo：写库前受控失败，零文章
    raise BusinessException(
        message="文章生成创建能力未接入",
        code=50343,
        status_code=503,
    )
```

- [ ] **Step 4：实现 router（追加到 `api/article_generation.py`）**

导入区改为：

```python
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleCreateRequest,
)
```

追加路由：

```python
@router.post(
    "/projects/{project_id}/generate-articles",
    summary="批量生成文章（骨架，未接入返回 50343）",
)
def create_generated_articles(
    body: ArticleCreateRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = article_service.create_generated_articles(
        db, project_id=project_id, payload=body
    )
    return success(result.model_dump(mode="json"))
```

- [ ] **Step 5：运行确认通过**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k generate`
Expected: 3 passed

- [ ] **Step 6：提交**

```bash
git add backend/app/geo_generate/services/articles.py backend/app/geo_generate/api/article_generation.py backend/tests/geo_generate/test_article_closure_api.py
git commit -m "feat(geo-generate): 生成文章接口骨架返回 50343"
```

---

## Task 4：删除文章软删实装（#8）

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/api/articles.py`
- Test: `backend/tests/geo_generate/test_article_closure_api.py`

**Interfaces:**
- Consumes：`ArticleDeleted`（Task 1）、`article_repo.soft_delete_article` / `get_by_id`（既有）、`stamp_updated_by`（既有）
- Produces：`articles.delete_article(db, *, project_id: int, article_id: int) -> GenerateArticle`；路由 `DELETE /projects/{project_id}/articles/{article_id}`

- [ ] **Step 1：写失败测试**

追加（含本地建文章 helper）：

```python
def _seed_article(db, *, project_id: int, target_brand_id: int, status: str) -> GenerateArticle:
    return article_repo.create_article(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        optimization_analysis_id=9001,
        optimization_issue_ids=[9101],
        optimization_snapshot={"analysis": {"id": 9001}, "issues": []},
        publication_source={"id": "src-1", "name": "示例信源"},
        adapted_platform=[{"platform_code": "deepseek", "platform_name": "DeepSeek"}],
        article_type={"code": "guide", "name": "攻略"},
        image=[],
        status=status,
        title="标题" if status == "completed" else None,
        content_markdown="正文" if status == "completed" else None,
        tenant_id=100,
    )


def _article_url(project_id: int, article_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/articles/{article_id}"


@pytest.mark.parametrize("status", ["pending", "generating", "completed", "failed"])
def test_delete_any_status_soft_deletes(client, target_brand, db, status):
    row = _seed_article(
        db, project_id=target_brand.project_id, target_brand_id=target_brand.id, status=status
    )
    db.commit()
    resp = client.delete(_article_url(target_brand.project_id, row.id))
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data == {"article_id": row.id, "deleted": True}
    db.refresh(row)
    assert row.is_deleted is True
    assert row.deleted_at is not None


def test_delete_then_invisible_and_repeat_returns_40400(client, target_brand, db):
    row = _seed_article(
        db, project_id=target_brand.project_id, target_brand_id=target_brand.id, status="completed"
    )
    db.commit()
    article_id = row.id
    first = client.delete(_article_url(target_brand.project_id, article_id))
    assert first.json()["data"]["deleted"] is True
    # 详情不可见
    detail = client.get(_article_url(target_brand.project_id, article_id))
    assert detail.json()["code"] == 40400
    # 重复删除
    second = client.delete(_article_url(target_brand.project_id, article_id))
    assert second.json()["code"] == 40400


def test_delete_cross_tenant_returns_40400(tenant_b_client, tenant_a_resources):
    resp = tenant_b_client.delete(
        _article_url(tenant_a_resources["project_id"], 999999)
    )
    assert resp.json()["code"] == 40400
```

- [ ] **Step 2：运行确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k delete`
Expected: FAIL（405 Method Not Allowed 或路由不存在）

- [ ] **Step 3：实现 service（追加到 `services/articles.py`）**

```python
def delete_article(
    db: Session,
    *,
    project_id: int,
    article_id: int,
) -> GenerateArticle:
    ensure_project_tenant_access(db, project_id)
    row = article_repo.get_by_id(db, article_id, project_id=project_id)
    if row is None:
        raise BusinessException(message="文章不存在", code=40400)
    # delete_article_todo 已决议：仅数据库软删，不联动 OSS
    stamp_updated_by(row)
    article_repo.soft_delete_article(db, row)
    db.commit()
    return row
```

- [ ] **Step 4：实现 router（追加到 `api/articles.py`）**

导入区补 `ArticleDeleted`：

```python
from app.geo_generate.schemas.articles import (
    ArticleContentUpdate,
    ArticleDeleted,
    ArticleDetail,
    ArticleListItem,
    ArticleStatus,
)
```

追加路由：

```python
@router.delete(
    "/projects/{project_id}/articles/{article_id}",
    summary="删除文章（软删，任意状态）",
)
def delete_article(
    project_id: int = Path(..., ge=1),
    article_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = article_service.delete_article(
        db, project_id=project_id, article_id=article_id
    )
    return success(ArticleDeleted(article_id=row.id, deleted=True).model_dump(mode="json"))
```

- [ ] **Step 5：运行确认通过**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k delete`
Expected: 6 passed（4 参数化状态 + 2）

- [ ] **Step 6：提交**

```bash
git add backend/app/geo_generate/services/articles.py backend/app/geo_generate/api/articles.py backend/tests/geo_generate/test_article_closure_api.py
git commit -m "feat(geo-generate): 文章删除接口软删实装"
```

---

## Task 5：契约回归与文档同步

**Files:**
- Test: 复用 `backend/tests/geo_generate/test_api_contract.py`（若存在鉴权/挂载断言）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

- [ ] **Step 1：跑生成域全量回归**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`
Expected: 全绿；既有 `test_article_api.py` 4 接口不受影响。

- [ ] **Step 2：确认 OpenAPI 不含 download，含新增三接口**

```bash
backend/.venv/bin/python -c "from app.main import app; ps=[r.path for r in app.routes]; assert not any('download' in p for p in ps), 'download 不应存在'; assert any(p.endswith('/generate-articles') for p in ps); assert any(p.endswith('/article-config-candidates') for p in ps); print('routes ok')"
```

Expected: 打印 `routes ok`

- [ ] **Step 3：追加 FEATURE_CHANGES 变更条目**

在 `docs/geo-generate/FEATURE_CHANGES.md` 顶部（最新在上）追加：

```markdown
## 2026-08-08 生成文章工作台创作闭环 API 落地（骨架 + 软删）

### 变更摘要

新增 `POST .../article-config-candidates`（骨架，未接入 → `50342`）、`POST .../generate-articles`（骨架，未接入 → `50343`，零文章）、`DELETE .../articles/{article_id}`（数据库软删，不调 OSS）。原 DOCX 下载接口废弃，不注册路由。

### 影响范围

- 代码：`geo_generate/schemas/articles.py`、`services/articles.py`、`api/article_generation.py`（新增）、`api/articles.py`、`api/__init__.py`
- 测试：`test_article_closure_api.py`（新增）
- 文档：`生成文章工作台/2026-08-08-生成文章工作台创作闭环API/`（SPEC/PLAN）；本文件
- 迁移 / 前端：无

### 验证方式

​```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_closure_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
​```
```

> 上方代码块内 ​``` 为占位反引号，落地时替换为普通三反引号。

- [ ] **Step 4：局部检查并提交**

```bash
git diff --check
git add docs/geo-generate/FEATURE_CHANGES.md
git commit -m "docs(geo-generate): 记录创作闭环骨架与删除接口落地"
```

---

## 验证命令

```bash
# 专项
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_closure_api.py
# 生成域回归
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

后台执行单测设置最大超时 60s。

## 完成标准

- 候选/生成骨架在鉴权+Schema 通过后分别返回 `50342` / `50343`，无数据库副作用；生成路径为 `/generate-articles`。
- 删除任意状态文章软删成功，删除后不可见、重复删除 `40400`、跨租户 `40400`、不调用 OSS。
- OpenAPI / 路由无 download；既有 4 查询/编辑接口行为不变。
- `FEATURE_CHANGES.md` 已同步；`git diff --check` 无异常、无敏感信息或乱码。
- 无 Alembic 迁移、无 `models.py` / `repositories/*` / `frontend/*` 改动。

## 自检结论（对照 SPEC）

- SPEC §2.1 三接口 → Task 2/3/4 全覆盖；§2.2 废弃 download → Task 5 Step 2 断言。
- §10 错误码 `40400/422/50342/50343` → 各任务测试覆盖；未用码不引入。
- §8.2 删除流程（校验→审计戳→软删→commit，无 OSS）→ Task 4 service 逐条对应。
- 类型一致性：`ArticleConfigCandidatesRequest` / `ArticleCreateRequest` / `ArticleDeleted` 在 Task 1 定义，Task 2–4 引用签名一致。
- 执行前须核对 `conftest.py:276` `tenant_a_resources` 返回结构（`project_id` 键名），若不同则调整测试取值。

## 风险

| 风险 | 处理 |
| --- | --- |
| `tenant_a_resources` 返回结构与测试假设不符 | Task 2 Step 1 已标注，实现前先读 conftest 确认键名 |
| 路由注册顺序 | 新增均为静态前缀（`article-config-candidates` / `generate-articles`）与 `articles/{article_id}`，无 `{id}` 抢占 |
| 真实逻辑接入后错误码扩展（`40946/40947` 等） | 属后续填充主题，本期 SPEC §10 已注明届时修订，不预埋 |

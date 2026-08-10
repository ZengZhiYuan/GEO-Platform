# 发布配置候选骨架接入 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: 使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 按任务逐条实现。步骤用 `- [ ]` 复选框跟踪。
> 日期：2026-08-10
> 关联：同目录 [SPEC.md](./SPEC.md)（契约真源）

**Goal:** 将 `POST .../article-config-candidates` 从恒返回 `50342` 填充为：按所选优化问题的待优化 AI 平台过滤最新骨架分析 succeeded guides，投影为发布信源 + 文章类型候选。

**Architecture:** 在 `repositories/skeleton.py` 增加只读查询；新建 `services/publication_candidates.py` 做分析/问题校验、平台交集与 Schema 投影；`services/articles.get_publication_config_candidates` 改为薄委托。不新增表、不改骨架流水线、不实装 API #6。

**Tech Stack:** FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest（SQLite）。所有 Python / pytest 使用 `backend/.venv/bin/python`。

## Global Constraints

- API 前缀 `/api/geo-generate`；`ensure_project_tenant_access`；跨租户/不存在统一 `40400`。
- 不向仓储传 `tenant_id`。
- 只读投影：不写库、不调 LLM、不触网。
- 错误码：`40946`（分析非 succeeded）、`50346`（无可用骨架 run）；API #5 不再返回 `50342`。
- API #6 保持 `50343`。
- 无 Alembic、无 `frontend/`、不改监测侧总文档。
- Red-Green TDD；声称完成前跑与改动匹配的 pytest。

---

## File Structure

| 文件 | 动作 | 责任 |
| --- | --- | --- |
| `backend/app/geo_generate/repositories/skeleton.py` | 修改 | `get_latest_usable_run` / `list_succeeded_guides` |
| `backend/app/geo_generate/services/publication_candidates.py` | 新增 | 校验 + 投影核心 |
| `backend/app/geo_generate/services/articles.py` | 修改 | `get_publication_config_candidates` 委托 |
| `backend/app/geo_generate/api/article_generation.py` | 修改 | summary 文案 |
| `backend/tests/geo_generate/skeleton/test_skeleton_repository.py` | 修改 | 只读查询测试 |
| `backend/tests/geo_generate/test_publication_candidates.py` | 新增 | 投影单测 |
| `backend/tests/geo_generate/test_article_closure_api.py` | 修改 | 候选 API 契约：去掉恒 50342，补成功/错误场景 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 修改 | 变更记录 |
| `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md` | 修改 | #5 行为与 TODO/错误码交叉修订 |
| 本目录 `SPEC.md` / `PLAN.md` | 已有 | 契约与计划真源 |

---

## Task 1：骨架只读仓储

**Files:**
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`

**Interfaces:**
- Produces:
  - `get_latest_usable_run(db, *, project_id: int) -> SkeletonAnalysisRun | None`
  - `list_succeeded_guides(db, *, project_id: int, run_id: int) -> list[SkeletonArticleGuide]`

- [ ] **Step 1：写失败测试**

在 `test_skeleton_repository.py` 追加（按文件既有 fixture 风格调整导入；若无 `pending_skeleton_run` 等，用最小 insert）：

```python
from datetime import timedelta

from app.core.timezone import now_store
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonArticleGuide
from app.geo_generate.repositories import skeleton as skeleton_repo


def test_get_latest_usable_run_prefers_newest_completed(db):
    now = now_store()
    older = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="succeeded",
        window_start=now - timedelta(days=60),
        window_end=now - timedelta(days=30),
        top_n=30,
        completed_at=now - timedelta(days=1),
    )
    newer = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="partial_success",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    failed = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="failed",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now + timedelta(seconds=1),
    )
    db.add_all([older, newer, failed])
    db.flush()

    got = skeleton_repo.get_latest_usable_run(db, project_id=1)
    assert got is not None
    assert got.id == newer.id


def test_list_succeeded_guides_excludes_skipped(db):
    now = now_store()
    run = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="succeeded",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    db.add(run)
    db.flush()
    db.add_all(
        [
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=1,
                tenant_id=1,
                normalized_domain="a.example",
                site_name="A",
                article_type_code="form_howto",
                article_type_name="攻略类",
                status="succeeded",
                citation_count=3,
            ),
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=1,
                tenant_id=1,
                normalized_domain="a.example",
                site_name="A",
                article_type_code="form_news",
                article_type_name="资讯报道类",
                status="skipped",
                skip_reason="all_fetch_failed",
                citation_count=9,
            ),
        ]
    )
    db.flush()

    rows = skeleton_repo.list_succeeded_guides(db, project_id=1, run_id=run.id)
    assert [r.article_type_code for r in rows] == ["form_howto"]
```

- [ ] **Step 2：运行确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_repository.py -v -k "latest_usable or succeeded_guides"`

Expected: FAIL（`AttributeError` / 函数不存在）。

- [ ] **Step 3：最小实现**

在 `repositories/skeleton.py` 追加：

```python
from sqlalchemy import select

def get_latest_usable_run(
    db: Session,
    *,
    project_id: int,
) -> SkeletonAnalysisRun | None:
    stmt = (
        select(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.project_id == project_id,
            SkeletonAnalysisRun.status.in_(("succeeded", "partial_success")),
            SkeletonAnalysisRun.completed_at.is_not(None),
        )
        .order_by(
            SkeletonAnalysisRun.completed_at.desc(),
            SkeletonAnalysisRun.id.desc(),
        )
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def list_succeeded_guides(
    db: Session,
    *,
    project_id: int,
    run_id: int,
) -> list[SkeletonArticleGuide]:
    stmt = (
        select(SkeletonArticleGuide)
        .where(
            SkeletonArticleGuide.project_id == project_id,
            SkeletonArticleGuide.run_id == run_id,
            SkeletonArticleGuide.status == "succeeded",
        )
        .order_by(
            SkeletonArticleGuide.citation_count.desc(),
            SkeletonArticleGuide.normalized_domain.asc(),
            SkeletonArticleGuide.article_type_code.asc(),
        )
    )
    return list(db.execute(stmt).scalars().all())
```

注意：若 `SkeletonAnalysisRun` / `SkeletonArticleGuide` 构造需要更多非空字段，以 `models.py` 与既有测试 fixture 为准补齐，不得放宽 CHECK。

- [ ] **Step 4：运行确认通过**

Run: 同 Step 2  
Expected: PASS

- [ ] **Step 5：提交（仅用户授权后）**

```bash
git add backend/app/geo_generate/repositories/skeleton.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): 骨架仓储支持候选只读查询

EOF
)"
```

---

## Task 2：投影服务（单测）

**Files:**
- Create: `backend/app/geo_generate/services/publication_candidates.py`
- Create: `backend/tests/geo_generate/test_publication_candidates.py`
- Modify: `backend/app/geo_generate/services/articles.py`（本 Task 可先实现 `build_publication_config_candidates`，委托放到 Task 3）

**Interfaces:**
- Consumes: Task 1 仓储函数；`optimization_analyses.get_by_id`；`optimization_issues.list_by_ids`；`articles._derive_optimization_platforms`（可同模块内联复制派生逻辑以免循环导入——**优先**把平台派生抽成 `publication_candidates` 内私有函数，与 `_derive_optimization_platforms` 语义一致：`needs_optimization is True`）
- Produces:
  - `build_publication_config_candidates(db, *, project_id: int, payload: ArticleConfigCandidatesRequest) -> ArticleConfigCandidatesResult`

- [ ] **Step 1：写失败测试**

```python
"""发布配置候选：骨架 guide 投影。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.models import (
    OptimizationAnalysis,
    OptimizationIssue,
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
)
from app.geo_generate.schemas.articles import ArticleConfigCandidatesRequest
from app.geo_generate.services.publication_candidates import (
    build_publication_config_candidates,
)


def _seed_analysis_with_issue(db, *, project_id: int, tenant_id: int, platforms: list[dict]):
    now = now_store()
    analysis = OptimizationAnalysis(
        project_id=project_id,
        tenant_id=tenant_id,
        target_brand_id=1,
        period_start=now - timedelta(days=7),
        period_end=now,
        monitor_run_ids=[],
        status="succeeded",
        completed_at=now,
    )
    db.add(analysis)
    db.flush()
    issue = OptimizationIssue(
        analysis_id=analysis.id,
        project_id=project_id,
        tenant_id=tenant_id,
        prompt_id=1,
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


def test_build_candidates_filters_by_platform_intersection(db, target_brand):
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
    now = now_store()
    run = SkeletonAnalysisRun(
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        status="succeeded",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    db.add(run)
    db.flush()
    db.add_all(
        [
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=target_brand.project_id,
                tenant_id=target_brand.tenant_id,
                normalized_domain="keep.example",
                site_name="Keep",
                article_type_code="form_howto",
                article_type_name="攻略类",
                status="succeeded",
                citation_count=5,
                ai_platform_counts={"deepseek": 2, "doubao": 1},
            ),
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=target_brand.project_id,
                tenant_id=target_brand.tenant_id,
                normalized_domain="drop.example",
                site_name="Drop",
                article_type_code="form_news",
                article_type_name="资讯报道类",
                status="succeeded",
                citation_count=9,
                ai_platform_counts={"doubao": 3},
            ),
        ]
    )
    db.flush()

    result = build_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue.id],
        ),
    )
    assert [s.source_id for s in result.publication_sources] == ["keep.example"]
    src = result.publication_sources[0]
    assert src.source_category_code == "cited_web"
    assert [p.platform_code for p in src.adapted_platforms] == ["deepseek"]
    assert [t.article_type_code for t in src.article_types] == ["form_howto"]


def test_build_candidates_missing_skeleton_run_returns_50346(db, target_brand):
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
    with pytest.raises(BusinessException) as exc:
        build_publication_config_candidates(
            db,
            project_id=target_brand.project_id,
            payload=ArticleConfigCandidatesRequest(
                optimization_analysis_id=analysis.id,
                optimization_issue_ids=[issue.id],
            ),
        )
    assert exc.value.code == 50346
```

若 `target_brand` fixture 字段名不同，按 `backend/tests/geo_generate/conftest.py` 实际属性改写。`OptimizationAnalysis` / `OptimizationIssue` 必填字段以 models 为准补齐。

- [ ] **Step 2：运行确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_publication_candidates.py -v`  
Expected: FAIL（模块不存在）。

- [ ] **Step 3：实现 `publication_candidates.py`**

要点（完整代码以 SPEC §5.3 为准实现，不得省略校验）：

```python
"""发布配置候选：从骨架 succeeded guides 投影。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.repositories import optimization_analyses as analysis_repo
from app.geo_generate.repositories import optimization_issues as issue_repo
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleConfigCandidatesResult,
    PublicationArticleType,
    PublicationPlatformCandidate,
    PublicationSourceCandidate,
)

_SOURCE_CATEGORY_CODE = "cited_web"
_SOURCE_CATEGORY_NAME = "被引网页信源"


def build_publication_config_candidates(
    db: Session,
    *,
    project_id: int,
    payload: ArticleConfigCandidatesRequest,
) -> ArticleConfigCandidatesResult:
    analysis = analysis_repo.get_by_id(
        db, payload.optimization_analysis_id, project_id=project_id
    )
    if analysis is None:
        raise BusinessException(message="资源不存在", code=40400)
    if analysis.status != "succeeded":
        raise BusinessException(
            message="优化分析批次不可用",
            code=40946,
            status_code=409,
        )

    issues = issue_repo.list_by_ids(
        db, project_id=project_id, issue_ids=list(payload.optimization_issue_ids)
    )
    if len(issues) != len(set(payload.optimization_issue_ids)):
        raise BusinessException(message="资源不存在", code=40400)
    if any(issue.analysis_id != analysis.id for issue in issues):
        raise BusinessException(message="资源不存在", code=40400)

    need_platforms, platform_names = _merge_need_platforms(issues)
    run = skeleton_repo.get_latest_usable_run(db, project_id=project_id)
    if run is None:
        raise BusinessException(
            message="暂无可用的信源骨架分析结果",
            code=50346,
            status_code=503,
        )

    guides = skeleton_repo.list_succeeded_guides(
        db, project_id=project_id, run_id=run.id
    )
    sources = _project_sources(guides, need_platforms, platform_names)
    return ArticleConfigCandidatesResult(
        optimization_analysis_id=payload.optimization_analysis_id,
        optimization_issue_ids=list(payload.optimization_issue_ids),
        publication_sources=sources,
    )


def _merge_need_platforms(issues: list[Any]) -> tuple[set[str], dict[str, str]]:
    codes: set[str] = set()
    names: dict[str, str] = {}
    for issue in issues:
        for item in issue.platform_results or []:
            if not isinstance(item, dict) or item.get("needs_optimization") is not True:
                continue
            code = item.get("platform_code")
            name = item.get("platform_name")
            if not isinstance(code, str):
                continue
            codes.add(code)
            if isinstance(name, str) and name:
                names[code] = name
    return codes, names


def _project_sources(
    guides: list[Any],
    need_platforms: set[str],
    platform_names: dict[str, str],
) -> list[PublicationSourceCandidate]:
    if not need_platforms:
        return []

    grouped: dict[str, list[Any]] = defaultdict(list)
    for guide in guides:
        counts = guide.ai_platform_counts or {}
        if not isinstance(counts, dict):
            continue
        if not (set(counts) & need_platforms):
            continue
        grouped[guide.normalized_domain].append(guide)

    result: list[PublicationSourceCandidate] = []
    for domain, rows in grouped.items():
        site_name = next((r.site_name for r in rows if r.site_name), None) or domain
        total_citations = sum(int(r.citation_count or 0) for r in rows)
        adapted_codes = sorted(
            {
                code
                for r in rows
                for code, count in (r.ai_platform_counts or {}).items()
                if code in need_platforms and int(count or 0) > 0
            }
        )
        # 类型：按 citation_count 降序去重
        type_best: dict[str, Any] = {}
        for r in rows:
            prev = type_best.get(r.article_type_code)
            if prev is None or int(r.citation_count or 0) > int(prev.citation_count or 0):
                type_best[r.article_type_code] = r
        article_types = [
            PublicationArticleType(
                article_type_code=code,
                article_type_name=row.article_type_name,
            )
            for code, row in sorted(
                type_best.items(),
                key=lambda item: (-int(item[1].citation_count or 0), item[0]),
            )
        ]
        result.append(
            (
                total_citations,
                domain,
                PublicationSourceCandidate(
                    source_id=domain,
                    source_name=site_name,
                    source_category_code=_SOURCE_CATEGORY_CODE,
                    source_category_name=_SOURCE_CATEGORY_NAME,
                    adapted_platforms=[
                        PublicationPlatformCandidate(
                            platform_code=code,
                            platform_name=platform_names.get(code, code),
                        )
                        for code in adapted_codes
                    ],
                    article_types=article_types,
                ),
            )
        )

    result.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in result]
```

- [ ] **Step 4：补测并跑通**

追加至少：`analysis status!=succeeded → 40946`；`issue 不属于分析 → 40400`；`交集为空 → publication_sources=[]`。

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_publication_candidates.py -v`  
Expected: PASS

- [ ] **Step 5：提交（仅用户授权后）**

```bash
git add backend/app/geo_generate/services/publication_candidates.py \
  backend/tests/geo_generate/test_publication_candidates.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): 骨架结果投影为发布配置候选

EOF
)"
```

---

## Task 3：接入 API 服务与契约测试

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/api/article_generation.py`
- Modify: `backend/tests/geo_generate/test_article_closure_api.py`

**Interfaces:**
- Consumes: `build_publication_config_candidates`
- Produces: HTTP 成功/错误行为符合 SPEC §5 / §7

- [ ] **Step 1：改失败测试**

删除或改写 `test_candidates_skeleton_returns_50342`：

```python
def test_candidates_without_skeleton_run_returns_50346(
    client, target_brand, db
):
    # 种子 succeeded analysis + issue（needs_optimization 平台），不建骨架 run
    ...
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
        },
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == 50346


def test_candidates_success_projects_skeleton_guides(client, target_brand, db):
    # 种子 analysis/issue + usable run + succeeded/skipped guides
    ...
    resp = client.post(...)
    body = resp.json()
    assert body["code"] == 0
    sources = body["data"]["publication_sources"]
    assert sources[0]["source_id"] == "keep.example"
    assert sources[0]["source_category_code"] == "cited_web"
    assert "form_news" not in {
        t["article_type_code"] for t in sources[0]["article_types"]
    }  # skipped 不可见
```

保留跨租户 `40400` 与 Schema `422` 用例。生成接口用例不变。

- [ ] **Step 2：运行确认旧实现失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_closure_api.py -v -k candidates`  
Expected: 新成功用例 FAIL 或仍拿到 `50342`。

- [ ] **Step 3：接线**

`articles.py`：

```python
from app.geo_generate.services.publication_candidates import (
    build_publication_config_candidates,
)

def get_publication_config_candidates(
    db: Session,
    *,
    project_id: int,
    payload: ArticleConfigCandidatesRequest,
) -> ArticleConfigCandidatesResult:
    ensure_project_tenant_access(db, project_id)
    return build_publication_config_candidates(
        db, project_id=project_id, payload=payload
    )
```

`article_generation.py` summary 改为：`获取发布配置候选（骨架分析结果投影）`。

- [ ] **Step 4：运行确认通过**

Run:

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  -v
```

Expected: PASS；生成用例仍为 `50343`。

- [ ] **Step 5：提交（仅用户授权后）**

```bash
git add backend/app/geo_generate/services/articles.py \
  backend/app/geo_generate/api/article_generation.py \
  backend/tests/geo_generate/test_article_closure_api.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): 接入 article-config-candidates 骨架投影

EOF
)"
```

---

## Task 4：文档收口

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md`
- 可选：重新导出 `docs/geo-generate/apifox/geo-generate.openapi.json`（若 summary/行为描述需同步；无字段变更时可只改 export 后的 summary）

- [ ] **Step 1：FEATURE_CHANGES 顶部追加**

```markdown
## 2026-08-10 发布配置候选接入骨架分析

### 变更摘要

`POST .../article-config-candidates` 改为只读投影最新可用骨架分析的 succeeded guides：按所选优化问题待优化 AI 平台过滤信源，信源下返回文章类型；`source_id` 使用 `normalized_domain`，分类固定 `cited_web`。无可用骨架 run 返回 `50346`；分析非成功返回 `40946`。不再对候选接口返回 `50342`。文章生成接口仍为 `50343`。

### 影响范围

- 代码：`services/publication_candidates.py`、`services/articles.py`、`repositories/skeleton.py`、`api/article_generation.py`
- 测试：`test_publication_candidates.py`、`test_article_closure_api.py`、骨架仓储测试
- 文档：本主题 SPEC/PLAN；创作闭环 SPEC 交叉修订；本文件
- 迁移 / 前端：无

### 验证方式

\`\`\`bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
\`\`\`
```

- [ ] **Step 2：修订创作闭环 SPEC**

- §2.1 #5 行为改为「真实投影骨架结果」。
- §4 TODO：`get_publication_config_candidates_todo` / `resolve_article_type_for_source_todo` 标记为已由 `2026-08-10-发布配置候选骨架接入` 勾销。
- §5.3 流程改为指向新主题 SPEC。
- §错误码：删除「#5 恒 50342」；增加 `40946` / `50346`；注明 `50342` 不再用于候选接口。

- [ ] **Step 3：局部目录检查**

确认：

- 目录名 `2026-08-10-发布配置候选骨架接入`
- `SPEC.md` / `PLAN.md` 齐全
- `FEATURE_CHANGES.md` 已追加
- 内部相对链接可解析
- `git diff --check` 无错误

- [ ] **Step 4：提交（仅用户授权后）**

```bash
git add docs/geo-generate/FEATURE_CHANGES.md \
  "docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md" \
  "docs/geo-generate/生成文章工作台/2026-08-10-发布配置候选骨架接入"
git commit -m "$(cat <<'EOF'
docs(geo-generate): 发布配置候选骨架接入规格与变更

EOF
)"
```

---

## Spec Coverage Self-Review

| SPEC 要求 | Task |
| --- | --- |
| 平台交集过滤信源 | Task 2 |
| 仅 succeeded guide 类型 | Task 1+2 |
| domain 作 source_id + 固定分类 | Task 2 |
| adapted_platforms 为交集 | Task 2 |
| 最新 usable run / 50346 | Task 1+2+3 |
| 分析校验 40400/40946 | Task 2+3 |
| 空交集成功返回 [] | Task 2 |
| API 接线与废除 50342 | Task 3 |
| 文档与创作闭环交叉修订 | Task 4 |
| 不碰 API #6 | Task 3 保留 50343 用例 |

无 TBD/TODO 占位步骤；类型名与 Schema 既有 `PublicationPlatformCandidate` 一致。

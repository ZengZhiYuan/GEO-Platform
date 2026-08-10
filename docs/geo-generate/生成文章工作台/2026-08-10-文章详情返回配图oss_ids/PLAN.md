# 文章详情返回配图 oss_ids Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让文章 `GET/PUT` 详情响应返回当前仍有效的配图 `oss_ids: string[]`，供编辑页预览。

**Architecture:** 从 `GenerateArticle.image` 保序抽出业务 ID，按 `project_id` + `target_brand_id` 批量查未软删 `KbImage`，组装 `oss_ids`；经统一 `build_article_detail` 产出 `ArticleDetail`，避免 ORM `model_validate` 丢计算字段。

**Tech Stack:** FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest。

## Global Constraints

- 契约与行为以同目录 [SPEC.md](./SPEC.md) 为准（D1–D8）。
- 复用既有图片模型/租户校验；禁止平行 OSS 访问路径。
- 后端一律 `backend/.venv/bin/python`；单次 pytest `--timeout=60`。
- 不改 `frontend/`、无 Alembic、不改监测侧总文档。
- Commit 步骤仅当用户明确要求提交时执行。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/repositories/images.py` | Modify | `list_active_by_ids` |
| `backend/app/geo_generate/services/articles.py` | Modify | extract / resolve / `build_article_detail`；GET/PUT 内部改用 builder 或 API 层调用 |
| `backend/app/geo_generate/schemas/articles.py` | Modify | `ArticleDetail.oss_ids` |
| `backend/app/geo_generate/api/articles.py` | Modify | GET/PUT 用 builder 输出 |
| `backend/tests/geo_generate/test_article_api.py` | Modify | 详情/PUT 契约 |
| `backend/tests/geo_generate/test_article_oss_ids.py`（或并入上一文件） | Create/Modify | 解析与过滤单元/API 用例 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 变更记录 |
| `docs/geo-generate/生成文章工作台/API接口文档.md` | Modify | §2.7 |
| `docs/geo-generate/API接口文档.md` | Modify | 对应 ArticleDetail |
| `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/SPEC.md` | Modify | §7 / 验收交叉修订 |
| 本目录 `SPEC.md` | Modify | 状态改为已实施（收尾） |

---

### Task 1: 仓储批量查未软删图片

**Files:**
- Modify: `backend/app/geo_generate/repositories/images.py`
- Test: `backend/tests/geo_generate/test_article_oss_ids.py`（新建；仓储用例可放此文件顶部）

**Interfaces:**
- Produces:
  ```python
  def list_active_by_ids(
      db: Session,
      *,
      project_id: int,
      brand_id: int,
      image_ids: list[int],
  ) -> list[KbImage]:
      ...
  ```
- 空 `image_ids` → `[]`，不发查询。
- 过滤：`id.in_(image_ids)`、`project_id`、`brand_id`、`is_deleted.is_(False)`；无 `with_for_update`。

- [ ] **Step 1: 写失败测试**

```python
def test_list_active_by_ids_filters_project_brand_and_deleted(db, target_brand):
    from app.geo_generate.repositories import images as image_repo
    from app.geo_generate.models import KbImage

    alive = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="a.webp",
        oss_id="OSS-A",
    )
    other_brand = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id + 99999,
        file_name="b.webp",
        oss_id="OSS-B",
    )
    db.add_all([alive, other_brand])
    db.flush()
    deleted = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="c.webp",
        oss_id="OSS-C",
    )
    db.add(deleted)
    db.flush()
    image_repo.soft_delete_image(db, deleted)
    db.commit()

    rows = image_repo.list_active_by_ids(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        image_ids=[alive.id, other_brand.id, deleted.id],
    )
    assert [r.id for r in rows] == [alive.id]
```

（若 `target_brand` fixture 无 `+99999` 可用真实竞品 brand fixture，或 skip other_brand 分支改用 `project_id` 错配用例；保持「项目/品牌/软删」三维覆盖即可。）

- [ ] **Step 2: 跑测确认失败**

Run:

```bash
cd backend && .venv/bin/python -m pytest tests/geo_generate/test_article_oss_ids.py::test_list_active_by_ids_filters_project_brand_and_deleted -v --timeout=60
```

Expected: FAIL（函数不存在）

- [ ] **Step 3: 最小实现**

在 `images.py` 增加 `list_active_by_ids`，模式对齐 `list_active_by_brand` 的过滤风格 + `id.in_`。

- [ ] **Step 4: 跑测通过**

Run: 同上
Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/repositories/images.py backend/tests/geo_generate/test_article_oss_ids.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): list active kb images by ids for article detail

EOF
)"
```

---

### Task 2: 解析快照 ID + 组装 oss_ids + ArticleDetail schema

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/schemas/articles.py`
- Test: `backend/tests/geo_generate/test_article_oss_ids.py`

**Interfaces:**
- Produces:
  ```python
  def extract_image_ids(image_snapshot: object) -> list[int]: ...
  def resolve_article_oss_ids(
      db: Session, *, project_id: int, brand_id: int, image_snapshot: object
  ) -> list[str]: ...
  def build_article_detail(db: Session, row: GenerateArticle) -> ArticleDetail: ...
  ```
- `ArticleDetail` 增加 `oss_ids: list[str]`（默认不必需 Field default；由 builder 必填传入）。
- `extract_image_ids`：SPEC §4.1（`id` 优先，`image_id` 兼容；正整数；保序去重）。
- `resolve_article_oss_ids`：调用 `list_active_by_ids`，按 `extract_image_ids` 顺序映射 `oss_id`，缺则跳过。

- [ ] **Step 1: 写失败测试**

```python
from app.geo_generate.services import articles as article_service

def test_extract_image_ids_order_dedupe_and_compat():
    assert article_service.extract_image_ids(
        [{"id": 3}, {"image_id": 1}, {"id": 3}, {"id": "2"}, {"id": -1}, "x", {"id": None}]
    ) == [3, 1, 2]

def test_resolve_article_oss_ids_skips_missing(db, target_brand):
    # 创建两张图，快照含第三张不存在 id → 只返回两张按序 oss_id
    ...
```

- [ ] **Step 2: 跑测确认失败**

Run:

```bash
cd backend && .venv/bin/python -m pytest tests/geo_generate/test_article_oss_ids.py::test_extract_image_ids_order_dedupe_and_compat tests/geo_generate/test_article_oss_ids.py::test_resolve_article_oss_ids_skips_missing -v --timeout=60
```

Expected: FAIL

- [ ] **Step 3: 最小实现**

1. `schemas/articles.py` → `ArticleDetail` 加 `oss_ids: list[str]`。
2. `services/articles.py` → 实现三函数；`build_article_detail` 填充既有五字段 + `oss_ids`。

- [ ] **Step 4: 跑测通过**

Run: 同上
Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/services/articles.py backend/app/geo_generate/schemas/articles.py backend/tests/geo_generate/test_article_oss_ids.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): resolve article detail oss_ids from live images

EOF
)"
```

---

### Task 3: API GET/PUT 接入 + 契约测试修订

**Files:**
- Modify: `backend/app/geo_generate/api/articles.py`
- Modify: `backend/tests/geo_generate/test_article_api.py`
- Modify: `backend/tests/geo_generate/test_article_oss_ids.py`（可选 API 级用例）

**Interfaces:**
- Consumes: `article_service.build_article_detail`
- GET/PUT：

```python
row = article_service.get_article_detail(...)  # 或 update_...
return success(
    article_service.build_article_detail(db, row).model_dump(mode="json")
)
```

- [ ] **Step 1: 改失败测试 / 新 API 测试**

修订 `test_get_article_detail_returns_edit_fields_only`：

1. 用真实 `KbImage` 建 2 张图；文章 `image=[{"id": img2.id}, {"id": img1.id}]`。
2. 断言 `data["oss_ids"] == [img2.oss_id, img1.oss_id]`。
3. 仍断言 `"image" not in data`。

新增：

```python
def test_get_article_detail_oss_ids_skips_soft_deleted(client, db, target_brand): ...
def test_put_article_content_echoes_oss_ids(client, db, target_brand): ...
def test_put_article_rejects_oss_ids_in_body(client, db, target_brand): ...
```

- [ ] **Step 2: 跑测确认失败**

Run:

```bash
cd backend && .venv/bin/python -m pytest tests/geo_generate/test_article_api.py::test_get_article_detail_returns_edit_fields_only tests/geo_generate/test_article_api.py::test_put_article_content_echoes_oss_ids -v --timeout=60
```

Expected: FAIL（响应无 `oss_ids` 或 API 未组装）

- [ ] **Step 3: 最小实现**

改 `api/articles.py` GET/PUT 使用 `build_article_detail`。确保 PUT 请求 forbid 用例期望 422。

- [ ] **Step 4: 跑相关测试通过**

Run:

```bash
cd backend && .venv/bin/python -m pytest tests/geo_generate/test_article_api.py tests/geo_generate/test_article_oss_ids.py -q --timeout=60
```

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/api/articles.py backend/tests/geo_generate/test_article_api.py backend/tests/geo_generate/test_article_oss_ids.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): expose oss_ids on article detail get/put

EOF
)"
```

---

### Task 4: 文档同步与 SPEC 收尾

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（文首追加）
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md` §2.7
- Modify: `docs/geo-generate/API接口文档.md`（ArticleDetail 对应节）
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/SPEC.md` §7 / 验收
- Modify: 本目录 `SPEC.md` 状态 → `已实施`；勾选 FEATURE_CHANGES 检查项

- [ ] **Step 1: 更新 FEATURE_CHANGES**

文首增加：

```markdown
## 2026-08-10 文章详情返回配图 oss_ids

### 变更摘要

`GET/PUT .../articles/{article_id}` 的 `ArticleDetail` 新增 `oss_ids: string[]`：按文章 `image` 快照业务 ID 实时查询目标品牌未软删图片，按快照顺序返回当前 `oss_id`；完整 `image` 快照仍不返回；PUT 不接受配图入参。

### 影响范围

- 代码：`schemas/articles.py`、`services/articles.py`、`repositories/images.py`、`api/articles.py`
- 测试：`test_article_api.py`、`test_article_oss_ids.py`
- 文档：`生成文章工作台/2026-08-10-文章详情返回配图oss_ids/`；查询与编辑 SPEC；工作台/根 API 文档；本文件

### 验证方式

\`\`\`bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_api.py backend/tests/geo_generate/test_article_oss_ids.py --timeout=60
\`\`\`
```

- [ ] **Step 2: 修订 API 文档与查询编辑 SPEC**

`ArticleDetail` 表增加 `oss_ids` 行；§7「不返回 image」改为「不返回完整 image，仅投影 oss_ids」。

- [ ] **Step 3: 局部目录检查**

确认主题目录命名、SPEC/PLAN 成对、FEATURE_CHANGES 已写、相对链接有效。

- [ ] **Step 4: diff 检查**

```bash
git diff --check
git status --short
```

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add docs/geo-generate/FEATURE_CHANGES.md \
  docs/geo-generate/生成文章工作台/API接口文档.md \
  docs/geo-generate/API接口文档.md \
  docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/SPEC.md \
  docs/geo-generate/生成文章工作台/2026-08-10-文章详情返回配图oss_ids/
git commit -m "$(cat <<'EOF'
docs(geo-generate): document article detail oss_ids contract

EOF
)"
```

---

## Spec coverage checklist

| SPEC 项 | Task |
| --- | --- |
| D1 `oss_ids` 形状 | 2, 3, 4 |
| D2 GET+PUT / 列表不动 | 3 |
| D3 实时查库 | 1, 2 |
| D4 项目+目标品牌+未删；静默跳过 | 1, 2, 3 |
| D5 PUT 只出参 | 3 |
| D6 保序去重 | 2 |
| D7 空/无效 → `[]` | 2, 3 |
| D8 无 migration / 无 OSS HTTP | 全任务 |
| 交叉文档 | 4 |

## Self-review

- 无 TBD/TODO 占位步骤。
- 接口名在 Task 间一致：`list_active_by_ids` / `extract_image_ids` / `resolve_article_oss_ids` / `build_article_detail`。
- Commit 均标注「仅用户要求时」，符合仓库提交纪律。

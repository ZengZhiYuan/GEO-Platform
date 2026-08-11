# 文章 MD 图片占位符保存 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `PUT` 保存文章时从 `content_markdown` 解析 `![OssImage](oss://<oss_id>)` 占位符，将有效 `oss_id` 合并进 `image` 快照（MD 有效图片 ∪ 既有快照），`oss_ids` 出参机制不变，仍返回文章全部有效配图。

**Architecture:** Service 层新增解析 + 合并两个纯函数，`update_article_content` 在既有短事务内随 title / content_markdown 一并写回 `image`；Repository 新增按 `oss_id` 批量反查。无新表、无新字段、无 Alembic、无新错误码。

**Tech Stack:** SQLAlchemy 2.0 `JSON_VALUE`、FastAPI/Pydantic、pytest、Dramatiq Stub。

## Global Constraints

- 后端 Python 一律 `backend/.venv/bin/python`（macOS/Linux）或 `backend\.venv\Scripts\python.exe`（Windows）；单次 pytest `--timeout=60`。
- 遵循 [SPEC.md](./SPEC.md) 决策 D1–D10；占位符仅匹配 `![OssImage](oss://...)`，其它图片语法不解析。
- 快照合并以业务 ID（`id`）去重；越权 / 已软删 / 不存在 `oss_id` 静默跳过，不新增错误码。
- `PUT` 请求体仍仅 `title` + `content_markdown`；`extra=forbid` 不变；`oss_ids` 只出参。
- 创建侧 `image_ids` → 快照逻辑不改；`GET` 详情组装不改；监测侧总文档不改。
- 文档仅改 `docs/geo-generate/`。
- Commit 步骤仅在用户明确要求时执行。
- 可测行为变更走 Red-Green TDD。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/services/articles.py` | Modify | 解析 + 合并函数；`update_article_content` 写回 `image` |
| `backend/app/geo_generate/repositories/images.py` | Modify | 新增 `list_active_by_oss_ids` |
| `backend/tests/geo_generate/test_article_md_images.py` | Create | 解析 + 合并单测 |
| `backend/tests/geo_generate/test_article_api.py` | Modify | PUT 契约：MD 图并入 oss_ids / 快照落库 / forbid 回归 |
| `docs/geo-generate/**` | Modify | FEATURE_CHANGES、API 文档、交叉 SPEC、本主题 SPEC 状态 |

---

### Task 1: 占位符解析 + 单测

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`（新增 `extract_oss_ids_from_markdown`）
- Test: Create `backend/tests/geo_generate/test_article_md_images.py`

**Interfaces:**
- `extract_oss_ids_from_markdown(markdown: str) -> list[str]`
  - 正则 `!\[OssImage\]\(oss://([^()\s]+)\)` 全量匹配；捕获组非空才采纳
  - 去重保序；无匹配 → `[]`

- [ ] **Step 1: 写失败测试**

```python
def test_extract_oss_ids_order_and_dedup():
    md = "开头 ![OssImage](oss://A) 中间 ![OssImage](oss://B) 重复 ![OssImage](oss://A)"
    assert extract_oss_ids_from_markdown(md) == ["A", "B"]


def test_extract_ignores_other_markdown_images():
    md = "![普通图](oss://X) ![OssImage](http://y) ![OssImage](oss://Z) 相对 ![](img/a.png)"
    assert extract_oss_ids_from_markdown(md) == ["Z"]


def test_extract_empty_capture_and_no_placeholder():
    assert extract_oss_ids_from_markdown("![OssImage](oss://) 正文") == []
    assert extract_oss_ids_from_markdown("纯文本无图片") == []
```

- [ ] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_md_images.py -v --timeout=60
```

Expected: FAIL（函数不存在）

- [ ] **Step 3: 最小实现 `extract_oss_ids_from_markdown`**
- [ ] **Step 4: 跑测通过**
- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 2: 仓储按 oss_id 批量反查 + 测试

**Files:**
- Modify: `backend/app/geo_generate/repositories/images.py`
- Test: `backend/tests/geo_generate/test_article_md_images.py`（或既有图片仓储测试）

**Interfaces:**
- `list_active_by_oss_ids(db, *, project_id: int, brand_id: int, oss_ids: list[str]) -> list[KbImage]`
  - 空 `oss_ids` → `[]`
  - `where(oss_id.in_(...), project_id, brand_id, is_deleted=False)`
  - 无顺序要求；调用方用 setdefault 取首条建 `oss_id → 行` 映射

- [ ] **Step 1: 写失败测试**（空列表 / 命中 / 软删过滤 / 跨品牌过滤）
- [ ] **Step 2: 跑测 RED**
- [ ] **Step 3: 最小实现**
- [ ] **Step 4: 跑测 GREEN**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate/test_article_md_images.py
```

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 3: 快照合并 + 单测

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`（新增 `merge_image_snapshot_with_markdown`）
- Test: `backend/tests/geo_generate/test_article_md_images.py`

**Interfaces:**
- `merge_image_snapshot_with_markdown(db, *, project_id: int, brand_id: int, current_snapshot: object, markdown: str) -> list[dict]`
  - 解析 → 反查 → 按 MD 顺序构建 `{id, oss_id, file_name, group_id, group_name}`（未命中静默跳过）
  - `seen_ids = {md 项 id}`；遍历 `current_snapshot`（非 list 视为空）：仅 dict，按 `extract_image_ids` 同规则抽业务 ID，有效且未出现 → 原样追加
  - 无占位符 → 返回 `current_snapshot` 原值语义（`row.image` 不变，见 Task 4 实现约定）
  - group 名称补齐复用 `_load_image_snapshots` 既有 `KbImageGroup` 查询方式（同项目品牌未删分组）

**快照项构建细则（对齐创建侧 `_load_image_snapshots`）：**
1. 反查行 `id` / `oss_id` / `file_name` / `group_id` 直接取
2. `group_name`：聚合所有 `group_id` 后批量查 `KbImageGroup`（`is_deleted=False`），缺失 → `None`
3. 按 MD 首次出现顺序组装；同一 `oss_id` 命中多行取第一条

- [ ] **Step 1: 写失败测试**

```python
def test_merge_keeps_md_first_then_legacy():
    db, brand 等夹具；既有快照 [{id:1,...},{id:2,...}]，MD 含 oss://<id=3 的 oss_id>
    → 结果顺序 [id3, id1, id2]，结构含五键


def test_merge_skips_illegal_oss_id_and_dedup_same_image():
    MD 含越权 oss_id + 与既有 id1 同图 → 越权项不在结果；id1 不重复


def test_merge_no_placeholder_keeps_snapshot():
    无占位符 → 结果 == 既有快照原样
```

- [ ] **Step 2: 跑测 RED**
- [ ] **Step 3: 实现合并函数**
- [ ] **Step 4: 跑测 GREEN**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate/test_article_md_images.py
```

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 4: `update_article_content` 接入 + PUT API 契约

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`（`update_article_content` 写回 `image`）
- Test: Modify `backend/tests/geo_generate/test_article_api.py`

**行为细则：**
- 在既有 `update_article_fields(db, row, title=..., content_markdown=...)` 后追加 `image=new_snapshot`（同一短事务，`db.commit()` 不变）
- 无占位符 → `image` 不更新（避免无谓写列 / 回显差异）
- 快照写回前无需再查库校验既有项（创建侧已校验；越权静默跳过语义在反查时生效）

- [ ] **Step 1: 写失败测试（PUT 契约）**

```python
def test_put_saves_md_placeholders_into_oss_ids(client, db, target_brand):
    创建 completed 文章（既有快照 id1）→ PUT content_markdown 含 oss://<id2>
    → 响应 oss_ids 按 [id2, id1] 顺序；行 image 快照含 id2（五键）


def test_put_skips_illegal_oss_id_in_markdown(client, db, target_brand):
    PUT 含越权 / 已删 oss_id → code=0；oss_ids 不变且不含非法项


def test_put_without_placeholder_keeps_snapshot(client, db, target_brand):
    PUT 纯文本 MD → 响应 oss_ids 仍为既有配图；image 快照与保存前一致


def test_put_rejects_oss_ids_in_body(client, db, target_brand):
    请求体带 oss_ids → 422（forbid 回归）
```

- [ ] **Step 2: 跑测 RED**
- [ ] **Step 3: 接入 `update_article_content`**
- [ ] **Step 4: 跑测 GREEN + 既有 PUT / 详情回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_md_images.py \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_oss_ids.py
```

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 5: 文档收尾

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（文首新增 2026-08-11 条目）
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md`（`PUT` 保存行为补充占位符解析与快照合并）
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/SPEC.md`（§7：`PUT` 保存会更新 `image` 快照）
- Modify: `docs/geo-generate/生成文章工作台/2026-08-10-文章详情返回配图oss_ids/SPEC.md`（§5.3：注明 `PUT` 更新快照、请求体仍不含 `oss_ids`）
- Modify: 本主题 `SPEC.md` 状态 → 已实施

**局部目录检查：**
- 主题目录名 `YYYY-MM-DD-中文功能名`
- `SPEC.md` / `PLAN.md` 齐全
- `FEATURE_CHANGES.md` 已同步
- 内部相对链接可解析

- [ ] **Step 1: 改文档**
- [ ] **Step 2: `git diff --check`**
- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 6: 总验证

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_md_images.py \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_oss_ids.py
```

Expected: 全部 PASS；`git status` 无无关文件。

---

## 风险与回滚

| 风险 | 缓解 |
| --- | --- |
| 合并顺序不符合预期 | 顺序规则已钉死：MD 首现顺序在前 + 既有未出现项原序追加；单测断言具体顺序 |
| 越权 oss_id 静默丢失造成前端困惑 | 与既有 `oss_ids` 隔离语义一致（D3 / 详情 SPEC D4）；前端按 MD 渲染，仅预览面板缺该项 |
| 旧文章无占位符 MD 保存后快照变化 | D7：无占位符不更新 `image` 列，既有配图不回退 |
| 误解析其它 Markdown 图片 | D1：仅精确匹配 `![OssImage](oss://...)`；单测覆盖 http / 相对路径 / 其它 alt |
| 同 oss_id 多行命中 | 项目 + 品牌过滤后取首条（语义唯一）；setdefault 实现 |

无结构变化，无需数据库备份 / migration 回滚流程；发布为普通 API + 服务滚动。

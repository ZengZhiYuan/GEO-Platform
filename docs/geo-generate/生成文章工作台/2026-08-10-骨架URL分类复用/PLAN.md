# 骨架 URL 分类复用 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stage B 在 LLM 分类前，按同 project + 同 prompt version 复用历史成功 `article_type_code`，跳过已分类 URL 的重复 LLM 调用。

**Architecture:** Pipeline 在 Stage B 用短会话只读预取 `geo_skeleton_url_classification`；命中 URL 直接填 code，仅未命中子集调用既有 `classify_source_urls`；合并后走现有落库与 Stage C。分类 LLM 模块本身不改。

**Tech Stack:** SQLAlchemy 2.0、Alembic、既有 `GenerateLlm` / Fake LLM 测试、pytest。

## Global Constraints

- 复用仅限同 `project_id`；仅 `article_type_code IS NOT NULL`；须匹配当前 `CLASSIFICATION_PROMPT_VERSION`；多条取最大 `run_id`。
- 预取短会话只读，LLM 调用期间不持有 DB session。
- 不新建缓存表；不改 `classify_source_urls` Prompt/校验语义。
- 后端 Python 一律 `backend/.venv/bin/python`；单次 pytest 超时 ≤60s。
- 文档落点：`docs/geo-generate/`；行为变更实施后写入 `FEATURE_CHANGES.md`。
- Commit 步骤仅在用户明确要求提交时执行。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/repositories/skeleton.py` | Modify | `ClassificationReuseHit` + `lookup_latest_successful_classifications` |
| `backend/app/geo_generate/services/skeleton_pipeline.py` | Modify | Stage B 预取/过滤/合并；`_build_classification_plan` per-URL `model_name` |
| `backend/app/geo_generate/models.py` | Modify | 声明新索引 |
| `backend/alembic/versions/20260810_****-geo_generate_0007_skeleton_classification_reuse_index.py` | Create | 索引 migration（`down_revision=geo_generate_0006`） |
| `backend/tests/geo_generate/skeleton/test_skeleton_repository.py` | Modify | 预取查询测试 |
| `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py` | Modify | 复用跳过 LLM / 边界 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 实施完成后追加 |
| `docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md` | Modify | D19 + Stage B 一句（可与文档任务一并） |

---

### Task 1: 仓储预取 API（TDD）

**Files:**
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class ClassificationReuseHit:
    article_type_code: str
    model_name: str | None
    source_run_id: int

def lookup_latest_successful_classifications(
    db: Session,
    *,
    project_id: int,
    url_hashes: Collection[str],
    prompt_version: int,
    exclude_run_id: int | None = None,
) -> dict[str, ClassificationReuseHit]:
    """url_hash → 可复用命中；空 hashes 返回 {}。"""
```

- [ ] **Step 1: 写失败测试**

在 `test_skeleton_repository.py` 增加（名称可微调，断言必须覆盖）：

```python
def test_lookup_latest_successful_classifications_picks_max_run_id(db):
    # 准备：同 project、同 url_hash、同 prompt_version
    # run_id=1 code=A model=m1；run_id=2 code=B model=m2；另有 NULL 与跨 project / 旧 version
    hits = repo.lookup_latest_successful_classifications(
        db,
        project_id=PROJECT_ID,
        url_hashes=[url_hash],
        prompt_version=CLASSIFICATION_PROMPT_VERSION,
        exclude_run_id=None,
    )
    assert hits[url_hash].article_type_code == "B"  # 或实际 CODE
    assert hits[url_hash].model_name == "m2"
    assert hits[url_hash].source_run_id == 2


def test_lookup_skips_null_wrong_version_other_project_and_exclude_run(db):
    # NULL / 旧 version / 他 project / exclude_run_id 均不得出现在结果
    ...


def test_lookup_empty_hashes_returns_empty_without_error(db):
    assert repo.lookup_latest_successful_classifications(
        db, project_id=1, url_hashes=[], prompt_version=1
    ) == {}
```

复用既有 fixture / `bulk_insert_classifications` 造数；`url_hash` 用与 pipeline 相同的 `sha256(normalized_url).hexdigest()`。

- [ ] **Step 2: 跑测确认失败**

Run:

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  -k lookup_latest_successful
```

Expected: FAIL（符号不存在）

- [ ] **Step 3: 最小实现**

在 `repositories/skeleton.py`：

1. 增加 `ClassificationReuseHit` dataclass
2. 实现 `lookup_latest_successful_classifications`：
   - `url_hashes` 空 → `{}`
   - `select` `SkeletonUrlClassification`，过滤：
     - `project_id`
     - `url_hash.in_(...)`
     - `article_type_code.is_not(None)`
     - `classification_prompt_version == prompt_version`
     - `is_deleted.is_(False)`
     - 若 `exclude_run_id` 非空：`run_id != exclude_run_id`
   - 按 `run_id.desc()` 排序后 Python 侧按 `url_hash` 首次写入（即最大 run_id）
3. 返回 `dict[str, ClassificationReuseHit]`

推荐 SQLAlchemy 写法示例：

```python
stmt = (
    select(SkeletonUrlClassification)
    .where(
        SkeletonUrlClassification.project_id == project_id,
        SkeletonUrlClassification.url_hash.in_(list(url_hashes)),
        SkeletonUrlClassification.article_type_code.is_not(None),
        SkeletonUrlClassification.classification_prompt_version == prompt_version,
        SkeletonUrlClassification.is_deleted.is_(False),
    )
    .order_by(SkeletonUrlClassification.run_id.desc())
)
if exclude_run_id is not None:
    stmt = stmt.where(SkeletonUrlClassification.run_id != exclude_run_id)
rows = db.scalars(stmt).all()
out: dict[str, ClassificationReuseHit] = {}
for row in rows:
    if row.url_hash in out:
        continue
    out[row.url_hash] = ClassificationReuseHit(
        article_type_code=str(row.article_type_code),
        model_name=row.model_name,
        source_run_id=int(row.run_id),
    )
return out
```

- [ ] **Step 4: 跑测通过**

Run: 同 Step 2  
Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/repositories/skeleton.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): lookup reusable skeleton URL classifications

EOF
)"
```

---

### Task 2: Pipeline Stage B 复用编排（TDD）

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py`

**Interfaces:**
- Consumes: `lookup_latest_successful_classifications`、`CLASSIFICATION_PROMPT_VERSION`、`_url_hash`、`classify_source_urls`、`SourceGroup`
- 调整 `_build_classification_plan`：接受可选 `model_name_by_url: dict[str, str | None]`；行内 `model_name` 优先取该 map，否则回退本次 `classify_model_name`

编排伪代码（插入现有 Stage B 循环之前/之内）：

```python
# Stage A 之后、LLM 之前
all_hashes = {
    _url_hash(u.normalized_url)
    for source in sources
    for u in source.urls
}
with short_session() as db:  # 现有 session_factory 模式
    reuse_by_hash = skeleton_repo.lookup_latest_successful_classifications(
        db,
        project_id=int(claimed.project_id),
        url_hashes=all_hashes,
        prompt_version=CLASSIFICATION_PROMPT_VERSION,
        exclude_run_id=int(claimed.id),
    )
# session 已关闭

code_by_source = []
model_name_by_url: dict[str, str | None] = {}
reuse_hit = 0
classify_requested = 0
for source in sources:
    codes: dict[str, str | None] = {}
    pending: list[CitedUrl] = []
    for cited in source.urls:
        h = _url_hash(cited.normalized_url)
        hit = reuse_by_hash.get(h)
        if hit is not None:
            codes[cited.url] = hit.article_type_code
            model_name_by_url[cited.url] = hit.model_name
            reuse_hit += 1
        else:
            pending.append(cited)
    if pending:
        pending_source = SourceGroup(
            normalized_domain=source.normalized_domain,
            site_name=source.site_name,
            citation_count=source.citation_count,
            urls=pending,
        )
        new_codes = classify_source_urls(llm, source=pending_source, batch_size=batch_size)
        classify_requested += len(pending)
        codes.update(new_codes)
        for u in pending:
            model_name_by_url.setdefault(u.url, classify_model_name)
    code_by_source.append((source, codes))

classification_rows, counters, combos = _build_classification_plan(
    claimed=claimed,
    code_by_source=code_by_source,
    classify_model_name=classify_model_name,
    model_name_by_url=model_name_by_url,
)
```

- [ ] **Step 1: 写失败测试**

在 `test_skeleton_pipeline.py` 增加核心用例（可基于既有 `_install_sources` / `_install_classify` / Fake agent）：

```python
def test_stage_b_reuses_prior_successful_classification_skips_llm(
    db, session_factory, monkeypatch, ...
):
    # 1) 先插入历史 run 的成功分类行（同 project、同 url_hash、当前 prompt version）
    # 2) monkeypatch classify_source_urls：若被调用且包含已复用 URL → fail；
    #    或 counter 记录传入的 source.urls
    # 3) 跑 pipeline（窗口内仍能产出含该 URL 的 sources）
    # 4) assert：该 URL 未进入 classify；当前 run 分类行 code/model_name 与历史一致
    ...


def test_stage_b_does_not_reuse_null_or_other_project_or_old_prompt_version(...):
    # 历史 NULL / 跨 project / 旧 version → classify 仍收到该 URL
    ...


def test_stage_b_all_reused_still_reaches_stage_c(...):
    # 全部命中复用：classify 调用 0 次或仅空信源不调用；仍能 finalize（依 fixture 使 Stage C 成功）
    ...
```

注意：现有 `_install_classify` 按 `source.urls` 全量返回；测试复用时应断言 **传入 classify 的 urls 子集**，不要只断言「调用次数」。

- [ ] **Step 2: 跑测确认失败**

Run:

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py \
  -k "reuses_prior or does_not_reuse or all_reused"
```

Expected: FAIL

- [ ] **Step 3: 最小实现**

1. 在 `skeleton_pipeline.py` Stage B 接入预取与过滤（见上）
2. 扩展 `_build_classification_plan(..., model_name_by_url: dict[str, str | None] | None = None)`：
   - 写行时 `"model_name": (model_name_by_url or {}).get(cited.url, classify_model_name)`
3. INFO 日志增加 `reuse_hit` / `classify_requested`（中文文案，与现有风格一致）
4. 保持：全分类失败 → `failed`；真实空 sources → 仍短路 succeeded

- [ ] **Step 4: 跑相关测试通过**

Run:

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py
```

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/services/skeleton_pipeline.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): reuse prior URL classifications in skeleton Stage B

EOF
)"
```

---

### Task 3: 索引 migration + 模型声明

**Files:**
- Create: `backend/alembic/versions/20260810_0038-geo_generate_0007_skeleton_classification_reuse_index.py`
- Modify: `backend/app/geo_generate/models.py`（`SkeletonUrlClassification.__table_args__` 增加 Index）

**Interfaces:**
- Index name: `ix_geo_skeleton_url_classification_project_url_hash`
- Columns: `project_id`, `url_hash`
- `revision = "geo_generate_0007"`
- `down_revision = "geo_generate_0006"`

- [ ] **Step 1: 写 migration**

```python
def upgrade() -> None:
    op.create_index(
        "ix_geo_skeleton_url_classification_project_url_hash",
        "geo_skeleton_url_classification",
        ["project_id", "url_hash"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_url_classification_project_url_hash",
        table_name="geo_skeleton_url_classification",
    )
```

同步 ORM `Index(...)`。

- [ ] **Step 2: 校验 heads / sql**

Run:

```bash
backend/.venv/bin/python -m alembic -c backend/alembic.ini heads
backend/.venv/bin/python -m alembic -c backend/alembic.ini upgrade head --sql 2>&1 | rg "project_url_hash|geo_generate_0007" -n
```

Expected: 出现 `geo_generate_0007` 与 create index SQL（监测 head 并存属正常）。

- [ ] **Step 3: 回归仓储/pipeline 测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py
```

Expected: PASS

- [ ] **Step 4: Commit**（仅用户要求时）

```bash
git add backend/alembic/versions/20260810_0038-geo_generate_0007_skeleton_classification_reuse_index.py \
  backend/app/geo_generate/models.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): index skeleton classifications by project and url_hash

EOF
)"
```

---

### Task 4: 文档收尾

**Files:**
- Modify: `docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md`（若尚未回改）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- 本目录 SPEC 状态：`待实施` → `已实施`

- [ ] **Step 1: 回改骨架分析 SPEC**

在关键决策表追加：

```markdown
| D19 | Stage B 在 LLM 分类前，按同 project + 当前 classification_prompt_version 复用历史成功分类；细节见 [骨架 URL 分类复用 SPEC](../2026-08-10-骨架URL分类复用/SPEC.md) |
```

Stage B 数据流改为：

```text
→ Stage B URL 分类（LLM，事务外）：
    短会话预取同 project 可复用成功分类 → 仅未命中 URL 分批送 LLM → 写 geo_skeleton_url_classification
```

- [ ] **Step 2: 追加 FEATURE_CHANGES**

```markdown
## 2026-08-10 骨架 URL 分类复用

### 变更摘要

骨架分析 Stage B 在调用 LLM 前，复用同 project、同 classification_prompt_version 下历史成功的 URL 分类结果；未命中或历史失败仍走 LLM。当前 run 仍全量落分类明细。

### 影响范围

- 代码：`repositories/skeleton.py`、`services/skeleton_pipeline.py`、`models.py`、Alembic `geo_generate_0007`
- 测试：`skeleton/test_skeleton_repository.py`、`skeleton/test_skeleton_pipeline.py`
- 文档：`生成文章工作台/2026-08-10-骨架URL分类复用/`；骨架分析 SPEC D19；本文件

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py
```
```

- [ ] **Step 3: 局部目录检查**

确认：`2026-08-10-骨架URL分类复用/` 含 SPEC/PLAN；内部链接有效；无敏感信息。

- [ ] **Step 4: Commit**（仅用户要求时）

```bash
git add docs/geo-generate/FEATURE_CHANGES.md \
  "docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md" \
  "docs/geo-generate/生成文章工作台/2026-08-10-骨架URL分类复用/"
git commit -m "$(cat <<'EOF'
docs(geo-generate): record skeleton URL classification reuse

EOF
)"
```

---

## Spec coverage checklist

| SPEC 要求 | Task |
| --- | --- |
| D1–D4 复用规则 | Task 1 + 2 |
| D5 Pipeline 预取过滤 | Task 2 |
| D6 查 `geo_skeleton_url_classification` | Task 1 |
| D7 当前 run 全量落行 | Task 2（既有 persist） |
| D8 model_name / prompt_version | Task 2 `_build_classification_plan` |
| D9 短会话只读 | Task 2 |
| D10 计数与日志 | Task 2 |
| D11 exclude_run_id | Task 1 |
| D12 索引 | Task 3 |
| 文档回改 / FEATURE_CHANGES | Task 4 |

## 执行方式

Plan 已保存。可选：

1. **Subagent-Driven（推荐）** — 每 Task 新开 subagent，Task 间复查  
2. **Inline Execution** — 本会话按 Task 连续实施并设检查点  

需要我按哪种方式开始实现？

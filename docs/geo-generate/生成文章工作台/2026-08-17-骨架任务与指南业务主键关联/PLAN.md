# 骨架任务与指南业务主键关联 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 使用 `geo_skeleton_task.id` 作为 guide 的单列业务关联键，删除 task、guide 和 task snapshot 中可稳定推导的重复字段，且保持现有对外业务行为。

**Architecture:** `SkeletonAnalysisRun` 作为运行聚合根，`SkeletonTask` 作为任务身份、输入和执行状态的单一事实源，`SkeletonArticleGuide` 仅通过 `skeleton_task_id` 保存 combo 产出。数据库不建外键或 ORM relationship，仓储使用显式 JOIN 和只读投影，写入端使用唯一约束、fencing CAS 和 reconciliation 校验维护一致性。

**Tech Stack:** Python 3.12、SQLAlchemy 2.0、Alembic、Pydantic、pytest、SQLite 测试数据库、PostgreSQL 生产 DDL。

## Global Constraints

- 实施事实以 [SPEC.md](./SPEC.md) 为准，不自行扩展 URL 关联表或对外 API。
- 数据库和 ORM 不得新增 `ForeignKey` 或 `relationship`。
- `geo_skeleton_article_guide.skeleton_task_id` 必须为 `BIGINT NOT NULL UNIQUE`。
- task 的三列组合只作为 combo 业务唯一性约束，不直接关联 guide。
- 迁移对非空 guide 表先删除孤儿行（日志记录数量与 run_id 分布），其余按业务键回填 combo task；不伪造 task；offline `--sql` 只输出 DDL。
- 所有 Python、pytest 和 Alembic 命令必须使用 `backend/.venv/bin/` 下的显式可执行文件。
- 自动化测试使用 SQLite、Fake LLM 和 mock HTTP，不触网、不调用付费服务。
- 后台单次专项测试命令应在 60 秒内完成；超时先定位卡住的测试，不无限等待。
- 保护当前工作树中的用户改动；未经明确授权不切分支、不提交、不推送。
- 实施完成时更新 `docs/geo-generate/FEATURE_CHANGES.md`，不修改监测域 `docs/change-notes/`。

---

## File Map

### 新建

- `backend/alembic/versions/20260817_0046-geo_generate_0009_skeleton_task_guide_business_key.py`：骨架 task/guide 去重结构迁移。
- `backend/tests/geo_generate/skeleton/test_skeleton_task_guide_key_migration.py`：迁移前置检查、DDL 和 offline SQL 测试。

### 修改

- `backend/app/geo_generate/models.py`：调整 `SkeletonTask` 和 `SkeletonArticleGuide` 列与约束。
- `backend/app/geo_generate/services/skeleton/preparation.py`：classification task snapshot 去除根级重复身份。
- `backend/app/geo_generate/services/skeleton/classification_execution.py`：从 task 顶层字段重建分类输入，从 run 解析 project，combo snapshot 去重。
- `backend/app/geo_generate/services/skeleton/combo_execution.py`：从 task 顶层字段重建 combo 输入，guide 写入 `skeleton_task_id`。
- `backend/app/geo_generate/repositories/skeleton.py`：新增 guide/task 投影，guide 查询改为显式 JOIN。
- `backend/app/geo_generate/services/publication_candidates.py`：从投影中分别读取 task 维度和 guide 统计。
- `backend/app/geo_generate/services/article_generation/context.py`：从 task 投影组装信源/文章类型上下文。
- `backend/app/geo_generate/services/skeleton/reconciliation.py`：通过 task/guide JOIN 重算计数并检测逻辑关联异常。
- `backend/tests/geo_generate/skeleton/test_skeleton_models.py`：新模型列、唯一约束和无外键测试。
- `backend/tests/geo_generate/skeleton/test_skeleton_preparation.py`：初始 task snapshot 结构测试。
- `backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py`：分类 task 顶层身份和 combo snapshot 测试。
- `backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py`、`backend/tests/geo_generate/skeleton/test_combo_execution.py`：guide 业务键、fencing 和抓取计数去重测试。
- `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`：显式 JOIN、投影、排序和软删除测试。
- `backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py`：计数重算和逻辑完整性检查。
- `backend/tests/geo_generate/test_publication_candidates.py`：候选投影和新 seed 关系。
- `backend/tests/geo_generate/test_article_generation_context.py`、`backend/tests/geo_generate/test_article_generation_pipeline.py`、`backend/tests/geo_generate/test_article_closure_api.py`：文章生成下游 fixture 和回归。
- `docs/geo-generate/FEATURE_CHANGES.md`：实施完成后记录数据模型与内部行为变更。

---

### Task 1: 锁定新模型契约和 Alembic 迁移

**Files:**
- Create: `backend/alembic/versions/20260817_0046-geo_generate_0009_skeleton_task_guide_business_key.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_task_guide_key_migration.py`
- Modify: `backend/app/geo_generate/models.py:568-691`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_models.py`

**Interfaces:**
- Consumes: 当前 Alembic head `geo_generate_0008`、`BaseModel`、`JSON_VALUE`。
- Produces: `SkeletonArticleGuide.skeleton_task_id: Mapped[int]`；无 `SkeletonTask.project_id`；无 guide 重复身份列；迁移 revision `geo_generate_0009`。

- [ ] **Step 1: 先写模型 RED 测试**

在 `test_skeleton_models.py` 增加精确 metadata 断言：

```python
def test_guide_uses_unique_task_business_key_without_foreign_key():
    table = SkeletonArticleGuide.__table__
    assert "skeleton_task_id" in table.c
    assert table.c.skeleton_task_id.nullable is False
    assert not table.foreign_keys
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("skeleton_task_id",) in unique_columns
    assert ("run_id", "normalized_domain", "article_type_code") not in unique_columns


def test_task_and_guide_drop_derivable_columns():
    assert "project_id" not in SkeletonTask.__table__.c
    guide_columns = set(SkeletonArticleGuide.__table__.c.keys())
    assert {
        "run_id", "project_id", "normalized_domain", "site_name",
        "article_type_code", "article_type_name",
        "fetch_attempted", "fetch_skipped",
    }.isdisjoint(guide_columns)
```

再写一个数据库测试：同一 task id 写入第二条 guide 必须触发 `IntegrityError`。

- [ ] **Step 2: 运行模型测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_skeleton_models.py
```

Expected: FAIL，原因为 `skeleton_task_id` 尚不存在，旧重复列仍存在。

- [ ] **Step 3: 先写迁移 RED 测试**

`test_skeleton_task_guide_key_migration.py` 至少覆盖以下四个明确场景：

- `test_upgrade_rejects_non_empty_guide_table`：在旧结构中写入一条 guide，执行 upgrade 断言抛出包含 `historical guide migration is intentionally unsupported` 的 `RuntimeError`。
- `test_upgrade_empty_tables_replaces_columns_and_indexes`：创建空旧表后 upgrade，通过 inspector 验证新列、删除列和索引。
- `test_offline_sql_does_not_select_guide_count`：使用 `MigrationContext.configure(url="postgresql+psycopg2://migration:test@localhost/migration_test", opts={"as_sql": True, "output_buffer": buf, "literal_binds": True})` 生成 SQL，断言不含 `SELECT COUNT(*) FROM geo_skeleton_article_guide`。
- `test_migration_extends_single_head`：断言 revision/down_revision 并确认 `ScriptDirectory.get_heads() == ["geo_generate_0009"]`。

空表升级后使用 `inspect(conn)` 断言：

```python
guide_columns = {column["name"] for column in inspector.get_columns("geo_skeleton_article_guide")}
assert "skeleton_task_id" in guide_columns
assert "run_id" not in guide_columns
assert "project_id" not in guide_columns
assert "normalized_domain" not in guide_columns
assert "fetch_attempted" not in guide_columns
assert "fetch_skipped" not in guide_columns

task_columns = {column["name"] for column in inspector.get_columns("geo_skeleton_task")}
assert "project_id" not in task_columns
```

- [ ] **Step 4: 运行迁移测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_skeleton_task_guide_key_migration.py
```

Expected: FAIL，原因为 revision 文件尚不存在。

- [ ] **Step 5: 实现最小 ORM 变更**

`models.py` 的目标结构：

```python
class SkeletonArticleGuide(BaseModel):
    __tablename__ = "geo_skeleton_article_guide"
    __table_args__ = (
        UniqueConstraint(
            "skeleton_task_id",
            name="uq_geo_skeleton_article_guide_task",
        ),
        CheckConstraint(
            "status IN ('succeeded','skipped')",
            name="ck_geo_skeleton_article_guide_status",
        ),
    )

    skeleton_task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 仅保留 SPEC §5.4 的产出字段
```

`SkeletonTask` 删除 `project_id` 列和 `ix_geo_skeleton_task_tenant_project`，其余部分唯一索引不变。

- [ ] **Step 6: 实现迁移**

迁移必须包含：

```python
revision = "geo_generate_0009"
down_revision = "geo_generate_0008"
```

online 前置检查遵循已有迁移风格：

```python
def _refuse_non_empty_guides() -> None:
    context = op.get_context()
    if context.as_sql:
        return
    count = op.get_bind().execute(
        sa.text("SELECT COUNT(*) FROM geo_skeleton_article_guide")
    ).scalar_one()
    if int(count) > 0:
        raise RuntimeError(
            "geo_skeleton_article_guide is not empty; "
            "historical guide migration is intentionally unsupported"
        )
```

DDL 使用 `batch_alter_table` 兼容 SQLite；不得执行 `DELETE`、`TRUNCATE` 或三列回填。downgrade 恢复的旧列使用 nullable/安全结构，不伪造业务值。

- [ ] **Step 7: 运行 Task 1 GREEN 验证**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_models.py \
  backend/tests/geo_generate/skeleton/test_skeleton_task_guide_key_migration.py \
  backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_json_migration.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql >/tmp/geo-platform-skeleton-0009.sql
```

Expected: pytest PASS；Alembic 唯一 head 为 `geo_generate_0009`；offline SQL 生成成功。

- [ ] **Step 8: 审查门禁，仅在用户明确授权时提交**

```bash
git diff --check -- backend/app/geo_generate/models.py backend/alembic/versions backend/tests/geo_generate/skeleton
git diff -- backend/app/geo_generate/models.py backend/alembic/versions backend/tests/geo_generate/skeleton
```

如用户明确要求提交，建议消息：

```bash
git commit -m "refactor(geo-generate): normalize skeleton task guide schema"
```

---

### Task 2: 将 task 顶层列收敛为任务身份事实源

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton/preparation.py:92-125`
- Modify: `backend/app/geo_generate/services/skeleton/classification_execution.py:57-370,519-530`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_preparation.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py`

**Interfaces:**
- Consumes: Task 1 中不含 `project_id` 的 `SkeletonTask`。
- Produces: `input_snapshot` 根对象仅含 `urls` 数组；classification/combo 上下文从 task 顶层列取 domain/site/type；`_TaskContext.project_id: int | None` 从 run 解析。

- [ ] **Step 1: 写 preparation RED 测试**

在现有 `test_prepare_skeleton_run_creates_classification_manifest` 的 `tasks = _tasks_for_run(db, run.id)` 后增加：

```python
assert all(set(task.input_snapshot) == {"urls"} for task in tasks)
assert all(task.input_snapshot["urls"] for task in tasks)
assert all(task.normalized_domain for task in tasks)
assert all(task.site_name for task in tasks)
```

同时删除 fixture 中的 task `project_id` 和 snapshot 根级身份字段。

- [ ] **Step 2: 写 classification/combo 身份 RED 测试**

构造 snapshot 内含与 task 顶层冲突的历史字段，断言 Worker 忽略它们：

```python
task.normalized_domain = "task.example"
task.site_name = "Task Site"
task.input_snapshot = {
    "normalized_domain": "stale.example",
    "site_name": "Stale Site",
    "citation_count": 999,
    "urls": [url_snapshot],
}

assert llm_seen_source.normalized_domain == "task.example"
assert llm_seen_source.site_name == "Task Site"
```

combo task 断言：

```python
assert set(combo.input_snapshot) == {"urls"}
assert combo.normalized_domain == classification_task.normalized_domain
assert combo.site_name == classification_task.site_name
assert combo.article_type_code == expected_code
assert combo.article_type_name == expected_name
```

- [ ] **Step 3: 运行 RED 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_preparation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py
```

Expected: FAIL，旧 snapshot 仍包含根级身份，执行仍信任 snapshot。

- [ ] **Step 4: 最小修改 preparation**

```python
def _input_snapshot(source: SourceGroup) -> dict:
    return {
        "urls": [
            {
                "url": item.url,
                "normalized_url": item.normalized_url,
                "title": item.title,
                "citation_count": item.citation_count,
                "ai_platform_counts": dict(item.ai_platform_counts),
                "quoted_texts": list(item.quoted_texts),
            }
            for item in source.urls
        ]
    }
```

`_classification_row` 不再返回 `project_id`。

- [ ] **Step 5: 最小修改 classification context**

`_TaskContext` 显式携带：

```python
@dataclass(frozen=True, slots=True)
class _TaskContext:
    task_id: int
    run_id: int
    project_id: int | None
    tenant_id: int | None
    normalized_domain: str
    site_name: str | None
    article_type_code: str | None
    article_type_name: str | None
    snapshot: dict
    params: dict
    unauthorized: bool
    run_missing: bool
```

有效 run 的 `project_id` 从 `run.project_id` 获取；run 缺失时使用 `None` 并保持 unauthorized，不使用 `0` 或伪造 project。

使用 context 重建 source：

```python
def _source_from_context(ctx: _TaskContext) -> SourceGroup:
    return SourceGroup(
        normalized_domain=ctx.normalized_domain,
        site_name=ctx.site_name or ctx.normalized_domain,
        citation_count=0,
        urls=_urls_from_snapshot(ctx.snapshot),
    )
```

`citation_count=0` 仅满足现有 `SourceGroup` 类型，不进入 Prompt 或业务计算。combo task row 不写 `project_id`，`input_snapshot` 仅写 `urls`。URL classification row 仍保留其自身 `project_id`，该值从有效 run 上下文获取，不在本主题删除。

- [ ] **Step 6: 运行 GREEN 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_preparation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py
```

Expected: PASS。

- [ ] **Step 7: 审查重复键和受影响 fixture**

```bash
rg -n 'input_snapshot.*(normalized_domain|site_name|article_type_code|article_type_name)|"project_id":.*run\.project_id|task\.project_id|SkeletonTask\.project_id' \
  backend/app/geo_generate backend/tests/geo_generate
git diff --check -- backend/app/geo_generate/services/skeleton backend/tests/geo_generate/skeleton
```

Expected: 生产 task 写入路径无重复根键；测试中只允许“历史冲突 snapshot 被忽略”的专项样例保留同名键。

---

### Task 3: combo Worker 通过 task id 持久唯一 guide

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton/combo_execution.py:53-300,531-647`
- Modify: `backend/app/geo_generate/repositories/skeleton.py:326-334`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py`
- Test: `backend/tests/geo_generate/skeleton/test_combo_execution.py`

**Interfaces:**
- Consumes: Task 1 的 guide schema；Task 2 的 `_TaskContext` 身份字段。
- Produces: `_guide_row(ctx: _TaskContext, combo: ComboInput, result: ComboResult, model_name: str | None, llm_url_hashes: list[str], url_id_by_hash: Mapping[str, int] | None = None) -> dict[str, Any]` 只返回产出字段；同一 task 最多一条 guide。

- [ ] **Step 1: 写 guide 业务键 RED 测试**

对 succeeded 和 skipped 各写一个测试：

```python
guide = _load_only_guide(db, task.id)
assert guide.skeleton_task_id == task.id
assert guide.status == "succeeded"
assert not hasattr(guide, "run_id")
assert not hasattr(guide, "normalized_domain")
```

抓取计数断言：

```python
assert guide.fetch_total == 3
assert guide.fetch_succeeded == 2
assert not hasattr(guide, "fetch_attempted")
assert not hasattr(guide, "fetch_skipped")
```

保留并加强迟到 attempt 测试：CAS 失败后不得存在该 `skeleton_task_id` 的 guide。

- [ ] **Step 2: 运行 RED 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py \
  backend/tests/geo_generate/skeleton/test_combo_execution.py
```

Expected: FAIL，旧 writer 仍写 run/project/domain/type 和重复 fetch 列。

- [ ] **Step 3: 从 task context 构造 ComboInput**

```python
def _combo_from_context(ctx: _TaskContext) -> ComboInput:
    type_code = str(ctx.article_type_code or "")
    article_type = get_skeleton_article_type(type_code)
    if article_type is None:
        raise ValueError(f"unknown article_type_code: {type_code}")
    return ComboInput(
        normalized_domain=ctx.normalized_domain,
        site_name=ctx.site_name or ctx.normalized_domain,
        article_type=article_type,
        urls=_combo_urls_from_snapshot(ctx.snapshot),
    )
```

`article_type_name` 是任务快照，查询下游使用 task 列；执行算法仍通过 code 获取当前类型定义。

- [ ] **Step 4: 收缩 guide row**

```python
return {
    "skeleton_task_id": ctx.task_id,
    "tenant_id": ctx.tenant_id,
    "status": result.status,
    "skip_reason": result.skip_reason,
    "url_count": len(combo.urls),
    "citation_count": sum(int(item.citation_count) for item in combo.urls),
    "ai_platform_counts": _merge_platform_counts(combo.urls),
    "fetch_total": summary.total,
    "fetch_succeeded": summary.succeeded,
    "fetch_method_counts": _normalize_method_counts(summary.method_counts),
    "guide_markdown": guide_markdown,
    "guide_json": guide_json,
    "llm_input_url_ids": llm_input_url_ids,
    "model_name": model_name,
    "prompt_version": SKELETON_SYNTHESIZE_PROMPT_VERSION,
}
```

保持现有事务边界：`complete_running_attempt` 的 fencing 终态更新、guide insert、run 计数和 finalize 同事务，任一步失败全部回滚。

- [ ] **Step 5: 运行 GREEN 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py \
  backend/tests/geo_generate/skeleton/test_combo_execution.py
```

Expected: PASS。

- [ ] **Step 6: 静态检查旧 guide 写键**

```bash
rg -n '"(run_id|project_id|normalized_domain|site_name|article_type_code|article_type_name|fetch_attempted|fetch_skipped)"\s*:' \
  backend/app/geo_generate/services/skeleton/combo_execution.py
git diff --check -- backend/app/geo_generate/services/skeleton/combo_execution.py
```

Expected: `_guide_row` 中无上述旧键；其他上下文合法使用不作为失败。

---

### Task 4: 建立统一 guide/task 显式 JOIN 投影

**Files:**
- Modify: `backend/app/geo_generate/repositories/skeleton.py:1-25,556-606`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py:388-430,850-985`

**Interfaces:**
- Consumes: `SkeletonArticleGuide.skeleton_task_id`、`SkeletonTask.id`。
- Produces: `SkeletonGuideRecord`；`list_succeeded_guides(db: Session, *, project_id: int, run_id: int) -> list[SkeletonGuideRecord]`；`get_current_succeeded_guide(db: Session, *, project_id: int, source_id: str, article_type_code: str) -> tuple[SkeletonAnalysisRun, SkeletonGuideRecord] | None`。

- [ ] **Step 1: 写投影 RED 测试**

测试必须先创建 run -> combo task -> guide，不得再直接向 guide 复制 domain/type。

```python
records = repo.list_succeeded_guides(db, project_id=1, run_id=run.id)
assert len(records) == 1
assert records[0].guide.id == guide.id
assert records[0].task.id == combo_task.id
assert records[0].task.normalized_domain == "example.com"
```

覆盖：

- task 软删除时不返回 guide；
- guide 软删除时不返回；
- task `kind != combo` 时不返回；
- run 不属于 `project_id` 时不返回；
- 按 `guide.citation_count DESC, task.normalized_domain ASC, task.article_type_code ASC` 排序；
- 当前可用 guide 仍不回退到旧 run。

- [ ] **Step 2: 运行 RED 测试**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

Expected: FAIL，旧查询仍读 guide 上已删除的维度列。

- [ ] **Step 3: 实现只读投影**

```python
@dataclass(frozen=True, slots=True)
class SkeletonGuideRecord:
    guide: SkeletonArticleGuide
    task: SkeletonTask
```

`list_succeeded_guides` 使用一条 SQL：

```python
stmt = (
    select(SkeletonArticleGuide, SkeletonTask)
    .join(
        SkeletonTask,
        SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
    )
    .join(SkeletonAnalysisRun, SkeletonAnalysisRun.id == SkeletonTask.run_id)
    .where(
        SkeletonAnalysisRun.project_id == project_id,
        SkeletonAnalysisRun.id == run_id,
        SkeletonAnalysisRun.is_deleted.is_(False),
        SkeletonTask.kind == "combo",
        SkeletonTask.is_deleted.is_(False),
        SkeletonArticleGuide.status == "succeeded",
        SkeletonArticleGuide.is_deleted.is_(False),
    )
    .order_by(
        SkeletonArticleGuide.citation_count.desc(),
        SkeletonTask.normalized_domain.asc(),
        SkeletonTask.article_type_code.asc(),
    )
)
```

用 `SkeletonGuideRecord(guide=guide, task=task)` 包装行，不添加 ORM relationship。

- [ ] **Step 4: 改造当前 guide 查询**

`get_current_succeeded_guide` 先保持现有最新可用 run 选择，再 JOIN task/guide：

```python
SkeletonTask.run_id == run.id
SkeletonTask.normalized_domain == source_id
SkeletonTask.article_type_code == article_type_code
SkeletonTask.kind == "combo"
SkeletonArticleGuide.skeleton_task_id == SkeletonTask.id
```

仍要求 guide 同时具备非空 `guide_json` 和非空 `guide_markdown`。

- [ ] **Step 5: 运行 GREEN 测试**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

Expected: PASS，SQL 查询次数不随 guide 数量增长。

---

### Task 5: 适配发布候选和文章生成下游

**Files:**
- Modify: `backend/app/geo_generate/services/publication_candidates.py:120-165`
- Modify: `backend/app/geo_generate/services/article_generation/context.py:119-190`
- Test: `backend/tests/geo_generate/test_publication_candidates.py`
- Test: `backend/tests/geo_generate/test_article_generation_context.py`
- Test: `backend/tests/geo_generate/test_article_generation_pipeline.py`
- Test: `backend/tests/geo_generate/test_article_closure_api.py`

**Interfaces:**
- Consumes: Task 4 `SkeletonGuideRecord`。
- Produces: 对外候选结构和 `ArticleGenerationContext.guide` 字段语义不变。

- [ ] **Step 1: 写下游 RED 测试并更新 seed 方式**

统一 seed 顺序：

```python
combo = SkeletonTask(
    run_id=run.id,
    tenant_id=tenant_id,
    kind="combo",
    normalized_domain="example.com",
    site_name="Example",
    article_type_code="form_howto",
    article_type_name="攻略类",
    input_snapshot={"urls": []},
    status="succeeded",
)
db.add(combo)
db.flush()
guide = SkeletonArticleGuide(
    skeleton_task_id=combo.id,
    tenant_id=tenant_id,
    status="succeeded",
    citation_count=5,
    ai_platform_counts={"deepseek": 2},
    guide_markdown="# 骨架",
    guide_json=valid_guide_json,
)
```

断言候选返回的 source/type/name、排序和平台适配与变更前一致。文章上下文仍包含：

```python
assert context.guide["run_id"] == run.id
assert context.guide["normalized_domain"] == combo.normalized_domain
assert context.guide["site_name"] == combo.site_name
assert context.guide["article_type_code"] == combo.article_type_code
assert context.guide["article_type_name"] == combo.article_type_name
assert context.guide["guide_markdown"] == guide.guide_markdown
```

- [ ] **Step 2: 运行 RED 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_closure_api.py
```

Expected: FAIL，下游仍把仓储返回值当作 guide ORM 行。

- [ ] **Step 3: 适配发布候选**

`_project_sources` 显式拆分维度与统计：

```python
for record in guides:
    guide = record.guide
    task = record.task
    counts = guide.ai_platform_counts or {}
    grouped[task.normalized_domain].append(record)
```

文章类型 code/name 从 `record.task` 读取，引用数和 AI 平台数从 `record.guide` 读取。

- [ ] **Step 4: 适配文章生成上下文**

```python
run, record = guide_pair
guide = record.guide
task = record.task

guide_context = {
    "run_id": run.id,
    "normalized_domain": task.normalized_domain,
    "site_name": task.site_name,
    "article_type_code": task.article_type_code,
    "article_type_name": task.article_type_name,
    "guide_markdown": guide.guide_markdown,
    "guide_json": guide.guide_json,
}
```

- [ ] **Step 5: 运行 GREEN 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_closure_api.py
```

Expected: PASS。

- [ ] **Step 6: 扫描所有 guide 构造和旧属性访问**

```bash
rg -n 'SkeletonArticleGuide\(' backend/app backend/tests
rg -n 'guide\.(run_id|project_id|normalized_domain|site_name|article_type_code|article_type_name|fetch_attempted|fetch_skipped)' \
  backend/app backend/tests
```

Expected: 所有 guide fixture 先创建 combo task 并使用 `skeleton_task_id`；生产代码无旧属性访问。

---

### Task 6: 基于新业务键重算 run 计数并检测一致性

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton/reconciliation.py:1-290`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py`

**Interfaces:**
- Consumes: Task 4 中 task/guide 逻辑关联。
- Produces: `_compute_counters(db, run_id)` 使用 JOIN；`_validate_run_integrity(db, run_id) -> tuple[str, ...]`；`_count_orphan_guides(db) -> int`；`_count_orphan_tasks(db) -> int`；完整性异常阻止 finalize。

- [ ] **Step 1: 写计数 RED 测试**

为同一 run 创建 succeeded/skipped/failed combo task，只给 succeeded/skipped task 创建 guide：

```python
counters = _compute_counters(db, run.id)
assert counters["combo_total"] == 3
assert counters["combo_succeeded"] == 1
assert counters["combo_skipped"] == 1
assert counters["combo_failed"] == 1
```

再创建另一 run 的 guide，确认不被计入。

- [ ] **Step 2: 写逻辑完整性 RED 测试**

对指定 run 分别覆盖：

```python
issues = _validate_run_integrity(db, run.id)
assert "guide_task_not_combo" in issues
assert "tenant_mismatch" in issues
assert "guide_task_tenant_mismatch" in issues
assert "succeeded_task_without_guide" in issues
assert "failed_task_with_guide" in issues
```

孤立 guide 无法推导 run，孤立 task 也不属于任何可加载 run，另写全局扫描：

```python
assert _count_orphan_guides(db) == 1
assert _count_orphan_tasks(db) == 1
```

- [ ] **Step 3: 运行 RED 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py
```

Expected: FAIL，旧计数仍按 `guide.run_id` 过滤，且无完整性检查。

- [ ] **Step 4: 改造 combo guide 计数 SQL**

```python
select(
    func.coalesce(func.sum(case((SkeletonArticleGuide.status == "succeeded", 1), else_=0)), 0),
    func.coalesce(func.sum(case((SkeletonArticleGuide.status == "skipped", 1), else_=0)), 0),
).join(
    SkeletonTask,
    SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
).where(
    SkeletonTask.run_id == run_id,
    SkeletonTask.kind == "combo",
    SkeletonTask.is_deleted.is_(False),
    SkeletonArticleGuide.is_deleted.is_(False),
)
```

- [ ] **Step 5: 实现只读完整性检查**

`_validate_run_integrity` 返回受控错误 code tuple，不自动修改关联。`_repair_and_finalize` 顺序调整为：

```python
issues = _validate_run_integrity(db, run_id)
if issues:
    logger.error(
        "[skeleton_reconciliation] integrity violation run_id=%s issues=%s",
        run_id,
        list(issues),
    )
    db.rollback()
    return False, False

counters = _compute_counters(db, run_id)
# 保持现有 CAS repair + try_finalize_run
```

全局 reconciliation 扫描孤立 guide 并记录数量，不用旧三列猜测修复。

- [ ] **Step 6: 运行 GREEN 测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py
```

Expected: PASS。

---

### Task 7: 完成 fixture 收口、文档变更记录和全链路验收

**Files:**
- Modify: 所有仍按旧列构造 `SkeletonTask` / `SkeletonArticleGuide` 的 `backend/tests/geo_generate/**/*.py`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Verify: `docs/geo-generate/生成文章工作台/2026-08-17-骨架任务与指南业务主键关联/SPEC.md`
- Verify: `docs/geo-generate/生成文章工作台/2026-08-17-骨架任务与指南业务主键关联/PLAN.md`

**Interfaces:**
- Consumes: Tasks 1-6 全部行为。
- Produces: 无旧列残留的测试集、实施变更记录、同步的 CodeGraph 索引和可发布验证证据。

- [ ] **Step 1: 扫描并收口全部 fixture**

```bash
rg -n 'SkeletonArticleGuide\(|SkeletonTask\(' backend/tests/geo_generate
rg -n '(SkeletonArticleGuide|guide)\.(run_id|project_id|normalized_domain|site_name|article_type_code|article_type_name|fetch_attempted|fetch_skipped)' \
  backend/app/geo_generate backend/tests/geo_generate
rg -n 'SkeletonTask\.project_id|task\.project_id|"project_id"\s*:.*(?:run|ctx)\.project_id' \
  backend/app/geo_generate backend/tests/geo_generate
```

对每个 guide fixture 先创建对应 combo task；不在测试 helper 中重新包装旧三列关联。

- [ ] **Step 2: 运行骨架域专项回归**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton
```

Expected: PASS，无真实网络或付费 LLM 调用。

- [ ] **Step 3: 运行受影响下游回归**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_closure_api.py
```

Expected: PASS。

- [ ] **Step 4: 验证 Alembic 链路**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql >/tmp/geo-platform-skeleton-0009.sql
```

Expected: 唯一 head `geo_generate_0009`；offline SQL 生成成功；SQL 不含数据删除或历史回填。

- [ ] **Step 5: 更新功能变更记录**

`docs/geo-generate/FEATURE_CHANGES.md` 新增一条实施记录，必须包含：

```text
变更摘要：guide 使用 skeleton_task_id 逻辑关联 task，删除重复列。
影响范围：骨架任务、guide 持久化、发布候选、文章生成上下文、reconciliation。
兼容性：对外 API 不变；迁移不支持非空历史 guide 表。
验证方式：列出实际执行并通过的 pytest 和 Alembic 命令。
```

- [ ] **Step 6: 执行 GEO 文档局部检查**

```bash
test -f 'docs/geo-generate/生成文章工作台/2026-08-17-骨架任务与指南业务主键关联/SPEC.md'
test -f 'docs/geo-generate/生成文章工作台/2026-08-17-骨架任务与指南业务主键关联/PLAN.md'
rg -n 'T[B]D|T[O]DO|待[定]' \
  'docs/geo-generate/生成文章工作台/2026-08-17-骨架任务与指南业务主键关联' \
  docs/geo-generate/FEATURE_CHANGES.md
git diff --check
```

Expected: SPEC/PLAN 齐全；无未决占位符、无无效内部链接、无空白错误。

- [ ] **Step 7: 同步 CodeGraph 并检查工作树**

```bash
codegraph status
codegraph sync
codegraph status
git status --short
git diff --stat
git diff --check
```

Expected: CodeGraph 同步成功，diff 只包含本主题文件及实施前已存在的用户改动，无凭据、乱码或无关重构。

- [ ] **Step 8: 完成前证据汇总，仅在明确授权时提交**

记录实际执行的命令、通过数、耗时和未执行项。如用户明确要求提交，建议消息：

```bash
git commit -m "refactor(geo-generate): link skeleton guides by task id"
```

未获得提交授权时，只交付工作树改动和验证证据。

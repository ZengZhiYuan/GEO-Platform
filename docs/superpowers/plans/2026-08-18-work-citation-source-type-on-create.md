# 作品引用追踪批量新增/导入按域名分类入库实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 批量新增/导入作品时，`TrackedWork.source_type` 由固定 `"other"` 变为按域名自动分类入库（官方域名 → `geo_domain_source_type` 缓存表 → 规则 → `other`），缓存命中时同步写入 `source_classifier_version`。

**Architecture:** 在域名分类单一事实来源 `domain_source_types.py` 新增只读批量解析函数 `resolve_source_types_for_domains(db, project_id, domains)`，复用现有官方域名加载、`_matches_known_domain`、`classify_domain_by_rule`；`create_works`（批量新增与导入共用入口）在创建前批量解析一次（单次缓存查询，无 N+1）并用结果替换硬编码 `"other"`。链接检查回填路径不变。

**Tech Stack:** Python 3 / FastAPI / SQLAlchemy 2.0 / pytest / SQLite（测试）。

**Spec:** `docs/superpowers/specs/2026-08-18-work-citation-source-type-on-create-design.md`

## Global Constraints

- 遵循 AGENTS.md：未经用户明确要求不执行 git commit；若用户未要求提交，跳过各任务 commit 步骤，在最终汇报中说明。
- 后端命令必须使用 `backend\.venv\Scripts\python.exe` 显式可执行文件；仓库文本与命令输出统一 UTF-8。
- TDD：每个任务先写失败测试，确认失败后再做最小实现。
- 只读缓存：创建路径不写回 `geo_domain_source_type` 表。
- 缓存查询不按 `classifier_version` 过滤，仅过滤 `is_deleted=False`（与 `work_link_checker.py` 既有口径一致）。
- 分类优先级：官方域名（项目 + active 品牌，后缀匹配）→ 缓存表 → `classify_domain_by_rule` → `other`。
- `source_classifier_version` 仅缓存命中时写入，官方域名/规则判定为 `None`。
- 无表结构变化、无 migration、无请求/响应字段变化。

---

### Task 1: `domain_source_types.py` 新增 `resolve_source_types_for_domains`

**Files:**
- Modify: `backend/app/geo_monitoring/services/domain_source_types.py`（`_load_official_domains` 附近）
- Test: `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`（文件末尾追加）

**Interfaces:**
- Consumes: 现有 `normalize_domain`（`app.geo_monitoring.analysis.sources`）、`_matches_known_domain`、`classify_domain_by_rule`、`DomainSourceType` 模型、`MonitorProject` / `Brand` 模型
- Produces:
  - `resolve_source_types_for_domains(db: Session, project_id: int, domains: set[str]) -> dict[str, tuple[str, str | None]]` — 返回每个输入域名 `domain -> (source_type, classifier_version)`；`classifier_version` 仅缓存命中时有值，其余为 `None`。只读，不写缓存表。
  - `_load_official_domains_by_project(db: Session, project_id: int) -> set[str]` — 内部函数；`_load_official_domains(db, run_id)` 重构为解析 `project_id` 后转调它，行为不变。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/geo_monitoring/test_domain_source_type_classifier.py` 文件末尾追加（该文件已导入 `DomainSourceType`、`MonitorProject`、`Brand`、`datetime.now(timezone.utc)`、`CLASSIFIER_VERSION`；`from sqlalchemy import select, event` 若未导入则补充）：

```python
def _seed_resolve_project(db, *, official_domain: str | None = None) -> int:
    project = MonitorProject(
        project_name="域名解析测试项目",
        status="active",
        official_domain=official_domain,
    )
    db.add(project)
    db.flush()
    return project.id


def _seed_resolve_cache(db, *, domain: str, source_type: str) -> None:
    db.add(
        DomainSourceType(
            domain=domain,
            source_type=source_type,
            classification_source="llm",
            classifier_version=CLASSIFIER_VERSION,
            model_name="test-model",
            classified_at=datetime.now(timezone.utc),
        )
    )


def test_resolve_source_types_cache_then_rule_then_other(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    _seed_resolve_cache(db, domain="cached.example.com", source_type="news_media")
    db.commit()

    result = resolve_source_types_for_domains(
        db,
        project_id,
        {"cached.example.com", "bilibili.com", "unknown-example-xyz.com"},
    )
    assert result["cached.example.com"] == ("news_media", CLASSIFIER_VERSION)
    assert result["bilibili.com"] == ("content_social", None)
    assert result["unknown-example-xyz.com"] == ("other", None)


def test_resolve_source_types_official_domain_wins_over_cache(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db, official_domain="brand.example.com")
    _seed_resolve_cache(
        db, domain="brand.example.com", source_type="content_social"
    )
    db.commit()

    result = resolve_source_types_for_domains(db, project_id, {"brand.example.com"})
    assert result["brand.example.com"] == ("enterprise_official", None)


def test_resolve_source_types_brand_official_domain(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    db.add(
        Brand(
            project_id=project_id,
            brand_name="目标品牌",
            brand_type="target",
            official_domain="brand-2.example.com",
            status="active",
        )
    )
    db.commit()

    result = resolve_source_types_for_domains(db, project_id, {"brand-2.example.com"})
    assert result["brand-2.example.com"] == ("enterprise_official", None)


def test_resolve_source_types_ignores_soft_deleted_cache(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    row = DomainSourceType(
        domain="deleted.example.com",
        source_type="news_media",
        classification_source="llm",
        classifier_version=CLASSIFIER_VERSION,
        model_name="test-model",
        classified_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.flush()
    row.is_deleted = True
    db.commit()

    result = resolve_source_types_for_domains(db, project_id, {"deleted.example.com"})
    assert result["deleted.example.com"] == ("other", None)


def test_resolve_source_types_cache_lookup_is_single_query(db) -> None:
    from sqlalchemy import event

    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    _seed_resolve_cache(db, domain="a.example.com", source_type="news_media")
    _seed_resolve_cache(db, domain="b.example.com", source_type="local_life")
    db.commit()

    hits: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany) -> None:
        if "geo_domain_source_type" in str(statement):
            hits.append(str(statement))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _record)
    try:
        resolve_source_types_for_domains(
            db, project_id, {"a.example.com", "b.example.com"}
        )
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    assert len(hits) == 1
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_domain_source_type_classifier.py -k "resolve_source_types"`
Expected: 5 个用例失败，错误为 `ImportError: cannot import name 'resolve_source_types_for_domains'`（或 AttributeError）。

- [ ] **Step 3: 实现最小代码**

在 `backend/app/geo_monitoring/services/domain_source_types.py` 中：

（1）把 `_load_official_domains` 的核心逻辑提取为按 `project_id` 加载的内部函数，原 `run_id` 版本转调它：

```python
def _load_official_domains_by_project(db: Session, project_id: int) -> set[str]:
    """加载项目与 active 品牌的官网域名（规范化后）。"""
    project_domain = db.execute(
        select(MonitorProject.official_domain).where(MonitorProject.id == project_id)
    ).scalar_one_or_none()
    domains = {domain for domain in (normalize_domain(project_domain),) if domain}
    brand_domains = db.execute(
        select(Brand.official_domain).where(
            Brand.project_id == project_id,
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalars()
    for raw in brand_domains:
        if domain := normalize_domain(raw):
            domains.add(domain)
    return domains


def _load_official_domains(db: Session, run_id: int) -> set[str]:
    project_id = db.execute(
        select(MonitorRun.project_id).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if project_id is None:
        return set()
    return _load_official_domains_by_project(db, project_id)
```

（2）新增公开函数（放在 `classify_domain_by_rule` 之后）：

```python
def resolve_source_types_for_domains(
    db: Session,
    project_id: int,
    domains: set[str],
) -> dict[str, tuple[str, str | None]]:
    """批量解析域名分类（官方域名→缓存→规则→other）。

    返回 domain -> (source_type, classifier_version)；classifier_version 仅缓存命中
    时有值，官方域名/规则判定为 None。只读，不写缓存表。
    缓存查询不按 classifier_version 过滤，仅过滤软删除（与链接检查回填口径一致）。
    """
    if not domains:
        return {}
    official = _load_official_domains_by_project(db, project_id)
    cache_rows = db.execute(
        select(DomainSourceType).where(
            DomainSourceType.domain.in_(domains),
            DomainSourceType.is_deleted.is_(False),
        )
    ).all()
    cache_by_domain = {
        row.domain: (row.source_type, row.classifier_version) for row in cache_rows
    }

    result: dict[str, tuple[str, str | None]] = {}
    for domain in domains:
        if _matches_known_domain(domain, official):
            result[domain] = ("enterprise_official", None)
            continue
        if domain in cache_by_domain:
            result[domain] = cache_by_domain[domain]
            continue
        rule_type = classify_domain_by_rule(domain, official)
        if rule_type:
            result[domain] = (rule_type, None)
            continue
        result[domain] = ("other", None)
    return result
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_domain_source_type_classifier.py`
Expected: 全部通过（原 31 个用例 + 新增 5 个）。

- [ ] **Step 5: 提交（仅当用户明确要求提交时执行；否则跳过并说明）**

```bash
git add backend/app/geo_monitoring/services/domain_source_types.py backend/tests/geo_monitoring/test_domain_source_type_classifier.py
git commit -m "feat: add resolve_source_types_for_domains batch classification helper"
```

---

### Task 2: `create_works` 接入批量分类入库

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`（`create_works`）
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: Task 1 的 `resolve_source_types_for_domains(db, project_id, domains) -> dict[str, tuple[str, str | None]]`
- Produces: `create_works` / `create_works_batch` / `create_import_works` 创建的作品 `source_type` 为解析结果而非 `"other"`；`source_classifier_version` 缓存命中时写入

- [ ] **Step 1: 写失败测试**

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 中：

（1）修改文件顶部 import（`from datetime import datetime` 改为 `from datetime import datetime, timezone`；models import 增加 `DomainSourceType`）：

```python
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    DomainSourceType,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
```

（2）在 `_create_work` 帮助函数后追加：

```python
def _seed_domain_source_type(db, *, domain: str, source_type: str) -> None:
    from app.geo_monitoring.services.domain_source_types import CLASSIFIER_VERSION

    db.add(
        DomainSourceType(
            domain=domain,
            source_type=source_type,
            classification_source="llm",
            classifier_version=CLASSIFIER_VERSION,
            model_name="test-model",
            classified_at=datetime.now(timezone.utc),
        )
    )
    db.commit()
```

（3）在 `test_batch_add_list_duplicate_and_route_domain_contract` 附近追加用例：

```python
def test_batch_create_classifies_source_type_from_cache(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    created = _create_work(client, project_id, url="https://cached.example.com/article")
    assert created["source_type"] == "news_media"
    assert created["source_type_label"] == "新闻/行业媒体"


def test_batch_create_writes_classifier_version_from_cache(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    _create_work(client, project_id, url="https://cached.example.com/article")
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(TrackedWork.project_id == project_id)
        ).scalar_one()
        assert work.source_type == "news_media"
        assert work.source_classifier_version is not None


def test_batch_create_classifies_project_official_domain(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        project = db.execute(
            select(MonitorProject).where(MonitorProject.id == project_id)
        ).scalar_one()
        project.official_domain = "brand.example.com"
        db.commit()
    created = _create_work(client, project_id, url="https://brand.example.com/article")
    assert created["source_type"] == "enterprise_official"
    assert created["source_type_label"] == "企业/景区官网"


def test_batch_create_classifies_rule_domain(client, project_id) -> None:
    created = _create_work(client, project_id, url="https://www.bilibili.com/video/1")
    assert created["source_type"] == "content_social"


def test_batch_create_defaults_other_when_no_classification(
    client, project_id
) -> None:
    created = _create_work(
        client, project_id, url="https://unknown-example-xyz.com/article"
    )
    assert created["source_type"] == "other"


def test_batch_create_ignores_soft_deleted_cache(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        from app.geo_monitoring.services.domain_source_types import CLASSIFIER_VERSION

        row = DomainSourceType(
            domain="deleted.example.com",
            source_type="news_media",
            classification_source="llm",
            classifier_version=CLASSIFIER_VERSION,
            model_name="test-model",
            classified_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.flush()
        row.is_deleted = True
        db.commit()
    created = _create_work(client, project_id, url="https://deleted.example.com/a")
    assert created["source_type"] == "other"


def test_batch_create_classifies_mixed_domains(
    client, project_id, session_factory
) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "缓存命中", "url": "https://cached.example.com/a"},
                {"title": "规则命中", "url": "https://bilibili.com/v"},
                {"title": "未命中", "url": "https://unknown-example-xyz.com/c"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["created_count"] == 3
    types = {
        item["source_url"]: item["source_type"]
        for item in body["data"]["items"]
    }
    assert types["https://cached.example.com/a"] == "news_media"
    assert types["https://bilibili.com/v"] == "content_social"
    assert types["https://unknown-example-xyz.com/c"] == "other"


def test_import_classifies_source_type(client, project_id, session_factory) -> None:
    with session_factory() as db:
        _seed_domain_source_type(db, domain="cached.example.com", source_type="news_media")
    response = _upload_import_xlsx(
        client,
        project_id,
        [("https://cached.example.com/imported", "导入作品")],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["created_count"] == 1
    assert body["data"]["items"][0]["source_type"] == "news_media"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "classifies or classifier_version or default_other or soft_deleted_cache or mixed_domains"`
Expected: 新增 8 个用例失败（`source_type` 断言得到 `"other"`）。

- [ ] **Step 3: 实现最小代码**

在 `backend/app/geo_monitoring/services/work_citation_tracking.py` 中：

（1）顶部 import 增加：

```python
from app.geo_monitoring.services.domain_source_types import (
    resolve_source_types_for_domains,
)
```

（2）`create_works` 中 `existing_keys` 去重校验块之后、`created: list[TrackedWork] = []` 之前插入：

```python
    # 创建前按域名批量解析分类（单次缓存查询，无 N+1）；只读缓存表，不写回。
    source_types_by_domain = resolve_source_types_for_domains(
        db, project_id, {entry[3] for entry in prepared}
    )
```

（3）创建循环中替换硬编码：

```python
        for title, url, key, domain in prepared:
            resolved_type, classifier_version = source_types_by_domain[domain]
            work = TrackedWork(
                project_id=project_id,
                title=title,
                source_url=url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                normalized_domain=domain,
                source_name=domain,
                source_type=resolved_type,
                source_classifier_version=classifier_version,
                link_status="checking",
            )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py`
Expected: 全部通过（含新增 8 个用例）。

- [ ] **Step 5: 回归关联测试**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py`
Expected: 全部通过。

- [ ] **Step 6: 提交（仅当用户明确要求提交时执行；否则跳过并说明）**

```bash
git add backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat: classify tracked work source_type on batch create and import"
```

---

### Task 3: 监测侧 change-note

**Files:**
- Create: `docs/change-notes/work-citation-source-type-on-create.md`

**Interfaces:**
- Consumes: Task 1 / Task 2 的实现行为

- [ ] **Step 1: 编写 change-note**

创建 `docs/change-notes/work-citation-source-type-on-create.md`，参考同目录 `docs/change-notes/work-citation-works-sort-enums.md` 的结构，内容包含：

```markdown
# 作品引用追踪批量新增/导入按域名分类入库

## 变更摘要

批量新增（`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`）
与文件导入（`POST .../works/import`）创建追踪作品时，`TrackedWork.source_type`
由固定 `"other"` 变为按域名自动分类入库：项目/品牌官方域名 → `geo_domain_source_type`
缓存表 → 确定性规则 → `other`；缓存命中时同步写入 `source_classifier_version`。
链接检查（200 成功后按缓存表回填）路径不变。

## 接口影响

- 无新增/修改接口、请求字段或响应字段；创建响应 `source_type` / `source_type_label`
  自创建起即返回真实分类，不再固定 `"other"`。
- 分类优先级与 Run 分析阶段 `classify_run_source_types` 一致
  （官方域名 > 缓存 > 规则 > other）；缓存查询不按分类器版本过滤，与链接检查口径一致。
- 创建路径只读 `geo_domain_source_type`，不写回缓存表。

## 数据与流程

- 无表结构变化，无 migration。
- `source_classifier_version` 仅在缓存命中时写入；官方域名/规则判定为 NULL。

## 自动化测试

- `test_domain_source_type_classifier.py` 新增 `resolve_source_types_for_domains`
  单测：缓存/规则/other 优先级、官方域名优先于缓存、品牌官方域名、软删缓存不采纳、
  缓存单次查询。
- `test_work_citation_tracking_api.py` 新增批量创建与导入链路用例：缓存命中、
  官方域名、规则命中、未命中 other、软删缓存、混合域名、classifier_version 写入。
- 回归 `test_work_citation_projection_api.py`、`test_work_link_checker.py`。

## 文档影响

- `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 与监测侧总文档由集成阶段统一同步。
```

- [ ] **Step 2: 文档检查**

Run: `git diff --check`
Expected: 无输出（无空白错误）；确认 change-note 与实现一致、无敏感信息。

- [ ] **Step 3: 全量回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring`
Expected: 全部通过。

- [ ] **Step 4: 提交（仅当用户明确要求提交时执行；否则跳过并说明）**

```bash
git add docs/change-notes/work-citation-source-type-on-create.md
git commit -m "docs: add change note for work citation source_type classification on create"
```

---

## 自审记录

- **Spec 覆盖**：设计文档全部变更点均有对应任务——`resolve_source_types_for_domains`（Task 1）、`_load_official_domains` 重构（Task 1 Step 3）、`create_works` 接入（Task 2）、测试覆盖（Task 1/2 各用例）、change-note（Task 3）。明确不做的范围（不写回、无 migration、不动 link checker/前端/总文档）在 Global Constraints 与各任务中未越界。
- **占位符扫描**：无 TBD/TODO；每个代码步骤均给出可直接执行的代码。
- **类型一致性**：`resolve_source_types_for_domains` 返回类型 `dict[str, tuple[str, str | None]]` 在 Task 1（定义与测试）与 Task 2（解包 `resolved_type, classifier_version`）中一致；`source_type` 枚举值、label（`news_media`→"新闻/行业媒体"、`enterprise_official`→"企业/景区官网"、`content_social`→"内容社区/社交媒体"）均与 `metadata.py` `_SOURCE_TYPE_ITEMS` 核对一致。

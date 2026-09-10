# 作品批量状态查询与 URL 修改 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在作品引用追踪监测域新增批量状态查询与批量 URL 原子修改接口，并保证作品主表、有效 URL 别名、链接检查状态和引用投影一致。

**Architecture:** 两个接口继续挂载在项目级 `citation-tracking/works` 资源下，由 Pydantic Schema 固定批量大小和响应形状。Service 使用项目/租户过滤的集合查询完成读取，使用按 `work_id` 升序的行锁和单事务完成 URL 替换；事务提交后再投递链接检查和投影 dispatcher。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、Pytest、SQLite 测试数据库、现有 Dramatiq Actor/作品投影服务。

**Spec:** `docs/superpowers/specs/2026-09-10-work-batch-status-and-url-update-design.md`

## Global Constraints

- 标准前缀为 `/api/geo-monitoring`，兼容前缀为 `/api/v1/geo-monitoring`；不得恢复 `/api/geo-generate/.../citation-tracking`。
- 两个请求批量上限均为 100，空数组和超限由 Pydantic 拒绝。
- 批量状态查询成功项只能包含 `work_id`、`title`、`url`、`link_status`，顺序与请求一致。
- URL 修改采用整批原子事务，任一项失败时不得产生部分写入。
- 所有项目和作品查询必须同时执行项目、租户和 `is_deleted=false` 校验；不可见资源统一返回 `40400`。
- URL 匹配继续复用 `build_citation_url_match_key`，不得引入新的规范化逻辑。
- 改变作品匹配集合前必须按 `work_id` 升序锁定 `TrackedWork`，再操作 WorkProjectionState。
- 数据库事务内不得执行公网请求、Broker 调用或 LLM 调用。
- 域名变化时使用 `resolve_source_types_for_domains` 执行“官方域名→缓存→规则→other”的确定性解析；不在请求中同步调用 LLM，也不新增异步 LLM Actor。该选择优先满足设计文档“不同步等待 LLM 分类”的约束。
- 不新增数据库表、字段、索引或 Alembic migration。
- 实现阶段新增 `docs/change-notes/work-batch-status-and-url-update.md` 并更新作品引用追踪前端对接文档；功能分支不修改监测总 API 文档和原型/API 映射总文档。
- 后端命令必须显式使用 `backend\.venv\Scripts\python.exe` 或同目录可执行文件。
- 未经用户授权不得创建、切换、提交、合并或推送分支；每个任务以审查检查点结束，不执行 `git commit`。

## File Structure

| 文件 | 职责与改动边界 |
| --- | --- |
| `backend/app/geo_monitoring/work_citation_schemas.py` | 定义两个请求体、轻量状态项、两个 data 模型和两个统一响应模型 |
| `backend/app/geo_monitoring/api/work_citation_tracking.py` | 注册两个路由，只做 Schema/依赖注入和 `success(...)` 包装 |
| `backend/app/geo_monitoring/services/work_citation_tracking.py` | 集合读取、批次校验、升序锁、URL/别名/状态原子写入、投影请求和提交后投递 |
| `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` | 公开契约、原子性、隔离、去重、异步投递、投影代际与 OpenAPI 测试 |
| `docs/change-notes/work-batch-status-and-url-update.md` | 监测侧接口契约、实现影响与实际验证结果 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | 调用路径、请求/响应、错误处理与刷新建议 |

---

### Task 1: 实现批量作品状态查询

**Files:**

- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py:44-137`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:90-94,389-397`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:98-184,854-880`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py:15-81`

**Interfaces:**

- Consumes: `_get_project(db, project_id)`、`_work_conditions(project_id)`、`TrackedWork`、`ResponseModel`、`success`。
- Produces: `TrackedWorkBatchStatusRequest`、`TrackedWorkBatchStatusItem`、`TrackedWorkBatchStatusData`、`TrackedWorkBatchStatusResponse`、`get_works_status_batch(db, project_id, work_ids) -> dict`、`POST .../works/status/batch`。

- [ ] **Step 1: 写成功、顺序和全有或全无测试**

在 `_create_work` 后加入：

```python
def test_batch_work_status_returns_requested_order_and_exact_fields(
    client, project_id, session_factory
) -> None:
    first = _create_work(
        client, project_id, url="https://example.com/status/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://example.com/status/second", title="作品二"
    )
    with session_factory() as db:
        db.get(TrackedWork, first["id"]).link_status = "invalid"
        db.get(TrackedWork, second["id"]).link_status = "normal"
        db.commit()

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/status/batch",
        json={"work_ids": [second["id"], first["id"]]},
    )
    body = response.json()
    assert body["code"] == 0, body
    assert [item["work_id"] for item in body["data"]["items"]] == [
        second["id"], first["id"]
    ]
    assert body["data"]["items"][0] == {
        "work_id": second["id"],
        "title": "作品二",
        "url": "https://example.com/status/second",
        "link_status": "normal",
    }
    assert set(body["data"]["items"][1]) == {
        "work_id", "title", "url", "link_status"
    }


def test_batch_work_status_rejects_partial_result(client, project_id) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/status/visible"
    )
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/status/batch",
        json={"work_ids": [work["id"], work["id"] + 10_000]},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 40400
    assert response.json()["data"] is None
```

- [ ] **Step 2: 运行新测试并确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_work_status_returns_requested_order_and_exact_fields backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_work_status_rejects_partial_result
```

Expected: 两个测试均因路由尚未注册而失败。

- [ ] **Step 3: 新增轻量查询 Schema**

把 `Annotated` 加入 `typing` 导入、把 `ConfigDict` 加入 Pydantic 导入，并新增：

```python
class TrackedWorkBatchStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_ids: list[Annotated[int, Field(ge=1)]] = Field(
        min_length=1, max_length=100
    )


class TrackedWorkBatchStatusItem(BaseModel):
    work_id: int
    title: str
    url: str
    link_status: Literal["checking", "normal", "invalid", "unknown"]


class TrackedWorkBatchStatusData(BaseModel):
    items: list[TrackedWorkBatchStatusItem]


TrackedWorkBatchStatusResponse = ResponseModel[TrackedWorkBatchStatusData]
```

- [ ] **Step 4: 新增批量错误、集合加载和显式序列化**

在 `_get_work` 附近加入：

```python
def _batch_row_error(
    row_no: int,
    *,
    field: str,
    reason: str,
    message: str,
    code: int = 42215,
    status_code: int = 200,
) -> BusinessException:
    return BusinessException(
        "作品批次校验失败",
        code=code,
        status_code=status_code,
        data={"errors": [{
            "row_no": row_no,
            "field": field,
            "reason": reason,
            "message": f"第 {row_no} 项：{message}",
        }]},
    )


def _require_unique_work_ids(work_ids: list[int]) -> None:
    seen: set[int] = set()
    for row_no, work_id in enumerate(work_ids, start=1):
        if work_id in seen:
            raise _batch_row_error(
                row_no,
                field="work_id",
                reason="duplicate_work_id",
                message="work_id 在本批次内重复",
            )
        seen.add(work_id)


def _load_works_by_ids(
    db: Session,
    project_id: int,
    work_ids: list[int],
    *,
    for_update: bool = False,
) -> dict[int, TrackedWork]:
    statement = (
        select(TrackedWork)
        .where(TrackedWork.id.in_(work_ids), *_work_conditions(project_id))
        .order_by(TrackedWork.id.asc())
    )
    if for_update:
        statement = statement.with_for_update()
    works = list(db.execute(statement).scalars().all())
    if len(works) != len(work_ids):
        raise BusinessException("部分追踪作品不存在", code=40400)
    return {work.id: work for work in works}


def _serialize_work_status_item(work: TrackedWork) -> dict:
    return {
        "work_id": work.id,
        "title": work.title,
        "url": work.source_url,
        "link_status": work.link_status,
    }


def get_works_status_batch(
    db: Session, project_id: int, work_ids: list[int]
) -> dict:
    _get_project(db, project_id)
    _require_unique_work_ids(work_ids)
    works_by_id = _load_works_by_ids(db, project_id, work_ids)
    return {"items": [
        _serialize_work_status_item(works_by_id[work_id])
        for work_id in work_ids
    ]}
```

- [ ] **Step 5: 注册查询路由**

导入新 Schema，并在动态 `/works/{work_id}` 路由之前加入：

```python
@router.post(
    "/projects/{project_id}/citation-tracking/works/status/batch",
    summary="批量查询作品状态",
    response_model=TrackedWorkBatchStatusResponse,
)
def get_tracked_works_status_batch(
    payload: TrackedWorkBatchStatusRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    return success(service.get_works_status_batch(db, project_id, payload.work_ids))
```

- [ ] **Step 6: 运行测试并确认 Green**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_work_status_returns_requested_order_and_exact_fields backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_work_status_rejects_partial_result
```

Expected: `2 passed`。

- [ ] **Step 7: 审查 Task 1 diff，不提交**

Run:

```powershell
git diff --check
git diff -- backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/app/geo_monitoring/api/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
```

Expected: `git diff --check` 无输出；diff 只包含 Task 1。未经授权不执行 commit。

---

### Task 2: 实现 URL 批量替换的核心原子事务

**Files:**

- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py:119-137,850-930`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:90-130,389-400`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:1-60,167-520`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py:15-100`

**Interfaces:**

- Consumes: Task 1 的批量 helpers；现有 `build_citation_url_match_key`、`resolve_source_types_for_domains`、`stamp_tenant_fields`、`stamp_updated_by`、`_alias_conditions`。
- Produces: `TrackedWorkUrlUpdateItem`、`TrackedWorkBatchUrlUpdateRequest`、`TrackedWorkBatchUrlUpdateData`、`TrackedWorkBatchUrlUpdateResponse`、`update_work_urls_batch(db, project_id, items) -> dict`、`PATCH .../works/urls/batch`。

- [ ] **Step 1: 写主表、别名和链接状态一致性测试**

加入：

```python
def test_batch_update_work_urls_replaces_primary_urls_and_active_aliases(
    client, project_id, session_factory, monkeypatch
) -> None:
    first = _create_work(
        client, project_id, url="https://old.example.com/works/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://old.example.com/works/second", title="作品二"
    )
    redirect_key = build_citation_url_match_key(
        "https://redirect.example.com/works/first"
    )
    assert redirect_key is not None
    with session_factory() as db:
        work = db.get(TrackedWork, first["id"])
        work.link_status = "normal"
        work.last_http_status = 200
        work.last_checked_at = datetime.now(timezone.utc)
        work.consecutive_failures = 2
        work.resolved_url = redirect_key.normalized_url
        work.canonical_url = redirect_key.normalized_url
        db.add(TrackedWorkUrlAlias(
            project_id=project_id,
            work_id=first["id"],
            alias_type="redirect",
            url=redirect_key.normalized_url,
            normalized_url=redirect_key.normalized_url,
            url_match_version=redirect_key.version,
            url_match_hash=redirect_key.sha256,
            discovered_at=datetime.now(timezone.utc),
        ))
        db.commit()

    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda _work_id: None,
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={"items": [
            {"work_id": second["id"], "url": "https://new.example.com/works/second"},
            {"work_id": first["id"], "url": "https://new.example.com/works/first"},
        ]},
    )
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["updated_count"] == 2
    assert [item["work_id"] for item in body["data"]["items"]] == [
        second["id"], first["id"]
    ]
    assert all(item["link_status"] == "checking" for item in body["data"]["items"])

    with session_factory() as db:
        stored = db.get(TrackedWork, first["id"])
        assert stored.source_url == "https://new.example.com/works/first"
        assert stored.normalized_url == "https://new.example.com/works/first"
        assert stored.normalized_domain == "new.example.com"
        assert stored.source_name == "new.example.com"
        assert stored.link_status == "checking"
        assert stored.last_http_status is None
        assert stored.last_checked_at is None
        assert stored.consecutive_failures == 0
        assert stored.resolved_url is None
        assert stored.canonical_url is None
        aliases = list(db.execute(
            select(TrackedWorkUrlAlias).where(
                TrackedWorkUrlAlias.work_id == first["id"]
            )
        ).scalars())
        active = [alias for alias in aliases if not alias.is_deleted]
        assert len(active) == 1
        assert active[0].alias_type == "submitted"
        assert active[0].url == "https://new.example.com/works/first"
        assert all(alias.deleted_at is not None for alias in aliases if alias.is_deleted)


def test_batch_update_work_url_reclassifies_changed_domain_without_llm(
    client, project_id, session_factory, monkeypatch
) -> None:
    work = _create_work(
        client, project_id, url="https://old.example.com/classify", title="分类作品"
    )
    with session_factory() as db:
        _seed_domain_source_type(
            db,
            domain="cached.example.com",
            source_type="news_media",
        )
    monkeypatch.setattr(
        work_citation_tracking,
        "create_agent_llm_client",
        lambda *args, **kwargs: pytest.fail("URL 更新接口不得同步调用 LLM"),
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={"items": [{
            "work_id": work["id"],
            "url": "https://cached.example.com/new-location",
        }]},
    ).json()
    assert response["code"] == 0, response
    with session_factory() as db:
        stored = db.get(TrackedWork, work["id"])
        assert stored.source_type == "news_media"
        assert stored.normalized_domain == "cached.example.com"
```

- [ ] **Step 2: 运行核心修改测试并确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_update_work_urls_replaces_primary_urls_and_active_aliases backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_update_work_url_reclassifies_changed_domain_without_llm
```

Expected: 两个测试均因 `PATCH` 路由不存在而失败。

- [ ] **Step 3: 新增 URL 修改 Schema**

```python
class TrackedWorkUrlUpdateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_id: int = Field(ge=1)
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def strip_url(cls, value: str) -> str:
        return _strip_required(value)


class TrackedWorkBatchUrlUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[TrackedWorkUrlUpdateItem] = Field(min_length=1, max_length=100)


class TrackedWorkBatchUrlUpdateData(BaseModel):
    updated_count: int
    items: list[TrackedWorkBatchStatusItem]
    link_check_queued: bool
    projection_pending_count: int


TrackedWorkBatchUrlUpdateResponse = ResponseModel[TrackedWorkBatchUrlUpdateData]
```

- [ ] **Step 4: 新增 URL 预处理和批次去重**

把 `TrackedWorkUrlUpdateItem` 加入 service 导入，并新增：

```python
@dataclass(frozen=True, slots=True)
class _PreparedWorkUrlUpdate:
    row_no: int
    work_id: int
    url: str
    key: CitationUrlMatchKey
    domain: str


def _url_key_tuple(key: CitationUrlMatchKey) -> tuple[int, str, str]:
    return key.version, key.sha256, key.normalized_url


def _prepare_work_url_updates(
    items: list[TrackedWorkUrlUpdateItem],
) -> list[_PreparedWorkUrlUpdate]:
    _require_unique_work_ids([item.work_id for item in items])
    seen_urls: set[tuple[int, str, str]] = set()
    prepared: list[_PreparedWorkUrlUpdate] = []
    for row_no, item in enumerate(items, start=1):
        key = build_citation_url_match_key(item.url)
        if key is None:
            raise _batch_row_error(
                row_no, field="url", reason="invalid_url", message="作品链接无效"
            )
        dedupe_key = _url_key_tuple(key)
        if dedupe_key in seen_urls:
            raise _batch_row_error(
                row_no,
                field="url",
                reason="duplicate_url_in_batch",
                message="作品链接在本批次内重复",
            )
        seen_urls.add(dedupe_key)
        hostname = urlsplit(key.normalized_url).hostname
        if hostname is None:
            raise _batch_row_error(
                row_no, field="url", reason="invalid_url", message="作品链接无效"
            )
        prepared.append(_PreparedWorkUrlUpdate(
            row_no=row_no,
            work_id=item.work_id,
            url=item.url,
            key=key,
            domain=hostname.lower(),
        ))
    return prepared
```

- [ ] **Step 5: 新增别名集合查询、冲突检查和状态重置**

```python
def _reset_work_link_check_state(work: TrackedWork) -> None:
    work.link_status = "checking"
    work.last_http_status = None
    work.last_checked_at = None
    work.next_check_at = None
    work.link_check_dispatch_token = None
    work.consecutive_failures = 0
    work.check_error_code = None
    work.resolved_url = None
    work.canonical_url = None


def _load_relevant_active_aliases(
    db: Session,
    project_id: int,
    prepared: list[_PreparedWorkUrlUpdate],
) -> list[TrackedWorkUrlAlias]:
    work_ids = [item.work_id for item in prepared]
    hashes = [item.key.sha256 for item in prepared]
    return list(db.execute(
        select(TrackedWorkUrlAlias).where(
            *_alias_conditions(project_id),
            or_(
                TrackedWorkUrlAlias.work_id.in_(work_ids),
                TrackedWorkUrlAlias.url_match_hash.in_(hashes),
            ),
        )
    ).scalars().all())


def _raise_on_alias_conflict(
    prepared: list[_PreparedWorkUrlUpdate],
    aliases: list[TrackedWorkUrlAlias],
) -> None:
    for item in prepared:
        target = _url_key_tuple(item.key)
        if any(
            alias.work_id != item.work_id
            and (alias.url_match_version, alias.url_match_hash, alias.normalized_url)
            == target
            for alias in aliases
        ):
            raise _batch_row_error(
                item.row_no,
                field="url",
                reason="duplicate_in_project",
                message="作品链接已在当前项目追踪",
                code=40944,
                status_code=409,
            )
```

同匹配键更新使用以下 helper；返回 `True` 表示缺失该匹配键的有效 alias，需要在统一 `flush` 后补建 submitted，并把该作品加入 `changed_ids` 触发修复性投影：

```python
def _prepare_same_key_submitted_alias(
    aliases: list[TrackedWorkUrlAlias],
    *,
    key: CitationUrlMatchKey,
    url: str,
    deleted_at: datetime,
) -> bool:
    target = _url_key_tuple(key)
    matching = next(
        (
            alias
            for alias in aliases
            if (alias.url_match_version, alias.url_match_hash, alias.normalized_url)
            == target
        ),
        None,
    )
    if matching is not None:
        matching.alias_type = "submitted"
        matching.url = url
        stamp_updated_by(matching)
        for alias in aliases:
            if alias is matching or alias.alias_type != "submitted":
                continue
            alias.is_deleted = True
            alias.deleted_at = deleted_at
            stamp_updated_by(alias)
        return False

    for alias in aliases:
        if alias.alias_type != "submitted":
            continue
        alias.is_deleted = True
        alias.deleted_at = deleted_at
        stamp_updated_by(alias)
    return True
```

- [ ] **Step 6: 实现主表与别名两阶段原子替换**

实现以下流程，保持一次目标作品查询、一次相关 alias 查询：

```python
def update_work_urls_batch(
    db: Session,
    project_id: int,
    items: list[TrackedWorkUrlUpdateItem],
) -> dict:
    _get_project(db, project_id)
    prepared = _prepare_work_url_updates(items)
    works_by_id = _load_works_by_ids(
        db,
        project_id,
        [item.work_id for item in prepared],
        for_update=True,
    )
    aliases = _load_relevant_active_aliases(db, project_id, prepared)
    _raise_on_alias_conflict(prepared, aliases)
    aliases_by_work: dict[int, list[TrackedWorkUrlAlias]] = defaultdict(list)
    for alias in aliases:
        if alias.work_id in works_by_id:
            aliases_by_work[alias.work_id].append(alias)

    changed_ids: set[int] = set()
    domain_changed_ids: set[int] = set()
    deleted_at = now_store()
    for item in prepared:
        work = works_by_id[item.work_id]
        old_key = (
            work.url_match_version,
            work.url_match_hash,
            work.normalized_url,
        )
        if old_key != _url_key_tuple(item.key):
            changed_ids.add(item.work_id)
            for alias in aliases_by_work[item.work_id]:
                alias.is_deleted = True
                alias.deleted_at = deleted_at
                stamp_updated_by(alias)
        else:
            if _prepare_same_key_submitted_alias(
                aliases_by_work[item.work_id],
                key=item.key,
                url=item.url,
                deleted_at=deleted_at,
            ):
                changed_ids.add(item.work_id)

        if work.normalized_domain != item.domain:
            domain_changed_ids.add(item.work_id)
            work.normalized_domain = item.domain
            work.source_name = item.domain
        work.source_url = item.url
        work.normalized_url = item.key.normalized_url
        work.url_match_version = item.key.version
        work.url_match_hash = item.key.sha256
        _reset_work_link_check_state(work)
        stamp_updated_by(work)

    db.flush()
    for item in prepared:
        if item.work_id not in changed_ids:
            continue
        alias = TrackedWorkUrlAlias(
            project_id=project_id,
            work_id=item.work_id,
            alias_type="submitted",
            url=item.url,
            normalized_url=item.key.normalized_url,
            url_match_version=item.key.version,
            url_match_hash=item.key.sha256,
            discovered_at=now_store(),
        )
        stamp_tenant_fields(alias)
        db.add(alias)

    domains = {
        item.domain for item in prepared if item.work_id in domain_changed_ids
    }
    source_types = resolve_source_types_for_domains(db, project_id, domains)
    for item in prepared:
        if item.work_id not in domain_changed_ids:
            continue
        source_type, classifier_version = source_types[item.domain]
        works_by_id[item.work_id].source_type = source_type
        works_by_id[item.work_id].source_classifier_version = classifier_version
```

同匹配键且 alias 完整时不改变匹配集合；缺失匹配 alias 时由 helper 修复并进入 `changed_ids`，确保后续投影覆盖修复后的匹配集合。

- [ ] **Step 7: 完成 commit、并发异常映射和基础返回**

```python
    runtime_settings = get_settings()
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _batch_row_error(
            1,
            field="url",
            reason="duplicate_concurrent",
            message="作品链接已由并发请求占用，请刷新后重试",
            code=40944,
            status_code=409,
        ) from exc

    return {
        "updated_count": len(prepared),
        "items": [
            _serialize_work_status_item(works_by_id[item.work_id])
            for item in prepared
        ],
        "link_check_queued": False,
        "projection_pending_count": 0,
    }
```

- [ ] **Step 8: 注册 PATCH 路由**

```python
@router.patch(
    "/projects/{project_id}/citation-tracking/works/urls/batch",
    summary="批量修改作品 URL",
    response_model=TrackedWorkBatchUrlUpdateResponse,
)
def update_tracked_work_urls_batch(
    payload: TrackedWorkBatchUrlUpdateRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    return success(service.update_work_urls_batch(db, project_id, payload.items))
```

- [ ] **Step 9: 运行核心测试并确认 Green**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_update_work_urls_replaces_primary_urls_and_active_aliases backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_update_work_url_reclassifies_changed_domain_without_llm
```

Expected: `2 passed`。

- [ ] **Step 10: 审查 Task 2 diff，不提交**

Run:

```powershell
git diff --check
git diff -- backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/app/geo_monitoring/api/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
```

Expected: 无 migration 或生成域改动；未经授权不执行 commit。

---

### Task 3: 接入链接检查和作品引用投影代际

**Files:**

- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py:2311-2595`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:184-520,2152-2250`

**Interfaces:**

- Consumes: Task 2 的 `update_work_urls_batch` 与 `changed_ids`；现有 `request_work_projection`、`check_tracked_work_link.send`、`kick_work_citation_projection_dispatch`。
- Produces: `url_updated/P2/rebuild` 投影请求、提交后链接检查投递、真实 `link_check_queued` 与 `projection_pending_count`。

- [ ] **Step 1: 写匹配键变化和幂等重试测试**

加入：

```python
def test_batch_url_update_advances_projection_only_when_match_key_changes(
    client, project_id, session_factory, monkeypatch
) -> None:
    from app.geo_monitoring.models import WorkCitationWorkProjectionState

    _enable_work_projection(monkeypatch)
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda _work_id: None,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_dispatch."
        "kick_work_citation_projection_dispatch",
        lambda: None,
    )
    try:
        created = _create_work(
            client, project_id, url="https://example.com/projection/original"
        )
        work_id = created["id"]
        changed = client.patch(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
            json={"items": [{
                "work_id": work_id,
                "url": "https://example.com/projection/changed",
            }]},
        ).json()
        assert changed["code"] == 0, changed
        assert changed["data"]["projection_pending_count"] == 1
        with session_factory() as db:
            state = db.execute(select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )).scalar_one()
            assert state.requested_generation == 2
            assert state.request_reason == "url_updated"
            assert state.operation == "rebuild"
            assert state.priority == 2
            generation = state.requested_generation

        same_key = client.patch(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
            json={"items": [{
                "work_id": work_id,
                "url": "https://EXAMPLE.com/projection/changed#display",
            }]},
        ).json()
        assert same_key["code"] == 0, same_key
        assert same_key["data"]["projection_pending_count"] == 0
        with session_factory() as db:
            state = db.execute(select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )).scalar_one()
            assert state.requested_generation == generation
    finally:
        from app.core.config import get_settings
        get_settings.cache_clear()
```

- [ ] **Step 2: 写 Broker 失败不回滚测试**

```python
def test_batch_url_update_link_check_send_failure_keeps_committed_change(
    client, project_id, session_factory, monkeypatch
) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/update/send-old"
    )

    def _send_fails(_work_id: int) -> None:
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        _send_fails,
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={"items": [{
            "work_id": work["id"],
            "url": "https://example.com/update/send-new",
        }]},
    ).json()
    assert response["code"] == 0, response
    assert response["data"]["link_check_queued"] is False
    with session_factory() as db:
        stored = db.get(TrackedWork, work["id"])
        assert stored.source_url == "https://example.com/update/send-new"
        assert stored.link_status == "checking"
```

- [ ] **Step 3: 运行新测试并确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_url_update_advances_projection_only_when_match_key_changes backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_url_update_link_check_send_failure_keeps_committed_change
```

Expected: 投影计数/代际或 `link_check_queued` 断言失败。

- [ ] **Step 4: 在 commit 前创建更高代投影请求**

在所有作品行已升序锁定后加入：

```python
runtime_settings = get_settings()
projection_pending_count = 0
projection_trigger = (
    runtime_settings.WORK_CITATION_TRACKING_ENABLED
    and runtime_settings.WORK_CITATION_PROJECTION_ENABLED
)
if projection_trigger:
    from app.geo_monitoring.services.work_citation_projection_state import (
        request_work_projection,
    )

    for work_id in sorted(changed_ids):
        request_work_projection(
            db,
            works_by_id[work_id],
            reason="url_updated",
            operation="rebuild",
            priority=2,
        )
        projection_pending_count += 1
```

相同匹配键的项不进入 `changed_ids`，不得推进 generation。

- [ ] **Step 5: 在 commit 后投递链接检查并 kick dispatcher**

把 Task 2 的固定返回替换为：

```python
link_check_queued = False
if (
    runtime_settings.WORK_CITATION_TRACKING_ENABLED
    and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
):
    from app.worker.actors.work_link_check import check_tracked_work_link

    try:
        for item in prepared:
            check_tracked_work_link.send(item.work_id)
        link_check_queued = True
    except Exception:
        logger.exception("failed to enqueue updated tracked work link checks")

if projection_pending_count:
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        kick_work_citation_projection_dispatch,
    )
    try:
        kick_work_citation_projection_dispatch()
    except Exception:
        logger.exception("failed to kick updated work citation projection")

return {
    "updated_count": len(prepared),
    "items": [
        _serialize_work_status_item(works_by_id[item.work_id])
        for item in prepared
    ],
    "link_check_queued": link_check_queued,
    "projection_pending_count": projection_pending_count,
}
```

不得把 `send` 或 `kick` 移到 `db.commit()` 前。

- [ ] **Step 6: 运行新测试并确认 Green**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_url_update_advances_projection_only_when_match_key_changes backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_url_update_link_check_send_failure_keeps_committed_change
```

Expected: `2 passed`。

- [ ] **Step 7: 运行既有创建、删除和投影回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_create_keeps_checking_and_recovery_scan_repairs_enqueue_failure backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_create_returns_processing_projection_and_pending_count backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_delete_locks_work_row_writes_higher_generation_purge_recoverable_after_kick_failure
```

Expected: `3 passed`。

- [ ] **Step 8: 审查 Task 3 diff，不提交**

Run:

```powershell
git diff --check
git diff -- backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
```

Expected: 投影请求在提交前，Broker/dispatcher 调用在提交后；未经授权不执行 commit。

---

### Task 4: 完成批量校验、隔离、并发和 OpenAPI 契约

**Files:**

- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py:44-95,732-930,2188-2275`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:90-140`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:167-560`

**Interfaces:**

- Consumes: Tasks 1–3 的两个公开接口和批量错误 helpers。
- Produces: `422/42215/40400/40944` 完整契约、跨项目/租户保护、并发冲突回滚、标准/v1 路由和准确 OpenAPI 模型。

- [ ] **Step 1: 写结构和批次校验参数化测试**

```python
@pytest.mark.parametrize(
    ("path", "method", "payload", "expected_code", "expected_reason"),
    [
        ("status/batch", "post", {"work_ids": []}, 422, None),
        ("status/batch", "post", {"work_ids": [1, 1]}, 42215, "duplicate_work_id"),
        (
            "urls/batch",
            "patch",
            {"items": [{"work_id": 1, "url": "ftp://example.com/a"}]},
            42215,
            "invalid_url",
        ),
        (
            "urls/batch",
            "patch",
            {"items": [
                {"work_id": 1, "url": "https://example.com/a"},
                {"work_id": 1, "url": "https://example.com/b"},
            ]},
            42215,
            "duplicate_work_id",
        ),
        (
            "urls/batch",
            "patch",
            {"items": [
                {"work_id": 1, "url": "https://EXAMPLE.com/a#one"},
                {"work_id": 2, "url": "https://example.com/a#two"},
            ]},
            42215,
            "duplicate_url_in_batch",
        ),
    ],
)
def test_work_batch_endpoints_validate_payloads(
    client,
    project_id,
    path,
    method,
    payload,
    expected_code,
    expected_reason,
) -> None:
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    body = response.json()
    assert body["code"] == expected_code, body
    if expected_reason is not None:
        assert body["data"]["errors"][0]["reason"] == expected_reason


@pytest.mark.parametrize("path", ["status/batch", "urls/batch"])
def test_work_batch_endpoints_reject_more_than_100_items(
    client, project_id, path
) -> None:
    if path == "status/batch":
        method = "post"
        payload = {"work_ids": list(range(1, 102))}
    else:
        method = "patch"
        payload = {"items": [
            {"work_id": index, "url": f"https://example.com/{index}"}
            for index in range(1, 102)
        ]}
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    assert response.json()["code"] == 422
```

- [ ] **Step 2: 写 URL 占用、交换拒绝和整批回滚测试**

```python
def test_batch_url_update_rejects_swap_and_rolls_back_all_items(
    client, project_id, session_factory
) -> None:
    first = _create_work(
        client, project_id, url="https://example.com/swap/first", title="作品一"
    )
    second = _create_work(
        client, project_id, url="https://example.com/swap/second", title="作品二"
    )
    response = client.patch(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch",
        json={"items": [
            {"work_id": first["id"], "url": second["source_url"]},
            {"work_id": second["id"], "url": first["source_url"]},
        ]},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40944
    assert body["data"]["errors"][0]["reason"] == "duplicate_in_project"
    with session_factory() as db:
        assert db.get(TrackedWork, first["id"]).source_url == first["source_url"]
        assert db.get(TrackedWork, second["id"]).source_url == second["source_url"]
```

再在同一测试组中创建第三件作品的 active `redirect` alias，把目标 URL 指向该 alias，断言 HTTP 409 + `40944`，且其他请求项没有变化。

- [ ] **Step 3: 写跨项目、软删除和租户隔离测试**

```python
@pytest.mark.parametrize("method", ["post", "patch"])
def test_work_batch_endpoints_reject_cross_project_work(
    client, project_id, session_factory, method
) -> None:
    work = _create_work(
        client, project_id, url="https://example.com/batch-isolation/source"
    )
    other_project_id = _create_project(
        session_factory, name="批量接口隔离项目"
    )
    if method == "post":
        path = "status/batch"
        payload = {"work_ids": [work["id"]]}
    else:
        path = "urls/batch"
        payload = {"items": [{
            "work_id": work["id"],
            "url": "https://example.com/batch-isolation/changed",
        }]}
    response = getattr(client, method)(
        f"/api/geo-monitoring/projects/{other_project_id}/citation-tracking/works/{path}",
        json=payload,
    )
    assert response.json()["code"] == 40400
```

租户测试沿用 `auth_enabled_client` 和 `tenant-a-token`：创建 tenant 100 项目及作品后，把作品和别名的 `tenant_id` 改为 200；分别调用两个接口，断言 `40400` 且主 URL 未变化。软删除测试先调用现有 DELETE，再用两个批量接口访问该 ID，断言 `40400`。

- [ ] **Step 4: 更新 OpenAPI、双前缀和功能开关测试**

向 `test_citation_tracking_openapi_exposes_typed_json_and_file_responses` 的 `json_operations` 加入：

```python
("post", f"{base}/works/status/batch"),
("patch", f"{base}/works/urls/batch"),
```

新增精确 Schema 测试：

```python
def test_work_batch_openapi_uses_explicit_models(client) -> None:
    openapi = client.get("/openapi.json").json()
    paths = openapi["paths"]
    base = "/api/geo-monitoring/projects/{project_id}/citation-tracking/works"
    status_operation = paths[f"{base}/status/batch"]["post"]
    update_operation = paths[f"{base}/urls/batch"]["patch"]
    assert status_operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TrackedWorkBatchStatusRequest"
    }
    assert update_operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TrackedWorkBatchUrlUpdateRequest"
    }
    item_schema = openapi["components"]["schemas"]["TrackedWorkBatchStatusItem"]
    assert set(item_schema["properties"]) == {
        "work_id", "title", "url", "link_status"
    }
```

向功能开关参数表加入：

```python
("post", "works/status/batch", {"json": {"work_ids": [1]}}),
(
    "patch",
    "works/urls/batch",
    {"json": {"items": [{"work_id": 1, "url": "https://example.com/a"}]}},
),
```

另用 `/api/v1/geo-monitoring` 分别调用两个接口并断言成功；用 `/api/geo-generate` 调用并断言 HTTP 404。

- [ ] **Step 5: 写并发唯一冲突映射测试**

```python
def test_batch_url_update_maps_concurrent_unique_conflict(
    db, project_id, monkeypatch
) -> None:
    from sqlalchemy.exc import IntegrityError

    from app.geo_monitoring.work_citation_schemas import TrackedWorkUrlUpdateItem

    created = work_citation_tracking.create_works(
        db,
        project_id,
        [TrackedWorkCreateInput(
            title="并发冲突作品",
            url="https://example.com/concurrent/original",
        )],
    )
    work_id = created["items"][0]["work_id"]
    original_commit = type(db).commit

    def _raise_integrity_error(_session) -> None:
        raise IntegrityError("INSERT", {}, RuntimeError("duplicate"))

    monkeypatch.setattr(type(db), "commit", _raise_integrity_error)
    try:
        with pytest.raises(BusinessException) as exc_info:
            work_citation_tracking.update_work_urls_batch(
                db,
                project_id,
                [TrackedWorkUrlUpdateItem(
                    work_id=work_id,
                    url="https://example.com/concurrent/changed",
                )],
            )
    finally:
        monkeypatch.setattr(type(db), "commit", original_commit)

    assert exc_info.value.code == 40944
    assert exc_info.value.status_code == 409
    assert exc_info.value.data["errors"][0]["reason"] == "duplicate_concurrent"
    db.expire_all()
    assert db.get(TrackedWork, work_id).source_url == (
        "https://example.com/concurrent/original"
    )
```

- [ ] **Step 6: 运行新增边界测试并确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "work_batch or batch_url_update or batch_work_status"
```

Expected: 至少一个新增边界测试失败，失败点对应尚未完成的校验、隔离或 OpenAPI 分支。

- [ ] **Step 7: 补齐最小边界实现并确认 Green**

只按失败项调整既有 helpers，职责固定如下：

```text
Schema                         → 空数组、数量、类型、extra=forbid
_require_unique_work_ids       → 重复作品 ID
_prepare_work_url_updates      → 非法 URL、批次 URL 重复
_load_works_by_ids             → 全有或全无 40400
_raise_on_alias_conflict       → 跨作品三元匹配键冲突
except IntegrityError          → duplicate_concurrent + rollback
```

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "work_batch or batch_url_update or batch_work_status"
```

Expected: 所有命中的新增测试通过，0 failed。

- [ ] **Step 8: 运行整个作品引用 API 测试文件**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

Expected: 文件内全部测试通过，0 failed。

- [ ] **Step 9: 审查 Task 4 diff，不提交**

Run:

```powershell
git diff --check
git status --short
git diff -- backend/app/geo_monitoring backend/tests/geo_monitoring/test_work_citation_tracking_api.py
```

Expected: 没有 migration、生成域路由或无关前端改动；未经授权不执行 commit。

---

### Task 5: 更新监测文档并完成验收

**Files:**

- Create: `docs/change-notes/work-batch-status-and-url-update.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md:190-205,504-575,895-940,1290-1310`
- Verify: `docs/superpowers/specs/2026-09-10-work-batch-status-and-url-update-design.md`
- Verify: Tasks 1–4 修改的全部代码和测试文件

**Interfaces:**

- Consumes: 已通过测试的请求/响应 Schema、错误码和异步状态语义。
- Produces: 功能分支 change-note、前端对接契约、最终验证证据和范围审查结果。

- [ ] **Step 1: 新增监测侧 change-note**

创建 `docs/change-notes/work-batch-status-and-url-update.md`。验证章节只填写实际执行结果，其余正文使用：

```markdown
# 作品批量状态查询与 URL 修改

## 变更摘要

- 新增 `POST /projects/{project_id}/citation-tracking/works/status/batch`，按请求顺序返回 `work_id/title/url/link_status`。
- 新增 `PATCH /projects/{project_id}/citation-tracking/works/urls/batch`，按 `work_id` 原子替换 1–100 件作品 URL。
- URL 匹配键变化时替换有效别名、重置链接检查状态并创建 P2 `url_updated/rebuild` 投影请求。

## API 契约

- 标准前缀：`/api/geo-monitoring`。
- 兼容前缀：`/api/v1/geo-monitoring`。
- 批量查询任一作品不可见时整批返回 `40400`。
- 批量修改任一项失败时整批回滚；URL 占用或并发唯一冲突返回 HTTP 409 + `40944`。
- 修改成功仅表示数据库已提交；`link_check_queued=false` 时由恢复扫描补派，`projection_pending_count` 表示本次推进的作品投影数。

## 数据与生命周期影响

- 无数据库结构变化、无 Alembic migration。
- 原始 ObservationCitation 不变；作品投影按新有效别名集合重建。
- 数据库事务内不执行公网请求、Broker 调用或 LLM 调用。

## 原型与前端影响

- 前端可用批量状态接口查询指定作品，无需拉取带引用统计的完整列表。
- URL 修改成功后立即使用响应中的 `checking` 状态刷新对应作品，后续状态查询反映检查结果。

## 验证

- 记录实际执行的 Pytest 命令与通过、跳过数量。
- 记录 Ruff、`git diff --check` 和 CodeGraph（如存在 `.codegraph/`）结果。
```

不得写入未执行命令的通过数量。

- [ ] **Step 2: 更新作品引用追踪前端对接文档**

接口清单新增两行，并新增两个小节，至少包含：

```http
POST /api/geo-monitoring/projects/42/citation-tracking/works/status/batch
Content-Type: application/json

{"work_ids":[101,102]}
```

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [{
      "work_id": 101,
      "title": "示例作品",
      "url": "https://example.com/articles/101",
      "link_status": "normal"
    }]
  }
}
```

```http
PATCH /api/geo-monitoring/projects/42/citation-tracking/works/urls/batch
Content-Type: application/json

{"items":[{"work_id":101,"url":"https://new.example.com/articles/101"}]}
```

文档明确：成功只表示 URL 已提交，状态重置为 `checking`；不得把 `link_check_queued=true` 或 `projection_pending_count=0` 解释为链接有效；任一 ID 不可见时不泄露跨项目/租户归属。

- [ ] **Step 3: 运行 Ruff**

Run:

```powershell
backend\.venv\Scripts\python.exe -m ruff check backend\app\geo_monitoring\work_citation_schemas.py backend\app\geo_monitoring\api\work_citation_tracking.py backend\app\geo_monitoring\services\work_citation_tracking.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

Expected: `All checks passed!`。

- [ ] **Step 4: 运行作品引用追踪专项回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_link_checker.py
```

Expected: 0 failed；记录实际 passed/skipped 数量。

- [ ] **Step 5: 运行监测域完整回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

Expected: 0 failed。若 Windows 沙箱阻止临时目录原子替换或清理，按工具规则申请权限后原命令重跑，不改用系统 Python。

- [ ] **Step 6: 检查文档、字段、错误码和敏感信息**

Run:

```powershell
Test-Path docs\change-notes\work-batch-status-and-url-update.md
Test-Path docs\geo-monitor\作品引用追踪前端对接接口文档.md
rg -n "works/status/batch|works/urls/batch|work_id|link_status|40944|42215" docs\change-notes\work-batch-status-and-url-update.md docs\geo-monitor\作品引用追踪前端对接接口文档.md
rg -n "(?i)(api[_-]?key|password|secret|bearer [A-Za-z0-9._-]{16,})" docs\change-notes\work-batch-status-and-url-update.md
```

Expected: 两个文件存在，两个接口及错误码均可定位，敏感信息扫描无命中。

- [ ] **Step 7: 按仓库状态处理 CodeGraph**

Run:

```powershell
if (Test-Path .codegraph) {
    codegraph status
    codegraph sync
    codegraph status
} else {
    Write-Output "CodeGraph skipped: .codegraph directory is absent"
}
```

Expected: 当前仍无 `.codegraph/` 时明确输出 skip；如果存在，最终 status 显示索引已同步。索引失败单独记录，不推翻已通过测试。

- [ ] **Step 8: 执行最终 diff 和范围检查**

Run:

```powershell
git diff --check
git status --short
git diff --stat
git diff -- backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/api/work_citation_tracking.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py docs/change-notes/work-batch-status-and-url-update.md docs/geo-monitor/作品引用追踪前端对接接口文档.md
```

Expected:

- `git diff --check` 无输出；
- 只出现本计划列出的代码、测试和文档，以及实施前已存在的设计/计划文档；
- 不包含 migration、总 API 文档、原型映射总文档、真实凭证或乱码；
- 不覆盖用户或其他 Agent 的既有未提交改动。

- [ ] **Step 9: 回填真实验证结果并再次检查，不提交**

把 Steps 3–8 的实际命令、passed/skipped 数量和 CodeGraph 状态写入 change-note，再运行：

```powershell
git diff --check
git status --short
```

Expected: 无格式错误，最终状态可审计。未经授权不执行 `git add`、`git commit`、merge、push 或 PR 创建。

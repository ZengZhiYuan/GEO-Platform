# 作品新增/导入单行筛选与跳过分类 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 手工批量添加和文件导入在结构合法时跳过单行无效、批次内重复和项目内已存在的作品，其余继续写入，并在成功响应中返回可供弹窗展示的总数、本次导入数和跳过分类。

**Architecture:** 把单行分类集中到 `create_works()`。导入解析只负责文件结构与抽出非空行，不再因缺标题、重复链接等单行问题失败。真正保留的行仍在同一事务内原子写入。

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, pytest, openpyxl, xlwt

规格真源：`docs/superpowers/specs/2026-08-13-work-citation-create-skip-filter-design.md`

## Global Constraints

- 结构不合法仍整批/整文件失败；单行问题改为跳过。
- `total_count == created_count + skipped_count`
- `skipped_count == skipped.already_exists + skipped.duplicate + skipped.invalid`
- `summary_text` 前缀固定为 `共 {total_count} 条，本次导入 {created_count} 条`；括号内只列大于 0 的分类，顺序为已存在、重复、无效。
- 同 URL 无论标题是否相同，都保留第一次，后续计入 `duplicate`。
- 筛完 0 条返回 `code=0`，不报错，不写库。
- 真正写入的作品仍原子创建。
- 并发唯一约束继续整批 `40944` / `duplicate_concurrent`。
- 不新增表、migration、配置项、采集/LLM/Run 追踪任务或前端页面实现。
- 监测总 API 文档、原型映射与前端对接总文档不在本功能分支修改；契约以 change-note 为准。
- 未经用户明确要求不得 commit / push。
- 后端命令必须使用 `backend\.venv\Scripts\python.exe`。

---

## File Structure

- `backend/app/geo_monitoring/work_citation_schemas.py`：放宽创建输入；扩展批量/导入成功响应。
- `backend/app/geo_monitoring/services/work_citation_tracking.py`：单行筛选、跳过计数、`summary_text`、只写入保留行。
- `backend/app/geo_monitoring/services/work_citation_files.py`：导入解析不再拦截单行无效/重复；向创建入口传递 Excel 行号。
- `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`：跳过契约、0 条成功、结构错误回归、既有 409/422 重复用例改写。
- `docs/change-notes/work-citation-create-skip-filter.md`：监测侧契约变更。

---

### Task 1: 用失败测试锁住跳过契约

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Reference: `backend/app/geo_monitoring/work_citation_schemas.py`
- Reference: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Reference: `docs/superpowers/specs/2026-08-13-work-citation-create-skip-filter-design.md`

**Interfaces:**
- Consumes: `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`、`POST .../works/import`、`_create_work()`
- Produces: 可执行的成功响应断言：`total_count`、`created_count`、`skipped`、`summary_text`、0 条仍成功

- [ ] **Step 1: 在测试文件中加入跳过结果断言助手**

放在 `_create_work()` 附近：

```python
def _assert_create_skip_summary(
    data: dict,
    *,
    total_count: int,
    created_count: int,
    already_exists: int = 0,
    duplicate: int = 0,
    invalid: int = 0,
    summary_text: str,
) -> None:
    skipped_count = already_exists + duplicate + invalid
    assert data["total_count"] == total_count
    assert data["created_count"] == created_count
    assert data["skipped_count"] == skipped_count
    assert data["skipped"] == {
        "already_exists": already_exists,
        "duplicate": duplicate,
        "invalid": invalid,
    }
    assert data["summary_text"] == summary_text
    assert len(data["items"]) == created_count
```

- [ ] **Step 2: 新增手工批量跳过测试**

```python
def test_batch_skips_duplicate_existing_and_invalid_rows(client, project_id) -> None:
    """Break caught: a single invalid/duplicate/existing row still fails the whole batch."""
    existing = _create_work(
        client,
        project_id,
        url="https://example.com/already-tracked",
        title="已追踪",
    )
    assert existing["work_id"]

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "保留首次", "url": "https://example.com/keep-first"},
                {"title": "同URL同标题", "url": "https://example.com/keep-first"},
                {"title": "同URL不同标题", "url": "https://example.com/keep-first"},
                {"title": "已存在标题", "url": "https://example.com/already-tracked"},
                {"title": "", "url": "https://example.com/missing-title"},
                {"title": "缺链接", "url": ""},
                {"title": "非法链接", "url": "not-a-url"},
                {"title": "超长标题" + "a" * 255, "url": "https://example.com/too-long-title"},
                {"title": "合法第二件", "url": "https://example.com/second-kept"},
            ]
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    _assert_create_skip_summary(
        data,
        total_count=9,
        created_count=2,
        already_exists=1,
        duplicate=2,
        invalid=4,
        summary_text="共 9 条，本次导入 2 条（已存在 1，重复 2，无效 4）",
    )
    assert [item["source_url"] for item in data["items"]] == [
        "https://example.com/keep-first",
        "https://example.com/second-kept",
    ]
    assert data["items"][0]["title"] == "保留首次"
    assert data["items"][0]["row_no"] == 1
    assert data["items"][1]["row_no"] == 9


def test_batch_all_skipped_rows_still_succeeds(client, project_id) -> None:
    """Break caught: zero creatable rows is still treated as a batch validation error."""
    _create_work(
        client,
        project_id,
        url="https://example.com/only-existing",
        title="已有",
    )
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "已有", "url": "https://example.com/only-existing"},
                {"title": "已有重复", "url": "https://example.com/only-existing"},
                {"title": "", "url": "https://example.com/bad"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    _assert_create_skip_summary(
        data,
        total_count=3,
        created_count=0,
        already_exists=1,
        duplicate=1,
        invalid=1,
        summary_text="共 3 条，本次导入 0 条（已存在 1，重复 1，无效 1）",
    )
    assert data["items"] == []
    assert data["link_check_queued"] is False
```

「超长标题」断言按 `len("超长标题") + 255 > 255` 计入 `invalid`。若实现把标题先截断再判定，测试必须失败。

- [ ] **Step 3: 新增文件导入跳过测试，并改写旧的文件内重复失败用例**

把 `test_xlsx_import_reports_duplicate_links_with_excel_row_numbers` 改成成功跳过：

```python
def test_xlsx_import_skips_duplicate_existing_and_invalid_rows(
    client, project_id
) -> None:
    """Break caught: import still aborts the whole file on duplicate or invalid rows."""
    _create_work(
        client,
        project_id,
        url="https://example.com/import-already",
        title="库中已有",
    )
    output = BytesIO()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "返稿链接"
    sheet.append(["标题", "链接"])
    sheet.append(["保留首次", "https://example.com/import-keep"])
    sheet.append(["同URL不同标题", "https://example.com/import-keep"])
    sheet.append(["", "https://example.com/import-missing-title"])
    sheet.append(["缺链接", ""])
    sheet.append(["库中已有", "https://example.com/import-already"])
    sheet.append(["合法第二件", "https://example.com/import-second"])
    sheet.append([None, None])
    book.save(output)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "mixed.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["parsed_row_count"] == 6
    _assert_create_skip_summary(
        data,
        total_count=6,
        created_count=2,
        already_exists=1,
        duplicate=1,
        invalid=2,
        summary_text="共 6 条，本次导入 2 条（已存在 1，重复 1，无效 2）",
    )
    assert [item["row_no"] for item in data["items"]] == [2, 7]
    assert [item["title"] for item in data["items"]] == ["保留首次", "合法第二件"]
```

空行不计入 `total_count`。第 8 行空白被忽略，所以非空数据行是 6。

- [ ] **Step 4: 跑新测试，确认当前实现失败**

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_skips_duplicate_existing_and_invalid_rows backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_all_skipped_rows_still_succeeds backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_skips_duplicate_existing_and_invalid_rows
```

Expected: FAIL，原因包括整批 `409`/`42215`、缺少 `total_count`/`skipped`/`summary_text`，或空标题在 Schema 层被拒绝。

---

### Task 2: 放宽 Schema 并在 `create_works` 中筛选

**Files:**
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: `TrackedWorkCreateInput` 列表、可选原始行号列表、现有别名哈希查询、`_load_work_analytics`
- Produces: `create_works(..., row_numbers: list[int] | None = None) -> dict`，含 `total_count` / `skipped` / `summary_text`

- [ ] **Step 1: 扩展成功响应 Schema，并放宽单条输入**

`TrackedWorkCreateInput` 允许空字符串进入服务层，去掉 `min_length` / `max_length`，只做 `strip`：

```python
class TrackedWorkCreateInput(BaseModel):
    title: str = ""
    url: str = ""

    @field_validator("title", "url", mode="before")
    @classmethod
    def strip_optional_fields(cls, value: object) -> str:
        if value is None:
            return ""
        return str(value).strip()
```

新增：

```python
class SkippedWorkCounts(BaseModel):
    already_exists: int
    duplicate: int
    invalid: int


class TrackedWorkBatchResult(BaseModel):
    total_count: int
    created_count: int
    skipped_count: int
    skipped: SkippedWorkCounts
    summary_text: str
    items: list[TrackedWorkCreatedItem]
    link_check_queued: bool
```

`TrackedWorkBatchCreate.items` 仍是 `min_length=1, max_length=100`。

- [ ] **Step 2: 在 tracking 服务中实现分类、文案和筛选后写入**

在 `create_works()` 同文件加入：

```python
_MAX_WORK_TITLE_LENGTH = 255
_MAX_WORK_URL_LENGTH = 2048


def _build_create_summary_text(
    *,
    total_count: int,
    created_count: int,
    already_exists: int,
    duplicate: int,
    invalid: int,
) -> str:
    text = f"共 {total_count} 条，本次导入 {created_count} 条"
    parts: list[str] = []
    if already_exists:
        parts.append(f"已存在 {already_exists}")
    if duplicate:
        parts.append(f"重复 {duplicate}")
    if invalid:
        parts.append(f"无效 {invalid}")
    if parts:
        text += "（" + "，".join(parts) + "）"
    return text
```

`create_works` 增加 `row_numbers: list[int] | None = None`。若未传，用 `range(1, len(items)+1)`。

分类顺序必须与规格一致：无效 → 重复 → 已存在。重复只与**已经保留**的规范化 URL 比较，不与被判无效的行比较。

伪实现要点：

```python
total_count = len(items)
skipped = {"already_exists": 0, "duplicate": 0, "invalid": 0}
kept: list[tuple[int, str, str, object, str]] = []
seen: set[tuple[int, str, str]] = set()
numbers = row_numbers or list(range(1, total_count + 1))

for item, row_no in zip(items, numbers, strict=True):
    title = item.title
    url = item.url
    if (
        not title
        or not url
        or len(title) > _MAX_WORK_TITLE_LENGTH
        or len(url) > _MAX_WORK_URL_LENGTH
    ):
        skipped["invalid"] += 1
        continue
    key = build_citation_url_match_key(url)
    hostname = urlsplit(key.normalized_url).hostname if key is not None else None
    if key is None or not hostname:
        skipped["invalid"] += 1
        continue
    dedupe_key = (key.version, key.sha256, key.normalized_url)
    if dedupe_key in seen:
        skipped["duplicate"] += 1
        continue
    seen.add(dedupe_key)
    kept.append((row_no, title, url, key, hostname.lower()))
```

然后用 `kept` 的 hash 一次查出项目内已存在别名。已存在的从 `kept` 移出并 `skipped["already_exists"] += 1`。不要把已存在的 URL 留在 `seen` 之外导致后续相同 URL 被当成新作品；已存在之后的相同 URL 计入 `duplicate`。

为满足「先重复、后已存在」：对每个合法 URL，若已在本批 `seen` 中 → `duplicate`；否则若在项目已存在集合中 → `already_exists` 且把该 key 放入 `seen`；否则保留并放入 `seen`。

`kept` 为空时直接返回成功 dict，不要 `db.commit()` 空事务，也不调用 `_load_work_analytics`。

返回：

```python
{
    "total_count": total_count,
    "created_count": len(created_items),
    "skipped_count": skipped["already_exists"] + skipped["duplicate"] + skipped["invalid"],
    "skipped": skipped,
    "summary_text": _build_create_summary_text(
        total_count=total_count,
        created_count=len(created_items),
        already_exists=skipped["already_exists"],
        duplicate=skipped["duplicate"],
        invalid=skipped["invalid"],
    ),
    "items": created_items,
    "link_check_queued": link_check_queued,
}
```

`created_items[].row_no` 使用保留行的原始 `row_no`。删除 `duplicate_in_batch` / `duplicate_in_project` / 单行 `invalid_url` 的整批抛错。保留 `IntegrityError` → `duplicate_concurrent`。

- [ ] **Step 3: 改写现有「项目内重复返回 409」断言**

`test_work_crud_and_prefix_isolation` 中第二次提交同一 URL 的 `duplicate` 请求改为：

```python
assert duplicate.status_code == 200
body = duplicate.json()
assert body["code"] == 0
_assert_create_skip_summary(
    body["data"],
    total_count=1,
    created_count=0,
    already_exists=1,
    summary_text="共 1 条，本次导入 0 条（已存在 1）",
)
```

`_create_work()` 可继续断言 `created_count == 1`，并补上 `total_count == 1`。

- [ ] **Step 4: 跑批量相关测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_skips_duplicate_existing_and_invalid_rows backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_all_skipped_rows_still_succeeds backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_work_crud_and_prefix_isolation
```

Expected: 批量跳过测试 PASS；导入跳过测试若尚未改解析层，可能仍 FAIL。

---

### Task 3: 导入解析交给 `create_works` 做单行筛选

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`（若 `row_numbers` 尚未接通）
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: `_validate_table()` 抽出的非空行
- Produces: `parse_import_file(...) -> tuple[list[TrackedWorkCreateInput], list[int]]`，`import_works` 把 Excel 行号传给 `create_works`

- [ ] **Step 1: `_validate_table` 只做结构校验和抽行**

删除这些整文件失败：

- 文章链接/标题为空
- `TrackedWorkCreateInput` 长度异常
- `duplicate_in_file`

保留：

- 缺表头（标题列或链接列缺失）
- 超过 `WORK_TRACKING_IMPORT_MAX_ROWS`（按非空数据行计数）
- 没有任何非空数据行

抽行时记录 Excel 行号：

```python
drafts: list[TrackedWorkCreateInput] = []
row_numbers: list[int] = []
for row_no, row in enumerate(rows[1:], start=2):
    values = [_text(value) for value in row]
    if not any(values):
        continue
    url = values[header_index["url"]] if header_index["url"] < len(values) else ""
    title = values[header_index["title"]] if header_index["title"] < len(values) else ""
    drafts.append(TrackedWorkCreateInput(url=url, title=title))
    row_numbers.append(row_no)
    if len(drafts) > settings.WORK_TRACKING_IMPORT_MAX_ROWS:
        raise _import_error(...)
return drafts, row_numbers
```

`parse_import_file` 同步返回 `(items, row_numbers)`。

- [ ] **Step 2: `import_works` 传递行号，并让 `parsed_row_count` 等于 `total_count`**

```python
items, row_numbers = parse_import_file(content, filename=filename)
result = tracking.create_works(
    db, project_id, items, row_numbers=row_numbers
)
result.update({"file_name": filename, "parsed_row_count": result["total_count"]})
return result
```

不要再用 `len(items)` 之外的口径。`parsed_row_count` 必须等于筛选前非空数据行。

- [ ] **Step 3: 确认模板空表仍失败**

`test_downloaded_import_template_is_fixed_real_format_and_structurally_valid` 仍期望 `parse_import_file` 对空模板抛 `42215`「导入文件没有作品数据」。若返回值改成 tuple，更新该测试的调用解包，但错误语义不变。

- [ ] **Step 4: 跑导入与结构错误回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_skips_duplicate_existing_and_invalid_rows backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_downloaded_import_template_is_fixed_real_format_and_structurally_valid backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_import_real_xls_and_xlsx_atomically backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_import_xls_rejects_formula_records backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_accepts_export_summary_headers backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_accepts_publisher_delivery_headers
```

Expected: PASS。公式、缺表头、空模板仍失败；混合跳过导入成功。

---

### Task 4: 文档与专项回归

**Files:**
- Create: `docs/change-notes/work-citation-create-skip-filter.md`
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: 已实现的成功响应字段
- Produces: 前端可按 `summary_text` 弹窗；change-note 可供 `test` 集成同步总文档

- [ ] **Step 1: 写 change-note**

记录：

- batch / import 成功响应新增 `total_count`、`skipped_count`、`skipped`、`summary_text`
- 单行无效/重复/已存在改为跳过，0 条仍成功
- 结构错误仍整批失败
- `parsed_row_count` 对齐 `total_count`
- 删除对外承诺的 `duplicate_in_file` / `duplicate_in_batch` / `duplicate_in_project` 作为常规导入/添加结果
- 不修改前端对接总文档，由 `test` 集成阶段同步
- 验证命令与无 migration

- [ ] **Step 2: 跑作品引用追踪 API 专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

Expected: 全部 PASS。按实际输出汇报。

- [ ] **Step 3: 文档与 diff 检查**

```powershell
git diff --check
git status --short
```

确认只有本任务相关文件，无密钥、无乱码、未改监测总 API 文档。

---

## Spec coverage

| 规格条款 | 任务 |
| --- | --- |
| 手工批量与导入共用跳过规则 | Task 2、Task 3 |
| 无效 / 重复 / 已存在分类顺序 | Task 1 测试 + Task 2 |
| 同 URL 不同标题保留首次 | Task 1 |
| 0 条仍成功 + `summary_text` | Task 1、Task 2 |
| 结构错误仍整文件失败 | Task 3 |
| Excel `row_no` | Task 3 |
| `parsed_row_count == total_count` | Task 3 |
| change-note（不改前端对接总文档） | Task 4 |
| 不改总 API 文档 / 无 migration | Global Constraints、Task 4 |

## 执行方式

方案与执行文档已保存：

- 规格：`docs/superpowers/specs/2026-08-13-work-citation-create-skip-filter-design.md`
- 计划：`docs/superpowers/plans/2026-08-13-work-citation-create-skip-filter.md`

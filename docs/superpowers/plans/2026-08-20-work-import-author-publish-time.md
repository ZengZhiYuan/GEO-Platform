# 作品上传模板新增发稿时间与作者实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 作品上传模板新增「发稿时间」「作者」可选列，发稿时间按上海时区入库到 `geo_tracked_work.published_at`（source=article_record），作者入库到新增的 `geo_tracked_work.author` 列；手工添加接口同步支持两字段，列表/详情接口与导出展示 author。

**Architecture:** 解析函数 `parse_published_at_text`（两种字符串格式，naive 按 Asia/Shanghai 解释 → UTC aware）作为导入与手工添加共用的单一事实来源，放在 `work_citation_schemas.py` 避免 services→schemas 反向依赖。`TrackedWorkCreateInput` 增加 `author`/`published_at`（API 输入）与 `published_at_utc`（`Field(exclude=True)`，导入链路内部透传已解析时间）；`create_works` 构造 `TrackedWork` 时写入 `author`、`published_at`、`published_at_source='article_record'`（最高优先级，链接检查器不覆盖）。模板冻结资产重新生成为四列表头。

**Tech Stack:** Python 3 / FastAPI / SQLAlchemy 2.0 / Alembic / openpyxl / xlrd / xlwt / pytest

## Global Constraints

- 发稿时间仅接受 `yyyy-MM-dd HH:mm` 与 `yyyy-MM-dd HH:mm:ss` 两种字符串格式（`HH:mm` 冒号分隔）；naive 时间默认按 `Asia/Shanghai` 解释，入库统一 UTC。
- 旧两列模板（文章链接、文章标题）必须继续可导入；「发稿时间」「作者」为可选表头；未识别表头列仍拒绝。
- `published_at` 由本次提供时一律写 `published_at_source='article_record'`；不提供时保持 NULL 现状。
- 手工接口与导入链路必须复用同一个 `parse_published_at_text` 解析函数。
- 所有后端 Python、pytest、alembic 命令必须使用 `backend/.venv` 显式可执行文件。
- 新增 API 字段、模板列变化必须同步 `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 与 `docs/change-notes/`。
- SQLite 测试库不保留 timezone=True 的 tzinfo，读回为 naive UTC——测试断言用 naive UTC datetime。
- 遵循 Red-Green TDD：先写失败测试，再实现，再验证，再提交。

---

### Task 1: 发稿时间解析函数与单测

**Files:**
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:1-16`（顶部 import 区）
- Create: `backend/tests/geo_monitoring/test_work_citation_publish_time_parser.py`

**Interfaces:**
- Produces: `parse_published_at_text(value: str) -> datetime` —— 两种格式解析；naive 按 `Asia/Shanghai` 解释；返回 UTC aware；非法/空白抛 `ValueError`（消息提示两种格式）。

- [ ] **Step 1: Write the failing test**

创建 `backend/tests/geo_monitoring/test_work_citation_publish_time_parser.py`：

```python
from datetime import datetime, timezone

import pytest

from app.geo_monitoring.work_citation_schemas import parse_published_at_text


def test_parse_minute_precision_defaults_to_shanghai() -> None:
    value = parse_published_at_text("2026-08-20 09:30")
    assert value == datetime(2026, 8, 20, 1, 30, tzinfo=timezone.utc)


def test_parse_second_precision() -> None:
    value = parse_published_at_text("2026-08-20 09:30:45")
    assert value == datetime(2026, 8, 20, 1, 30, 45, tzinfo=timezone.utc)


def test_parse_cross_midnight_rolls_to_previous_utc_day() -> None:
    value = parse_published_at_text("2026-08-20 00:05:00")
    assert value == datetime(2026, 8, 19, 16, 5, tzinfo=timezone.utc)


def test_parse_trims_surrounding_whitespace() -> None:
    value = parse_published_at_text("  2026-08-20 09:30  ")
    assert value == datetime(2026, 8, 20, 1, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "2026-08-20", "2026/08/20 09:30", "2026-08-20 9:30", "not-a-date"],
)
def test_parse_rejects_invalid_or_blank(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_published_at_text(raw)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_publish_time_parser.py`
Expected: FAIL（ImportError：`parse_published_at_text` 不存在）

- [ ] **Step 3: Write minimal implementation**

在 `backend/app/geo_monitoring/work_citation_schemas.py` 顶部 import 区添加：

```python
from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.timezone import to_store

_PUBLISHED_AT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def parse_published_at_text(value: str) -> datetime:
    """解析导入/手工发稿时间：两种字符串格式，naive 按上海时区解释，返回 UTC aware。

    非法格式或空白抛 ValueError，消息提示支持的两种格式。
    """
    stripped = value.strip()
    if not stripped:
        raise ValueError("发稿时间为空")
    for fmt in _PUBLISHED_AT_FORMATS:
        try:
            parsed = datetime.strptime(stripped, fmt)
        except ValueError:
            continue
        return to_store(parsed.replace(tzinfo=_SHANGHAI_TZ))
    raise ValueError("发稿时间格式应为 yyyy-MM-dd HH:mm 或 yyyy-MM-dd HH:mm:ss")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_publish_time_parser.py`
Expected: PASS（7 passed）

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/work_citation_schemas.py backend/tests/geo_monitoring/test_work_citation_publish_time_parser.py
git commit -m "feat(geo-monitoring): work import published_at parser with Shanghai timezone"
```

---

### Task 2: 模型 author 列与 Alembic 迁移

**Files:**
- Modify: `backend/app/geo_monitoring/models.py:769`（`source_name` 字段后）
- Create: `backend/alembic/versions/20260820_0047-geo_monitoring_0047_work_author.py`

**Interfaces:**
- Produces: `TrackedWork.author: Mapped[str | None]`（`String(255)`, nullable）；迁移 `geo_monitoring_0047`（down_revision `geo_monitoring_0046`）。

- [ ] **Step 1: Write the failing test（模型字段断言）**

在 `backend/tests/geo_monitoring/test_work_citation_models.py` 追加：

```python
def test_tracked_work_has_author_column() -> None:
    from sqlalchemy import inspect

    from app.geo_monitoring.models import TrackedWork

    column = inspect(TrackedWork).columns["author"]
    assert column.nullable is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_models.py::test_tracked_work_has_author_column -v`
Expected: FAIL（KeyError / 无 author 列）

- [ ] **Step 3: Add model column**

在 `backend/app/geo_monitoring/models.py` 的 `source_name` 字段（第 769 行）之后添加：

```python
    author: Mapped[str | None] = mapped_column(String(255), nullable=True)
```

- [ ] **Step 4: Write the migration**

创建 `backend/alembic/versions/20260820_0047-geo_monitoring_0047_work_author.py`：

```python
"""geo_monitoring: tracked work author column.

Revision ID: geo_monitoring_0047
Revises: geo_monitoring_0046
Create Date: 2026-08-20

- geo_tracked_work 新增 author VARCHAR(255) NULL：作品上传模板「作者」列入库字段。
- 不修改现有数据，不新增索引。
- downgrade 直接删除列。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0047"
down_revision = "geo_monitoring_0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_tracked_work") as batch_op:
            batch_op.add_column(
                sa.Column("author", sa.String(length=255), nullable=True)
            )
    else:
        op.add_column(
            "geo_tracked_work",
            sa.Column("author", sa.String(length=255), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_tracked_work") as batch_op:
            batch_op.drop_column("author")
    else:
        op.drop_column("geo_tracked_work", "author")
```

- [ ] **Step 5: Run tests and verify migration heads**

Run:
```bash
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_models.py backend\tests\test_migrations.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```
Expected: 测试 PASS；`heads` 输出包含 `geo_monitoring_0047`；`upgrade head --sql` 输出含 `ADD COLUMN author VARCHAR(255)`（PG 分支）。

- [ ] **Step 6: Commit**

```bash
git add backend/app/geo_monitoring/models.py backend/alembic/versions/20260820_0047-geo_monitoring_0047_work_author.py backend/tests/geo_monitoring/test_work_citation_models.py
git commit -m "feat(geo-monitoring): add author column to tracked work"
```

---

### Task 3: 手工添加链路（schema + create_works 透传）

**Files:**
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:18-27`（`TrackedWorkCreateInput`）
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:234-330`（`create_works` 校验/构造循环）
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`（追加测试）

**Interfaces:**
- Consumes: `parse_published_at_text`（Task 1）、`TrackedWork.author`（Task 2）
- Produces: `TrackedWorkCreateInput.author: str | None`、`TrackedWorkCreateInput.published_at: str | None`（两种格式字符串）、`TrackedWorkCreateInput.published_at_utc: datetime | None`（`Field(exclude=True)`，OpenAPI 不可见）；`create_works` 构造 `TrackedWork` 时写 `author`/`published_at`/`published_at_source='article_record'`（仅当提供了发稿时间）。

- [ ] **Step 1: Write the failing test**

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 追加（复用文件顶部已有 import：`datetime`, `timezone`, `select`, `TrackedWork`）：

```python
def test_manual_batch_create_with_author_and_published_at(
    client, project_id, session_factory
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "手工作品",
                    "url": "https://example.com/manual-author",
                    "author": "张三",
                    "published_at": "2026-08-20 09:30",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0, response.json()
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/manual-author"
            )
        ).scalar_one()
        assert work.author == "张三"
        # SQLite 不保留 tzinfo，读回 naive UTC：09:30 上海 = 01:30 UTC
        assert work.published_at == datetime(2026, 8, 20, 1, 30)
        assert work.published_at_source == "article_record"


def test_manual_batch_create_blank_author_stored_as_null(
    client, project_id, session_factory
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "无作者", "url": "https://example.com/manual-no-author", "author": "   "}
            ]
        },
    )
    assert response.status_code == 200, response.text
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/manual-no-author"
            )
        ).scalar_one()
        assert work.author is None
        assert work.published_at is None
        assert work.published_at_source is None


def test_manual_batch_create_invalid_published_at_rejected(
    client, project_id, session_factory
) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "坏时间",
                    "url": "https://example.com/manual-bad-time",
                    "published_at": "2026-08-20",
                }
            ]
        },
    )
    assert response.status_code == 422, response.text
    with session_factory() as db:
        count = db.execute(select(TrackedWork).where(
            TrackedWork.source_url == "https://example.com/manual-bad-time"
        )).scalar_one_or_none()
        assert count is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "manual_batch_create" -v`
Expected: 至少一个 FAIL（schema 无 author/published_at 字段 → 422）

- [ ] **Step 3: Extend schema**

`backend/app/geo_monitoring/work_citation_schemas.py` 的 `TrackedWorkCreateInput` 改为：

```python
class TrackedWorkCreateInput(BaseModel):
    """手动添加/导入复用的单条作品输入。"""

    title: str = Field(min_length=1)
    url: str = Field(min_length=1, max_length=2048)
    author: str | None = None
    published_at: str | None = None
    # 导入链路内部透传已解析的 UTC aware 时间；exclude 保证不出现在 OpenAPI
    published_at_utc: datetime | None = Field(default=None, exclude=True)

    @field_validator("title", "url")
    @classmethod
    def strip_required_fields(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("author")
    @classmethod
    def strip_optional_author(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("published_at")
    @classmethod
    def validate_published_at(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parse_published_at_text(value)  # 格式校验，非法抛 ValueError → FastAPI 422
        return value
```

- [ ] **Step 4: Extend create_works construction**

`backend/app/geo_monitoring/services/work_citation_tracking.py`：构造循环（第 315-330 行）改为按序号取回 items（prepared 与 items 一一对应，序相同）：

```python
        for index, (title, url, key, domain) in enumerate(prepared, start=1):
            item = items[index - 1]
            published_at = (
                item.published_at_utc
                if item.published_at_utc is not None
                else (
                    parse_published_at_text(item.published_at)
                    if item.published_at
                    else None
                )
            )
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
                author=item.author,
                published_at=published_at,
                # 导入/手工提供发稿时间时来源为文章记录，链接检查不降级覆盖
                published_at_source="article_record" if published_at else None,
                # 手动新增与批量导入统一默认 normal；链接检查器后续按检查结果改写
                link_status="normal",
            )
```

文件顶部确认已导入 `parse_published_at_text`：

```python
from app.geo_monitoring.work_citation_schemas import (
    TrackedWorkCreateInput,
    TrackedWorkImportRow,
    parse_published_at_text,
)
```

- [ ] **Step 5: Run test to verify it passes**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "manual_batch_create" -v`
Expected: PASS（3 passed）

- [ ] **Step 6: Run full work citation API tests**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py`
Expected: PASS（现有 OpenAPI/创建测试不受 `published_at_utc` exclude 影响）

- [ ] **Step 7: Commit**

```bash
git add backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): manual work create supports author and published_at"
```

---

### Task 4: 导入链路（表头、行校验、透传）

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py:27-119`（表头常量与 `_validate_table`）
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:30-36`（`TrackedWorkImportRow`）
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:574`（`create_import_works` 构造 item）
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`（追加测试与 helper）

**Interfaces:**
- Consumes: `parse_published_at_text`（Task 1）、`TrackedWorkCreateInput.published_at_utc`（Task 3）
- Produces: `REQUIRED_IMPORT_HEADERS = ("文章链接", "文章标题")`、`OPTIONAL_IMPORT_HEADERS = ("发稿时间", "作者")`、`IMPORT_HEADERS = REQUIRED_IMPORT_HEADERS + OPTIONAL_IMPORT_HEADERS`；`TrackedWorkImportRow` 增加 `author: str = ""`、`published_at: datetime | None = None`（UTC aware）。

- [ ] **Step 1: Write the failing test**

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 追加：

```python
def _xlsx_bytes_4col(rows: list[tuple[str, str, str, str]]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题", "发稿时间", "作者"])
    for url, title, published_at, author in rows:
        sheet.append([url, title, published_at, author])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _upload_import_xlsx_4col(
    client, project_id: int, rows: list[tuple[str, str, str, str]]
):
    return client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "works.xlsx",
                _xlsx_bytes_4col(rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def test_import_author_and_published_at_stored(
    client, project_id, session_factory
) -> None:
    response = _upload_import_xlsx_4col(
        client,
        project_id,
        [("https://example.com/import-author", "导入作品", "2026-08-20 09:30:15", "李四")],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["created_count"] == 1
    with session_factory() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url == "https://example.com/import-author"
            )
        ).scalar_one()
        assert work.author == "李四"
        assert work.published_at == datetime(2026, 8, 20, 1, 30, 15)
        assert work.published_at_source == "article_record"


def test_import_legacy_two_column_template_still_works(client, project_id) -> None:
    response = _upload_import_xlsx(
        client, project_id, [("https://example.com/legacy", "旧模板")]
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0, response.json()


def test_import_invalid_published_at_fails_atomically_with_physical_row(
    client, project_id, session_factory
) -> None:
    response = _upload_import_xlsx_4col(
        client,
        project_id,
        [
            ("https://example.com/ok-row", "正常行", "", ""),
            ("https://example.com/bad-row", "坏行", "2026-08-20", ""),
        ],
    )
    body = response.json()
    assert body["code"] == 42215, body
    assert body["data"]["errors"] == [
        {
            "row_no": 3,
            "field": "published_at",
            "reason": "invalid_published_at",
            "message": (
                "第 3 行：发稿时间格式应为 yyyy-MM-dd HH:mm "
                "或 yyyy-MM-dd HH:mm:ss"
            ),
        }
    ]
    with session_factory() as db:
        count = db.execute(
            select(TrackedWork).where(
                TrackedWork.source_url.in_(
                    ["https://example.com/ok-row", "https://example.com/bad-row"]
                )
            )
        ).scalar_one_or_none()
        assert count is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "import_author or legacy_two_column or invalid_published_at" -v`
Expected: FAIL（表头校验拒绝四列表 → invalid_header）

- [ ] **Step 3: Update headers and row parsing**

`backend/app/geo_monitoring/services/work_citation_files.py`：

```python
REQUIRED_IMPORT_HEADERS = ("文章链接", "文章标题")
OPTIONAL_IMPORT_HEADERS = ("发稿时间", "作者")
IMPORT_HEADERS = REQUIRED_IMPORT_HEADERS + OPTIONAL_IMPORT_HEADERS
```

`_validate_table` 头部校验改为：

```python
    nonempty_headers = [value for value in headers if value]
    if not set(REQUIRED_IMPORT_HEADERS) <= set(nonempty_headers) or any(
        value not in IMPORT_HEADERS for value in nonempty_headers
    ):
        raise _import_error(
            "表头必须包含：文章链接、文章标题；可选：发稿时间、作者",
            reason="invalid_header",
        )
    if len(set(nonempty_headers)) != len(nonempty_headers):
        raise _import_error("表头不能重复", reason="invalid_header")
    header_index = {
        name: headers.index(name) for name in IMPORT_HEADERS if name in nonempty_headers
    }
    allowed_columns = set(header_index.values())
```

`_validate_table` 行循环内（`url`/`title` 取值之后、`items.append` 之前）改为：

```python
        def _column(name: str) -> str:
            index = header_index.get(name)
            if index is None or index >= len(values):
                return ""
            return values[index]

        published_at_raw = _column("发稿时间")
        published_at = None
        if published_at_raw:
            try:
                published_at = parse_published_at_text(published_at_raw)
            except ValueError as exc:
                raise _import_error(
                    str(exc),
                    reason="invalid_published_at",
                    row_no=row_no,
                    field="published_at",
                ) from exc
        items.append(
            TrackedWorkImportRow(
                row_no=row_no,
                title=title,
                url=url,
                author=_column("作者"),
                published_at=published_at,
            )
        )
```

（原 `url`/`title` 取值改用同一 `_column` helper 可保持现状，仅新增两列读取。）

顶部 import 增加：

```python
from app.geo_monitoring.work_citation_schemas import (
    TrackedWorkImportRow,
    parse_published_at_text,
)
```

- [ ] **Step 4: Extend import row dataclass**

`backend/app/geo_monitoring/work_citation_schemas.py`：

```python
@dataclass(frozen=True, slots=True)
class TrackedWorkImportRow:
    """文件解析链保留的原始数据行；row_no 是 Excel 物理行号（表头为第 1 行）。"""

    row_no: int
    title: str
    url: str
    author: str = ""
    # 已由 parse_published_at_text 解析为 UTC aware
    published_at: datetime | None = None
```

- [ ] **Step 5: Pass parsed values through import orchestration**

`backend/app/geo_monitoring/services/work_citation_tracking.py` 的 `create_import_works` 内（现第 574 行附近）改为：

```python
            item = TrackedWorkCreateInput(
                title=row.title,
                url=row.url,
                author=row.author,
                published_at_utc=row.published_at,
            )
```

- [ ] **Step 6: Run test to verify it passes**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "import_author or legacy_two_column or invalid_published_at or extra_column" -v`
Expected: PASS（新 3 个 + 既有 extra_column 回归）

- [ ] **Step 7: Run full work citation API tests**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py`
Expected: PASS

- [ ] **Step 8: Commit**

```bash
git add backend/app/geo_monitoring/services/work_citation_files.py backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): work import supports author and published_at columns"
```

---

### Task 5: API 响应与导出新增作者

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:842-861`（`_serialize_work_base`）
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py:162-178`（`TrackedWorkRead`）
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py:403-460`（导出「作品汇总」）
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`（追加测试）

**Interfaces:**
- Consumes: `TrackedWork.author`（Task 2）、入库链路（Task 3/4）
- Produces: API `TrackedWorkRead.author: str | None = None`；导出「作品汇总」表头 `["作品标题", "作品链接", "作者", "发布信源", ...]`。

- [ ] **Step 1: Write the failing test**

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 追加（无作品更新接口，创建时带 author）：

```python
def test_works_list_and_detail_return_author(client, project_id) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "带作者作品",
                    "url": "https://example.com/list-author",
                    "author": "王五",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    work_id = response.json()["data"]["items"][0]["id"]
    list_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params={"keyword": "list-author"},
    )
    assert list_response.status_code == 200, list_response.text
    item = list_response.json()["data"]["items"][0]
    assert item["author"] == "王五"
    detail_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}"
    )
    assert detail_response.status_code == 200, detail_response.text
    assert detail_response.json()["data"]["author"] == "王五"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "works_list_and_detail_return_author" -v`
Expected: FAIL（响应无 author 字段，Pydantic 丢弃未知字段后列表响应仍 200 但断言 author 报 KeyError/None）

- [ ] **Step 3: Implement serialization and schema**

`backend/app/geo_monitoring/services/work_citation_tracking.py` `_serialize_work_base` 的返回 dict（`"source_name"` 之后）加：

```python
        "author": work.author,
```

`backend/app/geo_monitoring/work_citation_schemas.py` `TrackedWorkRead`（`source_name` 之后）加：

```python
    author: str | None = None
```

- [ ] **Step 4: Add author column to export summary**

`backend/app/geo_monitoring/services/work_citation_files.py` `build_export_workbook` 中「作品汇总」表头改为：

```python
        [
            "作品标题",
            "作品链接",
            "作者",
            "发布信源",
            "链接状态",
            "发布时间",
            "发布时间来源",
            "创建追踪时间",
            "引用次数",
            "引用问题数",
            "首次引用时间",
            "末次引用时间",
            "引用平台",
            "引用问题预览",
        ]
```

对应行数据（`_safe_excel_text(item["source_url"])` 之后）加：

```python
                _safe_excel_text(item["author"] or ""),
```

列宽列表改为：

```python
        [32, 55, 14, 28, 14, 24, 18, 24, 12, 14, 24, 24, 28, 48],
```

- [ ] **Step 5: Add export author test**

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 追加：

```python
def test_export_summary_includes_author_column(client, project_id) -> None:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {
                    "title": "导出作者作品",
                    "url": "https://example.com/export-author",
                    "author": "赵六",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    export_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export",
        params={
            "start_at": "2026-08-01T00:00:00+08:00",
            "end_at": "2026-08-08T00:00:00+08:00",
        },
    )
    assert export_response.status_code == 200, export_response.text
    workbook = openpyxl.load_workbook(BytesIO(export_response.content), read_only=True)
    summary = list(workbook["作品汇总"].iter_rows(values_only=True))
    header = {name: index for index, name in enumerate(summary[0])}
    assert "作者" in header
    assert summary[1][header["作者"]] == "赵六"
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "return_author or export" -v`
Expected: PASS

- [ ] **Step 7: Run full work citation API tests**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py`
Expected: PASS（既有导出测试按表头名索引，不受新增列影响）

- [ ] **Step 8: Commit**

```bash
git add backend/app/geo_monitoring/services/work_citation_tracking.py backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_files.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): expose author in work API and export"
```

---

### Task 6: 重新生成冻结模板资产并更新结构测试

**Files:**
- Create (temp): `backend/scripts/regenerate_work_import_templates.py`（运行后删除）
- Modify (binary): `backend/app/geo_monitoring/assets/works-import-template.xls`
- Modify (binary): `backend/app/geo_monitoring/assets/works-import-template.xlsx`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py:1534-1571`

**Interfaces:**
- Consumes: `IMPORT_HEADERS` 四列常量（Task 4）
- Produces: 四列表头冻结模板资产；`test_downloaded_import_template_is_fixed_real_format_and_structurally_valid` 断言四列。

- [ ] **Step 1: Write the failing test（模板结构测试更新）**

`backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 中 `test_downloaded_import_template_is_fixed_real_format_and_structurally_valid` 的断言改为：

```python
    if file_format == "xls":
        assert template.content.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
        book = xlrd.open_workbook(file_contents=template.content)
        sheet = book.sheet_by_index(0)
        assert sheet.row_values(0)[:4] == ["文章链接", "文章标题", "发稿时间", "作者"]
    else:
        assert template.content.startswith(b"PK")
        book = openpyxl.load_workbook(BytesIO(template.content), read_only=True)
        sheet = book["Sheet1"]
        assert [
            sheet["A1"].value,
            sheet["B1"].value,
            sheet["C1"].value,
            sheet["D1"].value,
        ] == ["文章链接", "文章标题", "发稿时间", "作者"]
```

（`parse_import_file` 对模板仍报 `empty_import` 的断言保持不变——无数据行。）

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_downloaded_import_template_is_fixed_real_format_and_structurally_valid -v`
Expected: FAIL（模板仍为两列）

- [ ] **Step 3: Regenerate frozen assets**

创建一次性脚本 `backend/scripts/regenerate_work_import_templates.py`：

```python
"""一次性脚本：重新生成作品导入模板冻结资产（四列表头）。运行后删除。"""

from pathlib import Path

import openpyxl
import xlwt

TARGET_DIR = (
    Path(__file__).resolve().parent.parent / "app" / "geo_monitoring" / "assets"
)
HEADERS = ["文章链接", "文章标题", "发稿时间", "作者"]


def regenerate() -> None:
    xlsx = openpyxl.Workbook()
    sheet = xlsx.active
    sheet.title = "Sheet1"
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.fill = openpyxl.styles.PatternFill("solid", fgColor="149447")
        cell.font = openpyxl.styles.Font(color="FFFFFF", bold=True)
        cell.alignment = openpyxl.styles.Alignment(
            horizontal="center", vertical="center"
        )
    sheet.column_dimensions["A"].width = 48
    sheet.column_dimensions["B"].width = 36
    sheet.column_dimensions["C"].width = 20
    sheet.column_dimensions["D"].width = 16
    sheet.freeze_panes = "A2"
    xlsx.save(TARGET_DIR / "works-import-template.xlsx")

    book = xlwt.Workbook()
    ws = book.add_sheet("Sheet1")
    header_style = xlwt.easyxf(
        "font: bold on, colour white; pattern: pattern solid, fore_colour green; "
        "align: horiz center, vert center"
    )
    for column, header in enumerate(HEADERS):
        ws.write(0, column, header, header_style)
    ws.col(0).width = 48 * 256
    ws.col(1).width = 36 * 256
    ws.col(2).width = 20 * 256
    ws.col(3).width = 16 * 256
    book.save(TARGET_DIR / "works-import-template.xls")


if __name__ == "__main__":
    regenerate()
```

Run: `backend\.venv\Scripts\python.exe backend\scripts\regenerate_work_import_templates.py`
然后删除脚本：`rm backend/scripts/regenerate_work_import_templates.py`

- [ ] **Step 4: Run test to verify it passes**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "import_template" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/assets/works-import-template.xls backend/app/geo_monitoring/assets/works-import-template.xlsx backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): regenerate import templates with author and publish time columns"
```

---

### Task 7: 链接检查不覆盖导入发稿时间（article_record 优先级）

**Files:**
- Test: `backend/tests/geo_monitoring/test_work_link_checker.py`（追加测试）

**Interfaces:**
- Consumes: `work_link_checker.execute_work_link_check`、`_PUBLISHED_AT_SOURCE_PRIORITY` 语义（article_record=4 最高）

- [ ] **Step 1: Write the failing test**

在 `backend/tests/geo_monitoring/test_work_link_checker.py` 追加（复用该文件已有 `_create_tracked_work`、`_link_settings`、`WorkLinkFetchResult`、`WorkPageMetadata` import）：

```python
def test_article_record_published_at_not_overwritten_by_json_ld(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        work.published_at = datetime.fromisoformat("2026-08-10T02:00:00+00:00").replace(
            tzinfo=None
        )
        work.published_at_source = "article_record"
        db.commit()
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=200,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(
                published_at=datetime.fromisoformat("2026-08-11T09:30:00+08:00"),
                published_at_source="json_ld",
            ),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        assert work.published_at_source == "article_record"
        assert work.published_at == datetime(2026, 8, 10, 2, 0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_checker.py::test_article_record_published_at_not_overwritten_by_json_ld -v`
Expected: FAIL（json_ld 覆盖了 article_record —— 现有优先级语义缺失时）

**备注**：`_PUBLISHED_AT_SOURCE_PRIORITY["article_record"] = 4` 已存在，本测试预期在实现任务前**直接通过**；若如此，跳至 Step 4（该语义是既有行为，测试为回归守护，不需改实现代码）。若测试失败则修复 `_should_update_published_at` 使其遵守优先级表。

- [ ] **Step 3: (仅当 Step 2 失败时) Fix priority logic**

检查 `work_link_checker.py:_should_update_published_at`（第 289-308 行）对 `work.published_at_source or ""` 的读取与 `_PUBLISHED_AT_SOURCE_PRIORITY` 是否一致，修正为严格大于才覆盖。默认无需改动。

- [ ] **Step 4: Run the link checker test file**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_checker.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/tests/geo_monitoring/test_work_link_checker.py
git commit -m "test(geo-monitoring): link check keeps imported article_record published_at"
```

---

### Task 8: 文档（前端对接文档与 change-note）

**Files:**
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`（6.4 导入、6.5 下载模板、作品字段表）
- Create: `docs/change-notes/work-import-author-published-at.md`

- [ ] **Step 1: Update API doc**

`docs/geo-monitor/作品引用追踪前端对接接口文档.md`：

1. 第 633 行附近（6.5 下载模板）：模板列说明由"只有'文章链接''文章标题'两列表头，不含演示行"改为：

```text
模板表头为「文章链接」「文章标题」（必填）与「发稿时间」「作者」（可选），
不含演示行；旧的两列模板仍可导入。
```

2. 第 569 行附近（6.4 文件导入）：补充：

```text
「发稿时间」可选，接受 yyyy-MM-dd HH:mm 与 yyyy-MM-dd HH:mm:ss 两种格式，
默认按上海时区解释并转 UTC 入库；非法格式返回行级 42215（field=published_at）。
「作者」可选，普通字符串。两列留空时行为与旧模板一致。
```

3. 作品字段表（第 219 行附近 `published_at` 之前）：新增：

```text
| `author` | string | 是 | 作品作者 | 上传模板「作者」列或手工添加写入，`null` 显示 `—` |
```

- [ ] **Step 2: Write change-note**

创建 `docs/change-notes/work-import-author-published-at.md`：

```markdown
# 作品上传模板新增发稿时间与作者

## 变更摘要

- 作品导入模板新增「发稿时间」「作者」两列（可选）；旧两列模板仍可导入。
- 发稿时间接受 `yyyy-MM-dd HH:mm` / `yyyy-MM-dd HH:mm:ss`，naive 按上海时区
  解释并转 UTC 写入 `geo_tracked_work.published_at`，来源为 `article_record`
  （链接检查不降级覆盖）；非法格式行级 42215 报错。
- 手工添加接口（`POST /works/batch`）同步支持 `author`、`published_at`。
- `geo_tracked_work` 新增 `author VARCHAR(255) NULL`（迁移 geo_monitoring_0047）。
- 作品列表/详情接口新增 `author` 字段；导出「作品汇总」新增「作者」列。

## 契约变化

- `TrackedWorkRead` 新增可空 `author`。
- `TrackedWorkCreateInput` 新增可空 `author`、`published_at`（非法格式 422）。
- 导入模板四列表头；未知表头列仍拒绝。

## 原型影响

- 导入模板与导出列变更，前端下载模板展示无需改交互逻辑。

## 测试

- 解析器单测（格式/时区/非法值）；导入四列与旧模板兼容、行级错误；
  手工添加入库与 422；列表/详情/导出 author；链接检查保留 article_record。

## 生命周期 / README / 配置 / 部署影响

- 无；仅数据库新增可空列，迁移可安全回滚。
```

- [ ] **Step 3: Verify docs**

Run: `git diff --check`；确认两文件存在、标题结构、无敏感信息（真实账号/密钥/token）。
Expected: 无输出（diff check 干净）

- [ ] **Step 4: Commit**

```bash
git add docs/geo-monitor/作品引用追踪前端对接接口文档.md docs/change-notes/work-import-author-published-at.md
git commit -m "docs(geo-monitoring): work import author and publish time contract"
```

---

### Task 9: 全量回归与收尾

**Files:** 无（仅验证）

- [ ] **Step 1: Run monitoring domain tests**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring`
Expected: PASS

- [ ] **Step 2: Run migration baseline/roundtrip tests**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_migration_baseline.py backend\tests\test_migration_roundtrip.py backend\tests\test_migrations.py`
Expected: PASS（0047 进入基线）

- [ ] **Step 3: Run full backend suite**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests`
Expected: PASS

- [ ] **Step 4: Sync CodeGraph**

Run: `codegraph status`、`codegraph sync`、`codegraph status`
Expected: 同步成功；若索引失败单独报告，不推翻已通过测试

- [ ] **Step 5: Final diff check**

Run: `git status --short`、`git diff --check`
Expected: 无无关改动、无敏感信息、无乱码、diff check 干净

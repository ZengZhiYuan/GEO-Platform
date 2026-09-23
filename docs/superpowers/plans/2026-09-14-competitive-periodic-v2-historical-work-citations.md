# Weekly Report 2.6 Historical Work Citations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `competitive_periodic_v2` 周报新增 2.6，完整展示当前未删除且从各自入库时间起至报告周期结束前至少被引用一次的全部追踪文章，并保证正式报告重试和强制再生可复现。

**Architecture:** 新建独立的历史作品引用聚合模块，以 `TrackedWork.created_at` 为逐作品下界、`GeoReport.period_end` 为统一右开上界批量聚合 `WorkCitationEvent`，输出与 2.4 相同的卡片字段。正式报告把 2.6 完整结构保存到不对外暴露的 `GeoReport` JSON 快照并校验 SHA-256；预览实时计算，失败重试和强制再生只读冻结快照。

**Tech Stack:** Python 3、SQLAlchemy 2.0、Pydantic、Alembic、Jinja2、Playwright/Chromium、pytest

**Spec:** `docs/superpowers/specs/2026-09-14-competitive-periodic-v2-historical-work-citations-design.md`

## Global Constraints

- 仅支持 `template_code=competitive_periodic_v2`、`report_type=weekly`。
- 历史事件范围固定为每篇作品的 `[TrackedWork.created_at, report.period_end)`。
- 只展示 `TrackedWork.is_deleted=false` 且历史引用次数大于 0 的作品。
- 所有符合条件的作品全部展示，不截断、不抽样、不回退为前 5 篇。
- 引用次数使用 `COUNT(WorkCitationEvent.id)`，禁止累加 `matched_citation_count`。
- 2.1～2.5 行为保持不变；2.6 不调用 LLM。
- 内部历史快照不得进入普通报告 API、错误详情、日志、`data_scope_snapshot` 或 `report_llm_input_snapshot`。
- 所有后端命令使用 `backend/.venv` 的显式可执行文件。
- 当前分支只改必要文件；不得创建、切换、合并、提交或推送分支，除非用户另行明确授权。

---

## File Map

| 文件 | 单一职责 |
| --- | --- |
| `backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py` | 历史事件批量聚合、快照 Schema/校验、展示 context 转换 |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 把实时或冻结的 2.6 section 接入顶层 context |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 渲染 2.6 卡片、说明和空态 |
| `backend/app/geo_monitoring/reports/storage.py` | ORM 内部快照字段、首次冻结、hash 验证和失败重试复用 |
| `backend/app/geo_monitoring/reports/periodic_service.py` | 强制再生前置校验、深拷贝历史快照 |
| `backend/alembic/versions/20260914_0062_geo_monitoring_report_work_citation_history_snapshot.py` | `geo_report` 新增/删除内部快照与 hash 两列 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py` | 历史口径、字段、排序、全量和快照校验 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py` | context 接线和冻结输入测试 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py` | 模板位置、字段、空态和不截断测试 |
| `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py` | 重试与强制再生快照稳定性 |
| `backend/tests/geo_monitoring/reports/test_api.py` | 内部字段不出普通 API |
| `docs/change-notes/competitive-periodic-v2-historical-work-citations.md` | 实施变更、部署影响、验证证据与集成提示 |

---

### Task 1: 历史引用聚合与快照 Schema

**Files:**
- Create: `backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py`
- Create: `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py`
- Reference: `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py:51-342`
- Reference: `backend/app/geo_monitoring/services/work_citation_projection_read.py:704-854`

**Interfaces:**
- Consumes: `TrackedWork`、`WorkCitationEvent`、`Prompt`、`AIPlatform`、`format_local_datetime()`。
- Produces: `build_work_citation_history_snapshot(db, project_id, period_end, timezone) -> dict[str, Any]`。
- Produces: `validate_work_citation_history_snapshot(payload, *, project_id, period_end) -> dict[str, Any]`。
- Produces: `work_citation_history_section(payload) -> dict[str, Any]`。
- Produces: `WORK_CITATION_HISTORY_SCHEMA_VERSION = "1.0"`。

- [ ] **Step 1: 写失败测试，锁定逐作品时间下界、右开上界和软删除规则**

创建测试文件，用固定 UTC 时间显式设置作品 `created_at`，至少造出以下作品：

```python
ACTIVE_CREATED_AT = datetime(2026, 8, 20, 0, 0, tzinfo=timezone.utc)
PERIOD_END = datetime(2026, 9, 14, 0, 0, tzinfo=timezone.utc)


def make_work(*, project_id: int, title: str, suffix: str, is_deleted: bool = False):
    return TrackedWork(
        project_id=project_id,
        title=title,
        source_url=f"https://example.com/{suffix}",
        normalized_url=f"https://example.com/{suffix}",
        url_match_version=1,
        url_match_hash=(suffix[0] * 64),
        normalized_domain="example.com",
        source_name="示例来源",
        source_type="news_media",
        published_at=datetime(2026, 8, 1, 2, 0, tzinfo=timezone.utc),
        link_status="normal",
        created_at=ACTIVE_CREATED_AT,
        is_deleted=is_deleted,
    )


active = TrackedWork(
    project_id=project_id,
    title="历史被引作品",
    source_url="https://example.com/history",
    normalized_url="https://example.com/history",
    url_match_version=1,
    url_match_hash="a" * 64,
    normalized_domain="example.com",
    source_name="示例来源",
    source_type="news_media",
    published_at=datetime(2026, 8, 1, 2, 0, tzinfo=timezone.utc),
    link_status="normal",
    created_at=ACTIVE_CREATED_AT,
)
deleted = make_work(
    project_id=project_id, title="已删除作品", suffix="deleted", is_deleted=True
)
uncited = make_work(project_id=project_id, title="从未被引作品", suffix="uncited")
```

为 `active` 插入：

- `business_at == created_at - 1 秒`：必须排除；
- `business_at == created_at`：必须包含；
- 本周以前的事件：必须包含；
- `business_at == period_end`：必须排除；
- 同一事件 `matched_citation_count=3`：仍只计 1 次。

断言：

```python
snapshot = build_work_citation_history_snapshot(
    db, project_id, PERIOD_END, "Asia/Shanghai"
)
section = snapshot["section"]
assert section["active_tracked_work_count"] == 2
assert section["historically_cited_work_count"] == 1
assert [row["work_title"] for row in section["works"]] == ["历史被引作品"]
assert section["works"][0]["citation_count"] == 2
```

- [ ] **Step 2: 运行测试证明行为缺失**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py
```

Expected: collection error，提示 `competitive_periodic_work_citation_history` 模块不存在。

- [ ] **Step 3: 定义严格的 Pydantic 快照模型**

在新模块定义：

```python
WORK_CITATION_HISTORY_SCHEMA_VERSION = "1.0"


class WorkCitationHistoryRow(BaseModel):
    work_id: int = Field(ge=1)
    work_title: str
    tracking_started_at: datetime
    publish_platform: str
    published_at: str | None
    url: str
    citing_platforms: list[str]
    question_count: int = Field(ge=0)
    questions: list[str]
    citation_count: int = Field(ge=1)
    last_cited_at: str

    @model_validator(mode="after")
    def validate_question_count(self):
        if self.question_count != len(self.questions):
            raise ValueError("question_count_mismatch")
        return self


class WorkCitationHistorySection(BaseModel):
    status: dict[str, Any]
    as_of: str
    active_tracked_work_count: int = Field(ge=0)
    historically_cited_work_count: int = Field(ge=0)
    works: list[WorkCitationHistoryRow]

    @model_validator(mode="after")
    def validate_work_count(self):
        if self.historically_cited_work_count != len(self.works):
            raise ValueError("historically_cited_work_count_mismatch")
        if len({row.work_id for row in self.works}) != len(self.works):
            raise ValueError("duplicate_work_id")
        return self


class WorkCitationHistorySnapshot(BaseModel):
    schema_version: Literal["1.0"]
    project_id: int = Field(ge=1)
    period_end: datetime
    captured_at: datetime
    section: WorkCitationHistorySection
```

- [ ] **Step 4: 实现批量聚合，不按作品发查询**

聚合查询的共享条件使用 SQL 列比较：

```python
conditions = (
    TrackedWork.project_id == project_id,
    TrackedWork.is_deleted.is_(False),
    WorkCitationEvent.project_id == project_id,
    WorkCitationEvent.business_at >= TrackedWork.created_at,
    WorkCitationEvent.business_at < period_end,
)
```

主聚合按作品分组，引用次数必须是事件 ID 数量：

```python
select(
    TrackedWork,
    func.count(WorkCitationEvent.id).label("citation_count"),
    func.max(WorkCitationEvent.business_at).label("last_cited_at"),
).join(
    WorkCitationEvent, WorkCitationEvent.work_id == TrackedWork.id
).where(
    *conditions
).group_by(
    TrackedWork.id
)
```

平台按 `work_id + platform_code` 去重、Prompt 按 `work_id + prompt_id` 聚合首次引用时间；分别批量加载平台名和 Prompt 文本。组装后排序：

```python
rows.sort(
    key=lambda row: (
        -row["citation_count"],
        -(row.pop("_last_cited_sort")),
        row["work_id"],
    )
)
```

实现时不要对 datetime 直接取负值；保留 UTC timestamp 数值作为 `_last_cited_sort`，排序完成后删除该内部键。

- [ ] **Step 5: 实现快照身份校验和 context 提取**

```python
def validate_work_citation_history_snapshot(
    payload: dict[str, Any], *, project_id: int, period_end: datetime
) -> dict[str, Any]:
    parsed = WorkCitationHistorySnapshot.model_validate(payload)
    if parsed.project_id != project_id:
        raise BusinessException(
            message="该历史报告没有可用于强制再生的完整作品引用快照",
            code=40923,
            status_code=409,
            data={"fields": ["report_work_citation_history_snapshot.project_id"]},
        )
    if _as_utc(parsed.period_end) != _as_utc(period_end):
        raise BusinessException(
            message="该历史报告没有可用于强制再生的完整作品引用快照",
            code=40923,
            status_code=409,
            data={"fields": ["report_work_citation_history_snapshot.period_end"]},
        )
    return parsed.model_dump(mode="json")


def work_citation_history_section(payload: dict[str, Any]) -> dict[str, Any]:
    return deepcopy(payload["section"])
```

Pydantic `ValidationError` 必须转换为同一 `40923`，错误 data 仅返回字段路径与稳定 reason，不返回 payload 值。

- [ ] **Step 6: 增加字段、去重、排序、空态和 6 篇不截断测试**

测试至少断言：

```python
assert row.keys() >= {
    "work_id", "work_title", "tracking_started_at", "publish_platform",
    "published_at", "url", "citing_platforms", "question_count",
    "questions", "citation_count", "last_cited_at",
}
assert row["citing_platforms"] == ["DeepSeek", "通义千问"]
assert row["question_count"] == 2
assert row["questions"] == ["第一个问题", "第二个问题"]
assert len(snapshot_with_six_cited_works["section"]["works"]) == 6
```

再覆盖无未删除作品与存在作品但无引用两种空态。

- [ ] **Step 7: 运行专项测试直至通过**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py
```

Expected: PASS。

---

### Task 2: 接入 Context 与 Jinja 2.6

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py:884-1060`
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2:299-324`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py:349-521`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`

**Interfaces:**
- Consumes: Task 1 的 `build_work_citation_history_snapshot()`、`validate_work_citation_history_snapshot()`、`work_citation_history_section()`。
- Produces: 顶层 `context["work_citation_history"]` 与 `section_statuses["work_citation_history"]`。
- Produces: 2.6 HTML，位于 2.5 与第 3 章之间。

- [ ] **Step 1: 写失败的 context 测试**

加入两个用例：实时路径调用 builder，冻结路径不调用数据库 builder。

```python
from app.geo_monitoring.reports import competitive_periodic_context as context_module


def build_test_history_snapshot(project_id: int, period_end: datetime) -> dict:
    return {
        "schema_version": "1.0",
        "project_id": project_id,
        "period_end": period_end.isoformat(),
        "captured_at": period_end.isoformat(),
        "section": {
            "status": {
                "status": "complete",
                "reason_code": "complete",
                "reason": "历史引用数据已计算",
            },
            "as_of": "2026-09-14 08:00:00",
            "active_tracked_work_count": 1,
            "historically_cited_work_count": 1,
            "works": [
                {
                    "work_id": 9001,
                    "work_title": "历史文章",
                    "tracking_started_at": "2026-08-01T00:00:00+00:00",
                    "publish_platform": "示例来源",
                    "published_at": "2026-07-31 08:00:00",
                    "url": "https://example.com/history",
                    "citing_platforms": ["通义千问"],
                    "question_count": 1,
                    "questions": ["历史问题"],
                    "citation_count": 2,
                    "last_cited_at": "2026-09-01 09:00:00",
                }
            ],
        },
    }


def test_context_includes_live_work_citation_history(session_factory, monkeypatch):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    captured = {}

    def fake_build(db, project_id, period_end, timezone):
        captured.update(project_id=project_id, period_end=period_end, timezone=timezone)
        return build_test_history_snapshot(project_id, period_end)

    monkeypatch.setattr(context_module, "build_work_citation_history_snapshot", fake_build)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert context["work_citation_history"]["historically_cited_work_count"] == 1
    assert context["section_statuses"]["work_citation_history"]["status"] == "complete"
    assert captured["period_end"] == seed["period_end"]


def test_context_uses_supplied_history_snapshot_without_live_query(
    session_factory, monkeypatch
):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen_history = build_test_history_snapshot(seed["project_id"], seed["period_end"])
    monkeypatch.setattr(
        context_module,
        "build_work_citation_history_snapshot",
        lambda *args, **kwargs: pytest.fail("must not query live history"),
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            options={"work_citation_history_snapshot": frozen_history},
        )
    assert context["work_citation_history"] == frozen_history["section"]
```

- [ ] **Step 2: 运行 context 测试证明新键缺失**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py -k "work_citation_history"
```

Expected: FAIL，缺少 `work_citation_history`。

- [ ] **Step 3: 在 context builder 接入实时/冻结分支**

在构造 `context` 前解析：

```python
history_snapshot = (options or {}).get("work_citation_history_snapshot")
if history_snapshot is None:
    history_snapshot = build_work_citation_history_snapshot(
        db, project_id, period_end, timezone
    )
else:
    history_snapshot = validate_work_citation_history_snapshot(
        history_snapshot, project_id=project_id, period_end=period_end
    )
history_section = work_citation_history_section(history_snapshot)
```

写入：

```python
context["work_citation_history"] = history_section
context["section_statuses"]["work_citation_history"] = history_section["status"]
```

不要把 `history_snapshot` 合并到 `context["data_scope"]`。

- [ ] **Step 4: 写失败的 HTML 结构与字段测试**

测试用 seeded context 填入 6 篇作品，断言：

```python
assert html.index("2.5 作品引用总结与行动建议") < html.index(
    "2.6 全部追踪文章历史引用数据"
) < html.index("3. 指标分析（优化哪个信源）")
assert html.count('class="history-citation-card"') == 6
assert "历史引用 7 次" in html
assert "引用平台：DeepSeek、通义千问" in html
assert "涉及问题（2 个）：第一个问题；第二个问题" in html
section_2_6 = html[
    html.index("2.6 全部追踪文章历史引用数据"):
    html.index("3. 指标分析（优化哪个信源）")
]
assert "非上周新发" not in section_2_6
```

空态分别断言“当前尚未登记可追踪文章”和“暂无入库后的引用记录”。

- [ ] **Step 5: 运行 HTML 测试证明 2.6 尚未渲染**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py -k "history or 2_6"
```

Expected: FAIL，HTML 中没有 2.6 标题。

- [ ] **Step 6: 在模板中新增 2.6**

在 2.5 note 之后插入：

```jinja2
<h3>2.6 全部追踪文章历史引用数据</h3>
{% if work_citation_history.active_tracked_work_count == 0 %}
<p class="sec-note">当前尚未登记可追踪文章。</p>
{% elif work_citation_history.works %}
<p class="sec-note">统计当前未删除追踪文章自入库起至本报告周期结束前的全部引用；仅展示至少被引用 1 次的文章，共 {{ work_citation_history.historically_cited_work_count }} 篇。</p>
{% for work in work_citation_history.works %}
<div class="card history-citation-card">
  <p><strong>{{ work.work_title }}</strong></p>
  <p>发布平台：{{ work.publish_platform or '—' }} ｜ 发布时间：{{ work.published_at or '—' }} ｜ 引用平台：{{ work.citing_platforms | join('、') if work.citing_platforms else '—' }}</p>
  <p>文章链接：<span class="src">{{ work.url }}</span> ｜ 历史引用 {{ work.citation_count }} 次，最近引用 {{ work.last_cited_at }}</p>
  <p>涉及问题（{{ work.question_count }} 个）：{{ work.questions | join('；') if work.questions else '—' }}</p>
</div>
{% endfor %}
{% else %}
<p class="sec-note">截至本报告周期结束，当前未删除追踪文章暂无入库后的引用记录。</p>
{% endif %}
```

沿用 `.card { break-inside: avoid; }`；若现有 `.card` 没有该规则，只给 `.history-citation-card` 增加该打印样式。

- [ ] **Step 7: 运行 context 与 HTML 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py
```

Expected: PASS。

---

### Task 3: 增加内部快照列并冻结正式报告

**Files:**
- Create: `backend/alembic/versions/20260914_0062_geo_monitoring_report_work_citation_history_snapshot.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py:160-225,561-607`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`

**Interfaces:**
- Consumes: Task 1 的快照 builder/validator；现有 `canonical_json_hash()`。
- Produces: `GeoReport.report_work_citation_history_snapshot: dict | None`。
- Produces: `GeoReport.report_work_citation_history_hash: str | None`。
- Produces: `_ensure_report_work_citation_history_snapshot(db, report) -> dict[str, Any]`。

- [ ] **Step 1: 写失败测试，证明首次渲染失败后重试会漂移**

测试流程：

1. 创建待生成 V2 周报及一篇历史被引作品；
2. 第一次调用 `_render_competitive_periodic_content`，mock Chromium 抛错；
3. 断言报告行已经保存 snapshot 和 hash；
4. 删除作品并新增历史事件；
5. 第二次渲染捕获 context；
6. 断言 2.6 仍等于第一次快照。

关键断言：

```python
assert report.report_work_citation_history_snapshot is not None
assert report.report_work_citation_history_hash == canonical_json_hash(
    report.report_work_citation_history_snapshot
)
assert retried_context["work_citation_history"] == first_snapshot["section"]
```

- [ ] **Step 2: 运行用例证明 ORM 字段缺失**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py -k "work_citation_history_snapshot and retry"
```

Expected: FAIL，`GeoReport` 没有内部历史快照字段。

- [ ] **Step 3: 新增 ORM 字段与 Alembic 0062**

ORM：

```python
report_work_citation_history_snapshot: Mapped[dict | None] = mapped_column(
    JSON_VALUE, nullable=True
)
report_work_citation_history_hash: Mapped[str | None] = mapped_column(
    String(64), nullable=True
)
```

迁移：

```python
revision = "geo_monitoring_0062"
down_revision = "geo_monitoring_0061"


def upgrade() -> None:
    op.add_column(
        "geo_report",
        sa.Column("report_work_citation_history_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column("report_work_citation_history_hash", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_report", "report_work_citation_history_hash")
    op.drop_column("geo_report", "report_work_citation_history_snapshot")
```

迁移沿用仓库现有 PostgreSQL JSON variant 写法，不执行数据回填。

- [ ] **Step 4: 实现首次冻结、hash 校验与短事务提交**

在 `storage.py` 增加：

```python
def _ensure_report_work_citation_history_snapshot(
    db: Session, report: GeoReport
) -> dict[str, Any]:
    payload = report.report_work_citation_history_snapshot
    if payload is None:
        if report.supersedes_report_id is not None:
            raise _history_snapshot_error("missing")
        payload = build_work_citation_history_snapshot(
            db,
            report.project_id,
            report.period_end,
            _project_timezone(db, report.project_id),
        )
        report.report_work_citation_history_snapshot = payload
        report.report_work_citation_history_hash = canonical_json_hash(payload)
        db.commit()
        return payload

    payload = validate_work_citation_history_snapshot(
        payload, project_id=report.project_id, period_end=report.period_end
    )
    if canonical_json_hash(payload) != report.report_work_citation_history_hash:
        raise _history_snapshot_error("hash_mismatch")
    return payload
```

在构建 context 前执行并注入：

```python
options["work_citation_history_snapshot"] = (
    _ensure_report_work_citation_history_snapshot(db, report)
)
```

这样 Jinja/Chromium/OSS 失败前已经持久化快照；不要等到报告完成事务才保存。

- [ ] **Step 5: 验证迁移结构和失败重试稳定性**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py -k "work_citation_history_snapshot and retry"
```

Expected: Alembic 单 head 为 `geo_monitoring_0062`，离线 SQL 成功，测试 PASS。

---

### Task 4: 强制再生复制与 API 隔离

**Files:**
- Modify: `backend/app/geo_monitoring/reports/periodic_service.py:300-432`
- Modify: `backend/app/geo_monitoring/api/reports.py:96-126`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py:140-375,780-925`
- Modify: `backend/tests/geo_monitoring/reports/test_api.py:360-430`

**Interfaces:**
- Consumes: Task 3 的两个 `GeoReport` 字段和 Task 1 的 validator。
- Produces: 再生子版本继承同一内部历史快照；legacy 或损坏快照返回 `40923`。
- Produces: 普通 API 继续只返回显式 allowlist 字段。

- [ ] **Step 1: 写失败的强制再生测试**

覆盖：

```python
def test_force_regenerate_deep_copies_work_citation_history_snapshot(session_factory):
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        source = db.get(GeoReport, gen1_id)
        source_payload = deepcopy(source.report_work_citation_history_snapshot)
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        child = result.report
        assert child is not None
        assert child.report_work_citation_history_snapshot == source_payload
        assert child.report_work_citation_history_snapshot is not (
            source.report_work_citation_history_snapshot
        )
        assert child.report_work_citation_history_hash == (
            source.report_work_citation_history_hash
        )


def test_force_regenerate_rejects_legacy_report_without_history_snapshot(
    session_factory,
):
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        source = db.get(GeoReport, gen1_id)
        source.report_work_citation_history_snapshot = None
        source.report_work_citation_history_hash = None
        db.commit()
        with pytest.raises(BusinessException) as exc:
            trigger_periodic_report_for_project(
                db,
                seed["project_id"],
                _request(force_regenerate=True),
                dispatch_report=lambda report_id: dispatched.append(report_id),
            )
        assert exc.value.code == 40923
        assert len(_reports_for(db, seed["project_id"])) == 1
```

同步扩展 `_seed_and_reports()`，给现有可再生来源写入固定 `_WORK_CITATION_HISTORY_AUDIT` 和对应规范 JSON hash，避免原有再生测试因新前置条件失去有效来源。再增加 hash 不匹配、project/period_end 不匹配，均断言错误详情不含 URL 和问题文本。

- [ ] **Step 2: 运行用例证明子版本没有复制新字段**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py -k "work_citation_history_snapshot and force"
```

Expected: FAIL，子版本字段为空或 legacy 来源未拒绝。

- [ ] **Step 3: 在建子版本前校验来源快照并深拷贝**

在 `_validate_regeneration_source()` 中增加存在性、Schema、身份和 hash 校验；在新 `GeoReport` 构造中加入：

```python
report_work_citation_history_snapshot=deepcopy(
    source.report_work_citation_history_snapshot
),
report_work_citation_history_hash=source.report_work_citation_history_hash,
```

校验必须发生在 `db.add(child)` 之前。异常沿用 `40923`，data 只返回：

```python
{
    "report_id": source.id,
    "fields": ["report_work_citation_history_snapshot"],
    "reason": "missing",
}
```

- [ ] **Step 4: 写并运行 API 字段隔离测试**

为报告行写入含 URL 和 Prompt 的内部快照，调用创建响应、列表和详情序列化，断言：

```python
for payload in (trigger_payload, list_item, detail_payload):
    assert "report_work_citation_history_snapshot" not in payload
    assert "report_work_citation_history_hash" not in payload
    assert "https://secret.example/path" not in json.dumps(payload, ensure_ascii=False)
    assert "完整历史问题" not in json.dumps(payload, ensure_ascii=False)
```

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_api.py -k "work_citation_history or llm_audit"
```

Expected: PASS；`_serialize_report()` 保持显式 allowlist，无需返回新字段。

- [ ] **Step 5: 证明 2.6 不进入 LLM 输入**

在报告 LLM 事实包测试或 regeneration 测试中加入：

```python
fact_snapshot = build_report_source_optimization_fact_snapshot(
    report=report, context=context_with_history
)
serialized = json.dumps(fact_snapshot, ensure_ascii=False)
assert "work_citation_history" not in fact_snapshot
assert "完整历史问题" not in serialized
assert "https://secret.example/path" not in serialized
```

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_sources.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py
```

Expected: PASS。

---

### Task 5: Change-note、回归、PDF 视觉验收与 CodeGraph 状态

**Files:**
- Create: `docs/change-notes/competitive-periodic-v2-historical-work-citations.md`
- Verify: all files listed in File Map

**Interfaces:**
- Consumes: Tasks 1-4 的实现与测试证据。
- Produces: 可供 `test`/文档集成分支同步总 API 文档与原型映射的监测侧 change-note。

- [ ] **Step 1: 编写监测侧 change-note**

文档必须写明：

```markdown
# 二期周报 2.6 全部追踪文章历史引用数据

## 变更摘要
- 新增 2.6；逐作品范围为 `[created_at, period_end)`；仅未删除且至少被引一次；不截断。

## 报告与接口影响
- `competitive_periodic_v2` weekly PDF/HTML 章节结构变化。
- 普通 API 不新增响应字段；两个内部审计字段不对外返回。
- legacy 报告缺少 2.6 冻结快照时，强制再生返回 `40923`。

## 数据库与部署
- 迁移 `geo_monitoring_0062` 新增两个 nullable 列；不回填历史数据。
- 发布顺序为 migration -> API/report-worker。

## 验证
- 记录实际执行的 pytest、Alembic、视觉和 diff 检查结果。

## 集成提示
- `test` 或指定集成分支同步 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。
```

- [ ] **Step 2: 运行专项与报告域回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_sources.py backend\tests\geo_monitoring\reports\test_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports
```

Expected: 全部 PASS；不得用较小集合的结果宣称完整报告域回归通过。

- [ ] **Step 3: 运行 Alembic 与静态检查**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: 单 head `geo_monitoring_0062`；离线 SQL 成功；`git diff --check` 无输出。

- [ ] **Step 4: 导出并检查富数据 PDF**

使用现有报告 PDF seeded fixture，加入 6 篇历史被引作品、长 URL、无发布时间、双平台和长问题文本。运行现有 Chromium PDF 测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py
```

逐页确认：

- 2.6 位于 2.5 与第 3 章之间；
- 6 篇全部出现；
- 卡片不被不必要地跨页拆断；
- 长 URL/问题自动换行且不越过 A4 边界；
- 页脚、页码、2.1～2.5 与第 3 章保持正常。

- [ ] **Step 5: 最终范围与敏感信息检查**

Run:

```powershell
git status --short
git diff -- backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/app/geo_monitoring/reports/storage.py backend/app/geo_monitoring/reports/periodic_service.py backend/alembic/versions/20260914_0062_geo_monitoring_report_work_citation_history_snapshot.py backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py backend/tests/geo_monitoring/reports/test_api.py docs/change-notes/competitive-periodic-v2-historical-work-citations.md
rg -n "api[_-]?key|secret|password|token" docs/change-notes/competitive-periodic-v2-historical-work-citations.md
```

Expected: 只有计划范围内文件；无真实密钥、凭证、乱码或无关改动。

- [ ] **Step 6: 按仓库状态处理 CodeGraph**

当前仓库没有 `.codegraph/`，因此记录“未启用 CodeGraph，跳过同步”。如果实施时目录已由用户创建，则执行：

```powershell
codegraph status
codegraph sync
codegraph status
```

索引失败单独记录，不推翻已通过的测试结果。

---

## Final Acceptance Matrix

| 需求 | 实现任务 | 验收证据 |
| --- | --- | --- |
| 新增周报 2.6 | Task 2 | HTML 标题顺序与 PDF 视觉测试 |
| 全部未删除作品作为候选 | Task 1 | 软删除、未删除总数测试 |
| 入库以来而非仅本周 | Task 1 | `created_at` 左边界与历史周事件测试 |
| 至少被引一次才展示 | Task 1/2 | uncited 空卡片排除、空态测试 |
| 字段参照 2.4 | Task 1/2 | 标题、平台、时间、URL、引用次数、最近引用、问题字段断言 |
| 不限前 5 | Task 1/2 | 6 篇聚合与 6 张 HTML 卡片断言 |
| 重试/再生不漂移 | Task 3/4 | 渲染失败重试、深拷贝、live query 禁止测试 |
| 不泄露快照或送入 LLM | Task 4 | API allowlist 与 LLM 事实包测试 |
| 数据库可发布/回滚 | Task 3/5 | Alembic 单 head、离线 SQL、change-note |

实施完成前逐项回看本矩阵；任何一行缺少通过证据时不得声称功能完成。

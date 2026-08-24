# 作品引用追踪作品列表排序枚举扩展实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 `GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works` 的 `sort_by` 补充 `last_cited_at`（最近引用时间）与 `citation_count`（引用次数）两个枚举，统计口径与列表展示一致（限定 `start_at`/`end_at` 与 `platform_codes`）。

**Architecture:** 接口层 `sort_by` 校验 pattern 扩为四个枚举；服务层 `list_works` 把现有 `first_cited_at` 分支重构为通用「事件聚合」分支 —— 投影读路径按 `WorkCitationEvent`（`min/max(business_at)`、`count(id)`）聚合，legacy 路径按 `_eligible_event_select` CTE（`min/max(collected_at)`、`count(work_id)`）聚合，再按 `sort_by` 选择排序列。`created_at` 默认分支不变。

**Tech Stack:** Python / FastAPI / SQLAlchemy 2.0 / pytest / SQLite 测试库

## Global Constraints

- 统计口径：按当前查询范围（`start_at`/`end_at` + `platform_codes`）统计，非全量历史累计（见规格 2026-08-18-work-citation-works-sort-enums-design.md）。
- 事件粒度：`WorkCitationEvent` 按 `(work_id, observation_id)` 唯一，「引用次数」= 范围内引用该作品的回答（observation）数；legacy 路径 `.distinct()` 语义等价。
- 排序语义：`last_cited_at` 与 `first_cited_at` 一致用 `nullslast()`（未引用作品排最后）；`citation_count` 用 `func.coalesce(count, 0)`（asc 0 在前、desc 0 在后）；tiebreaker 均为 `TrackedWork.id`（reverse 时 desc）。
- `first_cited_at` 现有行为必须完全不变（nullslast + tiebreaker），由现有测试保护。
- 所有后端 Python / pytest 命令必须使用 `backend\.venv\Scripts\python.exe`；禁止系统 Python 或 Conda。
- 不改数据库结构与模型（无 migration）、不改前端代码、不动导出/趋势等其他接口。
- 提交信息以 `Co-Authored-By: Claude <noreply@anthropic.com>` 结尾。

---

### Task 1: API 校验扩展 + 服务聚合排序重构 + legacy 路径排序测试

**Files:**
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py:96`（`sort_by` pattern）
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:1166-1241`（`list_works` 排序分支重构）
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`（新增帮助函数 `_seed_works_citation_facts`，新增两个测试，插在 `test_summary_list_detail_and_citations_use_observation_facts`（约 897 行结束）之后）

**Interfaces:**
- Produces: `_seed_works_citation_facts(session_factory, *, project_id: int, works: list[dict]) -> None`，`works` 每项为 `{"work_id": int, "url": str, "collected_times": list[datetime]}`；每个 `collected_time` 生成一条引用该作品的 observation + 1 条 `ObservationCitation`。Task 2 复用。

- [ ] **Step 1: 新增种子帮助函数**

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 中 `_seed_citation_facts` 帮助函数之后添加（该文件已导入 `PromptSet`、`Prompt`、`MonitorRun`、`Observation`、`ObservationCitation`、`next_segment_id`、`build_citation_url_match_key`、`CURRENT_*` 常量，无需新增 import）：

```python
def _seed_works_citation_facts(
    session_factory,
    *,
    project_id: int,
    works: list[dict],
) -> None:
    """单 run 内为多个作品播种引用事实（作品列表排序测试用）。

    works 每项: {"work_id": int, "url": str, "collected_times": list[datetime]}
    每个 collected_time 生成一条引用该作品的 observation 与 1 条 citation。
    每条 observation 独占一个 prompt（平台统一 qwen_web），满足
    geo_observation 的 (run_id, prompt_id, platform_code) 唯一约束。
    不播种品牌/RunBrandScope/ObservationBrand：列表与投影事件构造均不依赖。
    """
    total_observations = sum(len(work["collected_times"]) for work in works)
    with session_factory() as db:
        prompt_set = PromptSet(
            project_id=project_id,
            set_name="作品引用排序测试问题集",
            version_no="v1",
            status="active",
            prompt_count=total_observations,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"work-citation-sort-{index}",
                prompt_text=f"排序测试问题 {index}",
                prompt_type="generic",
                enabled=True,
                sort_order=index,
            )
            for index in range(total_observations)
        ]
        db.add_all(prompts)
        db.flush()
        run = MonitorRun(
            run_no="WORK-CITATION-SORT-RUN-1",
            project_id=project_id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            brand_scope_version="v1",
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 6, 12, 0, 0),
            finished_at=datetime(2026, 8, 6, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        prompt_index = 0
        for work in works:
            key = build_citation_url_match_key(work["url"])
            assert key is not None
            for collected_at in work["collected_times"]:
                observation = Observation(
                    id=next_segment_id(),
                    project_id=project_id,
                    run_id=run.id,
                    prompt_id=prompts[prompt_index].id,
                    platform_code="qwen_web",
                    status="success",
                    is_valid=True,
                    contains_brand=True,
                    raw_text="测试回答",
                    normalized_text="测试回答",
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                    collected_at=collected_at,
                )
                prompt_index += 1
                db.add(observation)
                db.flush()
                db.add(
                    ObservationCitation(
                        id=next_segment_id(),
                        observation_id=observation.id,
                        citation_no=1,
                        title="测试文章",
                        url=work["url"],
                        domain="example.com",
                        normalized_url=key.normalized_url,
                        normalized_domain="example.com",
                        url_match_version=key.version,
                        url_match_hash=key.sha256,
                        source_type="enterprise_official",
                        site_name="示例官网",
                        quoted_text="引用证据",
                        is_citation=True,
                    )
                )
        db.commit()
```

- [ ] **Step 2: 新增失败测试（legacy 路径排序 + 无效枚举 422）**

在 `test_summary_list_detail_and_citations_use_observation_facts` 测试函数之后添加：

```python
def test_works_list_sorts_by_last_cited_at_and_citation_count(
    client, session_factory, project_id
) -> None:
    work_a = _create_work(
        client, project_id, url="https://example.com/sort/a", title="作品甲"
    )
    work_b = _create_work(
        client, project_id, url="https://example.com/sort/b", title="作品乙"
    )
    work_c = _create_work(
        client, project_id, url="https://example.com/sort/c", title="未引用作品丙"
    )
    _seed_works_citation_facts(
        session_factory,
        project_id=project_id,
        works=[
            {
                "work_id": work_a["id"],
                "url": "https://example.com/sort/a",
                "collected_times": [
                    datetime(2026, 8, 5, 9, 30, 0),
                    datetime(2026, 8, 6, 10, 15, 0),
                ],
            },
            {
                "work_id": work_b["id"],
                "url": "https://example.com/sort/b",
                "collected_times": [datetime(2026, 8, 6, 11, 0, 0)],
            },
        ],
    )
    common_params = {
        "start_at": "2026-08-01T00:00:00+08:00",
        "end_at": "2026-08-08T00:00:00+08:00",
    }
    base = f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works"

    def _ids(**overrides) -> list[int]:
        body = client.get(
            base, params={**common_params, "page_size": 10, **overrides}
        ).json()
        assert body["code"] == 0, body
        return [item["id"] for item in body["data"]["items"]]

    # last_cited_at desc：乙(8/6 11:00) > 甲(8/6 10:15)，未引用丙最后
    assert _ids(sort_by="last_cited_at", sort_order="desc") == [
        work_b["id"],
        work_a["id"],
        work_c["id"],
    ]
    # last_cited_at asc：未引用丙仍最后（nullslast）
    assert _ids(sort_by="last_cited_at", sort_order="asc") == [
        work_a["id"],
        work_b["id"],
        work_c["id"],
    ]
    # citation_count desc：甲 2 次 > 乙 1 次 > 丙 0 次
    assert _ids(sort_by="citation_count", sort_order="desc") == [
        work_a["id"],
        work_b["id"],
        work_c["id"],
    ]
    # citation_count asc：0 次在前
    assert _ids(sort_by="citation_count", sort_order="asc") == [
        work_c["id"],
        work_b["id"],
        work_a["id"],
    ]


def test_works_list_rejects_unknown_sort_by(client, project_id) -> None:
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
        params={"sort_by": "bogus", "page_size": 10},
    )
    # 校验错误按项目惯例返回 HTTP 200 + body code=422
    assert response.status_code == 200
    assert response.json()["code"] == 422
```

- [ ] **Step 3: 运行测试确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "sort"
```

Expected: `test_works_list_sorts_by_last_cited_at_and_citation_count` FAIL（新枚举被现有 pattern `^(created_at|first_cited_at)$` 拒绝，返回 422，`_ids` 断言 code==0 失败）；`test_works_list_rejects_unknown_sort_by` PASS。

- [ ] **Step 4: 实现接口 pattern 扩展**

`backend/app/geo_monitoring/api/work_citation_tracking.py:96`：

```python
    sort_by: str = Query("created_at", pattern="^(created_at|first_cited_at|last_cited_at|citation_count)$"),
```

- [ ] **Step 5: 实现服务层聚合排序重构**

替换 `backend/app/geo_monitoring/services/work_citation_tracking.py` 中 `list_works` 从 `reverse = sort_order == "desc"` 到 `created_at` 分支结束（现约 1166-1241 行）的整段逻辑：

```python
    reverse = sort_order == "desc"
    if sort_by in ("first_cited_at", "last_cited_at", "citation_count"):
        if _projection_read_enabled():
            event_agg = (
                select(
                    WorkCitationEvent.work_id,
                    func.min(WorkCitationEvent.business_at).label("first_cited_at"),
                    func.max(WorkCitationEvent.business_at).label("last_cited_at"),
                    func.count(WorkCitationEvent.id).label("citation_count"),
                )
                .where(
                    WorkCitationEvent.project_id == project_id,
                    WorkCitationEvent.business_at >= store_to_utc(period_start),
                    WorkCitationEvent.business_at < store_to_utc(period_end),
                    *(
                        [WorkCitationEvent.platform_code.in_(platform_codes)]
                        if platform_codes
                        else []
                    ),
                )
                .group_by(WorkCitationEvent.work_id)
                .subquery()
            )
        else:
            event_statement = _eligible_event_select(
                project_id,
                start_at=period_start,
                end_at=period_end,
                platform_codes=platform_codes,
            )
            if event_statement is None:  # pragma: no cover - 未限定 work_ids
                raise AssertionError("eligible event statement unexpectedly empty")
            event_cte = event_statement.cte("work_list_eligible_events")
            event_agg = (
                select(
                    event_cte.c.work_id,
                    func.min(event_cte.c.collected_at).label("first_cited_at"),
                    func.max(event_cte.c.collected_at).label("last_cited_at"),
                    func.count(event_cte.c.work_id).label("citation_count"),
                )
                .group_by(event_cte.c.work_id)
                .subquery()
            )
        if sort_by == "first_cited_at":
            sort_column = event_agg.c.first_cited_at
        elif sort_by == "last_cited_at":
            sort_column = event_agg.c.last_cited_at
        else:
            # 未引用作品 outerjoin 后计数为 NULL，统一 coalesce 为 0
            sort_column = func.coalesce(event_agg.c.citation_count, 0)
        if sort_by == "citation_count":
            # 计数无 NULL，asc 0 在前、desc 0 在后
            aggregate_order = sort_column.desc() if reverse else sort_column.asc()
        else:
            aggregate_order = (
                sort_column.desc().nullslast()
                if reverse
                else sort_column.asc().nullslast()
            )
        work_statement = (
            select(TrackedWork)
            .outerjoin(event_agg, event_agg.c.work_id == TrackedWork.id)
            .where(*conditions)
            .order_by(
                aggregate_order, TrackedWork.id.desc() if reverse else TrackedWork.id
            )
        )
    else:
        work_statement = (
            select(TrackedWork)
            .where(*conditions)
            .order_by(
                TrackedWork.created_at.desc() if reverse else TrackedWork.created_at,
                TrackedWork.id.desc() if reverse else TrackedWork.id,
            )
        )
```

注意：`WorkCitationEvent` 已在模块顶部导入（约 30 行），无需分支内再 import；`store_to_utc`、`func`、`select` 均已导入。原 `first_cited_at` 分支内的 `from app.geo_monitoring.models import WorkCitationEvent` 行删除。

- [ ] **Step 6: 运行排序测试确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "sort"
```

Expected: 全部 PASS（含既有 `test_summary_list_detail_and_citations_use_observation_facts` 中 first_cited_at 排序断言）。

- [ ] **Step 7: 运行整个测试文件确认无回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

Expected: 全部 PASS。

- [ ] **Step 8: 提交**

```bash
git add backend/app/geo_monitoring/api/work_citation_tracking.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat: support last_cited_at and citation_count sort for tracked works list

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 2: 投影读路径排序等价测试

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`（顶部 import 增加 `_seed_works_citation_facts`；新增一个测试，插在 `test_works_projection_read_matches_realtime` 之后）

**Interfaces:**
- Consumes: `_seed_works_citation_facts`（Task 1 产出）、既有 `_seed_run_state`、`_seed_work_state`、`_projection_settings`、`_common_params`、`replace_run_projection`。
- Produces: 无（等价性回归测试）。

- [ ] **Step 1: 更新 import 并新增等价测试**

`backend/tests/geo_monitoring/test_work_citation_projection_api.py` 顶部（约 24-29 行）：

```python
from tests.geo_monitoring.test_work_citation_tracking_api import (
    _create_project,
    _create_work,
    _enable_work_projection,
    _seed_citation_facts,
    _seed_works_citation_facts,
)
```

在 `test_works_projection_read_matches_realtime` 测试之后新增：

```python
def test_works_sort_by_last_cited_at_and_citation_count_matches_realtime(
    client, session_factory, project_id, monkeypatch
) -> None:
    work_a = _create_work(
        client, project_id, url="https://example.com/sort/a", title="作品甲"
    )
    work_b = _create_work(
        client, project_id, url="https://example.com/sort/b", title="作品乙"
    )
    work_c = _create_work(
        client, project_id, url="https://example.com/sort/c", title="未引用作品丙"
    )
    _seed_works_citation_facts(
        session_factory,
        project_id=project_id,
        works=[
            {
                "work_id": work_a["id"],
                "url": "https://example.com/sort/a",
                "collected_times": [
                    datetime(2026, 8, 5, 9, 30, 0),
                    datetime(2026, 8, 6, 10, 15, 0),
                ],
            },
            {
                "work_id": work_b["id"],
                "url": "https://example.com/sort/b",
                "collected_times": [datetime(2026, 8, 6, 11, 0, 0)],
            },
        ],
    )
    with session_factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.project_id == project_id)
        ).scalars().first()
        run_id = run.id
    with session_factory() as db:
        replace_run_projection(db, run_id)
        db.commit()
    _seed_run_state(
        session_factory,
        run_id=run_id,
        processed_at=datetime(2026, 8, 7, 16, 0, 0),
    )
    for work in (work_a, work_b):
        _seed_work_state(session_factory, project_id=project_id, work_id=work["id"])

    _projection_settings(monkeypatch, read_enabled=True)
    try:
        last_cited = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                **_common_params(),
                "sort_by": "last_cited_at",
                "sort_order": "desc",
                "page_size": 10,
            },
        ).json()
        by_count = client.get(
            f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works",
            params={
                **_common_params(),
                "sort_by": "citation_count",
                "sort_order": "desc",
                "page_size": 10,
            },
        ).json()
    finally:
        from app.core.config import get_settings

        get_settings.cache_clear()

    assert last_cited["code"] == 0, last_cited
    assert [item["id"] for item in last_cited["data"]["items"]] == [
        work_b["id"],
        work_a["id"],
        work_c["id"],
    ]
    assert by_count["code"] == 0, by_count
    assert [item["id"] for item in by_count["data"]["items"]] == [
        work_a["id"],
        work_b["id"],
        work_c["id"],
    ]
```

- [ ] **Step 2: 运行测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "sort"
```

Expected: PASS（实现已在 Task 1 落地，此测试验证投影读路径与 legacy 路径排序一致；按实际输出汇报，若首次即通过属预期）。

- [ ] **Step 3: 运行整个测试文件确认无回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py
```

Expected: 全部 PASS。

- [ ] **Step 4: 提交**

```bash
git add backend/tests/geo_monitoring/test_work_citation_projection_api.py
git commit -m "test: verify projection read path sorts by last_cited_at and citation_count

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 3: 接口文档与 change-note

**Files:**
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md:398`（§6.2 `sort_by` 参数行）
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md:409`（§6.2 前端请求规则排序说明）
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md:1108`（§9 `CitationTrackingFilters` 的 `sortBy` 类型）
- Create: `docs/change-notes/work-citation-works-sort-enums.md`

- [ ] **Step 1: 更新 §6.2 参数表**

`docs/geo-monitor/作品引用追踪前端对接接口文档.md:398`，将：

```markdown
| `sort_by` | enum | `created_at` | `created_at`、`first_cited_at` |
```

替换为：

```markdown
| `sort_by` | enum | `created_at` | `created_at`、`first_cited_at`、`last_cited_at`、`citation_count` |
```

- [ ] **Step 2: 更新 §6.2 排序规则说明**

`docs/geo-monitor/作品引用追踪前端对接接口文档.md:409`，将：

```markdown
- `first_cited_at=null` 的未引用作品始终排在有引用作品后面。
```

替换为：

```markdown
- `first_cited_at` / `last_cited_at` 为 `null` 的未引用作品在时间类排序下始终排在有引用作品后面；`citation_count` 按查询时间范围与平台筛选内的引用次数排序（未引用作品为 0），其余条件按 `created_at` 排序。
```

- [ ] **Step 3: 更新 §9 TS 类型**

`docs/geo-monitor/作品引用追踪前端对接接口文档.md:1108`，将：

```ts
  sortBy: 'created_at' | 'first_cited_at'
```

替换为：

```ts
  sortBy: 'created_at' | 'first_cited_at' | 'last_cited_at' | 'citation_count'
```

- [ ] **Step 4: 新增 change-note**

创建 `docs/change-notes/work-citation-works-sort-enums.md`（参考 `work-citation-import-dedup.md` 格式）：

```markdown
# 作品追踪列表排序枚举扩展

## 契约变化

`GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works` 的 `sort_by` 枚举由 `created_at`、`first_cited_at` 扩展为四个：

- `created_at`：创建追踪时间（默认，不变）。
- `first_cited_at`：首次引用时间（不变）。
- `last_cited_at`：最近引用时间，按查询时间范围与 `platform_codes` 筛选内最后一条引用事件的业务时间；未引用作品为 `null`，在 asc / desc 下均排最后。
- `citation_count`：引用次数，按查询时间范围与 `platform_codes` 筛选内引用该作品的回答数（同一回答内多条引用只计一次）；未引用作品为 0，asc 时在前、desc 时在后。

排序 tiebreaker 均为作品 id（与 `sort_order` 同向）。`sort_order` 行为不变；无效枚举仍返回 422。

## 前端影响

列表排序下拉新增「最近引用时间」「引用次数」两个选项；排序切换行为与现有刷新矩阵一致（仅刷新 works 并回第 1 页），无页面结构变化。

## 生命周期、配置与部署影响

无配置项、worker、任务生命周期、数据库或部署变化。

## 验证

专项测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py
```

覆盖 legacy 与投影读两路径下 `last_cited_at` / `citation_count` 的 asc / desc 排序、未引用作品位置、无效枚举 422，以及投影读路径与 legacy 路径排序一致性。
```

- [ ] **Step 5: 验证**

文档-only 任务，不运行 pytest；执行：

```powershell
git diff --check
```

并人工核对：`docs/geo-monitor/作品引用追踪前端对接接口文档.md` 三处修改（398、409、1108 行）与 change-note 文件存在、无乱码、无敏感信息。

- [ ] **Step 6: 提交**

```bash
git add docs/geo-monitor/作品引用追踪前端对接接口文档.md docs/change-notes/work-citation-works-sort-enums.md
git commit -m "docs: document works sort enums last_cited_at and citation_count

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 4: 完整回归与 CodeGraph 同步

- [ ] **Step 1: 完整 geo_monitoring 回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

Expected: 全部 PASS（按实际输出汇报；若有失败，先收集证据定位根因，不自动修复）。

- [ ] **Step 2: CodeGraph 同步**

```powershell
codegraph status
codegraph sync
codegraph status
```

若索引失败单独报告，不推翻已通过测试。

- [ ] **Step 3: 收尾核对**

```powershell
git status --short
git diff --check
```

Expected: 无无关改动、无空白错误；与规格（2026-08-18-work-citation-works-sort-enums-design.md）逐项核对完成。

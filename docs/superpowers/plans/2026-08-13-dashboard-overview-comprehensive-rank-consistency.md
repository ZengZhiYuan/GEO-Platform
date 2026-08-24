# Dashboard Overview comprehensive_rank 口径对齐 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `GET /dashboard/overview` 同一响应里目标品牌的 `kpis.comprehensive_rank` 与 `competitor_preview.boards.mention_rate` 目标行同值，模力指数不再把全品牌名次压缩成配置集名次。

**Architecture:** Overview builder 在竞品分析返回后，用 mention_rate 目标行的 `comprehensive_rank` 覆盖 KPI；竞品失败则 KPI 名次置 `null`。`ranking_scope_for_collection_source` 成为唯一选择函数（molizhishu → `all`，其他 → `configured`），竞品服务与 `_resolve_target_rank`（平台卡）共用，避免两处各写一份采集来源判断。

**Tech Stack:** Python、FastAPI、SQLAlchemy 2.0、Observation / Metric Engine、`build_comprehensive_ranking`、pytest。

## Global Constraints

- 仅修改监测域服务、对应测试和 `docs/change-notes/`；不改前端、迁移、两份监测总文档。
- 不平行实现第二套综合排名算法；计算入口仍是 `build_comprehensive_ranking`。
- 不把竞品的 mention_rate / average_rank / share_of_voice 回填 Overview KPI。
- 不向 Overview 增加 `comprehensive_rank_scope`；不把另外三类竞品榜加回 Overview。
- 不改 `/trends?metric_code=comprehensive_rank` 与报告模板的 `ranking_scope="configured"`。
- 所有后端命令使用 `backend\.venv\Scripts\python.exe`；测试用 SQLite / Stub，不连接真实平台。
- 不创建、切换、提交或推送分支，除非用户另行明确要求。
- 不修改当前工作树里与本任务无关的已有改动（answers / conversations / 其它未跟踪文档）。

---

## File Structure

- Modify: `backend/app/geo_monitoring/services/brand_ranking_engine.py` — 新增 `ranking_scope_for_collection_source`。
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py` — 两处 `ranking_scope="all" if is_molizhishu else "configured"` 改为调用该函数。
- Modify: `backend/app/geo_monitoring/services/observation_readers.py` — `_resolve_target_rank` 按锚点 Run `collection_source` 选择范围。
- Modify: `backend/app/geo_monitoring/services/dashboard.py` — 竞品结果覆盖 `kpis.comprehensive_rank`；失败置 `null`。
- Modify: `backend/tests/geo_monitoring/test_brand_ranking_engine.py` — helper 纯函数测试。
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py` — 同响应不变式、模力指数不压缩、竞品失败、官方采集、平台卡。
- Create: `docs/change-notes/dashboard-overview-comprehensive-rank-consistency.md`。

---

### Task 1: ranking_scope 选择函数

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_ranking_engine.py`
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`（约 713、1082 行）
- Test: `backend/tests/geo_monitoring/test_brand_ranking_engine.py`

**Interfaces:**

- Consumes: 锚点 Run 的 `collection_source: str | None`
- Produces: `ranking_scope_for_collection_source(collection_source: str | None) -> Literal["configured", "all"]`

- [ ] **Step 1: 写失败测试**

在 `test_brand_ranking_engine.py` 追加：

```python
from app.geo_monitoring.services.brand_ranking_engine import (
    ranking_scope_for_collection_source,
)


def test_ranking_scope_for_collection_source_molizhishu_is_all():
    assert ranking_scope_for_collection_source("molizhishu") == "all"


def test_ranking_scope_for_collection_source_official_and_empty_are_configured():
    assert ranking_scope_for_collection_source("official") == "configured"
    assert ranking_scope_for_collection_source(None) == "configured"
    assert ranking_scope_for_collection_source("") == "configured"
```

- [ ] **Step 2: 跑测试确认失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_ranking_engine.py -k "ranking_scope_for_collection_source"
```

Expected: FAIL，`ImportError` 或 `AttributeError`（函数尚未定义）。

- [ ] **Step 3: 最小实现并接到竞品服务**

在 `brand_ranking_engine.py` 的 `RankingScope` 之后新增：

```python
_COLLECTION_SOURCE_MOLIZHISHU = "molizhishu"


def ranking_scope_for_collection_source(
    collection_source: str | None,
) -> RankingScope:
    if collection_source == _COLLECTION_SOURCE_MOLIZHISHU:
        return "all"
    return "configured"
```

`competitor_analysis.py` 增加 import，并把两处

```python
ranking_scope="all" if is_molizhishu else "configured",
```

改为

```python
ranking_scope=ranking_scope_for_collection_source(
    run.collection_source if run is not None else None
),
```

`is_molizhishu` 仍用于 `sort_by_comprehensive_rank` 与 `comprehensive_rank_scope`，不要删。

- [ ] **Step 4: 跑测试确认通过**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_ranking_engine.py
```

Expected: PASS。

---

### Task 2: Overview 同响应不变式与模力指数不压缩（失败测试）

**Files:**

- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**

- Consumes: `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`
- Produces: `_seed_dashboard_molizhishu_unknown_brand_ranks_first`、四个新测试函数

- [ ] **Step 1: 写入模力指数夹具**

在 `test_dashboard_api.py` 的 Observation 测试区域新增 helper。模式对齐 `_seed_dashboard_competitor_preview_prompt_filter_scope`：`ensure_fact_tables` → `init_segment_ids` → 再建实体。

精确数据：

| 实体 | 数据 |
| --- | --- |
| 品牌 | 目标「目标品牌」、竞品「竞品A」 |
| Prompt | 一个 `contains_brand=False` 的 enabled 问题 |
| Platform | `molizhishu_doubao_web` / adapter `molizhishu` |
| Run | `collection_source="molizhishu"`，completed，`fact_integrity_status="passed"`，`platform_codes=["molizhishu_doubao_web"]` |
| Scope | `freeze_run_brand_scope` + `ensure_provider_only_run_brand_scope(display_name="未知品牌")` |
| Observation | 一条 success / valid / `contains_brand=False` |
| ObservationBrand | 未知品牌 `rank_no=1`，目标 `rank_no=2`，竞品 `rank_no=3`；均 `is_mentioned=True`、`rank_source="provider"` |

返回 `project_id`、`run_id`、`target_brand_id`。

另加行读取助手：

```python
def _overview_target_mention_rank(overview: dict[str, Any]) -> int | None:
    rows = overview["competitor_preview"]["boards"]["mention_rate"]
    target = next((row for row in rows if row.get("is_target")), None)
    if target is None:
        return None
    return target.get("comprehensive_rank")
```

- [ ] **Step 2: 写入会失败的 API 回归**

```python
def test_dashboard_overview_molizhishu_comprehensive_rank_not_compressed_to_configured(
    client, session_factory
):
    seeded = _seed_dashboard_molizhishu_unknown_brand_ranks_first(session_factory)
    overview = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    competitor = _get_internal_competitor_analysis_scoped(
        session_factory, seeded["project_id"]
    )
    preview_rank = _overview_target_mention_rank(overview)
    assert preview_rank == 2
    assert competitor["kpis"]["comprehensive_rank"] == 2
    assert overview["kpis"]["comprehensive_rank"] == 2
    assert overview["kpis"]["comprehensive_rank"] == preview_rank


def test_dashboard_overview_official_comprehensive_rank_matches_preview_target_row(
    client, observation_golden_project, session_factory
):
    project_id = observation_golden_project["project_id"]
    overview = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    ).json()["data"]
    competitor = _get_internal_competitor_analysis_scoped(session_factory, project_id)
    preview_rank = _overview_target_mention_rank(overview)
    assert overview["kpis"]["comprehensive_rank"] == preview_rank
    assert overview["kpis"]["comprehensive_rank"] == competitor["kpis"]["comprehensive_rank"]


def test_dashboard_overview_competitor_failure_clears_kpi_comprehensive_rank(
    client, observation_golden_project, monkeypatch
):
    import app.geo_monitoring.services.competitor_analysis as competitor_module

    def _boom(*_args, **_kwargs):
        raise RuntimeError("competitor unavailable")

    monkeypatch.setattr(competitor_module, "get_competitor_analysis", _boom)
    project_id = observation_golden_project["project_id"]
    overview = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    ).json()["data"]
    assert overview["competitor_preview"]["boards"]["mention_rate"] == []
    assert overview["kpis"]["comprehensive_rank"] is None


def test_dashboard_overview_platform_comprehensive_rank_matches_molizhishu_global(
    client, session_factory
):
    seeded = _seed_dashboard_molizhishu_unknown_brand_ranks_first(session_factory)
    overview = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    platform_rank = overview["platforms"][0]["analysis"]["comprehensive_rank"]
    assert platform_rank == 2
    assert platform_rank == overview["kpis"]["comprehensive_rank"]
```

- [ ] **Step 3: 跑测试确认失败原因正确**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank_not_compressed or competitor_failure_clears_kpi or platform_comprehensive_rank_matches_molizhishu"
```

Expected:

- 模力指数测试：`overview["kpis"]["comprehensive_rank"] == 2` 失败，实际为 `1`。
- 竞品失败测试：KPI 名次不是 `None`。
- 平台卡测试：`platform_rank == 2` 失败，实际为 `1`。

官方采集测试在现网两边都是配置集，可能已通过；保留作回归。

---

### Task 3: Overview 覆盖 KPI 名次，并修正平台卡 helper

**Files:**

- Modify: `backend/app/geo_monitoring/services/dashboard.py`（`_build_dashboard_overview_from_scope` 与空预览 helper 附近）
- Modify: `backend/app/geo_monitoring/services/observation_readers.py`（`_resolve_target_rank`）

**Interfaces:**

- Consumes: Task 1 的 `ranking_scope_for_collection_source`；`get_competitor_analysis` 返回的 `boards.mention_rate` / `kpis`
- Produces: `_comprehensive_rank_from_competitor_preview(competitor_data: dict[str, Any]) -> int | None`

- [ ] **Step 1: Dashboard 覆盖规则**

新增：

```python
def _comprehensive_rank_from_competitor_preview(
    competitor_data: dict[str, Any],
) -> int | None:
    boards = competitor_data.get("boards") or {}
    for row in boards.get("mention_rate") or []:
        if row.get("is_target"):
            return row.get("comprehensive_rank")
    kpis = competitor_data.get("kpis") or {}
    return kpis.get("comprehensive_rank")
```

在 `_build_dashboard_overview_from_scope` 里，`kpis` 已由 `build_overview_metrics_payload` 生成之后：

```python
    try:
        competitor_data = competitor_analysis_service.get_competitor_analysis(
            db,
            project_id,
            run_id=anchor.id,
            run_ids=period_run_ids if len(period_run_ids) > 1 else None,
            platform_codes=platform_codes,
            prompt_ids=prompt_ids,
            start_at=None,
            end_at=None,
        )
    except Exception:  # noqa: BLE001
        competitor_data = {"boards": {"mention_rate": []}, "kpis": {}}
        kpis["comprehensive_rank"] = None
    else:
        kpis["comprehensive_rank"] = _comprehensive_rank_from_competitor_preview(
            competitor_data
        )
```

不要回填其它 KPI 字段。

- [ ] **Step 2: `_resolve_target_rank` 按采集来源选范围**

```python
from app.geo_monitoring.services.brand_ranking_engine import (
    build_comprehensive_ranking,
    ranking_scope_for_collection_source,
)

def _resolve_target_rank(db: Session, scope: ObservationScope) -> int | None:
    if not scope.eligible.run_ids:
        return None
    ranking_scope = "configured"
    if scope.eligible.anchor_run_id is not None:
        run = get_run(db, scope.eligible.anchor_run_id)
        ranking_scope = ranking_scope_for_collection_source(run.collection_source)
    ranks = build_comprehensive_ranking(db, scope, ranking_scope=ranking_scope)
    for row in ranks:
        if row.is_target and row.comprehensive_rank is not None:
            return int(row.comprehensive_rank)
    target = db.execute(
        select(Brand).where(
            Brand.project_id == scope.project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalar_one_or_none()
    if target is None:
        return None
    for row in ranks:
        if row.brand_id == target.id and row.comprehensive_rank is not None:
            return int(row.comprehensive_rank)
    return None
```

`ranking_scope="all"` 且目标未被观测时返回 `None`，不得回退再算 `configured`。

- [ ] **Step 3: 跑 Task 2 测试确认通过**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank_not_compressed or official_comprehensive_rank_matches_preview or competitor_failure_clears_kpi or platform_comprehensive_rank_matches_molizhishu"
```

Expected: PASS。

---

### Task 4: 回归与 change-note

**Files:**

- Create: `docs/change-notes/dashboard-overview-comprehensive-rank-consistency.md`
- Reference: spec `docs/superpowers/specs/2026-08-13-dashboard-overview-comprehensive-rank-consistency-design.md`

- [ ] **Step 1: 写 change-note**

记录：根因（KPI 写死 configured，预览沿用竞品采集来源分支）、契约（两字段同值；模力指数不压缩）、测试命令、无迁移/无总文档修改、趋势与报告不在本轮。

- [ ] **Step 2: 跑指定回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank or competitor_preview"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_competitor_analysis_api.py -k "comprehensive_rank"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_ranking_engine.py
```

Expected: PASS；不得 skip 或放宽竞品分析「全局名次不被配置榜压缩」的既有断言。

- [ ] **Step 3: 把 spec 状态改为已确认并已实施**

修改 spec 文首 `状态：待确认` 为 `状态：已确认，已实施`。

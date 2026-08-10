# global-rank-competitiveness 新增 scope 筛选参数 — 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 `GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness` 新增 `scope` 查询参数（`all` / `followed`），`followed` 仅返回目标品牌与竞品、保留全池名次。

**Architecture:** API 层新增 `scope: Literal["all", "followed"] = Query("all")` 并在缓存参数非默认时加入 `params["scope"]="followed"`（默认 `all` 保持 canonical 缓存键）；API 层将 `scope` 转换为 `followed_only: bool` 透传 `_build_global_rank_from_scope` → `get_global_rank_competitiveness`；服务层在 items 构建后、分页前按 `is_target or is_followed_competitor` 过滤，名次不重排。

**Tech Stack:** FastAPI / SQLAlchemy 2.0 / pytest / 项目既有 Observation 事实模型。

## Global Constraints

- 设计规格：`docs/superpowers/specs/2026-08-06-global-rank-scope-filter-design.md`（已确认）。
- 已确认口径：**仅过滤，保留全局名次**（`mention_rank` / `comprehensive_rank` 过滤后可能跳号，如 1、3）。
- 缓存规则：canonical 参数集 `competitor_global_rank = {"page": 1, "page_size": 20}`（`analytics_cache.py:102`）不得被默认路径改变；`scope=followed` 必须偏离 canonical 绕过缓存。
- 服务层 `_build_global_rank_from_scope` 签名已有定位参数 `scope`（ObservationScope/AnalysisScope 对象），筛选参数统一命名 `followed_only: bool`，禁止命名冲突。
- "关注品牌" 语义与 `is_target` / `is_followed_competitor` 标签同源：`brand_type ∈ (target, competitor)` 且 `status="active"`、未软删。
- 不动 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（总文档）；契约增量写 `docs/change-notes/global-rank-scope-filter.md`。
- 所有 git commit 由用户本人执行（项目约定），本计划不包含自动提交步骤，任务末尾设"提交点"。
- 所有 pytest 命令使用 `backend/.venv/Scripts/python.exe`；工作目录为仓库根。
- 行为变更采用 Red-Green TDD：Task 1 先写失败测试，Task 2 最小实现。

---

### Task 1: 编写失败测试（Red）

**Files:**
- Modify: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py` — 在 `test_provider_rankings_cohort_size_and_ranking_scope`（当前约 2142 行）之后插入 gap seed 与 6 个新测试
- Modify: `backend/tests/geo_monitoring/test_analytics_cache.py:706-722` — 在 `test_global_rank_prompt_filter_is_not_canonical_cache_params` 内追加 `scope=followed` 非 canonical 断言

**Interfaces:**
- Consumes: 既有 `_seed_observation_provider_rankings`（1910 行，target@1/competitor@2/未知品牌@3 各 1 次观测）；模块级已导入 `next_segment_id`、`CURRENT_*`、`Observation`、`ObservationBrand`、`ObservationAnalysisState`、`brand_facts_repo`、`ensure_fact_tables`、`init_segment_ids`（1897-1907 行）。
- Produces: 新测试调用尚未实现的 `scope` 参数与 `followed_only` 行为 —— 实现前全部按预期失败。

- [ ] **Step 1: 追加 gap seed 函数**（插入位置：`test_provider_rankings_cohort_size_and_ranking_scope` 之后）

```python
def _seed_observation_provider_rankings_with_gap(session_factory) -> dict[str, Any]:
    """Molizhishu facts 使未知品牌夹在关注品牌之间：目标@4 次、未知@3 次、竞品@1 次。

    全池 mention 名次：目标=1、未知=2、竞品=3；followed 视图应保留 1 与 3（跳号）。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-gap",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品A",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t14gap",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="推荐景区",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        platform = AIPlatform(
            platform_code="molizhishu_doubao_web",
            platform_name="豆包",
            adapter_type="molizhishu",
            enabled=True,
        )
        db.add(platform)
        db.flush()
        completed = datetime(2026, 7, 10, 12, 0, 0)
        run = MonitorRun(
            run_no="T14-GAP-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="molizhishu",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=completed,
            finished_at=completed,
            total_tasks=1,
            expected_query_count=4,
            succeeded_tasks=1,
            valid_answer_count=4,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        competitor_scope = next(
            s for s in scopes if s.configured_brand_id_snapshot == competitor.id
        )
        provider_scope = brand_facts_repo.ensure_provider_only_run_brand_scope(
            db, run, display_name="未知品牌"
        )

        def _add_observation(*, brands: list[tuple[Any, int]]) -> None:
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="molizhishu_doubao_web",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="目标品牌 竞品A 未知品牌",
                normalized_text="目标品牌 竞品A 未知品牌",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=completed,
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    observation_brand_id=None,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            for scope, rank in brands:
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=scope.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                        rank_no=rank,
                        rank_source="provider",
                        rank_source_detail="all_rankings",
                        in_provider_global_ranking=True,
                        source_rank_json={"all_rank": rank},
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )

        _add_observation(
            brands=[(target_scope, 1), (provider_scope, 2), (competitor_scope, 3)]
        )
        _add_observation(brands=[(target_scope, 1), (provider_scope, 2)])
        _add_observation(brands=[(target_scope, 1), (provider_scope, 2)])
        _add_observation(brands=[(target_scope, 1)])
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_id": prompt.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
            "provider_brand_identity_id": provider_scope.brand_identity_id,
        }
```

- [ ] **Step 2: 追加 6 个新测试**（同一插入位置，紧随 gap seed）

```python
def test_global_rank_scope_followed_returns_only_followed_brands(session_factory, client):
    """scope=followed 仅返回目标品牌与竞品：未知品牌行被过滤，total 为关注品牌数，
    名次与 all 视图同品牌行一致（保留全池名次）。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    base_params = {"run_id": seeded["run_id"], "prompt_ids": [seeded["prompt_id"]]}
    all_data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params=base_params,
    ).json()["data"]
    followed = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "scope": "followed"},
    ).json()["data"]
    assert all_data["total"] == 3
    assert any(item.get("brand_id") is None for item in all_data["items"])
    assert followed["total"] == 2
    assert followed["cohort_size"] == 2
    by_id = {item["brand_id"]: item for item in followed["items"]}
    assert set(by_id) == {seeded["target_brand_id"], seeded["competitor_brand_id"]}
    assert by_id[seeded["target_brand_id"]]["is_target"] is True
    assert by_id[seeded["competitor_brand_id"]]["is_followed_competitor"] is True
    all_by_id = {
        item["brand_id"]: item
        for item in all_data["items"]
        if item.get("brand_id") is not None
    }
    for brand_id in (seeded["target_brand_id"], seeded["competitor_brand_id"]):
        assert by_id[brand_id]["mention_rank"] == all_by_id[brand_id]["mention_rank"]
        assert (
            by_id[brand_id]["comprehensive_rank"]
            == all_by_id[brand_id]["comprehensive_rank"]
        )


def test_global_rank_scope_followed_keeps_global_ranks_with_gaps(session_factory, client):
    """followed 视图保留全池 mention_rank：未知品牌占中间名次，关注品牌名次跳号。"""
    seeded = _seed_observation_provider_rankings_with_gap(session_factory)
    base_params = {"run_id": seeded["run_id"], "prompt_ids": [seeded["prompt_id"]]}
    followed = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "scope": "followed"},
    ).json()["data"]
    by_id = {item["brand_id"]: item for item in followed["items"]}
    assert set(by_id) == {seeded["target_brand_id"], seeded["competitor_brand_id"]}
    # 全池名次：目标=1、未知=2、竞品=3；过滤未知后目标=1、竞品=3（跳号保留）
    assert by_id[seeded["target_brand_id"]]["mention_rank"] == 1
    assert by_id[seeded["competitor_brand_id"]]["mention_rank"] == 3
    assert by_id[seeded["target_brand_id"]]["comprehensive_rank"] == 1


def test_global_rank_scope_all_equals_default(session_factory, client):
    """scope=all 显式传入与不传 scope 响应完全一致（默认值回归）。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    base_params = {"run_id": seeded["run_id"], "prompt_ids": [seeded["prompt_id"]]}
    default_data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params=base_params,
    ).json()["data"]
    all_data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "scope": "all"},
    ).json()["data"]
    assert default_data == all_data


def test_global_rank_scope_followed_pagination(session_factory, client):
    """followed 视图在过滤后再分页：total 为关注品牌数，两页各 1 行。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    base_params = {
        "run_id": seeded["run_id"],
        "prompt_ids": [seeded["prompt_id"]],
        "scope": "followed",
    }
    page1 = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "page": 1, "page_size": 1},
    ).json()["data"]
    page2 = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "page": 2, "page_size": 1},
    ).json()["data"]
    assert page1["total"] == 2
    assert len(page1["items"]) == 1
    assert len(page2["items"]) == 1
    page_ids = [page1["items"][0]["brand_id"], page2["items"][0]["brand_id"]]
    assert set(page_ids) == {seeded["target_brand_id"], seeded["competitor_brand_id"]}


def test_global_rank_scope_invalid_value_rejected(session_factory, client):
    """scope 枚举外值（如 abc）由 FastAPI 校验，统一响应体 code=422。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_id"]],
            "scope": "abc",
        },
    )
    # 项目约定：参数校验错误以 HTTP 200 + 响应体 code=422 表达
    assert response.status_code == 200
    assert response.json()["code"] == 422


def test_global_rank_scope_followed_excludes_deleted_followed_brand(
    session_factory, client
):
    """关注品牌被软删后不进入 followed 视图（与 is_target/is_followed_competitor 标签同源）。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    with session_factory() as db:
        competitor = db.get(Brand, seeded["competitor_brand_id"])
        competitor.is_deleted = True
        db.commit()
    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_id"]],
            "scope": "followed",
        },
    ).json()["data"]
    assert data["total"] == 1
    assert [item["brand_id"] for item in data["items"]] == [
        seeded["target_brand_id"]
    ]
```

- [ ] **Step 3: 追加缓存 canonical 守卫断言**（`test_analytics_cache.py:714-722`，在既有 `assert not is_canonical_endpoint_params(...)` 之后追加）

```python
    assert not is_canonical_endpoint_params(
        "competitor_global_rank",
        {"page": 1, "page_size": 20, "scope": "followed"},
    )
```

- [ ] **Step 4: 运行新测试，确认按预期失败**

Run:
```bash
backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring/test_provider_brand_rankings_api.py -k "global_rank_scope"
```
Expected: 6 个测试 FAIL —— 实现前 `scope` 未被声明为查询参数，FastAPI 将其忽略：`followed` 用例因 total 仍为 3 失败、`abc` 用例因返回 200 而非 422 失败；`test_global_rank_scope_all_equals_default` 应 PASS（回归守卫，预期即通过）。

- [ ] **Step 5: 运行缓存守卫测试，确认通过（守卫为现有行为固化）**

Run:
```bash
backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring/test_analytics_cache.py::test_global_rank_prompt_filter_is_not_canonical_cache_params
```
Expected: PASS（该断言描述的是实现必须保持的缓存语义，现有代码即满足）。

- [ ] **Step 6: 提交点（由用户执行）**

```bash
git add backend/tests/geo_monitoring/test_provider_brand_rankings_api.py backend/tests/geo_monitoring/test_analytics_cache.py
git commit -m "test: global-rank-competitiveness scope=followed 筛选失败测试"
```

---

### Task 2: 最小实现（Green）

**Files:**
- Modify: `backend/app/geo_monitoring/api/competitor_analysis.py:79-146`
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py:596-649`（`_build_global_rank_from_scope`）与 `:1231-1336`（`get_global_rank_competitiveness`）

**Interfaces:**
- Consumes: Task 1 的 6 个失败测试。
- Produces:
  - API `get_global_rank_competitiveness` 新增 `scope: Literal["all", "followed"] = Query("all")`；`scope == "followed"` 时 `params["scope"] = "followed"`；builder 调用追加 `followed_only=scope == "followed"`。
  - `_build_global_rank_from_scope(..., followed_only: bool = False)` 两条分支透传。
  - `get_global_rank_competitiveness(..., followed_only: bool = False)`：items 构建后、分页前过滤。

- [ ] **Step 1: API 层新增 `scope` 参数并接入缓存参数与 builder**

`backend/app/geo_monitoring/api/competitor_analysis.py`：

1. 导入 `Literal`：`from typing import Annotated, Any, Literal`（第 6 行）。
2. 函数签名（第 83-98 行）在 `end_at` 参数之后新增：

```python
    scope: Literal["all", "followed"] = Query(
        "all",
        description="品牌筛选范围：all 返回全部提及品牌（默认）；followed 仅返回目标品牌与竞品",
    ),
```

3. `params` 构建块（第 118-127 行）末尾追加（保持 `scope=all` 不进入参数集，canonical 键不变）：

```python
    if scope == "followed":
        params["scope"] = "followed"
```

4. builder 调用（第 134-144 行）追加关键字参数：

```python
            followed_only=scope == "followed",
```

- [ ] **Step 2: 服务层 `_build_global_rank_from_scope` 透传 `followed_only`**

`backend/app/geo_monitoring/services/competitor_analysis.py:596-649`：

1. 签名（第 596-607 行）在 `request_end_at` 之后新增：

```python
    followed_only: bool = False,
```

2. ObservationScope 分支（第 615-626 行）的 `get_global_rank_competitiveness(...)` 调用追加 `followed_only=followed_only,`。
3. AnalysisScope 分支（第 636-647 行）的 `get_global_rank_competitiveness(...)` 调用追加 `followed_only=followed_only,`。

- [ ] **Step 3: 服务层 `get_global_rank_competitiveness` 增加过滤**

`backend/app/geo_monitoring/services/competitor_analysis.py:1231-1336`：

1. 签名（第 1231-1243 行）在 `page_size` 之后新增：

```python
    followed_only: bool = False,
```

2. docstring（第 1244 行）追加说明：

```python
    """All-mentioned brand ranking page from ObservationBrand + ranking engine.

    followed_only=True 时仅保留目标品牌与当前 active 竞品行；名次保持全池名次，
    过滤后可能出现跳号（如 1、3、5），不重排。
    """
```

3. items 构建完成（第 1316 行 `items.append(item)` 之后）到分页（第 1318 行 `start_index = (page - 1) * page_size`）之间插入：

```python
    if followed_only:
        items = [
            item
            for item in items
            if item["is_target"] or item["is_followed_competitor"]
        ]
```

- [ ] **Step 4: 运行新测试，确认全部转绿**

Run:
```bash
backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring/test_provider_brand_rankings_api.py -k "global_rank_scope"
```
Expected: 6 个测试全部 PASS。

- [ ] **Step 5: 回归相关测试文件**

Run:
```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_provider_brand_rankings_api.py backend/tests/geo_monitoring/test_analytics_cache.py backend/tests/geo_monitoring/test_competitor_analysis_api.py
```
Expected: 全部 PASS（`scope` 默认值与新增筛选不影响既有行为）。

- [ ] **Step 6: 提交点（由用户执行）**

```bash
git add backend/app/geo_monitoring/api/competitor_analysis.py backend/app/geo_monitoring/services/competitor_analysis.py
git commit -m "feat: global-rank-competitiveness 支持 scope=followed 关注品牌筛选"
```

---

### Task 3: change-note 与最终验证

**Files:**
- Create: `docs/change-notes/global-rank-scope-filter.md`

**Interfaces:**
- Consumes: Task 2 已实现的契约。
- Produces: 监测侧契约增量文档（总文档 `docs/API接口文档.md` 由集成分支统一同步，本分支不修改）。

- [ ] **Step 1: 写 change-note**

```markdown
# global-rank-competitiveness 新增 scope 筛选参数

- 分支：`dev-restructure/zzy-restructure_all_schema_and_service_logic`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

全部提及品牌排名分页榜需支持按"关注品牌"（目标品牌 + 竞品）筛选，便于页面切换查看。

## 契约变化

### `GET /projects/{project_id}/competitor-analysis/global-rank-competitiveness`

新增可选 Query 参数：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `scope` | string | 否 | 枚举 `all` / `followed`，默认 `all`。`all` 返回全部提及品牌（与原行为一致）；`followed` 仅返回目标品牌与当前 active 竞品，名次保持全池名次（过滤后可能跳号）。枚举外值返回 422 |

- 默认 `all` 完全向后兼容，既有调用无需改动。
- 缓存：`scope=followed` 使参数集偏离 canonical，绕过标准 7/30 天缓存；`scope=all` 不进入缓存参数，canonical 键与命中行为不变。
- 过滤与 `is_target` / `is_followed_competitor` 标签同源：仅当前 active 且未软删的 target / competitor 品牌进入 followed 视图；未知品牌（无 `brand_id`）不进入。

## 原型影响

- 全品牌榜页面可增加"全部 / 关注品牌"切换；前端改动不在本任务范围，接口默认行为不变。

## 测试

- `test_global_rank_scope_followed_returns_only_followed_brands`
- `test_global_rank_scope_followed_keeps_global_ranks_with_gaps`
- `test_global_rank_scope_all_equals_default`
- `test_global_rank_scope_followed_pagination`
- `test_global_rank_scope_invalid_value_rejected`
- `test_global_rank_scope_followed_excludes_deleted_followed_brand`
- `test_analytics_cache.py` 补充 `scope=followed` 非 canonical 守卫断言

## 生命周期 / 配置

- 无 migration；无 `.env` 变更；未改总 API 文档。
```

- [ ] **Step 2: 完整验证**

Run:
```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_provider_brand_rankings_api.py backend/tests/geo_monitoring/test_analytics_cache.py backend/tests/geo_monitoring/test_competitor_analysis_api.py
```
Expected: 全部 PASS。

- [ ] **Step 3: diff 检查**

```bash
git diff --check
git status --short
git diff --stat
```
Expected: 无空白错误；改动仅限：2 个测试文件、2 个源码文件、1 个 change-note、1 个 spec、1 个 plan（spec/plan 由用户另行提交）。

- [ ] **Step 4: 提交点（由用户执行）**

```bash
git add docs/change-notes/global-rank-scope-filter.md
git commit -m "docs: global-rank-competitiveness scope 筛选 change-note"
```

---

## 自审记录

- **Spec 覆盖**：scope 入参（Task 2 Step 1）✓；followed 过滤保留全局名次（Task 2 Step 3 + 测试 Task 1 Step 2 跳号用例）✓；缓存 canonical 不变（Task 2 Step 1 + Task 1 Step 3 守卫）✓；分页在过滤后（测试）✓；非法值 422（测试）✓；未知品牌/软删品牌排除（测试）✓；空榜容错不感知 scope（实现未改动 `_empty_mentioned_brand_ranking_envelope`，既有空榜测试回归）✓；change-note（Task 3）✓。
- **占位符扫描**：无 TBD/TODO，所有步骤含完整代码。
- **类型一致性**：API 层 `scope`（Literal）→ 布尔 `followed_only` 唯一转换点在 API builder 调用处；服务两层均为 `followed_only: bool = False`，命名统一，避开 `_build_global_rank_from_scope` 既有 `scope` 定位参数冲突。

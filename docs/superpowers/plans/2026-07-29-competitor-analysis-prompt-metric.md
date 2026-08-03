# 竞品分析按问题与指标查询 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将公开 `/competitor-analysis` 接口改为按必传 `projectId + prompt_ids + metric` 查询目标品牌和配置竞品的单项指标；单 Prompt 返回问题行，多 Prompt 在合并回答池上重新计算并返回所属核心词行。

**Architecture:** 保留当前 `services.competitor_analysis.get_competitor_analysis` 和 `_build_competitor_analysis_from_scope` 作为 Dashboard、报告和缓存预热的内部聚合能力，不改变其字典契约。公开 API 改用新的精简 builder；比率类指标直接复用现有 Answer DTO 与确定性纯函数，综合排名在相同 Prompt/平台/Run 范围内复用现有全品牌或配置品牌排名算法。任意 Prompt 组合不进入 canonical analytics cache。

**Tech Stack:** Python 3.14、FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest、SQLite 测试数据库、PostgreSQL 生产数据库

## Global Constraints

- 开始实施前执行 `git branch --show-current`、`git status --short`，保护当前工作树中的用户和其它 Agent 未提交文件。
- 当前工作树已有未跟踪脚本、spec 和 plan；只修改本计划列出的文件，不覆盖或清理无关文件。
- 所有 Python 和 pytest 命令显式使用 `backend/.venv/bin/python`。
- 单次 pytest 工具超时最大 60 秒；超时按失败报告，不增加重试或静默降级。
- 采用 Red-Green TDD：先证明目标行为缺失，再写最小实现。
- `projectId`、`prompt_ids`、`metric` 必传；`prompt_ids` 至少一个。
- 多 Prompt 必须合并原始回答后重新计算，不平均比率，不合并或平均既有综合排名。
- Prompt 存在锚点 Run 时必须属于该 Run 的 PromptSet；无命中 Run 时必须属于项目当前 active PromptSet。
- 比率使用 decimal 字符串；无分母返回 `null`，有分母但分子为零返回 `"0.0000"`。
- 模力指数综合排名沿用全部 Provider 品牌池；官方采集沿用目标品牌和配置竞品池。
- 公开响应返回行归属 `scope`、`valid_answer_count` 和 `brands[]`；`scope.type` 判别核心词父行或问题子行，品牌行只含 `brand_id`、`brand_name`、`brand_type`、`value`。
- 不新增数据库表、字段、索引或 Alembic migration。
- 不调用真实 Provider、LLM 或任何可能付费的服务。
- 不给新接口增加 legacy URL、旧响应回退或模拟成功路径。
- 不删除或改写 Dashboard、报告和缓存预热依赖的内部 `get_competitor_analysis` 旧字典契约。
- 当前分支是 `test`，实施完成后同步 API 总文档、原型映射和 `_integration-log.md`。
- 仓库规则未授权提交 Git；本计划省略 commit 步骤，每个 Task 以 diff 审核结束。

---

## File Structure

### 修改文件

- `backend/app/geo_monitoring/services/provider_brand_analysis.py`
  - 给现有全品牌 `effective_rank` 聚合增加可选 `prompt_ids`，保证模力指数综合排名按问题范围重算。
- `backend/app/geo_monitoring/analysis/provider_rankings.py`
  - 同一 Answer 的多个 Provider 别名映射到同一配置品牌时，确定性选择最小有效 `effective_rank`。
- `backend/app/geo_monitoring/services/competitor_analysis.py`
  - Answer 查询增加 Prompt 条件。
  - 新增精简指标聚合函数和 scope builder。
  - 保留现有内部竞品聚合函数供 Dashboard、报告和预热使用。
- `backend/app/geo_monitoring/api/competitor_analysis.py`
  - 将公开竞品分析路由改为 `/competitor-analysis`。
  - 接收必传 `projectId`、`prompt_ids`、`metric`。
  - 直接调用精简 builder，不接入 canonical analytics cache。
- `backend/app/geo_monitoring/schemas.py`
  - 新增指标枚举和精简响应模型。
  - 保留当前旧内部响应模型，避免无关模块改造。
- `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`
  - 覆盖 `aggregate_all_observed_brand_rankings` 的 Prompt 过滤和重新排名。
- `backend/tests/geo_monitoring/test_competitor_analysis_api.py`
  - 保留全品牌独立接口测试。
  - 将依赖旧公开 `/projects/{project_id}/competitor-analysis` 的算法回归改为直接调用内部 service。
  - 删除仅验证旧 HTTP envelope 的过期测试。
- `backend/tests/geo_monitoring/test_analytics_cache.py`
  - 断言新公开路由不调用 `cache_aside_get_or_build`。
  - 断言旧内部 scope builder 仍存在，缓存预热逻辑不受影响。
- `backend/tests/geo_monitoring/test_collection_contract.py`
  - 覆盖同 Answer、同品牌多别名排名取最小值。
- `docs/API接口文档.md`
  - 用新 Query 和精简响应替换竞品分析公开接口契约。
- `docs/原型功能_API映射整合精简版.md`
  - 更新横向表现表格的参数与字段映射。
- `docs/change-notes/_integration-log.md`
  - 记录 `test` 分支总文档同步。

### 新增文件

- `backend/tests/geo_monitoring/test_competitor_metric_api.py`
  - 新接口的集中契约、单/多 Prompt、五指标和空数据测试。
- `docs/change-notes/competitor-analysis-prompt-metric.md`
  - 记录接口破坏性变更、计算口径和验证结果。

### 明确不修改

- `backend/app/geo_monitoring/models.py`
- `backend/alembic/versions/*`
- `backend/app/worker/actors/analytics_cache.py`
- `backend/app/geo_monitoring/services/dashboard.py`
- `backend/app/geo_monitoring/reports/renderer.py`
- `backend/app/geo_monitoring/analysis/metrics.py`
- `backend/app/geo_monitoring/analysis/brands.py`
- `backend/app/geo_monitoring/analysis/comprehensive_rankings.py`

---

### Task 1: 给全品牌综合排名增加 Prompt 作用域

**Files:**
- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py:552-640`
- Test: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`

**Interfaces:**
- Consumes:
  - `_count_query_tasks_missing_brand_snapshot` 的现有 Run/平台/时间参数，并新增 `prompt_ids: Collection[int] | None`
  - `_count_valid_answers` 的现有 Run/平台/时间/answer_scope 参数，并新增 `prompt_ids: Collection[int] | None`
  - `_base_conditions` 的现有 Run/平台/时间/answer_scope 参数，并新增 `prompt_ids: Collection[int] | None`
- Produces:
  - Task 1 Step 3 所列完整签名的 `aggregate_all_observed_brand_rankings`

- [ ] **Step 1: 写 Prompt 过滤失败测试**

在 `test_provider_brand_rankings_api.py` 使用现有
`_seed_molizhishu_rankings_run` 和 `_add_second_prompt_answer`，新增：

```python
def test_all_observed_rankings_filter_prompt_ids_and_rerank(
    session_factory,
):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    prompt2_id = _add_second_prompt_answer(session_factory, seeded)

    with session_factory() as db:
        rows = provider_brand_service.aggregate_all_observed_brand_rankings(
            db,
            project_id=seeded["project_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(prompt2_id,),
            platform_codes=None,
            start_at=None,
            end_at=None,
            answer_scope=provider_brand_service.ProviderAnswerScope.ORGANIC_BRAND,
        )

    by_name = {row.brand_name: row for row in rows}
    assert by_name["仅第二题品牌"].rank_observation_count == 1
    assert by_name["目标品牌"].rank_observation_count == 0
    assert by_name["仅第二题品牌"].comprehensive_rank == 1
```

若 `ProviderAnswerScope` 未从 service 模块导出，测试从
`app.geo_monitoring.analysis.scopes` 导入，禁止为了测试修改生产导出。

- [ ] **Step 2: 运行测试证明 Prompt 条件尚未接入**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py::test_all_observed_rankings_filter_prompt_ids_and_rerank
```

Expected: FAIL，原因是 `aggregate_all_observed_brand_rankings` 不接受 `prompt_ids`。

- [ ] **Step 3: 给聚合函数增加可选参数并贯穿同一作用域**

将函数签名改为：

```python
def aggregate_all_observed_brand_rankings(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    answer_scope: ProviderAnswerScope,
    decay_factor: Decimal | None = None,
    prompt_ids: Collection[int] | None = None,
) -> list[ComprehensiveBrandRank]:
```

在缺失快照预检、有效回答分母和直方图条件三处传入同一个参数：

```python
missing_count = _count_query_tasks_missing_brand_snapshot(
    db,
    run_ids=resolved_run_ids,
    prompt_ids=prompt_ids,
    platform_codes=platform_codes,
    start_at=start_at,
    end_at=end_at,
)

valid_answer_count = _count_valid_answers(
    db,
    run_ids=resolved_run_ids,
    prompt_ids=prompt_ids,
    platform_codes=platform_codes,
    start_at=start_at,
    end_at=end_at,
    answer_scope=answer_scope,
)

base = _base_conditions(
    run_ids=resolved_run_ids,
    prompt_ids=prompt_ids,
    platform_codes=platform_codes,
    start_at=start_at,
    end_at=end_at,
    answer_scope=answer_scope,
)
```

`prompt_ids=None` 必须保持所有既有调用方行为不变。

- [ ] **Step 4: 运行专项测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py::test_all_observed_rankings_filter_prompt_ids_and_rerank \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py::test_provider_brand_rankings_include_unknown_and_configured \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py::test_provider_brand_rankings_denominator_uses_is_valid_answer_scope
```

Expected: PASS。

- [ ] **Step 5: 审核 Task 1 diff**

Run:

```bash
git diff --check -- \
  backend/app/geo_monitoring/services/provider_brand_analysis.py \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py
git diff -- \
  backend/app/geo_monitoring/services/provider_brand_analysis.py \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py
```

Expected: 只增加 Prompt 作用域透传及对应测试；Provider 原始榜默认语义不变。

---

### Task 2: 实现精简竞品指标聚合服务

**Files:**
- Modify: `backend/app/geo_monitoring/analysis/provider_rankings.py:308-343`
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`
- Create: `backend/tests/geo_monitoring/test_competitor_metric_api.py`
- Test: `backend/tests/geo_monitoring/test_collection_contract.py`

**Interfaces:**
- Consumes:
  - Task 1 完整签名的 `aggregate_all_observed_brand_rankings`，调用时传入非空 `prompt_ids`
  - `compute_brand_mention_rate(answers, brand_id) -> RateMetric`
  - `compute_brand_rank_rate(answers: list[AnswerInput], *, target_brand_id: int, max_rank: int) -> RateMetric`
  - `_compute_configured_comprehensive_ranks(buckets) -> dict[int, int]`
- Produces:
  - Task 2 Step 5 所列完整签名的 `_load_answers`
  - Task 2 Step 7 所列完整签名的 `get_competitor_metric_comparison`
  - Task 2 Step 8 所列完整签名的 `_build_competitor_metric_from_scope`

- [ ] **Step 1: 建立确定性测试数据 helper**

在新测试文件中创建 `_seed_competitor_metric_case`。数据必须包含：

```python
{
    "project": "指标测试项目",
    "brands": [
        ("目标品牌", "target"),
        ("竞品A", "competitor"),
    ],
    "prompts": ["问题一", "问题二"],
    "platforms": ["qwen", "deepseek"],
}
```

写入三个自然有效 Answer：

| Answer | Prompt | Platform | 目标品牌 | 竞品A |
| --- | --- | --- | --- | --- |
| A1 | Q1 | qwen | 提及，rank=1 | 提及，rank=2 |
| A2 | Q2 | qwen | 未提及 | 提及，rank=1 |
| A3 | Q2 | deepseek | 提及，rank=4 | 未提及 |

另外写入 A4：归属 Q2、平台 qwen、同时提及两个品牌，但对应
`QueryTask.request_json={"contains_brand": True}`。A4 用于证明品牌导向回答不会进入
`valid_answer_count`、提及率或 TopN 分子。

官方采集用 `AnswerBrandResult` 写 `is_mentioned`、`mention_count` 和可形成上述相对排名的
`first_position`；每个 `QueryTask.request_json` 显式写
`{"contains_brand": False}`。

为使 A3 的目标品牌本地相对排名确定为 4，额外创建三个 `brand_type="candidate"` 的
辅助品牌，并在 A3 中将其 `first_position` 放在目标品牌之前。candidate 只参与该回答的
相对名次解析，不进入接口返回的目标品牌/竞品列表。

helper 返回：

```python
{
    "project_id": project.id,
    "run_id": run.id,
    "prompt1_id": prompt1.id,
    "prompt2_id": prompt2.id,
    "target_brand_id": target.id,
    "competitor_brand_id": competitor.id,
}
```

同一测试文件增加跨项目 Prompt helper，供 API 归属测试使用：

```python
from app.core.exceptions import BusinessException
from app.geo_monitoring.models import (
    MonitorProject,
    Prompt,
    PromptSet,
    QueryTask,
)
from sqlalchemy import select


def _seed_foreign_prompt(session_factory) -> int:
    with session_factory() as db:
        project = MonitorProject(project_name="其他项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="其他问题集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="foreign-q1",
            prompt_text="跨项目问题",
        )
        db.add(prompt)
        db.commit()
        return prompt.id
```

- [ ] **Step 2: 写单 Prompt 和多 Prompt 失败测试**

```python
def test_metric_service_single_and_multiple_prompts(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)

    with session_factory() as db:
        single = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
        )
        merged = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric="mention_rate",
        )

    single_by_id = {row["brand_id"]: row for row in single["brands"]}
    merged_by_id = {row["brand_id"]: row for row in merged["brands"]}
    assert single["valid_answer_count"] == 1
    assert single_by_id[seeded["target_brand_id"]]["value"] == "1.0000"
    assert merged["valid_answer_count"] == 3
    assert merged_by_id[seeded["target_brand_id"]]["value"] == "0.6667"
    assert merged_by_id[seeded["competitor_brand_id"]]["value"] == "0.6667"
```

- [ ] **Step 3: 写 TopN、平台过滤和空数据失败测试**

```python
@pytest.mark.parametrize(
    ("metric", "target_value", "competitor_value"),
    [
        ("top1_rate", "0.3333", "0.3333"),
        ("top3_rate", "0.3333", "0.6667"),
        ("top10_rate", "0.6667", "0.6667"),
    ],
)
def test_metric_service_top_rates_share_same_denominator(
    session_factory,
    metric,
    target_value,
    competitor_value,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric=metric,
        )
    by_id = {row["brand_id"]: row for row in data["brands"]}
    assert data["valid_answer_count"] == 3
    assert by_id[seeded["target_brand_id"]]["value"] == target_value
    assert by_id[seeded["competitor_brand_id"]]["value"] == competitor_value
```

另加：

```python
def test_metric_service_platform_filter_changes_denominator(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=["qwen"],
            metric="mention_rate",
        )
    assert data["valid_answer_count"] == 2


def test_metric_service_zero_answers_returns_all_brands_with_null(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=["not-configured-platform"],
            metric="mention_rate",
        )
    assert data["valid_answer_count"] == 0
    assert [row["brand_type"] for row in data["brands"]] == [
        "target",
        "competitor",
    ]
    assert all(row["value"] is None for row in data["brands"])


def test_metric_service_excludes_brand_directed_answers(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric="mention_rate",
        )
    assert data["valid_answer_count"] == 3


def test_metric_service_rejects_missing_contains_brand_snapshot(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        task = db.scalar(
            select(QueryTask).where(
                QueryTask.run_id == seeded["run_id"],
                QueryTask.prompt_id == seeded["prompt1_id"],
            )
        )
        task.request_json = {}
        db.commit()

    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
        )
    assert exc_info.value.code == 422
    assert "contains_brand" in exc_info.value.message
```

- [ ] **Step 4: 运行测试证明服务尚不存在**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "metric_service"
```

Expected: FAIL，原因是 `get_competitor_metric_comparison` 尚未定义。

- [ ] **Step 5: 写并修复 Provider 别名最优名次测试**

在 `test_collection_contract.py` 使用 `types.SimpleNamespace` 增加最小 DTO
适配测试：同一 Answer 下两条 `brand_id` 相同的 Provider 排名，先放
`effective_rank=4`，后放 `effective_rank=1`。

```python
def test_build_brand_mentions_uses_best_rank_for_same_brand_aliases():
    from types import SimpleNamespace

    from app.geo_monitoring.analysis.provider_rankings import (
        build_brand_mentions,
    )

    answer = SimpleNamespace(
        provider_brand_rankings=[
            SimpleNamespace(brand_id=11, effective_rank=4),
            SimpleNamespace(brand_id=11, effective_rank=1),
        ],
        brand_results=[
            SimpleNamespace(
                brand_id=11,
                is_mentioned=True,
                mention_count=1,
                first_position=8,
                sentiment="neutral",
            )
        ],
    )
    mentions = build_brand_mentions(
        answer,
        collection_source="molizhishu",
    )
    target = next(
        item
        for item in mentions
        if item.brand_id == 11
    )
    assert target.effective_rank == 1
```

先运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_collection_contract.py::test_build_brand_mentions_uses_best_rank_for_same_brand_aliases
```

Expected: FAIL，现实现使用首条排名而不是最小有效排名。

最小实现：

```python
rank_by_brand: dict[int, int] = {}
for row in getattr(answer, "provider_brand_rankings", None) or []:
    if row.brand_id is None or row.effective_rank is None:
        continue
    current = rank_by_brand.get(row.brand_id)
    if current is None or row.effective_rank < current:
        rank_by_brand[row.brand_id] = row.effective_rank
```

再次运行同一测试，Expected: PASS。

- [ ] **Step 6: 给 Answer 查询增加 Prompt 条件**

扩展签名：

```python
def _load_answers(
    db: Session,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Answer]:
```

在 `_answer_filter_conditions` 同样增加 `prompt_ids`，并追加：

```python
if prompt_ids is not None:
    conditions.append(QueryTask.prompt_id.in_(tuple(prompt_ids)))
```

调用处必须区分：

- `None`：内部旧聚合不过滤 Prompt。
- 非空元组：新接口按选定 Prompt 过滤。
- 空元组：新接口不得传入；API 层已强制至少一个。

- [ ] **Step 7: 增加指标值计算 helper**

新增 import：

```python
from app.geo_monitoring.analysis.brands import (
    BrandProfile,
    compute_brand_mention_rate,
    compute_brand_metrics_rows,
)
```

新增：

```python
_RATE_METRIC_MAX_RANK = {
    "top1_rate": 1,
    "top3_rate": 3,
    "top10_rate": 10,
}


def _rate_metric_value(
    answers: list[AnswerInput],
    *,
    brand_id: int,
    metric: str,
) -> str | None:
    if metric == "mention_rate":
        result = compute_brand_mention_rate(answers, brand_id)
    else:
        result = compute_brand_rank_rate(
            answers,
            target_brand_id=brand_id,
            max_rank=_RATE_METRIC_MAX_RANK[metric],
        )
    return _rate_str(result.numerator, result.denominator)
```

传给该 helper 的 `answers` 必须已经是 `filter_organic_brand_answers` 的结果。

- [ ] **Step 8: 实现精简聚合函数**

新增函数，保留旧 `get_competitor_analysis` 不变：

```python
def get_competitor_metric_comparison(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int],
    prompt_ids: Collection[int],
    platform_codes: list[str] | None,
    metric: str,
) -> dict[str, Any]:
    require_active_project(db, project_id)
    target = _load_target_brand(db, project_id)
    competitors = _load_competitor_brands(db, project_id)
    brands = [target, *competitors]
    normalized_platform_codes = _normalize_platform_codes(platform_codes)

    selected_run_ids = _normalize_run_ids(run_ids=run_ids)
    run = _resolve_run(db, project_id, run_id=run_id) if run_id is not None else None
    if run is None or not selected_run_ids:
        return {
            "valid_answer_count": 0,
            "brands": [
                {
                    "brand_id": brand.id,
                    "brand_name": brand.brand_name,
                    "brand_type": brand.brand_type,
                    "value": None,
                }
                for brand in brands
            ],
        }

    normalized_prompt_ids = _normalize_prompt_ids(prompt_ids)
    _validate_prompt_ids_for_run(
        db,
        project_id=project_id,
        run=run,
        prompt_ids=normalized_prompt_ids,
    )

    answers = _load_answers(
        db,
        run_ids=selected_run_ids,
        prompt_ids=normalized_prompt_ids,
        platform_codes=normalized_platform_codes,
        start_at=None,
        end_at=None,
    )
    try:
        answer_inputs = [
            _answer_input_from_row(
                answer,
                collection_source=run.collection_source,
            )
            for answer in answers
        ]
    except ValueError as exc:
        raise BusinessException(code=422, message=str(exc)) from exc
    organic_inputs = filter_organic_brand_answers(answer_inputs)
    valid_answer_count = len(organic_inputs)

    if valid_answer_count == 0:
        value_by_brand_id = {brand.id: None for brand in brands}
    elif metric == "comprehensive_rank":
        if run.collection_source == _COLLECTION_SOURCE_MOLIZHISHU:
            ranked = aggregate_all_observed_brand_rankings(
                db,
                project_id=project_id,
                run_ids=selected_run_ids,
                prompt_ids=normalized_prompt_ids,
                platform_codes=normalized_platform_codes,
                start_at=None,
                end_at=None,
                answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
            )
            value_by_brand_id = {
                row.brand_id: row.comprehensive_rank
                for row in ranked
                if row.brand_id is not None
            }
        else:
            buckets = _aggregate_from_answers(
                answers,
                brands=brands,
                collection_source=run.collection_source,
            )
            value_by_brand_id = _compute_configured_comprehensive_ranks(buckets)
    else:
        value_by_brand_id = {
            brand.id: _rate_metric_value(
                organic_inputs,
                brand_id=brand.id,
                metric=metric,
            )
            for brand in brands
        }

    return {
        "valid_answer_count": valid_answer_count,
        "brands": [
            {
                "brand_id": brand.id,
                "brand_name": brand.brand_name,
                "brand_type": brand.brand_type,
                "value": value_by_brand_id.get(brand.id),
            }
            for brand in brands
        ],
    }
```

实现时不要为未知 `metric` 增加 service fallback；公开 API 的枚举负责拒绝非法值，service
单元测试只传合法枚举值。

- [ ] **Step 9: 实现 scope builder**

```python
def _build_competitor_metric_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    prompt_ids: Collection[int],
    platform_codes: list[str] | None,
    metric: str,
) -> dict[str, Any]:
    return get_competitor_metric_comparison(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=tuple(scope.run_ids),
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        metric=metric,
    )
```

该 builder 不返回 `data_scope`、`run_id` 或 `metric`，因为公开响应不需要这些字段。

- [ ] **Step 10: 运行服务专项测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "metric_service"
```

Expected: PASS。

- [ ] **Step 11: 审核 Task 2 diff**

Run:

```bash
git diff --check -- \
  backend/app/geo_monitoring/analysis/provider_rankings.py \
  backend/app/geo_monitoring/services/competitor_analysis.py \
  backend/tests/geo_monitoring/test_collection_contract.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
git diff -- \
  backend/app/geo_monitoring/analysis/provider_rankings.py \
  backend/app/geo_monitoring/services/competitor_analysis.py \
  backend/tests/geo_monitoring/test_collection_contract.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
```

Expected: 新旧 service 职责分开；Dashboard/报告依赖的旧函数未改响应。

---

### Task 3: 替换公开 API 契约与响应 Schema

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py:1599-1671`
- Modify: `backend/app/geo_monitoring/api/competitor_analysis.py:1-72`
- Test: `backend/tests/geo_monitoring/test_competitor_metric_api.py`

**Interfaces:**
- Consumes:
  - Task 2 Step 8 所列完整签名的 `_build_competitor_metric_from_scope`
- Produces:
  - `CompetitorAnalysisMetric`
  - `CompetitorMetricBrandRead`
  - `CompetitorMetricOut`
  - `GET /api/geo-monitoring/competitor-analysis`

- [ ] **Step 1: 写公开 API 契约失败测试**

新增：

```python
def test_competitor_metric_api_requires_project_prompt_and_metric(client):
    missing_all = client.get("/api/geo-monitoring/competitor-analysis").json()
    assert missing_all["code"] == 422

    missing_prompt = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={"projectId": 1, "metric": "mention_rate"},
    ).json()
    assert missing_prompt["code"] == 422

    invalid_metric = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric": "top6_rate",
        },
    ).json()
    assert invalid_metric["code"] == 422
```

新增成功响应断言：

```python
def test_competitor_metric_api_returns_only_requested_metric(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric": "top3_rate",
        },
    ).json()

    assert body["code"] == 0
    assert set(body["data"]) == {"scope", "valid_answer_count", "brands"}
    assert body["data"]["scope"]["type"] == "core_keyword"
    assert set(body["data"]["brands"][0]) == {
        "brand_id",
        "brand_name",
        "brand_type",
        "value",
    }
    assert "metric" not in body["data"]
```

- [ ] **Step 2: 运行契约测试证明旧路由不匹配**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "api_"
```

Expected: FAIL，新 `/competitor-analysis` 路由不存在。

- [ ] **Step 3: 新增精简响应 Schema**

在 `schemas.py` 中新增，保留旧 `CompetitorAnalysisOut` 供内部测试和文档迁移期间引用：

```python
class CompetitorAnalysisMetric(StrEnum):
    MENTION_RATE = "mention_rate"
    TOP1_RATE = "top1_rate"
    TOP3_RATE = "top3_rate"
    TOP10_RATE = "top10_rate"
    COMPREHENSIVE_RANK = "comprehensive_rank"


class CompetitorMetricBrandRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_id: int
    brand_name: str
    brand_type: Literal["target", "competitor"]
    value: str | StrictInt | None = None


class CompetitorMetricCoreKeywordScopeRead(BaseModel):
    type: Literal["core_keyword"]
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str


class CompetitorMetricPromptScopeRead(BaseModel):
    type: Literal["prompt"]
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int | None = None
    core_keyword: str | None = None
    prompt_id: int
    prompt_text: str


class CompetitorMetricOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: CompetitorMetricCoreKeywordScopeRead | CompetitorMetricPromptScopeRead = (
        Field(discriminator="type")
    )
    valid_answer_count: int = 0
    brands: list[CompetitorMetricBrandRead] = Field(default_factory=list)
```

- [ ] **Step 4: 替换公开路由**

删除旧公开装饰器：

```python
@router.get("/projects/{project_id}/competitor-analysis")
```

及其旧 `run_id`、`brand_scope`、cache-aside handler，替换为：

```python
@router.get(
    "/competitor-analysis",
    summary="按问题和指标查询目标品牌与竞品",
)
def get_competitor_analysis(
    project_id: int = Query(..., alias="projectId", ge=1),
    prompt_ids: list[PromptId] = Query(
        ...,
        min_length=1,
        description="问题 ID，可重复 query；多个问题合并回答后重算",
    ),
    metric: CompetitorAnalysisMetric = Query(...),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    project = require_active_project(db, project_id)
    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=None,
        start_at=start_at,
        end_at=end_at,
    )
    data = competitor_analysis_service._build_competitor_metric_from_scope(
        db,
        project_id,
        scope,
        prompt_ids=tuple(sorted(set(prompt_ids))),
        platform_codes=platform_codes,
        metric=metric.value,
    )
    payload = CompetitorMetricOut.model_validate(data).model_dump(mode="json")
    return success(payload)
```

`project` 变量若仅用于校验应直接调用 `require_active_project(db, project_id)`，不要保留未使用变量。
API 文件从 `app.geo_monitoring.schemas` 导入
`CompetitorAnalysisMetric` 和 `CompetitorMetricOut`。

上面 `Query(...)` 中的 Python `...` 是 FastAPI 表示必填参数的 Ellipsis
哨兵，是实际实现语法，不是待补占位符。

禁止：

- 保留旧 HTTP 路由作为 compatibility fallback。
- 把 `projectId` 同时放在 Path 和 Query。
- 返回 `run_id`、`data_scope`、`metric`、旧 `kpis` 或 `boards`。
- 调用 `cache_aside_get_or_build`。

- [ ] **Step 5: 增加 Prompt 归属与顺序测试**

覆盖：

```python
def test_competitor_metric_api_rejects_foreign_prompt(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    foreign_prompt_id = _seed_foreign_prompt(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [foreign_prompt_id],
            "metric": "mention_rate",
        },
    ).json()
    assert body["code"] == 40400


def test_competitor_metric_api_deduplicates_prompt_ids(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    base = {
        "projectId": seeded["project_id"],
        "metric": "mention_rate",
    }
    unique = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={**base, "prompt_ids": [seeded["prompt1_id"]]},
    ).json()["data"]
    duplicated = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            **base,
            "prompt_ids": [
                seeded["prompt1_id"],
                seeded["prompt1_id"],
            ],
        },
    ).json()["data"]
    assert duplicated == unique


def test_competitor_metric_api_orders_target_before_competitors(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric": "mention_rate",
        },
    ).json()["data"]
    assert [row["brand_type"] for row in data["brands"]] == [
        "target",
        "competitor",
    ]
```

- [ ] **Step 6: 运行新接口全部测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
```

Expected: PASS。

- [ ] **Step 7: 审核 Task 3 diff**

Run:

```bash
git diff --check -- \
  backend/app/geo_monitoring/api/competitor_analysis.py \
  backend/app/geo_monitoring/schemas.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
git diff -- \
  backend/app/geo_monitoring/api/competitor_analysis.py \
  backend/app/geo_monitoring/schemas.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
```

Expected: 公开 HTTP 契约已替换；响应无多余字段；没有兼容路由。

---

### Task 4: 覆盖综合排名、时间范围和内部消费者兼容性

**Files:**
- Modify: `backend/tests/geo_monitoring/test_competitor_metric_api.py`
- Modify: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_analytics_cache.py`

**Interfaces:**
- Consumes:
  - Task 1 Prompt-scoped Provider 全品牌聚合。
  - Task 2 精简 service。
  - Task 3 新公开 API。
- Produces:
  - 模力指数和官方采集综合排名验收。
  - Dashboard、报告、预热旧内部 service 兼容证明。

- [ ] **Step 1: 写综合排名 API 测试**

模力指数场景使用现有 Provider 排名种子思路，确保：

```python
def test_competitor_metric_api_molizhishu_comprehensive_rank_uses_all_brand_pool(
    client,
    session_factory,
):
    seeded = _seed_molizhishu_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["selected_prompt_id"]],
            "metric": "comprehensive_rank",
        },
    ).json()
    assert body["code"] == 0
    by_id = {row["brand_id"]: row["value"] for row in body["data"]["brands"]}
    assert by_id[seeded["target_brand_id"]] == 2
    assert by_id[seeded["competitor_brand_id"]] == 3
```

种子中必须安排一个未配置 Provider 品牌排名第一，从而证明返回的目标品牌名次没有被配置品牌过滤压缩。

官方采集场景：

```python
def test_competitor_metric_api_official_rank_uses_configured_pool(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [
                seeded["prompt1_id"],
                seeded["prompt2_id"],
            ],
            "metric": "comprehensive_rank",
        },
    ).json()
    assert body["code"] == 0
    values = {row["value"] for row in body["data"]["brands"]}
    assert values == {1, 2}
```

- [ ] **Step 2: 写时间和平台组合测试**

创建两个自然日的 Run，同一 PromptSet 版本：

- 第一天仅目标品牌 rank 1。
- 第二天仅竞品 rank 1。

分别请求一天和两天范围，并带单平台/多平台，断言：

```python
assert first_day["valid_answer_count"] == 1
assert two_days["valid_answer_count"] == 2
assert first_day_target_value != two_days_target_value
```

该测试必须使用项目时区边界，证明 daily-latest 选择 Run 后没有对 Answer 再次按时间裁剪。

- [ ] **Step 3: 保留旧内部 service 测试，移除旧 HTTP 契约测试**

在 `test_competitor_analysis_api.py` 增加测试 helper：

```python
def _get_internal_competitor_analysis(
    session_factory,
    project_id: int,
    **params,
) -> dict[str, Any]:
    with session_factory() as db:
        return competitor_analysis_service.get_competitor_analysis(
            db,
            project_id,
            **params,
        )
```

处理旧测试：

- 算法、期间池化、综合排名、历史快照回退测试：改为调用上述 helper，继续断言旧内部字典。
- 只验证旧 Path、旧 `brand_scope`、旧 `kpis/boards` HTTP envelope 的测试：删除，因为公开契约已明确替换。
- `global-rank-competitiveness` 独立接口测试保持原 HTTP 调用，不得改动。

完成后检查：

```bash
rg -n 'projects/.+competitor-analysis["]' \
  backend/tests/geo_monitoring/test_competitor_analysis_api.py
```

Expected: 无旧概览路由调用；`global-rank-competitiveness` 调用仍存在。

- [ ] **Step 4: 更新缓存结构测试**

保留：

```python
assert callable(
    competitor_svc._build_competitor_analysis_from_scope
)
```

新增：

```python
assert callable(
    competitor_svc._build_competitor_metric_from_scope
)
```

将公开 API 源码检查改为：

```python
src = inspect.getsource(competitor_api.get_competitor_analysis)
assert "_build_competitor_metric_from_scope" in src
assert "cache_aside_get_or_build" not in src
assert "_build_competitor_analysis_from_scope" not in src
```

缓存预热 actor 仍只调用 `_build_competitor_analysis_from_scope`；不修改 actor。

- [ ] **Step 5: 运行综合排名与兼容性测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  backend/tests/geo_monitoring/test_analytics_cache.py \
  backend/tests/geo_monitoring/reports/test_report_rank_labels.py
```

Expected: PASS。

然后运行原竞品模块：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_analysis_api.py \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py
```

Expected: PASS。

- [ ] **Step 6: 审核 Task 4 diff**

Run:

```bash
git diff --check -- \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  backend/tests/geo_monitoring/test_competitor_analysis_api.py \
  backend/tests/geo_monitoring/test_analytics_cache.py
git diff --stat
```

Expected: 旧内部计算覆盖仍在；只移除已经废弃的旧 HTTP 契约断言。

---

### Task 5: 同步接口文档、原型映射与变更记录

**Files:**
- Create: `docs/change-notes/competitor-analysis-prompt-metric.md`
- Modify: `docs/API接口文档.md`
- Modify: `docs/原型功能_API映射整合精简版.md`
- Modify: `docs/change-notes/_integration-log.md`

**Interfaces:**
- Consumes: Task 3 最终 HTTP 契约、Task 4 最终计算和测试事实。
- Produces: 前端可直接接入的唯一文档事实。

- [ ] **Step 1: 写 change-note**

必须明确记录：

```markdown
# 竞品分析按问题与指标查询

- 旧路径 `/projects/{project_id}/competitor-analysis` 已移除。
- 新路径 `/competitor-analysis` 使用必传 Query `projectId`。
- `prompt_ids` 必传；单个计算单问题，多个合并回答后重算。
- `metric` 枚举为 mention_rate/top1_rate/top3_rate/top10_rate/comprehensive_rank。
- 响应含 scope、valid_answer_count 与 brands[]；scope 区分核心词父行和问题子行。
- Dashboard、报告和缓存预热继续使用内部旧 service，不受公开契约替换影响。
- 无 migration、配置、部署和采集协议变化。
```

附上实际执行的测试命令和结果，不得提前写“已通过”。

- [ ] **Step 2: 更新 API 总文档**

替换竞品分析公开接口章节：

- 路径改为 `/api/geo-monitoring/competitor-analysis`。
- 写明 `projectId`、`prompt_ids`、`metric` 必传。
- 删除旧 `run_id`、`brand_scope`、`kpis`、`boards` 的公开说明。
- 写明 `value` 类型由 `metric` 决定。
- 写明多 Prompt 重新计算而非平均。
- 写明比率分母和综合排名品牌池。

保留独立 `global-rank-competitiveness` 章节，不得误删。

- [ ] **Step 3: 更新原型映射**

横向表现与趋势区域映射为：

```text
核心词行：
  prompt_ids = 当前核心词下全部问题 ID

展开问题行：
  prompt_ids = 当前单个问题 ID

指标 Tab：
  metric = mention_rate | top1_rate | top3_rate | top10_rate | comprehensive_rank
```

平台和时间筛选直接透传 `platform_codes`、`start_at`、`end_at`。

- [ ] **Step 4: 更新 integration log**

记录代码事实、API 总文档和原型映射已在 `test` 分支同步；不得记录未执行的发布或生产验证。

- [ ] **Step 5: 文档验证**

Run:

```bash
rg -n "projectId|prompt_ids|top10_rate|comprehensive_rank" \
  docs/API接口文档.md \
  docs/原型功能_API映射整合精简版.md \
  docs/change-notes/competitor-analysis-prompt-metric.md
rg -n "top6_rate" \
  docs/API接口文档.md \
  docs/原型功能_API映射整合精简版.md \
  docs/change-notes/competitor-analysis-prompt-metric.md
git diff --check -- docs
```

Expected:

- 第一条命中新契约。
- 第二条无命中。
- `git diff --check` 通过。

---

### Task 6: 最终回归与 CodeGraph/工作树验收

**Files:**
- Verify only; no planned source changes.

**Interfaces:**
- Consumes: Tasks 1–5 全部产物。
- Produces: 可交付验证记录。

- [ ] **Step 1: 运行竞品专项回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  backend/tests/geo_monitoring/test_competitor_analysis_api.py \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py \
  backend/tests/geo_monitoring/test_analytics_cache.py \
  backend/tests/geo_monitoring/reports/test_report_rank_labels.py
```

Expected: PASS，允许报告既有 warning，但不得有失败。

- [ ] **Step 2: 运行 geo_monitoring 完整回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring
```

Expected: PASS；若出现失败，先判断是否由本次改动引入，不得把失败写成通过。

- [ ] **Step 3: 检查敏感信息、乱码和旧路由**

Run:

```bash
rg -n "api[_-]?key|password|secret|token" \
  backend/app/geo_monitoring/api/competitor_analysis.py \
  backend/app/geo_monitoring/services/competitor_analysis.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  docs/change-notes/competitor-analysis-prompt-metric.md
rg -n '"/projects/\\{project_id\\}/competitor-analysis"' \
  backend/app/geo_monitoring \
  docs/API接口文档.md \
  docs/原型功能_API映射整合精简版.md
```

Expected:

- 无真实敏感值。
- 旧公开路由无命中。
- 独立 `/global-rank-competitiveness` 路由仍存在。

- [ ] **Step 4: 执行 CodeGraph 检查**

Run:

```bash
if [ -d .codegraph ]; then
  codegraph status
  codegraph sync
  codegraph status
else
  echo "NO_CODEGRAPH"
fi
```

Expected: 当前仓库无 `.codegraph/` 时输出 `NO_CODEGRAPH`；若存在则同步成功。索引失败单独报告，不掩盖测试结果。

- [ ] **Step 5: 最终 diff 审核**

Run:

```bash
git diff --check
git status --short
git diff --stat
git diff -- \
  backend/app/geo_monitoring/api/competitor_analysis.py \
  backend/app/geo_monitoring/services/competitor_analysis.py \
  backend/app/geo_monitoring/services/provider_brand_analysis.py \
  backend/app/geo_monitoring/schemas.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  backend/tests/geo_monitoring/test_competitor_analysis_api.py \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py \
  backend/tests/geo_monitoring/test_analytics_cache.py \
  docs/API接口文档.md \
  docs/原型功能_API映射整合精简版.md \
  docs/change-notes/competitor-analysis-prompt-metric.md \
  docs/change-notes/_integration-log.md
```

Expected:

- 无格式错误。
- 只包含本计划范围文件和用户原有未提交文件。
- 不包含 migration、依赖、部署或无关重构。
- 不执行提交、推送或 PR。

# 竞品分析批量表格查询 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将公开 `/competitor-analysis` 改为按必传 `result_level` 一次返回多个核心词聚合行或同一核心词下多个 Prompt 明细行，同时保持现有时间、平台和五项指标口径。

**Architecture:** 公开 API 使用两个互斥的 Pydantic 响应模型，以 `result_level` 判别。服务层一次加载实际传入的 Prompt 元数据、品牌、回答及关联品牌事实，在内存中按核心词或 Prompt 分桶；模力指数综合排名从已预加载的 Provider 排名事实构造直方图，禁止按输出行循环查询数据库。Dashboard、报告、缓存预热继续使用旧内部竞品分析契约。

**Tech Stack:** Python 3.14、FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest、SQLite 测试数据库、PostgreSQL 生产数据库

## Global Constraints

- 开始实施前执行 `git branch --show-current` 与 `git status --short`，保护 `.zcode/` 和无关 trends spec/plan。
- 所有 Python、pytest、Ruff 命令显式使用 `backend/.venv/bin/*`。
- 单次测试命令超时最大 60 秒。
- 采用 Red-Green TDD：每项外部行为先写失败测试并确认因目标能力缺失而失败。
- `projectId`、`prompt_ids`、`metric`、`result_level` 必传；`result_level` 仅允许 `core_keyword`、`prompt`。
- 后端只处理实际传入并去重后的 `prompt_ids`，不得按核心词反查或补齐其他 Prompt。
- `core_keyword` 模式允许一个或多个意图、核心词，每个核心词返回一个聚合项。
- `prompt` 模式要求所有 Prompt 属于同一意图、同一核心词，每个 Prompt 返回一个明细项。
- Prompt 缺少有效意图或项目内未删除核心词时返回 `422`，不建立“未分类”兜底组。
- 核心词聚合必须合并原始回答和排名事实后重算，不得平均 Prompt 指标。
- 比率使用四位 decimal 字符串；无分母返回 `null`，有分母但分子为零返回 `"0.0000"`。
- 模力指数综合排名沿用全部 Provider 品牌池；官方采集沿用目标品牌和配置竞品池。
- Prompt、品牌、回答、Provider 排名事实均批量加载；禁止按核心词或 Prompt 形成 N+1。
- 不新增数据库表、字段、索引、Alembic migration、配置项或依赖。
- 不接入 canonical analytics cache，不调用真实 Provider、LLM 或生产 API。
- 保留内部 `get_competitor_analysis`、`_build_competitor_analysis_from_scope` 旧契约。
- 当前仓库规则未授权执行阶段自动提交或推送；计划不包含 commit/push 步骤。

---

## File Structure

### 修改文件

- `backend/app/geo_monitoring/schemas.py`
  - 新增 `CompetitorMetricResultLevel`。
  - 用核心词批量响应和 Prompt 批量响应替换单 `scope` 响应。
- `backend/app/geo_monitoring/api/competitor_analysis.py`
  - 新增必传 Query `result_level`。
  - 按 `result_level` 选择响应 Schema。
- `backend/app/geo_monitoring/services/competitor_analysis.py`
  - 批量解析 Prompt 元数据并校验分类。
  - 一次加载回答事实，按模式分桶计算。
  - 从已加载 Provider 排名事实计算各分组综合排名。
- `backend/tests/geo_monitoring/test_competitor_metric_api.py`
  - 集中覆盖新请求、响应、分组、排序、筛选、五项指标及查询次数。
- `docs/API接口文档.md`
  - 替换 §18.1 请求和两种响应结构。
- `docs/原型功能_API映射整合精简版.md`
  - 更新核心词首屏与展开问题调用方式。
- `docs/change-notes/competitor-analysis-prompt-metric.md`
  - 记录本次第二次破坏性响应调整、计算口径和验证结果。
- `docs/change-notes/_integration-log.md`
  - 记录 `test` 分支总文档同步。
- `docs/superpowers/specs/2026-07-29-competitor-analysis-prompt-metric-design.md`
  - 实施验收后将状态改为“已实施”。

### 明确不修改

- `backend/app/geo_monitoring/models.py`
- `backend/alembic/versions/*`
- `backend/app/geo_monitoring/services/dashboard.py`
- `backend/app/geo_monitoring/reports/renderer.py`
- `backend/app/worker/actors/analytics_cache.py`
- `backend/app/geo_monitoring/services/provider_brand_analysis.py`
- `backend/app/geo_monitoring/analysis/metrics.py`
- `backend/app/geo_monitoring/analysis/brands.py`
- `backend/app/geo_monitoring/analysis/comprehensive_rankings.py`

---

### Task 1: 建立 `result_level` 请求与双响应 Schema

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py:1720-1770`
- Modify: `backend/app/geo_monitoring/api/competitor_analysis.py:13-66`
- Test: `backend/tests/geo_monitoring/test_competitor_metric_api.py`

**Interfaces:**
- Consumes:
  - `CompetitorAnalysisMetric`
  - 现有 `CompetitorMetricBrandRead`
- Produces:
  - `CompetitorMetricResultLevel`
  - `CompetitorMetricCoreKeywordItemRead`
  - `CompetitorMetricCoreKeywordOut`
  - `CompetitorMetricPromptItemRead`
  - `CompetitorMetricPromptOut`
  - API Query `result_level: CompetitorMetricResultLevel`

- [ ] **Step 1: 写必传参数和响应形状失败测试**

在 `test_competitor_metric_api.py` 中把旧单 `scope` 契约测试替换为：

```python
def test_competitor_metric_api_requires_result_level(client):
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric": "mention_rate",
        },
    ).json()
    assert body["code"] == 422


def test_competitor_metric_api_rejects_invalid_result_level(client):
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric": "mention_rate",
            "result_level": "intent",
        },
    ).json()
    assert body["code"] == 422
```

将现有成功 API 测试的参数补上 `"result_level": "core_keyword"`，并断言：

```python
assert set(body["data"]) == {"result_level", "items"}
assert body["data"]["result_level"] == "core_keyword"
assert "scope" not in body["data"]
```

- [ ] **Step 2: 运行测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "requires_result_level or invalid_result_level or returns_only_requested_metric"
```

Expected: FAIL；当前路由不要求 `result_level`，响应仍为 `scope + valid_answer_count + brands`。

- [ ] **Step 3: 新增枚举和响应 Schema**

在 `schemas.py` 中用以下模型替换 `CompetitorMetricCoreKeywordScopeRead`、`CompetitorMetricPromptScopeRead`、`CompetitorMetricOut`：

```python
class CompetitorMetricResultLevel(StrEnum):
    CORE_KEYWORD = "core_keyword"
    PROMPT = "prompt"


class CompetitorMetricCoreKeywordItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str
    valid_answer_count: int = 0
    brands: list[CompetitorMetricBrandRead] = Field(default_factory=list)


class CompetitorMetricCoreKeywordOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_level: Literal["core_keyword"]
    items: list[CompetitorMetricCoreKeywordItemRead] = Field(default_factory=list)


class CompetitorMetricPromptItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_id: int
    prompt_text: str
    valid_answer_count: int = 0
    brands: list[CompetitorMetricBrandRead] = Field(default_factory=list)


class CompetitorMetricPromptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_level: Literal["prompt"]
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str
    items: list[CompetitorMetricPromptItemRead] = Field(default_factory=list)
```

- [ ] **Step 4: 路由接收 `result_level` 并按模式校验响应**

更新导入：

```python
from app.geo_monitoring.schemas import (
    CompetitorAnalysisMetric,
    CompetitorMetricCoreKeywordOut,
    CompetitorMetricPromptOut,
    CompetitorMetricResultLevel,
)
```

更新 handler 参数和 service 调用：

```python
result_level: CompetitorMetricResultLevel = Query(...),
```

```python
data = competitor_analysis_service._build_competitor_metric_from_scope(
    db,
    project_id,
    scope,
    prompt_ids=tuple(sorted(set(prompt_ids))),
    platform_codes=platform_codes,
    metric=metric.value,
    result_level=result_level.value,
)
response_model = (
    CompetitorMetricCoreKeywordOut
    if result_level is CompetitorMetricResultLevel.CORE_KEYWORD
    else CompetitorMetricPromptOut
)
payload = response_model.model_validate(data).model_dump(mode="json")
```

Task 1 暂时只透传参数；service 在 Task 3 返回新结构前，成功响应测试仍保持 RED。

- [ ] **Step 5: 运行参数校验测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "requires_result_level or invalid_result_level"
```

Expected: PASS。

---

### Task 2: 批量解析 Prompt 分类并建立分组边界

**Files:**
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py:1150-1275`
- Test: `backend/tests/geo_monitoring/test_competitor_metric_api.py`

**Interfaces:**
- Consumes:
  - `_normalize_prompt_ids(prompt_ids) -> tuple[int, ...] | None`
  - `resolve_prompt_type_label(prompt_type) -> str`
- Produces:
  - `_CompetitorMetricPromptMeta`
  - `_load_competitor_metric_prompt_metas(...)`
  - `_group_competitor_metric_prompts(...)`

- [ ] **Step 0: 扩展元数据导入**

```python
from app.geo_monitoring.services.metadata import (
    list_prompt_types,
    resolve_prompt_type_label,
)
```

- [ ] **Step 1: 扩充测试夹具为多个意图和核心词**

保留现有 `category_recommendation / 测试核心词` 两个 Prompt，再添加：

```python
other_keyword = CoreKeyword(
    project_id=project.id,
    keyword="其他核心词",
    sort_order=20,
)
db.add(other_keyword)
db.flush()
prompt3 = Prompt(
    prompt_set_id=prompt_set.id,
    prompt_code="q3",
    prompt_text="问题三",
    prompt_type="competitor_comparison",
    core_keyword_id=other_keyword.id,
    sort_order=30,
)
db.add(prompt3)
db.flush()
```

为 `prompt3` 添加一条自然回答：

```python
_add_answer(
    prompt_id=prompt3.id,
    platform_code="qwen",
    contains_brand=False,
    text="A5 目标品牌",
    brands=[
        (target.id, True, 1),
        (competitor.id, False, 0),
    ],
)
```

并在 fixture 返回：

```python
"prompt3_id": prompt3.id,
"other_core_keyword_id": other_keyword.id,
```

同时把 `MonitorRun.total_tasks`、`expected_query_count`、`succeeded_tasks` 调整为 `5`，
把 `valid_answer_count` 调整为 `4`，使 fixture 的运行统计与新增回答一致。

- [ ] **Step 2: 写跨组允许和 Prompt 模式跨组拒绝测试**

```python
def test_metric_prompt_groups_allow_multiple_intents_for_core_keyword_level(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        metas = competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            prompt_ids=(
                seeded["prompt1_id"],
                seeded["prompt2_id"],
                seeded["prompt3_id"],
            ),
        )
        groups = competitor_analysis_service._group_competitor_metric_prompts(
            metas,
            result_level="core_keyword",
        )
    assert [group.core_keyword_id for group in groups] == [
        seeded["other_core_keyword_id"],
        seeded["core_keyword_id"],
    ]


def test_metric_prompt_groups_reject_cross_group_prompt_level(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        metas = competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt3_id"]),
        )
        competitor_analysis_service._group_competitor_metric_prompts(
            metas,
            result_level="prompt",
        )
    assert exc_info.value.code == 422
```

- [ ] **Step 3: 运行测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "metric_prompt_groups"
```

Expected: FAIL；批量元数据和分组函数不存在。

- [ ] **Step 4: 实现批量元数据模型和单次查询**

在 service 中新增：

```python
@dataclass(frozen=True)
class _CompetitorMetricPromptMeta:
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    prompt_sort_order: int
    core_keyword_id: int
    core_keyword: str
    core_keyword_sort_order: int


@dataclass(frozen=True)
class _CompetitorMetricPromptGroup:
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str
    core_keyword_sort_order: int
    prompts: tuple[_CompetitorMetricPromptMeta, ...]
```

实现一次联表查询：

```python
def _load_competitor_metric_prompt_metas(
    db: Session,
    *,
    project_id: int,
    run: MonitorRun | None,
    prompt_ids: tuple[int, ...],
) -> tuple[_CompetitorMetricPromptMeta, ...]:
    statement = (
        select(Prompt, CoreKeyword)
        .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
        .outerjoin(CoreKeyword, CoreKeyword.id == Prompt.core_keyword_id)
        .where(
            Prompt.id.in_(prompt_ids),
            Prompt.is_deleted.is_(False),
            PromptSet.project_id == project_id,
            PromptSet.is_deleted.is_(False),
        )
    )
    if run is not None:
        statement = statement.where(Prompt.prompt_set_id == run.prompt_set_id)
    else:
        statement = statement.where(PromptSet.status == "active")

    rows_by_id = {
        prompt.id: (prompt, keyword)
        for prompt, keyword in db.execute(statement).all()
    }
    if set(rows_by_id) != set(prompt_ids):
        raise BusinessException(
            code=40400,
            message="提示词不存在或不属于当前数据范围",
        )

    metas = []
    for prompt_id in prompt_ids:
        prompt, keyword = rows_by_id[prompt_id]
        prompt_type = (prompt.prompt_type or "").strip()
        if (
            not prompt_type
            or prompt.core_keyword_id is None
            or keyword is None
            or keyword.project_id != project_id
            or keyword.is_deleted
        ):
            raise BusinessException(code=422, message="提示词缺少有效意图或核心词")
        metas.append(
            _CompetitorMetricPromptMeta(
                prompt_id=prompt.id,
                prompt_text=prompt.prompt_text,
                prompt_type=prompt_type,
                prompt_type_label=resolve_prompt_type_label(prompt_type),
                prompt_sort_order=int(prompt.sort_order or 0),
                core_keyword_id=keyword.id,
                core_keyword=keyword.keyword,
                core_keyword_sort_order=int(keyword.sort_order or 0),
            )
        )
    return tuple(metas)
```

说明：必须使用 outer join。Prompt 归属集合只由 `Prompt + PromptSet` 决定，`keyword=None`、跨项目或软删除核心词在构造 meta 时统一报 `422`，不得误报为 Prompt `40400`。

- [ ] **Step 5: 实现模式分组与确定性排序**

```python
def _prompt_type_order() -> dict[str, int]:
    order: dict[str, int] = {}
    for index, item in enumerate(list_prompt_types()["items"]):
        values = [item["code"], *item["compatible_values"]]
        for value in values:
            order[str(value).strip().lower()] = index
    return order


def _group_competitor_metric_prompts(
    metas: tuple[_CompetitorMetricPromptMeta, ...],
    *,
    result_level: str,
) -> tuple[_CompetitorMetricPromptGroup, ...]:
    grouped: dict[tuple[str, int], list[_CompetitorMetricPromptMeta]] = defaultdict(list)
    for meta in metas:
        grouped[(meta.prompt_type, meta.core_keyword_id)].append(meta)
    if result_level == "prompt" and len(grouped) != 1:
        raise BusinessException(
            code=422,
            message="prompt 模式下 prompt_ids 必须属于同一核心词和同一意图",
        )
    intent_order = _prompt_type_order()
    groups = [
        _CompetitorMetricPromptGroup(
            prompt_type=items[0].prompt_type,
            prompt_type_label=items[0].prompt_type_label,
            core_keyword_id=items[0].core_keyword_id,
            core_keyword=items[0].core_keyword,
            core_keyword_sort_order=items[0].core_keyword_sort_order,
            prompts=tuple(sorted(items, key=lambda item: (item.prompt_sort_order, item.prompt_id))),
        )
        for items in grouped.values()
    ]
    return tuple(
        sorted(
            groups,
            key=lambda group: (
                intent_order.get(group.prompt_type.lower(), len(intent_order)),
                group.core_keyword_sort_order,
                group.core_keyword_id,
            ),
        )
    )
```

- [ ] **Step 6: 运行分组测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "metric_prompt_groups"
```

Expected: PASS。

---

### Task 3: 一次加载回答并返回批量比率指标

**Files:**
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py:1275-1425`
- Test: `backend/tests/geo_monitoring/test_competitor_metric_api.py`

**Interfaces:**
- Consumes:
  - Task 2 的 `_CompetitorMetricPromptMeta`、`_CompetitorMetricPromptGroup`
  - `_load_answers(...) -> list[Answer]`
  - `_answer_input_from_row(...) -> AnswerInput`
  - `_rate_metric_value(...) -> str | None`
- Produces:
  - `_build_rate_metric_item(...)`
  - `get_competitor_metric_table(...)`
  - 更新后的 `_build_competitor_metric_from_scope(..., result_level)`

- [ ] **Step 1: 写核心词批量响应失败测试**

```python
def test_competitor_metric_api_returns_multiple_core_keyword_rows(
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
                seeded["prompt3_id"],
            ],
            "metric": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()
    assert body["code"] == 0
    assert body["data"]["result_level"] == "core_keyword"
    assert [item["core_keyword_id"] for item in body["data"]["items"]] == [
        seeded["other_core_keyword_id"],
        seeded["core_keyword_id"],
    ]
    assert body["data"]["items"][0]["valid_answer_count"] == 1
    assert body["data"]["items"][1]["valid_answer_count"] == 3
```

新增“只使用实际传入 Prompt”断言：

```python
only_q1 = client.get(
    "/api/geo-monitoring/competitor-analysis",
    params={
        "projectId": seeded["project_id"],
        "prompt_ids": [seeded["prompt1_id"]],
        "metric": "mention_rate",
        "result_level": "core_keyword",
    },
).json()["data"]["items"][0]
assert only_q1["valid_answer_count"] == 1
```

- [ ] **Step 2: 写 Prompt 批量响应失败测试**

```python
def test_competitor_metric_api_returns_prompt_rows_for_one_keyword(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt2_id"], seeded["prompt1_id"]],
            "metric": "top3_rate",
            "result_level": "prompt",
        },
    ).json()["data"]
    assert data["result_level"] == "prompt"
    assert data["core_keyword_id"] == seeded["core_keyword_id"]
    assert [item["prompt_id"] for item in data["items"]] == [
        seeded["prompt1_id"],
        seeded["prompt2_id"],
    ]
    assert [item["valid_answer_count"] for item in data["items"]] == [1, 2]
```

- [ ] **Step 3: 运行批量响应测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "multiple_core_keyword_rows or prompt_rows_for_one_keyword"
```

Expected: FAIL；service 仍只返回一个 `scope`。

- [ ] **Step 4: 提炼单项比率计算 helper**

新增品牌行序列化：

```python
def _serialize_competitor_metric_brands(
    brands: list[Brand],
    *,
    value_by_brand_id: dict[int, Any],
) -> list[dict[str, Any]]:
    return [
        {
            "brand_id": brand.id,
            "brand_name": brand.brand_name,
            "brand_type": brand.brand_type,
            "value": value_by_brand_id.get(brand.id),
        }
        for brand in brands
    ]
```

新增比率项计算：

```python
def _build_rate_metric_item(
    *,
    organic_inputs: list[AnswerInput],
    brands: list[Brand],
    metric: str,
) -> dict[str, Any]:
    valid_answer_count = len(organic_inputs)
    if valid_answer_count == 0:
        values = {brand.id: None for brand in brands}
    else:
        values = {
            brand.id: _rate_metric_value(
                organic_inputs,
                brand_id=brand.id,
                metric=metric,
            )
            for brand in brands
        }
    return {
        "valid_answer_count": valid_answer_count,
        "brands": _serialize_competitor_metric_brands(
            brands,
            value_by_brand_id=values,
        ),
    }
```

- [ ] **Step 5: 实现一次回答加载与两种分桶**

将旧 `get_competitor_metric_comparison` 替换为：

```python
def get_competitor_metric_table(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int],
    prompt_ids: Collection[int],
    platform_codes: list[str] | None,
    metric: str,
    result_level: str,
) -> dict[str, Any]:
    require_active_project(db, project_id)
    brands = [_load_target_brand(db, project_id), *_load_competitor_brands(db, project_id)]
    selected_run_ids = _normalize_run_ids(run_ids=run_ids)
    run = _resolve_run(db, project_id, run_id=run_id) if run_id is not None else None
    normalized_prompt_ids = _normalize_prompt_ids(prompt_ids)
    if not normalized_prompt_ids:
        raise BusinessException(code=422, message="prompt_ids 为必填参数")
    metas = _load_competitor_metric_prompt_metas(
        db,
        project_id=project_id,
        run=run,
        prompt_ids=normalized_prompt_ids,
    )
    groups = _group_competitor_metric_prompts(metas, result_level=result_level)
    answers = (
        _load_answers(
            db,
            run_ids=selected_run_ids,
            prompt_ids=normalized_prompt_ids,
            platform_codes=_normalize_platform_codes(platform_codes),
            start_at=None,
            end_at=None,
        )
        if run is not None and selected_run_ids
        else []
    )
    try:
        answer_input_by_id = {
            answer.id: _answer_input_from_row(
                answer,
                collection_source=(
                    run.collection_source if run is not None else "official"
                ),
            )
            for answer in answers
        }
    except ValueError as exc:
        raise BusinessException(code=422, message=str(exc)) from exc
    organic_answer_ids = {
        item.answer_id
        for item in filter_organic_brand_answers(list(answer_input_by_id.values()))
    }
    answers_by_prompt_id: dict[int, list[Answer]] = defaultdict(list)
    for answer in answers:
        if answer.id in organic_answer_ids:
            answers_by_prompt_id[answer.prompt_id].append(answer)
if result_level == "core_keyword":
    items = []
    for group in groups:
        group_inputs = [
            answer_input_by_id[answer.id]
            for prompt in group.prompts
            for answer in answers_by_prompt_id[prompt.prompt_id]
        ]
        metric_item = _build_rate_metric_item(
            organic_inputs=group_inputs,
            brands=brands,
            metric=metric,
        )
        items.append({
            "prompt_type": group.prompt_type,
            "prompt_type_label": group.prompt_type_label,
            "core_keyword_id": group.core_keyword_id,
            "core_keyword": group.core_keyword,
            **metric_item,
        })
    return {"result_level": "core_keyword", "items": items}

group = groups[0]
items = []
for prompt in group.prompts:
    prompt_inputs = [
        answer_input_by_id[answer.id]
        for answer in answers_by_prompt_id[prompt.prompt_id]
    ]
    metric_item = _build_rate_metric_item(
        organic_inputs=prompt_inputs,
        brands=brands,
        metric=metric,
    )
    items.append({
        "prompt_id": prompt.prompt_id,
        "prompt_text": prompt.prompt_text,
        **metric_item,
    })
return {
    "result_level": "prompt",
    "prompt_type": group.prompt_type,
    "prompt_type_label": group.prompt_type_label,
    "core_keyword_id": group.core_keyword_id,
    "core_keyword": group.core_keyword,
    "items": items,
}
```

该分桶只遍历预加载结果。空 Run 时 `answers_by_prompt_id` 为空，两种模式仍按 Prompt
元数据返回完整行，且每行 `valid_answer_count=0`、所有品牌 `value=null`。

- [ ] **Step 6: 迁移旧 service 单元测试**

将本文件中直接调用 `get_competitor_metric_comparison(...)` 的测试统一改为：

```python
data = competitor_analysis_service.get_competitor_metric_table(
    db,
    seeded["project_id"],
    run_id=seeded["run_id"],
    run_ids=(seeded["run_id"],),
    prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
    platform_codes=None,
    metric=metric,
    result_level="core_keyword",
)
item = data["items"][0]
```

原来对 `data["valid_answer_count"]`、`data["brands"]` 的断言分别迁移到
`item["valid_answer_count"]`、`item["brands"]`。原单 Prompt `scope.type=prompt` 测试改为
`result_level="prompt"` 并断言顶层共同分类和 `items[0]`。

- [ ] **Step 7: 更新 scope builder**

```python
def _build_competitor_metric_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    prompt_ids: Collection[int],
    platform_codes: list[str] | None,
    metric: str,
    result_level: str,
) -> dict[str, Any]:
    return get_competitor_metric_table(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=tuple(scope.run_ids),
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        metric=metric,
        result_level=result_level,
    )
```

删除仅服务旧公开精简响应的 `_resolve_competitor_metric_scope` 和 `get_competitor_metric_comparison`；不得删除旧内部 `get_competitor_analysis`。

- [ ] **Step 8: 运行比率专项**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "mention or top or result_level or core_keyword or prompt_rows"
```

Expected: PASS。

---

### Task 4: 批量重算官方与模力指数综合排名

**Files:**
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`
- Test: `backend/tests/geo_monitoring/test_competitor_metric_api.py`

**Interfaces:**
- Consumes:
  - 预加载 `Answer.provider_brand_rankings`
  - `ProviderRankHistogram`
  - `compute_comprehensive_brand_ranks(...)`
  - `_aggregate_from_answers(...)`
  - `_compute_configured_comprehensive_ranks(...)`
- Produces:
  - `_provider_rank_histograms_from_answers(...)`
  - `_build_comprehensive_rank_metric_item(...)`

- [ ] **Step 1: 写模力指数多分组综合排名失败测试**

把现有 `_seed_molizhishu_metric_case` 改名为
`_seed_molizhishu_batch_metric_case`，在同一 active PromptSet 中显式创建两个分类组：

```python
keyword1 = CoreKeyword(
    project_id=project.id,
    keyword="模力核心词一",
    sort_order=10,
)
keyword2 = CoreKeyword(
    project_id=project.id,
    keyword="模力核心词二",
    sort_order=20,
)
db.add_all([keyword1, keyword2])
db.flush()
prompt1 = Prompt(
    prompt_set_id=prompt_set.id,
    prompt_code="q1",
    prompt_text="问题一",
    prompt_type="category_recommendation",
    core_keyword_id=keyword1.id,
    sort_order=10,
)
prompt2 = Prompt(
    prompt_set_id=prompt_set.id,
    prompt_code="q2",
    prompt_text="问题二",
    prompt_type="competitor_comparison",
    core_keyword_id=keyword2.id,
    sort_order=20,
)
db.add_all([prompt1, prompt2])
db.flush()
```

为两个 Prompt 分别创建自然 `QueryTask + Answer`；每个 Answer 都插入三条
`AnswerProviderBrandRanking`：

```python
def _provider_rank_row(
    *,
    answer_id: int,
    brand_id: int | None,
    name: str,
    rank: int,
    is_target: bool = False,
) -> AnswerProviderBrandRanking:
    return AnswerProviderBrandRanking(
        answer_id=answer_id,
        provider_name="molizhishu",
        brand_id=brand_id,
        provider_brand_name=name,
        normalized_brand_name=name,
        is_target=is_target,
        in_all_rankings=True,
        all_rank=rank,
        effective_rank=rank,
        effective_rank_source="all_rankings",
    )


for index, prompt in enumerate((prompt1, prompt2), start=1):
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_doubao_web",
        idempotency_key=f"RUN-METRIC-MZ-{run.id}-{prompt.id}",
        status="success",
        request_json={"contains_brand": False},
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code="molizhishu_doubao_web",
        prompt_id=prompt.id,
        raw_text=f"推荐 {index}",
        normalized_text=f"推荐 {index}",
    )
    db.add(answer)
    db.flush()
    db.add_all(
        [
            _provider_rank_row(
                answer_id=answer.id,
                brand_id=None,
                name=f"未配置品牌{index}",
                rank=1,
            ),
            _provider_rank_row(
                answer_id=answer.id,
                brand_id=target.id,
                name="目标品牌",
                rank=2,
                is_target=True,
            ),
            _provider_rank_row(
                answer_id=answer.id,
                brand_id=competitor.id,
                name="竞品a",
                rank=3,
            ),
        ]
    )
```

同步把 Run 的 `total_tasks`、`expected_query_count`、`succeeded_tasks`、`valid_answer_count`
改为 `2`。fixture 返回：

```python
{
    "project_id": project.id,
    "run_id": run.id,
    "prompt_ids": [prompt1.id, prompt2.id],
    # 意图字典中 competitor_comparison 位于 category_recommendation 之前。
    "core_keyword_ids": [keyword2.id, keyword1.id],
    "target_brand_id": target.id,
    "competitor_brand_id": competitor.id,
}
```

测试：

```python
def test_competitor_metric_core_keyword_level_recomputes_molizhishu_rank_per_group(
    client,
    session_factory,
):
    seeded = _seed_molizhishu_batch_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": seeded["prompt_ids"],
            "metric": "comprehensive_rank",
            "result_level": "core_keyword",
        },
    ).json()["data"]
    assert [item["core_keyword_id"] for item in data["items"]] == seeded[
        "core_keyword_ids"
    ]
    for item in data["items"]:
        by_id = {row["brand_id"]: row["value"] for row in item["brands"]}
        assert by_id[seeded["target_brand_id"]] == 2
```

该断言证明每组未知 Provider 品牌进入自己的全品牌排名池，但不出现在响应。

- [ ] **Step 2: 写 Prompt 模式官方综合排名失败测试**

```python
def test_competitor_metric_prompt_level_recomputes_official_rank_per_prompt(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric": "comprehensive_rank",
            "result_level": "prompt",
        },
    ).json()["data"]
    assert len(data["items"]) == 2
    assert all(
        isinstance(row["value"], int)
        for item in data["items"]
        for row in item["brands"]
    )
```

- [ ] **Step 3: 运行测试确认 RED**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "recomputes_molizhishu_rank_per_group or recomputes_official_rank_per_prompt"
```

Expected: FAIL；Task 3 尚未实现批量综合排名。

- [ ] **Step 4: 从预加载 Answer 构造 Provider 直方图**

在 `competitor_analysis.py` 中导入：

```python
from collections import Counter
from app.geo_monitoring.analysis.comprehensive_rankings import (
    ProviderRankHistogram,
    compute_comprehensive_brand_ranks,
)
```

新增纯内存 helper，严格复刻现有 SQL 去重键：

```python
def _provider_rank_histograms_from_answers(
    answers: list[Answer],
) -> tuple[ProviderRankHistogram, ...]:
    configured_best: dict[tuple[int, int], int] = {}
    unknown_best: dict[tuple[int, str], int] = {}
    for answer in answers:
        for row in answer.provider_brand_rankings:
            rank = row.effective_rank
            if row.is_deleted or rank is None:
                continue
            if row.brand_id is not None:
                key = (answer.id, row.brand_id)
                current_rank = configured_best.get(key)
                if current_rank is None or rank < current_rank:
                    configured_best[key] = int(rank)
            else:
                name = (row.normalized_brand_name or "").strip()
                if not name:
                    continue
                key = (answer.id, name)
                current_rank = unknown_best.get(key)
                if current_rank is None or rank < current_rank:
                    unknown_best[key] = int(rank)

    counts: Counter[tuple[int | None, str, int]] = Counter()
    for (_, brand_id), rank in configured_best.items():
        counts[(brand_id, str(brand_id), rank)] += 1
    for (_, name), rank in unknown_best.items():
        counts[(None, name, rank)] += 1
    return tuple(
        ProviderRankHistogram(
            brand_id=brand_id,
            brand_key=name,
            brand_name=name,
            effective_rank=rank,
            observation_count=count,
            is_target=False,
        )
        for (brand_id, name, rank), count in counts.items()
    )
```

实现时补 characterization 测试，确保同 Answer、同配置品牌多别名取最小 `effective_rank`；未知品牌按 `(answer_id, normalized_brand_name)` 去重。

- [ ] **Step 5: 实现每个输出项综合排名**

```python
def _build_comprehensive_rank_metric_item(
    *,
    organic_answers: list[Answer],
    brands: list[Brand],
    collection_source: str,
) -> dict[str, Any]:
    valid_answer_count = len(organic_answers)
    if valid_answer_count == 0:
        values = {brand.id: None for brand in brands}
    elif collection_source == _COLLECTION_SOURCE_MOLIZHISHU:
        profiles = tuple(
            BrandProfile(
                brand_id=brand.id,
                brand_name=brand.brand_name,
                category=brand.brand_type,
            )
            for brand in brands
        )
        ranked = compute_comprehensive_brand_ranks(
            _provider_rank_histograms_from_answers(organic_answers),
            valid_answer_count=valid_answer_count,
            configured_brands=profiles,
            decay_factor=settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
        )
        values = {
            row.brand_id: row.comprehensive_rank
            for row in ranked
            if row.brand_id is not None
        }
    else:
        values = _compute_configured_comprehensive_ranks(
            _aggregate_from_answers(
                organic_answers,
                brands=brands,
                collection_source=collection_source,
            )
        )
    return {
        "valid_answer_count": valid_answer_count,
        "brands": _serialize_competitor_metric_brands(
            brands,
            value_by_brand_id=values,
        ),
    }
```

新增统一分派 helper，Task 3 的核心词和 Prompt 两个循环都只调用它：

```python
def _build_metric_item(
    *,
    organic_answers: list[Answer],
    answer_input_by_id: dict[int, AnswerInput],
    brands: list[Brand],
    metric: str,
    collection_source: str,
) -> dict[str, Any]:
    if metric == "comprehensive_rank":
        return _build_comprehensive_rank_metric_item(
            organic_answers=organic_answers,
            brands=brands,
            collection_source=collection_source,
        )
    return _build_rate_metric_item(
        organic_inputs=[
            answer_input_by_id[answer.id] for answer in organic_answers
        ],
        brands=brands,
        metric=metric,
    )
```

核心词循环改为：

```python
group_answers = [
    answer
    for prompt in group.prompts
    for answer in answers_by_prompt_id[prompt.prompt_id]
]
metric_item = _build_metric_item(
    organic_answers=group_answers,
    answer_input_by_id=answer_input_by_id,
    brands=brands,
    metric=metric,
    collection_source=run.collection_source if run is not None else "official",
)
```

Prompt 循环改为：

```python
prompt_answers = answers_by_prompt_id[prompt.prompt_id]
metric_item = _build_metric_item(
    organic_answers=prompt_answers,
    answer_input_by_id=answer_input_by_id,
    brands=brands,
    metric=metric,
    collection_source=run.collection_source if run is not None else "official",
)
```

不得调用 `aggregate_all_observed_brand_rankings`，否则会按输出项重复查询数据库。

- [ ] **Step 6: 运行综合排名专项**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  -k "comprehensive_rank or provider_histogram"
```

Expected: PASS。

---

### Task 5: 收口空数据、筛选、排序和查询次数

**Files:**
- Modify: `backend/tests/geo_monitoring/test_competitor_metric_api.py`
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`

**Interfaces:**
- Consumes: Task 1-4 完整公开接口。
- Produces: 边界与性能回归保护。

- [ ] **Step 1: 将旧边界测试迁移到新响应**

逐项更新：

- 缺核心词的单 Prompt：从原“允许 `null`”改为 `422`。
- 跨核心词：`core_keyword` 模式成功，`prompt` 模式 `422`。
- 跨意图：`core_keyword` 模式成功，`prompt` 模式 `422`。
- 重复 ID：去重后不重复行。
- 单核心词：`core_keyword` 模式返回一个聚合 item。
- 单 Prompt：`prompt` 模式返回一个明细 item。
- 无 Run：使用 active PromptSet 返回空值行；inactive PromptSet 仍 `40400`。
- 零回答：每个输出项保留所有品牌，`value=null`。
- 非法 Prompt ID、跨项目 Prompt、`start_at > end_at`：整单失败，不返回部分 items。
- 缺失或非法 `contains_brand` 快照：继续返回明确 `422` 业务错误。

缺分类测试：

```python
def test_competitor_metric_api_rejects_prompt_without_core_keyword(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        db.get(Prompt, seeded["prompt1_id"]).core_keyword_id = None
        db.commit()
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric": "mention_rate",
            "result_level": "prompt",
        },
    ).json()
    assert body["code"] == 422
```

- [ ] **Step 2: 保留平台和时间筛选测试**

为现有时间、平台组合测试补 `result_level="core_keyword"`，并把断言改为：

```python
assert first_platform["items"][0]["valid_answer_count"] == 1
assert all_platforms["items"][0]["valid_answer_count"] == 2
```

增加一个 `result_level="prompt"` 请求，固定传 Q1、Q2，断言同一平台筛选后
Q1、Q2 的 `valid_answer_count` 分别为 `1`、`1`。

- [ ] **Step 3: 增加排序测试**

```python
def test_competitor_metric_rows_use_taxonomy_sort_order(client, session_factory):
    seeded = _seed_batch_sort_case(session_factory)
    core_data = _request_metric(
        client,
        seeded,
        result_level="core_keyword",
        prompt_ids=list(reversed(seeded["prompt_ids"])),
    )
    assert [item["core_keyword_id"] for item in core_data["items"]] == seeded[
        "ordered_core_keyword_ids"
    ]
    prompt_data = _request_metric(
        client,
        seeded,
        result_level="prompt",
        prompt_ids=list(reversed(seeded["same_keyword_prompt_ids"])),
    )
    assert [item["prompt_id"] for item in prompt_data["items"]] == seeded[
        "ordered_prompt_ids"
    ]
```

- [ ] **Step 4: 增加固定查询次数测试**

使用 SQLAlchemy engine 事件记录 SELECT：

```python
from sqlalchemy import event


def _count_selects(engine, action) -> int:
    statements: list[str] = []

    def before_cursor_execute(
        conn,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        action()
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)
    return len(statements)
```

分别调用相同接口：

- 1 个核心词、2 个 Prompt。
- 3 个核心词、6 个 Prompt。

断言：

```python
assert many_group_selects == one_group_selects
```

比率和 `comprehensive_rank` 各覆盖一次。若综合排名查询数随分组增长，必须修复实现，不能放宽断言或增加阈值。

- [ ] **Step 5: 运行完整专项**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
```

Expected: 全部 PASS。

---

### Task 6: 更新公开文档与原型映射

**Files:**
- Modify: `docs/API接口文档.md:4023-4140`
- Modify: `docs/原型功能_API映射整合精简版.md:385-425`
- Modify: `docs/change-notes/competitor-analysis-prompt-metric.md`
- Modify: `docs/change-notes/_integration-log.md`
- Modify: `docs/superpowers/specs/2026-07-29-competitor-analysis-prompt-metric-design.md`

**Interfaces:**
- Consumes: 最终已通过测试的 HTTP 契约。
- Produces: 与代码一致的总文档、原型映射和变更记录。

- [ ] **Step 1: 更新 API §18.1**

写明：

```text
GET /api/geo-monitoring/competitor-analysis
必传 projectId + prompt_ids + metric + result_level
```

分别给出 spec §3.1、§3.2 的完整响应。删除旧 `scope` 字段说明，增加：

- `result_level=core_keyword` 可跨意图、核心词。
- `result_level=prompt` 限制同意图、同核心词。
- 只使用实际传入 Prompt。
- 缺分类 `422`。
- 每个 item 独立分母。
- 不按 item 查询数据库。

- [ ] **Step 2: 更新原型调用流程**

```markdown
- 首屏核心词表格：result_level=core_keyword，传当前筛选范围全部 prompt_ids。
- 展开某核心词：result_level=prompt，只传该核心词下当前选中的 prompt_ids。
- 两次调用都透传 metric、platform_codes、start_at、end_at。
- 前端直接使用 items[] 渲染当前层级，不再逐 Prompt 请求。
```

- [ ] **Step 3: 更新 change-note 和集成日志**

change-note 记录：

- 单 `scope` 响应被 `result_level + items[]` 替换。
- 两种模式、校验、排序和批量查询策略。
- 无迁移、配置、部署和采集影响。
- 实际执行的测试命令与结果。

在 `_integration-log.md` 追加 2026-07-30 同步记录，不改写历史行。

- [ ] **Step 4: 更新 spec 状态并检查文档**

将 spec 状态改为：

```markdown
**状态：** 已确认并实施
```

Run:

```bash
rg -n '"scope"|CompetitorMetricOut|一次请求返回一个表格行' \
  docs/API接口文档.md \
  docs/原型功能_API映射整合精简版.md \
  docs/change-notes/competitor-analysis-prompt-metric.md \
  docs/superpowers/specs/2026-07-29-competitor-analysis-prompt-metric-design.md
git diff --check
```

Expected: 总文档不再把公开新接口描述为单 `scope` 响应；`git diff --check` 无输出。

---

### Task 7: 静态检查、回归与完成审查

**Files:**
- Verify only: 本计划全部修改文件。

**Interfaces:**
- Consumes: Task 1-6 的最终实现。
- Produces: 可交付的验证结果和范围审计。

- [ ] **Step 1: 运行 Ruff**

Run:

```bash
backend/.venv/bin/ruff check \
  backend/app/geo_monitoring/schemas.py \
  backend/app/geo_monitoring/api/competitor_analysis.py \
  backend/app/geo_monitoring/services/competitor_analysis.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
```

Expected: `All checks passed!`

- [ ] **Step 2: 运行专项与受影响回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_competitor_metric_api.py \
  backend/tests/geo_monitoring/test_competitor_analysis_api.py \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py \
  backend/tests/geo_monitoring/test_analytics_cache.py \
  backend/tests/geo_monitoring/test_dashboard_api.py
```

Expected: 全部 PASS；仅允许记录测试依赖已有弃用 warning。

- [ ] **Step 3: 检查旧内部消费者**

Run:

```bash
rg -n 'get_competitor_analysis|_build_competitor_analysis_from_scope' \
  backend/app/geo_monitoring/services/dashboard.py \
  backend/app/geo_monitoring/reports \
  backend/app/worker/actors/analytics_cache.py
rg -n 'get_competitor_metric_comparison|\"scope\"' \
  backend/app frontend
```

Expected:

- Dashboard、报告和缓存预热仍指向旧内部 service。
- 公开精简接口不再引用旧单 `scope` service。
- 若 frontend 存在旧响应引用，必须在本任务范围内同步，否则明确报告阻塞。

- [ ] **Step 4: 检查工作树与敏感信息**

Run:

```bash
git diff --check
git status --short
git diff --stat
git diff -- \
  backend/app/geo_monitoring/schemas.py \
  backend/app/geo_monitoring/api/competitor_analysis.py \
  backend/app/geo_monitoring/services/competitor_analysis.py \
  backend/tests/geo_monitoring/test_competitor_metric_api.py
```

Expected:

- 不包含 `.zcode/` 或无关 trends spec/plan。
- 无 `.env`、token、凭证或真实 Provider 请求。
- 无数据库 migration、依赖或配置变化。

- [ ] **Step 5: 执行完成前代码审查**

使用 `requesting-code-review` skill 只读检查：

- 两种模式是否严格互斥。
- 核心词聚合是否基于原始事实重算。
- 模力指数各组全品牌池是否正确。
- 查询次数是否固定。
- 响应、测试和文档是否一致。

Critical、Important 问题必须修复并重新执行相关验证后才能交付。

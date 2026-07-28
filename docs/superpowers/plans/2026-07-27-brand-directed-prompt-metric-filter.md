# 品牌导向问题自然指标过滤 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `subagent-driven-development`（推荐）或在当前会话中逐任务执行 Red-Green TDD。每完成一个任务都必须核对对应验收项，禁止跨任务批量实现后再补测试。

**Goal:** 将 `contains_brand` 升级为基于目标品牌标准名及启用别名的后端只读分类结果，并在所有自然品牌指标中排除 `contains_brand=true` 的 QA 对，同时保留全量有效回答用于采集质量、引用、信源、情感、推荐和对话展示。

**Architecture:** 在 `brand_matcher.py` 中提炼 Prompt 与 Answer 共用的确定性文本匹配内核；在 Run 创建时继续将分类冻结到 `QueryTask.request_json.contains_brand`；分析阶段通过统一的严格快照读取函数构造 `AnswerInput`，再把全量有效回答与自然品牌回答拆成两个明确作用域。所有主分析、Dashboard、竞品、Provider 业务排名、趋势和报告均消费同一自然品牌作用域，原始 Provider 诊断接口继续保留全量原始数据语义。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy 2.0、Python dataclass/Decimal、pytest、Jinja2、CSV/XLSX 导出。

**Design spec:** `docs/superpowers/specs/2026-07-27-brand-directed-prompt-metric-filter-design.md`

## Global Constraints

- [ ] 当前分支为 `test`；不创建或切换分支，不提交、不推送，除非用户后续明确授权。
- [ ] 保留用户已有未跟踪文件 `pyproject.toml`、`start.sh`、`uv.lock`，不得修改、暂存或删除。
- [ ] 不新增数据库字段或 Alembic migration：复用 `Prompt.contains_brand`、`QueryTask.request_json`、`PlatformAnalysis.summary_json`、`MetricSnapshot.metric_json`。
- [ ] 不新增任何“是否过滤品牌问题”的请求参数或运行时开关；版本 2 的业务品牌指标固定使用自然样本池。
- [ ] `contains_brand` 只检测目标品牌标准名及目标品牌启用别名，不检测竞品。
- [ ] `contains_brand` 是后端计算的只读事实，第一阶段不支持人工覆盖。
- [ ] 已创建 Run 只读取 `QueryTask.request_json.contains_brand`，不得根据当前 Prompt 或当前别名重新匹配。
- [ ] 历史快照缺失或值不是严格 boolean 时明确失败，不允许静默按 `false` 处理。
- [ ] `valid_answer_count` 保持全部有效回答数；新增计数必须满足：

```text
valid_answer_count
  = brand_metric_answer_count + excluded_brand_answer_count
```

- [ ] 自然样本池为空时，品牌率、排名、SOV、品牌得分及综合排名返回 `null` 或空列表，不回退全量回答。
- [ ] 引用率、信源覆盖、来源统计、独立情感率、独立推荐意向率继续使用全部有效回答。
- [ ] Provider 原始排名榜与原始排名诊断趋势继续使用全量原始有效回答；业务综合排名使用自然样本池。
- [ ] 所有 pytest 命令使用 `backend/.venv/bin/python`，单次执行超时上限 60 秒。
- [ ] 代码提交步骤仅在用户明确授权提交后执行；否则以 `git diff` 和测试结果作为检查点。

---

## Task 1：建立基线并提炼公共品牌文本匹配内核

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_matcher.py`
- Modify: `backend/tests/geo_monitoring/services/test_brand_matcher.py`

**Interfaces:**

```python
@dataclass(frozen=True)
class BrandTextMatch:
    matched: bool
    matched_terms: tuple[str, ...]
    # 所有原始命中区间，用于保持 first_position 既有语义
    spans: tuple[tuple[int, int], ...]
    # 同品牌重叠区间去重结果，用于 mention_count
    deduped_spans: tuple[tuple[int, int], ...]


def normalize_brand_match_text(text: str) -> str: ...


def match_brand_text(
    text: str,
    *,
    canonical_name: str,
    aliases: tuple[BrandAlias, ...] = (),
) -> BrandTextMatch: ...
```

### Step 1：运行匹配器基线

- [ ] 执行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/services/test_brand_matcher.py
```

- [ ] 预期：现有重叠区间、首次位置和别名规则测试全部通过。

### Step 2：先写公共内核失败测试

- [ ] 为 `match_brand_text()` 增加以下测试：
  - 标准品牌名 `杭州宋城` 命中；
  - `ＳＯＮＧＣＩＴＹ` 与 `songcity` 经 NFKC + casefold 后命中；
  - 连续水平空白和换行归一化后命中；
  - 启用 `contains` 别名命中；
  - 禁用别名不命中；
  - `exact` 别名保持现有整词边界语义；
  - `context` 别名在上下文关键词命中/未命中时分别返回 true/false；
  - 标准名和短别名重叠时 `deduped_spans` 去重，`spans` 保留原始区间，
    `matched_terms` 保留全部命中词。
- [ ] 运行同一测试文件。
- [ ] 预期失败：`BrandTextMatch`、`normalize_brand_match_text`、`match_brand_text` 尚不存在。

### Step 3：实现最小公共内核

- [ ] `normalize_brand_match_text()` 按以下固定顺序处理：

```python
normalized = unicodedata.normalize("NFKC", text or "").casefold()
normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
normalized = re.sub(r"[ \t]+", " ", normalized)
normalized = re.sub(r"\n{3,}", "\n\n", normalized)
return normalized.strip()
```

- [ ] 标准品牌名固定构造成 `contains` 模式。
- [ ] 启用别名继续使用 `match_mode` 和 `context_keywords`。
- [ ] 将 `_find_matches()` 和 `_dedup_overlapping_spans()` 作为唯一匹配实现，不为 Prompt 新建第二套子串规则。
- [ ] `match_brands_in_text()` 改为逐品牌调用 `match_brand_text()`，再映射为既有 `BrandMatchResult`：

```python
match = match_brand_text(
    text,
    canonical_name=brand.brand_name,
    aliases=tuple(aliases_by_brand.get(brand.id, ())),
)
BrandMatchResult(
    brand_id=brand.id,
    is_mentioned=match.matched,
    mention_count=len(match.deduped_spans),
    first_position=min((start for start, _ in match.spans), default=None),
    context_json={"matched_terms": list(match.matched_terms)},
)
```

- [ ] 保持不同品牌之间不去重，避免改变现有 Answer 品牌结果语义。

### Step 4：验证公共内核及 Answer 回归

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/services/test_brand_matcher.py \
  backend/tests/geo_monitoring/test_collection_contract.py
```

- [ ] 预期：新增测试和既有 AnswerBrandResult 相关测试全部通过。

### Step 5：检查点

- [ ] 检查 `git diff -- backend/app/geo_monitoring/services/brand_matcher.py backend/tests/geo_monitoring/services/test_brand_matcher.py`。
- [ ] 确认没有出现 Prompt 专用的重复匹配函数。

---

## Task 2：将 Prompt 的 `contains_brand` 收口为后端只读分类

**Files:**

- Modify: `backend/app/geo_monitoring/services/monitor_setup.py`
- Modify: `backend/app/geo_monitoring/services/prompts.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_monitor_setup.py`
- Modify: `backend/tests/geo_monitoring/test_prompts.py`
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py`

**API contract:**

| 接口 | 入参 | 出参 |
| --- | --- | --- |
| `GET /projects/{project_id}/monitor-setup` | 不变 | `data.ai_questions[].contains_brand` |
| `PUT /projects/{project_id}/monitor-setup` | 不接受/不读取 `contains_brand` | `data.ai_questions[].contains_brand` |
| `POST /prompt-sets/{prompt_set_id}/prompts` | 从 `PromptCreate` 移除 `contains_brand` | `PromptOut.contains_brand` 保留 |
| `PUT /prompts/{prompt_id}` | 从 `PromptUpdate` 移除 `contains_brand` | `PromptOut.contains_brand` 保留 |
| `GET /prompt-sets/{prompt_set_id}/prompts` | 不变 | 继续返回后端计算值 |

### Step 1：先写监测设置失败测试

- [ ] 扩展 `test_monitor_setup_renders_prompt_library_brand_placeholder`，验证模板完成 `{brand_name}` 渲染后再判定。
- [ ] 新增目标品牌标准名、启用别名、禁用别名和仅出现竞品词的案例。
- [ ] 验证 `PUT` 返回值和后续 `GET` 的 `ai_questions[].contains_brand` 一致。
- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_monitor_setup.py
```

- [ ] 预期失败：当前 `_replace_ai_questions()` 仅执行大小写敏感标准名子串匹配，序列化也未返回该字段。

### Step 2：实现监测设置分类

- [ ] 在保存目标品牌和同步别名完成后，重新加载该目标品牌当前 `enabled=true`、`is_deleted=false` 的别名。
- [ ] `_replace_ai_questions()` 接收目标品牌匹配上下文，并对最终 `prompt_text` 调用 `match_brand_text()`。
- [ ] 替换现有逻辑：

```python
contains_brand=target_brand.brand_name in prompt_text
```

为：

```python
contains_brand=match_brand_text(
    prompt_text,
    canonical_name=target_brand.brand_name,
    aliases=tuple(enabled_aliases),
).matched
```

- [ ] `_serialize_ai_questions()` 增加 `"contains_brand": prompt.contains_brand`。
- [ ] 不给 `MonitorSetupQuestionInput` 增加同名字段，确保保存请求没有人工覆盖入口。

### Step 3：先写通用 Prompt API 失败测试

- [ ] 在 `test_prompts.py` 中新增：
  - 创建 Prompt 时根据目标品牌标准名计算；
  - 创建 Prompt 时根据启用别名计算；
  - 更新 `prompt_text` 后重新计算；
  - 请求体携带错误的 `contains_brand` 也不能覆盖后端结果；
  - 仅包含竞品名时仍为 false。
- [ ] 验证 OpenAPI/Pydantic 输入 schema 中 `PromptCreate`、`PromptUpdate` 不再声明 `contains_brand`。
- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_prompts.py
```

- [ ] 预期失败：当前服务直接使用客户端 payload 中的 `contains_brand`。

### Step 4：实现通用 Prompt 服务端重算

- [ ] 从 `PromptSet.project_id` 加载活动目标品牌和启用别名。
- [ ] `create_prompt()` 始终根据 `prompt_text` 计算。
- [ ] `update_prompt()` 以更新后的最终文本重新计算，即使本次只修改其它字段，也保持服务端事实一致。
- [ ] 从 `PromptCreate`、`PromptUpdate` 删除输入字段；`PromptOut.contains_brand` 保留。
- [ ] 旧客户端额外传入该字段时，按当前 Pydantic extra 策略忽略，但绝不写入数据库。

### Step 5：验证 Prompt 契约与 Run 冻结

- [ ] 在 `test_collection_contract.py` 增加 Run 创建测试，断言：

```python
task.request_json["contains_brand"] is prompt.contains_brand
type(task.request_json["contains_brand"]) is bool
```

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_monitor_setup.py \
  backend/tests/geo_monitoring/test_prompts.py \
  backend/tests/geo_monitoring/test_collection_contract.py
```

- [ ] 预期：全部通过；创建 Run 后修改别名不改变既有 QueryTask 快照。

---

## Task 3：建立严格快照读取和双样本池分析 DTO

**Files:**

- Create: `backend/app/geo_monitoring/analysis/scopes.py`
- Modify: `backend/app/geo_monitoring/analysis/dto.py`
- Modify: `backend/app/geo_monitoring/analysis/metrics.py`
- Modify: `backend/tests/geo_monitoring/analysis/conftest.py`
- Create: `backend/tests/geo_monitoring/analysis/test_scopes.py`
- Modify: `backend/tests/geo_monitoring/analysis/test_metrics.py`

**Interfaces:**

```python
CALCULATION_VERSION = 2
BRAND_METRIC_SCOPE = "organic_brand"


def read_contains_brand_snapshot(request_json: object) -> bool: ...


def filter_organic_brand_answers(
    answers: list[AnswerInput],
) -> list[AnswerInput]: ...
```

### Step 1：先写严格快照读取失败测试

- [ ] 新建 `analysis/scopes.py` 对应测试文件
  `backend/tests/geo_monitoring/analysis/test_scopes.py`。
- [ ] 覆盖合法 `True/False`、缺字段、`None`、`0/1`、字符串 `"false"`、非 dict。
- [ ] 非严格 boolean 必须抛出包含 `contains_brand` 和“历史修复”提示的 `ValueError`。
- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/analysis/test_scopes.py
```

- [ ] 预期失败：模块和函数尚不存在。

### Step 2：实现严格快照读取

- [ ] 使用 `type(value) is bool`，不能使用 `bool(value)`，避免 `1`、`"false"` 被误判。
- [ ] 错误中不得输出完整 `request_json`，避免把其它请求字段写入错误日志。

### Step 3：先写双样本池失败测试

- [ ] `make_answer()` 增加显式参数 `contains_brand: bool = False`。
- [ ] `AnswerInput` 增加必填 `contains_brand: bool`；运行期构造不得依赖 DTO 默认值。
- [ ] 新增混合样本：
  - 自然成功回答；
  - 品牌导向成功回答；
  - 失败回答；
  - 正文为空的成功回答。
- [ ] 断言 `filter_valid_answers()` 仍返回两条成功非空回答。
- [ ] 断言 `filter_organic_brand_answers()` 只返回自然成功回答。
- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/analysis/test_metrics.py
```

- [ ] 预期失败：`AnswerInput` 和过滤函数尚未支持该字段。

### Step 4：实现 DTO 和过滤函数

- [ ] 在 `AnswerInput` 中将 `contains_brand` 放在可选默认字段之前：

```python
contains_brand: bool
```

- [ ] `filter_organic_brand_answers()` 必须复用 `filter_valid_answers()`：

```python
return [
    answer
    for answer in filter_valid_answers(answers)
    if answer.contains_brand is False
]
```

- [ ] 不修改 `is_valid_answer()` 和 `filter_valid_answers()`。

### Step 5：验证作用域基础

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/analysis/test_scopes.py \
  backend/tests/geo_monitoring/analysis/test_metrics.py
```

- [ ] 预期：全部通过。

---

## Task 4：改造纯指标计算，分离自然品牌指标与全量指标

**Files:**

- Modify: `backend/app/geo_monitoring/analysis/dto.py`
- Modify: `backend/app/geo_monitoring/analysis/metrics.py`
- Modify: `backend/app/geo_monitoring/analysis/brands.py`
- Modify: `backend/app/geo_monitoring/analysis/competitors.py`
- Modify: `backend/tests/geo_monitoring/analysis/test_metrics.py`
- Modify: `backend/tests/geo_monitoring/analysis/test_brands.py`
- Modify: `backend/tests/geo_monitoring/analysis/test_competitors.py`

**Output additions:**

```python
class PlatformMetricsOutput:
    valid_answer_count: int
    brand_metric_answer_count: int
    excluded_brand_answer_count: int
```

### Step 1：先写平台指标口径失败测试

- [ ] 构造两条有效回答：
  - 自然问题未提及目标品牌；
  - 品牌导向问题提及目标品牌且有引用、正向情感和推荐。
- [ ] 断言：

```text
valid_answer_count = 2
brand_metric_answer_count = 1
excluded_brand_answer_count = 1
brand_visibility = 0 / 1
citation_rate = 1 / 2
positive_rate、recommendation 的 denominator = 2
```

- [ ] 增加全为品牌导向问题的测试，断言品牌率、平均排名、SOV、品牌得分为空，引用和情感仍可计算。
- [ ] 运行三个纯指标测试文件。
- [ ] 预期失败：所有指标当前共用 `valid_answers`。

### Step 2：在 `compute_platform_metrics()` 显式建立两个作用域

- [ ] 使用以下结构，禁止在各子函数内零散判断 `contains_brand`：

```python
scoped = [a for a in answers if a.platform_code == platform_code]
all_valid = filter_valid_answers(scoped)
organic_brand = filter_organic_brand_answers(scoped)
```

- [ ] 品牌可见度、Top1/3/10、竞品差距、Top 竞品、Prompt 竞争力、
  `brand_metrics`、平均排名、排名竞争力、SOV、提及总次数只接收
  `organic_brand`。
- [ ] 引用率、信源覆盖、来源统计、推荐意向只接收 `all_valid`。
- [ ] 独立情感率使用 `all_valid`；品牌综合分内部的情感组成部分使用
  `organic_brand`，防止综合分混入不同样本池。

### Step 3：拆分目标扩展指标入参

- [ ] 将 `compute_target_extended_metrics()` 改为清楚表达两个作用域，例如：

```python
def compute_target_extended_metrics(
    brand_answers: list[AnswerInput],
    *,
    sentiment_answers: list[AnswerInput],
    ...
) -> dict[str, Any]:
```

- [ ] 排名、SOV、提及次数、Top10 使用 `brand_answers`。
- [ ] 返回给平台独立展示的 positive/neutral/negative 使用
  `sentiment_answers`。

### Step 4：处理自然样本为空

- [ ] 所有 RateMetric 返回 `numerator=0, denominator=0, rate=None`。
- [ ] `rank_competitiveness` 返回 `denominator=0`、`score=None`。
- [ ] `top_competitors`、`prompt_competitiveness_rows`、`brand_metrics` 不生成误导性的零分榜。
- [ ] 不修改引用、来源和情感的零分母语义。

### Step 5：验证全部纯指标

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/analysis/test_metrics.py \
  backend/tests/geo_monitoring/analysis/test_brands.py \
  backend/tests/geo_monitoring/analysis/test_competitors.py \
  backend/tests/geo_monitoring/analysis/test_comprehensive_rankings.py \
  backend/tests/geo_monitoring/analysis/test_provider_rankings.py
```

- [ ] 预期：新增口径测试和原有纯函数回归全部通过。

---

## Task 5：贯通主分析、平台快照和指标快照

**Files:**

- Modify: `backend/app/geo_monitoring/services/analysis.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`
- Modify: `backend/tests/geo_monitoring/conftest.py`

**API output:**

```text
GET /runs/{run_id}/analysis
data.platforms[].brand_metric_answer_count
data.platforms[].excluded_brand_answer_count
```

### Step 1：先写 ORM 转换与缺失快照失败测试

- [ ] 给分析 fixture 的 QueryTask 写入合法 `request_json.contains_brand`。
- [ ] 新增一个 QueryTask 缺字段的 Run，触发分析时断言分析明确失败，错误摘要指出需要历史修复。
- [ ] 新增混合自然/品牌导向 Run，断言分析接口新增两个计数。
- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_analysis_api.py \
  backend/tests/geo_monitoring/test_dashboard_api.py::test_get_run_analysis
```

- [ ] 预期失败：ORM 转换未读取快照，接口未返回计数。

### Step 2：统一 ORM Answer 到 `AnswerInput` 的快照读取

- [ ] `load_run_context()` 的 Answer 查询增加 `selectinload(Answer.task)`。
- [ ] `nodes.py` 中构造 `AnswerInput` 时调用
  `read_contains_brand_snapshot(answer.task.request_json)`。
- [ ] `_serialize_answer()` / `_deserialize_answer()` 完整保存和恢复该字段。
- [ ] 所有直接 `AnswerInput(...)` 构造点必须显式传值，不允许 DTO 默认值掩盖遗漏。

### Step 3：写入平台分析摘要

- [ ] `_metrics_to_dict()`、`_deserialize_platform_metrics()` 增加两个计数。
- [ ] `_upsert_platform_analysis()` 在
  `PlatformAnalysis.summary_json["metrics"]` 保存：

```json
{
  "calculation_version": 2,
  "metric_scope": "organic_brand",
  "valid_answer_count": 10,
  "brand_metric_answer_count": 7,
  "excluded_brand_answer_count": 3
}
```

- [ ] `PlatformAnalysis.valid_answer_count` 仍写全部有效回答数，不更改列语义。
- [ ] `_platform_analysis_payload()` 从摘要返回两个新增计数。

### Step 4：修正 MetricSnapshot 分母和版本元数据

- [ ] 对品牌自然指标：
  - `denominator` 使用实际 `RateMetric.denominator` 或排名指标自身 denominator；
  - `brand_mention_total_count` 的 denominator 改为 `brand_metric_answer_count`；
  - `metric_json` 增加 `calculation_version=2`、`metric_scope=organic_brand` 和三个计数。
- [ ] 对引用、信源、情感等全量指标：
  - 保留其自身 denominator；
  - `metric_scope=all_valid`；
  - 不错误标记为自然品牌指标。
- [ ] 品牌维度快照同样保存版本和作用域，不能只修改平台级快照。
- [ ] 通过单一序列化 helper 保持 `metric_json` 结构一致：

```python
def metric_snapshot_json(value: object, *, metric_scope: str, counts: dict[str, int]) -> dict:
    serialized = serialize_state({"value": value})["value"]
    payload = serialized if isinstance(serialized, dict) else {"value": serialized}
    return {
        **payload,
        "calculation_version": CALCULATION_VERSION,
        "metric_scope": metric_scope,
        **counts,
    }
```

- [ ] 排名竞争力原有 `decay_factor`、`rank_value_sum` 等键保持顶层位置，避免破坏既有趋势读取。

### Step 5：验证落库与接口

- [ ] 断言每个平台：

```text
PlatformAnalysis.valid_answer_count
  == metrics.valid_answer_count
MetricSnapshot.denominator
  == 对应 RateMetric.denominator
```

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_analysis_api.py \
  backend/tests/geo_monitoring/test_dashboard_api.py::test_get_run_analysis \
  backend/tests/geo_monitoring/test_dashboard_api.py::test_analyze_persists_extended_metric_snapshots
```

- [ ] 预期：通过，且不存在用全量 `valid_answer_count` 覆盖品牌指标分母的快照。

---

## Task 6：统一 Dashboard、Overview 与趋势可比性

**Files:**

- Modify: `backend/app/geo_monitoring/services/dashboard.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`

**API output:**

| 接口 | 新增字段 |
| --- | --- |
| `GET /projects/{project_id}/dashboard` | `summary`、`platforms[].analysis` 中两个计数 |
| `GET /projects/{project_id}/dashboard/overview` | `kpis`、`platforms[].analysis` 中两个计数 |
| `GET /projects/{project_id}/trends` | 无结构新增；品牌指标只返回版本 2 同口径序列 |

### Step 1：先写快照读取路径失败测试

- [ ] 为无时间筛选 Dashboard 新增混合样本断言：
  - summary 的三个计数正确池化；
  - 各平台计数正确；
  - 品牌提及率 denominator 为自然样本数。
- [ ] `DashboardOverviewKpiRead` 增加两个可空整数输出字段的契约测试。
- [ ] 运行相关测试，预期失败。

### Step 2：实现快照路径计数池化

- [ ] 平台数据从 `summary_json.metrics` 读取计数。
- [ ] 项目 summary/kpis 通过平台求和池化三个计数。
- [ ] 若版本 2 快照缺少品牌样本计数，明确视为旧口径，不使用
  `valid_answer_count` 伪造自然分母。

### Step 3：先写时间筛选重算失败测试

- [ ] 扩展 `test_dashboard_overview_kpis_follow_time_filter`：
  - 时间范围内同时包含自然和品牌导向回答；
  - 重算结果与相同回答集合的已持久化平台快照一致；
  - 引用/情感继续使用全量。
- [ ] 新增非法或缺失 QueryTask 快照测试，断言明确失败。

### Step 4：实现时间筛选重算

- [ ] `_answer_input_from_row()` 读取 `answer.task.request_json.contains_brand`。
- [ ] 查询必须 `selectinload(Answer.task)`。
- [ ] 所有重算继续调用 `compute_platform_metrics()`，不得在 Dashboard 层复制过滤规则。
- [ ] 返回新增计数。

### Step 5：限制趋势为同计算版本和同作用域

- [ ] 新增测试构造同一 `prompt_set_version` 下的版本 1 与版本 2 品牌快照。
- [ ] 对受影响品牌指标，`GET /trends` 只保留：

```text
calculation_version = 2
metric_scope = organic_brand
is_comparable = true
```

- [ ] 引用率、信源覆盖等全量指标不套用自然品牌过滤。
- [ ] 既有 `brand_id`、`brand_ids`、`overall`、平台过滤与分页语义保持不变。
- [ ] 不新增响应字段，不把版本 1 和版本 2 聚合到同一时间点。

### Step 6：验证 Dashboard 与趋势

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_dashboard_api.py
```

- [ ] 预期：全部通过。

---

## Task 7：改造对话列表、详情和导出

**Files:**

- Modify: `backend/app/geo_monitoring/services/conversations.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_conversations_api.py`
- Modify: `backend/tests/geo_monitoring/test_answer_export_api.py`

**API output:**

| 接口 | 出参变化 |
| --- | --- |
| `GET /projects/{project_id}/conversation-questions` | `items[].contains_brand` |
| `GET /projects/{project_id}/conversation-questions/{prompt_id}/answers` | `data.contains_brand` |
| `GET /projects/{project_id}/conversation-questions/export` | 新增“是否包含品牌”列 |

### Step 1：先写问题级响应失败测试

- [ ] 对话列表保留品牌导向问题，返回 `contains_brand=true`。
- [ ] 品牌导向问题的自然指标：
  - `visibility_rate`、`average_rank`、Top1/3/10、SOV 返回 `null`；
  - 不显示为 `0` 或 `1`；
  - `valid_answer_count`、情感、对话内容保持正常。
- [ ] 详情 `data.contains_brand` 从 Run 的 QueryTask 快照读取，`items[]` 不重复。
- [ ] 同一 Prompt 多平台 QueryTask 的快照若不一致，明确报错，不能任选第一条。
- [ ] 运行对话 API 测试，预期失败。

### Step 2：实现问题级快照映射

- [ ] 按 `run_id + prompt_id` 加载 QueryTask 快照并严格解析。
- [ ] 不使用当前 `Prompt.contains_brand` 代替 Run 快照。
- [ ] `_answer_inputs_from_answers()` 为每个 Answer 传入解析后的布尔值。
- [ ] 对单个品牌导向 Prompt，不调用全量回答计算自然品牌率；通过空自然样本得到 `null`。
- [ ] `ConversationQuestionRead` 增加 `contains_brand: bool`。

### Step 3：先写导出失败测试

- [ ] CSV 和 XLSX 均验证新增“是否包含品牌”表头。
- [ ] 值使用明确中文 `是` / `否`。
- [ ] 品牌导向问题的自然指标单元格为空；全量有效回答数和情感列保留。
- [ ] 运行导出测试，预期失败。

### Step 4：实现导出

- [ ] `export_conversation_questions_rows()` 复用列表聚合结果，不重新计算另一套口径。
- [ ] 保持现有列顺序稳定，在问题基本信息之后加入“是否包含品牌”。
- [ ] 不改变 CSV BOM、XLSX 样式、分页和筛选行为。

### Step 5：验证对话全路径

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_conversations_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_answer_export_api.py
```

- [ ] 预期：全部通过。

---

## Task 8：统一竞品分析与业务综合排名

**Files:**

- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`
- Modify: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`

### Step 1：先写快照与实时重算一致性失败测试

- [ ] 构造相同 Run 的自然回答和品牌导向回答。
- [ ] 分别调用：
  - 无时间筛选的 PlatformAnalysis 快照聚合；
  - 有时间筛选的 Answer 实时重算。
- [ ] 断言目标 KPI、Top1、平均排名、排名竞争力、SOV、品牌榜和配置品牌综合排名一致。
- [ ] 断言品牌导向回答不进入任一业务品牌榜分母。
- [ ] 运行相关测试，预期失败。

### Step 2：修正快照聚合

- [ ] `_aggregate_from_brand_metrics()` 只接受 `metric_scope=organic_brand` 的版本 2 数据。
- [ ] `_aggregate_from_top_competitors()` 不再使用
  `PlatformAnalysis.valid_answer_count` 作为 fallback denominator。
- [ ] 缺少版本 2 `brand_metrics` 或计数时，触发同组 Answer 重算；若任务快照也缺失则明确失败。
- [ ] 禁止旧快照和新快照混池。

### Step 3：修正 Answer 实时重算

- [ ] `_answer_input_from_row()` 严格读取 QueryTask 快照。
- [ ] `_load_answers()` 保持 `selectinload(Answer.task)`。
- [ ] 复用 `compute_brand_metrics_rows()` 和
  `filter_organic_brand_answers()`，不在服务层手写条件。

### Step 4：验证竞品接口结构不变

- [ ] `GET /competitor-analysis` 与
  `GET /competitor-analysis/global-rank-competitiveness` 不新增入参和字段。
- [ ] 只验证既有值改用自然样本池。
- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_competitor_analysis_api.py
```

- [ ] 预期：全部通过。

---

## Task 9：区分 Provider 原始排名与业务自然排名

**Files:**

- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py`
- Modify: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_analysis_regression.py`
- Modify: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`

**Scope contract:**

```python
class ProviderAnswerScope(StrEnum):
    ALL_VALID = "all_valid"
    ORGANIC_BRAND = "organic_brand"
```

### Step 1：先写 SQL 聚合作用域失败测试

- [ ] 构造两条有效模力指数 Answer：
  - 自然问题；
  - 品牌导向问题。
- [ ] 业务综合排名聚合断言 denominator 仅为自然回答。
- [ ] Provider 原始排名榜和原始排名诊断趋势断言仍包含两条回答。
- [ ] 验证 denominator 查询和排名直方图查询使用相同作用域。
- [ ] 运行 Provider 排名测试，预期失败。

### Step 2：为 Provider 聚合增加显式作用域

- [ ] `_valid_answer_scope_conditions()` 增加必填 `answer_scope`，调用方必须显式选择，避免默认值导致业务路径误用全量。
- [ ] `ORGANIC_BRAND` 增加数据库条件，语义等价于：

```text
QueryTask.request_json.contains_brand == false
```

- [ ] SQLite 和生产数据库的 JSON boolean 比较必须通过项目现有 SQLAlchemy 方言兼容测试；不使用字符串包含或 Python 侧全量加载替代 SQL 聚合。
- [ ] QueryTask 快照缺失不能落入 false 分支；业务聚合应先执行缺失快照校验并报错。

### Step 3：逐调用点标注作用域

- [ ] 主分析写入业务 `brand_comprehensive_rank`：
  `ORGANIC_BRAND`。
- [ ] 竞品分析业务全品牌综合排名：
  `ORGANIC_BRAND`。
- [ ] Dashboard 业务综合排名：
  `ORGANIC_BRAND`。
- [ ] `GET /provider-brand-rankings`：
  `ALL_VALID`。
- [ ] Provider 原始排名诊断趋势：
  `ALL_VALID`。
- [ ] 不允许调用方省略参数。

### Step 4：验证模力指数回归

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_provider_brand_rankings_api.py \
  backend/tests/geo_monitoring/test_molizhishu_analysis_regression.py
```

- [ ] 再运行竞品综合排名中涉及模力指数的专项测试。
- [ ] 预期：业务排名过滤、原始诊断不变。

---

## Task 10：更新报告自然样本说明与空模块语义

**Files:**

- Modify: `backend/app/geo_monitoring/reports/renderer.py`
- Modify: `backend/app/geo_monitoring/reports/template_builder.py`
- Modify: `backend/app/geo_monitoring/templates/report/report.md.j2`
- Modify: `backend/app/geo_monitoring/templates/report/structured_report.html.j2`
- Modify: `backend/tests/geo_monitoring/reports/test_renderer.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_kpis.py`
- Modify: `backend/tests/geo_monitoring/reports/test_template_builder.py`

### Step 1：先写报告失败测试

- [ ] 报告简介同时展示：
  - 全部有效回答数；
  - 自然品牌指标样本数；
  - 排除品牌导向回答数。
- [ ] 整体提及率通过各平台自然 numerator/denominator 池化。
- [ ] Prompt 热力图和高低表现卡不包含品牌导向 Prompt。
- [ ] 全部自然品牌指标为 null 时，不生成整体品牌 KPI、品牌榜、热力图等空模块。
- [ ] 引用、来源、情感模块仍可生成。
- [ ] 运行报告测试，预期失败。

### Step 2：实现报告上下文

- [ ] `build_report_context()` 从每个平台版本 2 `summary_json.metrics` 读取两个新增计数。
- [ ] 项目级自然样本数和排除数通过平台求和，禁止使用 Run 总任务数推导。
- [ ] Prompt 竞争力数据只读取分析阶段已过滤后持久化的行。
- [ ] 不在 renderer 中重新匹配 Prompt 文本。

### Step 3：实现模板和结构化文档

- [ ] 在报告简介添加两个样本说明字段。
- [ ] Markdown、HTML、PDF 共用 `ReportDocument` 数据，不为不同格式分别计算。
- [ ] 所有品牌模块的显示条件以自然指标是否有值为准。
- [ ] 不为 null 指标填 `0%`、`0 分` 或虚构建议。

### Step 4：验证三种报告路径

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/reports
```

- [ ] 预期：Markdown、结构化 HTML 和 PDF 上下文测试全部通过。

---

## Task 11：提供历史数据 dry-run 审计工具，不执行批量修复

**Files:**

- Create: `backend/scripts/audit_brand_directed_prompt_scope.py`
- Create: `backend/tests/geo_monitoring/test_brand_directed_prompt_scope_audit.py`
- Modify: `docs/采集任务生命周期说明.md`

**Command contract:**

```bash
backend/.venv/bin/python backend/scripts/audit_brand_directed_prompt_scope.py \
  --project-id 1 \
  --output /absolute/path/brand-scope-audit.json
```

### Step 1：先写 dry-run 测试

- [ ] 使用临时 SQLite fixture，构造：
  - 当前 Prompt 值与新匹配值一致；
  - 当前 Prompt 值需要从 false 改 true；
  - QueryTask 快照缺失；
  - QueryTask 快照与 Prompt 历史值不一致。
- [ ] 断言输出逐项包含：

```text
project_id
prompt_id
prompt_text
old_prompt_contains_brand
new_prompt_contains_brand
matched_terms
affected_run_ids
query_task_count
missing_snapshot_count
changed_snapshot_count
```

- [ ] 断言脚本不执行 UPDATE、不入队分析、不生成报告。
- [ ] 运行测试，预期失败。

### Step 2：实现只读审计脚本

- [ ] 使用 `DATABASE_URL` 和项目现有 Session 工厂，不硬编码数据库地址。
- [ ] 复用 `match_brand_text()`。
- [ ] 输出 UTF-8 JSON；同一输入排序稳定，便于审核 diff。
- [ ] 明确记录历史修复使用“当前启用别名”，使别名历史漂移风险可见。
- [ ] 不提供隐式 apply 或自动修复行为。

### Step 3：验证只读性

- [ ] 运行：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/test_brand_directed_prompt_scope_audit.py
```

- [ ] 对测试库执行脚本前后比较 Prompt、QueryTask、PlatformAnalysis、
  MetricSnapshot 行内容，断言完全一致。

### Step 4：定义后续高风险操作边界

- [ ] 在生命周期文档明确：实际更新 Prompt、QueryTask、重跑分析和重建报告不属于本次普通实施。
- [ ] 后续只有在用户审阅 dry-run 清单并明确确认后，才单独制定 apply/backfill 计划。
- [ ] 不在本计划执行阶段运行生产或真实业务库的审计命令。

---

## Task 12：同步 change-note、总 API 文档与契约版本

**Files:**

- Create: `docs/change-notes/brand-directed-prompt-metric-filter.md`
- Modify: `docs/API接口文档.md`
- Modify: `docs/采集任务生命周期说明.md`
- Modify: `docs/superpowers/specs/2026-07-27-brand-directed-prompt-metric-filter-design.md`（仅当实现事实与已确认设计存在经用户确认的偏差）

### Step 1：编写 change-note

- [ ] 明确发布日期：`2026-07-27`。
- [ ] 明确计算版本：`calculation_version=2`。
- [ ] 明确自然指标作用域：`metric_scope=organic_brand`。
- [ ] 列出全部接口的入参/出参变化：
  - 监测设置；
  - Prompt 创建/更新；
  - Run analysis；
  - Dashboard/Overview；
  - 对话列表/详情/导出；
  - 趋势、竞品和全局排名的行为变化；
  - Provider 原始接口不变。
- [ ] 记录无数据库 migration。
- [ ] 记录前端影响：只读标记、自然指标 null 展示、两个分母计数。
- [ ] 记录历史数据不能与版本 2 混合比较。

### Step 2：更新总 API 文档

- [ ] 监测设置章节增加 `ai_questions[].contains_brand`，注明只读。
- [ ] Prompt 入参表删除 `contains_brand`，出参保留。
- [ ] `GET /runs/{run_id}/analysis` 增加两个计数。
- [ ] Dashboard/Overview 增加两个计数及恒等式。
- [ ] 对话列表/详情/导出增加问题级标志和 null 语义。
- [ ] 趋势章节注明只比较相同 PromptSet、计算版本和作用域。
- [ ] 竞品/综合排名章节注明自然样本池。
- [ ] Provider 原始排名章节明确它仍为全量原始数据，不代表自然品牌指标。
- [ ] 报告章节增加自然样本说明和模块省略规则。

### Step 3：更新生命周期

- [ ] 在 Run 创建章节说明 `Prompt.contains_brand` 冻结到
  `QueryTask.request_json.contains_brand`。
- [ ] 在分析章节说明严格读取、双样本池和缺失历史快照错误。
- [ ] 在历史修复章节链接 dry-run 工具，并标明实际更新需单独确认。

### Step 4：文档验证

- [ ] 执行：

```bash
rg -n "brand_metric_answer_count|excluded_brand_answer_count|calculation_version|organic_brand|contains_brand" \
  docs/API接口文档.md \
  docs/采集任务生命周期说明.md \
  docs/change-notes/brand-directed-prompt-metric-filter.md
git diff --check
```

- [ ] 检查发布日期、字段名和接口路径完全一致。
- [ ] 检查文档没有声称新增任何请求开关或 `brand_metric_eligible`。

---

## Task 13：专项回归、全量回归与最终审计

**Files:**

- Verify only; no planned source changes.

### Step 1：运行快速专项回归

- [ ] 按改动模块依次执行，每条命令超时不超过 60 秒：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/services/test_brand_matcher.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/analysis
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_monitor_setup.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_prompts.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_analysis_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_dashboard_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_conversations_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_competitor_analysis_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_provider_brand_rankings_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/reports
```

- [ ] 任一失败必须定位根因后回到所属任务修复；不得增加静默 fallback 绕过。

### Step 2：运行 geo_monitoring 完整回归

- [ ] 执行：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring
```

- [ ] 若完整测试超过 60 秒，按目录拆分运行并记录每段结果，不通过增加 pytest 超时上限规避项目约束。

### Step 3：静态与工作树审计

- [ ] 执行：

```bash
git diff --check
git status --short
git diff --stat
rg -n "contains_brand.*=.*brand_name in|bool\\(.*contains_brand|brand_metric_eligible" \
  backend/app backend/tests docs
```

- [ ] 预期：
  - 不再存在旧的标准名大小写敏感子串判定；
  - 不存在 `bool()` 宽松解析快照；
  - 不存在已移除的 `brand_metric_eligible`；
  - 用户未跟踪文件仍保持未修改、未暂存。

### Step 4：CodeGraph

- [ ] 当前仓库没有 `.codegraph/` 时按项目规则记录“跳过”。
- [ ] 若实施期间仓库出现 `.codegraph/`，执行：

```bash
codegraph status
codegraph sync
codegraph status
```

### Step 5：最终契约验收

- [ ] 用一个混合 Run 核对：

```text
all_valid_answers = 5
organic_brand_answers = 3
excluded_brand_answers = 2
```

- [ ] 验证所有接口和报告中：
  - `valid_answer_count=5`；
  - `brand_metric_answer_count=3`；
  - `excluded_brand_answer_count=2`；
  - 品牌率 denominator=3；
  - 引用、情感、推荐 denominator=5；
  - 对话仍显示全部 5 条；
  - Provider 原始接口仍显示全部原始有效排名；
  - 业务综合排名只使用 3 条自然回答；
  - 趋势不混入版本 1。

- [ ] 未经用户明确确认，不执行历史批量更新、Git commit、push、部署或生产 API 调用。

## Final Self-Review Checklist

- [ ] 设计文档中的所有已确认决策均映射到至少一个实现任务和一个测试。
- [ ] 所有新增字段都标明具体接口层级，且均为出参。
- [ ] 没有新增数据库 migration。
- [ ] 没有把 `Prompt.contains_brand` 当作既有 Run 的运行期事实。
- [ ] 没有修改 `filter_valid_answers()` 的含义。
- [ ] 所有自然品牌派生指标使用同一个 `organic_brand_answers` 样本池。
- [ ] 全量指标没有被品牌问题过滤连带影响。
- [ ] 空自然样本没有 fallback。
- [ ] Provider 原始与业务指标作用域明确分离。
- [ ] 历史修复仅提供只读 dry-run，实际写库保留为单独确认事项。
- [ ] API 文档、change-note、生命周期、测试和代码中的字段名完全一致。

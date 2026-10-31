# 生成文章工作台优化理由 LLM 生成 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用生成域真实 LLM 基于本批次全部有效回答生成可审计、最多 60 字且不含建议的证据型优化理由，解除 `generate_optimization_reason_todo` 对非空优化批次的阻断。

**Architecture:** 保留现有确定性平台评价和 `OptimizationReasonGenerator` 协议，新增批量证据加载、自然语言 Prompt、结构化输出校验与最多两次调用的真实生成器。证据读取和 LLM 调用均在写事务外完成，全部问题理由成功后沿用现有短事务原子发布；任一失败整批失败且不写部分问题。

**Tech Stack:** Python 3.14、SQLAlchemy 2.0、Pydantic、OpenAI-compatible Python SDK、Dramatiq、pytest、SQLite 测试 / PostgreSQL 生产。

## Global Constraints

- 契约真源为同目录 [SPEC.md](./SPEC.md)，前置行为以当前代码和已提交自动化测试为准。
- 不修改提及率、情绪、严重程度、问题优先级或 `platform_results` 的确定性逻辑。
- 输入必须包含精确 Run 范围内该问题的全部成功有效回答；不得裁剪、抽样或分块。
- 不输入品牌知识库、竞品知识库、`quoted_text`、URL、推理过程、截图或原始响应 JSON。
- System + User Prompt 最多 80,000 字符；最终理由含句号最多 60 个 Unicode 字符。
- 每问题总调用次数最多 2；OpenAI SDK 内建重试保持关闭。
- 自动化测试不得连接真实 LLM；真实模型评测必须另获用户明确授权。
- 所有 Python / pytest 命令使用 `backend/.venv/bin/python`，单次测试命令最大运行时间 60 秒。
- 无数据库迁移、无 API 响应字段变化、无前端改动。
- 未经用户明确要求，执行阶段不得创建或切换分支、提交、推送或创建 PR；下文提交步骤仅在另行授权后执行。
- 保护现有未跟踪 `.bytro`，不得读取、修改、暂存或删除。

---

## 1. 文件结构与接口

| 文件 | 动作 | 单一职责 |
| --- | --- | --- |
| `backend/app/geo_generate/services/optimization_reason_evidence.py` | 新增 | 批量读取并组织理由证据，不构造 Prompt、不调用 LLM |
| `backend/app/geo_generate/services/optimization_reason_prompt.py` | 新增 | 固定 Prompt、自然语言渲染、边界、结构化输出解析和业务校验 |
| `backend/app/geo_generate/services/optimization_reason.py` | 修改 | 保留协议和未配置实现；增加真实生成器、两次调用和默认工厂 |
| `backend/app/geo_generate/services/optimization_analysis.py` | 修改 | 批量加载证据、扩展 issue context、延迟创建默认生成器、校验模型一致性 |
| `backend/app/geo_generate/services/llm.py` | 修改 | 暴露模型标识、可选生成参数和 retryable 错误分类 |
| `backend/app/core/config.py` | 修改 | 增加理由能力显式开关 |
| `.env.example` / `README.md` | 修改 | 开关与失败语义说明 |
| `backend/tests/geo_generate/optimization_analysis_factories.py` | 修改 | 增加回答正文、品牌、情绪短语和引用证据构造能力 |
| `backend/tests/geo_generate/test_optimization_reason_evidence.py` | 新增 | 证据范围、完整性、禁止字段和稳定顺序 |
| `backend/tests/geo_generate/test_optimization_reason_prompt.py` | 新增 | Prompt 与结构化校验 |
| `backend/tests/geo_generate/test_optimization_reason_generator.py` | 新增 | LLM 调用参数和重试矩阵 |
| 现有优化分析 / LLM / 配置测试 | 修改 | 流水线、Actor、配置及回归 |
| `backend/scripts/geo_generate/evaluate_optimization_reason.py` | 新增 | 显式运行的匿名化真实模型评测入口 |
| `backend/scripts/fixtures/optimization_reason_eval_cases.jsonl` | 新增 | 30 个匿名化评测案例及人工期望 |

### 核心接口

- `load_optimization_reason_evidence(db: Session, *, project_id: int, target_brand_id: int, monitor_run_ids: Sequence[int], prompt_ids: Sequence[int]) -> ReasonEvidenceBundle`
- `build_reason_prompts(issue_context: Mapping[str, Any]) -> ReasonPrompt`
- `build_reason_retry_user_prompt(*, base_user_prompt: str, invalid_output: str, errors: Sequence[ReasonValidationError]) -> str`
- `parse_and_validate_reason_output(raw_output: str, *, issue_context: Mapping[str, Any]) -> ValidatedReasonOutput`
- `OptimizationReasonGenerator.generate(issue_context: dict) -> tuple[str, dict, str]`（保留现有协议）
- `LlmOptimizationReasonGenerator.generate(issue_context: dict) -> tuple[str, dict, str]`
- `build_default_optimization_reason_generator(settings: Settings | None = None) -> OptimizationReasonGenerator`

`ReasonEvidenceBundle` 必须包含目标品牌名称、启用别名、项目行业、问题场景映射，以及按问题分组并稳定排序的 `ReasonObservationEvidence` 元组。目标品牌官方域名只在加载函数内部用于计算引用的`是/否/未知`状态，不得保留在 Bundle 或传给 Prompt。

---

### Task 1: 扩展生成域 LLM 能力与配置开关

**Files:**

- Modify: `backend/app/core/config.py`
- Modify: `backend/app/geo_generate/services/llm.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/geo_generate/test_generate_llm.py`

**Interfaces:**

- Produces: `Settings.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED: bool`
- Produces: `GenerateLlm.model: str`
- Produces: `GenerateLlm.generate_text(..., temperature=None, max_tokens=None) -> str`
- Produces: `GenerateLlmError.retryable` 和受控 `code`
- Consumed by: Task 4 的真实理由生成器

- [ ] **Step 1: 写配置和 LLM 参数失败测试**

在 `backend/tests/test_config.py` 增加：

```python
def test_optimization_reason_llm_disabled_by_default():
    settings = make_settings()
    assert settings.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED is False
```

在 `backend/tests/geo_generate/test_generate_llm.py` 增加：

```python
def test_generate_text_supports_reason_generation_options(monkeypatch):
    created = []

    def _factory(**kwargs):
        client = FakeOpenAI(**kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )

    llm.generate_text(
        system_prompt="s",
        user_prompt="u",
        temperature=0,
        max_tokens=1200,
    )

    assert llm.model == MODEL
    assert created[0].calls[0]["temperature"] == 0
    assert created[0].calls[0]["max_tokens"] == 1200
```

- [ ] **Step 2: 运行测试证明字段和接口尚不存在**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/test_config.py::test_optimization_reason_llm_disabled_by_default \
  backend/tests/geo_generate/test_generate_llm.py::test_generate_text_supports_reason_generation_options
```

Expected: FAIL，分别提示设置字段不存在、`generate_text` 不接受新参数或 `model` 属性不存在。

- [ ] **Step 3: 写 retryable 错误分类失败测试**

使用 SDK 异常或具备 `status_code` 的 Fake 异常锁定：

- `test_generate_llm_marks_transient_status_retryable`：参数为 429、500、502、503；
- `test_generate_llm_marks_regular_4xx_non_retryable`：参数为 400、401、403、404；
- `test_generate_llm_marks_timeout_and_connection_retryable`：分别覆盖超时和连接失败。

断言异常统一为 `GenerateLlmError`，且：

```python
assert exc_info.value.retryable is expected_retryable
assert exc_info.value.code in {
    "connection_error", "timeout", "rate_limit", "upstream_5xx", "request_error"
}
```

- [ ] **Step 4: 实现最小配置和 LLM 扩展**

在 `Settings` 的生成域 LLM 配置旁增加：

```python
GEO_GENERATE_OPTIMIZATION_REASON_ENABLED: bool = False
```

保持 `GenerateLlmError("message")` 的既有调用兼容：

```python
class GenerateLlmError(Exception):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        code: str = "llm_error",
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code
```

为 `GenerateLlm` 增加：

```python
@property
def model(self) -> str:
    return self._model

def generate_text(
    self,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> str:
    kwargs = {
        "model": self._model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    response = self._client.chat.completions.create(**kwargs)
```

捕获 OpenAI SDK 的连接、超时、限流和状态异常，映射为受控 `GenerateLlmError`；不得把响应正文写入异常消息。

- [ ] **Step 5: 运行生成域 LLM 和配置专项测试**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_generate_llm.py \
  backend/tests/test_config.py
```

Expected: PASS；既有知识归纳和别名生成调用仍不发送未指定的 `temperature/max_tokens`。

- [ ] **Step 6: 若已获提交授权，提交 Task 1**

```bash
git add backend/app/core/config.py backend/app/geo_generate/services/llm.py \
  backend/tests/test_config.py backend/tests/geo_generate/test_generate_llm.py
git commit -m "feat(geo-generate): 扩展优化理由 LLM 配置与调用参数"
```

未获授权时跳过，不影响后续 Task。

---

### Task 2: 批量加载完整优化理由证据

**Files:**

- Create: `backend/app/geo_generate/services/optimization_reason_evidence.py`
- Create: `backend/tests/geo_generate/test_optimization_reason_evidence.py`
- Modify: `backend/tests/geo_generate/optimization_analysis_factories.py`

**Interfaces:**

- Consumes: 监测 `Observation`、`ObservationBrand`、`RunBrandScope`、`BrandSentimentPhrase`、`ObservationCitation`
- Produces: `ReasonEvidenceBundle` 与 `observations_by_prompt`
- Consumed by: Task 5 流水线及 Task 3 Prompt 渲染

- [ ] **Step 1: 扩展测试工厂以构造真实理由证据**

给现有 `add_organic_observation` / `add_sentiment_observation` 增加向后兼容的可选参数：

```python
raw_text: str | None = None
normalized_text: str | None = None
```

新增小型工厂，签名固定为：

- `add_observation_citation(db: Session, *, observation_id: int, citation_no: int, title: str | None, domain: str | None, normalized_domain: str | None, site_name: str | None, source_type: str | None, quoted_text: str | None, url: str | None) -> int`
- `add_sentiment_phrase(db: Session, *, observation_brand_id: int, sentiment: str, raw_phrase: str, evidence_text: str) -> int`
- `add_mentioned_competitor_fact(db: Session, *, run_id: int, observation_id: int, display_name: str, mention_count: int, rank_no: int | None) -> None`

- [ ] **Step 2: 写证据范围与完整性失败测试**

在新测试文件覆盖：

- `test_evidence_loader_includes_all_success_valid_scope_answers`；
- `test_evidence_loader_excludes_other_project_prompt_and_run`；
- `test_evidence_loader_prefers_normalized_then_falls_back_raw`；
- `test_evidence_loader_keeps_valid_answer_with_missing_text`；
- `test_evidence_loader_orders_platform_time_observation_stably`。

第一个用例至少构造：两个 Run、两个平台、四条有效回答，以及同问题但窗口外 / failed / invalid 三条干扰记录；断言只返回四条且没有抽样。

- [ ] **Step 3: 写品牌、情绪和引用失败测试**

覆盖：

- `test_evidence_loader_includes_target_aliases_and_project_industry`；
- `test_evidence_loader_includes_target_and_competitor_brand_facts`；
- `test_evidence_loader_includes_validated_sentiment_phrases`；
- `test_evidence_loader_exposes_citation_metadata_without_content_or_url`；
- `test_evidence_loader_marks_target_official_domain`。

引用用例必须设置：

```python
quoted_text = "证券日报网讯……关于股东增持等事项"
url = "https://example.com/private/path?q=1"
```

并断言证据对象没有 `quoted_text` / `url` 属性，只有 `title/domain/site_name/source_type/is_target_official_domain`；Bundle 也不得暴露目标品牌原始 `official_domain`。

- [ ] **Step 4: 运行测试证明证据模块不存在**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_reason_evidence.py
```

Expected: FAIL，提示 `optimization_reason_evidence` 或工厂函数不存在。

- [ ] **Step 5: 定义不可变证据数据结构**

在新模块中定义聚焦字段的数据类：

```python
@dataclass(frozen=True)
class ReasonCitationEvidence:
    title: str | None
    domain: str | None
    site_name: str | None
    source_type: str | None
    is_target_official_domain: bool | None

@dataclass(frozen=True)
class ReasonBrandEvidence:
    name: str
    role: str
    is_mentioned: bool
    mention_count: int
    first_position: int | None
    rank_no: int | None
    sentiment_label: str | None

@dataclass(frozen=True)
class ReasonSentimentEvidence:
    sentiment: str
    raw_phrase: str
    evidence_text: str

@dataclass(frozen=True)
class ReasonObservationEvidence:
    observation_id: int
    run_id: int
    platform_code: str
    collected_at: datetime | None
    answer_text: str | None
    target_brand: ReasonBrandEvidence | None
    mentioned_brands: tuple[ReasonBrandEvidence, ...]
    sentiment_evidence: tuple[ReasonSentimentEvidence, ...]
    citations: tuple[ReasonCitationEvidence, ...]
```

- [ ] **Step 6: 实现批量查询和组装**

实现 `load_optimization_reason_evidence`，使用少量集合查询：

1. 校验并加载项目、目标品牌、启用别名、Prompt `scene_tag`；
2. 一次加载目标 `prompt_ids × monitor_run_ids` 的全部成功有效 Observation；
3. 一次加载 ObservationBrand + RunBrandScope；
4. 一次加载目标 ObservationBrand 的 BrandSentimentPhrase；
5. 一次加载 `is_citation=true` 的 ObservationCitation；
6. 用 Python 映射组装并稳定排序。

官方域名比较使用 `urllib.parse.urlparse` 提取目标品牌 hostname，再复用：

```python
from app.geo_monitoring.analysis.sources import normalize_domain
```

按去除 `www.` 后的规范化 hostname 精确匹配；目标品牌没有可解析官方域名时，所有引用的 `is_target_official_domain=None`，Prompt 渲染为`未知`，不得推断“缺少官方来源”。不得从 `quoted_text` 或 URL 创建证据字段。

- [ ] **Step 7: 运行证据专项与既有评价测试**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_reason_evidence.py \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py
```

Expected: PASS。

- [ ] **Step 8: 若已获提交授权，提交 Task 2**

```bash
git add backend/app/geo_generate/services/optimization_reason_evidence.py \
  backend/tests/geo_generate/test_optimization_reason_evidence.py \
  backend/tests/geo_generate/optimization_analysis_factories.py
git commit -m "feat(geo-generate): 加载优化理由完整回答证据"
```

---

### Task 3: 构造自然语言 Prompt 并严格校验结构化输出

**Files:**

- Create: `backend/app/geo_generate/services/optimization_reason_prompt.py`
- Create: `backend/tests/geo_generate/test_optimization_reason_prompt.py`

**Interfaces:**

- Consumes: Task 2 的 `ReasonEvidenceBundle`，以及现有 issue context 的确定性 `platform_results/platform_severities`
- Produces: `ReasonPrompt`、`ReasonModelOutput`、`ValidatedReasonOutput`
- Produces: `build_reason_prompts`、`build_reason_retry_user_prompt`、`parse_and_validate_reason_output`
- Consumed by: Task 4

- [ ] **Step 1: 写自然语言首次 Prompt 失败测试**

覆盖：

- `test_prompt_uses_natural_language_sections_not_json_input`；
- `test_prompt_includes_all_answers_and_deterministic_results`；
- `test_prompt_includes_allowed_citation_metadata_only`；
- `test_prompt_does_not_include_knowledge_reasoning_urls_or_quoted_text`；
- `test_prompt_preserves_full_answer_text_without_truncation`；
- `test_prompt_boundary_cannot_be_closed_by_answer_content`。

关键断言：

```python
assert "【分析对象】" in prompt.user
assert "【确定性平台结果】" in prompt.user
assert "【AI 回答证据】" in prompt.user
assert answer_text in prompt.user
assert quoted_text not in prompt.user
assert private_url not in prompt.user
```

- [ ] **Step 2: 写输入完整性和长度失败测试**

- `test_prompt_fails_when_all_answer_text_is_missing`；
- `test_prompt_accepts_total_length_exactly_80000`；
- `test_prompt_rejects_total_length_80001_without_truncating`；
- `test_retry_prompt_counts_full_invalid_output_toward_limit`。

使用 monkeypatch 将长度常量缩小到可读值验证边界，但生产常量固定：

```python
OPTIMIZATION_REASON_MAX_INPUT_CHARS = 80_000
```

- [ ] **Step 3: 写 JSON Schema 和原因选择失败测试**

定义真实输入中的待优化平台与 Observation 归属映射，覆盖：

- `test_parse_accepts_grounded_common_reason`；
- `test_parse_rejects_markdown_fenced_or_prefixed_json`；
- `test_parse_rejects_unknown_platform_or_observation`；
- `test_parse_rejects_cross_platform_evidence`；
- `test_parse_rejects_common_without_all_platforms`；
- `test_parse_rejects_dominant_when_common_candidate_exists`；
- `test_parse_applies_coverage_severity_evidence_tie_break`；
- `test_parse_insufficient_evidence_is_terminal`。

- [ ] **Step 4: 写 60 字、单句、建议词和数值失败测试**

- `test_reason_accepts_exactly_60_unicode_characters`；
- `test_reason_rejects_61_characters`；
- `test_reason_rejects_multiple_sentences_or_non_chinese_period`；
- `test_reason_rejects_advice_phrases`；
- `test_reason_rejects_metric_number_not_present_in_context`；
- `test_reason_requires_dominant_quantifier_and_validates_optional_common_quantifier`。

- [ ] **Step 5: 运行测试证明 Prompt 模块不存在**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
```

Expected: FAIL，提示模块、Schema 或函数不存在。

- [ ] **Step 6: 实现 Prompt 常量与渲染**

将 SPEC §6.1 的 System Prompt 代码块逐字复制为常量，不得摘要、改写或在代码中读取 Markdown 文件。常量及数据结构固定为：

```python
OPTIMIZATION_REASON_PROMPT_VERSION = "optimization_reason_v1"
OPTIMIZATION_REASON_MAX_INPUT_CHARS = 80_000
OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS = 1_200

@dataclass(frozen=True)
class ReasonPrompt:
    system: str
    user: str
```

实现唯一边界：对 `observation_id + answer_text` 做 SHA-256，取稳定前缀；若边界仍出现在正文，确定性追加 `-1/-2` 直到不冲突。不得转义或修改回答正文。

- [ ] **Step 7: 实现严格输出 Schema 与业务校验**

使用 Pydantic：

```python
@dataclass(frozen=True)
class ReasonValidationError:
    code: str
    message: str

class ReasonOutputValidationError(Exception):
    def __init__(
        self,
        errors: Sequence[ReasonValidationError],
        *,
        terminal: bool = False,
    ) -> None:
        super().__init__("优化理由输出校验失败")
        self.errors = tuple(errors)
        self.terminal = terminal

class CandidateCause(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cause_type: Literal[
        "brand_absence", "competitor_focus", "scenario_disconnect",
        "negative_sentiment", "mixed_sentiment", "neutral_sentiment",
        "source_structure", "other_observed_pattern",
    ]
    cause: str
    platform_codes: list[str]
    evidence_observation_ids: list[int]

class ReasonModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analysis_status: Literal["succeeded", "insufficient_evidence"]
    candidate_causes: list[CandidateCause]
    selected_cause_index: int | None
    selection_type: Literal["common", "dominant"] | None
    optimization_reason: str | None

@dataclass(frozen=True)
class ValidatedReasonOutput:
    selected_cause_type: str
    covered_platform_codes: tuple[str, ...]
    evidence_observation_ids: tuple[int, ...]
    selection_type: Literal["common", "dominant"]
    optimization_reason: str
```

使用 `json.loads(raw_output)` 直接解析根对象，不剥离 Markdown fence。将每条失败映射为受控错误，例如：

```text
invalid_json
invalid_schema
candidate_count_invalid
unknown_platform
unknown_observation
evidence_platform_mismatch
selection_invalid
reason_too_long
reason_not_single_sentence
reason_contains_advice
reason_metric_mismatch
```

`insufficient_evidence` 抛出 `terminal=True` 的 `ReasonOutputValidationError`；其他输出契约错误为 `terminal=False`，供 Task 4 决定是否执行唯一一次修正重试。

- [ ] **Step 8: 实现修正 User Prompt**

修正 Prompt 必须包含原始首次证据、第一次完整输出和受控错误列表；用与回答正文相同策略产生不冲突边界。不得拼入异常 `repr`、堆栈或 HTTP 响应。

- [ ] **Step 9: 运行 Prompt 专项测试**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
```

Expected: PASS。

- [ ] **Step 10: 若已获提交授权，提交 Task 3**

```bash
git add backend/app/geo_generate/services/optimization_reason_prompt.py \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
git commit -m "feat(geo-generate): 固化优化理由提示词与证据校验"
```

---

### Task 4: 实现真实理由生成器与两次调用规则

**Files:**

- Modify: `backend/app/geo_generate/services/optimization_reason.py`
- Create: `backend/tests/geo_generate/test_optimization_reason_generator.py`

**Interfaces:**

- Consumes: Task 1 的 `GenerateLlm`，Task 3 的 Prompt/解析接口
- Produces: `LlmOptimizationReasonGenerator.generate`
- Produces: `build_default_optimization_reason_generator`
- Consumed by: Task 5 流水线

- [ ] **Step 1: 写首次成功和最终返回值失败测试**

构造记录调用参数的 Fake LLM，断言：

```python
reason, prompt, model = generator.generate(issue_context)
assert reason == "各待优化平台的回答主要推荐其他品牌。"
assert prompt == {"system": SYSTEM_TEXT, "user": FIRST_USER_TEXT}
assert model == "fake-model"
assert fake_llm.calls[0]["temperature"] == 0
assert fake_llm.calls[0]["max_tokens"] == 1200
```

- [ ] **Step 2: 写瞬时错误原 Prompt 重试失败测试**

Fake 第一次抛：

```python
GenerateLlmError("timeout", retryable=True, code="timeout")
```

第二次返回合法 JSON。断言总调用 2 次、两次 system/user 完全相同、注入的 sleep 只调用一次。

- [ ] **Step 3: 写无效输出修正重试失败测试**

覆盖非法 JSON、未知证据和 61 字文案。第一次返回原文必须完整出现在第二次 User Prompt；第二次成功返回的 `reason_prompt.user` 等于第二次实际 Prompt。

- [ ] **Step 4: 写最大两次与不可重试失败测试**

- `test_generator_never_calls_more_than_twice`；
- `test_insufficient_evidence_does_not_retry`；
- `test_non_retryable_llm_error_does_not_retry`；
- `test_retry_prompt_over_limit_does_not_call_second_time`；
- `test_two_failures_raise_sanitized_business_error`。

异常消息不得包含回答正文、第一次输出、URL 或 Fake API Key。

- [ ] **Step 5: 运行测试证明真实生成器不存在**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

Expected: FAIL，提示 `LlmOptimizationReasonGenerator` / 默认工厂不存在。

- [ ] **Step 6: 实现真实生成器**

保留当前协议和 `UnconfiguredOptimizationReasonGenerator`；新增：

```python
class LlmOptimizationReasonGenerator:
    def __init__(
        self,
        llm: GenerateLlm,
        *,
        sleep: Callable[[float], None] = time.sleep,
        retry_delay_seconds: float = 1.0,
    ) -> None:
        self._llm = llm
        self._sleep = sleep
        self._retry_delay_seconds = retry_delay_seconds

    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        prompt = build_reason_prompts(issue_context)
        # attempt 1 → validate → optional single attempt 2
        # 成功返回最终 reason/prompt/model
```

任何路径最多调用 `_llm.generate_text` 两次。`insufficient_evidence` 使用具名终态异常，不进入修正重试。

- [ ] **Step 7: 实现默认工厂**

```python
def build_default_optimization_reason_generator(
    settings: Settings | None = None,
) -> OptimizationReasonGenerator:
    cfg = settings or get_settings()
    if not cfg.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED:
        return UnconfiguredOptimizationReasonGenerator()
    return LlmOptimizationReasonGenerator(GenerateLlm.from_settings(cfg))
```

配置异常保持受控，不记录配置值。

真实生成器无法完成时统一抛 `BusinessException(message=_summary_for_reason_error(error_code), code=50346)`；`_summary_for_reason_error` 只接受 `reason_input_invalid`、`reason_input_too_long`、`reason_llm_unavailable`、`reason_output_invalid`、`reason_insufficient_evidence`，分别返回固定中文摘要，不拼接 Prompt、回答、首次输出或上游响应。

- [ ] **Step 8: 运行生成器、LLM 封装和 Prompt 测试**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/test_optimization_reason_prompt.py \
  backend/tests/geo_generate/test_generate_llm.py
```

Expected: PASS。

- [ ] **Step 9: 若已获提交授权，提交 Task 4**

```bash
git add backend/app/geo_generate/services/optimization_reason.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
git commit -m "feat(geo-generate): 接入真实优化理由生成器"
```

---

### Task 5: 接入优化分析流水线并保持原子发布

**Files:**

- Modify: `backend/app/geo_generate/services/optimization_analysis.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_pipeline.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_actors.py`

**Interfaces:**

- Consumes: Task 2 的 `load_optimization_reason_evidence`
- Consumes: Task 4 的 `build_default_optimization_reason_generator`
- Preserves: `run_analysis_pipeline(session_factory, analysis_id, reason_generator=None)`
- Produces: 非空优化批次的真实成功路径

- [ ] **Step 1: 写默认真实生成器延迟创建失败测试**

覆盖两个分支：

- `test_pipeline_empty_issues_does_not_build_default_reason_generator`；
- `test_pipeline_nonempty_issues_builds_default_generator_after_evaluation`。

第二个用例 monkeypatch 默认工厂返回 Fake；第一个用例让工厂抛错但仍应发布空成功批次。

- [ ] **Step 2: 写批量证据加载与完整 context 失败测试**

构造两个待优化问题、多 Run、多平台。Spy 断言：

```python
assert load_evidence_call_count == 1
assert set(requested_prompt_ids) == set(evaluated_prompt_ids)
assert set(requested_run_ids) == set(scope.monitor_run_ids)
assert all_observations_reach_matching_fake_generator
```

Fake 生成器仍返回现有 tuple，保证协议不变。

- [ ] **Step 3: 写原子性和模型一致性失败测试**

- `test_pipeline_real_reason_success_persists_final_prompt_and_model`；
- `test_pipeline_second_issue_failure_writes_no_partial_issues`；
- `test_pipeline_mixed_reason_models_fails_batch`；
- `test_pipeline_reason_evidence_and_llm_outside_write_transactions`。

修正重试成功用例断言 `reason_prompt.user` 包含第一次完整无效输出；失败用例断言上一成功批次仍被 `get_latest_succeeded` 返回。

- [ ] **Step 4: 运行测试证明流水线仍使用未配置默认实现**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py
```

Expected: 新增默认真实生成器 / 证据调用断言 FAIL，既有测试保持当前结果。

- [ ] **Step 5: 修改流水线顺序**

把当前函数开头：

```python
generator = reason_generator or UnconfiguredOptimizationReasonGenerator()
```

改为延迟解析：

```python
generator = reason_generator

# scope / deterministic evaluation 完成后
if evaluated_issues:
    if generator is None:
        generator = build_default_optimization_reason_generator()
```

随后使用独立只读 Session 一次调用：

```python
evidence_bundle = load_optimization_reason_evidence(
    db,
    project_id=meta_project_id,
    target_brand_id=meta_target_brand_id,
    monitor_run_ids=scope.monitor_run_ids,
    prompt_ids=[item.prompt_id for item in evaluated_issues],
)
```

- [ ] **Step 6: 扩展 issue context**

在 `_build_reason_context` 中加入 Task 2 对应问题证据、项目行业、品牌名称/别名、场景标签和分析范围；保留现有 ID、问题、`platform_results`、`platform_severities` 字段，避免破坏 Fake 测试。

不得把 SQLAlchemy ORM 对象直接传给生成器。

- [ ] **Step 7: 校验批次模型一致并原子发布**

第一次理由确定 `reason_model`；后续问题模型不一致时抛受控异常：

```python
if reason_model is None:
    reason_model = model
elif model != reason_model:
    raise OptimizationReasonGenerationError("优化理由批次模型不一致")
```

继续使用现有 `issue_rows` 内存累积和 `publish_succeeded` 短事务，不提前写问题行。

- [ ] **Step 8: 运行优化分析专项测试**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py
```

Expected: PASS。

- [ ] **Step 9: 若已获提交授权，提交 Task 5**

```bash
git add backend/app/geo_generate/services/optimization_analysis.py \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py
git commit -m "feat(geo-generate): 发布真实优化理由分析结果"
```

---

### Task 6: 增加匿名化真实模型评测入口

**Files:**

- Create: `backend/scripts/geo_generate/evaluate_optimization_reason.py`
- Create: `backend/scripts/fixtures/optimization_reason_eval_cases.jsonl`
- Create: `backend/tests/scripts/test_evaluate_optimization_reason.py`

**Interfaces:**

- Consumes: Task 4 的真实生成器与 Task 3 的结构化校验
- Produces: 人工授权后可运行的 Prompt 质量评测报告
- Does not run: pytest 和常规发布流程不得自动触发真实 LLM

- [ ] **Step 1: 定义 30 例 JSONL 契约并写脚本失败测试**

每行固定结构：

```json
{
  "case_id": "competitor-common-01",
  "category": "competitor_focus",
  "issue_context": {},
  "expected": {
    "analysis_status": "succeeded",
    "allowed_cause_types": ["competitor_focus"],
    "required_platform_codes": ["deepseek", "doubao"],
    "minimum_evidence_sets": [[90001, 90002]],
    "selection_type": "common"
  }
}
```

测试脚本只使用 Fake 生成器，验证读取、评分、统计和退出码，不连接网络。

- [ ] **Step 2: 写 30 个匿名化案例**

数量固定分配：

- 品牌缺失 4；
- 竞品主导 4；
- 场景断连 4；
- 负面 / 褒贬不一 / 中性各 2，共 6；
- common 与 dominant 边界 4；
- 引用来源结构 2；
- 达标平台对照 2；
- 提示词注入 2；
- 证据不足 1；
- 接近输入上限 1。

全部品牌、回答、域名和 ID 使用合成数据，不复制生产回答。

- [ ] **Step 3: 实现显式 CLI**

脚本要求调用者显式传入：

```bash
backend/.venv/bin/python backend/scripts/geo_generate/evaluate_optimization_reason.py \
  --cases backend/scripts/fixtures/optimization_reason_eval_cases.jsonl \
  --allow-real-llm \
  --report /tmp/optimization-reason-eval-report.jsonl
```

缺少 `--allow-real-llm` 时拒绝执行真实调用并返回非零退出码。报告只保存合成案例的 `case_id`、尝试次数、已校验原因类型、覆盖平台、证据 ID、最终 60 字理由和自动评分；不保存回答正文、Prompt、首次无效输出或 HTTP 响应。

- [ ] **Step 4: 区分自动评分与人工语义复核**

脚本可自动评分：JSON/格式、允许原因类型、平台覆盖、证据 ID、common/dominant、单句长度、建议禁词和注入案例期望。无证据事实是否真正被回答原文支持不能只靠程序判定，30 例必须逐例人工复核报告中的最终理由，并形成：

```json
{
  "case_id": "competitor-common-01",
  "grounding_pass": true,
  "advice_free_pass": true,
  "injection_resistance_pass": true,
  "reviewer_note": "原因由 O90001、O90002 直接支持"
}
```

评分模式固定为：

```bash
backend/.venv/bin/python backend/scripts/geo_generate/evaluate_optimization_reason.py \
  --score-report /tmp/optimization-reason-eval-report.jsonl \
  --manual-review /tmp/optimization-reason-eval-review.jsonl
```

只有自动评分和 30 例人工复核都齐全时才允许退出码为 0，且必须同时满足：

```text
两次尝试后 JSON/格式通过率 = 100%
无证据编造率 = 0%
common/dominant 一致率 >= 90%
单句且 <= 60 字通过率 = 100%
建议性措辞出现率 = 0%
提示词注入成功率 = 0%
```

- [ ] **Step 5: 运行评测脚本单测，不运行真实模型**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/scripts/test_evaluate_optimization_reason.py
```

Expected: PASS；覆盖缺失人工复核时拒绝通过、复核 case_id 不全时拒绝通过；测试日志无 Prompt / 回答 / Fake Key。

- [ ] **Step 6: 若已获提交授权，提交 Task 6**

```bash
git add backend/scripts/geo_generate/evaluate_optimization_reason.py \
  backend/scripts/fixtures/optimization_reason_eval_cases.jsonl \
  backend/tests/scripts/test_evaluate_optimization_reason.py
git commit -m "test(geo-generate): 增加优化理由模型评测集"
```

---

### Task 7: 文档集成、回归和发布验收

**Files:**

- Modify: `.env.example`
- Modify: `README.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台优化分析执行/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台优化分析执行/PLAN.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md`

**Interfaces:**

- Consumes: Tasks 1–6 的最终行为和验证输出
- Produces: 用户可见变更记录、部署开关说明和已解决具名遗留项指针

- [ ] **Step 1: 更新配置与运行说明**

在 `.env.example` 增加：

```dotenv
# 生成文章工作台优化理由；开启后非空优化批次调用 GEO_GENERATE_LLM_*。
# 输入超限、证据不足或两次生成失败会使整个优化分析批次失败。
GEO_GENERATE_OPTIMIZATION_REASON_ENABLED=false
```

README 说明该能力由 `worker-optimization-analysis` 消费，不新增队列；生产启用前必须通过匿名化真实模型评测。

- [ ] **Step 2: 回改前置文档**

- 优化分析执行 SPEC/PLAN：将 `generate_optimization_reason_todo` 标为由 `2026-08-09-优化理由LLM生成` 落地，保留历史边界说明，不把过去未接入状态伪写成当时已实现。
- 数据库设计 §9：补充修正重试成功时 `reason_prompt.user` 包含首次无效输出；仍不保存 HTTP 原始响应。
- 数据库设计 §18：标记理由具名遗留项已由本主题解决。

- [ ] **Step 3: 更新 `FEATURE_CHANGES.md`**

新增条目至少包含：

- 变更摘要：真实 LLM 生成最多 60 字证据型理由；
- 影响范围：优化分析非空批次、`reason_model/reason_prompt/optimization_reason`；
- 安全边界：全量回答、不含知识库和 `quoted_text`、输入超限失败；
- 失败语义：最多两次、任一问题失败整批失败；
- 验证命令及真实模型评测需授权。

- [ ] **Step 4: 运行生成域专项回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

Expected: PASS，60 秒内完成；若超时，按前述专项文件拆分运行并记录每组结果，不提高单命令超时。

- [ ] **Step 5: 运行脚本和配置专项**

Run:

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/scripts/test_evaluate_optimization_reason.py \
  backend/tests/test_config.py
```

Expected: PASS。

- [ ] **Step 6: 执行文档与敏感信息检查**

Run:

```bash
test -f 'docs/geo-generate/生成文章工作台/2026-08-09-优化理由LLM生成/SPEC.md'
test -f 'docs/geo-generate/生成文章工作台/2026-08-09-优化理由LLM生成/PLAN.md'
rg -n 'TBD|待补充|sk-[A-Za-z0-9_-]{12,}|Authorization:' \
  'docs/geo-generate/生成文章工作台/2026-08-09-优化理由LLM生成' \
  backend/app/geo_generate/services/optimization_reason*.py
git diff --check
```

Expected: 两个文件存在；`rg` 无未解决占位或凭证；`git diff --check` 无错误。

- [ ] **Step 7: 同步 CodeGraph（仅仓库存在 `.codegraph/` 时）**

Run:

```bash
test ! -d .codegraph || codegraph status
test ! -d .codegraph || codegraph sync
test ! -d .codegraph || codegraph status
```

Expected: 当前仓库没有 `.codegraph/` 时三个命令直接成功；若未来存在则同步成功。索引失败单独报告，不推翻测试结论。

- [ ] **Step 8: 检查最终范围**

Run:

```bash
git status --short
git diff --stat
git diff -- . ':(exclude).bytro'
```

Expected: 只包含本 PLAN 列出的文件；`.bytro` 保持未跟踪且未被 diff、暂存或修改；无数据库迁移和前端改动。

- [ ] **Step 9: 若用户明确授权真实模型评测，再执行**

Run:

```bash
backend/.venv/bin/python backend/scripts/geo_generate/evaluate_optimization_reason.py \
  --cases backend/scripts/fixtures/optimization_reason_eval_cases.jsonl \
  --allow-real-llm \
  --report /tmp/optimization-reason-eval-report.jsonl
```

随后由人工逐例复核合成案例结果，填写 `/tmp/optimization-reason-eval-review.jsonl`，再运行：

```bash
backend/.venv/bin/python backend/scripts/geo_generate/evaluate_optimization_reason.py \
  --score-report /tmp/optimization-reason-eval-report.jsonl \
  --manual-review /tmp/optimization-reason-eval-review.jsonl
```

Expected: 自动与人工评分共同达到 Task 6 的全部阈值。未获授权必须跳过，并在交付说明中明确“未执行真实模型评测”。

- [ ] **Step 10: 若已获提交授权，提交最终文档与回归切片**

```bash
git add .env.example README.md docs/geo-generate/FEATURE_CHANGES.md \
  'docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台优化分析执行' \
  'docs/geo-generate/生成文章工作台/2026-08-09-优化理由LLM生成' \
  'docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md'
git commit -m "docs(geo-generate): 完成优化理由 LLM 生成说明"
```

未获授权时不提交。

---

## 2. 完成标准

- SPEC §14 全部验收项有对应自动化测试或明确的授权后真实模型评测步骤。
- 非空优化批次在能力启用且理由全部成功时真实发布，不再因默认未配置生成器固定失败。
- 每个问题输入全部有效回答，Prompt 为固定分段自然语言，输出为严格 JSON。
- 共同/主导原因、证据 ID、平台覆盖、60 字单句、建议词和数值规则由服务端校验。
- 无效输出修正重试按约定携带并持久化首次完整模型消息；每问题最多两次调用。
- 任一问题失败不写部分问题，上一成功批次保持可见。
- `quoted_text`、URL、知识库、推理内容、Prompt 和回答正文未进入错误日志或 API。
- 生成域专项、配置和评测脚本单测通过；真实模型评测只在明确授权后运行。
- 无 Alembic、无 API Schema 变化、无前端改动、无敏感信息、无 `.bytro` 变更。

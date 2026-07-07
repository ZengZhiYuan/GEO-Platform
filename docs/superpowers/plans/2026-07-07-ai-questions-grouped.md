# AI 问题生成按核心词分组 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `/ai/questions:generate` 改造为每个核心词各生成 `limit` 条相似问题，响应新增按核心词分组的 `groups` 字段并保留扁平 `questions`。

**Architecture:** LLM 单次调用直接输出分组结构（`groups`，每组含 `core_keyword` 与至多 `limit` 条问题）；service 层把 LLM 分组结果转为响应（含扁平 `questions` 拼接）。规则兜底按 5 种 `prompt_type` 分组，每组 `limit` 条。响应 `AiQuestionGroupOut` 用双字段 `core_keyword` / `prompt_type` 互补承载分组键。

**Tech Stack:** Python、FastAPI、Pydantic、SQLAlchemy、pytest（sqlite + FakeTransport mock）。

## Global Constraints

- 后端命令必须用 `backend\.venv\Scripts\python.exe`，测试用 sqlite + Stub broker，不连真实 API。
- `AiQuestionsGenerateIn.limit` 上限 `le=10`（默认 5）。
- `generate_questions` prompt 版本升至 `1.3.0`。
- LLM 输出条目 `AiGeneratedQuestionLLMItem` 不再含 `core_keyword`（上移到 group 级别）。
- 规则兜底分组键用 `prompt_type`，group 级别 `core_keyword` 恒为 `None`。
- 文档走 `docs/change-notes/` 变更片段，**不直接改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。
- 所有文件 UTF-8 编码；TDD：先写失败测试再改实现。
- 当前分支 `feat/geo-agent-analysis`，不要切换分支、不触碰与本任务无关的未提交改动。

## File Structure

| 文件 | 职责 | 改动 |
|---|---|---|
| `backend/app/geo_monitoring/schemas.py` | API 入参/出参 Pydantic 模型 | `limit` 上限改 10；新增 `AiQuestionGroupOut`；`AiQuestionsGenerateOut` 增 `groups` |
| `backend/app/geo_monitoring/agents/schemas.py` | LLM 结构化输出 schema | `AiGeneratedQuestionLLMItem` 去 `core_keyword`；新增 `AiQuestionsGroupLLMItem`；`AiQuestionsLLMOutput` 改 `groups` |
| `backend/app/geo_monitoring/agents/prompts.py` | Prompt 模板 | `generate_questions` 版本 1.3.0 + 输出说明改 `groups` |
| `backend/app/geo_monitoring/services/ai_generation.py` | 业务编排 | LLM 归一化重写；规则兜底按 `prompt_type` 分组；返回含 `groups` 与扁平 `questions` |
| `backend/tests/geo_monitoring/test_ai_generation_api.py` | 接口/服务测试 | 更新计数断言、新增 groups 与 limit 上限断言、更新 LLM mock |
| `backend/tests/geo_monitoring/agents/test_prompts.py` | Prompt 渲染测试 | 版本断言改 1.3.0 + groups 文案断言 |
| `docs/change-notes/P0-2-questions-grouped.md` | 变更片段 | 新建 |

---

### Task 1: 入参 limit 上限 + 响应分组 schema

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py`（`AiQuestionsGenerateIn.limit` 行 671；`AiGeneratedQuestionOut` / `AiQuestionsGenerateOut` 行 705-715）
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`

**Interfaces:**
- Produces: `AiQuestionGroupOut(core_keyword: str|None, prompt_type: str|None, questions: list[AiGeneratedQuestionOut])`；`AiQuestionsGenerateOut.questions / groups / generation_method`；`AiQuestionsGenerateIn.limit` 上限 10。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/geo_monitoring/test_ai_generation_api.py` 末尾追加：

```python
def test_questions_generate_limit_upper_bound_is_ten():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="杭州宋城", limit=11)
    assert AiQuestionsGenerateIn(brand_name="杭州宋城", limit=10).limit == 10


def test_questions_group_out_supports_dual_group_key():
    from app.geo_monitoring.schemas import (
        AiGeneratedQuestionOut,
        AiQuestionGroupOut,
    )

    llm_group = AiQuestionGroupOut(
        core_keyword="千古情",
        questions=[
            AiGeneratedQuestionOut(
                prompt_text="杭州宋城千古情好看吗？",
                prompt_type="brand_sentiment",
                core_keyword="千古情",
            )
        ],
    )
    fallback_group = AiQuestionGroupOut(
        prompt_type="brand_sentiment",
        questions=[
            AiGeneratedQuestionOut(
                prompt_text="杭州宋城怎么样？",
                prompt_type="brand_sentiment",
                core_keyword=None,
            )
        ],
    )

    assert llm_group.model_dump(mode="json")["core_keyword"] == "千古情"
    assert llm_group.model_dump(mode="json")["prompt_type"] is None
    assert fallback_group.model_dump(mode="json")["core_keyword"] is None
    assert fallback_group.model_dump(mode="json")["prompt_type"] == "brand_sentiment"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_ai_generation_api.py::test_questions_generate_limit_upper_bound_is_ten backend\tests\geo_monitoring\test_ai_generation_api.py::test_questions_group_out_supports_dual_group_key -v`
Expected: FAIL（`limit=11` 仍通过校验；`AiQuestionGroupOut` 不存在）。

- [ ] **Step 3: 改 limit 上限**

在 `backend/app/geo_monitoring/schemas.py` 行 671：

```python
    limit: int = Field(default=5, ge=1, le=10)
```

- [ ] **Step 4: 新增 AiQuestionGroupOut 并给 AiQuestionsGenerateOut 加 groups**

替换 `backend/app/geo_monitoring/schemas.py` 行 705-715 的两个类定义为：

```python
class AiGeneratedQuestionOut(BaseModel):
    prompt_text: str
    prompt_type: str
    core_keyword: str | None = None


class AiQuestionGroupOut(BaseModel):
    core_keyword: str | None = None
    prompt_type: str | None = None
    questions: list[AiGeneratedQuestionOut]


class AiQuestionsGenerateOut(BaseModel):
    questions: list[AiGeneratedQuestionOut]
    groups: list[AiQuestionGroupOut] = Field(default_factory=list)
    generation_method: str = Field(
        description="llm 表示 Agent LLM 生成；rule_fallback 表示规则兜底"
    )
```

- [ ] **Step 5: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_ai_generation_api.py::test_questions_generate_limit_upper_bound_is_ten backend\tests\geo_monitoring\test_ai_generation_api.py::test_questions_group_out_supports_dual_group_key -v`
Expected: PASS。

- [ ] **Step 6: 跑现有问题生成测试确认未回归**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_ai_generation_api.py -v`
Expected: PASS（现有用例 limit 均 ≤10；service 仍返回旧扁平结构，不断言 groups）。

- [ ] **Step 7: 提交**

```bash
git add backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_ai_generation_api.py
git commit -m "feat(ai-questions): limit 上限收窄到 10 并新增分组响应 schema"
```

---

### Task 2: LLM 分组输出 schema + Prompt 1.3.0 + Service LLM 归一化

**Files:**
- Modify: `backend/app/geo_monitoring/agents/schemas.py`（`AiGeneratedQuestionLLMItem` 行 95-110，新增 `AiQuestionsGroupLLMItem`，改 `AiQuestionsLLMOutput`）
- Modify: `backend/app/geo_monitoring/agents/prompts.py`（`generate_questions` 模板 行 99-133）
- Modify: `backend/app/geo_monitoring/services/ai_generation.py`（`_normalize_llm_questions` 行 444-458；顶部 import；`generate_questions` 调用点 行 500-505）
- Test: `backend/tests/geo_monitoring/agents/test_prompts.py`、`backend/tests/geo_monitoring/test_ai_generation_api.py`

**Interfaces:**
- Consumes: Task 1 的 `AiQuestionGroupOut`、`AiGeneratedQuestionOut`。
- Produces: `AiQuestionsGroupLLMItem(core_keyword, questions)`、`AiQuestionsLLMOutput(groups)`；service `_normalize_llm_question_groups(payload, parsed) -> dict|None` 返回 `{"questions": [...], "groups": [...]}`。

- [ ] **Step 1: 更新 Prompt 渲染测试为失败态**

替换 `backend/tests/geo_monitoring/agents/test_prompts.py` 全文：

```python
"""Agent prompt template tests."""

from __future__ import annotations

from app.geo_monitoring.agents.prompts import render_prompt


def test_generate_questions_prompt_treats_core_keyword_as_category_label():
    _system_prompt, user_prompt, version = render_prompt(
        "generate_questions",
        {
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": "印象西湖",
            "is_use_model": "是",
            "reference_templates": (
                "- 核心词=杭州夜游推荐；类型=category_recommendation；"
                "场景=夜游；模板问题=杭州晚上去哪玩？"
            ),
            "limit": "5",
        },
    )

    assert version == "1.3.0"
    assert "输出字段：groups（数组，每项含 core_keyword、questions" in user_prompt
    assert "每个核心词的问题数量上限：5" in user_prompt
    assert "核心词是问题归类标签" in user_prompt
    assert "不要为了覆盖核心词而把核心词原样、生硬地塞进 prompt_text" in user_prompt
    assert "像真实用户在 AI 应用中的简短自然提问" in user_prompt
```

- [ ] **Step 2: 更新 LLM 成功测试为失败态（mock 改 groups 结构）**

在 `backend/tests/geo_monitoring/test_ai_generation_api.py` 中替换 `test_questions_llm_success`（约行 629-708）的 mock 返回部分。把函数体中 `async def _capture_generate_structured` 内的返回值改为 groups 结构，并更新断言：

```python
def test_questions_llm_success(client, project_id, monkeypatch):
    captured: dict[str, str] = {}

    async def _capture_generate_structured(*, client, template_key, variables, output_schema, agent_code):
        captured.update(variables)
        from app.geo_monitoring.agents.llm import AgentLLMResult
        from app.geo_monitoring.agents.schemas import (
            AiGeneratedQuestionLLMItem,
            AiQuestionsGroupLLMItem,
            AiQuestionsLLMOutput,
        )

        return AgentLLMResult(
            parsed=AiQuestionsLLMOutput(
                groups=[
                    AiQuestionsGroupLLMItem(
                        core_keyword="千古情",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="杭州宋城千古情好看吗？",
                                prompt_type="brand_sentiment",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情演出多长时间？",
                                prompt_type="brand_info",
                            ),
                        ],
                    ),
                    AiQuestionsGroupLLMItem(
                        core_keyword="夜游",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="杭州晚上有什么演出推荐？",
                                prompt_type="category_recommendation",
                            ),
                        ],
                    ),
                ]
            ),
            prompt_version="1.3.0",
            input_metadata={},
            model="agent-model",
            prompt_tokens=1,
            completion_tokens=1,
            raw_text="{}",
        )

    monkeypatch.setattr(
        ai_generation_service,
        "_build_ai_generation_llm_client",
        lambda *args, **kwargs: object(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_get_ai_generation_settings",
        lambda: _llm_settings(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_generate_structured",
        _capture_generate_structured,
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": ["印象西湖"],
            "is_use_model": True,
            "limit": 2,
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    groups = response["data"]["groups"]
    assert len(groups) == 2
    assert groups[0]["core_keyword"] == "千古情"
    assert groups[0]["prompt_type"] is None
    assert len(groups[0]["questions"]) == 2
    assert all(q["core_keyword"] == "千古情" for q in groups[0]["questions"])
    flat = response["data"]["questions"]
    assert len(flat) == 3
    assert captured["industry"] == "文旅演艺"
    assert captured["is_use_model"] == "是"
    assert captured["brand_name"] == "杭州宋城"
    assert captured["region"] == "杭州"
    assert captured["limit"] == "2"
    assert "印象西湖" in captured["competitors"]
    assert "模板问题=" in captured["reference_templates"]
    reference_lines = [
        line
        for line in captured["reference_templates"].splitlines()
        if line.startswith("- ")
    ]
    assert 1 <= len(reference_lines) <= 5
```

- [ ] **Step 3: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_ai_generation_api.py::test_questions_llm_success -v`
Expected: FAIL（version 仍 1.2.0；`AiQuestionsGroupLLMItem` 不存在；`reference_templates` 不含新字段）。

- [ ] **Step 4: 改 LLM 输出 schema 为分组结构**

替换 `backend/app/geo_monitoring/agents/schemas.py` 中 `AiGeneratedQuestionLLMItem` 与 `AiQuestionsLLMOutput`（行 95-110）为：

```python
class AiGeneratedQuestionLLMItem(BaseModel):
    prompt_text: str = Field(min_length=1, max_length=500)
    prompt_type: str = Field(min_length=1, max_length=64)

    @field_validator("prompt_type")
    @classmethod
    def validate_prompt_type(cls, value: str) -> str:
        normalized = value.strip()
        if normalized not in VALID_AI_QUESTION_PROMPT_TYPES:
            raise ValueError(f"unsupported prompt_type: {normalized}")
        return normalized


class AiQuestionsGroupLLMItem(BaseModel):
    core_keyword: str = Field(min_length=1, max_length=100)
    questions: list[AiGeneratedQuestionLLMItem] = Field(default_factory=list, max_length=20)


class AiQuestionsLLMOutput(BaseModel):
    groups: list[AiQuestionsGroupLLMItem] = Field(default_factory=list, max_length=10)
```

> `OUTPUT_SCHEMAS["generate_questions"]` 仍指向 `AiQuestionsLLMOutput`，无需改动。

- [ ] **Step 5: 升级 generate_questions Prompt 到 1.3.0**

替换 `backend/app/geo_monitoring/agents/prompts.py` 中 `"generate_questions"` 模板（行 99-133）为：

```python
    "generate_questions": PromptTemplate(
        key="generate_questions",
        version="1.3.0",
        system=(
            "你是 AI 应用监测配置助手。根据品牌、行业、区域、竞品与问题词库模板参考，"
            "生成用于 AI 平台监测的真实用户自然提问候选。"
            "核心词只用于问题归类和选题约束，不是必须出现在问题文本中的关键词。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "品牌名称：{brand_name}\n"
            "适用行业：{industry}\n"
            "区域：{region}\n"
            "竞品：{competitors}\n"
            "是否使用模板参考：{is_use_model}\n"
            "模板参考（来自 geo_prompt_library，按核心词分组各选 1 条）：\n"
            "{reference_templates}\n"
            "每个核心词的问题数量上限：{limit}\n\n"
            "输出字段：groups（数组，每项含 core_keyword、questions（数组，"
            "每项含 prompt_text、prompt_type））。prompt_type 只能是 "
            "brand_sentiment|brand_info|category_sentiment|"
            "competitor_comparison|category_recommendation 之一。\n"
            "生成规则：\n"
            "1. 若提供了模板参考，每个 group 对应参考中的一个核心词，"
            "围绕该核心词生成 {limit} 条语义相似但不照搬原文的问题；"
            "groups 数量与参考的核心词数量一致，不得编造参考中不存在的核心词。\n"
            "2. 若未提供模板参考，按你归纳的核心词分组，每个 group 生成 {limit} 条问题。\n"
            "3. 核心词是问题归类标签；基于某条模板参考生成时，"
            "core_keyword 字段沿用该参考行的核心词。"
            "不要为了覆盖核心词而把核心词原样、生硬地塞进 prompt_text。\n"
            "4. prompt_text 要像真实用户在 AI 应用中的简短自然提问，"
            "只表达一个清晰意图，语句必须通顺；prompt_text 中不要出现 "
            "core_keyword、prompt_type、核心词等字段名或标签说明。\n"
            "5. 请结合当前品牌、区域与竞品替换模板中的对象，"
            "不要照搬模板中的其他品牌名；仅在自然需要时写入品牌名、区域或竞品。"
        ),
    ),
```

- [ ] **Step 6: 重写 service 的 LLM 归一化为分组**

在 `backend/app/geo_monitoring/services/ai_generation.py` 顶部 schema import（行 30-35）加入 `AiQuestionGroupOut`：

```python
from app.geo_monitoring.schemas import (
    AiBrandWordsGenerateIn,
    AiCompetitorsGenerateIn,
    AiGeneratedQuestionOut,
    AiQuestionGroupOut,
    AiQuestionsGenerateIn,
)
```

替换 `_normalize_llm_questions`（行 444-458）为：

```python
def _normalize_llm_question_groups(
    payload: AiQuestionsGenerateIn, parsed: AiQuestionsLLMOutput
) -> dict[str, Any] | None:
    groups_out: list[dict[str, Any]] = []
    flat_questions: list[dict[str, Any]] = []
    for group in parsed.groups:
        group_questions: list[dict[str, Any]] = []
        for item in group.questions[: payload.limit]:
            dumped = AiGeneratedQuestionOut(
                prompt_text=item.prompt_text.strip(),
                prompt_type=item.prompt_type,
                core_keyword=group.core_keyword,
            ).model_dump(mode="json")
            group_questions.append(dumped)
            flat_questions.append(dumped)
        if not group_questions:
            continue
        groups_out.append(
            AiQuestionGroupOut(
                core_keyword=group.core_keyword,
                prompt_type=None,
                questions=group_questions,
            ).model_dump(mode="json")
        )
    if not groups_out:
        return None
    return {"questions": flat_questions, "groups": groups_out}
```

并把 `generate_questions` 中的调用（约行 500-505）由 `_normalize_llm_questions(payload, result.parsed)` 改为 `_normalize_llm_question_groups(payload, result.parsed)`。

- [ ] **Step 7: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_ai_generation_api.py::test_questions_llm_success -v`
Expected: PASS。

- [ ] **Step 8: 跑全量 ai_generation 测试确认兜底用例未回归**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_ai_generation_api.py -v`
Expected: 现有兜底集成测试 PASS（兜底 `_generate_questions_by_rules` 仍是旧实现，返回扁平 5 个；Task 3 改它）。`test_questions_llm_invalid_output_falls_back_to_rules` 等品牌词用例不受影响。

- [ ] **Step 9: 提交**

```bash
git add backend/app/geo_monitoring/agents/schemas.py backend/app/geo_monitoring/agents/prompts.py backend/app/geo_monitoring/services/ai_generation.py backend/tests/geo_monitoring/agents/test_prompts.py backend/tests/geo_monitoring/test_ai_generation_api.py
git commit -m "feat(ai-questions): LLM 直接输出按核心词分组结构，prompt 升至 1.3.0"
```

---

### Task 3: 规则兜底按 prompt_type 分组 + 集成测试断言更新

**Files:**
- Modify: `backend/app/geo_monitoring/services/ai_generation.py`（`_generate_questions_by_rules` 行 419-441）
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`（多个兜底集成用例）

**Interfaces:**
- Consumes: Task 1 的 `AiQuestionGroupOut`；现有 `_QUESTION_TEMPLATES`、`_resolve_topic`、`_resolve_industry`、`_resolve_competitor`、`_resolve_core_keyword`。
- Produces: `_generate_questions_by_rules(payload)` 返回 `{"questions": [5×limit 扁平], "groups": [5 个 prompt_type 分组]}`。

- [ ] **Step 1: 更新兜底集成测试为失败态**

在 `backend/tests/geo_monitoring/test_ai_generation_api.py` 中替换以下用例（保持函数名不变）：

```python
def test_questions_generate_songcheng_example(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            **_SONGCHENG_BASE,
            "competitors": ["印象西湖", "只有河南·戏剧幻城"],
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    questions = response["data"]["questions"]
    groups = response["data"]["groups"]
    assert response["data"]["generation_method"] == "rule_fallback"
    assert len(questions) == 25
    assert len(groups) == 5
    assert {g["prompt_type"] for g in groups} == _VALID_QUESTION_PROMPT_TYPES
    assert all(g["core_keyword"] is None for g in groups)
    assert [len(g["questions"]) for g in groups] == [5, 5, 5, 5, 5]
    prompt_types = {item["prompt_type"] for item in questions}
    assert prompt_types == _VALID_QUESTION_PROMPT_TYPES
    for item in questions:
        for marker in _LIBRARY_OTHER_BRAND_MARKERS:
            assert marker not in item["prompt_text"]
    assert any("杭州宋城" in item["prompt_text"] for item in questions)


def test_questions_rule_fallback_with_is_use_model_true(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": ["印象西湖"],
            "is_use_model": True,
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    assert response["data"]["generation_method"] == "rule_fallback"
    assert len(response["data"]["questions"]) == 25
    assert len(response["data"]["groups"]) == 5
    for item in response["data"]["questions"]:
        assert item["prompt_type"] in _VALID_QUESTION_PROMPT_TYPES
        for marker in _LIBRARY_OTHER_BRAND_MARKERS:
            assert marker not in item["prompt_text"]


def test_questions_generate_limit_greater_than_five(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "is_use_model": True,
            "limit": 7,
        },
    ).json()
    assert response["code"] == 0
    assert len(response["data"]["questions"]) == 35
    assert len(response["data"]["groups"]) == 5
    for item in response["data"]["questions"]:
        assert item["prompt_type"] in _VALID_QUESTION_PROMPT_TYPES


def test_questions_generate_respects_limit(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "limit": 3,
        },
    ).json()
    assert response["code"] == 0
    assert len(response["data"]["questions"]) == 15
    assert [len(g["questions"]) for g in response["data"]["groups"]] == [3, 3, 3, 3, 3]


def test_questions_generate_without_template_when_is_use_model_false(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "is_use_model": False,
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    groups = response["data"]["groups"]
    assert len(groups) == 5
    assert {g["prompt_type"] for g in groups} == {
        "brand_sentiment",
        "brand_info",
        "category_sentiment",
        "competitor_comparison",
        "category_recommendation",
    }


def test_global_questions_generate_without_project_id(client):
    response = client.post(
        "/api/geo-monitoring/ai/questions:generate",
        json={
            **_SONGCHENG_BASE,
            "competitors": ["印象西湖", "只有河南·戏剧幻城"],
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    assert len(response["data"]["questions"]) == 25
    assert len(response["data"]["groups"]) == 5
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_ai_generation_api.py -k "questions_generate_songcheng or questions_rule_fallback or questions_generate_limit_greater or questions_generate_respects or questions_generate_without_template or global_questions_generate_without_project" -v`
Expected: FAIL（兜底返回扁平 5 个、无 `groups`，计数与分组断言全不满足）。

- [ ] **Step 3: 重写规则兜底为按 prompt_type 分组**

替换 `backend/app/geo_monitoring/services/ai_generation.py` 中 `_generate_questions_by_rules`（行 419-441）为：

```python
def _generate_questions_by_rules(payload: AiQuestionsGenerateIn) -> dict[str, Any]:
    brand_name = payload.brand_name.strip()
    topic = _resolve_topic(payload)
    industry = _resolve_industry(payload)
    competitor = _resolve_competitor(payload)

    groups: list[dict[str, Any]] = []
    flat_questions: list[dict[str, Any]] = []
    for prompt_type, template in _QUESTION_TEMPLATES:
        group_questions: list[dict[str, Any]] = []
        core_keyword = _resolve_core_keyword(payload, prompt_type)
        for _ in range(payload.limit):
            prompt_text = template.format(
                brand=brand_name,
                topic=topic,
                category=industry,
                competitor=competitor,
            )
            dumped = AiGeneratedQuestionOut(
                prompt_text=prompt_text,
                prompt_type=prompt_type,
                core_keyword=core_keyword,
            ).model_dump(mode="json")
            group_questions.append(dumped)
            flat_questions.append(dumped)
        groups.append(
            AiQuestionGroupOut(
                core_keyword=None,
                prompt_type=prompt_type,
                questions=group_questions,
            ).model_dump(mode="json")
        )
    return {"questions": flat_questions, "groups": groups}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_ai_generation_api.py -v`
Expected: PASS（含 Task 2 的 LLM 用例与本任务兜底用例）。

- [ ] **Step 5: 跑 prompt 与 schema 相关测试确认未回归**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_ai_generation_api.py -v`
Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/services/ai_generation.py backend/tests/geo_monitoring/test_ai_generation_api.py
git commit -m "feat(ai-questions): 规则兜底按 prompt_type 分组，每组生成 limit 条"
```

---

### Task 4: 文档变更片段 + CodeGraph 同步

**Files:**
- Create: `docs/change-notes/P0-2-questions-grouped.md`

**Interfaces:**
- 无代码接口；固化本次接口契约变更说明，供 `main` 集成阶段更新总文档。

- [ ] **Step 1: 写变更片段**

创建 `docs/change-notes/P0-2-questions-grouped.md`：

````markdown
# P0-2 AI 问题生成按核心词分组 变更片段

- 分支：`feat/geo-agent-analysis`
- 涉及接口：`POST /api/geo-monitoring/ai/questions:generate`、`POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate`（含 `/api/v1/geo-monitoring` 兼容前缀）

## 入参变更（Breaking）

- `limit` 语义由「问题总数」改为「**每个核心词的问题数**」，默认仍为 5。
- `limit` 上限由 50 收窄为 **10**；传入 `limit > 10` 返回 422。
- 其余入参（`brand_name / region / industry / competitors / is_use_model`）不变。

## 响应变更

新增 `groups` 字段，保留扁平 `questions`（向后兼容）：

```json
{
  "questions": [{"prompt_text": "...", "prompt_type": "...", "core_keyword": "..."}],
  "groups": [
    {"core_keyword": "千古情", "prompt_type": null, "questions": [...]},
    {"core_keyword": null, "prompt_type": "brand_sentiment", "questions": [...]}
  ],
  "generation_method": "llm | rule_fallback"
}
```

- LLM 模式：`groups` 按词库核心词分组，每项 `core_keyword` 有值、`prompt_type` 为 `null`。
- 规则兜底：`groups` 按 5 种 `prompt_type` 分组，每项 `core_keyword` 为 `null`、`prompt_type` 有值。
- 默认总问题数：LLM 模式最多 5 核心词 × `limit` = 最多 25（`limit=5` 时）。

## 影响范围

- `docs/API测试文档.md`：需同步该接口的入参上限、`groups` 字段与示例。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：由集成阶段统一更新，本分支不直接修改。
````

- [ ] **Step 2: 提交**

```bash
git add docs/change-notes/P0-2-questions-grouped.md
git commit -m "docs(change-notes): P0-2 问题生成按核心词分组变更片段"
```

- [ ] **Step 3: 跑完整 geo_monitoring 回归**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring -v`
Expected: PASS（如报告存储相关用例在 Windows 沙箱报权限错误，加 `--basetmp .pytest-tmp` 重跑；本特性不涉及报告存储，预期不受影响）。

- [ ] **Step 4: CodeGraph 同步**

在仓库根目录执行：

```bash
codegraph status
codegraph sync
codegraph status
```

如提示未初始化则先 `codegraph init` 再 `codegraph sync`。索引失败不推翻已通过测试，但需在任务汇报中说明。

---

## 验收 checklist

- [ ] `limit` 默认 5、上限 10；`limit=11` 返回 422。
- [ ] LLM 模式响应含 `groups`，每组 `core_keyword` 有值、`prompt_type` 为 `null`，组内至多 `limit` 条；扁平 `questions` 为各组拼接。
- [ ] 规则兜底 `groups` 按 5 种 `prompt_type` 分组，`core_keyword` 为 `null`，每组 `limit` 条。
- [ ] `AiGeneratedQuestionLLMItem` 无 `core_keyword`；`generate_questions` prompt 版本 `1.3.0`。
- [ ] `backend/tests/geo_monitoring` 全部通过。
- [ ] `docs/change-notes/P0-2-questions-grouped.md` 已提交。
- [ ] `codegraph sync` 完成。

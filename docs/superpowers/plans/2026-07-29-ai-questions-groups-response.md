# AI 生成监测问题分组响应 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 AI 生成监测问题接口的 `groups` 直接替换为“意图分类 → 核心词 → 监测问题”的 UI 树形响应。

**Architecture:** 保留 LLM、词库抽样和规则兜底产生的扁平候选问题作为服务层内部中间结果；在同一服务内用唯一组装函数按 `prompt_type` 和 `core_keyword` 聚合为新 `groups`。全局与项目域路由继续复用 `generate_questions`，无需修改请求体、路由或数据库。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy、pytest。

## Global Constraints

- `data.groups` 是破坏性替换：不返回旧 `groups` 结构、`intent_groups` 或根级 `questions`。
- 同一 `prompt_type` 在一个响应中仅有一个 `groups` 项；中文标签必须复用 `metadata.resolve_prompt_type_label`。
- 相同意图下按核心词首次出现顺序分组；问题保留生成顺序，`sequence` 在每个核心词下从 1 连续编号。
- 规则兜底的 brand 模式核心词继续使用 `industry`；不添加静默兜底或改变 LLM/规则生成内容。
- 本次没有数据库、迁移、前端或请求字段变更。
- 当前分支为 `test`，接口总文档和原型映射文档随代码同步；未经用户明确要求，不提交、推送或切换分支。

---

### Task 1: 用 API 回归测试固定新协议

**Files:**
- Modify: `backend/tests/geo_monitoring/test_ai_generation_api.py:650-750, 930-1115`

**Interfaces:**
- Consumes: 两个 AI 问题生成路由的 `{code, message, data}` 包装响应。
- Produces: 对 LLM、brand 规则兜底、`core_keyword` 规则兜底与项目域路由的新 `groups` 契约回归覆盖。

- [ ] **Step 1: 将现有 LLM 成功测试改为新断言**

在 `test_questions_llm_success` 的现有 mock LLM 输出不变的前提下，替换旧的 `groups[0].core_keyword` / `groups[0].questions` 断言：

```python
assert response["data"]["generation_method"] == "llm"
groups = response["data"]["groups"]
assert [group["prompt_type"] for group in groups] == [
    "brand_sentiment",
    "brand_info",
    "category_recommendation",
]
assert [group["prompt_type_label"] for group in groups] == [
    "品牌情绪",
    "品牌信息",
    "品类推荐",
]

brand_info = groups[1]
assert brand_info["core_keywords"] == [
    {
        "core_keyword": "千古情",
        "questions": [
            {"sequence": 1, "prompt_text": "千古情演出多长时间？"},
        ],
    }
]
assert all("core_keyword" not in group for group in groups)
assert all("prompt_type" not in item for group in groups
           for keyword in group["core_keywords"]
           for item in keyword["questions"])
```

- [ ] **Step 2: 增加“同一意图合并多个核心词”的失败测试**

新增 `test_questions_llm_success_merges_same_prompt_type_core_keywords`。mock LLM 返回两个核心词，二者均含 `category_recommendation` 问题；断言响应仅有一个 `category_recommendation` 组、其中核心词按输入首次出现顺序排列，并且各自的 `sequence` 都从 1 开始：

```python
recommendation_group = next(
    group for group in response["data"]["groups"]
    if group["prompt_type"] == "category_recommendation"
)
assert recommendation_group["core_keywords"] == [
    {
        "core_keyword": "千古情",
        "questions": [{"sequence": 1, "prompt_text": "千古情值得看吗？"}],
    },
    {
        "core_keyword": "夜游",
        "questions": [{"sequence": 1, "prompt_text": "杭州夜游有什么推荐？"}],
    },
]
```

- [ ] **Step 3: 将 brand 规则兜底测试改为新断言**

替换 `test_questions_rule_fallback_brand_mode_fills_core_keyword_with_industry` 的旧层级遍历。固定断言五个意图组、每组一个 `core_keyword="文旅演艺"`，以及 `limit=3` 时每组问题序号为 `[1, 2, 3]`：

```python
groups = response["data"]["groups"]
assert [group["prompt_type"] for group in groups] == [
    "brand_sentiment", "brand_info", "category_sentiment",
    "competitor_comparison", "category_recommendation",
]
for group in groups:
    keyword_group = group["core_keywords"]
    assert len(keyword_group) == 1
    assert keyword_group[0]["core_keyword"] == "文旅演艺"
    assert [item["sequence"] for item in keyword_group[0]["questions"]] == [1, 2, 3]
```

- [ ] **Step 4: 覆盖全局与 v1 兼容前缀**

在 `test_global_questions_generate_without_project_id` 中将原有的长度断言改为新层级断言；在 `_GLOBAL_AI_V1_PATHS` 参数化测试中，当 `path` 包含 `questions` 时增加同样验证：

```python
groups = response["data"]["groups"]
assert groups
assert groups[0]["prompt_type"]
assert groups[0]["prompt_type_label"]
assert groups[0]["core_keywords"]
assert groups[0]["core_keywords"][0]["questions"][0]["sequence"] == 1
```

- [ ] **Step 5: 替换旧响应 Schema 单测**

将 `test_questions_group_out_supports_dual_group_key` 替换为 `test_questions_group_out_matches_ui_tree`，验证 Pydantic 模型无法再构造旧的双键组，且新树序列化不重复祖先字段：

```python
group = AiQuestionGroupOut(
    prompt_type="brand_sentiment",
    prompt_type_label="品牌情绪",
    core_keywords=[
        AiCoreKeywordGroupOut(
            core_keyword="千古情",
            questions=[
                AiQuestionItemOut(sequence=1, prompt_text="千古情好看吗？"),
            ],
        )
    ],
)
assert group.model_dump(mode="json") == {
    "prompt_type": "brand_sentiment",
    "prompt_type_label": "品牌情绪",
    "core_keywords": [{
        "core_keyword": "千古情",
        "questions": [{"sequence": 1, "prompt_text": "千古情好看吗？"}],
    }],
}
```

- [ ] **Step 6: 将核心词模式测试改为新断言**

更新 `test_core_keyword_mode_rule_fallback` 与 `test_core_keyword_mode_llm_success`：不再断言“只有一个旧 group”，而是断言每个 `core_keywords[]` 中的 `core_keyword` 都为 `"千古情"`，全部问题数与传入 `limit` 一致，且每个意图组均含 `prompt_type_label`。

```python
assert {
    keyword["core_keyword"]
    for group in response["data"]["groups"]
    for keyword in group["core_keywords"]
} == {"千古情"}
assert sum(
    len(keyword["questions"])
    for group in response["data"]["groups"]
    for keyword in group["core_keywords"]
) == 3
assert all(group["prompt_type_label"] for group in response["data"]["groups"])
```

- [ ] **Step 7: 运行测试，确认它们在旧实现上失败**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_ai_generation_api.py
```

Expected: FAIL，失败点为旧 `groups` 不含 `core_keywords` 或仍含旧层级字段；其余无关测试可以保持通过。

### Task 2: 替换响应 Schema 并在服务层集中组装新 `groups`

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py:746-763`
- Modify: `backend/app/geo_monitoring/services/ai_generation.py:25-35, 453-665`
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`

**Interfaces:**
- Consumes: `AiGeneratedQuestionOut(prompt_text, prompt_type, core_keyword)` 形式的内部候选问题。
- Produces: `AiQuestionsGenerateOut(groups, generation_method)`，其中 `groups: list[AiQuestionGroupOut]` 使用新 UI 树结构。

- [ ] **Step 1: 定义新响应模型，保留候选问题中间模型**

保留 `AiGeneratedQuestionOut` 作为服务内部候选项；替换旧 `AiQuestionGroupOut`，新增以下模型：

```python
class AiQuestionItemOut(BaseModel):
    sequence: int = Field(ge=1)
    prompt_text: str


class AiCoreKeywordGroupOut(BaseModel):
    core_keyword: str
    questions: list[AiQuestionItemOut] = Field(default_factory=list)


class AiQuestionGroupOut(BaseModel):
    prompt_type: str
    prompt_type_label: str
    core_keywords: list[AiCoreKeywordGroupOut] = Field(default_factory=list)


class AiQuestionsGenerateOut(BaseModel):
    groups: list[AiQuestionGroupOut] = Field(default_factory=list)
    generation_method: str = Field(
        description="llm 表示 Agent LLM 生成；rule_fallback 表示规则兜底"
    )
```

- [ ] **Step 2: 添加唯一的候选问题聚合函数**

在 `_resolve_core_keyword` 前新增 `_build_question_groups`。它接收按生成顺序排列的 `list[AiGeneratedQuestionOut]`，先从 `metadata.list_prompt_types()["items"]` 获取意图编码顺序，再按编码和核心词聚合，并通过 `metadata.resolve_prompt_type_label` 生成标签：

```python
def _build_question_groups(
    questions: list[AiGeneratedQuestionOut],
) -> list[dict[str, Any]]:
    prompt_type_order = {
        item["code"]: index
        for index, item in enumerate(metadata_service.list_prompt_types()["items"])
    }
    grouped: dict[str, dict[str, list[AiGeneratedQuestionOut]]] = {}
    for question in questions:
        prompt_type = question.prompt_type
        core_keyword = question.core_keyword
        if core_keyword is None:
            raise ValueError("AI 生成问题缺少核心词")
        grouped.setdefault(prompt_type, {}).setdefault(core_keyword, []).append(question)

    return [
        AiQuestionGroupOut(
            prompt_type=prompt_type,
            prompt_type_label=metadata_service.resolve_prompt_type_label(prompt_type),
            core_keywords=[
                AiCoreKeywordGroupOut(
                    core_keyword=core_keyword,
                    questions=[
                        AiQuestionItemOut(sequence=index, prompt_text=item.prompt_text)
                        for index, item in enumerate(items, start=1)
                    ],
                )
                for core_keyword, items in core_keywords.items()
            ],
        ).model_dump(mode="json")
        for prompt_type, core_keywords in sorted(
            grouped.items(), key=lambda item: prompt_type_order[item[0]]
        )
    ]
```

将服务模块改为 `from app.geo_monitoring.services import metadata as metadata_service`，并在 schema 导入中加入 `AiCoreKeywordGroupOut`、`AiQuestionItemOut`。`ValueError` 是内部不变量失败，不能用空核心词替代。

- [ ] **Step 3: 令 LLM 与规则路径先生成候选项，再调用聚合函数**

将 `_generate_questions_by_rules` 的 `groups` 局部变量替换为 `questions`，循环中的 `dumped` 改为直接追加 `AiGeneratedQuestionOut`，返回：

```python
return {"groups": _build_question_groups(questions)}
```

将 `_normalize_llm_question_groups` 同样改为收集所有非空 LLM group 内、受 `payload.limit` 截断后的 `AiGeneratedQuestionOut`，并返回：

```python
if not questions:
    return None
return {"groups": _build_question_groups(questions)}
```

将 `_generate_core_keyword_questions_by_rules` 的单旧 group 替换为：

```python
return {"groups": _build_question_groups(questions)}
```

不要更改 `_QUESTION_TEMPLATES`、`AiQuestionsLLMOutput`、Prompt 模板、`_with_generation_method` 或两个 API 路由。

- [ ] **Step 4: 运行专项回归，确认通过**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_ai_generation_api.py
```

Expected: PASS；所有生成接口现有行为仍通过，新断言确认两个问题生成路由均使用新协议。

- [ ] **Step 5: 运行关联模块回归**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring
```

Expected: PASS；AI 生成、监测设置和元数据接口测试均通过。

### Task 3: 同步接口、原型映射和变更记录

**Files:**
- Modify: `docs/API接口文档.md:1750-1818, 1955-1965`
- Modify: `docs/原型功能_API映射整合精简版.md:12, 182, 248-253`
- Create: `docs/change-notes/ai-questions-groups-ui-tree.md`

**Interfaces:**
- Consumes: 已通过 Task 2 测试的实际响应。
- Produces: 两条路由、创建向导和项目设置页面均引用同一新协议的文档与增量记录。

- [ ] **Step 1: 更新 API 总文档的全局接口响应章节**

在 8.3.3 删除根级 `questions`、旧 `groups[].core_keyword` / `groups[].questions` 描述及规则兜底核心词为 `null` 的文字；替换为下列表格并使用设计文档中的 JSON 示例：

```markdown
| `groups` | array | 按意图分类聚合的监测问题候选 |
| `groups[].prompt_type` | string | 意图编码 |
| `groups[].prompt_type_label` | string | 意图中文展示名 |
| `groups[].core_keywords` | array | 该意图下按核心词聚合的问题 |
| `groups[].core_keywords[].core_keyword` | string | 核心词 |
| `groups[].core_keywords[].questions[].sequence` | integer | 同一核心词内从 1 开始的序号 |
| `groups[].core_keywords[].questions[].prompt_text` | string | 监测问题正文 |
```

将生成模式说明更新为：brand 与 core_keyword 模式均按意图聚合；core_keyword 模式只产生传入的一个核心词，但可包含多个意图组。

- [ ] **Step 2: 更新项目域接口与原型映射文档**

项目域 8.3.6 删除 `questions[]` 表和“保留扁平 questions”描述，改为引用 8.3.3 的新 `groups` 协议。原型文档的四处表述统一为“接口返回按意图分类、核心词和问题三层组织的 `groups`；前端按该结构渲染，保存时遍历树写入 `ai_questions[]`”。

- [ ] **Step 3: 新增 change-note**

创建 `docs/change-notes/ai-questions-groups-ui-tree.md`，写明：两个接口响应的 breaking change、新结构字段、前端保存展平规则、没有请求体/数据库/部署变化、测试命令与结果。不要编辑 `_integration-log.md`，该文件由集成阶段维护。

- [ ] **Step 4: 文档验证**

Run:

```bash
rg -n '返回.*扁平.*questions|根级.*questions|规则兜底.*core_keyword.*null' docs/API接口文档.md docs/原型功能_API映射整合精简版.md
git diff --check
git status --short
```

Expected: 前两项检索无匹配；`git diff --check` 无输出；状态仅包含本任务文件及开始前已有的未跟踪文件。

### Task 4: 最终验证与 CodeGraph 同步

**Files:**
- Verify: `backend/app/geo_monitoring/schemas.py`
- Verify: `backend/app/geo_monitoring/services/ai_generation.py`
- Verify: `backend/tests/geo_monitoring/test_ai_generation_api.py`

**Interfaces:**
- Consumes: Task 1–3 的实现与文档。
- Produces: 可交付的测试、静态差异与代码索引验证证据。

- [ ] **Step 1: 运行最小完整验证**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_ai_generation_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring
git diff --check
```

Expected: 三个命令均成功；pytest 在 60 秒内结束。

- [ ] **Step 2: 同步现有 CodeGraph 索引**

仅在仓库存在 `.codegraph/` 时执行：

```bash
codegraph status
codegraph sync
codegraph status
```

Expected: 第二次 `status` 显示索引与源码同步。若索引失败，单独记录失败原因，不否定已通过的 pytest 结果。

- [ ] **Step 3: 最终范围检查**

Run:

```bash
git status --short
git diff -- backend/app/geo_monitoring/schemas.py backend/app/geo_monitoring/services/ai_generation.py backend/tests/geo_monitoring/test_ai_generation_api.py docs/API接口文档.md docs/原型功能_API映射整合精简版.md docs/change-notes/ai-questions-groups-ui-tree.md
```

Expected: 仅包含新协议、相应测试和必需文档变更；不包含敏感信息、乱码或用户已有未跟踪文件的改动。

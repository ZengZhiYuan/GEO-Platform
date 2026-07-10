# Agent Prompt Polish Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改变现有调用变量、结构化输出 Schema 和业务口径的前提下，润色五个 Agent 提示词模板并提高输出稳定性。

**Architecture:** 保持 `PromptTemplate`、`PROMPT_TEMPLATES` 和 `render_prompt()` 接口不变，只调整五个模板的 system/user 文本及版本号。使用渲染契约测试锁定模板变量、结构化输出字段、业务边界和事实约束，现有 LLM 客户端与输出解析无需修改。

**Tech Stack:** Python 3、pytest、dataclass、Pydantic 结构化输出、项目指定的 `backend/.venv`。

## Global Constraints

- 仅修改 `classify_recommendation`、`assess_risk`、`generate_insights`、`generate_brand_words`、`generate_competitors` 五个模板。
- 五个模板版本由 `1.0.0` 升为 `1.1.0`。
- 保留所有模板键、格式化变量、输出字段和枚举值。
- LLM 只能依据输入信息，不补造品牌、指标、域名、原因或市场事实。
- 不改动工作区中已有的 `.cursor/rules/*` 删除。
- 遵循仓库规则：未经用户明确授权不提交、不合并、不推送。

---

### Task 1: 五个提示词的渲染契约与文案增强

**Files:**
- Modify: `backend/tests/geo_monitoring/agents/test_prompts.py`
- Modify: `backend/app/geo_monitoring/agents/prompts.py:17-85`

**Interfaces:**
- Consumes: `render_prompt(template_key: str, variables: dict[str, str]) -> tuple[str, str, str]`
- Produces: 五个版本为 `1.1.0`、变量兼容且包含明确业务约束的 `PromptTemplate` 定义。

- [x] **Step 1: 写入五个失败的渲染契约测试**

在 `backend/tests/geo_monitoring/agents/test_prompts.py` 追加：

```python
def test_classify_recommendation_prompt_defines_intent_boundaries():
    system_prompt, user_prompt, version = render_prompt(
        "classify_recommendation",
        {"answer_text": "值得优先选择。", "platform_code": "deepseek"},
    )

    assert version == "1.1.0"
    assert "不要假定具体品牌" in system_prompt
    assert "strong_recommend" in user_prompt
    assert "明确劝退或否定" in user_prompt
    assert "最小充分依据" in user_prompt


def test_assess_risk_prompt_uses_only_deterministic_metric_summary():
    system_prompt, user_prompt, version = render_prompt(
        "assess_risk",
        {
            "metrics_summary": (
                "valid_answers=10; brand_visibility=0.5; citation_rate=0.2; "
                "recommendation_rate=0.3; competitor_gap=-0.1"
            )
        },
    )

    assert version == "1.1.0"
    assert "仅依据输入的指标摘要" in system_prompt
    assert "不把缺失值当作 0" in user_prompt
    assert "不得补充指标之外的原因" in user_prompt


def test_generate_insights_prompt_preserves_metrics_and_prioritizes_actions():
    system_prompt, user_prompt, version = render_prompt(
        "generate_insights",
        {
            "metrics_summary": (
                "valid_answers=10; brand_visibility=0.5; citation_rate=0.2; "
                "recommendation_rate=0.3; competitor_gap=-0.1"
            ),
            "platform_code": "deepseek",
        },
    )

    assert version == "1.1.0"
    assert "不得重算或修改确定性指标" in system_prompt
    assert "P0" in user_prompt and "P1" in user_prompt and "P2" in user_prompt
    assert "信息不足时减少条目" in user_prompt
    assert "不得虚构信源" in user_prompt


def test_generate_brand_words_prompt_limits_candidates_to_brand_variants():
    system_prompt, user_prompt, version = render_prompt(
        "generate_brand_words",
        {
            "brand_name": "杭州宋城",
            "category": "文旅演艺",
            "official_domain": "songcn.com",
            "limit": "5",
        },
    )

    assert version == "1.1.0"
    assert "只生成能够指向同一品牌主体" in system_prompt
    assert "不得生成泛行业词" in user_prompt
    assert "首项必须是完整品牌名" in user_prompt
    assert "不得超过 5 个" in user_prompt


def test_generate_competitors_prompt_requires_comparable_real_brands():
    system_prompt, user_prompt, version = render_prompt(
        "generate_competitors",
        {
            "brand_name": "杭州宋城",
            "category": "文旅演艺",
            "region": "杭州",
            "limit": "5",
        },
    )

    assert version == "1.1.0"
    assert "直接可比" in system_prompt
    assert "不得包含目标品牌及其别名" in user_prompt
    assert "无法可靠判断时必须为 null" in user_prompt
    assert "不得超过 5 个" in user_prompt
```

- [x] **Step 2: 运行测试并确认 RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_prompts.py
```

Expected: 新增的五个测试均因当前版本仍为 `1.0.0` 或缺少约束文本而失败；原有 `generate_questions` 测试通过。

- [x] **Step 3: 最小修改五个生产模板**

将 `backend/app/geo_monitoring/agents/prompts.py` 中对应的五个条目替换为：

```python
    "classify_recommendation": PromptTemplate(
        key="classify_recommendation",
        version="1.1.0",
        system=(
            "你是 AI 应用监测分析助手。仅根据输入的回答文本判断其推荐意图，"
            "不要假定具体品牌，不引入外部背景或文本中不存在的信息。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "回答文本：\n{answer_text}\n\n"
            "输出字段：intent(strong_recommend|recommend|neutral|not_recommend|unclear)、"
            "confidence(0-1)、evidence。\n"
            "判定规则：\n"
            "1. strong_recommend：明确将品牌作为首选、最佳或强烈建议优先选择；\n"
            "2. recommend：有清晰正向建议，但不是唯一选择或没有强首选语气；\n"
            "3. neutral：仅客观介绍，或正反信息并列且没有明确推荐倾向；\n"
            "4. not_recommend：明确劝退或否定选择该品牌；\n"
            "5. unclear：文本信息不足、指代不明或无法可靠判断。\n"
            "confidence 只反映文本证据的清晰程度；evidence 提取或紧贴原文中的"
            "最小充分依据，不得补造理由。"
        ),
    ),
    "assess_risk": PromptTemplate(
        key="assess_risk",
        version="1.1.0",
        system=(
            "你是 AI 应用监测分析助手。仅依据输入的指标摘要评估品牌在指定平台的风险，"
            "不引入外部行业数据，不推断指标无法支持的原因。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "指标摘要：\n{metrics_summary}\n\n"
            "输出字段：level(low|medium|high)、topics(字符串数组)、summary。\n"
            "评估规则：\n"
            "1. 综合 valid_answers、brand_visibility、citation_rate、"
            "recommendation_rate 与 competitor_gap 判断，不另设输入中不存在的指标；\n"
            "2. 多项核心指标明显不利或竞品差距突出时提高风险等级，"
            "整体表现稳定且无明显短板时降低风险等级；\n"
            "3. 样本不足、指标缺失或为 null 时使用审慎表述，不把缺失值当作 0；\n"
            "4. topics 使用简短、去重的风险主题；summary 说明结论与指标的对应关系，"
            "不得补充指标之外的原因。"
        ),
    ),
    "generate_insights": PromptTemplate(
        key="generate_insights",
        version="1.1.0",
        system=(
            "你是 AI 应用监测分析助手。根据指定平台的指标摘要生成改进洞察，"
            "不得重算或修改确定性指标，不引入输入中不存在的事实。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "平台：{platform_code}\n"
            "指标摘要：\n{metrics_summary}\n\n"
            "输出字段：platform_summary、key_gaps(字符串数组)、"
            "suggestions(数组，每项含 priority(P0|P1|P2)、title、detail)。\n"
            "生成规则：\n"
            "1. platform_summary 概括当前表现，结论必须能由指标摘要支持；\n"
            "2. key_gaps 聚焦品牌可见度、引用率、推荐率和竞品差距，"
            "信息不足时减少条目，不为凑数编造缺口；\n"
            "3. suggestions 必须与具体缺口对应且可执行：P0 表示直接影响品牌被提及或"
            "被推荐的核心短板，P1 表示重要优化，P2 表示持续改进；\n"
            "4. 不承诺确定效果，不给出输入无法支持的精确目标值，不得虚构信源、"
            "渠道或市场事实。"
        ),
    ),
    "generate_brand_words": PromptTemplate(
        key="generate_brand_words",
        version="1.1.0",
        system=(
            "你是 AI 应用监测配置助手。根据品牌、行业和官网信息生成品牌词候选，"
            "只生成能够指向同一品牌主体的可识别写法。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "品牌名称：{brand_name}\n"
            "行业/品类：{category}\n"
            "官网：{official_domain}\n"
            "数量上限：{limit}\n\n"
            "输出字段：brand_words（字符串数组）。\n"
            "生成规则：\n"
            "1. 首项必须是完整品牌名，其余可包含常用简称、规范缩写、中英文名称或"
            "能够从官网信息合理识别的品牌写法；\n"
            "2. 不得生成泛行业词、产品描述、宣传语、竞品名称或与该品牌无明确对应"
            "关系的词；\n"
            "3. 忽略大小写和多余空白进行语义去重，按识别价值排序，不得超过 {limit} 个；\n"
            "4. 输入信息不足时宁缺毋滥，不得猜测不存在的别名。"
        ),
    ),
    "generate_competitors": PromptTemplate(
        key="generate_competitors",
        version="1.1.0",
        system=(
            "你是 AI 应用监测配置助手。根据目标品牌、行业和区域生成真实竞品候选，"
            "候选应在品类、区域或用户需求上与目标品牌直接可比。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "目标品牌：{brand_name}\n"
            "行业/品类：{category}\n"
            "区域：{region}\n"
            "数量上限：{limit}\n\n"
            "输出字段：competitors（数组，每项含 brand_name、competitor_words、"
            "official_domain 可为 null）。\n"
            "生成规则：\n"
            "1. 优先选择行业/品类、区域和用户需求上直接可比的真实品牌，"
            "按相关性从高到低排序；\n"
            "2. 不得包含目标品牌及其别名，不得把泛品类、产品型号或无法确认的名称"
            "作为竞品；\n"
            "3. competitor_words 首项为完整竞品名，其余仅补充有明确依据的简称或别名，"
            "去重且不过度扩展；\n"
            "4. official_domain 仅在能够可靠判断时填写纯域名，无法可靠判断时必须为 null，"
            "不得猜测；\n"
            "5. 候选数量不得超过 {limit} 个，信息不足时允许少于上限，禁止虚构品牌。"
        ),
    ),
```

- [x] **Step 4: 运行提示词测试并确认 GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_prompts.py
```

Expected: `6 passed`，无错误或警告。

- [x] **Step 5: 运行 Agent 与 AI 生成回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents backend\tests\geo_monitoring\test_ai_generation_api.py
```

Expected: 全部通过，五个模板仍可由现有调用方渲染并由现有 Schema 解析。

- [x] **Step 6: 检查范围并同步 CodeGraph**

Run:

```powershell
git diff -- backend/app/geo_monitoring/agents/prompts.py backend/tests/geo_monitoring/agents/test_prompts.py docs/superpowers/specs/2026-07-10-agent-prompt-polish-design.md docs/superpowers/plans/2026-07-10-agent-prompt-polish.md
codegraph status
codegraph sync
codegraph status
```

Expected: 差异仅包含本计划范围；CodeGraph 同步成功或明确报告索引问题，不改变测试结论。

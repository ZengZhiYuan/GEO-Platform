# Question Template Region Adaptation Implementation Plan

> **For agentic workers:** Execute this single task inline with Red-Green TDD; do not delegate.

**Goal:** 让问题生成在使用词库模板时，按当前请求重写 `core_keyword` 中不匹配的地域或品牌限定。

**Architecture:** 仅调整 `generate_questions` Prompt 契约，不修改词库、抽样仓储或规则兜底。`region` 优先；未传 `region` 时允许模型从包含明确地域的 `brand_name` 推断；均无法确定时去掉地域限定。

**Tech Stack:** Python、PromptTemplate、pytest

## Global Constraints

- 不修改 `rule_fallback`，其核心词当前使用 `industry`，不含地域限定。
- 不修改 `geo_prompt_library` 数据和抽样逻辑。
- 不提交、不推送，除非用户另行明确要求。

---

### Task 1: 模板核心词地域适配

**Files:**
- Modify: `backend/app/geo_monitoring/agents/prompts.py`
- Test: `backend/tests/geo_monitoring/agents/test_prompts.py`

**Interfaces:**
- Consumes: `render_prompt("generate_questions", variables)`
- Produces: `generate_questions` Prompt `1.5.0`

- [x] **Step 1: 编写失败测试**

在 Prompt 测试中断言：模板只作为主题参考；核心词优先使用 `region`；缺失时从含地域的 `brand_name` 推断；仍无法确定时去掉地域限定；不得沿用不匹配的模板品牌。

- [x] **Step 2: 运行测试确认 RED**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/agents/test_prompts.py
```

预期：新增断言因当前 Prompt 仍要求沿用模板核心词而失败。

- [x] **Step 3: 最小修改 Prompt**

将模板模式规则改为：

```text
模板仅用于参考问题主题，core_keyword 必须与当前输入一致，不得沿用模板中不匹配的地域或品牌。地域优先使用 region；region 为空或为“未知”但 brand_name 含明确地域时使用该地域；两者都无法确定时去掉地域限定。
```

同时将 Prompt 版本升级到 `1.5.0`。

- [x] **Step 4: 运行回归确认 GREEN**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/agents/test_prompts.py backend/tests/geo_monitoring/test_ai_generation_api.py
```

预期：全部通过。

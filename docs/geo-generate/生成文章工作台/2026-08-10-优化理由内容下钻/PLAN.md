# 优化理由内容下钻 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将优化理由从「复述指标的空话」升级为最多 120 字的内容下钻诊断：有具体证据时禁止只报「未提及」，服务端校验拦截空话。

**Architecture:** 仅改 `optimization_reason_prompt.py`：System Prompt 升为 `optimization_reason_v2`；选因在 common/dominant 前先排除「纯未提及」若存在具体候选；校验字数 120 + `reason_too_generic`。生成器/流水线/API/表结构不动。

**Tech Stack:** Python 3、Pydantic、既有 `parse_and_validate_reason_output`、pytest。

## Global Constraints

- 后端一律 `backend/.venv/bin/python`；pytest 环境若无 pytest-timeout 插件则不加 `--timeout`。
- 不改确定性评估、骨架分析、前端、Alembic、监测侧总文档。
- 落库仍只存最终 `optimization_reason`；候选原因不落库。
- 工作树有其他未提交改动时，**只**暂存本主题相关文件；Commit 仅当用户明确要求。
- 行为变更写入 `docs/geo-generate/FEATURE_CHANGES.md`。
- 真实 LLM 复跑须用户另授 `--allow-real-llm`，本计划默认不跑。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/services/optimization_reason_prompt.py` | Modify | v2 Prompt、120 字、下钻选因、空话校验 |
| `backend/tests/geo_generate/test_optimization_reason_prompt.py` | Modify | 版本/字数/下钻/空话单测 |
| `backend/tests/geo_generate/test_optimization_reason_generator.py` | Modify | 若夹具依赖 60 字上限则对齐 120 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 变更记录 |
| `docs/geo-generate/生成文章工作台/2026-08-10-优化理由内容下钻/SPEC.md` | Modify | 状态改为实施中/已实施；PLAN 链接 |

---

### Task 1: 字数 120 + Prompt v2 常量与文案

**Files:**
- Modify: `backend/app/geo_generate/services/optimization_reason_prompt.py`
- Test: `backend/tests/geo_generate/test_optimization_reason_prompt.py`
- Test: `backend/tests/geo_generate/test_optimization_reason_generator.py`（仅当失败时）

**Interfaces:**
- `OPTIMIZATION_REASON_PROMPT_VERSION == "optimization_reason_v2"`
- `_validate_reason_text`：`len(reason) > 120` → `reason_too_long`
- System 含下钻优先与「最多 120 个字符」；类型说明为示例、允许 `other_observed_pattern` 自分析

- [ ] **Step 1: 写失败测试（先改断言）**

在 `test_optimization_reason_prompt.py`：

```python
def test_prompt_uses_natural_language_sections_not_json_input():
    ...
    assert OPTIMIZATION_REASON_PROMPT_VERSION == "optimization_reason_v2"
    assert prompt.system.startswith("Prompt-Version: optimization_reason_v2")
    assert "最多 120 个字符" in prompt.system
    assert "下钻" in prompt.system or "不得只选" in prompt.system  # 下钻优先语义

def test_reason_accepts_exactly_120_unicode_characters():
    prefix = "各待优化平台的回答主要推荐竞品甲与竞品乙并缺少场景关联"
    # 填充至恰好 120（含句号）
    ...

def test_reason_rejects_over_120_unicode_characters():
    # 121 字符应 reason_too_long
    ...
```

将原 `test_reason_accepts_exactly_60_unicode_characters` 替换为 120 版本；原「超过 60」用例改为超过 120。

- [ ] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py::test_prompt_uses_natural_language_sections_not_json_input \
  backend/tests/geo_generate/test_optimization_reason_prompt.py::test_reason_accepts_exactly_120_unicode_characters \
  backend/tests/geo_generate/test_optimization_reason_prompt.py::test_reason_rejects_over_120_unicode_characters
```

Expected: FAIL（仍为 v1 / 60）

- [ ] **Step 3: 最小实现**

1. 版本常量与 System 首行改为 `optimization_reason_v2`。
2. System【候选原因】标明示例、可 `other_observed_pattern` 自分析；新增【下钻优先】段落（有具体模式不得只选纯未提及）。
3. 【优化理由】字数改为 120。
4. `_validate_reason_text` 阈值改为 120，错误文案同步。
5. 示例 JSON 中的理由句可略加长以示范细节（仍 ≤120）。

- [ ] **Step 4: 跑测通过**

同 Step 2 命令 + 全文件：

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
```

Expected: PASS（若 generator 因 60 夹具失败则在本任务内改为 ≤120 合法句）

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 2: 选因「下钻优先」

**Files:**
- Modify: `backend/app/geo_generate/services/optimization_reason_prompt.py`（`_validate_succeeded_output`）
- Test: `backend/tests/geo_generate/test_optimization_reason_prompt.py`

**Interfaces:**
- 辅助：`_is_pure_absence_cause(cand: CandidateCause) -> bool`（`cause_type == "brand_absence"` 或 cause 文本仅表达未提及/很少提及且无其它细节）
- 选因作用域：若 `candidate_causes` 中存在非纯未提及候选，则 common/dominant/`_best_indexes` **仅在具体候选上**计算；选中纯未提及 → `selection_invalid`
- 若全部为纯未提及，行为同 v1（允许兜底）

- [ ] **Step 1: 写失败测试**

```python
def test_parse_rejects_brand_absence_when_specific_common_exists():
    """有共同具体原因时不得选 brand_absence。"""
    ctx = _base_issue_context()
    raw = _succeeded_output(
        cause_type="brand_absence",
        cause="回答未提及目标品牌",
        optimization_reason="各待优化平台的回答均未提及目标品牌。",
        selected_cause_index=0,
        extra_candidates=[{
            "cause_type": "competitor_focus",
            "cause": "回答主要推荐竞品甲",
            "platform_codes": ["deepseek", "doubao"],
            "evidence_observation_ids": [90001, 90002],
        }],
    )
    # index 0 = absence, 应失败；改 selected 到具体候选应成功（另测）

def test_parse_prefers_specific_dominant_over_absence_common():
    """具体候选仅 dominant 覆盖时，不得因 absence 全覆盖而锁死选 absence。"""
    ...

def test_parse_allows_brand_absence_when_only_absence_candidates():
    """无下钻候选时允许兜底未提及。"""
    ...
```

- [ ] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py::test_parse_rejects_brand_absence_when_specific_common_exists \
  backend/tests/geo_generate/test_optimization_reason_prompt.py::test_parse_prefers_specific_dominant_over_absence_common \
  backend/tests/geo_generate/test_optimization_reason_prompt.py::test_parse_allows_brand_absence_when_only_absence_candidates
```

Expected: FAIL

- [ ] **Step 3: 最小实现**

在 `_validate_succeeded_output` 中，于 common/dominant 分支前：

```python
specific_indexes = [i for i, c in enumerate(candidates) if not _is_pure_absence_cause(c)]
selection_pool = specific_indexes if specific_indexes else list(range(len(candidates)))
# common_indexes / dominant 计算改为只遍历 selection_pool
if specific_indexes and _is_pure_absence_cause(selected):
    errors.append(ReasonValidationError("selection_invalid", "存在具体原因候选时不得选择纯未提及"))
```

更新既有「存在共同原因时不得 dominant」逻辑：此处的「共同原因」指 **selection_pool 内** 的共同候选。

- [ ] **Step 4: 跑测通过**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
```

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 3: 空话理由 `reason_too_generic`

**Files:**
- Modify: `backend/app/geo_generate/services/optimization_reason_prompt.py`
- Test: `backend/tests/geo_generate/test_optimization_reason_prompt.py`

**Interfaces:**
- `_validate_reason_generic(reason, *, selected: CandidateCause, candidates: Sequence[CandidateCause]) -> list[ReasonValidationError]`
- 当存在具体候选，或选中为具体原因时：若理由匹配空话模板（仅未提及 / 仅中性 / 仅褒贬不一、无可区分细节）→ `reason_too_generic`
- 当仅有纯未提及候选且选中为兜底时：**不**因空话模板拒绝（允许「各待优化平台的回答均未提及目标品牌。」）

可区分细节启发式（满足任一即非空话）：理由中出现与输入可对齐的专名片段、或含「推荐」「关联」「信源」「官方」「场景」等下钻动词/名词且不只是模板句。实现宜保守：先拦明确模板，模板外默认放过。

- [ ] **Step 1: 写失败测试**

```python
def test_parse_rejects_generic_absence_reason_when_specific_selected():
    raw = _succeeded_output(
        optimization_reason="各待优化平台的回答均未提及目标品牌。",
        # selected competitor_focus
    )
    # expect reason_too_generic

def test_parse_rejects_generic_sentiment_only_reason():
    ...

def test_parse_allows_generic_absence_when_fallback_only():
    # 仅 brand_absence 候选 + 空话句 → 通过
    ...
```

- [ ] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py -k "generic"
```

Expected: FAIL

- [ ] **Step 3: 最小实现**

在 `_validate_succeeded_output` 于理由文本校验后调用 `_validate_reason_generic`。

- [ ] **Step 4: 跑测通过**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 4: 文档收尾

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-10-优化理由内容下钻/SPEC.md`（状态 → 已实施；PLAN 链接）

- [ ] **Step 1: 写 FEATURE_CHANGES 条目**

摘要：优化理由 Prompt v2；120 字；下钻选因；`reason_too_generic`；影响 `optimization_reason_prompt.py` 与对应测试；无 API/迁移。

- [ ] **Step 2: 更新 SPEC 状态头**

- [ ] **Step 3: 局部文档检查**

目录命名、SPEC/PLAN 齐全、内部链接、`git diff --check` 本主题文件。

- [ ] **Step 4: 回归命令**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

---

## Spec coverage checklist

| SPEC 项 | Task |
| --- | --- |
| D3 120 字 | Task 1 |
| D5/D7 示例类型 + v2 | Task 1 |
| D4/§5.1 下钻选因 | Task 2 |
| §5.2–5.3 空话拒绝与兜底 | Task 3 |
| D6/D8/D9 落库与兼容 | 无代码（不改） |
| FEATURE_CHANGES / 文档 | Task 4 |
| 真实 LLM 复跑 | 不在本计划（需另授权） |

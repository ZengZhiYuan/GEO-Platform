# geo_generate 分层分包治理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 按任务逐条执行。步骤用 `- [ ]` 复选框跟踪。

**契约真源:** [`SPEC.md`](./SPEC.md)

> **执行后记（2026-08-12）：** Task 2 / Task 4 中「以 `agents/skeleton_prompts.py` 为骨架 Prompt 唯一事实源」的前提已过时——该文件已于提交 `26afaf1` 并入 `services/prompts.py`。按用户决策接受现状：`services/prompts.py` 为骨架 Agent Prompt 唯一事实源，`agents/skeleton_prompts.py` 不得复活；Task 4 拆分后 `services/prompts.py` 保留骨架段落、不删除。下述 Task 2 / Task 4 步骤中与这一决策相反的指令已在实际执行时按 [`SPEC.md`](./SPEC.md) 调整，最终实现以 SPEC 与 `backend/tests/geo_generate/test_layering_boundaries.py` 守护断言为准。

**Goal:** 消除 `repositories/base.py` 死代码与 `agents/skeleton_prompts.py` 重复（P0）；修正 `schemas → services` 反向依赖并拆分 `services/prompts.py` 上帝模块到各消费域（P1-3/P1-4）；把 `article_generation` / `optimization` / `skeleton` 三组扁平文件收敛为子包（P1-5）。全程不改变对外行为。

**Architecture:** 纯结构重构，无新增业务逻辑、无 DB/API 契约变化。每个任务遵循"先写/改分层守护测试证明当前结构违规（Red）→ 最小化迁移代码 → 测试转绿（Green）"的节奏；`test_layering_boundaries.py` 是贯穿全计划的常驻回归测试，逐任务追加断言。

**Tech Stack:** Python 3.14、pytest、`backend/.venv`。

## Global Constraints

- 所有后端命令必须使用 `backend/.venv/bin/python`（禁止系统 Python）。
- 纯重构：不新增/修改任何业务行为、API 响应、DB 结构；`git diff` 中不应出现逻辑变化，只有文件位置与 import 路径变化（P0-2/P1-3 涉及的函数级搬家除外，搬家时逐字保留函数体）。
- 不保留旧模块路径的转发 shim；调用方一次性改为新路径。
- 每个任务改完立即跑对应范围测试，全部任务完成后跑一次 `backend/tests/geo_generate` + `backend/tests/worker` + `backend/tests/scheduler` 全量回归。
- 后台执行单元测试时最大超时 60s（`--timeout=60`），避免任务卡死。
- 未获用户明确要求时不 `git commit` / 不创建分支。
- 完成时按 SPEC §6 处理 `FEATURE_CHANGES.md`（默认不追加条目）。

## File Structure

| 路径 | 处理 |
| --- | --- |
| `backend/app/geo_generate/repositories/base.py` | 删除 |
| `backend/app/geo_generate/agents/skeleton_prompts.py` | 保留为唯一事实源，无需改内容 |
| `backend/app/geo_generate/agents/skeleton_agent.py` | 改 Prompt 函数 import 来源 |
| `backend/app/geo_generate/services/skeleton_pipeline.py` → `services/skeleton/pipeline.py` | 改 `SKELETON_PROMPT_VERSION` import 来源 + 子包化 |
| `backend/app/geo_generate/services/error_summary.py` | 删除 `project_error_summary_message` |
| `backend/app/geo_generate/schemas/common.py` | 新增 `project_error_summary_message` |
| `backend/app/geo_generate/services/prompts.py` | 拆分后删除 |
| `backend/app/geo_generate/services/knowledge_prompt.py` | 新增 |
| `backend/app/geo_generate/services/competitor_prompt.py` | 新增 |
| `backend/app/geo_generate/services/article_generation{,_context,_prompt}.py` → `services/article_generation/{service,context,prompt}.py` | 子包化 |
| `backend/app/geo_generate/services/optimization_analysis.py`、`optimization_reason.py`、`optimization_reason_evidence.py`、`optimization_reason_prompt.py` → `services/optimization/{analysis,reason,reason_evidence,reason_prompt}.py` | 子包化 |
| `backend/app/geo_generate/services/skeleton_citations.py`、`skeleton_classification.py` → `services/skeleton/{citations,classification}.py` | 子包化 |
| `backend/tests/geo_generate/test_layering_boundaries.py` | 新增，贯穿全计划 |
| `backend/app/worker/actors/{article_generation,optimization_analysis,skeleton_analysis}.py`、`backend/app/api` 下相关 router、`backend/scripts/run_*.py`、`backend/tests/geo_generate/**` | 同步 import 路径 |

---

### Task 1：删除 `repositories/base.py` 死代码（P0-1）

**Files:**
- Add: `backend/tests/geo_generate/test_layering_boundaries.py`
- Delete: `backend/app/geo_generate/repositories/base.py`

- [ ] **Step 1: 新增分层守护测试文件，写入第一条断言**

```python
"""geo_generate 分层边界守护测试：防止本轮治理的问题回归。"""

from __future__ import annotations

from pathlib import Path

GEO_GENERATE_ROOT = Path(__file__).resolve().parents[2] / "app" / "geo_generate"


def test_repositories_base_module_removed():
    """repositories/base.py 曾引用不存在的 app.geo_monitoring.repositories.base，属死代码，应已删除。"""
    assert not (GEO_GENERATE_ROOT / "repositories" / "base.py").exists()
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py::test_repositories_base_module_removed
```

Expected: 失败（文件仍存在）。

- [ ] **Step 3: 删除文件**

```bash
git rm backend/app/geo_generate/repositories/base.py
```

- [ ] **Step 4: 确认无残留引用 + 跑测试 Green**

```bash
grep -rn "geo_generate\.repositories\.base\|repositories import base" backend/app backend/tests backend/scripts
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py
```

Expected: grep 无匹配；测试通过。

---

### Task 2：消除骨架 Agent Prompt 重复（P0-2）

**Files:**
- Modify: `backend/tests/geo_generate/test_layering_boundaries.py`
- Modify: `backend/app/geo_generate/agents/skeleton_agent.py`
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Modify: `backend/app/geo_generate/services/prompts.py`

- [ ] **Step 1: 追加分层守护测试**

```python
def test_skeleton_agent_prompt_single_source():
    """骨架 Agent Prompt 唯一事实源是 agents/skeleton_prompts.py，禁止 services.prompts 重复定义。"""
    agent_src = (GEO_GENERATE_ROOT / "agents" / "skeleton_agent.py").read_text(encoding="utf-8")
    assert "services.prompts" not in agent_src, "skeleton_agent 不应从 services.prompts 导入 Prompt"

    prompts_src = (GEO_GENERATE_ROOT / "services" / "prompts.py").read_text(encoding="utf-8")
    assert "build_skeleton_system_prompt" not in prompts_src, "骨架 Agent Prompt 不应在 services/prompts.py 重复定义"
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py::test_skeleton_agent_prompt_single_source
```

Expected: 失败（`skeleton_agent.py` 仍 import `services.prompts`；`services/prompts.py` 仍含 `build_skeleton_system_prompt`）。

- [ ] **Step 3: 修正 `agents/skeleton_agent.py` 的 import 来源**

把：

```python
from app.geo_generate.services.prompts import (
    build_skeleton_invalid_output_prompt,
    build_skeleton_missing_urls_prompt,
    build_skeleton_system_prompt,
    build_skeleton_user_prompt,
)
```

改为（保留原调用点名字不变，用 `as` 别名对齐）：

```python
from app.geo_generate.agents.skeleton_prompts import (
    build_invalid_output_prompt as build_skeleton_invalid_output_prompt,
    build_missing_urls_prompt as build_skeleton_missing_urls_prompt,
    build_system_prompt as build_skeleton_system_prompt,
    build_user_prompt as build_skeleton_user_prompt,
)
```

- [ ] **Step 4: 修正 `services/skeleton_pipeline.py` 的 `SKELETON_PROMPT_VERSION` 来源**

```python
from app.geo_generate.agents.skeleton_prompts import SKELETON_PROMPT_VERSION
```

- [ ] **Step 5: 从 `services/prompts.py` 删除骨架 Agent 段落**

删除 `# 骨架分析 Agent` 分节：`SKELETON_PROMPT_VERSION`、`_SYSTEM_PROMPT_TEMPLATE`、`build_skeleton_system_prompt`、`build_skeleton_user_prompt`、`build_skeleton_missing_urls_prompt`、`build_skeleton_invalid_output_prompt`。

- [ ] **Step 6: 跑测试 Green + 骨架相关回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py \
  backend/tests/geo_generate/skeleton \
  --timeout=60
```

---

### Task 3：消除 `schemas → services` 反向依赖（P1-3）

**Files:**
- Modify: `backend/tests/geo_generate/test_layering_boundaries.py`
- Modify: `backend/app/geo_generate/schemas/common.py`
- Modify: `backend/app/geo_generate/services/error_summary.py`
- Modify: `backend/scripts/geo_generate/run_skeleton_analysis_project.py`

- [ ] **Step 1: 追加分层守护测试**

```python
def test_schemas_do_not_import_services():
    """schemas 是底层 DTO 层，禁止依赖 services（避免与 services→schemas 形成双向耦合）。"""
    schemas_dir = GEO_GENERATE_ROOT / "schemas"
    offenders = []
    for path in schemas_dir.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "geo_generate.services" in text:
            offenders.append(path.name)
    assert offenders == [], f"schemas 不应依赖 services: {offenders}"
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py::test_schemas_do_not_import_services
```

Expected: 失败（`schemas/common.py` 命中 `offenders`）。

- [ ] **Step 3: 迁移 `project_error_summary_message`**

`schemas/common.py`：在文件顶部新增函数定义（替代原 import）：

```python
from typing import Any


def project_error_summary_message(value: Any) -> str | None:
    """对外只投影 message 字符串；兼容未迁完的纯文本。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        message = value.get("message")
        if isinstance(message, str):
            return message
        return None
    return None
```

删除 `from app.geo_generate.services.error_summary import project_error_summary_message`。

`services/error_summary.py`：删除 `project_error_summary_message` 函数体（`build_error_summary`、`legacy_text_to_error_summary`、常量保留不变）。

`backend/scripts/geo_generate/run_skeleton_analysis_project.py`：

```python
from app.geo_generate.schemas.common import project_error_summary_message
```

- [ ] **Step 4: 跑测试 Green + 受影响回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py \
  backend/tests/geo_generate/test_error_summary.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py
```

---

### Task 4：拆分 `services/prompts.py` 到各消费域（P1-4）

**Files:**
- Modify: `backend/tests/geo_generate/test_layering_boundaries.py`
- Modify: `backend/app/geo_generate/services/article_generation_prompt.py`
- Modify: `backend/app/geo_generate/services/optimization_reason_prompt.py`
- Add: `backend/app/geo_generate/services/knowledge_prompt.py`
- Add: `backend/app/geo_generate/services/competitor_prompt.py`
- Modify: `backend/app/geo_generate/services/skeleton_classification.py`
- Modify: `backend/app/geo_generate/services/article_generation.py`
- Modify: `backend/app/geo_generate/services/optimization_reason.py`
- Modify: `backend/app/geo_generate/services/knowledge.py`
- Modify: `backend/app/geo_generate/services/competitors.py`
- Delete: `backend/app/geo_generate/services/prompts.py`

- [ ] **Step 1: 追加分层守护测试**

```python
def test_prompts_god_module_removed():
    """services/prompts.py 曾聚合 5 个子域的 Prompt，应已按域拆分并删除。"""
    assert not (GEO_GENERATE_ROOT / "services" / "prompts.py").exists()
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py::test_prompts_god_module_removed
```

Expected: 失败（文件仍存在）。

- [ ] **Step 3a: 文章生成 Prompt 并入 `article_generation_prompt.py`**

把 `services/prompts.py` 中「文章生成」分节（`ARTICLE_GENERATION_PROMPT_VERSION`、`ARTICLE_GENERATION_SYSTEM_PROMPT`、`ArticleGenerationPrompts`、`_json_block`、`_strip_reason_prompt_from_snapshot`、`_section`、`build_article_generation_prompts`）整体移入 `article_generation_prompt.py`，替换文件顶部的 `from app.geo_generate.services.prompts import (...)` 转发。`article_generation.py` 的 import 路径不变（本来就指向 `article_generation_prompt`）。

- [ ] **Step 3b: 优化理由 Prompt 并入 `optimization_reason_prompt.py`**

把「优化理由」分节（`OPTIMIZATION_REASON_*`、`ReasonPrompt`、`ReasonPromptBuildError`、`check_reason_prompt_length`、`build_reason_prompts`、`build_reason_retry_user_prompt`、`_observations_from_context`、`_stable_boundary`、`_render_*`、`_format_*`）整体移入 `optimization_reason_prompt.py`，替换其顶部的转发 import。同步修正 `services/optimization_reason.py` 中：

```python
from app.geo_generate.services.optimization_reason_prompt import (
    OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
    ReasonModelOutput,
    ReasonOutputValidationError,
    ReasonPromptBuildError,
    build_reason_prompts,
    build_reason_retry_user_prompt,
    check_reason_prompt_length,
    validate_reason_model_output,
)
```

注意 `optimization_reason_prompt.py` 内部原有的 `_observations_from_context` 与新迁入的同名私有函数重复，迁移时保留一份（对比两处实现，确认语义一致后只留一份，避免同名覆盖引发歧义）。

- [ ] **Step 3c: 品牌知识 AI 归纳 Prompt 新建 `knowledge_prompt.py`**

新增文件，内容为「品牌知识 AI 归纳」分节（`AI_SUMMARIZE_SYSTEM_PROMPT`、`AI_SUMMARIZE_MAX_USER_PROMPT_CHARS`、`build_ai_summarize_user_prompt`）。`services/knowledge.py` 的 import 改为：

```python
from app.geo_generate.services.knowledge_prompt import (
    AI_SUMMARIZE_SYSTEM_PROMPT,
    build_ai_summarize_user_prompt,
)
```

- [ ] **Step 3d: 竞品别名 Prompt 新建 `competitor_prompt.py`**

新增文件，内容为「竞品别名」分节（`COMPETITOR_ALIAS_SYSTEM_PROMPT`、`build_competitor_alias_user_prompt`）。`services/competitors.py` 的 import 相应调整。

- [ ] **Step 3e: 骨架 URL 分类 Prompt 并入 `skeleton_classification.py`**

把「骨架 URL 文章类型分类」分节（`CLASSIFICATION_PROMPT_VERSION`、`CLASSIFICATION_QUOTED_TEXT_PROMPT_SAMPLES`、`build_classification_system_prompt`、`build_classification_user_prompt`、`build_classification_correction_user_prompt`）直接并入 `skeleton_classification.py`，删除该文件顶部对 `services.prompts` 的 import。

- [ ] **Step 4: 确认 `services/prompts.py` 已清空并删除**

```bash
git rm backend/app/geo_generate/services/prompts.py
grep -rn "geo_generate\.services\.prompts\b" backend/app backend/tests backend/scripts
```

Expected: grep 无匹配。

- [ ] **Step 5: 跑测试 Green + 各消费域回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/skeleton \
  -k "knowledge or competitor or ai_summar or alias"
```

---

### Task 5：`article_generation` / `optimization` / `skeleton` 子包化（P1-5）

**Files:** 见 SPEC §4.3 映射表；调用方覆盖 `backend/app/api/`、`backend/app/worker/actors/`、`backend/scripts/`、`backend/tests/geo_generate/**`。

- [ ] **Step 1: 追加分层守护测试**

```python
def test_services_subpackages_exist():
    """article_generation / optimization / skeleton 三组文件应已收敛为子包。"""
    services_dir = GEO_GENERATE_ROOT / "services"
    for expected in (
        "article_generation/service.py",
        "article_generation/context.py",
        "article_generation/prompt.py",
        "optimization/analysis.py",
        "optimization/reason.py",
        "optimization/reason_evidence.py",
        "optimization/reason_prompt.py",
        "skeleton/pipeline.py",
        "skeleton/citations.py",
        "skeleton/classification.py",
    ):
        assert (services_dir / expected).exists(), f"缺少子包文件: {expected}"

    for legacy in (
        "article_generation.py",
        "article_generation_context.py",
        "article_generation_prompt.py",
        "optimization_analysis.py",
        "optimization_reason.py",
        "optimization_reason_evidence.py",
        "optimization_reason_prompt.py",
        "skeleton_pipeline.py",
        "skeleton_citations.py",
        "skeleton_classification.py",
    ):
        assert not (services_dir / legacy).exists(), f"旧顶层模块应已删除: {legacy}"
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py::test_services_subpackages_exist
```

- [ ] **Step 3: `article_generation` 子包化**

```bash
mkdir -p backend/app/geo_generate/services/article_generation
touch backend/app/geo_generate/services/article_generation/__init__.py
git mv backend/app/geo_generate/services/article_generation.py backend/app/geo_generate/services/article_generation/service.py
git mv backend/app/geo_generate/services/article_generation_context.py backend/app/geo_generate/services/article_generation/context.py
git mv backend/app/geo_generate/services/article_generation_prompt.py backend/app/geo_generate/services/article_generation/prompt.py
```

全仓库替换旧模块路径（macOS `sed -i ''`）：

```bash
grep -rl "geo_generate\.services\.article_generation_context" backend/app backend/tests backend/scripts | \
  xargs sed -i '' 's/geo_generate\.services\.article_generation_context/geo_generate.services.article_generation.context/g'
grep -rl "geo_generate\.services\.article_generation_prompt" backend/app backend/tests backend/scripts | \
  xargs sed -i '' 's/geo_generate\.services\.article_generation_prompt/geo_generate.services.article_generation.prompt/g'
grep -rl "geo_generate\.services\.article_generation\b" backend/app backend/tests backend/scripts | \
  xargs sed -i '' 's/geo_generate\.services\.article_generation\b/geo_generate.services.article_generation.service/g'
```

三条替换按「更长/更具体路径先替换」的顺序执行，避免 `article_generation_context` 被前缀规则误伤成 `article_generation.service_context`。执行后人工 review 一遍 `git diff`，确认包内互相引用（如 `article_generation/service.py` 内部 import `context`/`prompt`）也已正确改为包内相对全路径。

跑受影响测试：

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/worker/test_analysis_actor.py -k article_generation
```

- [ ] **Step 4: `optimization` 子包化**

同 Step 3 手法：

```bash
mkdir -p backend/app/geo_generate/services/optimization
touch backend/app/geo_generate/services/optimization/__init__.py
git mv backend/app/geo_generate/services/optimization_analysis.py backend/app/geo_generate/services/optimization/analysis.py
git mv backend/app/geo_generate/services/optimization_reason.py backend/app/geo_generate/services/optimization/reason.py
git mv backend/app/geo_generate/services/optimization_reason_evidence.py backend/app/geo_generate/services/optimization/reason_evidence.py
git mv backend/app/geo_generate/services/optimization_reason_prompt.py backend/app/geo_generate/services/optimization/reason_prompt.py
```

替换顺序（长路径优先）：`optimization_reason_evidence` → `optimization_reason_prompt` → `optimization_reason`（不含 `_evidence`/`_prompt` 后缀）→ `optimization_analysis`。

跑受影响测试（optimization 集群引用面最广，需完整跑一遍 geo_generate + worker 相关用例）：

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate -k "optimization" \
  backend/tests/worker/test_analysis_actor.py
```

- [ ] **Step 5: `skeleton` 子包化**

```bash
mkdir -p backend/app/geo_generate/services/skeleton
touch backend/app/geo_generate/services/skeleton/__init__.py
git mv backend/app/geo_generate/services/skeleton_pipeline.py backend/app/geo_generate/services/skeleton/pipeline.py
git mv backend/app/geo_generate/services/skeleton_citations.py backend/app/geo_generate/services/skeleton/citations.py
git mv backend/app/geo_generate/services/skeleton_classification.py backend/app/geo_generate/services/skeleton/classification.py
```

替换顺序：`skeleton_citations` → `skeleton_classification` → `skeleton_pipeline`。

跑受影响测试：

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton \
  backend/tests/worker -k skeleton
```

- [ ] **Step 6: 跑分层守护测试 Green**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_layering_boundaries.py
```

---

### Task 6：收尾 — 全量回归与文档检查

**Files:** 无代码改动，仅验证与（可选）`FEATURE_CHANGES.md`。

- [ ] **Step 1: 全量回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate \
  backend/tests/worker \
  backend/tests/scheduler
```

- [ ] **Step 2: 验收项 1/2 复核**

```bash
grep -rn "geo_generate\.repositories\.base\|geo_generate\.services\.prompts\b\|geo_generate\.services\.article_generation_context\|geo_generate\.services\.article_generation_prompt\b\|geo_generate\.services\.optimization_analysis\b\|geo_generate\.services\.optimization_reason\b\|geo_generate\.services\.optimization_reason_evidence\|geo_generate\.services\.optimization_reason_prompt\b\|geo_generate\.services\.skeleton_pipeline\b\|geo_generate\.services\.skeleton_citations\|geo_generate\.services\.skeleton_classification\b" \
  backend/app backend/tests backend/scripts
```

Expected: 无匹配。

- [ ] **Step 3: `git status` / `git diff --check` 核查无关改动与编码问题**

```bash
git status --short
git diff --check
```

- [ ] **Step 4: 按 SPEC §6 处理 `FEATURE_CHANGES.md`**

默认不追加条目（本次无对外行为变化）；若评审要求留痕，补充一条"内部重构说明"性质的简短条目，注明"仅模块结构调整，无 API/行为变化"。

- [ ] **Step 5: 局部目录检查（`docs/geo-generate/` 规范自检）**

确认本主题目录命名 `2026-08-11-分层分包治理` 符合 `YYYY-MM-DD-中文功能名` 规范；`SPEC.md`/`PLAN.md` 齐全；内部引用（SPEC ↔ PLAN 互链）有效。

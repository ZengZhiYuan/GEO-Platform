# geo_generate 分层分包治理 · 规格说明书

## 1. 背景与目标

对 `backend/app/geo_generate/` 的分层分包做代码审阅，发现两类问题：

1. **实质缺陷（P0）**：`repositories/base.py` 引用一个不存在的模块（`app.geo_monitoring.repositories.base`），属于死代码 + 断链 import；`agents/skeleton_prompts.py` 与 `services/prompts.py` 中的骨架 Agent Prompt 内容逐字重复，前者全仓库零引用，是被遗留的重复事实源。
2. **分层/分包不合理（P1）**：`schemas/common.py` 反向依赖 `services/error_summary.py`，与 `services` 反过来依赖 `schemas` 形成包级双向耦合；`services/prompts.py`（831 行）是横跨品牌知识 AI 归纳、竞品别名、优化理由、文章生成、骨架 URL 分类、骨架 Agent 六个子域的"上帝模块"，且已经出现为了避免运行时环依赖而用 `TYPE_CHECKING` 打补丁的症状；`article_generation` / `optimization` / `skeleton` 三组本质上是同一子域的多个文件（如 `optimization_analysis.py` + `optimization_reason.py` + `optimization_reason_evidence.py` + `optimization_reason_prompt.py`），却仍以扁平前缀命名散落在 `services/` 根目录下，没有收敛为子包。

**目标：** 消除 P0 缺陷，修正 P1 中的分层反向依赖与文件聚合问题，使 `geo_generate` 的物理文件结构与其逻辑子域边界一致；不改变任何对外可观察行为。

## 2. 范围

### 2.1 包含

- **P0-1** 删除 `repositories/base.py`（死代码 + 断链 import，无任何调用方）。
- **P0-2** 消除骨架 Agent Prompt 重复：**2026-08-12 决策调整**——本计划撰写时假设 `agents/skeleton_prompts.py` 为唯一事实源，但该文件已于 2026-08-11 提交 `26afaf1` 并入 `services/prompts.py`（同一收口方向已消除重复）。按用户决策接受现状：以 `services/prompts.py` 为唯一事实源，`agents/skeleton_prompts.py` 不得复活；`agents/skeleton_agent.py`、`services/skeleton_pipeline.py` 的 import 保持指向 `services.prompts` 不变。
- **P1-3** 消除 `schemas → services` 反向依赖：把纯投影函数 `project_error_summary_message` 从 `services/error_summary.py` 移入 `schemas/common.py`；`services/error_summary.py` 中其余函数（`build_error_summary`、`legacy_text_to_error_summary` 等）保持不变，因其只被 `services` 层消费，不构成反向依赖。
- **P1-4** 拆分 `services/prompts.py`：按消费域把 Prompt 文案与拼装函数分别归位到 `article_generation_prompt.py`、`optimization_reason_prompt.py`（已存在，当前只做转发）、新增的 `knowledge_prompt.py`、`competitor_prompt.py`、`skeleton_classification.py`；骨架 Agent 段落按决策保留在 `services/prompts.py`（不删除该文件，其余 5 个子域段落全部迁出）。
- **P1-5** 把 `article_generation` / `optimization` / `skeleton` 三组已拆散的多文件收敛为 Python 子包：`services/article_generation/`、`services/optimization/`、`services/skeleton/`（具体映射见第 4 节）。
- 新增分层守护测试（fitness function），覆盖上述问题的回归防护：`repositories/base.py` 已删除且不得复活；`agents/skeleton_prompts.py` 不得存在（骨架 Prompt 唯一事实源在 `services/prompts.py`）；`schemas` 不得导入 `services`；`services/prompts.py` 仅含骨架 Agent 段落，不得重新聚合其余 5 个子域；三组文件保持子包形态。
- 同步受影响的 import 路径：`api/`、`worker/actors/`、`scripts/`、`tests/geo_generate/` 中所有引用旧模块路径的位置。

### 2.2 不包含

- P2 项：`paginate` 复用来源（本应指向 `app.core.response`）、`agents/` 包内聚性拆分（通用抓取基础设施 vs 骨架专属 Agent）。留作后续独立评估，本次不做。
- `optimization_analysis.py` 单文件内部（1337 行）的职责级再拆分（severity 判定 / issue 构建 / 分析编排 / 批次调度）。本次只做物理归位到子包，不做单文件内部函数级重构。
- `models.py` 单文件拆分。与 `geo_monitoring/models.py` 现有约定一致（单文件覆盖全部聚合），不在本次范围。
- 任何 API 契约、Pydantic schema 字段、数据库结构、Alembic migration、Worker/Scheduler 业务行为变更。
- 前端不涉及。

## 3. 决策

| 决策点 | 结论 |
| --- | --- |
| 骨架 Agent Prompt 唯一事实源 | `services/prompts.py`（按 2026-08-12 用户决策接受现状；`agents/skeleton_prompts.py` 已于 `26afaf1` 并入 services 侧，不得复活） |
| `project_error_summary_message` 归属 | 移入 `schemas/common.py`（供 `ErrorSummaryApi` Annotated 校验器直接使用，不再跨层引用 `services`） |
| `services/prompts.py` 拆分粒度 | 已有伴生 `_prompt.py` 文件（`article_generation_prompt.py`、`optimization_reason_prompt.py`）的域，内容直接并入；无伴生文件的域（AI 归纳、竞品别名）新增伴生 `_prompt.py` 文件；骨架 URL 分类内容并入 `skeleton_classification.py`（该文件本身即分类唯一实现，无需再拆文件） |
| `article_generation` / `optimization` / `skeleton` 子包化 | 转为真正的 Python 子包，文件按第 4 节映射迁移；不做能力变更 |
| 兼容策略 | 不保留任何旧模块路径的转发 shim（不新增"平行事实源"）；全部调用方直接改为新路径，一次性收口 |
| 回归防护 | 新增 `backend/tests/geo_generate/test_layering_boundaries.py` 作为分层边界的常驻回归测试 |
| 验证方式 | 无对外行为变化的纯重构：Red-Green 体现在"先证明分层守护测试失败 → 迁移 → 转绿"，而非业务用例覆盖；其余步骤以现有回归测试保持全绿为验收标准 |

## 4. 目标结构

### 4.1 P0/P1-3 单文件级变更

| 旧路径 | 处理 |
| --- | --- |
| `repositories/base.py` | 删除 |
| `services/prompts.py`（骨架 Agent 部分：`_SYSTEM_PROMPT_TEMPLATE`、`build_skeleton_system_prompt` 等 4 个函数、`SKELETON_PROMPT_VERSION`） | 保留为唯一事实源（按 2026-08-12 用户决策），其余 5 个子域段落迁出 |
| `services/error_summary.py::project_error_summary_message` | 移入 `schemas/common.py` |

### 4.2 P1-4 Prompt 拆分归位

| `services/prompts.py` 中的内容 | 归位目标 | 消费方 |
| --- | --- | --- |
| 品牌知识 AI 归纳（`AI_SUMMARIZE_*`、`build_ai_summarize_user_prompt`） | 新增 `services/knowledge_prompt.py` | `services/knowledge.py` |
| 竞品别名（`COMPETITOR_ALIAS_SYSTEM_PROMPT`、`build_competitor_alias_user_prompt`） | 新增 `services/competitor_prompt.py` | `services/competitors.py` |
| 优化理由（`OPTIMIZATION_REASON_*`、`ReasonPrompt`、`build_reason_prompts`、`build_reason_retry_user_prompt`、`check_reason_prompt_length`） | 并入 `services/optimization_reason_prompt.py`（子包化后为 `services/optimization/reason_prompt.py`） | `services/optimization_reason.py` |
| 文章生成（`ARTICLE_GENERATION_*`、`ArticleGenerationPrompts`、`build_article_generation_prompts`） | 并入 `services/article_generation_prompt.py`（子包化后为 `services/article_generation/prompt.py`） | `services/article_generation.py` |
| 骨架 URL 分类（`CLASSIFICATION_*`、`build_classification_*`） | 并入 `services/skeleton_classification.py`（子包化后为 `services/skeleton/classification.py`） | 同文件内部 |
| 骨架 Agent（见 4.1） | 保留在 `services/prompts.py`（唯一事实源），`agents/skeleton_prompts.py` 不得复活 | `agents/skeleton_agent.py`、`services/skeleton/pipeline.py`（子包化后） |

拆分完成：`services/prompts.py` 仅保留骨架 Agent 段落，其余 5 个子域段落全部迁出，该文件不删除。

### 4.3 P1-5 子包化

| 旧路径 | 新路径 |
| --- | --- |
| `services/article_generation.py` | `services/article_generation/service.py` |
| `services/article_generation_context.py` | `services/article_generation/context.py` |
| `services/article_generation_prompt.py` | `services/article_generation/prompt.py` |
| `services/optimization_analysis.py` | `services/optimization/analysis.py` |
| `services/optimization_reason.py` | `services/optimization/reason.py` |
| `services/optimization_reason_evidence.py` | `services/optimization/reason_evidence.py` |
| `services/optimization_reason_prompt.py` | `services/optimization/reason_prompt.py` |
| `services/skeleton_pipeline.py` | `services/skeleton/pipeline.py` |
| `services/skeleton_citations.py` | `services/skeleton/citations.py` |
| `services/skeleton_classification.py` | `services/skeleton/classification.py` |

不设 `__init__.py` 转发门面：调用方直接 `from app.geo_generate.services.article_generation.service import ...` 等，与仓库现有"显式全路径 import、无 `__all__` 门面"的一贯风格保持一致。三个新增 `__init__.py` 仅保留模块 docstring，不做 re-export。

## 5. 验收

1. `git grep` 确认以下路径在代码库中不再出现：`repositories.base`（geo_generate 下）、`services.article_generation_context`、`services.article_generation_prompt`（作为独立顶层模块）、`services.optimization_analysis`、`services.optimization_reason`、`services.optimization_reason_evidence`、`services.optimization_reason_prompt`（作为独立顶层模块）、`services.skeleton_pipeline`、`services.skeleton_citations`、`services.skeleton_classification`（作为独立顶层模块）。`services.prompts` 仅允许骨架域消费方（`agents/skeleton_agent.py`、`services/skeleton/pipeline.py` 及对应测试）引用，其余 5 个子域不得再引用。
2. `SKELETON_PROMPT_VERSION`、`OPTIMIZATION_REASON_SYSTEM_PROMPT`、`ARTICLE_GENERATION_SYSTEM_PROMPT`、`CLASSIFICATION_PROMPT_VERSION` 等常量在全仓库只有一处定义。
3. 新增 `test_layering_boundaries.py` 全绿，且能在还原任一问题时转红（人工验证一次即可，不必保留验证脚本）。
4. `backend/tests/geo_generate`、`backend/tests/worker`、`backend/tests/scheduler`、`backend/scripts/` 相关脚本导入检查全部通过，无 `ImportError`/`ModuleNotFoundError`。
5. `git status` / `git diff` 不包含无关改动；无残留 `__pycache__` 外的孤立旧文件。

## 6. 文档同步

- 本目录 `SPEC.md`（本文件）；确认后创建 `PLAN.md`。
- `docs/geo-generate/FEATURE_CHANGES.md`：本次为内部模块结构重构，不涉及 API/字段/行为变化，按该文件"仅记录功能与行为变更"的定位，默认不追加条目；若评审认为需要留痕，可在完成后补一条"内部重构说明"性质的简短条目。
- 无需修改 `API接口文档.md`、`原型功能_API映射整合精简版.md`、README、`.env.example`（无契约/配置变化）。

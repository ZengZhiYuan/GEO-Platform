# 多维度文章骨架分析实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有骨架分析任务体系中增加四种分析维度，并提供可审计评分、持久化和查询 API。

**Architecture:** 保留 Stage A 引用快照、Stage B URL 分类和 `skeleton_task` 生命周期。分类全部终态后由幂等 manifest builder 创建四类 combo task；四类 task 复用现有抓取、预算、单阶段 Markdown 合成和 reconciliation。评分由 Python/SQL 确定性计算，Guide 通过 task 关联取得维度。

**Tech Stack:** Python 3、FastAPI、Pydantic、SQLAlchemy 2、Alembic、Dramatiq、SQLite/PostgreSQL、pytest、Fake LLM、mock HTTP。

**Spec:** `docs/geo-generate/生成文章工作台/2026-08-18-多维度文章骨架分析/SPEC.md`

## 实施状态

核心代码、迁移、四维清单屏障、冠军抓取兜底、跨信源预算保底和四个查询 API 已完成。完整依赖已安装，骨架专项、生成域回归、Alembic 单 head 与离线升级 SQL 均纳入最终验证。

## Global Constraints

- 四维共用同一项目、窗口和冻结 Top N 信源集合。
- 信源键使用 `normalized_domain`，保留子域名。
- 两套评分由确定性指标计算，LLM 不参与评分。
- 冠军只允许尝试总排名前 3 且分差不超过 5 分的候选。
- `cross_source_type` 每个信源保底 1 篇，再竞争并受动态上限约束。
- 新结果只产出 `guide_markdown`，`guide_json` 保持 `NULL` 并仅作历史兼容；本期不接文章生成和前端。
- 后端命令使用 `backend/.venv` 显式可执行文件。
- 保留已有未跟踪 `scoring.py` 和 `test_skeleton_scoring.py` 改动。

---

### Task 1: 评分和跨信源选样

**Files:**
- Create/modify: `backend/app/geo_generate/services/skeleton/scoring.py`
- Create/modify: `backend/tests/geo_generate/skeleton/test_skeleton_scoring.py`

**Interfaces:** `CitationMetrics`、`ScoredUrl`、`score_source_urls()`、`rank_global_champions()`、`champion_fetch_candidates()`、`select_cross_source_type_urls()`。

- [x] **Step 1:** 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton\test_skeleton_scoring.py`，锁定已有实现行为。
- [x] **Step 2:** 补充零分母、Decimal 三位精度、同分排序、5 分/前三名边界、动态限额和标题去重回填测试。
- [x] **Step 3:** 对齐 SPEC：单信源权重 `0.40/0.25/0.20/0.15`，多信源权重 `0.35/0.25/0.20/0.10/0.10`；保存版本、权重、分项和总分；`K_effective=max(select_k, source_count)`。
- [x] **Step 4:** 重跑上述评分专项测试，Expected: PASS。

### Task 2: 模型、约束和迁移

**Files:**
- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/alembic/versions/20260818_0048-geo_generate_0011_multi_skeleton_dimensions.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_models.py`
- Create: `backend/tests/geo_generate/skeleton/test_multi_skeleton_dimensions_migration.py`

**Interfaces:** 为 URL 分类增加覆盖数/单信源评分字段；为 task 增加 `analysis_dimension`；为 guide 增加 `selection_summary`。

- [x] **Step 1:** 为四类 combo 身份写模型失败测试：source/type、cross/type、source/champion、global/champion 的 domain/type 空值组合和历史 combo 回填。
- [x] **Step 2:** 增加字段、维度 CheckConstraint、四类 partial unique index 和查询索引；放宽 combo domain nullable。
- [x] **Step 3:** 编写 Alembic upgrade/downgrade：新增字段，历史 combo 回填 `source_type`，替换旧约束/索引，历史评分保持 NULL。
- [x] **Step 4:** 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton\test_skeleton_models.py backend\tests\geo_generate\skeleton\test_multi_skeleton_dimensions_migration.py` 和 `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`。

### Task 3: 引用快照和四维 manifest

**Files:**
- Create: `backend/app/geo_generate/services/skeleton/dimensions.py`, `backend/app/geo_generate/services/skeleton/manifest.py`
- Modify: `backend/app/geo_generate/services/skeleton/citations.py`
- Modify: `backend/app/geo_generate/services/skeleton/preparation.py`
- Modify: `backend/app/geo_generate/services/skeleton/classification_execution.py`
- Modify: `backend/app/geo_generate/repositories/skeleton_tasks.py`
- Create/modify: `backend/tests/geo_generate/skeleton/test_skeleton_dimensions.py`

**Interfaces:** `source_scored_urls(...) -> list[ScoredUrl]`、`build_dimension_task_rows(...) -> list[dict]`、`ensure_dimension_combo_manifest(session_factory, run_id) -> list[int]`。

- [x] **Step 1:** 写测试验证 URL 引用、不同 prompt/platform/run 去重，排除无效 observation/非 citation/Top N 外信源。
- [x] **Step 2:** Stage A 一次生成 URL、信源和项目 `CitationMetrics`、单信源分数及 breakdown；不为四维重复扫描监测表。
- [x] **Step 3:** 分类全部终态后创建可用 `source_type`、至少两个信源的 `cross_source_type`、每信源 `source_champion` 和至少两个原始冠军时的 `global_champion`。
- [x] **Step 4:** 让 classification callback 和 reconciliation 调用同一幂等 builder；短事务创建清单，partial unique index 防重，清单完成后更新 `combo_total` 并投递。
- [x] **Step 5:** 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton\test_skeleton_citations.py backend\tests\geo_generate\skeleton\test_skeleton_preparation.py backend\tests\geo_generate\skeleton\test_skeleton_dimensions.py`。

### Task 4: combo 执行、Prompt 和父运行收敛

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton/combo_execution.py`
- Modify: `backend/app/geo_generate/services/skeleton/skeleton_synthesize.py`
- Modify: `backend/app/geo_generate/services/skeleton_context_budget.py`
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/app/geo_generate/services/skeleton/reconciliation.py`
- Modify: `backend/app/geo_generate/services/skeleton/pipeline.py`
- Modify: `backend/app/worker/actors/skeleton_analysis.py`
- Modify: `backend/tests/geo_generate/skeleton/test_combo_execution.py`

**Interfaces:** `execute_combo_task` 按 dimension 选择 `composite/single_article`；combo 输入解析四类快照；guide 持久化 `selection_summary`。

- [x] **Step 1:** 写四维执行失败测试：跨信源至少两个成功信源；冠军最多前三名且分差不超过 5；单篇 Prompt 不输出共同特征。
- [x] **Step 2:** 从冻结 snapshot 读取候选，不重算排名；冠军逐篇抓取并记录每次 outcome；成功/失败都写 selection summary 或 skip reason。
- [x] **Step 3:** 跨信源预算优先淘汰非保底样本，最终少于两个信源时跳过。
- [x] **Step 4:** 增加综合/单篇 Prompt 分支，均单阶段输出 Markdown；`guide_json` 仅保留历史兼容。
- [x] **Step 5:** 扩展 reconciliation、完整性检查和父 run 计数；运行对应组合、合成和 reconciliation 测试。

### Task 5: 运行与结果查询 API

**Files:**
- Modify: `backend/app/geo_generate/api/skeleton_analysis.py`
- Modify: `backend/app/geo_generate/schemas/articles.py`
- Create: `backend/app/geo_generate/services/skeleton/query.py`, `backend/app/geo_generate/schemas/skeleton.py`
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `docs/geo-generate/API接口文档.md`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_results_api.py`

**Interfaces:** `list_runs()`、`get_run_detail()`、`list_results()`、`get_result_detail()`；有效状态为 `pending/running/succeeded/skipped/failed`。

- [x] **Step 1:** 写运行列表/详情、四维筛选、分页、有效状态映射、运行中查询、task/guide 完整性异常和跨租户 40400 测试。
- [x] **Step 2:** 增加运行摘要、维度汇总、结果摘要/详情、评分 breakdown 和 selection summary Pydantic 模型；Decimal 序列化为字符串。
- [x] **Step 3:** 实现显式 JOIN 的只读 service/repository；列表不返回正文和完整 Markdown，详情返回候选、评分、选择、抓取摘要和骨架。
- [x] **Step 4:** 注册运行列表、运行详情、结果列表、结果详情四个 GET 路由并更新 API 文档，保留现有 POST trigger 契约。
- [x] **Step 5:** 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton\test_skeleton_results_api.py backend\tests\geo_generate\skeleton\test_skeleton_manual_trigger_api.py`。

### Task 6: 端到端、文档和最终验证

**Files:**
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_dimensions.py`
- Modify: `backend/tests/geo_generate/skeleton/test_combo_execution.py`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-18-多维度文章骨架分析/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-18-多维度文章骨架分析/PLAN.md`

- [x] **Step 1:** 通过评分、四维清单、分类执行、组合执行和 reconciliation 集成测试覆盖多信源、多类型、分类失败、近似冠军、大站多篇高分、动态限额、冠军兜底和父 run 终态。
- [x] **Step 2:** 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton`。
- [x] **Step 3:** 更新 FEATURE_CHANGES、旧 SPEC 覆盖说明、本 SPEC/PLAN 实际状态和验证结果。
- [x] **Step 4:** 检查内部链接、标题、UTF-8、无凭证/真实 URL token，并运行 `git diff --check`。
- [x] **Step 5:** 运行 `codegraph status`、`codegraph sync`、`codegraph status`、`git status --short`，确认索引和工作树仅包含本需求及已有用户改动。

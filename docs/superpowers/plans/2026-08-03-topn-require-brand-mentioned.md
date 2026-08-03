# Top1/3/10 提及率等排名类指标：品牌被提及前置校验 — 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 排名类指标（Top1/3/10 提及率、平均提及排名、排名竞争力、Prompt 竞争力）统一要求「品牌被提及（本地文本匹配）才有排名」，molizhishu 的 provider 排名仅提供排名值。

**Architecture:** 在纯函数 `resolve_brand_rank`（backend/app/geo_monitoring/analysis/metrics.py）的 molizhishu 分支加 `is_mentioned` 门槛，所有排名类消费者单点继承；本地分支已隐含该约束无需修改。快照版本 `CALCULATION_VERSION` 2→3 使旧快照自动失效重算，无需数据迁移。

**Tech Stack:** Python 3 / SQLAlchemy / pytest（backend/.venv 显式可执行文件）

## Global Constraints

- 所有 Python / pytest 命令必须使用 `backend\.venv\Scripts\python.exe` 显式可执行文件，禁止系统 Python。
- 采用 Red-Green TDD：先改测试证明失败，再做最小实现。
- 只修改完成本任务所需文件，不做无关重构。
- 功能分支**不得**直接修改总文档（`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`），契约变化写入 change-note。
- 设计文档：`docs/superpowers/specs/2026-08-03-topn-require-brand-mentioned-design.md`（已提交 783af4a），本计划按该 spec 执行。
- commit message 末尾附加 `Co-Authored-By: Claude <noreply@anthropic.com>`。
- 每次 commit 前检查 `git status --short` 与 `git diff --check`，diff 不含无关改动。

---

### Task 1: Red — 反转既有用例 + 新增纯函数用例

**Files:**
- Modify: `backend/tests/geo_monitoring/analysis/test_metrics.py`（新增用例）
- Modify: `backend/tests/geo_monitoring/analysis/test_brands.py`（反转 2 个用例）
- Modify: `backend/tests/geo_monitoring/analysis/test_competitors.py`（新增用例）
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py`（反转 1 个集成用例）
- Test: 上述 4 个文件

**Interfaces:**
- Consumes: `make_answer(answer_id, *, platform_code, rank_source, brand_mentions, ...)` 与 `mention(brand_id, *, mentioned, first_position, effective_rank, ...)`（`tests/geo_monitoring/analysis/conftest.py`）
- Produces: 本任务只改测试期望，不产生新接口；这些失败用例由 Task 2 的实现转绿。

- [ ] **Step 1: 在 test_metrics.py 新增 molizhishu TopN 提及门槛用例**

在 `test_compute_brand_rank_rate_top10_uses_relative_rank` 用例附近追加（`TARGET_BRAND_ID` 已从 conftest 导入）：

```python
def test_compute_brand_rank_rate_requires_mention_for_molizhishu():
    # molizhishu：provider 排名仅提供排名值；文本未提及（is_mentioned=False）不进入 Top N 分子
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=2),
            ),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=2,
                ),
            ),
        ),
    ]
    top1 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=1
    )
    top3 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=3
    )
    assert top1.numerator == 0  # answer2 排名 2 不命中 Top1
    assert top3.numerator == 1  # 仅 answer2（提及+排名 2）计入
    assert top3.denominator == 2
```

- [ ] **Step 2: 反转 test_brands.py 的平均排名用例**

将 `test_average_mention_rank_uses_effective_rank_for_molizhishu`（约 28-48 行）整体替换为：

```python
def test_average_mention_rank_requires_mention_for_molizhishu():
    # molizhishu：文本未提及（is_mentioned=False）的品牌不参与平均排名；
    # provider 排名仅在文本提及时生效
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=2),
            ),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=4,
                ),
            ),
        ),
        make_answer(
            answer_id=3,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=None),
            ),
        ),
    ]
    average = compute_average_mention_rank(answers, TARGET_BRAND_ID)
    assert average == Decimal("4")  # 仅 answer2（提及+排名 4）参与
```

- [ ] **Step 3: 反转 test_brands.py 的排名竞争力用例**

将 `test_rank_competitiveness_uses_molizhishu_effective_rank_without_local_fallback`（约 449-481 行）整体替换为：

```python
def test_rank_competitiveness_requires_mention_for_molizhishu():
    # molizhishu：未提及品牌即使有 effective_rank 也不贡献排名价值
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=2),
            ),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=2,
                ),
            ),
        ),
    ]

    # p=0.65：仅 answer2 的 effective_rank=2 → 0.65^1 = 0.65；score = 0.65/2 = 0.325
    metric = compute_rank_competitiveness(
        answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert metric.rank_value_sum == Decimal("0.650000")
    assert metric.observation_count == 1
    assert metric.denominator == 2
    assert metric.coverage_rate == Decimal("0.5000")
    assert metric.score == Decimal("0.325000")
```

- [ ] **Step 4: 在 test_competitors.py 新增 Prompt 竞争力用例**

在 `test_prompt_competitiveness_rank_by_first_position` 之后追加：

```python
def test_prompt_competitiveness_ignores_unmentioned_brand_for_molizhishu():
    # molizhishu：目标品牌未提及（is_mentioned=False）即使 provider 排名 1 也无排名
    answers = [
        make_answer(
            answer_id=1,
            prompt_id=501,
            platform_code="molizhishu_deepseek_web",
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=1),
                mention(COMPETITOR_A_ID, mentioned=True, first_position=0, effective_rank=2),
            ),
        )
    ]

    rows = compute_prompt_competitiveness_rows(
        answers,
        target_brand_id=TARGET_BRAND_ID,
        competitor_brand_ids=(COMPETITOR_A_ID,),
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.prompt_id == 501
    assert row.target_rank is None
    assert row.target_first is None
```

- [ ] **Step 5: 反转 test_collection_contract.py 的集成用例**

将 `test_molizhishu_metrics_use_provider_effective_rank_without_local_fallback`（约 918-988 行）改名并反转期望：

- 函数名改为 `test_molizhishu_metrics_ignore_provider_rank_without_text_mention`；
- 注释 `# 回答正文不含目标品牌（本地匹配 first_position=None），但 provider 给出目标排名 2。` 改为 `# 回答正文不含目标品牌（is_mentioned=False）：provider 排名仅提供排名值，` + `# 未提及时不进入 Top N 分子（严格文本口径）。`；
- 在 `assert target_mention.first_position is None  # 本地未匹配` 之后追加一行 `assert target_mention.is_mentioned is False  # 严格文本口径的前提`；
- 注释 `# molizhishu 口径：effective_rank=2 命中 Top3，不命中 Top1；不回退本地 first_position` 改为 `# molizhishu 口径：文本未提及 → 无排名，Top3 不命中；不回退本地 first_position`；
- `assert top3.numerator == 1` 改为 `assert top3.numerator == 0`；
- `assert top3.denominator == 1` 保持不变；`top1` 相关断言保持不变；`local_top3.numerator == 0` 保持不变。

- [ ] **Step 6: 运行全部受影响用例，确认均失败（Red）**

Run（仓库根目录执行）:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py::test_compute_brand_rank_rate_requires_mention_for_molizhishu backend\tests\geo_monitoring\analysis\test_brands.py::test_average_mention_rank_requires_mention_for_molizhishu backend\tests\geo_monitoring\analysis\test_brands.py::test_rank_competitiveness_requires_mention_for_molizhishu backend\tests\geo_monitoring\analysis\test_competitors.py::test_prompt_competitiveness_ignores_unmentioned_brand_for_molizhishu backend\tests\geo_monitoring\test_collection_contract.py::test_molizhishu_metrics_ignore_provider_rank_without_text_mention
```

Expected: 5 个用例全部 FAIL（当前实现把未提及品牌的 effective_rank 计入排名）。

- [ ] **Step 7: Commit**

```bash
git add backend/tests/geo_monitoring/analysis/test_metrics.py backend/tests/geo_monitoring/analysis/test_brands.py backend/tests/geo_monitoring/analysis/test_competitors.py backend/tests/geo_monitoring/test_collection_contract.py
git commit -m "test(metrics): TopN/平均排名/排名竞争力要求品牌被提及（Red，待实现）

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 2: Green — 实现 resolve_brand_rank 提及门槛

**Files:**
- Modify: `backend/app/geo_monitoring/analysis/metrics.py:33-39`
- Test: Task 1 的 5 个用例 + 相关既有回归

**Interfaces:**
- Consumes: Task 1 的失败用例
- Produces: `resolve_brand_rank(answer: AnswerInput, brand_id: int) -> int | None` — 语义变更：molizhishu 分支先检查 `mention.is_mentioned`，未提及返回 `None`。本地分支不变。

- [ ] **Step 1: 实现提及门槛**

将 `resolve_brand_rank`（`backend/app/geo_monitoring/analysis/metrics.py` 33-39 行）的 molizhishu 分支替换为：

```python
def resolve_brand_rank(answer: AnswerInput, brand_id: int) -> int | None:
    if answer.rank_source == RANK_SOURCE_MOLIZHISHU:
        for mention in answer.brand_mentions:
            if mention.brand_id == brand_id:
                if not mention.is_mentioned:
                    return None  # 未提及无排名（严格文本口径）
                return mention.effective_rank
        return None
    return _local_relative_rank(answer, brand_id)
```

`_local_relative_rank`（43-53 行）已隐含「仅提及且有位置者参与排名」，不改。

- [ ] **Step 2: 运行 Task 1 的 5 个用例，确认全部通过（Green）**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py::test_compute_brand_rank_rate_requires_mention_for_molizhishu backend\tests\geo_monitoring\analysis\test_brands.py::test_average_mention_rank_requires_mention_for_molizhishu backend\tests\geo_monitoring\analysis\test_brands.py::test_rank_competitiveness_requires_mention_for_molizhishu backend\tests\geo_monitoring\analysis\test_competitors.py::test_prompt_competitiveness_ignores_unmentioned_brand_for_molizhishu backend\tests\geo_monitoring\test_collection_contract.py::test_molizhishu_metrics_ignore_provider_rank_without_text_mention
```

Expected: 5 个用例全部 PASS。

- [ ] **Step 3: 运行排名类相关回归，确认无旁路破坏**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis\test_metrics.py backend\tests\geo_monitoring\analysis\test_brands.py backend\tests\geo_monitoring\analysis\test_competitors.py backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py
```

Expected: 全部 PASS（`test_molizhishu_analysis_regression.py::test_unified_rank_no_matches_legacy_resolve_brand_rank_semantics` 的 molizhishu 断言 `is_mentioned=True + effective_rank=2` 不受影响）。

- [ ] **Step 4: Commit**

```bash
git add backend/app/geo_monitoring/analysis/metrics.py
git commit -m "feat(metrics): 排名类指标要求品牌被提及，molizhishu 排名仅在提及时生效

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 3: CALCULATION_VERSION 2 → 3 及版本相关测试更新

**Files:**
- Modify: `backend/app/geo_monitoring/analysis/scopes.py:29`
- Modify: `backend/tests/geo_monitoring/analysis/test_scopes.py:16`
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`（122、444、898、1381、1749、1835、4228 行附近）
- Modify: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`（833、997、1219、1589、2161、2488 行附近）
- Modify: `backend/tests/scripts/test_audit_period_fact_coverage.py`（137-141 行）
- Test: 上述 5 个文件

**Interfaces:**
- Consumes: 无（独立于 Task 1/2 的语义变更）
- Produces: `CALCULATION_VERSION == 3`（scopes.py）。快照聚合路径（competitor_analysis.py:548 等）对 v2 快照自动触发整组 Answer 重算。

- [ ] **Step 1: bump 常量**

`backend/app/geo_monitoring/analysis/scopes.py:29`：

```python
CALCULATION_VERSION = 3
```

- [ ] **Step 2: 更新版本断言**

- `test_scopes.py:16`：`assert CALCULATION_VERSION == 2` → `assert CALCULATION_VERSION == 3`；
- `test_dashboard_api.py:122`、`444`、`4228` 的 `== 2` 断言 → `== 3`；
- 上述三个断言对应的快照由生产链路（nodes.py 经 `metric_snapshot_json`）写入，bump 后自动为 3。

- [ ] **Step 3: 更新硬编码 v2 快照夹具为 v3**

将下列「代表当前版本快照」的 `"calculation_version": 2` 改为 `"calculation_version": 3`：

- `test_dashboard_api.py`：898（`_seed_metric_snapshot` 等辅助函数默认注入，同步更新 887-891 行注释中的 "v2" 提法）、1381、1749、1835；
- `test_competitor_analysis_api.py`：833、997、1219、1589、2161（「补一个空 v2 PlatformAnalysis 行」）、2488；
- `test_audit_period_fact_coverage.py`：141（`_complete_kpi_metrics` 夹具，同步更新 137-138 行注释中的 `calculation_version=2` 提法）。

**保留不改**（故意降级/legacy 语义，需保持 v≠3 仍触发重算）：`test_competitor_analysis_api.py:2235`（`= 1`）、2309-2335（移除 calculation_version）；`test_dashboard_api.py:3166`（辅助函数默认 `calculation_version: int = 1`）、3650（`== 1`）。

- [ ] **Step 4: 运行受影响测试文件**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis\test_scopes.py backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\scripts\test_audit_period_fact_coverage.py
```

Expected: 全部 PASS。若有断言仍写死 2，说明夹具/断言漏改，按 Step 2/3 修正后重跑。

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/analysis/scopes.py backend/tests/geo_monitoring/analysis/test_scopes.py backend/tests/geo_monitoring/test_dashboard_api.py backend/tests/geo_monitoring/test_competitor_analysis_api.py backend/tests/scripts/test_audit_period_fact_coverage.py
git commit -m "feat(core): 计算版本升至 3，旧快照自动失效重算（排名需提及口径）

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 4: change-note 与全量回归收尾

**Files:**
- Create: `docs/change-notes/2026-08-03-topn-require-brand-mentioned.md`
- Test: `backend/tests/geo_monitoring` 全量

**Interfaces:**
- Consumes: Task 1-3 全部变更
- Produces: 契约变化记录（供集成分支同步总文档 `docs/API接口文档.md`）

- [ ] **Step 1: 编写 change-note**

创建 `docs/change-notes/2026-08-03-topn-require-brand-mentioned.md`，内容包含：

```markdown
# 排名类指标要求「品牌被提及」前置校验（严格文本口径）

日期：2026-08-03

## 契约变化

- `brand_top1/3/10_mention_rate`、`average_mention_rank`、`rank_competitiveness`、
  Prompt 竞争力（`target_rank`/`target_first`）统一要求品牌被本地文本匹配
  （`is_mentioned=True`）才计入排名类指标分子。
- molizhishu 场景：provider `effective_rank` 仅提供排名值，文本未提及的品牌
  （即使 provider 给出第 1 名）不再计入 Top N 分子、平均排名与排名竞争力。
- 本地口径行为不变（本地分支原本就要求「提及且有位置」）。

## 快照与趋势影响

- `CALCULATION_VERSION` 2 → 3：v2 指标快照按既有机制自动失效并触发整组 Answer 重算，
  无需数据迁移；跨周期趋势对比不再混入新旧口径。
- 重算后 molizhishu 的 Top1/3/10、平均排名、排名竞争力数值可能低于 v2 口径。

## 测试

- 反转：`test_brands.py::test_average_mention_rank_requires_mention_for_molizhishu`、
  `test_brands.py::test_rank_competitiveness_requires_mention_for_molizhishu`、
  `test_collection_contract.py::test_molizhishu_metrics_ignore_provider_rank_without_text_mention`。
- 新增：`test_metrics.py::test_compute_brand_rank_rate_requires_mention_for_molizhishu`、
  `test_competitors.py::test_prompt_competitiveness_ignores_unmentioned_brand_for_molizhishu`。
- 版本：test_scopes / test_dashboard_api / test_competitor_analysis_api / test_audit_period_fact_coverage
  的快照版本夹具更新为 3。

## 文档与集成影响

- `docs/API接口文档.md` 中 Top10 提及率定义（「目标品牌相对排名 ≤10 的有效回答占比」）
  需在集成分支补充「且品牌被文本提及」前提。
- 前端 / 报告：schema 不变，仅 molizhishu 数值收紧，无需前端改动。
```

- [ ] **Step 2: 全量回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

Expected: 全部 PASS。若有失败，按失败位置修复（新语义可能影响未枚举到的快照断言，修复原则同 Task 3：当前版本快照夹具改 3，故意 legacy 的保持）。

- [ ] **Step 3: 收尾检查**

Run:

```bash
git status --short
git diff --check
```

Expected: 仅本任务涉及文件有改动；无 whitespace 错误、无乱码、无敏感信息。

- [ ] **Step 4: 同步 CodeGraph 索引（源码变更后按 AGENTS.md 执行）**

Run:

```bash
codegraph status
codegraph sync
codegraph status
```

Expected: sync 成功；若索引失败单独报告，不推翻已通过的测试。

- [ ] **Step 5: Commit**

```bash
git add docs/change-notes/2026-08-03-topn-require-brand-mentioned.md
git commit -m "docs(change-note): 排名类指标要求品牌被提及的契约变化与版本影响

Co-Authored-By: Claude <noreply@anthropic.com>"
```

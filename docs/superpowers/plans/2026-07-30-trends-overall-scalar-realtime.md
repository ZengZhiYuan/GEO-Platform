# Trends overall 标量指标实时重算 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `GET /projects/{project_id}/trends` 在 `metric_code=share_of_voice|average_mention_rank` 且 `platform_scope=overall` 时，基于 history scope 的 Run + Answer 并集实时重算整体趋势，不再返回 `40064`。

**Architecture:** 在 `build_project_trends` 为上述两指标增加独立 overall 分支：候选点 = `resolve_history_scope.run_ids × 请求品牌集合`（不读 `geo_metric_snapshot`）；批量加载所选平台 Answer（复用 dashboard 已有加载/转换 helper 或抽到 `trend_realtime`）；在 organic 池上调用 `compute_share_of_voice` / `compute_average_mention_rank`；响应对齐普通 overall 点字段，不返回 `is_comparable`，不写快照。`per_platform` 与比率类 overall 保持现路径。

**Tech Stack:** Python 3、FastAPI、SQLAlchemy 2.0、pytest、SQLite 测试库；命令统一 `backend/.venv/bin/python`。

## Global Constraints

- 实施依据：`docs/superpowers/specs/2026-07-30-trends-overall-realtime-recompute-design.md`（已确认决策为准）。
- 开始前执行 `git branch --show-current`、`git status --short`；只改本计划所需文件，保护用户未提交改动。
- 当前工作树可能含未跟踪 `.zcode/`、本 spec/plan；不清理、不覆盖用户文件。
- Red-Green TDD：每个外部行为先失败测试再最小实现。
- 单次 pytest 超时最大 60s；使用 `backend/.venv/bin/python -m pytest ...`。
- **不读、不写** `geo_metric_snapshot`（本路径）。
- **不返回** `is_comparable`。
- SOV 分母品牌集合**对齐分析链路**：`_collect_brand_ids(organic, seed_ids=(target_id, *competitor_ids))`（含被提及的未配置品牌）；请求 `brand_id(s)` 与 cohort 取并集后传入 `compute_share_of_voice`。
- `metric_value` 精度：直接 `str(纯函数返回值)`（`compute_rate` / `compute_average_mention_rank` 均量化 6 位 `0.000001`），**禁止二次 quantize**。
- 批量加载：禁止 per-run 循环查库。
- 不新增表/迁移/Redis；不调用真实 Provider/LLM。
- 不在本计划删除 `page`/`page_size`（归 prompt-realtime 主题）。
- 功能分支只写 `docs/change-notes/...`；不改两份总文档（非 `test`/集成分支）。
- 仓库规则未授权则不 `git commit`；每个 Task 以测试通过 + `git diff --check` + 范围审核结束。

---

## File Structure

### 新增

- `backend/app/geo_monitoring/services/trend_realtime.py`  
  overall 标量实时：品牌 cohort 加载、候选构造、批量 Answer→`AnswerInput`、按 run 重算、分页组装。  
  **单一加载方案**：在 `trend_realtime.py` 内复制最小加载逻辑（一个 `select Answer + selectinload` + `_answer_input_from_row` 等价转换），**只 import** `analysis` 侧公开 API（`read_contains_brand_snapshot`、`build_brand_mentions`、`rank_source_for`、`filter_organic_brand_answers`、`_collect_brand_ids`、`compute_share_of_voice`、`compute_average_mention_rank`）。`dashboard.py` 单向 `import trend_realtime`；避免循环 import 与引用 private helper 的歧义。
- `backend/tests/geo_monitoring/test_trend_realtime.py`  
  服务层单测（合并池 SOV ≠ 平台平均、空 Answer、批量一次加载、无快照仍出点）。
- `docs/change-notes/trends-overall-scalar-realtime.md`  
  契约：`40064` 不再用于 SOV/平均排名 overall；实时口径；测试列表。

### 修改

- `backend/app/geo_monitoring/services/dashboard.py`  
  - 从 `_OVERALL_UNSUPPORTED_METRICS` 去掉 `share_of_voice`、`average_mention_rank`（或仅在实时分支前短路，确保不再进 `_build_overall_trend_page` 的 40064）。  
  - `build_project_trends`：命中两指标 + `overall` 时调用 `trend_realtime.build_overall_scalar_trend_page`。  
  - 可选：把 `_load_filtered_answers` / `_answer_input_from_row` 复用方式定为 **import 调用现有 private helper** 或 **下沉公开函数到 trend_realtime 并让 dashboard 委托**——优先 **在 trend_realtime 内复制最小加载逻辑并复用 analysis 纯函数**，避免循环 import；若抽公共函数，放 `trend_realtime` 或 `analysis` 侧，dashboard 改为调用公开 API。
- `backend/tests/geo_monitoring/test_dashboard_api.py`  
  API 级：overall SOV/平均排名成功、40061、per_platform 回归、无 `is_comparable`、只读快照。

### 明确不修改

- `geo_metric_snapshot` 写入（`agents/nodes.py`）
- Alembic / models
- 竞品分析、报告、provider trends
- `docs/API接口文档.md` / 原型映射（集成阶段再合）

---

### Task 1: 服务层失败测试（SOV overall 合并池）

**Files:**
- Create: `backend/tests/geo_monitoring/test_trend_realtime.py`
- Create: `backend/app/geo_monitoring/services/trend_realtime.py`（可先空壳/占位函数签名）

**Interfaces:**
- Produces（本 Task 先以测试锁定）:
  ```python
  def build_overall_scalar_trend_page(
      db: Session,
      *,
      project_id: int,
      metric_code: str,  # share_of_voice | average_mention_rank
      brand_id: int | None,
      brand_ids: list[int] | None,
      platform_codes: list[str] | None,
      run_ids: Collection[int],
      run_dates: dict[int, str],
      run_completed_at: dict[int, datetime],
      prompt_set_version: str | None,
      collection_source: str,
      page: int,
      page_size: int,
  ) -> dict[str, Any]:
      """返回 {items, total, page, page_size}；items 无 is_comparable。"""
  ```

- [ ] **Step 1: 写失败测试——两平台 Answer 合并 SOV ≠ 两平台分别 SOV 的平均**

在 `test_trend_realtime.py` 用现有测试 DB fixture（对齐 `test_dashboard_api` 的 `session_factory` 模式）构造：

- 1 个 project、target brand A、competitor brand B  
- 1 个 run，两平台 `p1`/`p2`  
- organic 有效 Answer：  
  - `p1`: 2 条仅提 A，0 条提 B → 单平台 SOV(A)=1.0  
  - `p2`: 0 条提 A，2 条仅提 B → 单平台 SOV(A)=0.0  
  - 合并池：A 提及 2、B 提及 2 → SOV(A)=0.5  
- 调用 `build_overall_scalar_trend_page(..., metric_code="share_of_voice", platform_codes=["p1","p2"], brand_id=A.id, ...)`  
- 断言：  
  - `items[0]["metric_value"] == "0.500000"`（`compute_rate` 量化 **6 位**；禁止 4 位）  
  - `items[0]["numerator"] == "2"`、`items[0]["denominator"] == "4"`（合并口径，钉死不是平台平均）  
  - `items[0]["platform_code"] is None`  
  - `items[0]["platform_scope"] == "overall"`  
  - `"is_comparable" not in items[0]`  
  - 显式 `assert items[0]["numerator"] == "2" and items[0]["denominator"] == "4"`：本例平均与合并的 value 都是 0.5，**必须靠 num/den 区分**，仅比 value 无法拦截误实现为平均

构造 Answer 时必须带 `QueryTask.request_json={"contains_brand": false}`、`status=success`、非空正文、`AnswerBrandResult` 提及关系；`collection_source` 与 run 一致。

- [ ] **Step 2: 运行测试确认失败**

```bash
cd /Users/seam/Documents/01-Work/code-src/GEO-Platform
backend/.venv/bin/python -m pytest -v backend/tests/geo_monitoring/test_trend_realtime.py::test_overall_sov_uses_merged_answer_pool_not_platform_average --timeout=60
```

Expected: FAIL（函数未实现或返回 40064/错误值）

- [ ] **Step 3: 最小实现 `build_overall_scalar_trend_page`（仅 SOV）**

`trend_realtime.py` 要点：

1. `require_active_project` 不在此重复（由 dashboard 已保证）；本函数信任 `project_id`。  
2. 解析返回品牌列表：`brand_ids` or `[brand_id]` or `[target_brand_id]`；无 target 且未指定品牌 → items 空、total 0。  
3. **cohort（SOV 分母，对齐分析链路）**：先 `select Brand.id where project_id and brand_type in ('target','competitor') and not deleted` 取 target+competitor 种子；加载 Answer 后，对每个 run 的 organic 池调 `_collect_brand_ids(organic, seed_ids=tuple(target_competitor))` 得到**含被提及品牌的完整分母集合**；再把「请求返回的品牌」与该 run cohort 取**并集**作为 `compute_share_of_voice` 的 `brand_ids`。  
4. 候选：`[(run_id, brand_id) for run_id in run_ids for brand_id in return_brands]`；`total=len(candidates)`；按 `(run_completed_at[run_id], run_id, brand_id)` 降序排序后分页。  
5. 批量加载当页 `run_ids` 的 Answer：  
   - 条件同 dashboard `_load_*`：success task、未删、正文非空、可选 platform_codes  
   - `selectinload` task / brand_results / provider_brand_rankings  
   - 转 `AnswerInput`：**必须**用 `collection_source=scope.collection_source`（或 run 的 collection_source）调用等价转换（`read_contains_brand_snapshot` / `build_brand_mentions` / `rank_source_for`），否则 molizhishu run 会静默退回本地 `first_position` 排名，`average_mention_rank` 口径分叉  
6. 按 `run_id` 分组 → `filter_organic_brand_answers` → 计算 SOV：`compute_share_of_voice(organic, brand_ids=tuple(请求品牌 ∪ run_cohort))`，再 `.get(return_brand_id)`  
7. 组装 item：  
   - `numerator` = 该品牌提及回答数（`compute_brand_mention_rate(...).numerator`）  
   - `denominator` = 全 cohort 提及数之和（即 SOV total）  
   - `metric_value` = **`str(rate)` 原样（6 位，禁止二次 quantize）** 或 `None`  
   - `snapshot_at` = `run_completed_at[run_id].isoformat()`（scope 保证非空）  
   - `prompt_set_version` = 入参  
   - `data_date` = `run_dates.get(run_id)`  
   - `completeness_rate`：当页该 run 所选平台 success 非空 Answer 对应 task 数 / 同过滤下 task 总数；分母 0 则 `"0"`（实现时与测试锁死一种格式，建议 4 位小数）；**与 per_platform 快照 completeness 不同源**，change-note 声明  
8. **零** `MetricSnapshot` 查询。

- [ ] **Step 4: 跑测试至 PASS**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_monitoring/test_trend_realtime.py::test_overall_sov_uses_merged_answer_pool_not_platform_average --timeout=60
```

- [ ] **Step 5: 范围检查**

```bash
git diff --check
git status --short
```

---

### Task 2: 空 Answer / 无快照仍出点 + 平均排名

**Files:**
- Modify: `backend/tests/geo_monitoring/test_trend_realtime.py`
- Modify: `backend/app/geo_monitoring/services/trend_realtime.py`

**Interfaces:**
- Consumes: Task 1 的 `build_overall_scalar_trend_page`
- Produces: 同函数支持 `average_mention_rank`；SOV 空池行为稳定

- [ ] **Step 1: 失败测试——scope 内 run 无 Answer 仍出点且 value null**

- 1 run 在 `run_ids` 中，无 Answer  
- `metric_code=share_of_voice`，指定 brand  
- 断言：`total >= 1`，对应 item `metric_value is None`，`numerator == "0"`，`denominator == "0"`，无 `is_comparable`  
- **不要**插入任何 `MetricSnapshot`

- [ ] **Step 2: 失败测试——average_mention_rank overall 合并池（加权不同，才能区分重算与平均）**

- 两平台、目标品牌 A 被提及并带秩：  
  - `p1`: 2 条回答秩均为 1  
  - `p2`: 1 条回答秩 3  
  - 合并池重算：(1+1+3)/3 = 5/3 ≈ **`"1.666667"`**（6 位，与 `compute_average_mention_rank` 一致）  
  - 平台快照平均（错误实现）：(1+3)/2 = **`"2.000000"`** ← 两者不同，测试才能拦截  
- 断言 `items[0]["metric_value"] == "1.666667"`，`numerator`/`denominator` 为 `null`（按 spec）

> 不要用「p1 秩1、p2 秩3 各 1 条」的反例：合并平均与平台平均都是 2.0，无法区分。

- [ ] **Step 3: 跑测试确认 FAIL → 实现 → PASS**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_monitoring/test_trend_realtime.py --timeout=60
```

平均排名分支：

```python
value = compute_average_mention_rank(organic, brand_id)
# numerator/denominator = None
```

非法 `metric_code` 传入本函数：raise `BusinessException(40064)` 或 `ValueError`（仅 dashboard 应传入两码；测试可锁一种）。

- [ ] **Step 4: 批量加载断言（可选但推荐）**

对 loader 包一层可计数，或 mock `Session.execute` 次数上界；至少文档化「单次 select Answer + selectinload，非 len(run_ids) 次主查询」。若难测 execute 次数，用「删除全部 MetricSnapshot 后结果不变」证明不依赖快照。

---

### Task 3: 接入 `build_project_trends`

**Files:**
- Modify: `backend/app/geo_monitoring/services/dashboard.py`（`build_project_trends`、`_OVERALL_UNSUPPORTED_METRICS`）
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**
- Consumes: `trend_realtime.build_overall_scalar_trend_page`
- Produces: API 行为变更——SOV/平均排名 + overall 返回 0 + items

- [ ] **Step 1: 写 API 失败测试（替换/扩展现有拒绝用例）**

定位现有：

```python
# test_project_trends_overall_rejects_scalar_metric
```

改为：

1. `test_project_trends_overall_share_of_voice_recomputes_from_answers`  
   - 有 analyzed/seeded multi-platform answers + brands  
   - `GET .../trends?metric_code=share_of_voice&platform_scope=overall&platform_codes=...`  
   - `code==0`，`items` 非空或按 seed 期望值  
   - item 无 `is_comparable`  
2. `test_project_trends_overall_average_mention_rank_recomputes`  
3. 保留：`overall` + `platform_code` → `40061`  
4. `test_project_trends_per_platform_share_of_voice_still_snapshot`：不传 overall 时仍可读快照（若 seed 有 SOV 快照）

若旧测试断言 SOV overall 必 `40064`，**删除或改写**该断言。

- [ ] **Step 2: 跑 API 测试确认 FAIL**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_monitoring/test_dashboard_api.py -k "overall_share_of_voice or overall_average_mention or overall_rejects_scalar" --timeout=60
```

- [ ] **Step 3: 修改 `build_project_trends`**

在 precomputed comprehensive 分支之后、通用 overall 之前插入：

```python
_OVERALL_REALTIME_SCALAR_METRICS = frozenset({
    "share_of_voice",
    "average_mention_rank",
})

if (
    resolved_metric_code in _OVERALL_REALTIME_SCALAR_METRICS
    and platform_scope == PLATFORM_SCOPE_OVERALL
):
    if platform_code:
        raise BusinessException(code=40061, message="...")
    if platform_code and normalized_platform_codes:  # 已有互斥也可复用上方校验顺序
        ...
    _validate_trend_brand_scope(...)
    # 组装 run_completed_at：从 MonitorRun 批量查 id in run_ids
    # prompt_set_version / collection_source 来自 scope
    return _trend_page_with_scope(
        build_overall_scalar_trend_page(...),
        scope,
    )
```

同时：

```python
_OVERALL_UNSUPPORTED_METRICS = frozenset()  # 清空二者
# 或删除该集合与 _build_overall_trend_page 内 40064 分支中的二者
```

**注意校验顺序：** 与现逻辑一致——先 overall+platform_code 互斥，再 brand 校验，再实时分支；避免实时分支绕过 `40065`。

`run_completed_at`：一次

```python
select(MonitorRun.id, MonitorRun.completed_at).where(MonitorRun.id.in_(run_ids))
```

**直接用 `completed_at`，不设 fallback**：history scope 的 `_eligible_run_filters` 已过滤掉 `completed_at IS NULL` 的 run（`analysis_scope.py:326`），scope 内 run 必有该字段。若设 `updated_at` fallback 反而可能与 scope 排序（用 `completed_at`）产生时间轴抖动。

- [ ] **Step 4: API 测试 PASS + 相关回归**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_monitoring/test_dashboard_api.py -k "trends" --timeout=60
backend/.venv/bin/python -m pytest -v backend/tests/geo_monitoring/test_trend_realtime.py --timeout=60
```

- [ ] **Step 5: 只读断言**

在 API 测试中：请求前后 `select count(*) from metric_snapshot`（或 ORM count）不变。

---

### Task 4: change-note 与收尾核对

**Files:**
- Create: `docs/change-notes/trends-overall-scalar-realtime.md`

- [ ] **Step 1: 写 change-note**

必含：

- 接口与参数不变  
- `share_of_voice` / `average_mention_rank` + `platform_scope=overall`：Answer 实时，不再 `40064`  
- 时间轴 = history scope runs，**不依赖** metric 快照  
- SOV 分母 = 当前项目 target+competitor  
- 不返回 `is_comparable`  
- `per_platform` 仍快照  
- 测试文件列表  
- 对总文档的待同步说明（集成阶段改「标量 overall 恒 40064」表述）

- [ ] **Step 2: 全量相关测试**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_trend_realtime.py backend/tests/geo_monitoring/test_dashboard_api.py -k "trends or overall_sov or average_mention" --timeout=60
```

- [ ] **Step 3: 最终 diff 审核**

```bash
git status --short
git diff --check
git diff --stat
```

确认：无无关文件、无密钥、无总文档误改、无迁移。

- [ ] **Step 4: 更新 spec 状态（可选）**

将 `docs/superpowers/specs/2026-07-30-trends-overall-realtime-recompute-design.md` 状态改为「已实现/待集成」——仅当实现完成后。

---

## 实现时关键口径速查

| 项 | 值 |
| --- | --- |
| 触发 | `metric_code ∈ {share_of_voice, average_mention_rank}` 且 `platform_scope=overall` |
| 候选 | `scope.run_ids × brands`，无 MetricSnapshot |
| 样本池 | `organic_brand` |
| SOV 分母 | `_collect_brand_ids(organic, seed=target+competitor)`，请求品牌 ∪ cohort |
| SOV | `compute_share_of_voice(organic, brand_ids=并集)[brand]`，`str(rate)` 6 位 |
| 平均排名 | `compute_average_mention_rank(organic, brand_id)`，`str(value)` 6 位 |
| 排名来源 | molizhishu **必须**传 `collection_source`，走 provider `effective_rank` |
| 空值 | 保留点，`metric_value=null` |
| 写库 | 无 |
| 字段 | 无 `is_comparable` |
| 精度 | 直接 `str(纯函数返回值)`，禁止二次 quantize |

## 风险

| 风险 | 缓解 |
| --- | --- |
| dashboard.py 过大/循环 import | 新逻辑放 `trend_realtime.py`，dashboard 只分流 |
| 测试 seed 过重 | 服务单测用最小 ORM 行；API 测复用 analyzed_run / 小 seed |
| completeness 口径摇摆 | 测试锁死一种字符串格式 |
| 与 prompt-realtime 冲突 | 本计划不引入 `prompt_ids`；共享加载器留接口注释即可 |

## 完成定义

1. SOV/平均排名 + overall → `code=0`，可返回 items。  
2. 合并池结果有测试钉死（num/den）。  
3. 无 Answer 仍出 null 点；不依赖 metric 快照。  
4. 无 `is_comparable`；无快照写入。  
5. per_platform 与其它 overall 无回归。  
6. change-note 已写。  

---

**执行方式：** 推荐 `subagent-driven-development` 按 Task 1→4 顺序；每 Task 红绿后暂停人工快速审阅再进下一 Task。

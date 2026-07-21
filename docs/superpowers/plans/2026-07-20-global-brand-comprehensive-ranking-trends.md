# 全品牌综合排名与趋势快照 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 基于 `geo_answer_provider_brand_ranking` 中一次模力指数监测的全部品牌排名观测计算全品牌综合排名，在竞品分析和数据大盘中返回该排名，只为目标品牌与已配置竞品保存 Run 级快照并支持趋势分析，同时按指定五列表头更新 PDF 品牌/竞品排名表。

**Architecture:** 将“排名计算全集”和“展示/持久化集合”分离：模力指数 Run 使用全部 Provider 品牌计算排名竞争力和综合名次，竞品主榜仍展示目标品牌与配置竞品，并增加独立分页的全品牌榜；官方采集继续在配置品牌集合内计算。综合排名是不可加、不可平均的 Run 级预计算标量，复用 `geo_metric_snapshot` 以 `platform_code=NULL`、`metric_code=brand_comprehensive_rank` 保存目标品牌和竞品，过滤查询实时重算且不覆盖快照。

**Tech Stack:** Python 3.12、FastAPI、SQLAlchemy 2.0、Pydantic、SQLite/PostgreSQL、Pytest、ReportLab、Jinja2/Chromium PDF、Decimal。

## Global Constraints

- API 前缀保持 `/api/geo-monitoring`，兼容 `/api/v1/geo-monitoring`，统一响应保持 `{ "code": 0, "message": "success", "data": {} }`。
- 所有比率和排名竞争力计算必须使用 `Decimal`；禁止使用 `float`，禁止从 `average_rank` 反推 `rank_score`。
- 排名竞争力沿用 `u(r) = p ** (r - 1)`、`rank_score = rank_value_sum / N`，其中 `N` 为同一 Run、平台和时间过滤范围内的有效 Answer 数。
- 模力指数 Run 的排名只使用 `geo_answer_provider_brand_ranking.effective_rank`，不得回退到本地 `first_position`。
- 官方采集不具备全品牌 Provider 数据，综合排名范围保持目标品牌与配置竞品，响应 `comprehensive_rank_scope="configured"`。
- 模力指数 Run 的综合排名范围为全部出现品牌以及目标品牌、配置竞品种子，响应 `comprehensive_rank_scope="all_observed"`。
- 同一 Answer 内多个 Provider 名称映射到同一个 `brand_id` 时，只保留最佳非空 `effective_rank`，避免重复计分和覆盖率超过 100%。
- 配置品牌身份使用 `brand_id`；未知品牌身份使用 `normalized_brand_name`。禁止使用模糊匹配合并未知品牌。
- 综合排名采用 competition ranking：排序指标完全相同的品牌并列，名次形如 `1, 2, 2, 4`；稳定身份键只决定并列项的展示顺序，不改变其名次。
- `rank_score="0.000000"` 是有效得分并参与排名；只有无有效回答时 `rank_score` 和 `comprehensive_rank` 为 `null`。
- 全品牌榜必须在完整聚合、完整排序、名次分配之后分页，禁止先分页再编号。
- 只保存完整 Run、未传平台/时间过滤条件的 canonical overall 综合排名；过滤结果实时计算，不写快照。
- 综合排名快照只保存目标品牌和 `brand_type=competitor` 品牌；未知品牌和 candidate 不保存。
- 综合排名趋势只支持 `platform_scope=overall`，并拒绝 `platform_code`、`platform_codes`，因为序数排名不能跨平台相加、平均或池化。
- 趋势可比性至少要求 `prompt_set_version`、`decay_factor`、`ranking_scope`、`calculation_version` 一致；返回 `cohort_size` 和 `rank_score` 供解释。
- 不新增业务排名表，不新增 Alembic migration；复用 `geo_metric_snapshot`。
- 生产路径不得调用真实 Provider 或付费 LLM；测试使用 SQLite、fixture 和本地构造数据。
- 当前功能分支只新增 `docs/change-notes/` 增量文档，不直接修改 `docs/API接口文档.md` 或 `docs/原型功能_API映射整合精简版.md`。
- 未经用户明确授权，不创建或切换分支，不提交，不推送，不创建 PR。

---

## 1. 最终业务口径

### 1.1 品牌全集

模力指数 Run 的排名候选集合为：

```text
所有过滤后 Answer 中出现过有效 effective_rank 的 Provider 品牌
+ 当前项目目标品牌
+ 当前项目 brand_type=competitor 的品牌
```

配置品牌即使一次也未出现，也要作为零分候选进入全集。未知品牌只有至少一条有效排名观测时才进入全集。

### 1.2 身份与单 Answer 去重

```python
def ranking_identity(*, brand_id: int | None, normalized_brand_name: str) -> str:
    if brand_id is not None:
        return f"brand:{brand_id}"
    return f"provider:{normalized_brand_name}"
```

同一 `(answer_id, ranking_identity)` 出现多条记录时：

```python
effective_rank = min(non_null_effective_ranks, default=None)
```

这样可以把同一个配置品牌的多个精确别名合并，同时不把两个未知品牌模糊归为同一品牌。

### 1.3 指标与排序

对每个品牌：

```text
rank_observation_count = 有有效 effective_rank 的去重 Answer 数
rank_value_sum          = Σ p ** (effective_rank - 1)
rank_denominator        = N
rank_coverage_rate      = rank_observation_count / N
rank_score              = rank_value_sum / N
average_rank            = Σ effective_rank / rank_observation_count
```

排序键：

```python
(
    row.rank_score is None,
    -(row.rank_score or Decimal("0")),
    -(row.rank_coverage_rate or Decimal("0")),
    -row.rank_observation_count,
    row.average_rank is None,
    row.average_rank or Decimal("0"),
)
```

相同排序键获得相同 `comprehensive_rank`；`identity_key` 只用于结果稳定排序。

### 1.4 快照语义

`geo_metric_snapshot` 保存：

```text
project_id       = 当前项目
run_id           = 当前 Run
platform_code    = NULL
prompt_id        = NULL
brand_id         = 目标品牌或配置竞品 ID
metric_code      = brand_comprehensive_rank
numerator        = NULL
denominator      = NULL
metric_value     = 综合排名整数
prompt_set_version = Run 的 Prompt 集版本
```

`metric_json` 固定结构：

```json
{
  "ranking_scope": "all_observed",
  "rank_score": "0.327500",
  "rank_value_sum": "13.100000",
  "rank_observation_count": 18,
  "rank_denominator": 40,
  "rank_coverage_rate": "0.4500",
  "average_rank": "2.3",
  "cohort_size": 238,
  "decay_factor": "0.65",
  "calculation_version": 1,
  "collection_source": "molizhishu"
}
```

### 1.5 API 契约

`GET /projects/{project_id}/competitor-analysis` 新增 Query 参数：

```text
global_rank_page      integer，默认 1，最小 1
global_rank_page_size integer，默认 20，范围 1..200
```

`data` 新增：

```json
{
  "comprehensive_rank_scope": "all_observed",
  "kpis": {
    "comprehensive_rank": 2
  },
  "boards": {
    "rank_competitiveness": [
      {
        "brand_id": 10,
        "brand_name": "目标品牌",
        "average_rank": "2.3",
        "rank_score": "0.327500",
        "comprehensive_rank": 2
      }
    ]
  },
  "global_rank_competitiveness": {
    "items": [],
    "total": 238,
    "page": 1,
    "page_size": 20,
    "cohort_size": 238,
    "ranking_scope": "all_observed"
  }
}
```

`global_rank_competitiveness.items[]` 固定字段：

```text
brand_id                 integer/null
brand_name               string
provider_brand_name      string/null
brand_key                string
is_configured            boolean
is_target                boolean
average_rank             string/null
rank_score               string/null
rank_observation_count   integer
rank_coverage_rate       string/null
comprehensive_rank       integer/null
```

未知品牌不返回伪造的 `mention_rate`、`share_of_voice`、`brand_score` 或情感指标。

`GET /projects/{project_id}/dashboard/overview`：

- `kpis.comprehensive_rank` 与竞品分析目标品牌一致；
- `competitor_preview.boards.*[]` 保留 `comprehensive_rank`；
- 不返回分页全品牌榜，避免大盘响应膨胀。

`GET /projects/{project_id}/provider-brand-rankings`：

- `items[]` 增加 `rank_score`、`rank_observation_count`、`rank_coverage_rate`、`comprehensive_rank`；
- 使用同一全品牌聚合函数并在全量排名后分页。

以下现有 `average_rank` 场景不增加 `comprehensive_rank`，因为响应行不是同一时点的跨品牌集合，无法定义可靠排名参照：

- 行业 Benchmark 的平均排名参考值；
- `conversation-questions` 的目标品牌单问题/单平台平均排名；
- `/provider-brand-rankings/trends` 的单品牌 Run 序列。配置品牌综合排名趋势统一使用通用 `/trends?metric_code=brand_comprehensive_rank`。

`GET /projects/{project_id}/trends`：

```text
metric_code=brand_comprehensive_rank
platform_scope=overall
brand_id 或 brand_ids 必填
platform_code/platform_codes 禁止
```

趋势项在通用字段之外增加：

```text
rank_score
cohort_size
ranking_scope
decay_factor
calculation_version
is_comparable
```

### 1.6 PDF 契约

品牌/竞品综合排名仅展示配置品牌，表头固定为：

```python
headers = ["品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"]
```

默认 Chromium PDF 和 ReportLab fallback 必须保持一致。`品牌得分` 继续使用现有 `brand_score`，不得改用 `rank_score`。

---

## 2. 文件结构

### 新建文件

- `backend/app/geo_monitoring/analysis/comprehensive_rankings.py`：全品牌排名纯计算、身份合并、并列名次分配。
- `backend/scripts/backfill_brand_comprehensive_rank.py`：历史 Run 综合排名快照幂等回填。
- `backend/tests/geo_monitoring/analysis/test_comprehensive_rankings.py`：纯算法测试。
- `backend/tests/geo_monitoring/test_brand_comprehensive_rank_backfill.py`：回填脚本服务层测试。
- `docs/change-notes/global-brand-comprehensive-ranking-trends.md`：接口、趋势、报告和回填增量说明。

### 修改文件

- `backend/app/geo_monitoring/analysis/brands.py`：提取并复用单个排名的指数价值函数。
- `backend/app/geo_monitoring/services/provider_brand_analysis.py`：数据库侧去重直方图聚合和全品牌分页结果。
- `backend/app/geo_monitoring/services/competitor_analysis.py`：配置品牌榜继承全局名次，新增分页全品牌榜。
- `backend/app/geo_monitoring/services/dashboard.py`：Overview 透传和预计算整体标量趋势读取。
- `backend/app/geo_monitoring/agents/nodes.py`：分析收尾阶段写入 Run 级配置品牌综合排名快照。
- `backend/app/geo_monitoring/schemas.py`：竞品分析、Dashboard 和全品牌榜新增字段。
- `backend/app/geo_monitoring/api/competitor_analysis.py`：新增全品牌榜分页参数。
- `backend/app/geo_monitoring/reports/renderer.py`：报告上下文注入配置品牌全局名次。
- `backend/app/geo_monitoring/reports/template_builder.py`：品牌排名行带出综合排名。
- `backend/app/geo_monitoring/reports/pdf_renderer.py`：ReportLab 五列表头和行数据。
- `backend/app/geo_monitoring/templates/report/structured_report.html.j2`：Chromium PDF 五列表头和行数据。
- `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`：全品牌接口指标和分页测试。
- `backend/tests/geo_monitoring/test_competitor_analysis_api.py`：全局名次、配置榜和过滤测试。
- `backend/tests/geo_monitoring/test_dashboard_api.py`：Overview 和趋势测试。
- `backend/tests/geo_monitoring/agents/test_graph.py`：分析收尾快照测试。
- `backend/tests/geo_monitoring/reports/test_report_rank_labels.py`：报告名次和 PDF/HTML 表头测试。

---

### Task 1: 建立全品牌综合排名纯计算模块

**Files:**
- Create: `backend/app/geo_monitoring/analysis/comprehensive_rankings.py`
- Modify: `backend/app/geo_monitoring/analysis/brands.py:96-135`
- Test: `backend/tests/geo_monitoring/analysis/test_comprehensive_rankings.py`
- Test: `backend/tests/geo_monitoring/analysis/test_brands.py`

**Interfaces:**
- Consumes: `Decimal decay_factor`、配置品牌 `BrandProfile`、数据库服务生成的排名直方图。
- Produces: `rank_value_for_position(rank: int, *, decay_factor: Decimal) -> Decimal`、`ProviderRankHistogram`、`ComprehensiveBrandRank`、`compute_comprehensive_brand_ranks(histograms, *, valid_answer_count, configured_brands, decay_factor)`。

- [ ] **Step 1: 编写指数价值复用测试**

```python
from decimal import Decimal

from app.geo_monitoring.analysis.brands import rank_value_for_position


def test_rank_value_for_position_uses_decimal_exponential_decay():
    p = Decimal("0.65")
    assert rank_value_for_position(1, decay_factor=p) == Decimal("1")
    assert rank_value_for_position(2, decay_factor=p) == Decimal("0.65")
    assert rank_value_for_position(3, decay_factor=p) == Decimal("0.4225")
```

- [ ] **Step 2: 运行测试证明当前缺少公共函数**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py::test_rank_value_for_position_uses_decimal_exponential_decay
```

Expected: FAIL，导入 `rank_value_for_position` 失败。

- [ ] **Step 3: 在 `brands.py` 提取单一公式入口**

```python
def rank_value_for_position(rank: int, *, decay_factor: Decimal) -> Decimal:
    if rank <= 0:
        raise ValueError("rank must be a positive integer")
    return decay_factor ** (rank - 1)
```

并把 `compute_rank_competitiveness()` 中的：

```python
rank_value_sum += decay_factor ** (rank - 1)
```

替换为：

```python
rank_value_sum += rank_value_for_position(rank, decay_factor=decay_factor)
```

- [ ] **Step 4: 编写全品牌排名、配置品牌零分种子和别名合并测试**

```python
from decimal import Decimal

from app.geo_monitoring.analysis.brands import BrandProfile
from app.geo_monitoring.analysis.comprehensive_rankings import (
    ProviderRankHistogram,
    compute_comprehensive_brand_ranks,
)


def test_comprehensive_rank_uses_all_observed_brands_and_seeds_configured_brands():
    histograms = (
        ProviderRankHistogram(1, "target", "目标品牌", 2, 4, True),
        ProviderRankHistogram(None, "unknown-a", "未知 A", 1, 2, False),
        ProviderRankHistogram(None, "unknown-a", "未知 A", 2, 2, False),
    )
    rows = compute_comprehensive_brand_ranks(
        histograms,
        valid_answer_count=10,
        configured_brands=(
            BrandProfile(1, "目标品牌", "target"),
            BrandProfile(2, "未出现竞品", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
    )

    by_key = {row.identity_key: row for row in rows}
    assert by_key["provider:unknown-a"].comprehensive_rank == 1
    assert by_key["brand:1"].comprehensive_rank == 2
    assert by_key["brand:2"].rank_score == Decimal("0.000000")
    assert by_key["brand:2"].rank_denominator == 10
```

```python
def test_same_metric_tuple_gets_competition_rank():
    rows = compute_comprehensive_brand_ranks(
        (
            ProviderRankHistogram(None, "a", "A", 1, 1, False),
            ProviderRankHistogram(None, "b", "B", 2, 1, False),
            ProviderRankHistogram(None, "c", "C", 2, 1, False),
        ),
        valid_answer_count=1,
        configured_brands=(),
        decay_factor=Decimal("0.65"),
    )
    assert [(row.brand_key, row.comprehensive_rank) for row in rows] == [
        ("a", 1),
        ("b", 2),
        ("c", 2),
    ]
```

- [ ] **Step 5: 实现不可变输入输出模型和排名函数**

```python
@dataclass(frozen=True)
class ProviderRankHistogram:
    brand_id: int | None
    brand_key: str
    brand_name: str
    effective_rank: int
    observation_count: int
    is_target: bool


@dataclass(frozen=True)
class ComprehensiveBrandRank:
    identity_key: str
    brand_id: int | None
    brand_key: str
    brand_name: str
    provider_brand_name: str | None
    is_configured: bool
    is_target: bool
    average_rank: Decimal | None
    rank_value_sum: Decimal
    rank_observation_count: int
    rank_denominator: int
    rank_coverage_rate: Decimal | None
    rank_score: Decimal | None
    top1_count: int
    top3_count: int
    top10_count: int
    comprehensive_rank: int | None
```

`compute_comprehensive_brand_ranks()` 必须：合并相同 `brand_id` 的直方图、为配置品牌补零分桶、使用未量化分子累计、同步累计 Top1/Top3/Top10 次数、最终按 6 位量化得分、按 4 位量化覆盖率、按 1 位量化平均排名，并用 competition ranking 分配名次。

- [ ] **Step 6: 运行纯算法回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py backend\tests\geo_monitoring\analysis\test_brands.py
```

Expected: PASS。

### Task 2: 用数据库直方图聚合全部 Provider 品牌

**Files:**
- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py:102-301`
- Test: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`

**Interfaces:**
- Consumes: Task 1 的 `ProviderRankHistogram` 和 `compute_comprehensive_brand_ranks()`。
- Produces: `aggregate_all_observed_brand_rankings(db, *, project_id, run_id, platform_codes, start_at, end_at) -> list[ComprehensiveBrandRank]`。

- [ ] **Step 1: 编写同 Answer 同配置品牌别名只计一次的失败测试**

构造同一 Answer 下两条不同 `normalized_brand_name`、相同 `brand_id` 的 Provider 排名，分别为第 2 和第 4；断言聚合后只有一个配置品牌，使用第 2 名，`rank_observation_count == 1`，覆盖率不超过 1。

```python
assert configured["rank_observation_count"] == 1
assert configured["average_rank"] == "2.0"
assert configured["rank_coverage_rate"] == "1.0000"
```

- [ ] **Step 2: 编写未知品牌参与全局排名且分页后名次不重编号的失败测试**

```python
response = client.get(
    f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
    params={"run_id": run_id, "page": 2, "page_size": 1},
)
item = response.json()["data"]["items"][0]
assert item["comprehensive_rank"] == 2
assert response.json()["data"]["total"] == 3
```

- [ ] **Step 3: 运行 Provider 品牌专项测试验证失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_provider_brand_rankings_api.py
```

Expected: FAIL，响应缺少 `rank_score` 或 `comprehensive_rank`。

- [ ] **Step 4: 实现两类数据库去重直方图查询**

配置品牌查询先按 `(answer_id, brand_id)` 取 `min(effective_rank)`，再按 `(brand_id, effective_rank)` 统计频次；未知品牌查询先按 `(answer_id, normalized_brand_name)` 去重，再按 `(normalized_brand_name, effective_rank)` 统计。两个查询均复用 `_base_conditions()` 的 Run、平台、时间和软删条件。

不得直接加载完整 ORM 对象，也不得在 SQL 中依赖数据库特定的指数函数；SQL 只生成直方图，指数价值由 Task 1 的 Python `Decimal` 函数计算。

- [ ] **Step 5: 改造 `aggregate_provider_brand_rankings()` 复用全局聚合结果**

输出序列化规则：

```python
{
    "brand_id": row.brand_id,
    "provider_brand_name": row.provider_brand_name,
    "brand_name": row.brand_name,
    "brand_key": row.brand_key,
    "is_configured": row.is_configured,
    "is_target": row.is_target,
    "average_rank": decimal_str(row.average_rank, Decimal("0.1")),
    "rank_score": decimal_str(row.rank_score, Decimal("0.000001")),
    "rank_observation_count": row.rank_observation_count,
    "rank_coverage_rate": decimal_str(row.rank_coverage_rate, Decimal("0.0001")),
    "comprehensive_rank": row.comprehensive_rank,
}
```

保持现有 `top1_rate`、`top3_rate`、`top10_rate` 字段，避免破坏 Provider 品牌榜调用方。
三个 TopN 比率分别使用 `top1_count / rank_denominator`、`top3_count / rank_denominator`、`top10_count / rank_denominator`，不得改成除以 `rank_observation_count`。

- [ ] **Step 6: 运行 Provider 品牌 API 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_provider_brand_rankings_api.py
```

Expected: PASS。

### Task 3: 竞品分析接入全品牌名次和独立分页榜

**Files:**
- Modify: `backend/app/geo_monitoring/api/competitor_analysis.py:18-45`
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py:485-770`
- Modify: `backend/app/geo_monitoring/schemas.py:1504-1549`
- Test: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`

**Interfaces:**
- Consumes: Task 2 的全品牌排名结果。
- Produces: 配置品牌 `comprehensive_rank`、`comprehensive_rank_scope`、分页 `global_rank_competitiveness`。

- [ ] **Step 1: 编写全局名次不因配置榜过滤而压缩的失败测试**

```python
data = response.json()["data"]
target = next(row for row in data["boards"]["rank_competitiveness"] if row["is_target"])
assert data["comprehensive_rank_scope"] == "all_observed"
assert target["comprehensive_rank"] == 2
assert data["kpis"]["comprehensive_rank"] == 2
assert data["global_rank_competitiveness"]["items"][0]["is_configured"] is False
```

- [ ] **Step 2: 编写过滤范围实时重算测试**

同一 Run 构造两个平台，使目标品牌在全平台第 2、过滤单个平台后第 1；断言 `platform_codes` 过滤返回第 1，且不读取未过滤快照。

- [ ] **Step 3: 编写 official Run 的配置品牌范围测试**

```python
assert data["comprehensive_rank_scope"] == "configured"
assert data["global_rank_competitiveness"]["items"] == []
assert all(row["comprehensive_rank"] is not None for row in data["boards"]["rank_competitiveness"])
```

- [ ] **Step 4: 运行竞品分析测试验证失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
```

Expected: FAIL，新增字段和全品牌榜不存在。

- [ ] **Step 5: 添加分页参数并扩展 schema**

API 参数固定为：

```python
global_rank_page: int = Query(1, ge=1),
global_rank_page_size: int = Query(20, ge=1, le=200),
```

Schema 固定增加：

```python
comprehensive_rank: int | None = None
```

`CompetitorAnalysisBoardRowRead.brand_id` 保持配置品牌非空；新增独立 `GlobalBrandRankingItemRead` 使用 `brand_id: int | None`，不要放宽配置榜的身份约束。

- [ ] **Step 6: 在 service 中分离计算全集和配置展示集**

模力指数分支调用 Task 2 聚合一次，生成：

```python
rank_by_brand_id = {
    row.brand_id: row.comprehensive_rank
    for row in global_rows
    if row.brand_id is not None
}
```

然后：

- 给所有现有配置榜行回填同一 `comprehensive_rank`；
- `boards.rank_competitiveness` 按综合排名排序；
- `kpis.comprehensive_rank` 取目标品牌全局名次；
- 全品牌列表完成排名后再切片；
- `mention_rate`、`mention_count`、`share_of_voice` 继续来自原有配置品牌聚合，不从 Provider 观测伪造。

- [ ] **Step 7: 运行竞品分析测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
```

Expected: PASS。

### Task 4: 在分析收尾阶段保存配置品牌 Run 级快照

**Files:**
- Modify: `backend/app/geo_monitoring/agents/nodes.py:501-613,1086-1151`
- Test: `backend/tests/geo_monitoring/agents/test_graph.py`

**Interfaces:**
- Consumes: Task 2 的未过滤全品牌聚合结果。
- Produces: `geo_metric_snapshot.metric_code="brand_comprehensive_rank"` 的 overall 品牌快照。

- [ ] **Step 1: 编写只保存目标品牌和竞品的失败测试**

```python
rows = session.execute(
    select(MetricSnapshot).where(
        MetricSnapshot.run_id == run_id,
        MetricSnapshot.metric_code == "brand_comprehensive_rank",
        MetricSnapshot.is_deleted.is_(False),
    )
).scalars().all()

assert {row.brand_id for row in rows} == {target_id, competitor_id}
assert all(row.platform_code is None for row in rows)
assert all(row.prompt_id is None for row in rows)
assert all(row.metric_value is not None for row in rows)
```

- [ ] **Step 2: 编写强制重分析幂等和过期竞品软删测试**

第一次分析保存目标品牌和两个竞品；把其中一个竞品改为 candidate 后强制重分析，断言唯一索引不冲突，旧竞品综合排名快照被软删除。

- [ ] **Step 3: 运行 Agent 持久化测试验证失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py
```

Expected: FAIL，没有 `brand_comprehensive_rank` 快照。

- [ ] **Step 4: 允许通用快照 upsert 使用 `platform_code=None`**

签名调整为：

```python
def _find_metric_snapshot_for_upsert(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    metric_code: str,
    platform_code: str | None,
    prompt_id: int | None,
    brand_id: int | None = None,
) -> MetricSnapshot | None:
```

`platform_code is None` 时显式使用 `MetricSnapshot.platform_code.is_(None)`。

- [ ] **Step 5: 增加 `_upsert_run_comprehensive_rank_snapshots()`**

每条 payload：

```python
payload = {
    "project_id": project_id,
    "run_id": run.id,
    "platform_code": None,
    "prompt_id": None,
    "brand_id": row.brand_id,
    "metric_code": "brand_comprehensive_rank",
    "numerator": None,
    "denominator": None,
    "metric_value": Decimal(row.comprehensive_rank),
    "metric_json": {
        "brand_name": row.brand_name,
        "brand_type": configured_brand_type,
        "ranking_scope": "all_observed",
        "rank_score": str(row.rank_score) if row.rank_score is not None else None,
        "rank_value_sum": str(row.rank_value_sum),
        "rank_observation_count": row.rank_observation_count,
        "rank_denominator": row.rank_denominator,
        "rank_coverage_rate": str(row.rank_coverage_rate),
        "average_rank": str(row.average_rank) if row.average_rank is not None else None,
        "cohort_size": len(global_rows),
        "decay_factor": str(settings.RANK_COMPETITIVENESS_DECAY_FACTOR),
        "calculation_version": 1,
        "collection_source": run.collection_source,
    },
    "prompt_set_version": run.prompt_set_version,
    "is_comparable": True,
    "completeness_rate": completeness_rate,
    "snapshot_at": now,
}
```

仅 `run.collection_source == "molizhishu"` 时写 `all_observed` 快照。写入前软删除同 Run 下不再属于目标/竞品的活动快照。

- [ ] **Step 6: 在 `persist_results()` 的平台循环结束后、最终 commit 前调用**

调用只执行一次，不放进每个平台循环。Provider 排名计算不依赖 LLM；Run 为 `partial_success` 但存在有效 Answer 时仍保存。

- [ ] **Step 7: 运行 Agent 持久化测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py
```

Expected: PASS。

### Task 5: 支持综合排名趋势查询

**Files:**
- Modify: `backend/app/geo_monitoring/services/dashboard.py:45-56,109-133,214-370,432-525`
- Modify: `backend/app/geo_monitoring/api/dashboard.py:42-81`
- Test: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**
- Consumes: Task 4 的 overall 快照。
- Produces: `metric_code=brand_comprehensive_rank` 趋势序列。

- [ ] **Step 1: 编写参数边界失败测试**

```python
response = client.get(
    f"/api/geo-monitoring/projects/{project_id}/trends",
    params={"metric_code": "brand_comprehensive_rank", "brand_id": target_id},
)
assert response.json()["code"] == 40066
```

再断言以下组合返回业务错误：

- 缺少 `brand_id`/`brand_ids`；
- `platform_scope=per_platform`；
- 传入 `platform_code`；
- 传入 `platform_codes`。

- [ ] **Step 2: 编写趋势直接读取序数、不执行比率聚合的失败测试**

```python
response = client.get(
    f"/api/geo-monitoring/projects/{project_id}/trends",
    params={
        "metric_code": "brand_comprehensive_rank",
        "brand_id": target_id,
        "platform_scope": "overall",
    },
)
item = response.json()["data"]["items"][0]
assert item["metric_value"] == "2.000000"
assert item["rank_score"] == "0.327500"
assert item["cohort_size"] == 238
assert item["ranking_scope"] == "all_observed"
```

- [ ] **Step 3: 运行 Dashboard 测试验证失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
```

Expected: FAIL，现有 overall 路径忽略 `metric_value` 并尝试聚合空分子分母。

- [ ] **Step 4: 增加预计算整体标量分类和专用查询路径**

```python
_OVERALL_PRECOMPUTED_SCALAR_METRICS = frozenset({"brand_comprehensive_rank"})
```

`build_project_trends()` 对该指标执行固定校验，并调用 `_build_precomputed_overall_trend_page()`。该函数只查询 `platform_code IS NULL` 快照，沿用“同一日历日只保留最新 Run”的规则，直接返回 `metric_value`，不得进入 `_build_overall_trend_page()` 的分子分母聚合。

- [ ] **Step 5: 从 `metric_json` 展开排名解释字段**

```python
if row.metric_code == "brand_comprehensive_rank":
    payload.update(
        rank_score=metric_json.get("rank_score"),
        cohort_size=metric_json.get("cohort_size"),
        ranking_scope=metric_json.get("ranking_scope"),
        decay_factor=metric_json.get("decay_factor"),
        calculation_version=metric_json.get("calculation_version"),
        is_comparable=row.is_comparable,
    )
```

- [ ] **Step 6: 增加跨运行可比性测试**

相同 `prompt_set_version`、`decay_factor`、`ranking_scope`、`calculation_version` 返回 `is_comparable=true`；任一项变化时对应趋势点返回 `is_comparable=false`，但保留原始名次和 `rank_score`。

- [ ] **Step 7: 运行 Dashboard 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
```

Expected: PASS。

### Task 6: Dashboard Overview 透传综合排名

**Files:**
- Modify: `backend/app/geo_monitoring/services/dashboard.py:1070-1305`
- Modify: `backend/app/geo_monitoring/schemas.py:1551-1596`
- Test: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**
- Consumes: Task 3 的竞品分析结果。
- Produces: Overview 目标品牌 KPI 和竞品预览综合排名。

- [ ] **Step 1: 编写 Overview 与竞品分析一致性失败测试**

```python
assert overview["kpis"]["comprehensive_rank"] == competitor["kpis"]["comprehensive_rank"]
for board_name in ("mention_rate", "average_rank", "rank_competitiveness", "mention_count"):
    expected = {
        row["brand_id"]: row["comprehensive_rank"]
        for row in competitor["boards"][board_name][:5]
    }
    actual = {
        row["brand_id"]: row["comprehensive_rank"]
        for row in overview["competitor_preview"]["boards"][board_name]
    }
    assert actual == expected
```

- [ ] **Step 2: 运行目标测试验证失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py -k comprehensive_rank
```

Expected: FAIL，Overview schema/KPI 缺少字段。

- [ ] **Step 3: 扩展 KPI schema 和空载结构**

```python
class DashboardOverviewKpiRead(BaseModel):
    comprehensive_rank: int | None = None
```

空载 KPI 固定 `comprehensive_rank=None`；正常结果直接读取竞品分析目标品牌 KPI。预览只切片，不重新排名。

- [ ] **Step 4: 运行 Overview 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py -k "overview or comprehensive_rank"
```

Expected: PASS。

### Task 7: 报告和 PDF 使用配置品牌全局名次

**Files:**
- Modify: `backend/app/geo_monitoring/reports/renderer.py:520-766`
- Modify: `backend/app/geo_monitoring/reports/template_builder.py:159-309,665-675`
- Modify: `backend/app/geo_monitoring/reports/pdf_renderer.py:296-329`
- Modify: `backend/app/geo_monitoring/templates/report/structured_report.html.j2:254-277`
- Test: `backend/tests/geo_monitoring/reports/test_report_rank_labels.py`

**Interfaces:**
- Consumes: Task 3 的配置品牌全局名次映射或 Task 4 的 canonical 快照。
- Produces: 报告 `brand_ranking.rows[].comprehensive_rank` 和两条 PDF 五列表格。

- [ ] **Step 1: 编写报告数据与全局名次一致的失败测试**

```python
document = build_structured_report(context)
section = document.get_section("brand_ranking")
target = next(row for row in section.data["rows"] if row["is_target"])
assert target["comprehensive_rank"] == 2
assert target["comprehensive_rank_label"] == "2"
```

- [ ] **Step 2: 编写 HTML 和 ReportLab 表头失败测试**

```python
expected_headers = ["品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"]
html = render_structured_html(document)
for header in expected_headers:
    assert header in html
assert "排名覆盖率" not in html
assert "排名观测数" not in html
```

ReportLab PDF 经 `pypdf` 提取文本后执行相同表头断言。

- [ ] **Step 3: 运行报告测试验证失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_report_rank_labels.py --basetemp .pytest-tmp
```

Expected: FAIL，报告行缺少综合排名且仍为旧七列表头。

- [ ] **Step 4: 报告上下文注入 `comprehensive_rank_by_brand_id`**

完整 Run 优先读取 `brand_comprehensive_rank` 快照；历史 Run 缺快照时复用 Task 2 动态计算。禁止在 `template_builder.py` 中自行根据跨平台平均值重新排名。

- [ ] **Step 5: 扩展品牌聚合行并保持品牌得分原语义**

```python
{
    "brand_id": bucket["brand_id"],
    "brand_name": bucket["brand_name"],
    "comprehensive_rank": comprehensive_rank,
    "comprehensive_rank_label": str(comprehensive_rank) if comprehensive_rank is not None else "—",
    "mention_percent": mention_percent,
    "share_of_voice_percent": share_of_voice_percent,
    "brand_score": brand_score,
}
```

- [ ] **Step 6: 修改 ReportLab 五列表格**

```python
headers = ["品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"]
rows.append(
    [
        name,
        item["mention_percent"],
        item["comprehensive_rank_label"],
        item["share_of_voice_percent"],
        str(item["brand_score"]) if item["brand_score"] is not None else "—",
    ]
)
```

五列宽度使用 `_col_widths([2.6, 2.4, 1.3, 1.7, 1.4])`，确保中文表头不换行。

- [ ] **Step 7: 同步 Chromium HTML 表格**

Jinja 表头和单元格顺序与 ReportLab 完全一致。默认 PDF 引擎走 HTML→Chromium，不能只修改 `pdf_renderer.py`。

- [ ] **Step 8: 运行报告测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
```

Expected: PASS。

### Task 8: 增加历史快照回填脚本

**Files:**
- Create: `backend/scripts/backfill_brand_comprehensive_rank.py`
- Create: `backend/tests/geo_monitoring/test_brand_comprehensive_rank_backfill.py`

**Interfaces:**
- Consumes: Task 2 全品牌聚合和 Task 4 快照 upsert。
- Produces: 支持项目/Run/批次过滤的幂等历史回填 CLI。

- [ ] **Step 1: 编写 dry-run 和幂等测试**

```python
result = backfill_brand_comprehensive_ranks(
    session,
    project_id=project_id,
    run_id=run_id,
    batch_size=100,
    dry_run=True,
)
assert result.planned_snapshots == 2
assert result.written_snapshots == 0
```

随后以 `dry_run=False` 连续执行两次，断言活动快照数量始终等于目标品牌加竞品数量。

- [ ] **Step 2: 实现回填服务入口**

```python
@dataclass(frozen=True)
class BackfillSummary:
    scanned_runs: int
    skipped_runs: int
    planned_snapshots: int
    written_snapshots: int


def backfill_brand_comprehensive_ranks(
    db: Session,
    *,
    project_id: int | None,
    run_id: int | None,
    batch_size: int,
    dry_run: bool,
) -> BackfillSummary:
```

函数体按以下确定流程实现：查询满足条件的模力指数 Run；逐 Run 调用 Task 2 全品牌聚合；筛选目标品牌和竞品；dry-run 只累计 `planned_snapshots`；非 dry-run 调用 Task 4 的快照 upsert；每处理 `batch_size` 个 Run 提交一次；异常时回滚当前批次并向上抛出。

实现只扫描 `collection_source=molizhishu` 且存在 Provider 排名数据的 Run；按批次提交；dry-run 执行计算但不写库。

- [ ] **Step 3: 实现 CLI 参数**

```text
--project-id INTEGER
--run-id INTEGER
--batch-size INTEGER，默认 100，最小 1
--dry-run
```

数据库连接只使用项目 `DATABASE_URL` 和 `backend/.venv`，禁止在脚本中硬编码地址。

- [ ] **Step 4: 运行回填测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_comprehensive_rank_backfill.py
```

Expected: PASS。

### Task 9: 文档增量与完整验收

**Files:**
- Create: `docs/change-notes/global-brand-comprehensive-ranking-trends.md`
- Verify: `docs/API接口文档.md`
- Verify: `docs/采集任务生命周期说明.md`

**Interfaces:**
- Consumes: Tasks 1-8 的最终代码契约。
- Produces: 功能分支 change-note、验收记录和集成分支同步清单。

- [ ] **Step 1: 编写 change-note**

文档必须明确记录：

- 全品牌排名集合、身份合并和单 Answer 去重；
- competition ranking 并列口径；
- 竞品分析、Provider 品牌榜、Dashboard Overview、趋势接口字段；
- `geo_metric_snapshot` overall 快照结构；
- filtered 查询不落快照；
- PDF 五列表头；
- 历史回填方式；
- 无迁移、无生产配置变化；
- 集成阶段需要同步 API 总文档和原型映射。

- [ ] **Step 2: 运行专项测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py backend\tests\geo_monitoring\analysis\test_brands.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_provider_brand_rankings_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_comprehensive_rank_backfill.py
```

Expected: 全部 PASS。

- [ ] **Step 3: 运行 GEO 模块回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

Expected: 全部 PASS；无真实 Provider 或 LLM 请求。

- [ ] **Step 4: 检查文档和 diff**

```powershell
git diff --check
git status --short
```

Expected: 无空白错误；变更仅包含本方案列出的代码、测试和 change-note。

- [ ] **Step 5: 同步 CodeGraph**

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: 源码索引同步成功；若索引命令单独失败，记录失败输出，不推翻已通过的自动化测试。

---

## 3. 错误与兼容策略

### 3.1 新业务错误

为综合排名趋势保留独立错误码，实施时同步 change-note：

```text
40066：brand_comprehensive_rank 仅支持 platform_scope=overall
40067：brand_comprehensive_rank 必须指定 brand_id 或 brand_ids
40068：brand_comprehensive_rank 不支持 platform_code/platform_codes
```

### 3.2 历史数据

- 历史 Run 无快照时，竞品分析和报告可以从原始 Provider 排名实时计算。
- 趋势接口只返回已经存在快照的 Run，不静默补零。
- 上线后由回填脚本补齐历史快照；Alembic 不执行无界数据重算。

### 3.3 非模力指数 Run

- 继续使用本地配置品牌排名竞争力。
- `comprehensive_rank_scope="configured"`。
- `global_rank_competitiveness.items=[]`。
- 不写 `all_observed` 综合排名趋势快照，避免与 Provider 全品牌口径混合。

### 3.4 配置变更

- 历史快照保留分析当时的 `brand_id` 和名次。
- 强制重分析同一 Run 时按当前目标品牌/竞品配置幂等更新，并软删除不再属于配置范围的旧快照。
- 未配置品牌后续被添加为竞品，不自动改写历史；需要显式回填或强制重分析。

---

## 4. 完成标准

- 模力指数综合排名真实包含全部出现品牌，且配置品牌名次不会因接口只展示配置品牌而压缩。
- 同一 Answer、同一配置品牌的多个 Provider 别名只贡献一次排名。
- 全品牌榜完成排名后分页，第二页名次延续全量结果。
- 竞品分析四个配置榜中同一品牌的 `comprehensive_rank` 一致。
- Dashboard Overview 与竞品分析目标品牌名次一致。
- 完整 Run 只保存目标品牌和竞品 overall 快照；未知品牌不落快照。
- 综合排名趋势直接读取预计算 `metric_value`，不执行平台聚合。
- 趋势同时返回 `rank_score` 和 `cohort_size`，并暴露可比性元数据。
- 平台/时间过滤查询实时重算且不覆盖 canonical 快照。
- Chromium PDF 与 ReportLab PDF 均使用 `["品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"]`。
- `品牌得分` 继续使用 `brand_score`，未被排名竞争力分数替换。
- 历史回填支持 dry-run、批量和幂等执行。
- 无数据库结构迁移、无真实外部调用、专项与 GEO 模块回归通过、CodeGraph 已同步。

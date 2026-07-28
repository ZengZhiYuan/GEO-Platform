# 每日最新 Run 时间范围指标与 Redis 预热 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 项目级页面接口在时间筛选下按项目本地自然日选择最新可用 Run，基于这些 Run 的既有分析结果和结构化事实合并计算指标与趋势，并在分析完成后异步预热近 7 天、近 30 天标准页面结果到独立 Redis。

**Architecture:** 新增统一的 Run 选择服务，但区分“页面指标 Scope”和“历史趋势 Scope”，避免改变 `/trends` 与 Provider 趋势的既有 `run_id` 语义。优先复用已经持久化的 `PlatformAnalysis`、`MetricSnapshot`、`SourceStat` 和现有排名聚合 SQL；Python 继续作为 Decimal、排名公式和响应组装的唯一事实来源。Redis 只缓存可重建的标准页面 payload，故障时回源数据库，不参与指标正确性。

**Tech Stack:** Python、FastAPI、SQLAlchemy 2.0、Pydantic、PostgreSQL、SQLite 测试、Dramatiq、Redis、Alembic、Pytest、Decimal。

## Global Constraints

- 数据库存储时间是 `Asia/Shanghai` naive datetime；必须复用 `app.core.timezone.from_store/to_store`，不得自行假设 UTC。
- Run 的业务日期取 `MonitorRun.completed_at`，它是当前采集终态时间；不得使用 `MetricSnapshot.snapshot_at` 作为 Run 日期，因为重分析会刷新快照时间。
- 候选 Run 必须满足 `analysis_status IN ('completed', 'partial_success')`、`is_deleted=false`、`completed_at IS NOT NULL`。
- 期间锚点决定 `prompt_set_version` 和 `collection_source`；参与聚合的 Run 必须与锚点相同，避免混合 Prompt 集与官方/模力指数排名口径。
- 同一项目本地日期按 `(completed_at DESC, id DESC)` 选择一条 Run；当天新 Run 缺少平台数据时不得回退当天旧 Run。
- `start_at`、`end_at` 继续支持单边筛选，不新增原项目没有的“必须成对”限制，也不在本次需求中引入任意 90 天上限。
- 显式 `run_id` 的普通页面接口保持单 Run 兼容，`start_at/end_at` 继续过滤该 Run 的 `Answer.collected_at`。
- Provider 趋势接口的 `run_id` 保持“Prompt 版本锚点”语义，不能改成只返回该 Run。
- `/trends` 当前没有 `run_id` 参数，不新增 `run_id`；它始终返回同版本、同来源的历史 daily-latest Run 序列。
- 期间模式包含选中 Run 的完整数据，不再用 `Answer.collected_at` 二次裁剪这些 Run。
- 比率先汇总分子和分母再计算；平均排名按排名总和/观测数；综合排名合并排名直方图后重新分配 competition rank。
- SQLAlchemy/PostgreSQL 负责 Run 过滤、集合 JOIN、分组、去重、分页和排名直方图；Python 继续负责公式、Decimal 量化、品牌身份、可比性和响应组装。
- 期间 Dashboard 的确定性数值跨 Run 聚合；`improvement_json`、风险摘要等不可加总的 LLM 字段只取锚点 Run，并返回其来源 Run。
- Redis 不缓存正文、完整推理、截图、引用原文、评价标签 LLM 结果或导出文件。
- 当前 `REDIS_URL`、Dramatiq broker 和 `geo:cred` 凭证池配置及代码路径保持不变；新增缓存只能使用独立的 `ANALYTICS_CACHE_REDIS_*` 连接配置，禁止回退或复用现有 `REDIS_URL`。
- 所有 `geo:analytics:*` payload 缓存键固定设置 7 天 TTL（`604800` 秒）；并发预热锁使用独立的短 TTL，不得把锁的过期时间当作业务缓存 TTL。
- 所有新增查询先调用 `require_active_project` 或 `get_run`，保持租户隔离；缓存 key 的 tenant_id 来自已校验的 `MonitorProject`。
- 测试使用 SQLite、Stub broker 和 fake Redis，不访问真实 Provider、付费 LLM 或生产 Redis。
- 当前功能分支新增 `docs/change-notes/`，不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。
- 未经用户明确授权，不创建、切换、提交或推送分支。

---

## 0. 基于当前代码的审计修订

原方案中以下假设与当前仓库不一致，本版已经修正：

| 原方案问题 | 当前代码事实 | 修订 |
| --- | --- | --- |
| 所有接口都有 `run_id/start_at/end_at` | `/projects/{project_id}/trends` 只有 `start_at/end_at`，没有 `run_id` | 趋势使用独立 history scope，不新增 `run_id` |
| 所有显式 `run_id` 都是单 Run | Provider trends 的 `run_id` 是版本锚点，当前仍查询多个 Run | 保留版本锚点语义 |
| 无筛选统一返回 latest Run | `/trends` 无筛选时返回历史快照 | 页面指标和趋势拆成两个 resolver |
| 时间边界必须成对且最多 90 天 | 当前五个 API 文件均允许单边时间筛选且没有 90 天限制 | 保持开放边界，不新增破坏性校验 |
| 新建通用 `period_metric_facts.py` 重写所有指标事实 | 现有 `PlatformAnalysis.summary_json.metrics` 已保存可加总分子/分母，竞品服务已能合并多个平台分析行 | 删除重复事实层，泛化现有聚合函数到 `run_ids` |
| 期间 Dashboard 所有字段都可合并 | `improvement_json/summary_json.risk` 属于单次 Run 的 LLM 输出 | 数值聚合，LLM 字段取 anchor，并标明来源 |
| 评价标签需要新增样本配置 | 已有 `EVALUATION_TAGS_LLM_MAX_ANSWERS=50` | 复用现有配置，不新增同义设置 |
| 预热趋势、评价标签、详情、导出 | 这些请求参数组合多，评价标签还可能调用 LLM | 只预热确定性的标准页面 payload |
| 新 worker 只改 compose | 当前 Jenkinsfile、Jenkinsfile.prod 和 deployment contract 明确列出每个 worker | 同步修改 CI/CD 参数和部署契约 |
| Run 索引用普通四列索引 | 当前查询只关心未删除且已分析成功的 Run | 使用 PostgreSQL partial index，SQLite 保留可测试等价索引 |

本次仍不新增业务汇总表。现有事实表和分析表足以实现第一阶段；只有在 PostgreSQL 实测 30 天冷查询持续超出目标时，才另立方案评估持久化日汇总表。

---

## 1. Run 选择契约

### 1.1 数据结构

Create `backend/app/geo_monitoring/services/analysis_scope.py`：

```python
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

ScopeMode = Literal["single_run", "latest_run", "daily_latest"]


@dataclass(frozen=True)
class AnalysisScope:
    mode: ScopeMode
    project_id: int
    tenant_id: int | None
    anchor_run_id: int | None
    run_ids: tuple[int, ...]
    run_dates: tuple[tuple[int, date], ...]
    requested_start_at: datetime | None
    requested_end_at: datetime | None
    answer_start_at: datetime | None
    answer_end_at: datetime | None
    timezone: str
    prompt_set_version: str | None
    collection_source: str | None
    selection_fingerprint: str
```

`answer_start_at/answer_end_at` 仅在 `single_run` 中保留；`daily_latest` 对选中 Run 使用完整数据。

`selection_fingerprint` 必须由所选 Run 的 `(id, completed_at, analysis_status, updated_at)`、anchor、版本、来源、规范化边界和项目时区稳定序列化后计算；不能只哈希 run_id。这样重分析更新 Run 后会生成新 revision。

### 1.2 页面指标 resolver

```python
def resolve_metric_scope(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> AnalysisScope:
    project = require_active_project(db, project_id)
    if start_at is not None and end_at is not None and start_at > end_at:
        raise BusinessException(code=422, message="start_at 不能晚于 end_at")
    if run_id is not None:
        return _single_run_scope(db, project, run_id, start_at, end_at)
    if start_at is None and end_at is None:
        return _latest_run_scope(db, project)
    return _daily_latest_scope(db, project, start_at=start_at, end_at=end_at)
```

规则：

- `run_id`：单 Run；时间继续过滤 Answer，保持兼容。
- 无 `run_id` 且无时间：复用当前 `_select_latest_run` 语义，优先最新 analyzed，必要时回退最新终态。
- 无 `run_id` 且任一时间边界存在：选择时间范围内每日最新 analyzed Run。

### 1.3 历史趋势 resolver

```python
def resolve_history_scope(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    anchor_run_id: int | None = None,
    required_collection_source: str | None = None,
) -> AnalysisScope:
    project = require_active_project(db, project_id)
    anchor = (
        _validated_anchor_run(db, project.id, anchor_run_id)
        if anchor_run_id is not None
        else _latest_eligible_anchor(
            db,
            project.id,
            start_at=start_at,
            end_at=end_at,
            required_collection_source=required_collection_source,
        )
    )
    return _daily_latest_scope(
        db,
        project,
        start_at=start_at,
        end_at=end_at,
        anchor=anchor,
        required_collection_source=required_collection_source,
    )
```

规则：

- `/trends`：无显式 anchor，锚定筛选范围内最新可用 Run；无时间时锚定全历史最新可用 Run。
- Provider trends：`run_id` 作为 anchor；缺省取最新 `molizhishu` Run。
- Provider trends 的显式 anchor 可以位于 `start_at/end_at` 之外；它只提供 Prompt 集版本和采集来源约束，返回数据仍由日期范围筛选。
- Source type trends：显式 `run_id` 仍走 single Run；未传时走 history scope。
- history scope 即使没有时间边界也按每日选一条 Run，并限定同版本、同来源。

### 1.4 时区与日期

```python
def run_local_date(completed_at: datetime, timezone_name: str) -> date:
    return from_store(completed_at).astimezone(ZoneInfo(timezone_name)).date()
```

查询边界处理：

- aware datetime：先转项目时区，再转存储时区 naive。
- naive datetime：解释为项目本地墙钟时间，再转存储时区 naive。
- 单边边界直接形成 SQL 的 `>=` 或 `<=`。
- SQL 只取候选 Run 行；最多每天保留一条的逻辑在 Python 完成，以保证 SQLite/PostgreSQL 测试一致。

### 1.5 Scope 指纹与 API 输出

`selection_fingerprint` 的 SHA-256 输入包括：

```text
project_id|mode|normalized_start|normalized_end|project_timezone|
prompt_set_version|collection_source|
按 run_id 排序的 run_id:run_updated_at
```

新增 schema：

```python
class AnalysisDataScopeRead(BaseModel):
    mode: Literal["single_run", "latest_run", "daily_latest"]
    anchor_run_id: int | None = None
    run_ids: list[int] = Field(default_factory=list)
    run_count: int = 0
    start_at: datetime | None = None
    end_at: datetime | None = None
    timezone: str
    prompt_set_version: str | None = None
    collection_source: str | None = None
```

普通 JSON 页面响应增加 `data_scope`。原 `run_id` 字段继续返回 `anchor_run_id`；文档明确该字段只用于单 Run 审计/报告跳转，不表示期间结果只来自一个 Run。

---

## 2. 接口改造矩阵

### 2.1 页面指标：使用 `resolve_metric_scope`

| 接口 | 当前参数 | 改造 |
| --- | --- | --- |
| `GET /projects/{project_id}/dashboard/overview` | 已有 `run_id/start_at/end_at` | 期间聚合 KPI、平台数值和三个预览；LLM 字段取 anchor |
| `GET /projects/{project_id}/competitor-analysis` | 已有 `run_id/start_at/end_at` | 跨 Run 合并现有平台分析指标与综合排名 |
| `GET /projects/{project_id}/competitor-analysis/global-rank-competitiveness` | 已有 `run_id/start_at/end_at` | Provider 排名直方图扩展为 `run_ids` 后重新完整排名、再分页 |
| `GET /projects/{project_id}/conversation-questions` | 已有 `run_id/start_at/end_at` | 按同一 Prompt 集跨 Run 聚合 |
| `GET /projects/{project_id}/conversation-questions/{prompt_id}/answers` | 已有 `run_id/start_at/end_at` | 返回 scope 内该 Prompt 的回答，item 增加 `run_id/run_no` |
| `GET /projects/{project_id}/conversation-questions/{prompt_id}/evaluation-tags` | 已有 `run_id/start_at/end_at` | scope 内聚类；复用 `EVALUATION_TAGS_LLM_MAX_ANSWERS` |
| `GET /projects/{project_id}/conversation-questions/export` | 已有 `run_id/start_at/end_at` | 与主表使用相同 scope；文件流不加 JSON `data_scope` |
| `GET /projects/{project_id}/source-analysis` | 已有 `run_id/start_at/end_at` | 跨 Run 聚合 `SourceStat`，全窗口 URL/站点去重 |
| `GET /projects/{project_id}/source-analysis/export` | 已有 `run_id/start_at/end_at` | 与主接口使用相同 scope |
| `GET /projects/{project_id}/provider-brand-rankings` | 已有 `run_id/start_at/end_at` | `molizhishu` scope 内合并排名观测 |

### 2.2 趋势：使用 history scope

| 接口 | 当前特殊语义 | 改造 |
| --- | --- | --- |
| `GET /projects/{project_id}/trends` | 没有 `run_id`，当前按不同分支各自同日去重 | 先得到全局 daily-latest Run IDs，再让所有平台、品牌和 metric 分支共用 |
| `GET /projects/{project_id}/source-analysis/type-trends` | 显式 `run_id` 是单 Run；日期当前来自 Answer | 显式 Run 保持兼容；否则每个 selected Run 按 Run 业务日期形成一个点 |
| `GET /projects/{project_id}/provider-brand-rankings/trends` | `run_id` 是 Prompt 版本锚点 | 保持 anchor 语义，在同版本 Run 中每日选最新一条 |

`/trends` 已有 `start_at/end_at`，不新增参数。分页响应继续保持 `items/total/page/page_size`，route 从 `paginate(...)` 改为 `success(data)`，使 service 可以在同一 `data` 中增加 `data_scope` 而不改变原分页字段。

### 2.3 新增期间信源 URL 下钻

```text
GET /projects/{project_id}/source-analysis/source-urls
```

参数：

```text
domain          必填
run_id          可选
platform_codes  可选
start_at        可选
end_at          可选
page            默认 1
page_size       默认 20，最大 100
```

它复用 metric scope，按规范化 URL 在全部选中 Run 中去重并累计引用次数。现有 `GET /runs/{run_id}/source-urls` 保持单 Run 审计契约。

### 2.4 不改造

以下接口有明确运行、审计或报告语义：

```text
GET  /projects/{project_id}/dashboard
GET  /runs/{run_id}/analysis
GET  /runs/{run_id}/answers
GET  /answers/{answer_id}
GET  /runs/{run_id}/query-tasks
GET  /runs/{run_id}/source-urls
GET  /runs/{run_id}/reports/preview
GET  /runs/{run_id}/reports
POST /runs/{run_id}/reports
GET  /reports/{report_id}
GET  /reports/{report_id}/download
GET  /projects/overview
```

期间报告不在本计划中。Dashboard 期间结果的 `run_id` 是 anchor；下载报告仍生成 anchor Run 报告。

---

## 3. 计算边界

### 3.1 Dashboard

期间模式：

- `PlatformAnalysis.run_id.in_(scope.run_ids)` 加载选中 Run 的分析行。
- `_aggregate_analysis_summary` 已按分子/分母和观测数合并多个分析行，可直接用于跨 Run 总 KPI。
- 平台卡先按 `platform_code` 分组，再调用同一聚合逻辑。
- `top_competitors` 从期间竞品聚合结果生成。
- `top_sources` 从期间 `SourceStat` 聚合结果生成。
- `prompt_competitiveness_summary`、`improvement_json`、`summary_json.risk` 取该平台 anchor Run 行；新增 `insight_run_id`。
- `comprehensive_rank` 不平均单 Run 名次：官方来源从期间配置品牌事实重排；模力指数来源合并 Provider 排名直方图后重排。

`single_run + start_at/end_at` 继续走当前 Answer 实时重算路径，不改历史口径。

### 3.2 竞品与 Provider

- `_load_platform_analyses` 从 `run_id` 泛化为 `run_ids: Collection[int]`。
- `_aggregate_platform_analyses` 当前已经能合并多个分析行，继续复用。
- `aggregate_all_observed_brand_rankings` 增加 `run_ids` 参数，并保留 `run_id` wrapper 给现有分析落库和回填脚本。
- SQL 中继续执行 `(run_id, answer_id, brand_id)` alias 去重和排名直方图聚合。
- `compute_comprehensive_brand_ranks`、`metric_sort_key`、`assign_competition_ranks` 保持唯一公式来源。

### 3.3 对话

- `QueryTask.run_id == run.id` 改为 `QueryTask.run_id.in_(scope.run_ids)`。
- daily-latest 不再追加 Answer 时间条件；single Run 继续应用。
- 同一 Prompt 集版本下 `prompt_id` 稳定，主表仍一 Prompt 一行。
- `conversation_at` 取 scope 内该 Prompt 最新 `Answer.collected_at`。
- 回答详情 item 增加 `run_id/run_no`，避免多 Run 数据无法追溯。
- 评价标签规则聚类可使用全部 scope 回答；LLM 输入按 `collected_at DESC, id DESC` 截断到现有 `EVALUATION_TAGS_LLM_MAX_ANSWERS`。
- 评价标签仍把 LLM payload 缓存在 anchor Run `result_json`，cache key 与 fingerprint 增加 `scope.selection_fingerprint`。

### 3.4 信源

- 期间主接口优先按 `SourceStat.run_id.in_(scope.run_ids)` 在 SQL 中聚合 domain/source/platform/type 与 citation_count。
- `article_count` 和 URL 明细使用 `AnswerCitation -> Answer -> QueryTask`，只统计 `is_citation=true`。
- type trends 按 `scope.run_dates` 分桶；同一 Run 的 Answer 跨午夜不能拆成两天。
- project-level URL 下钻先在 SQL 中按 run_ids、platform_codes、非空 domain 收窄；仅对历史 domain 为空的少量行回到 Python `_domain_from_citation_row`。

### 3.5 通用趋势

- 所有 `_build_*_trend_page` 先接收同一个 `scope.run_ids`。
- Snapshot 查询增加 `MetricSnapshot.run_id.in_(scope.run_ids)`。
- 删除各分支“按品牌/平台单独选择当天最新 snapshot”的逻辑，但保留同一 Run 内的跨平台分子/分母聚合。
- `data_date` 从 `scope.run_dates` 取得；保留现有 `snapshot_at` 字段用于审计。
- 多平台综合排名实时重算仍逐 selected Run 调用现有 Provider 聚合，不把多个日期合成一个趋势点。
- 同版本限制由 scope 保证；现有 decay factor、calculation version、ranking scope 可比性判断继续保留。

### 3.6 历史数据完整性与整段回退

旧 Run 可能缺少当前版本的 `PlatformAnalysis.summary_json.metrics`、`MetricSnapshot.metric_json`、`SourceStat` 或 Provider 排名事实。实现时为每个指标族定义明确的 completeness predicate，优先依据 calculation version、必需 JSON key 和分析终态判断，不能仅用“结果表有无行”判断；零提及、零引用或零排名本身可能是合法结果。

同一个输出指标内禁止混用两套事实来源。例如 30 天中 20 个 Run 读持久化分析、10 个 Run 临时扫描 Answer，会让分母和公式版本无法证明一致。规则如下：

- selected Runs 对某指标族全部完整：复用持久化事实并池化。
- 任一 selected Run 不完整：该指标族对整个 scope 统一走现有 Answer/Citation/Provider 原始事实重算路径。
- Dashboard 非加总的 LLM 字段始终只读 anchor，不因确定性指标回退而跨 Run 合并。
- 无法从原始事实可靠恢复的历史 Run 不静默丢弃；API 回源失败并记录可观测错误，运维审计将其列为待重分析/回填。

上线前只读审计 active 项目近 30 天 daily-latest Run 的事实覆盖率。发现缺口后按类型处理：

```text
PlatformAnalysis / MetricSnapshot / SourceStat 缺失或版本过旧 -> 对受影响 Run 受控重分析
Provider 明细排名缺失但原始 provider payload 可用          -> 运行现有 provider ranking backfill
综合排名快照缺失                                         -> 运行现有 comprehensive rank backfill
原始 Answer/Citation/provider payload 也不完整             -> 记录不可恢复，不伪造或补零
```

不得在发布时无条件全库重分析或重写历史数据。任何回填/重分析完成后必须重新运行 7/30 天预热；现有 backfill 若不更新 `MonitorRun.updated_at`，操作期间必须关闭 analytics cache，并在重新启用前覆盖预热当前 key 或提升 `ANALYTICS_CACHE_KEY_VERSION`。旧 key 交由 TTL 回收。

---

## 4. Redis 缓存设计

### 4.1 缓存范围

每个 active 项目的近 7 天、近 30 天预热以下确定性标准 payload：

```text
dashboard_overview
competitor_analysis            brand_scope=top5
competitor_global_rank         page=1, page_size=20
conversation_questions         page=1, page_size=10, 无 keyword
source_analysis                metric=links, page=1, page_size=10，无 keyword/source_type
provider_brand_rankings        仅 molizhishu，page=1, page_size=20，无 brand_key/keyword
```

以下请求不预热：

```text
/trends 任意 metric/brand/platform 组合
source-analysis/type-trends
provider-brand-rankings/trends
conversation answers
evaluation-tags
source URL details
export
自定义平台、关键词、类型、品牌键和非默认分页
```

这些接口仍使用同一个 Run scope，数据库结果与缓存结果口径一致。通用 `/trends` 只读取已存在的 `MetricSnapshot`，参数组合多，不值得在分析完成时穷举。

### 4.2 标准窗口

以项目本地日期 `today` 为准：

```text
7 天：today - 6 days 00:00:00 到 today 23:59:59.999999
30 天：today - 29 days 00:00:00 到 today 23:59:59.999999
```

转换为存储时区后调用 `resolve_metric_scope`。API 查询只有在规范化后的边界与该窗口一致、其他参数也为 canonical 默认值时才读缓存。

### 4.3 Key 与修订版本

```text
geo:analytics:v1:{tenant_id}:{project_id}:{window_days}:{revision}:{endpoint}:{params_hash}
```

`revision` 不只使用 Run IDs，还要包括：

```text
scope.selection_fingerprint
MonitorProject.updated_at
目标品牌与竞品的 id/status/is_deleted/updated_at
RANK_COMPETITIVENESS_DECAY_FACTOR
缓存 key version
```

这样品牌配置、项目配置、公式配置、重分析和同日新 Run 都不会命中旧 payload。历史 backfill 不保证修改 Run，不能依赖该机制自动失效，必须遵守 3.6 的停缓存和重新预热/升 key version 流程。旧 key 等 TTL 过期，不做通配删除。

### 4.4 配置与故障语义

```python
ANALYTICS_CACHE_ENABLED: bool = False
ANALYTICS_CACHE_REDIS_HOST: str | None = None
ANALYTICS_CACHE_REDIS_PORT: int = 6379
ANALYTICS_CACHE_REDIS_DATABASE: int = 0
ANALYTICS_CACHE_REDIS_USERNAME: str | None = None
ANALYTICS_CACHE_REDIS_PASSWORD: SecretStr | None = None
ANALYTICS_CACHE_REDIS_TIMEOUT_MS: int = 10000
ANALYTICS_CACHE_REDIS_SSL_ENABLED: bool = False
ANALYTICS_CACHE_TTL_SECONDS: Literal[604800] = 604800
ANALYTICS_CACHE_LOCK_SECONDS: int = 300
ANALYTICS_CACHE_MAX_VALUE_BYTES: int = 8 * 1024 * 1024
ANALYTICS_CACHE_KEY_VERSION: str = "v1"
```

`.env.example` 与 Nacos 使用同名扁平配置；仓库中只保留以下占位形式：

```env
# Existing broker/key-pool Redis: keep the deployed value unchanged.
REDIS_URL=<unchanged-existing-redis-url>
DRAMATIQ_BROKER=redis

# Dedicated analytics cache Redis.
ANALYTICS_CACHE_ENABLED=false
ANALYTICS_CACHE_REDIS_HOST=<dedicated-cache-host>
ANALYTICS_CACHE_REDIS_PORT=6379
ANALYTICS_CACHE_REDIS_DATABASE=0
ANALYTICS_CACHE_REDIS_USERNAME=<from-nacos-or-secret-store>
ANALYTICS_CACHE_REDIS_PASSWORD=<from-nacos-or-secret-store>
ANALYTICS_CACHE_REDIS_TIMEOUT_MS=10000
ANALYTICS_CACHE_REDIS_SSL_ENABLED=false
ANALYTICS_CACHE_TTL_SECONDS=604800
```

- 以上字段映射指定的独立阿里云 Redis：端口 `6379`、database `0`、timeout `10000` 毫秒、SSL 关闭；真实 host、username、password 只通过 `.env`、Nacos 或密钥系统注入，禁止写入仓库、日志和测试 fixture。
- `ANALYTICS_CACHE_REDIS_TIMEOUT_MS` 必须使用正整数毫秒；传给 redis-py 前除以 `1000` 转为秒，同时用于连接和命令超时。
- 启用缓存时 host、username、password 必填；port 限制为 `1..65535`，database 必须 `>= 0`。
- `APP_ENV=prod` 下禁止使用空密码、localhost、测试域名或回退到 `REDIS_URL`。
- `ANALYTICS_CACHE_TTL_SECONDS` 固定为 `604800`，不允许通过部署环境改成其它值；`set_json` 不再接受调用方自定义 payload TTL，避免不同 endpoint 产生不一致过期时间。
- Redis 读写、锁和序列化异常统一记录脱敏 warning，并返回 miss/False。
- `check_readiness()` 增加 `analytics_cache: {ok, enabled, optional, target}`；`target` 只包含脱敏后的 host、port、database 和 SSL 状态，缓存失败不改变整体 `status=ready`，因为数据库仍可服务。
- 缓存值只用 JSON，禁止 pickle；超过 8 MiB 跳过写入。

---

## 5. 文件结构

### 新建

```text
backend/app/geo_monitoring/services/analysis_scope.py
backend/app/geo_monitoring/services/analytics_cache.py
backend/app/worker/actors/analytics_cache.py
backend/alembic/versions/20260723_0025-geo_monitoring_0025_period_run_lookup_index.py
backend/scripts/audit_period_fact_coverage.py
backend/scripts/warm_analytics_cache.py
backend/tests/geo_monitoring/test_analysis_scope.py
backend/tests/geo_monitoring/test_analytics_cache.py
backend/tests/worker/test_analytics_cache_actor.py
backend/tests/scripts/test_audit_period_fact_coverage.py
docs/change-notes/daily-latest-period-analytics-cache.md
```

### 修改

```text
backend/app/core/config.py
backend/app/core/readiness.py
backend/app/geo_monitoring/models.py
backend/app/geo_monitoring/schemas.py
backend/app/geo_monitoring/api/dashboard.py
backend/app/geo_monitoring/api/competitor_analysis.py
backend/app/geo_monitoring/api/conversations.py
backend/app/geo_monitoring/api/source_analysis.py
backend/app/geo_monitoring/api/provider_brand_analysis.py
backend/app/geo_monitoring/services/dashboard.py
backend/app/geo_monitoring/services/competitor_analysis.py
backend/app/geo_monitoring/services/conversations.py
backend/app/geo_monitoring/services/evaluation_tags.py
backend/app/geo_monitoring/services/source_analysis.py
backend/app/geo_monitoring/services/provider_brand_analysis.py
backend/app/worker/actors/analysis.py
backend/scripts/release_observability.py
backend/scripts/run_e2e_pipeline_test.py
backend/tests/geo_monitoring/test_dashboard_api.py
backend/tests/geo_monitoring/test_competitor_analysis_api.py
backend/tests/geo_monitoring/test_conversations_api.py
backend/tests/geo_monitoring/test_evaluation_tags_api.py
backend/tests/geo_monitoring/test_source_analysis_api.py
backend/tests/geo_monitoring/test_provider_brand_rankings_api.py
backend/tests/worker/test_analysis_actor.py
backend/tests/test_config.py
backend/tests/test_readiness.py
backend/tests/test_migration_baseline.py
backend/tests/test_deployment_contract.py
backend/tests/scripts/test_release_observability.py
.env.example
docker-compose.yml
Jenkinsfile
Jenkinsfile.prod
README.md
```

不再创建原方案中的 `period_metric_facts.py`；当前持久化分析结构和既有聚合函数已经覆盖需求。

---

### Task 1: Run Scope 与 API Scope Schema

**Files:**
- Create: `backend/app/geo_monitoring/services/analysis_scope.py`
- Create: `backend/tests/geo_monitoring/test_analysis_scope.py`
- Modify: `backend/app/geo_monitoring/schemas.py`

**Interfaces:**
- `resolve_metric_scope(db, project_id, *, run_id, start_at, end_at) -> AnalysisScope`
- `resolve_history_scope(db, project_id, *, start_at, end_at, anchor_run_id=None, required_collection_source=None) -> AnalysisScope`
- `scope_payload(scope: AnalysisScope) -> dict[str, Any]`

- [ ] **Step 1: 写 resolver 失败测试**

覆盖：

```python
assert metric_scope.run_ids == (day1_late.id, day2_late.id)
assert metric_scope.anchor_run_id == day2_late.id
assert failed_run.id not in metric_scope.run_ids
assert other_version.id not in metric_scope.run_ids
assert history_scope.run_ids == (day1_late.id, day2_late.id)
assert provider_scope.prompt_set_version == anchor_run.prompt_set_version
```

同时覆盖单边 start、单边 end、倒置时间、项目时区跨日、同刻按 ID、partial_success、软删除、外项目 run、single Run Answer 时间保留、无时间 latest fallback，以及 Provider anchor 位于日期范围外但仍只作为版本/来源锚点。

- [ ] **Step 2: 运行测试确认模块缺失**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analysis_scope.py
```

Expected: collection error，模块尚不存在。

- [ ] **Step 3: 实现 scope 与时区转换**

候选查询只返回 `MonitorRun`；先按范围、状态、来源过滤，再在 Python 中按 `run_local_date` 去重。调用 `require_active_project/get_run`，不得直接绕过租户校验。

- [ ] **Step 4: 增加 schema 与序列化测试**

Dashboard、Conversation typed response schema 增加可选 `data_scope`；其他 dict 响应直接注入相同结构。

- [ ] **Step 5: 运行专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analysis_scope.py
```

Expected: PASS。

---

### Task 2: Run 期间选择索引

**Files:**
- Create: `backend/alembic/versions/20260723_0025-geo_monitoring_0025_period_run_lookup_index.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Modify: `backend/tests/test_migration_baseline.py`

**Interfaces:**
- Produces: `ix_geo_monitor_run_period_selection`

- [ ] **Step 1: 写 migration contract 失败测试**

断言 revision 为 `geo_monitoring_0025`、down_revision 为 `geo_monitoring_0024`，并包含索引创建和删除。

- [ ] **Step 2: 创建 partial index**

PostgreSQL 目标：

```sql
CREATE INDEX ix_geo_monitor_run_period_selection
ON geo_monitor_run (project_id, completed_at DESC, id DESC)
WHERE is_deleted = false
  AND completed_at IS NOT NULL
  AND analysis_status IN ('completed', 'partial_success');
```

ORM `Index` 同时提供 `postgresql_where` 与 SQLite 可表达的 `sqlite_where`。不新增字段、不回填数据。

- [ ] **Step 3: 验证迁移**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_migration_baseline.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 单一 head `geo_monitoring_0025`，离线 SQL 含目标索引。

---

### Task 3: Dashboard 与通用趋势

**Files:**
- Modify: `backend/app/geo_monitoring/api/dashboard.py`
- Modify: `backend/app/geo_monitoring/services/dashboard.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**
- Consumes: metric scope、history scope。
- Produces: period overview 与全分支一致的 daily-latest trends。

- [ ] **Step 1: 写 Dashboard 跨 Run 失败测试**

断言两个 selected Run 的 KPI 分子/分母被池化、同日旧 Run 不参与、平台卡数值聚合、LLM 字段来自 anchor 且 `insight_run_id` 正确。

- [ ] **Step 2: 写历史事实完整性与整段回退测试**

构造一个新格式 Run 和一个缺少 `summary_json.metrics` 的旧格式 Run，断言同一 KPI 的整个 scope 都走 Answer 原始事实重算，不能把新 Run 的分析值与旧 Run 的实时值相加。再覆盖原始事实不可恢复时返回已文档化的业务错误并记录缺失 run_id。

- [ ] **Step 3: 写趋势所有分支失败测试**

覆盖：

```text
per_platform
overall
brand_id
brand_ids
brand_comprehensive_rank
多平台组合实时排名
无时间历史查询
单边时间查询
```

同一天所有 item 必须来自同一 Run；返回 `data_date`，保留 `snapshot_at`。

- [ ] **Step 4: 泛化分析行加载与平台聚合**

期间模式按 `run_ids` 读取 `PlatformAnalysis`，先检查该指标族的事实完整性；完整时总 KPI 复用 `_aggregate_analysis_summary`，不完整时整个 scope 使用统一原始事实 builder。新增平台分组 builder，确定性字段跨 Run 聚合，非加总字段取 anchor。

- [ ] **Step 5: 统一趋势候选 Run**

`build_project_trends` 入口先调用 history scope，所有 Snapshot 分支使用 `run_id.in_(scope.run_ids)`；删除维度级日期去重。

- [ ] **Step 6: 保持分页结构**

route 返回 `success(data)`，其中仍有 `items/total/page/page_size`，并增加 `data_scope`；不得修改全局 `paginate` helper。

- [ ] **Step 7: 运行专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
```

Expected: PASS。

---

### Task 4: 竞品、全品牌榜与 Provider 排名

**Files:**
- Modify: `backend/app/geo_monitoring/api/competitor_analysis.py`
- Modify: `backend/app/geo_monitoring/api/provider_brand_analysis.py`
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`
- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py`
- Modify: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`

**Interfaces:**
- Consumes: caller传入或自行解析的 metric/history scope。
- Produces: pooled configured boards、global rank、provider leaderboard/trends。

- [ ] **Step 1: 写池化公式失败测试**

构造分母为 1 和 9 的两个 Run，提及率必须为汇总分子/10；构造两个排名直方图，综合名次必须在合并观测后重新计算。另构造历史 Run 的关联排名快照缺少当前公式所需 key，断言整个 scope 统一从 Provider 原始 payload 重建，合法的零排名不能误判为缺失。

- [ ] **Step 2: 写 Provider trends anchor 兼容测试**

显式 `run_id` 仍返回同 Prompt 版本的多个 daily-latest Run，而不是单条；不同版本、同日旧 Run不得进入。

- [ ] **Step 3: 泛化现有函数**

```python
def aggregate_all_observed_brand_rankings(
    db: Session,
    *,
    project_id: int,
    run_ids: Collection[int],
    platform_codes: list[str] | None,
    decay_factor: Decimal | None = None,
) -> list[ComprehensiveBrandRank]:
    base_conditions = _base_conditions(
        run_ids=run_ids,
        platform_codes=platform_codes,
    )
    valid_answer_count = _count_valid_answers(
        db,
        run_ids=run_ids,
        platform_codes=platform_codes,
    )
    configured_brands = _load_configured_brand_profiles(
        db,
        project_id=project_id,
    )
    configured_hists, observed_keys = _query_configured_brand_histogram(
        db,
        base_conditions=base_conditions,
    )
    unknown_hists = _query_unknown_brand_histogram(
        db,
        base_conditions=base_conditions,
    )
    ranked = compute_comprehensive_brand_ranks(
        tuple(configured_hists) + tuple(unknown_hists),
        valid_answer_count=valid_answer_count,
        configured_brands=configured_brands,
        decay_factor=decay_factor or settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
    )
    return _enrich_observed_provider_names(ranked, observed_keys)
```

上面是接口形状示意；实现时把当前函数中的 Provider 名称富化逻辑提炼为私有 helper，不能遗漏。保留当前 `run_id/start_at/end_at` 单 Run wrapper，现有 Agent 落库、历史实时筛选与 backfill 调用不需要一次性改写。

- [ ] **Step 4: 复用 `_aggregate_platform_analyses`**

只把 `_load_platform_analyses` 扩展到多个 Run；不要新增平行品牌公式。

- [ ] **Step 5: 运行专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\geo_monitoring\test_provider_brand_rankings_api.py backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py
```

Expected: PASS。

---

### Task 5: 对话、详情、评价标签和导出

**Files:**
- Modify: `backend/app/geo_monitoring/api/conversations.py`
- Modify: `backend/app/geo_monitoring/services/conversations.py`
- Modify: `backend/app/geo_monitoring/services/evaluation_tags.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_conversations_api.py`
- Modify: `backend/tests/geo_monitoring/test_evaluation_tags_api.py`

**Interfaces:**
- Consumes: metric scope。
- Produces: period question rows、可追溯 answers、scope-aware tags/export。

- [ ] **Step 1: 写跨 Run 主表与详情失败测试**

同一 Prompt 返回一行；有效回答数汇总；详情总数等于所有 selected Run 回答总数；每个 item 含正确 `run_id/run_no`。

- [ ] **Step 2: 写评价标签缓存失败测试**

两个 scope 具有相同 min/max Answer ID 但中间集合不同，不能命中同一缓存；LLM 输入不得超过 `EVALUATION_TAGS_LLM_MAX_ANSWERS`。

- [ ] **Step 3: 修改查询条件**

daily-latest 使用：

```python
conditions = [
    QueryTask.run_id.in_(scope.run_ids),
    QueryTask.is_deleted.is_(False),
    Answer.is_deleted.is_(False),
]
```

single Run 额外追加原 `Answer.collected_at` 条件。

- [ ] **Step 4: 保持导出与页面同口径**

导出 builder 接收同一个 scope，但不走 Redis canonical page，不增加 JSON envelope。

- [ ] **Step 5: 运行专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_conversations_api.py backend\tests\geo_monitoring\test_evaluation_tags_api.py
```

Expected: PASS。

---

### Task 6: 信源、类型趋势和期间 URL 下钻

**Files:**
- Modify: `backend/app/geo_monitoring/api/source_analysis.py`
- Modify: `backend/app/geo_monitoring/services/source_analysis.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_source_analysis_api.py`

**Interfaces:**
- Consumes: metric/history scope。
- Produces: period source page、Run 业务日期趋势、project-level URL details。

- [ ] **Step 1: 写 SourceStat 跨 Run 聚合失败测试**

相同 domain 在两个 selected Run 的 citation_count 累加；同日旧 Run 完全排除；平台矩阵分子与总数一致。另构造一个 SourceStat 版本不完整的旧 Run，断言该指标族整个 scope 统一回到 Citation 原始事实。

- [ ] **Step 2: 写 type trends Run 日期测试**

同一 Run 的 Answer 跨午夜只生成一个 `data_date`；不同 Run 同日只保留 selected Run。

- [ ] **Step 3: 写 project URL 下钻测试**

相同规范化 URL 跨 Run 去重但 citation_count 累加；`is_citation=false` 不计；平台计数之和等于总引用数。

- [ ] **Step 4: 实现 SQL 收窄与 Python 历史兼容**

主页面使用 SourceStat SQL group；URL 查询只把 domain 缺失的历史小集合交给 Python URL 解析。

- [ ] **Step 5: 运行专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py
```

Expected: PASS。

---

### Task 7: Redis 配置、客户端和 Cache-Aside

**Files:**
- Create: `backend/app/geo_monitoring/services/analytics_cache.py`
- Create: `backend/tests/geo_monitoring/test_analytics_cache.py`
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/core/readiness.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_readiness.py`
- Modify: `.env.example`
- Modify: page service tests.

**Interfaces:**
- `AnalyticsCache.get_json(key) -> dict[str, Any] | None`
- `AnalyticsCache.set_json(key, payload) -> bool`
- `AnalyticsCache.acquire_lock(key, *, ttl) -> bool`
- `build_analytics_revision(db, project, scope) -> str`
- `canonical_window_days(scope, *, now) -> Literal[7, 30] | None`

- [ ] **Step 1: 写配置、key、大小与故障回退测试**

覆盖以下行为：

```text
现有 REDIS_URL 和 DRAMATIQ_BROKER 不因新增缓存配置而变化
缓存启用时 host/username/password 必填
port、database、timeout_ms 的数值范围校验
timeout_ms=10000 转换为 redis-py 的 10 秒
ssl_enabled=false 原样传给客户端
set_json 始终使用 ex=604800，调用方不能覆盖
日志、readiness 和异常中不出现 username/password
revision 随 Run/品牌/项目/衰减因子变化
Redis 异常返回 miss，超大值不写
```

- [ ] **Step 2: 实现客户端**

```python
timeout_seconds = settings.ANALYTICS_CACHE_REDIS_TIMEOUT_MS / 1000
client = Redis(
    host=settings.ANALYTICS_CACHE_REDIS_HOST,
    port=settings.ANALYTICS_CACHE_REDIS_PORT,
    db=settings.ANALYTICS_CACHE_REDIS_DATABASE,
    username=settings.ANALYTICS_CACHE_REDIS_USERNAME,
    password=settings.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value(),
    decode_responses=True,
    socket_connect_timeout=timeout_seconds,
    socket_timeout=timeout_seconds,
    ssl=settings.ANALYTICS_CACHE_REDIS_SSL_ENABLED,
)
```

缓存客户端必须使用独立连接池，不能调用 `Redis.from_url(settings.REDIS_URL)`，也不能复用 `app.worker.broker` 或凭证池客户端。日志只能输出脱敏 target，不能输出 username、password 或完整连接参数。

- [ ] **Step 3: 接入 canonical 请求 Cache-Aside**

每个页面 service 保留 `_build_*_from_scope` 作为唯一数据库 builder；API 查询和预热 Actor 都调用它。非 canonical 参数直接绕过缓存。

- [ ] **Step 4: 修改 readiness**

启用且缓存不可达时：

```python
payload["analytics_cache"] = {
    "ok": False,
    "enabled": True,
    "optional": True,
    "target": redacted_target,
}
```

整体 status 仍由数据库与 broker Redis 决定。

- [ ] **Step 5: 运行专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\test_config.py backend\tests\test_readiness.py
```

Expected: PASS。

---

### Task 8: 分析完成后的 7/30 天预热

**Files:**
- Create: `backend/app/worker/actors/analytics_cache.py`
- Create: `backend/tests/worker/test_analytics_cache_actor.py`
- Modify: `backend/app/worker/actors/analysis.py`
- Modify: `backend/tests/worker/test_analysis_actor.py`

**Interfaces:**
- `warm_project_analytics.send(project_id, trigger_run_id)`
- `warm_standard_project_windows(db, *, project_id, trigger_run_id, window_days=(7, 30))`

- [ ] **Step 1: 写投递边界测试**

`run_analysis` 返回 `completed/partial_success` 且缓存启用时投递；`failed/skipped` 或缓存关闭时不投递。投递失败只记录 warning，不把已完成 Run 改成 failed。

- [ ] **Step 2: 写并发修订测试**

Actor 计算前后分别解析 scope；若 revision 改变，丢弃旧 payload。两个同日 Run 的任务逆序执行，最终请求只能命中新 revision key。

- [ ] **Step 3: 实现 Actor**

```python
@dramatiq.actor(
    queue_name="analytics_cache",
    max_retries=3,
    min_backoff=5000,
    max_backoff=60000,
    time_limit=900000,
)
def warm_project_analytics(project_id: int, trigger_run_id: int) -> None:
    with _open_session() as db:
        warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7, 30),
        )
```

Actor 使用可注入 session factory，保持与 analysis actor 测试模式一致。单 endpoint 失败记录后继续；数据库错误可重试，单纯 Redis 不可用不得影响 Run。

- [ ] **Step 4: 在分析 commit 后投递**

`run_analysis` 已在 `persist_results` 内 commit。返回后根据 `result["analysis_status"]` 投递，使用懒导入避免 Actor 模块循环依赖。

- [ ] **Step 5: 运行 Actor 测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_analytics_cache_actor.py backend\tests\worker\test_analysis_actor.py
```

Expected: PASS。

---

### Task 9: Worker、Jenkins、可观测与首次预热

**Files:**
- Modify: `docker-compose.yml`
- Modify: `Jenkinsfile`
- Modify: `Jenkinsfile.prod`
- Modify: `backend/tests/test_deployment_contract.py`
- Modify: `backend/scripts/release_observability.py`
- Modify: `backend/tests/scripts/test_release_observability.py`
- Create: `backend/scripts/warm_analytics_cache.py`
- Modify: `backend/scripts/run_e2e_pipeline_test.py`

**Interfaces:**
- Produces: 独立 `worker-analytics-cache` 服务、部署重启开关、队列观测和一次性 warmup。

- [ ] **Step 1: 写 deployment contract 失败测试**

断言 compose 包含：

```text
worker-analytics-cache
dramatiq app.worker.actors.analytics_cache
-Q analytics_cache
```

Jenkinsfile 与 Jenkinsfile.prod 增加 `RESTART_WORKER_ANALYTICS_CACHE`，并把服务加入动态 restartServices。

- [ ] **Step 2: 新增 worker**

默认 `--processes 1 --threads 1`，避免与 analysis worker 争抢进程。复用 backend image 和 env_file。

- [ ] **Step 3: 扩展 release observability**

`DRAMATIQ_QUEUE_NAMES` 增加 `analytics_cache`；报告 analytics cache 脱敏 target、连接状态、pending/delayed，不输出凭证。

- [ ] **Step 4: 新增首次预热脚本**

脚本使用 backend venv，查询 active、未删除且租户合法的项目 ID，只调用 `warm_project_analytics.send`，不直接计算、不调用 Provider/LLM。

- [ ] **Step 5: 运行部署与脚本测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_deployment_contract.py backend\tests\scripts\test_release_observability.py
```

Expected: PASS。

---

### Task 10: 文档、回归、性能与发布

**Files:**
- Create: `docs/change-notes/daily-latest-period-analytics-cache.md`
- Create: `backend/scripts/audit_period_fact_coverage.py`
- Create: `backend/tests/scripts/test_audit_period_fact_coverage.py`
- Modify: `README.md`

- [ ] **Step 1: 写 change-note**

必须记录：

```text
接口矩阵
metric/history scope 差异
Provider trends run_id anchor 兼容
Run 日期与时区口径
确定性指标与 anchor LLM 字段边界
Redis canonical payload
配置、worker、Jenkins 和迁移
总文档待集成事项
```

- [ ] **Step 2: 增加只读历史覆盖率审计脚本**

脚本复用 `resolve_metric_scope` 检查 active 项目近 30 天 selected Runs，按指标族输出完整、可由原始事实回退、需回填/重分析、不可恢复四类计数和 run_id。默认只读，禁止脚本自动触发分析、修改数据库或调用 Provider/LLM；测试必须验证租户/项目隔离和合法零结果不是缺失。

- [ ] **Step 3: 更新 README 与 .env.example**

增加独立缓存 Redis 的 host/port/database/username/password/timeout_ms/ssl 配置说明、7 天固定 TTL、worker 启停、覆盖率审计、按缺口受控重分析/运行现有 backfill、回填后重新预热、故障回源和回滚说明。`.env.example` 中 host、username、password 只能使用占位符，不得写真实阿里云连接信息。

- [ ] **Step 4: 运行完整回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
backend\.venv\Scripts\python.exe backend\scripts\audit_period_fact_coverage.py --help
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: 全部测试 PASS；单一 migration head；离线 SQL 成功；diff check 无输出。

- [ ] **Step 5: PostgreSQL 性能验收**

在脱敏生产规模数据上记录改造前后：

```text
Run scope EXPLAIN (ANALYZE, BUFFERS)
7 天/30 天 overview 冷查询 P50/P95
source/competitor/provider 冷查询 P95
Redis 命中 P95
API 峰值内存
analytics_cache 队列耗时
```

目标：30 天标准页面冷查询 P95 不超过 2 秒，Redis 命中 P95 不超过 200 ms。若冷查询不达标，先用 EXPLAIN 确认缺失索引或 N+1；不得直接新增日汇总表掩盖问题。

- [ ] **Step 6: 发布**

```text
1. 备份数据库和现有配置。
2. 使用待发布构建对现有数据库运行只读覆盖率审计，保存审计结果。
3. 仅对审计确认的缺口执行受控重分析或现有 backfill；不可恢复项必须在上线决策中显式确认。
4. 保持现有 `REDIS_URL`、Dramatiq 和凭证池配置不变；在 `.env`、Nacos 或密钥系统注入指定的独立阿里云缓存 Redis host、username 和 password，并设置 port=6379、database=0、timeout_ms=10000、ssl_enabled=false。
5. 在不写业务数据的前提下验证独立缓存 Redis 的 DNS、TCP、AUTH/ACL、PING、database 选择和 10 秒超时；检查实例内存上限与淘汰策略，不得修改现有队列 Redis。
6. 执行 geo_monitoring_0025 索引迁移。
7. 发布 API、analysis worker 和 analytics-cache worker。
8. 保持 ANALYTICS_CACHE_ENABLED=false，复跑覆盖率审计并验收数据库 daily-latest 路径。
9. 启动 worker-analytics-cache，开启 ANALYTICS_CACHE_ENABLED。
10. 运行 warm_analytics_cache.py 为 active 项目入队；抽查 `geo:analytics:*` payload 的 TTL 在写入后接近 604800 秒。历史回填发生后不得跳过本步，若 backfill 未更新 Run 则同时提升 cache key version 或确认当前 key 已被覆盖。
11. 观察 API 错误率、冷/热 P95、缓存命中率、独立缓存 Redis 内存/淘汰/延迟和 analytics_cache 队列深度。
```

回滚先关闭 `ANALYTICS_CACHE_ENABLED` 并停止 `worker-analytics-cache`，API 自动回源数据库。索引可保留，数据库无需 downgrade。

---

## 6. 验收矩阵

| 场景 | 预期 |
| --- | --- |
| 页面无时间、无 run_id | 与当前 latest Run 行为一致 |
| 页面显式 run_id | 与当前单 Run结果一致 |
| 页面 run_id + 单边/双边时间 | 仍过滤该 Run 的 Answer |
| 页面无 run_id + 任一时间边界 | 每个项目本地日期最多一条 Run |
| `/trends` 无时间 | 当前版本/来源的全历史 daily-latest 序列 |
| Provider trends 显式 run_id | 以该 Run 锚定版本，仍返回多 Run |
| 同日新 Run | 所有指标与趋势维度一起切换，不按平台回退 |
| 最新 Run 分析失败 | 使用当日最近 completed/partial_success Run |
| Prompt 版本变化 | 以 anchor 版本为准，旧版本不混入 |
| 比率 | 汇总分子/分母，不平均百分比 |
| 平均排名 | 汇总 rank sum/observation count |
| 综合排名 | 合并直方图后重新排名 |
| selected Run 中有旧格式事实 | 对该指标族整个 scope 统一从原始事实重算 |
| 持久化事实与原始事实都不可恢复 | 明确业务错误并记录缺失 run_id，不静默丢日期或补零 |
| 合法零提及/零引用/零排名 | completeness 判定为完整零值，不触发误回填 |
| Dashboard LLM 字段 | 只来自 anchor，返回 `insight_run_id` |
| Type trends | 日期来自 Run.completed_at，不按 Answer 跨午夜拆分 |
| Redis 不可用 | API 回源成功，Run 状态不受影响 |
| 缓存任务乱序 | revision 复核阻止旧 payload 写入当前 key |
| 品牌配置变化 | revision 改变，不命中旧缓存 |
| 导出/详情 | 与页面使用同一 scope，不读取截断的 canonical page |
| 单 Run 报告 | 保持 anchor Run 报告语义 |
| 历史回填/重分析完成 | 重新预热 7/30 天缓存，旧版本 key 由 TTL 回收 |

## 7. 工作量

```text
Scope、schema、索引                              3-4 人日
Dashboard 与所有趋势分支                        4-6 人日
竞品、Provider、对话、信源与导出                 6-9 人日
Redis、Actor、worker、Jenkins、可观测             4-6 人日
完整回归、性能、文档和发布演练                    3-4 人日
合计                                            20-29 人日
```

建议先完成 Task 1-6 并在 `ANALYTICS_CACHE_ENABLED=false` 下发布验收正确性，再完成 Task 7-10。缓存是第二阶段性能增强，不能与指标正确性绑成一次不可拆分上线。

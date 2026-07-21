# 全品牌综合排名与 brand_comprehensive_rank 趋势快照

## 背景

`rank-competitiveness-score.md` 引入覆盖率校正的 `rank_score`（指数排名价值 `u(r)=p**(r-1)`）后，竞品分析与数据大盘只展示「目标品牌 + 配置竞品」，但模力指数（`collection_source=molizhishu`）运行实际上在 `geo_answer_provider_brand_ranking` 中观测到全部 Provider 品牌。原有口径存在两类问题：

1. **配置榜压缩名次**：在配置品牌集合内分配名次，把全局第 2 的目标品牌压缩为配置集内的第 1，与「全局品牌池」语义不一致。
2. **趋势无指标**：竞品历史趋势已由 `GET /projects/{id}/trends` 承担（见 `competitor-analysis-average-rank-scope-and-trend-removal.md`），但缺少一个 Run 级预计算、不可加的整体排名标量。

本次变更把「排名计算全集」与「展示/持久化集合」分离：模力指数 Run 使用**全部 Provider 品牌计算**排名竞争力与综合名次，竞品主榜仍只展示目标品牌与配置竞品，并新增独立分页的全品牌榜；同时为「目标品牌 + 配置竞品」保存 Run 级 `brand_comprehensive_rank` 整体快照，供趋势直接读取。

> 综合排名是 **不可加、不可平均** 的 Run 级预计算序数标量，复用既有 `geo_metric_snapshot` 表，**不新增表、不新增列、不新增 Alembic migration**。

## 计算口径

### 全品牌排名候选集合

模力指数 Run 的排名候选集合为：

```text
所有过滤后有效 Answer 中出现过有效 effective_rank 的 Provider 品牌
+ 当前项目目标品牌（brand_type=target）
+ 当前项目配置竞品（brand_type=competitor）
```

配置品牌即使一次未被观测到，也作为零分候选进入全集（`rank_score="0.000000"`，`rank_observation_count=0`）。未知品牌只有至少一条有效排名观测时才进入全集。官方采集（非 molizhishu）不具备全品牌 Provider 数据，仍按配置品牌集合计算。

### 身份合并与单 Answer 去重

```python
def ranking_identity(*, brand_id: int | None, normalized_brand_name: str) -> str:
    if brand_id is not None:
        return f"brand:{brand_id}"
    return f"provider:{normalized_brand_name}"
```

- 配置品牌身份使用 `brand_id`；未知品牌身份使用 `normalized_brand_name`。**禁止模糊匹配合并未知品牌**。
- 同一 `(answer_id, ranking_identity)` 出现多条记录时取 `min(non_null_effective_ranks)`：同一个配置品牌的多个精确别名只贡献一次排名，不重复计分，覆盖率不会超过 100%；两个未知品牌即便名称相近也不会被归并。

### 排名指标

```text
rank_observation_count = 有有效 effective_rank 的去重 Answer 数
rank_value_sum          = Σ p ** (effective_rank - 1)
rank_denominator        = N（= 去重后的有效 Answer 数）
rank_coverage_rate      = rank_observation_count / N
rank_score              = rank_value_sum / N
average_rank            = Σ effective_rank / rank_observation_count
```

> 「有效 Answer」与确定性指标纯函数 `analysis.metrics.is_valid_answer` 同口径：`task_status == "success"` 且文本非空（`normalized_text` 或 `raw_text` 非空）。Task 2 的数据库聚合对该口径同时作用于分母 N（基于 `Answer + QueryTask` 统计，**不依赖** provider 排名表，因此「有效但无 provider 排名行」的回答仍计入分母）和直方图 observation_count（排除失败任务 / 空文本回答的排名行）。这保证全品牌榜与配置品牌排名竞争力的分母口径一致。

衰减因子 `p` 默认 `Decimal("0.65")`，沿用 `settings.RANK_COMPETITIVENESS_DECAY_FACTOR`，不引入新配置。所有计算使用 `Decimal` + `ROUND_HALF_UP`：`rank_score` / `rank_value_sum` 量化到 6 位、`rank_coverage_rate` 量化到 4 位、`average_rank` 量化到 1 位。

### competition ranking 并列口径

综合排名采用 **competition ranking（1, 2, 2, 4）**：排序指标完全相同的品牌并列同名次，下一个不同指标的品牌名次跳过被占用的位次。

- 排序键：`(rank_score is None, -rank_score, -rank_coverage_rate, -rank_observation_count, average_rank is None, average_rank)`。
- `identity_key` **仅决定并列项的展示顺序**，不改变其名次。
- `rank_score="0.000000"` 是有效得分，参与排名；只有 **无有效回答（N=0）** 时 `rank_score` 与 `comprehensive_rank` 才为 `null`。

## API 变化

接口路径、`{ code, message, data }` 结构、`/api/geo-monitoring` 与兼容前缀 `/api/v1/geo-monitoring` 行为一致。

### 1. `GET /projects/{project_id}/competitor-analysis`

新增查询参数：

| 参数 | 类型 | 默认 | 约束 |
| --- | --- | --- | --- |
| `global_rank_page` | integer | 1 | `ge=1` |
| `global_rank_page_size` | integer | 20 | `ge=1, le=200` |

`data` 顶层与各子节点新增字段：

```json
{
  "comprehensive_rank_scope": "all_observed",
  "kpis": {
    "comprehensive_rank": 2
  },
  "boards": {
    "rank_competitiveness": [
      { "brand_id": 10, "brand_name": "目标品牌", "rank_score": "0.327500", "comprehensive_rank": 2 }
    ],
    "mention_rate":      [ { /* same row shape, same comprehensive_rank */ } ],
    "average_rank":      [ { /* same row shape, same comprehensive_rank */ } ],
    "mention_count":     [ { /* same row shape, same comprehensive_rank */ } ]
  },
  "global_rank_competitiveness": {
    "items": [
      {
        "brand_id": null,
        "brand_name": "未知品牌A",
        "provider_brand_name": "未知品牌A",
        "brand_key": "未知品牌a",
        "is_configured": false,
        "is_target": false,
        "average_rank": "1.5",
        "rank_score": "0.825000",
        "rank_observation_count": 4,
        "rank_coverage_rate": "0.4000",
        "comprehensive_rank": 1
      }
    ],
    "total": 238,
    "page": 1,
    "page_size": 20,
    "cohort_size": 238,
    "ranking_scope": "all_observed"
  }
}
```

口径说明：

- `comprehensive_rank_scope`：`"all_observed"`（模力指数 Run，全部出现品牌参与排名）或 `"configured"`（官方/历史无 Provider 全品牌数据，仅在配置集内分配并列名次）。
- 四个配置榜 `boards.mention_rate / average_rank / rank_competitiveness / mention_count` 中 **同一 `brand_id` 的 `comprehensive_rank` 完全一致**：模力指数路径下取自全品牌聚合结果，配置榜仅做品牌过滤，不重新编号。
- `boards.rank_competitiveness` 按综合排名升序（空名次居后）。
- `kpis.comprehensive_rank` 取目标品牌的全局综合名次。
- `global_rank_competitiveness` 是独立分页的全品牌榜：**先在全量结果上完成聚合、排序、名次分配，再按 `global_rank_page` / `global_rank_page_size` 切片**，因此第二页的名次延续全量结果（不会从 1 重编号）。`cohort_size = total = 全品牌去重后的身份数`。
- 配置品牌在全品牌榜中继承全局名次（不会被配置榜过滤压缩）；未知品牌仅出现在全品牌榜，**不返回伪造的 `mention_rate` / `share_of_voice` / `brand_score` / 情感指标**（`GlobalBrandRankingItemRead` 字段层面禁止）。
- 现有 `average_rank`、`rank_score`、`rank_observation_count`、`rank_coverage_rate`、TopN 比率、`mention_rate`、`mention_count`、`share_of_voice`、`brand_score` 等字段的口径与数据来源不变。
- `platform_codes` / `start_at` / `end_at` 过滤参数仍然作用于全品牌聚合：传入过滤条件时**实时重算**，不读取未过滤快照。

### 2. `GET /projects/{project_id}/provider-brand-rankings`

`items[]` 每行新增字段（顺序与字段名固定）：

```text
rank_score               string/null（6 位小数）
rank_observation_count   integer
rank_coverage_rate       string/null（4 位小数）
comprehensive_rank       integer/null
```

榜单使用与竞品分析相同的全品牌聚合函数（`aggregate_all_observed_brand_rankings`），并在**全量排名完成后**按 `page` / `page_size` 分页。三个 TopN 比率（`top1_rate` / `top3_rate` / `top10_rate`）的分母仍是 `rank_denominator`（= 去重后的有效 Answer 数），不改成除以 `rank_observation_count`。

### 配置品牌多别名合并口径（`brand_key` 过滤与趋势）

配置品牌（target + competitor）在不同 Run / Answer 中可能被观测到多个不同的 provider 别名（`normalized_brand_name`），但都映射到同一个 `brand_id`。本变更统一了 `brand_key` 的解析口径，使其与「品牌」语义一致而非「字符串」语义：

- `GET /projects/{project_id}/provider-brand-rankings` 的 `brand_key` 过滤：配置品牌命中条件为「canonical `Brand.brand_name` 归一化后等于 `brand_key`」**或**「任一 observed alias 等于 `brand_key`」；未知品牌仍按精确 `normalized_brand_name` 匹配。响应中的 `brand_key` 仍为单值（确定性主别名，输出稳定性不变），仅 **过滤逻辑** 放宽。
- `GET /projects/{project_id}/provider-brand-rankings/trends`：作为 Provider 原始排名诊断接口，`brand_key` 先解析到配置品牌 `brand_id`，再按 `brand_id` 过滤 Run 级诊断序列，因此任一别名查询都返回该品牌的**完整 Run 序列**（不再漏掉用其它别名观测到的 Run）。由于该表唯一键是 `(answer_id, normalized_brand_name)` 而非 `(answer_id, brand_id)`，配置品牌在同一 Answer 下可能出现多条别名行，诊断序列按 `(answer_id, brand_id)` 去重取 `MIN(effective_rank)`（与 Task 2 直方图同口径），避免重复计数。未知品牌仍按精确名匹配（单一身份，唯一键已保证不重复）。

> 这一修正是审核阶段发现的口径问题，不新增字段、不改响应结构，仅让 `brand_key` 的行为对配置品牌「按品牌」而非「按字符串」生效。

### 3. `GET /projects/{project_id}/dashboard/overview`

- `kpis.comprehensive_rank` 与竞品分析目标品牌的全局综合名次一致（直接读取竞品分析结果，不重新计算或重排）。
- `competitor_preview.boards.*[]` 四个预览榜都保留 `comprehensive_rank`，与竞品分析对应行同值。
- **不**返回 `global_rank_competitiveness` 分页全品牌榜，避免大盘响应膨胀。
- 无运行 / 无分析数据时 `kpis.comprehensive_rank = null`。

### 4. `GET /projects/{project_id}/trends?metric_code=brand_comprehensive_rank`

新增专用预计算整体标量趋势路径：

```text
metric_code=brand_comprehensive_rank
platform_scope=overall        # 必填
brand_id 或 brand_ids         # 必填至少一个
platform_code / platform_codes # 禁止传入
```

业务错误码（先于通用 40061/40062/40063 校验）：

| 错误码 | 触发条件 |
| --- | --- |
| `40066` | `platform_scope != overall`（含默认 `per_platform`） |
| `40067` | 未指定 `brand_id` 且未指定 `brand_ids` |
| `40068` | 传入 `platform_code` 或 `platform_codes` |

> 序数排名不可跨平台相加、平均或池化，因此该指标只支持整体范围并拒绝平台过滤。

趋势项在通用字段之外增加 6 个解释字段：

```text
rank_score             string/null（来自 metric_json，6 位小数）
cohort_size            integer（参与排名的全品牌去重身份数）
ranking_scope          "all_observed"
decay_factor           string/null（产生该名次时使用的 p）
calculation_version    integer（当前 = 1）
is_comparable          boolean（与同品牌基线的元数据四元组比对）
```

`is_comparable` 基线为「该品牌在过滤条件下的全局最新快照」的 `(prompt_set_version, decay_factor, ranking_scope, calculation_version)`；任一字段偏离基线时该点 `is_comparable=false`，但 `metric_value` / `rank_score` 等保留原值（不清空、不静默补零）。趋势直接读取预计算 `metric_value`（序数，量化到 6 位对齐 `Numeric(18,6)` 列精度），**不执行分子分母聚合**。

历史无快照的日期不返回趋势点；上线后由回填脚本补齐历史快照。回填快照的 `snapshot_at` 使用 Run 的历史完成时间（优先 `completed_at`，其次 `finished_at`），避免按回填执行日期聚集；趋势接口仍沿用既有同品牌同日去重口径。

### 不增加 `comprehensive_rank` 的现有 `average_rank` 场景

以下场景的 `average_rank` 不是同一时点的跨品牌集合，无法定义可靠排名参照，**不**新增 `comprehensive_rank`：

- 行业 Benchmark 的平均排名参考值；
- `conversation-questions` 的目标品牌单问题/单平台平均排名；
- `/provider-brand-rankings/trends` 的单品牌 Provider 原始排名诊断序列。

配置品牌综合排名趋势统一走上述 `GET /trends?metric_code=brand_comprehensive_rank`。

## `geo_metric_snapshot` overall 快照结构

`metric_code = "brand_comprehensive_rank"` 的 canonical 整体快照由分析收尾阶段（`agents/nodes.py::persist_results`）写入，结构如下：

| 字段 | 值 |
| --- | --- |
| `project_id` | 当前项目 |
| `run_id` | 当前 Run |
| `platform_code` | `NULL` |
| `prompt_id` | `NULL` |
| `brand_id` | 目标品牌 ID 或配置竞品 ID（未知品牌不落快照） |
| `metric_code` | `"brand_comprehensive_rank"` |
| `numerator` / `denominator` | `NULL`（序数指标不参与比率聚合） |
| `metric_value` | 综合排名整数序数（`Decimal`） |
| `metric_json` | 见下方 13 个固定 key |
| `prompt_set_version` | Run 的 Prompt 集版本 |
| `is_comparable` | `True` |

`metric_json` 固定 13 个 key：

```json
{
  "brand_name": "目标品牌",
  "brand_type": "target",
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

写入边界与一致性：

- **仅 `run.collection_source == "molizhishu"` 写 `all_observed` 快照**；官方采集 / Aidso 直接 return，避免与 Provider 全品牌口径混合。
- 仅 target + `brand_type=competitor` 被保存：未知品牌（`brand_id=None`）与 `candidate` 不进入 `active_brand_ids`。
- 调用入口在 `persist_results` 的平台循环结束后、`analysis_status` 计算与最终 `db.commit()` 之前调用**一次**；Provider 排名不依赖 LLM，因此 Run 为 `partial_success` 但存在有效 Answer 时仍写入。
- 调用前先软删 stale：同 Run 同 `metric_code` 的活动快照中，`brand_id` 不再属于当前 active 集合的统一置 `is_deleted=True` + `deleted_at=now`。
- 复用既有 `_save_metric_snapshot` 的 find-or-create + revive 路径，对 `(project_id, run_id, metric_code, platform_code=NULL, prompt_id=NULL, brand_id)` 维度幂等，不冲突 `uq_geo_metric_snapshot_dimension` 唯一索引。

## filtered 查询不落快照

竞品分析与 Provider 品牌榜在传入 `platform_codes` / `start_at` / `end_at` 过滤参数时，**实时调用全品牌聚合函数重算**：

- 不读取、不覆盖 canonical overall 快照；
- 不写入任何 `platform_code != NULL` 的子集快照；
- 配置品牌在过滤范围内的 `comprehensive_rank` 由过滤后的聚合结果决定，可能与整体快照不同。

报告渲染（见下节）在完整 Run 上优先读 canonical 快照，历史 Run 缺快照时回退到全品牌聚合动态计算；该回退路径同样传入 `platform_codes=None, start_at=None, end_at=None`，与 canonical 口径一致。

## 报告五列表头（PDF + Markdown）

品牌/竞品综合排名表只展示**配置品牌**（target + competitor，过滤未知品牌），表头固定为：

```python
headers = ["品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"]
```

- 默认 Chromium HTML（`templates/report/structured_report.html.j2`）、ReportLab fallback（`reports/pdf_renderer.py::_render_brand_ranking`）与 Markdown 报告（`templates/report/report.md.j2`）**三处完全一致**（同样 5 列、同样顺序）。
- ReportLab 列宽 `_col_widths([2.6, 2.4, 1.3, 1.7, 1.4])`，保证中文表头不换行。
- 子标题统一为「综合排名基于全局品牌池的位置；品牌得分源自跨平台加权」。
- **`品牌得分` 继续使用 `brand_score`**（跨平台加权得分），**不**被排名竞争力分数 `rank_score` 替换。
- 行单元格顺序：`[品牌名（+ 目标品牌后缀）, mention_percent, comprehensive_rank_label, share_of_voice_percent, brand_score or "—"]`。
- `comprehensive_rank_label` 在缺失时渲染为 `—`。
- 报告上下文注入 `comprehensive_rank_by_brand_id` 与 `brand_id_by_brand_name`，**仅在 `reports/renderer.py::_load_comprehensive_rank_by_brand_id` 单点取数**：完整 Run 读 `brand_comprehensive_rank` 快照（规范口径）；缺快照时（历史 Run / 非 molizhishu 采集）回退调用 `get_competitor_analysis`，因此**与竞品分析 API 同源同口径**——模力指数 Run 得 all_observed、官方采集 Run 得 configured-scope，两者都与 API 一致（官方采集报告不再渲染为「—」）。`reports/template_builder.py` 仅消费注入好的 dict，不重新排名、不读快照、不直接调排名服务。

## 历史回填方式

新增运维脚本 `backend/scripts/backfill_brand_comprehensive_rank.py`：

```text
python scripts/backfill_brand_comprehensive_rank.py \
  [--project-id INTEGER] \
  [--run-id INTEGER] \
  [--batch-size INTEGER (默认 100, 最小 1)] \
  [--dry-run]
```

服务入口 `backfill_brand_comprehensive_ranks(db, *, project_id, run_id, batch_size, dry_run) -> BackfillSummary`：

- `BackfillSummary` 为 `@dataclass(frozen=True)`，含 `scanned_runs / skipped_runs / planned_snapshots / written_snapshots` 四个字段。
- 仅扫描 `collection_source=molizhishu` 且存在 Provider 排名数据的 Run；其它 Run 计入 `skipped_runs`。
- 每个 Run 调用 Task 2 `aggregate_all_observed_brand_rankings(platform_codes=None, start_at=None, end_at=None)` 拿规范未过滤全品牌结果，筛选 target + competitor 且 `comprehensive_rank is not None`。
- `--dry-run` 只累计 `planned_snapshots`，不写库（`written_snapshots == 0`）。
- 非 dry-run 调用 Task 4 `_upsert_run_comprehensive_rank_snapshots`，复用其幂等 + stale 软删机制；连续两次执行的活动快照数量保持不变。
- 每处理 `batch_size` 个 Run 提交一次；异常时回滚当前批次并向上抛出。
- 数据库连接只使用 `app.core.database.SessionLocal`（绑定到 `DATABASE_URL`），**不硬编码地址**。

## 配置、迁移与生产变化

- **无 Alembic migration**：复用既有 `geo_metric_snapshot` 表与 `metric_code="brand_comprehensive_rank"` 字符串维度，不新增表、字段或索引。
- **无生产配置变化**：衰减因子 `p` 沿用 `settings.RANK_COMPETITIVENESS_DECAY_FACTOR`（见 `rank-competitiveness-score.md`），未新增 Settings/Nacos 键。
- **无真实 Provider / LLM 调用**：所有验收测试使用 SQLite + fixture + Fake Agent LLM + mock HTTP。
- **采集生命周期**：无影响。综合排名快照在分析收尾阶段写入，不进入采集链路。
- **`.env.example` / README / Docker / 部署**：无影响。

## 错误与兼容策略

- **历史 Run 无快照**：竞品分析与报告从原始 Provider 排名实时计算；趋势只返回已存在快照的 Run，不静默补零；上线后由回填脚本补齐。
- **非模力指数 Run**：继续使用本地配置品牌排名竞争力，`comprehensive_rank_scope="configured"`，`global_rank_competitiveness.items=[]`，不写 `all_observed` 综合排名趋势快照。
- **配置变更**：历史快照保留分析当时的 `brand_id` 与名次；强制重分析同一 Run 时按当前目标品牌/竞品配置幂等更新，并软删除不再属于配置范围的旧快照；未配置品牌后续被添加为竞品，不自动改写历史，需要显式回填或强制重分析。

## 集成阶段待办（总文档同步）

本功能分支按规则只提交本 change-note，**不**直接修改总文档。合入集成分支后需要：

- `docs/API接口文档.md`：
  - `GET /projects/{project_id}/competitor-analysis`：新增 `global_rank_page` / `global_rank_page_size` 入参；新增 `comprehensive_rank_scope` / `kpis.comprehensive_rank` / 四个 `boards.*.comprehensive_rank` / `global_rank_competitiveness`（含 `items / total / page / page_size / cohort_size / ranking_scope`）出参；新增 `GlobalBrandRankingItemRead` 11 字段说明。
  - `GET /projects/{project_id}/provider-brand-rankings`：`items[]` 新增 `rank_score` / `rank_observation_count` / `rank_coverage_rate` / `comprehensive_rank`。
  - `GET /projects/{project_id}/dashboard/overview`：`kpis.comprehensive_rank` 与 `competitor_preview.boards.*.comprehensive_rank`。
  - `GET /projects/{project_id}/trends`：新增 `metric_code=brand_comprehensive_rank` 分支，记录 `platform_scope=overall` 强制、`brand_id/brand_ids` 必填、`platform_code/platform_codes` 禁止，以及 `40066 / 40067 / 40068` 三个业务错误码和 6 个新增解释字段。
  - 错误码表追加 `40066 / 40067 / 40068`。
- `docs/原型功能_API映射整合精简版.md`：竞品分析页与 Provider 品牌榜页面映射新增「全品牌综合排名榜」「综合排名（全局名次）」字段；趋势图表补充 `brand_comprehensive_rank` 数据源；PDF 报告品牌排名表头改为 5 列口径。
- 报告交付物：Chromium HTML、ReportLab PDF、Markdown 三处的「品牌/竞品综合排名」表头已统一为 5 列（`品牌 | 品牌提及率 | 综合排名 | 声量份额 | 品牌得分`）；官方采集 Run 报告的综合排名列与竞品分析 API 同口径（configured-scope），不再为空。
- `docs/采集任务生命周期说明.md`：分析收尾阶段补充「写 `brand_comprehensive_rank` canonical overall 快照」一步。
- `docs/change-notes/_integration-log.md`：登记本次同步结果。

## 测试覆盖

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py backend\tests\geo_monitoring\analysis\test_brands.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_provider_brand_rankings_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_comprehensive_rank_backfill.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

覆盖：

- **纯算法（`analysis/comprehensive_rankings.py`）**：指数排名价值复用、全品牌聚合、配置品牌零分种子、同 `(answer, identity)` 别名合并、competition ranking 并列（1, 2, 2, 4）、`identity_key` 仅稳定展示顺序、`null` vs `0.000000` 严格区分。
- **数据库聚合（`services/provider_brand_analysis.py`）**：同 Answer 同配置品牌别名只计一次（`MIN(effective_rank)`），未知品牌参与全局排名且分页后名次不重编号，配置品牌 `provider_brand_name` 富化，keyword 大小写不敏感子串，直方图 SQL 仅 `COUNT/MIN/MAX`（无 DB 指数、无完整 ORM 加载）。
- **竞品分析 API**：模力指数全品牌榜目标全局名次不被配置榜压缩；`platform_codes` 过滤实时重算；官方采集 `scope=configured`、`items=[]`、配置榜非空；四榜同一品牌 `comprehensive_rank` 一致；未知品牌不携带 `mention_rate` / `share_of_voice` / `brand_score` / 情感。
- **Agent 持久化（`agents/nodes.py`）**：molizhishu Run 收尾保存 target + competitor overall 快照（`platform_code=NULL`、`prompt_id=NULL`、`metric_value` 整数）；强制重分析时 stale 竞品软删；非 molizhishu 不写。
- **Dashboard Overview + 趋势（`services/dashboard.py`）**：Overview `kpis.comprehensive_rank` 与竞品分析一致；四个预览榜保留同值；空载 `null`；趋势 40066/40067/40068 边界；预计算整体路径只读 `platform_code IS NULL` 快照、直接返回 `metric_value`；跨运行 `is_comparable` 元数据四元组比对。
- **报告 + 双引擎 PDF（`reports/`）**：行 dict 含 `comprehensive_rank` 与 `comprehensive_rank_label`；HTML 与 ReportLab PDF 均为 5 列固定表头；旧表头（排名竞争力 / 排名覆盖率 / 排名观测数）不出现；`brand_score` 与 `comprehensive_rank` 互不替代；未知品牌过滤；snapshot-first / Task 2 fallback 取数。
- **回填脚本（`scripts/backfill_brand_comprehensive_rank.py`）**：dry-run 计数不写库；连续两次非 dry-run 活动快照数量稳定；非 molizhishu Run 与无 Provider 排名数据的 Run 跳过。

无真实 Provider 或付费 LLM 调用；全部使用 SQLite + fixture + Fake Agent LLM + mock HTTP。

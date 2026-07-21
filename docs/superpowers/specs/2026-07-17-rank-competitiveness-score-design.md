# 品牌排名竞争力得分整改设计

**日期：** 2026-07-17

**分支：** `dev-fix/zzy-average_ranking_calculation`

**状态：** 已确认

**所属模块：** 品牌指标、竞品分析、数据大盘、趋势与报告

> **实现更新（2026-07-20）：** 单回答贡献公式由原倒数排名口径替换为指数排名价值 `u(r) = p ** (r - 1)`，衰减因子 `p` 由配置 `RANK_COMPETITIVENESS_DECAY_FACTOR` 提供（默认 `Decimal("0.65")`，合法范围 `0.5 < p < 1`，来源优先级 Nacos > 进程环境变量 > .env > 默认值，修改后需重启进程）。原分子字段重命名为 `rank_value_sum`，`RankCompetitivenessMetric` 新增 `decay_factor`，每个快照保存实际使用的 `decay_factor`；不同 `p` 的数据不得静默合并。下文凡涉及旧倒数排名贡献、原分子字段名或“平均排名”误读的描述均以此更新为准；权威记录见 `docs/change-notes/rank-competitiveness-score.md`。

## 1. 背景

当前系统的 `average_mention_rank` / `average_rank` 只对“存在有效排名的回答”求算术平均。未提及品牌、提及但没有可靠排名，或模力指数未返回 `effective_rank` 的回答，不进入平均排名分母。

该口径作为“品牌被排到榜单中时通常位于第几名”的条件统计是成立的，但竞品分析页同时将它作为独立榜单并按数值升序排序，容易被理解为品牌在全部 AI 平台中的综合竞争排名。由此会出现低覆盖品牌被高估的问题：某品牌只在极少量回答中出现一次且排名第一，其平均排名为 `1.0`；另一个品牌在绝大多数回答中稳定排名第二，其平均排名为 `2.0`，当前榜单会把前者排在后者之前。

现有关键行为如下：

- `compute_average_mention_rank` 过滤无排名回答，只计算 `sum(ranks) / len(ranks)`。
- 跨平台聚合按有排名的提及对话数加权，无排名平台不进入平均排名权重。
- `boards.average_rank` 按平均排名升序排列，空值居后。
- `compute_brand_score` 虽然混合提及率、提及次数、平均排名和情感，但包含未归一化的提及次数和业务权重，不适合直接作为排名指标复用。

本设计保留条件平均排名的统计含义，新增一个覆盖率校正后的“排名竞争力得分”，用它表达跨回答、跨平台的综合排名表现。

## 2. 问题定义

### 2.1 当前指标实际表达

设品牌在有效回答 `i` 中的有效排名为 `r_i`，存在有效排名的回答集合为 `M`，则当前平均排名为：

```text
average_rank = sum(r_i, i in M) / |M|
```

它表示：

> 在品牌获得有效排名的前提下，品牌的平均名次。

它没有表达：

- 品牌覆盖了多少有效回答。
- 品牌在多少 AI 平台完全没有获得排名。
- 当前平均值由多少条排名观测支撑。
- 品牌是否只是偶发出现但恰好排名靠前。

### 2.2 典型失真案例

| 品牌 | 有效回答数 | 有效排名观测数 | 排名观测 | 当前平均排名 |
| --- | ---: | ---: | --- | ---: |
| A | 10 | 1 | `1` | `1.0` |
| B | 10 | 9 | `2,2,2,2,2,2,2,2,2` | `2.0` |

当前平均排名榜将 A 排在 B 前面。但若榜单意图是衡量跨 AI 回答的综合竞争力，B 的表现更稳定、更有覆盖面。

## 3. 目标

- 保留 `average_rank` 的既有数学语义和接口兼容性。
- 将用户可见名称明确为“被提及时平均排名”，降低误读风险。
- 新增同时反映排名位置与排名覆盖面的确定性指标。
- 未提及或无可靠排名的有效回答必须对综合指标产生明确的零贡献。
- 跨平台聚合按有效回答数池化，不对平台平均值做简单平均，也不忽略空排名平台。
- 返回排名观测数和覆盖率，让得分具备可解释的证据量。
- 支持平台筛选、时间筛选、历史趋势、数据大盘、竞品分析和报告的统一口径。
- 保持模力指数 `effective_rank` 与本地相对排名两种来源的既有边界。
- 不由 LLM、Agent 或 provider 汇总字段生成或覆盖确定性指标。

## 4. 非目标

- 不删除或重定义现有 `average_mention_rank` / `average_rank` 字段。
- 不修改现有 `brand_score` 的权重和语义。
- 不把情感、SOV 或引用率混入排名竞争力得分。
- 不把原始 `mention_count` 直接乘入得分。
- 不为该指标新增数据库表或专用列。
- 不对历史数据使用 `1 / average_rank` 等近似方法反推新指标。
- 不改变本地排名和模力指数排名的来源选择逻辑。
- 不把未配置到项目的 provider 未知品牌重新加入普通竞品榜。

## 5. 方案比较

### 5.1 方案 A：继续使用平均排名，仅调整排序

排序时先按提及率降序，再按平均排名升序，或设置最低提及率门槛。

优点：改动小，不新增指标。缺点：没有形成连续、可比较的综合量；门槛附近会产生突变；“平均排名”本身仍容易被误读；无法自然支持趋势分析。

### 5.2 方案 B：未提及按末位惩罚后求平均

未提及回答赋予固定惩罚排名 `K + 1`，再除以全部有效回答数。

优点：结果仍以“名次”表达，容易解释。缺点：`K` 难以稳定定义；本地配置品牌数与 provider 全榜规模不同；provider 有效排名可能大于项目配置品牌数；调整 `K` 会导致历史数据不可比。

### 5.3 方案 C：覆盖率校正的指数排名价值（采用）

每条有效回答中，有有效排名时贡献 `u(rank) = p ** (rank - 1)`（`p` 为衰减因子，由配置 `RANK_COMPETITIVENESS_DECAY_FACTOR` 提供，默认 `Decimal("0.65")`，合法范围 `0.5 < p < 1`），无排名时贡献 `0`，最后除以全部有效回答数。

优点：天然将无排名纳入分母；不需要人为指定末位惩罚；结果稳定在 `0–1`；可按分子、分母精确跨平台池化；属于可解释的指数排名价值思想，衰减速率可由 `p` 配置。缺点：第 1 名价值固定为 `1`，第 2 名价值为 `p`（如 `0.65`，而非旧公式下的 `0.5`），相邻位次按 `p` 等比衰减，前排奖励强于深位次。

采用方案 C。前排奖励更强符合竞品排名场景中“首位推荐”比深位次更有价值的业务认知，并且现有系统已经单独提供 Top1 / Top3 / Top10 指标用于辅助解释。

## 6. 指标定义

### 6.1 名称

| 层级 | 名称 |
| --- | --- |
| 中文展示名 | 排名竞争力得分 |
| API 行字段 | `rank_score` |
| 指标快照编码 | `brand_rank_score` |
| 纯函数建议名 | `compute_rank_competitiveness` |
| 榜单键 | `boards.rank_competitiveness` |

`average_rank` 的用户可见名称调整为“被提及时平均排名”。API 字段名保持不变。

### 6.2 单回答贡献

对每条有效回答，先复用 `resolve_brand_rank(answer, brand_id)` 得到排名：

```text
contribution_i = p ** (rank_i - 1)    当 rank_i 为正整数
contribution_i = 0                    当 rank_i 为空或无效
```

其中 `p` 为衰减因子，由配置 `RANK_COMPETITIVENESS_DECAY_FACTOR` 提供（默认 `Decimal("0.65")`，合法范围 `0.5 < p < 1`，来源优先级 Nacos > 进程环境变量 > .env > 默认值，修改后需重启进程）。`p=0.65` 时，排名为 `1`、`2`、`3` 时单回答贡献分别为 `1`、`0.65`、`0.4225`。未提及或无可靠排名时贡献为 `0`。

### 6.3 汇总公式

设：

- `N`：有效回答数。
- `O`：获得有效排名的回答数。
- `S`：所有有效回答的排名价值贡献之和。
- `p`：实际使用的衰减因子 `decay_factor`。

则：

```text
rank_value_sum = S = sum(contribution_i)
rank_observation_count = O
rank_coverage_rate = O / N
rank_score = S / N
```

`RankCompetitivenessMetric` 同时保存实际使用的 `decay_factor: Decimal`，每个 `PlatformAnalysis.summary_json` 与 `MetricSnapshot.metric_json` 都会持久化该值；不同 `p` 的快照不得静默合并。

当“被提及”与“获得排名”完全一致时：

```text
rank_score
= mention_rate * average(p ** (rank - 1) | mentioned)
```

注意：`average(p ** (rank - 1))` 不等于 `p ** (average(rank) - 1)`。因此不能根据旧的平均排名和提及率准确反推新指标。

### 6.4 空值规则

| 场景 | `average_rank` | `rank_score` | `rank_observation_count` | `rank_coverage_rate` |
| --- | --- | --- | ---: | --- |
| 无有效回答 | `null` | `null` | `0` | `null` |
| 有有效回答但无排名 | `null` | `0.000000` | `0` | `0.0000` |
| 至少一个有效排名 | 条件平均值 | `S / N` | `O` | `O / N` |

`null` 表示没有可用分母；`0` 表示存在有效回答，但品牌没有产生任何排名贡献。两者不得混淆。

### 6.5 精度

- `rank_value_sum`、`rank_score`：使用 `Decimal`，按 `0.000001`、`ROUND_HALF_UP` 量化。
- `rank_coverage_rate`：沿用比率指标精度 `0.0001`。
- API 以 decimal 字符串返回，禁止使用二进制浮点参与确定性计算。
- 跨平台聚合优先累计未除法的 `rank_value_sum` 和有效回答分母，只在最终输出时量化，避免平台级四舍五入误差叠加。
- 现有 `geo_metric_snapshot.numerator` 为 `Numeric(18,4)`：主分析 JSON 与 API 保留 6 位，写入快照的排名价值分子按数据库列能力保留 4 位；趋势聚合必须使用 Decimal 除法，不得把分子转换为整数。该约束不触发数据库迁移。

### 6.6 排名来源

- `rank_source=local`：沿用按 `first_position` 排序得到的品牌相对排名。
- `rank_source=molizhishu`：沿用 provider `effective_rank`。
- 模力指数缺失 `effective_rank` 时贡献 `0`，不得回退本地字符位置。
- provider 存在有效 `effective_rank` 时按有效排名观测处理，即使本地 `is_mentioned` 结果与 provider 排名不一致；`rank_coverage_rate` 与 `mention_rate` 因此允许不同，两者同时返回供解释。
- 非正整数排名视为无效排名，不进入观测数，贡献 `0`；正常入库校验仍应阻止此类数据进入。

### 6.7 为什么不直接使用提及次数

`mention_count` 受有效回答数、平台数量、Prompt 数量和单回答重复提及影响。直接乘入得分会使运行规模更大的 Run 天然得分更高，也会奖励同一回答中的重复出现，不利于跨 Run 比较。

本方案通过 `N` 和 `O` 使用“提及/排名覆盖面”，并保留 `mention_count` 作为展示字段和同分证据。综合榜单排序中可将其作为靠后的稳定同分项，但不进入核心公式。

## 7. 示例与验算

### 7.1 低覆盖第一名与高覆盖第二名

| 品牌 | `N` | 排名观测 | `average_rank` | `rank_coverage_rate` | `rank_score` |
| --- | ---: | --- | ---: | ---: | ---: |
| A | 10 | `1` | `1.0` | `0.1000` | `0.100000` |
| B | 10 | 9 次 `2` | `2.0` | `0.9000` | `0.585000` |

新榜单将 B 排在 A 前面，同时仍保留 A 的“被提及时平均排名”为 `1.0`。

### 7.2 相同覆盖率下比较排名质量

| 品牌 | `N` | 排名观测 | `rank_score` |
| --- | ---: | --- | ---: |
| C | 10 | 5 次 `1` | `0.500000` |
| D | 10 | 5 次 `2` | `0.325000` |

覆盖率相同，排名更靠前的 C 得分更高。

### 7.3 全部未提及

有效回答数为 `10`，无有效排名：

```text
average_rank = null
rank_observation_count = 0
rank_coverage_rate = 0.0000
rank_score = 0.000000
```

## 8. 数据结构设计

### 8.1 分析 DTO

在 `backend/app/geo_monitoring/analysis/dto.py` 新增：

```python
@dataclass(frozen=True)
class RankCompetitivenessMetric:
    rank_value_sum: Decimal
    observation_count: int
    denominator: int
    coverage_rate: Decimal | None
    score: Decimal | None
    decay_factor: Decimal
```

在 `BrandMetricsRow` 增加：

```text
rank_competitiveness: RankCompetitivenessMetric
```

在 `PlatformMetricsOutput` 增加目标品牌的：

```text
rank_competitiveness: RankCompetitivenessMetric
```

内部使用结构化对象保留精确聚合所需的分子和分母；页面 API 再展开为 `rank_score`、`rank_observation_count`、`rank_coverage_rate`。

### 8.2 PlatformAnalysis JSON

`summary_json.metrics.brand_metrics[]` 每个品牌行新增：

```json
{
  "rank_competitiveness": {
    "rank_value_sum": "5.850000",
    "observation_count": 9,
    "denominator": 10,
    "coverage_rate": "0.9000",
    "score": "0.585000",
    "decay_factor": "0.65"
  }
}
```

目标品牌平台级指标新增同结构的 `summary_json.metrics.rank_competitiveness`。现有 JSON 字段均保留。

### 8.3 指标快照

复用 `geo_metric_snapshot`，不新增表或列。新增 `metric_code=brand_rank_score`：

| 字段 | 值 |
| --- | --- |
| `brand_id` | 品牌维度快照为品牌 ID；目标品牌平台级快照可继续为 `null` |
| `numerator` | `rank_value_sum` |
| `denominator` | 有效回答数 `N` |
| `metric_value` | `rank_score` |
| `metric_json` | 完整 `RankCompetitivenessMetric`（含 `decay_factor`） |
| `prompt_set_version` | 沿用当前 Run 的 Prompt 集版本 |
| `is_comparable` | `true`，但趋势仍只比较相同 Prompt 集版本 |

`rank_observation_count` 和 `rank_coverage_rate` 保存在 `metric_json`，不额外创建两个快照编码，避免同一事实重复持久化。`decay_factor` 同样保存在 `metric_json`，用于校验不同 `p` 的快照不会被静默合并。

受现有 `numerator Numeric(18,4)` 约束，快照中的 `rank_value_sum` 按 4 位小数持久化；`metric_json` 和 `metric_value` 仍分别保留完整结构和 6 位得分。竞品分析与报告的当前 Run 聚合优先使用 `PlatformAnalysis.summary_json` 中的 6 位结构化值，趋势整体聚合使用快照分子、分母做 Decimal 除法。

### 8.4 数据库迁移

无需 Alembic migration。`MetricSnapshot` 已支持通用 `metric_code`、decimal 分子/分母、`metric_value`、`metric_json` 和可选 `brand_id`。

## 9. 计算与聚合流程

### 9.1 单平台计算

在 `backend/app/geo_monitoring/analysis/brands.py` 新增纯函数 `compute_rank_competitiveness`：

1. 使用 `filter_valid_answers` 得到有效回答。
2. 对每条有效回答调用现有 `_rank_in_answer` / `resolve_brand_rank`。
3. 有正整数排名时累计 `decay_factor ** (rank - 1)` 并增加观测数。
4. 无排名时只保留在总分母中，贡献为 `0`。
5. 返回结构化指标；无有效回答时 `score` 和 `coverage_rate` 为 `None`。

`compute_average_mention_rank` 保持不变。`compute_brand_metrics_rows` 同时计算两套指标，避免用新指标覆盖旧指标。

### 9.2 平台级目标品牌指标

`compute_target_extended_metrics` 和 `compute_platform_metrics` 增加目标品牌 `rank_competitiveness`，随其他确定性指标写入 `PlatformMetricsOutput`、`PlatformAnalysis.summary_json` 和指标快照。

### 9.3 跨平台池化

竞品分析服务的聚合桶新增：

```text
rank_value_sum
rank_observation_count
rank_denominator
```

跨平台结果必须按以下方式聚合：

```text
pooled_rank_score
= sum(platform.rank_value_sum) / sum(platform.rank_denominator)

pooled_rank_coverage_rate
= sum(platform.rank_observation_count) / sum(platform.rank_denominator)
```

不得对各平台 `rank_score` 做简单平均，也不得只平均非空平台。平台存在有效回答但品牌无排名时，该平台分母仍必须进入池化。参与池化的快照必须使用相同的 `decay_factor`，不同 `p` 的快照不得静默合并；竞品分析应直接从答案级重算，大盘 `summary.metrics` 在 `decay_factor` 不一致时返回业务错误码 `40064`。

### 9.4 时间筛选

传入 `start_at` / `end_at` 时，沿用当前答案级重算路径，直接在过滤后的 `AnswerInput` 上计算。筛选后无有效回答返回 `rank_score=null`；有有效回答但无排名返回 `0`。

### 9.5 历史 Run 兼容

旧 `PlatformAnalysis` 快照不包含排名价值分子，不能从 `average_rank` 和 `mention_rate` 精确推导新指标。

采用以下兼容策略：

1. 所有选中平台快照都含 `rank_competitiveness` 时，使用快照池化。
2. 任一选中平台缺少新字段时，对整个筛选范围一次性加载答案并重算所有品牌，避免新旧口径混合。
3. 历史答案已不可用或没有有效答案时，保留现有榜单字段，新字段返回 `null`；不得使用近似值。
4. 可通过重新分析历史 Run 补齐快照，但本需求不强制执行全量数据回填。

答案回退查询必须一次性预加载品牌结果、provider 排名和任务状态，禁止为每个品牌或平台产生 N+1。

## 10. 竞品分析 API 设计

### 10.1 兼容原则

接口路径保持不变：

```http
GET /api/geo-monitoring/projects/{project_id}/competitor-analysis
```

本次采用加法式契约：保留 `kpis.average_rank`、`boards.average_rank` 及既有行字段；新增排名竞争力字段和榜单。兼容前缀 `/api/v1/geo-monitoring` 行为一致。

### 10.2 KPI 新增字段

`data.kpis` 新增：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `rank_score` | string/null | 目标品牌排名竞争力得分，范围 `0–1` |
| `rank_observation_count` | integer | 目标品牌有效排名观测数 |
| `rank_coverage_rate` | string/null | 排名观测数 / 有效回答数 |

`average_rank` 字段保持不变，文档说明改为“被提及时平均排名”。

### 10.3 榜单新增字段

`data.boards` 新增：

```text
rank_competitiveness: array
```

`boards.*[]` 公共行新增：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `rank_score` | string/null | 排名竞争力得分 |
| `rank_observation_count` | integer | 有效排名观测数 |
| `rank_coverage_rate` | string/null | 排名覆盖率 |

`boards.average_rank` 继续按条件平均排名升序，用于诊断“出现时排得是否靠前”；`boards.rank_competitiveness` 作为综合排名的主榜单。

### 10.4 综合榜单排序

`boards.rank_competitiveness` 按以下顺序稳定排序：

1. `rank_score` 非空在前。
2. `rank_score` 降序。
3. `rank_coverage_rate` 降序。
4. `mention_rate` 降序。
5. `rank_observation_count` 降序。
6. `mention_count` 降序。
7. `average_rank` 非空在前并升序。
8. `brand_id` 升序。

`rank_score=0` 是有效值，必须排在 `null` 前面。

### 10.5 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "rank_source": "molizhishu",
    "kpis": {
      "mention_rate": "0.9000",
      "mention_count": 15,
      "average_rank": "2.0",
      "rank_score": "0.585000",
      "rank_observation_count": 9,
      "rank_coverage_rate": "0.9000",
      "top1_rate": "0.0000",
      "share_of_voice": "0.5000"
    },
    "boards": {
      "mention_rate": [],
      "average_rank": [],
      "rank_competitiveness": [
        {
          "brand_id": 2,
          "brand_name": "品牌B",
          "mention_rate": "0.9000",
          "mention_count": 15,
          "average_rank": "2.0",
          "rank_score": "0.585000",
          "rank_observation_count": 9,
          "rank_coverage_rate": "0.9000",
          "share_of_voice": "0.5000",
          "is_target": false
        }
      ],
      "mention_count": []
    }
  }
}
```

### 10.6 空载响应

没有已分析 Run 时：

```text
kpis.rank_score = null
kpis.rank_observation_count = 0
kpis.rank_coverage_rate = null
boards.rank_competitiveness = []
```

## 11. 大盘、趋势与报告

### 11.1 数据大盘

- `dashboard/overview.kpis` 增加目标品牌 `rank_score`、`rank_observation_count`、`rank_coverage_rate`。
- `competitor_preview.boards` 增加 `rank_competitiveness`，预览按现有规则截取前 5 条。
- 时间筛选时与竞品分析共用答案级重算口径。
- 页面主文案使用“排名竞争力”，原“平均排名”改为“被提及时平均排名”。

### 11.2 趋势

`GET /projects/{project_id}/trends` 支持：

```text
metric_code=brand_rank_score
```

- 品牌趋势要求 `brand_id` 或 `brand_ids`。
- `platform_scope=overall` 时按快照分子、分母池化，不平均各平台 `metric_value`。
- 只比较相同 `prompt_set_version`。
- 历史 Run 无快照时返回稀疏序列，不补 `0`，避免把“未计算”误当“得分为零”。
- `average_mention_rank` 趋势继续保留，展示名称改为“被提及时平均排名趋势”。

### 11.3 报告

- 品牌排名模块增加“排名竞争力得分”“排名覆盖率”“排名观测数”。
- 综合顺序优先使用 `rank_score`，并同时展示 `average_rank` 作为条件排名解释。
- HTML、PDF 和 Markdown 三种输出保持一致。
- 报告不得继续把跨平台非空平均排名简单平均；新指标按分子、分母池化。
- 现有 `brand_score` 继续作为独立综合品牌分，不在本需求中重算或替换。

## 12. 前端交互建议

- 原“平均排名榜”保留，但标签改为“被提及时平均排名”。
- 新增并默认展示“排名竞争力榜”，按 `rank_score` 从高到低。
- 每行至少展示：排名竞争力得分、排名覆盖率、排名观测数、被提及时平均排名、提及率和提及次数。
- `rank_score` 建议以 `0–100` 的展示分呈现，例如 API `0.585000` 显示为 `58.5`；API 原值保持 `0–1`。
- 提供简短指标说明：“综合考虑品牌是否进入排名及进入后的名次；未获得排名的有效回答按 0 分计入。”
- `rank_score=null` 显示 `--`；`rank_score=0` 显示 `0.0`，不得混用。
- 趋势图的值越高越好；与平均排名“越低越好”的方向相反，颜色和提示文案必须区分。

## 13. 实现范围

### 13.1 后端主要文件

| 文件 | 主要改动 |
| --- | --- |
| `backend/app/geo_monitoring/analysis/dto.py` | 新增结构化排名竞争力 DTO，扩展品牌与平台输出 |
| `backend/app/geo_monitoring/analysis/brands.py` | 新增纯函数并接入品牌指标行 |
| `backend/app/geo_monitoring/analysis/metrics.py` | 接入目标品牌平台级扩展指标 |
| `backend/app/geo_monitoring/agents/nodes.py` | 写入平台级、品牌级 `brand_rank_score` 快照 |
| `backend/app/geo_monitoring/services/competitor_analysis.py` | 精确跨平台聚合、历史回退、新榜单和字段 |
| `backend/app/geo_monitoring/services/dashboard.py` | 大盘 KPI、预览、时间筛选和趋势支持 |
| `backend/app/geo_monitoring/schemas.py` | 扩展竞品分析和大盘响应模型 |
| `backend/app/geo_monitoring/reports/template_builder.py` | 报告池化、排序和展示字段 |
| 报告模板与渲染器 | HTML / Markdown / PDF 展示同步 |

### 13.2 前端

若当前前端已接入竞品分析接口，则更新类型定义、榜单 Tab、默认排序、空值展示和指标说明。若仓库内尚无实际消费端，本阶段至少保证后端契约、API 文档与原型映射完整，避免未来接入沿用旧语义。

### 13.3 文档

实现阶段新增 `docs/change-notes/rank-competitiveness-score.md`，记录：

- 新指标公式、精度和空值语义。
- 竞品分析、大盘、趋势和报告字段变化。
- 历史 Run 回退策略。
- 模力指数与本地排名来源边界。
- 测试范围及无数据库迁移结论。

当前分支不是 `test` 文档集成分支时，不直接修改两份总文档；合入 `test` 后同步 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 和 `_integration-log.md`。

## 14. 测试设计

实施采用 Red-Green TDD，先通过失败测试固定新行为。

### 14.1 纯函数测试

在 `backend/tests/geo_monitoring/analysis/test_brands.py` 至少覆盖：

1. 10 条有效回答中仅 1 条第 1，得分为 `0.100000`。
2. 10 条有效回答中 9 条第 2，得分为 `0.585000`。
3. 后者在综合指标上高于前者，但原平均排名仍分别为 `1.0` 和 `2.0`。
4. 有有效回答但无排名时得分为 `0`、覆盖率为 `0`、平均排名为 `null`。
5. 无有效回答时得分和覆盖率为 `null`。
6. 多个不同排名的排名价值和、观测数、分母及量化正确。
7. 本地排名继续使用相对 `first_position` 顺序。
8. 模力指数使用 `effective_rank`，缺失时贡献 `0`，不回退本地位置。
9. provider 有有效排名但本地未提及时仍按排名观测处理。
10. 非正排名不产生贡献。

### 14.2 竞品分析 API 测试

在 `backend/tests/geo_monitoring/test_competitor_analysis_api.py` 至少覆盖：

1. 新 KPI 和榜单字段完整、类型为 decimal 字符串或约定计数。
2. 低覆盖第 1 名排在高覆盖第 2 名之后。
3. `rank_score=0` 排在 `rank_score=null` 之前。
4. 同分时按覆盖率、提及率、观测数、提及次数、平均排名和 `brand_id` 稳定排序。
5. 多平台按有效回答数池化，不简单平均平台得分。
6. 无排名平台仍进入综合得分分母。
7. 时间筛选按过滤后的答案重算。
8. 平台筛选只聚合选中平台。
9. 新旧快照混合时整组回退答案重算，不混合近似值。
10. 历史快照缺字段且答案不可用时新字段返回 `null`。
11. 普通采集与模力指数两种 `rank_source` 行为正确。
12. `/api/geo-monitoring` 与 `/api/v1/geo-monitoring` 返回一致。
13. 原 `boards.average_rank` 契约保持兼容。

### 14.3 快照与趋势测试

- 分析完成后写入目标品牌平台级及各品牌维度 `brand_rank_score`。
- 快照 `numerator`、`denominator`、`metric_value`、`metric_json` 和 `brand_id` 正确。
- 重跑分析时 upsert 不产生重复行。
- `platform_scope=overall` 按分子、分母池化。
- 不同 `prompt_set_version` 不进入同一可比趋势。
- 历史无快照日期保持空值，不补零。

### 14.4 大盘与报告测试

- 大盘 KPI 与竞品分析目标品牌字段一致。
- 竞品预览包含综合榜前 5 条。
- 时间筛选结果与直接对过滤答案计算一致。
- HTML、PDF、Markdown 均展示新指标及正确文案。
- 报告跨平台值按分子、分母池化。
- 平均排名的展示名明确为“被提及时平均排名”。

### 14.5 建议验证命令

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_brands.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

源码验收通过后执行：

```powershell
codegraph status
codegraph sync
codegraph status
```

## 15. 发布与兼容策略

### 15.1 发布顺序

1. 后端先以加法式契约发布新字段、新榜单和快照。
2. 前端接入 `rank_competitiveness`，将其设为综合排名默认视图。
3. 报告和大盘切换到新综合排序，同时保留条件平均排名展示。
4. 对需要连续趋势的历史 Run 按需重新分析补齐快照。
5. 完成一个稳定发布周期后，再评估是否降低旧平均排名榜的页面优先级；本期不删除。

### 15.2 回滚

本设计不改数据库结构，回滚应用版本不会要求数据库 downgrade。新版本写入的 `brand_rank_score` 快照对旧版本属于未知 `metric_code`，旧代码应自然忽略。前端在后端尚未提供新字段时应回退旧平均排名展示。

### 15.3 监控

上线后建议抽样核对：

- `0 <= rank_score <= rank_coverage_rate <= 1`。
- `rank_observation_count <= denominator`。
- `denominator=0` 时 `rank_score` 和覆盖率必须为 `null`。
- `denominator>0` 且观测数为 0 时 `rank_score=0`。
- 综合榜首不再由极少量排名观测的品牌仅凭一次高位次占据。

## 16. 风险与取舍

### 16.1 指数排名价值对前排更敏感

第 1 名价值固定为 `1`，第 2 名价值为 `p`（如 `0.65`），相邻位次按 `p` 等比衰减，前排奖励强于深位次，且衰减速率可由 `RANK_COMPETITIVENESS_DECAY_FACTOR` 配置。该特性是方案的业务选择，而不是计算误差。页面应同时展示 Top1、Top3、覆盖率和条件平均排名，避免只看单一得分。

### 16.2 提及率与排名覆盖率可能不同

模力指数 provider 排名与本地品牌提及结果可能不完全一致。新得分以可靠排名来源为准，因此必须展示 `rank_coverage_rate`，不能用 `mention_rate` 冒充排名覆盖率。

### 16.3 历史回退成本

历史快照缺少排名价值分子时需要答案级重算。服务必须一次加载、一次聚合，并优先使用新快照；若历史查询压力上升，再评估离线重分析或受控回填，不在初版引入新任务系统。

### 16.4 指标数量增加

页面同时存在平均排名和排名竞争力，可能增加理解成本。通过清晰命名解决：

- 排名竞争力：综合衡量覆盖面与名次，越高越好。
- 被提及时平均排名：只衡量出现后的平均位置，越低越好。

## 17. 验收标准

- 原 `average_rank` 计算结果和 API 字段保持兼容。
- 新 `rank_score` 对无排名有效回答计零贡献，并以全部有效回答为分母。
- A 品牌“10 条中 1 条第 1”的得分为 `0.100000`；B 品牌“10 条中 9 条第 2”的得分为 `0.585000`，综合榜 B 位于 A 之前。
- 有有效回答但无排名时返回得分 `0`，无有效回答时返回 `null`。
- 跨平台按排名价值分子和有效回答分母池化，空排名平台不会被忽略。
- 排名观测数、排名覆盖率和得分可由响应数据相互校验。
- 模力指数只使用 `effective_rank`，缺失时不回退本地位置。
- 竞品分析、大盘、趋势与报告使用同一纯函数和同一池化口径。
- 新旧快照不得混合产生近似结果；无法重算时明确返回 `null`。
- 新增快照复用现有表，无数据库迁移、无 N+1、无外部调用。
- API v0/v1、平台筛选、时间筛选、历史 Run 和空数据均有自动化测试。
- 实现阶段相关专项测试、监测域回归、CodeGraph 同步和文档边界检查通过。

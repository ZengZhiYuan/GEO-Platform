# 竞品分析按问题与指标查询设计

**日期：** 2026-07-29

**状态：** 已确认并实施

**接口：** `GET /api/geo-monitoring/competitor-analysis`

## 1. 目标

直接改造当前未被调用的 `/competitor-analysis` 接口，为“核心词横向表现”表格提供目标品牌和配置竞品的数据。前端用同一接口完成两种查询：

- 核心词汇总行：传入该核心词下多个 `prompt_ids`，后端合并回答后重新计算。
- 展开问题行：只传一个 `prompt_id`，后端计算单个问题的数据。

接口一次只计算并返回一个指标，不返回当前页面不使用的 KPI、榜单或诊断字段。

## 2. 请求契约

```http
GET /api/geo-monitoring/competitor-analysis
```

Query 参数：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `projectId` | integer | 是 | 项目 ID，`ge=1` |
| `prompt_ids` | integer[] | 是 | 至少一个，可重复 Query 参数；多个问题取回答并集 |
| `metric` | string | 是 | 指标编码 |
| `platform_codes` | string[] | 否 | 平台编码；多个平台取并集 |
| `start_at` | datetime | 否 | 开始时间 |
| `end_at` | datetime | 否 | 结束时间，不得早于 `start_at` |

`metric` 仅允许：

- `mention_rate`
- `top1_rate`
- `top3_rate`
- `top10_rate`
- `comprehensive_rank`

`prompt_ids` 先去重、升序归一化。每个 Prompt 必须未软删除并属于当前项目；存在数据范围锚点 Run 时必须属于该 Run 的 PromptSet，无命中 Run 时必须属于项目当前 active PromptSet。任一 ID 不满足时整个请求返回 `40400`，不得忽略非法 ID或回退全部问题。去重后存在多个 Prompt 时，它们必须属于同一核心词和同一意图，否则返回 `422`。

接口不再公开 `run_id` 和无实际裁剪行为的 `brand_scope`。

## 3. 响应契约

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "scope": {
      "type": "core_keyword",
      "prompt_type": "category_recommendation",
      "prompt_type_label": "品类推荐",
      "core_keyword_id": 12,
      "core_keyword": "杭州夜游推荐"
    },
    "valid_answer_count": 96,
    "brands": [
      {
        "brand_id": 1,
        "brand_name": "宋城千古情",
        "brand_type": "target",
        "value": "0.6800"
      },
      {
        "brand_id": 2,
        "brand_name": "西湖",
        "brand_type": "competitor",
        "value": "0.8200"
      }
    ]
  }
}
```

`scope` 是表格行的归属信息：

- 多 Prompt 聚合：`type=core_keyword`，返回所属意图和核心词。
- 单 Prompt：`type=prompt`，除所属意图和核心词外，返回 `prompt_id`、`prompt_text`。
- 单 Prompt 未绑定有效核心词时，`core_keyword_id`、`core_keyword` 为 `null`。

`brands[]` 只包含：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | 品牌 ID |
| `brand_name` | string | 品牌名称 |
| `brand_type` | string | `target` 或 `competitor` |
| `value` | string/integer/null | 比率为四位 decimal 字符串；综合排名为整数；无分母时为 `null` |

目标品牌固定在第一行，随后按当前配置顺序返回所有 active、未删除的竞品。即使品牌没有被提及也保留该品牌行，保证前端列稳定。

## 4. 数据范围

接口复用 `resolve_metric_scope`，但不接收显式 `run_id`：

- 未传时间：选择项目最新已分析或终态 Run。
- 传入任一时间边界：按项目本地自然日选择范围内每日最新可用 Run。
- `daily_latest` 模式不再按 `Answer.collected_at` 对已选 Run 做二次裁剪。

最终回答范围为：

```text
scope 选中的 Run
∩ prompt_ids
∩ platform_codes（如传入）
∩ QueryTask.status == success
∩ Answer 文本非空
∩ Answer/QueryTask 未软删除
∩ QueryTask.request_json.contains_brand == false
```

最后一项沿用当前竞品分析的自然品牌指标口径，品牌导向问题不进入分子或分母。缺失或非法 `contains_brand` 快照必须明确报错，不得静默排除。

`valid_answer_count` 是上述范围内去重后的有效 Answer 数量，不依赖品牌是否被提及或是否存在 Provider 排名事实。

## 5. 单问题与多问题

单个 `prompt_id` 和多个 `prompt_ids` 使用同一条计算链路：

```sql
QueryTask.prompt_id IN (:prompt_ids)
```

- 传一个 ID 时，回答池只包含该问题。
- 传多个 ID 时，回答池包含这些问题的全部命中回答。
- 不先计算每个问题的比率再取平均。
- 不加总或平均每个问题已有的综合排名。
- 所有指标均基于合并后的原始分子、分母和排名事实重新计算。

## 6. 品牌排名事实

目标品牌和配置竞品使用现有品牌识别与排名解析逻辑：

- 模力指数采集：使用结构化 Provider 品牌排名事实的 `effective_rank`；同一 Answer 下映射到同一配置品牌的多个别名按现有规则去重并取最优有效名次。
- 官方采集：使用现有本地品牌识别结果和相对提及排名。

每个 Answer 对同一品牌最多贡献一次提及观测和一次排名观测。

## 7. 比率指标

设：

- `N = valid_answer_count`
- `M(b)`：有效回答中提及品牌 `b` 的去重回答数
- `Tn(b)`：有效回答中品牌 `b` 的有效排名小于等于 `n` 的去重回答数

则：

```text
mention_rate(b) = M(b) / N
top1_rate(b)    = T1(b) / N
top3_rate(b)    = T3(b) / N
top10_rate(b)   = T10(b) / N
```

接口只计算 `metric` 指定的一项。比率按项目现有规则量化为四位 decimal 字符串：

- `N == 0`：`value = null`
- `N > 0` 且分子为 0：`value = "0.0000"`

TopN 的分母始终是全部有效回答数 `N`，不是“提及品牌的回答数”。

## 8. 综合排名

`metric=comprehensive_rank` 时，在同一 Run、Prompt、平台和时间范围内重新计算：

### 8.1 模力指数

使用当前全品牌池口径：

1. 按相同 `prompt_ids` 和其他筛选条件聚合全部有效 Provider 品牌排名事实。
2. 目标品牌和配置竞品即使没有观测也保留零观测候选。
3. 未配置但有有效 Provider 排名观测的品牌参与排名池。
4. 对每个品牌计算排名竞争力：

```text
rank_value_sum(b) = Σ p^(rank - 1)
rank_score(b) = rank_value_sum(b) / N
coverage_rate(b) = rank_observation_count(b) / N
```

其中 `p` 继续使用 `RANK_COMPETITIVENESS_DECAY_FACTOR`。

5. 沿用当前 `metric_sort_key`：`rank_score` 降序、覆盖率降序、排名观测数降序、平均排名升序。
6. 使用 competition ranking 分配名次，相同指标得到相同名次，例如 `1, 2, 2, 4`。
7. 只向响应输出目标品牌和配置竞品的最终全局名次。

### 8.2 官方采集

官方采集没有 Provider 全品牌池，继续只在目标品牌和配置竞品集合中使用同一排名竞争力算法与 competition ranking 分配名次。

综合排名必须基于合并后的 Prompt 回答池重新计算，不能复用未按 Prompt 切片的 PlatformAnalysis 名次快照。

## 9. 查询执行

由于 `prompt_ids` 必传，现有 PlatformAnalysis 快照不具备对应问题粒度，竞品接口统一走 Answer/Provider 原子事实重算路径。

现有 analytics cache 只缓存固定参数的 canonical 7/30 天页面结果，任意
`prompt_ids + metric` 组合不属于 canonical 参数。该接口不接入 Redis
analytics cache，直接查询数据库并确定性计算；不增加永远无法命中的缓存键或预热任务。

当前 `services.competitor_analysis.get_competitor_analysis` 和
`_build_competitor_analysis_from_scope` 仍被 Dashboard、报告和缓存预热内部调用。
公开 HTTP 路由改用新的精简 builder，但保留这两个内部函数及其旧字典契约，避免把页面
接口改造扩散到无关模块；不保留旧公开 HTTP 路由。

## 10. 错误与空数据

- 项目不存在或未启用：沿用当前项目错误。
- `prompt_ids` 缺失、为空、包含非整数或小于 1：参数校验错误。
- Prompt 不属于项目或锚点 PromptSet：`40400`。
- 非法 `metric`：参数校验错误。
- `start_at > end_at`：参数校验错误。
- 缺少自然样本池必需的 `contains_brand` 快照：明确业务错误。
- `valid_answer_count == 0`：仍返回目标品牌和所有 active 竞品，`value` 均为 `null`。

## 11. 验证范围

实施时采用 Red-Green TDD，至少覆盖：

- `projectId`、`prompt_ids`、`metric` 必填校验。
- 单 Prompt 数据。
- 多 Prompt 合并分子与分母，不平均单 Prompt 比率。
- 多 Prompt 范围内重新计算综合排名。
- 时间、平台、Prompt 组合筛选。
- Top1、Top3、Top10 使用同一有效回答分母。
- 模力指数全品牌池综合排名。
- 官方采集配置品牌池综合排名。
- 未提及品牌返回零比率并保留品牌行。
- 无有效回答返回 `null`。
- 新接口不进入 canonical analytics cache，且不影响既有 Dashboard、报告和预热任务。

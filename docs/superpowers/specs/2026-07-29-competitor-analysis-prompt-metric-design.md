# 竞品分析批量表格查询设计

**日期：** 2026-07-30

**状态：** 已确认并实施

**接口：** `GET /api/geo-monitoring/competitor-analysis`

## 1. 目标

将 `/competitor-analysis` 从“一次请求返回一个表格行”调整为“一次请求返回一个表格层级”。前端用同一接口完成两种互斥查询：

- 核心词聚合：一次传入来自多个意图、多个核心词的 `prompt_ids`，后端分类后返回每个核心词的聚合行。
- Prompt 明细：一次传入同一意图、同一核心词下的 `prompt_ids`，后端返回每个 Prompt 的明细行。

两种模式都只处理前端实际传入的 `prompt_ids`，不根据核心词反查、补齐或自动加入其他 Prompt。接口一次只计算一个指标，不在同一次请求中同时计算核心词父行和 Prompt 子行。

## 2. 请求契约

```http
GET /api/geo-monitoring/competitor-analysis
```

Query 参数：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `projectId` | integer | 是 | 项目 ID，`ge=1` |
| `prompt_ids` | integer[] | 是 | 至少一个，可重复 Query 参数；只处理实际传入的 ID |
| `metric` | string | 是 | 指标编码 |
| `result_level` | string | 是 | `core_keyword` 或 `prompt` |
| `platform_codes` | string[] | 否 | 平台编码；多个平台取并集 |
| `start_at` | datetime | 否 | 开始时间 |
| `end_at` | datetime | 否 | 结束时间，不得早于 `start_at` |

`metric` 仅允许：

- `mention_rate`
- `top1_rate`
- `top3_rate`
- `top10_rate`
- `comprehensive_rank`

`prompt_ids` 先去重。后端只查询这些 ID 对应的 Prompt 元数据，用于校验、分类和展示，不查询同核心词下的其他 Prompt。每个 Prompt 必须：

- 未软删除并属于当前项目。
- 存在数据范围锚点 Run 时属于该 Run 的 PromptSet；无命中 Run 时属于项目当前 active PromptSet。
- 具备有效 `prompt_type`、`core_keyword_id` 和未删除的项目内核心词。

任一 ID 不满足归属条件时整个请求返回 `40400`；缺少有效意图或核心词时返回 `422`。不得忽略非法 ID、返回部分结果或回退到全部问题。

`result_level=prompt` 时，全部 Prompt 还必须属于同一 `prompt_type + core_keyword_id`；跨意图或跨核心词返回 `422`。`result_level=core_keyword` 可以包含一个或多个意图、核心词。

接口不再公开 `run_id` 和无实际裁剪行为的 `brand_scope`。

## 3. 响应契约

### 3.1 核心词聚合模式

`result_level=core_keyword` 时，响应为扁平核心词行：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "result_level": "core_keyword",
    "items": [
      {
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keyword_id": 12,
        "core_keyword": "杭州夜游推荐",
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
      },
      {
        "prompt_type": "competitor_comparison",
        "prompt_type_label": "竞品对比",
        "core_keyword_id": 18,
        "core_keyword": "杭州演艺项目对比",
        "valid_answer_count": 85,
        "brands": [
          {
            "brand_id": 1,
            "brand_name": "宋城千古情",
            "brand_type": "target",
            "value": "0.7200"
          },
          {
            "brand_id": 2,
            "brand_name": "西湖",
            "brand_type": "competitor",
            "value": "0.6500"
          }
        ]
      }
    ]
  }
}
```

每个 `items[]` 对应一个 `prompt_type + core_keyword_id`。该行只合并本次实际传入且属于该组的 Prompt 回答，不返回 Prompt 明细。

### 3.2 Prompt 明细模式

`result_level=prompt` 时，顶层返回共同的意图和核心词，`items[]` 返回问题行：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "result_level": "prompt",
    "prompt_type": "category_recommendation",
    "prompt_type_label": "品类推荐",
    "core_keyword_id": 12,
    "core_keyword": "杭州夜游推荐",
    "items": [
      {
        "prompt_id": 101,
        "prompt_text": "杭州有哪些值得推荐的夜游项目？",
        "valid_answer_count": 48,
        "brands": [
          {
            "brand_id": 1,
            "brand_name": "宋城千古情",
            "brand_type": "target",
            "value": "0.7500"
          }
        ]
      },
      {
        "prompt_id": 102,
        "prompt_text": "杭州夜间旅游项目应该怎么选择？",
        "valid_answer_count": 48,
        "brands": [
          {
            "brand_id": 1,
            "brand_name": "宋城千古情",
            "brand_type": "target",
            "value": "0.6100"
          },
          {
            "brand_id": 2,
            "brand_name": "西湖",
            "brand_type": "competitor",
            "value": "0.8300"
          }
        ]
      }
    ]
  }
}
```

该模式不计算或返回核心词聚合值。只传一个 Prompt 时，`items[]` 只有一行。

### 3.3 公共品牌行

`brands[]` 只包含：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | 品牌 ID |
| `brand_name` | string | 品牌名称 |
| `brand_type` | string | `target` 或 `competitor` |
| `value` | string/integer/null | 比率为四位 decimal 字符串；综合排名为整数；无分母时为 `null` |

目标品牌固定在第一行，随后按当前配置顺序返回所有 active、未删除的竞品。即使品牌没有被提及也保留该品牌行，保证前端列稳定。

响应回显 `result_level` 作为两种结构的判别字段，不回显 `metric` 或 `prompt_ids`。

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

## 5. 分组与计算模式

两种模式共享一次批量事实加载，只在内存中的分组方式不同。

### 5.1 核心词聚合

`result_level=core_keyword`：

1. 按 `(prompt_type, core_keyword_id)` 对实际传入的 Prompt 分类。
2. 每组收集属于该组的 Prompt ID 和回答事实。
3. 合并组内原始回答、品牌事实和排名事实后重新计算。
4. 每组返回一个独立的 `valid_answer_count` 和 `brands[]`。

不能先计算各 Prompt 的比率或综合排名再平均、相加或合并。

### 5.2 Prompt 明细

`result_level=prompt`：

1. 先校验所有 Prompt 属于同一 `(prompt_type, core_keyword_id)`。
2. 按 `prompt_id` 对已加载事实分组。
3. 每个 Prompt 独立计算 `valid_answer_count` 和 `brands[]`。

该模式不再重复计算所属核心词的聚合指标。

### 5.3 确定性排序

- 核心词模式：意图字典顺序 → `CoreKeyword.sort_order` → `core_keyword_id`。
- Prompt 模式：`Prompt.sort_order` → `prompt_id`。

## 6. 品牌排名事实

目标品牌和配置竞品使用现有品牌识别与排名解析逻辑：

- 模力指数采集：使用结构化 Provider 品牌排名事实的 `effective_rank`；同一 Answer 下映射到同一配置品牌的多个别名按现有规则去重并取最优有效名次。
- 官方采集：使用现有本地品牌识别结果和相对提及排名。

每个 Answer 对同一品牌最多贡献一次提及观测和一次排名观测。

## 7. 比率指标

以下公式分别应用于每个核心词聚合行或 Prompt 明细行。设：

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

`metric=comprehensive_rank` 时，在每个输出项对应的 Run、Prompt 集、平台和时间范围内重新计算：

### 8.1 模力指数

使用当前全品牌池口径：

1. 按当前输出项包含的 `prompt_ids` 和其他筛选条件聚合全部有效 Provider 品牌排名事实。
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

核心词行的综合排名必须基于该组实际 Prompt 的合并回答池重新计算；Prompt 行必须基于单问题回答池重新计算。不能复用未按当前输出项切片的 PlatformAnalysis 名次快照。

## 9. 查询执行与性能

由于 `prompt_ids` 必传，现有 PlatformAnalysis 快照不具备对应问题粒度，竞品接口统一走 Answer/Provider 原子事实重算路径。一次请求的执行边界为：

1. 一次查询实际传入 Prompt 的意图、核心词、问题文本和排序字段。
2. 一次加载目标品牌和 active 竞品。
3. 一次加载全部传入 Prompt 在当前 Run、时间和平台范围内的有效回答及本地品牌事实。
4. `metric=comprehensive_rank` 且为模力指数时，一次加载全部相关 Provider 排名事实。
5. 在内存中按核心词或 Prompt 分桶并确定性计算。

不得按核心词或 Prompt 循环查询数据库。实现及测试需要约束查询数量，防止 N+1。批量加载只改变查询组织方式，不改变既有指标公式和品牌池口径。

现有 analytics cache 只缓存固定参数的 canonical 7/30 天页面结果，任意
`prompt_ids + metric + result_level` 组合不属于 canonical 参数。该接口不接入 Redis
analytics cache，直接查询数据库并确定性计算；不增加永远无法命中的缓存键或预热任务。

当前 `services.competitor_analysis.get_competitor_analysis` 和
`_build_competitor_analysis_from_scope` 仍被 Dashboard、报告和缓存预热内部调用。
公开 HTTP 路由改用新的精简 builder，但保留这两个内部函数及其旧字典契约，避免把页面
接口改造扩散到无关模块；不保留旧公开 HTTP 路由。

## 10. 错误与空数据

- 项目不存在或未启用：沿用当前项目错误。
- `projectId`、`prompt_ids`、`metric` 或 `result_level` 缺失：`422`。
- `prompt_ids` 为空、包含非整数或小于 1：`422`。
- Prompt 不属于项目或当前数据范围：`40400`。
- Prompt 缺少有效意图或核心词：`422`。
- `result_level=prompt` 时跨意图或跨核心词：`422`。
- 非法 `metric`、非法 `result_level` 或 `start_at > end_at`：`422`。
- 缺少自然样本池必需的 `contains_brand` 快照：明确业务错误。
- 某输出项 `valid_answer_count == 0`：保留该行，返回目标品牌和所有 active 竞品，`value` 均为 `null`。
- 某品牌未被提及但输出项存在有效回答：保留品牌，比率类 `value="0.0000"`。

任一输入或事实校验失败时整个请求失败，不返回部分 `items`。

## 11. 验证范围

实施时采用 Red-Green TDD，至少覆盖：

- `projectId`、`prompt_ids`、`metric`、`result_level` 必填及枚举校验。
- 核心词模式跨多个意图、多个核心词分类并返回多行。
- 核心词模式只查询一个核心词时返回单个聚合项。
- 核心词聚合合并原始分子与分母，不平均 Prompt 比率。
- Prompt 模式一次返回同核心词下多个问题行，以及单 Prompt 行。
- Prompt 模式跨意图或跨核心词返回 `422`。
- 只处理实际传入的 Prompt，不自动补齐同核心词其他 Prompt。
- Prompt 去重、核心词及 Prompt 确定性排序。
- 缺少意图、核心词或 Prompt 归属非法时整单失败。
- 时间、平台、Prompt 组合筛选。
- Top1、Top3、Top10 使用各输出项的有效回答分母。
- 模力指数各分组全品牌池综合排名。
- 官方采集各分组配置品牌池综合排名。
- 未提及品牌返回零比率并保留品牌行。
- 每个空数据输出项保留行并返回 `null`。
- 查询数量不随核心词或 Prompt 行数线性增长。
- 新接口不进入 canonical analytics cache，且不影响既有 Dashboard、报告和预热任务。

# 趋势接口 overall 标量指标实时重算设计

**日期：** 2026-07-30

**状态：** 已实现（待集成文档同步）

**接口：** `GET /api/geo-monitoring/projects/{project_id}/trends`

**关联：**

- 现有快照趋势：`services/dashboard.py` → `build_project_trends`
- 综合排名多平台实时：`_build_multi_platform_combo_trend_page`
- Prompt 过滤实时（并行主题）：`docs/superpowers/specs/2026-07-30-trends-prompt-realtime-design.md`

## 1. 背景与问题

### 1.1 现象

```http
GET /trends?metric_code=share_of_voice&platform_scope=overall&...
```

当前返回：

```json
{
  "code": 40064,
  "message": "指标 share_of_voice 暂不支持跨平台整体聚合",
  "data": null
}
```

同类被禁：`average_mention_rank`。

### 1.2 根因

`platform_scope=overall` 的通用路径 `_build_overall_trend_page` 只支持：

| 类型 | 聚合方式 |
| --- | --- |
| 比率类 | `sum(numerator) / sum(denominator)` |
| 计数类 | `sum(numerator)` |
| 预计算序数 | 独立路径读 `brand_comprehensive_rank` |

而 `share_of_voice` / `average_mention_rank` 写入 `geo_metric_snapshot` 时是**纯标量**：

```text
numerator = NULL
denominator = NULL
metric_value = 最终标量
```

因此无法像 `brand_top1_mention_rate` 一样从快照做合法 overall 池化。  
对各平台 `metric_value` 做简单平均在业务上错误（各平台提及总量/观测权重不同）。

### 1.3 业务诉求

前端/看板在多平台筛选下需要**一条整体 SOV（及平均排名）趋势**，语义应与分析链路一致：

```text
在同一 Run、所选平台 Answer 并集上重新计算，而不是平台指标二次平均
```

## 2. 已确认决策

1. **不改历史快照存储形态**作为本次正确性前提；不要求先回填 SOV 的 num/den 再开放 overall。
2. 对 `share_of_voice`、`average_mention_rank` 在 `platform_scope=overall` 时走 **Answer 实时重算**。
3. **时间轴与候选点不依赖 `geo_metric_snapshot`**：以 `resolve_history_scope` 产出的 `run_ids` / `run_dates` 为唯一时间轴，用 Answer（+ 任务/品牌/排名关联）计算数值。
4. 实时重算**只读**，不写、不更新、不删除任何 `MetricSnapshot`；也不用快照行决定「出不出点」。
5. 必须**批量**加载所选 Run 的 Answer 事实，禁止 `for run_id in run_ids: query(...)`。
6. 复用现有确定性纯函数（`compute_share_of_voice`、`compute_average_mention_rank` 等），禁止在 Dashboard 复制公式。
7. 历史范围继续完全复用 `resolve_history_scope`（同 PromptSet 版本、同 collection_source、自然日去重）。
8. **不返回 `is_comparable`**（该字段仅 `brand_comprehensive_rank` 使用，见 §2.1）。
9. 缓存不是正确性依赖；本次不新增 Redis 缓存。
10. 与 `prompt_ids` 实时设计正交：本 spec **不引入** `prompt_ids`；若两者同时落地，共享批量加载与指标分发器，避免两套 Answer→指标管道。

### 2.1 `is_comparable` 是什么、本路径为什么不用

`is_comparable` **不是**业务错误码（不是 `code=400xx`），而是 trends 在  
`metric_code=brand_comprehensive_rank` 时，挂在每个 `items[]` 点上的**布尔解释字段**。

含义（仅综合排名）：

```text
该点与「同品牌最新点」在以下维度是否一致，前端是否可把两点画在同一条可比曲线上：
- prompt_set_version
- decay_factor
- ranking_scope
- calculation_version
（以及多平台组合时是否覆盖全部所选平台）
```

| 场景 | 是否返回 `is_comparable` |
| --- | --- |
| `brand_comprehensive_rank` trends | **是**（现网唯一） |
| `brand_top1_mention_rate` / `brand_visibility` / SOV 等 | **否** |
| 本 spec：SOV / 平均排名 overall 实时 | **否** |

原因：

1. 综合排名是**序数**，衰减因子、计算版本一变，名次不可比，需要显式标记。  
2. SOV / Top1 等是比率或标量，history scope 已锁同一 PromptSet；前端现网也不读 `is_comparable`。  
3. 空值用 `metric_value: null` 即可表达「算不出」，无需再加可比性字段。

## 3. 目标

- 使 `metric_code=share_of_voice|average_mention_rank` + `platform_scope=overall` 返回合法整体时间序列，不再固定 `40064`。
- overall 语义：所选平台 Answer **并集重算**，与竞品分析时间筛选重算、综合排名多平台实时路径一致。
- 保持 `per_platform` 仍读快照（已有 num 无关的标量点可直接展示）。
- 保持比率类 overall 继续走快照加权，不无故改成实时。
- DB 访问次数不随 Run 数线性增长；只计算请求的单个 `metric_code`。

## 4. 非目标

- 不修改 `geo_metric_snapshot` 表结构，不做 SOV num/den 回填迁移。
- 不把全部 trends 指标改为实时。
- 不移除现有比率类 overall 快照聚合。
- 不改变 Dashboard Overview、竞品分析、报告、Provider 原始排名趋势接口。
- 不调用 LLM / 真实采集 Provider。
- 不在本 spec 内删除 `page`/`page_size`（分页契约变更归 `trends-prompt-realtime` 主题）。
- 不支持 `recommendation_combined_rate` 的 Answer 级实时恢复。

## 5. 当前实现事实（约束）

### 5.1 SOV 计算公式

`analysis/brands.py::compute_share_of_voice`：

```text
conversation_count(brand) = 该品牌被提及的有效回答数
total = sum(conversation_count over brand_ids)
SOV(brand) = conversation_count(brand) / total   # total==0 → null
```

样本池：自然品牌池 `organic_brand`（`contains_brand is False` 的有效回答）。

### 5.2 平均排名

`compute_average_mention_rank`：在 organic 池内，对有有效相对排名的提及回答求平均。  
排名来源：

- `collection_source=molizhishu`：`AnswerProviderBrandRanking.effective_rank`（同品牌多别名取最小有效秩）
- 其他：本地 `first_position` 相对排名

### 5.3 有效回答

```text
QueryTask.status == success
AND QueryTask/Answer 未软删除
AND 规范化正文非空
```

### 5.4 历史范围

`resolve_history_scope`：

1. 时间窗内选锚点 Run  
2. 锁定 `prompt_set_version`、`collection_source`  
3. 项目时区自然日去重  
4. 产出 `run_ids` + `run_dates`

### 5.5 已有实时先例

`brand_comprehensive_rank` + 多 `platform_codes`：

- 候选点来自整体快照（`platform_code IS NULL`）
- 每个不同 `run_id` 在所选平台 Answer 全集上重算
- 缺覆盖 / 非法元数据时 `metric_value=null` 且 `is_comparable=false`
- 只读快照

本设计复用该“**快照定候选，Answer 定数值**”模式。

## 6. 触发条件与分流

在 `build_project_trends` 中，于现有 precomputed / 快照 overall 分支之前增加标量 overall 实时分支：

```text
resolved_metric_code ∈ {share_of_voice, average_mention_rank}
AND platform_scope == overall
```

| 条件 | 行为 |
| --- | --- |
| 上表命中 | 走本 spec 实时路径 |
| `share_of_voice` / `average_mention_rank` + `per_platform` | **保持现状**：读快照 |
| 其他比率/计数 + `overall` | **保持现状**：快照 `sum(num)/sum(den)` 或计数求和 |
| `brand_comprehensive_rank` | **保持现状**：预计算/多平台实时路径 |
| 实时指标 + `overall` + 同时传 `platform_code` | 继续 `40061`（与现 overall 互斥一致） |
| `platform_code` 与 `platform_codes` 同传 | 继续 `40065` |

### 6.1 品牌维度

| 入参 | SOV / 平均排名实时语义 |
| --- | --- |
| 无 `brand_id`/`brand_ids` | 平台级目标品牌（项目 target brand） |
| `brand_id` | 仅该品牌一点序列 |
| `brand_ids` | 多品牌各自序列（同一 run 可多点） |
| `brand_id` 与 `brand_ids` 同传 | `40062` |
| 品牌不属于项目 | `40063` |

SOV 计算时 `brand_ids` 参数必须传入**参与分母的品牌集合**，且与分析链路 `compute_platform_metrics` **同一来源**：

```python
cohort = _collect_brand_ids(
    organic_inputs,
    seed_ids=(target_brand_id, *competitor_brand_ids),
)
```

即：以 target + competitor 为种子，并纳入 organic answer 中**任何被提及的品牌 id**（含未在项目配置为 target/competitor 的品牌，对齐 `_collect_brand_ids` 现网语义）。

请求的 `brand_id`/`brand_ids` 与 cohort 取**并集**后传入 `compute_share_of_voice`：

- 默认：返回 target brand 的点；
- 传 `brand_id(s)`：返回所请求品牌的点；
- 请求品牌不在 cohort 内时（如 candidate）：并入 `brand_ids`，该品牌按同一分母正常出 SOV 点；
- 不得把分母收缩成“只含请求品牌”（否则 SOV 被放大，口径错误，且与竞品分析分叉）。

### 6.2 平台集合

| 入参 | 实时 Answer 平台过滤 |
| --- | --- |
| 无 `platform_codes` | 不限制平台（该 Run 全部平台 Answer 并集） |
| `platform_codes=[...]` | 仅所列平台（去重保序） |
| `platform_code=x` | overall 下禁止（`40061`） |

## 7. 候选点来源（不依赖 metric 快照表）

### 7.1 原则

本路径**不读** `geo_metric_snapshot` 做候选或数值：

1. **时间轴**：`resolve_history_scope` → `run_ids` + `run_dates`（已按日去重、锁 PromptSet / collection_source）。
2. **品牌轴**：请求的目标品牌，或 `brand_id` / `brand_ids`；未指定时取项目 target brand。
3. **数值**：所选平台 Answer 并集 + 确定性纯函数。
4. **时间戳**：`snapshot_at` 使用该 Run 的业务完成时间（优先 `MonitorRun.completed_at`，否则 `updated_at` / 创建时间——与 history scope 排序所用完成时间同源），**不是**快照表的 `snapshot_at`。

与 `brand_comprehensive_rank` 多平台实时的差异：

| 项 | comprehensive_rank 多平台 | 本 spec（SOV / 平均排名 overall） |
| --- | --- | --- |
| 候选 | 依赖整体快照行 `platform_code IS NULL` | **不依赖** metric 快照 |
| 数值 | Answer / provider 排名实时 | Answer 实时 |
| `is_comparable` | 返回 | **不返回** |

### 7.2 候选集合

```text
对每个 run_id ∈ scope.run_ids：
  对每个 brand_id ∈ 请求品牌集合（默认 [target_brand_id]）：
    产出一个候选键 (run_id, brand_id)
```

- scope 内每个 run **都出点**（按日一点），不再要求「分析写过 SOV 快照」。
- 该 run 在所选平台下无有效 organic Answer，或 SOV 分母为 0：仍保留点，`metric_value=null`（见 §10）。
- 不把「无 metric 快照」与「无 Answer」混为一谈；本路径两者都不依赖 metric 快照。

### 7.3 排序与分页

本期保持现有 `page`/`page_size`；对候选 `(run_id, brand_id)` 排序后切片。

排序键：

```text
run_completed_at DESC, run_id DESC, brand_id DESC
```

`data_date` 仍取 `scope.run_dates[run_id]`。

（若并行落地去分页主题，本路径同步改为完整时间序列，不单独立一套分页语义。）

## 8. 批量事实加载

### 8.1 加载器

```python
def load_trend_answer_inputs_by_run(
    db: Session,
    *,
    run_ids: Collection[int],
    platform_codes: list[str] | None,
    metric_code: str,
) -> dict[int, list[AnswerInput]]:
    ...
```

查询条件：

```text
QueryTask.run_id IN :run_ids
AND QueryTask.status == 'success'
AND QueryTask.is_deleted == false
AND Answer.is_deleted == false
AND 正文非空
AND (platform_codes is None OR Answer.platform_code IN platform_codes)
```

### 8.2 关联按指标族选择

| metric_code | 必需关联 | 样本池 |
| --- | --- | --- |
| `share_of_voice` | `task`, `brand_results` | `organic_brand` |
| `average_mention_rank` | `task`, `brand_results`, `provider_brand_rankings`（molizhishu） | `organic_brand` |

构造 `AnswerInput` 复用：

- `read_contains_brand_snapshot`
- `build_brand_mentions`
- `rank_source_for`

### 8.3 批约束

- 允许 SQLAlchemy select-in 分批，**禁止**按单个 `run_id` 调用加载器。
- 一次请求只加载当前页候选 run 所需 Answer（先分页候选，再加载），避免一年全量 Answer 进内存。
- 项目品牌字典（target/competitor id 列表）每个请求加载一次，不按 run 重复查。
- **禁止**为定候选或补数值去查 `MetricSnapshot`（本路径零快照读）。

## 9. 实时计算

### 9.1 公共步骤（每个候选 run）

1. 取 `answers = by_run[run_id]`（可能为空列表）。
2. `organic = filter_organic_brand_answers(answers)`。
3. 按 `metric_code` 调用对应纯函数。
4. 组装响应点。

### 9.2 share_of_voice

```python
sov_map = compute_share_of_voice(organic, brand_ids=cohort_brand_ids)
value = sov_map.get(target_brand_id)  # 对请求返回的每个 brand 各取一次
```

响应字段：

| 字段 | 值 |
| --- | --- |
| `numerator` | `str(该品牌提及回答数)`；无观测时 `"0"` |
| `denominator` | `str(全品牌提及回答数之和)`；无观测时 `"0"` |
| `metric_value` | `str(rate)` 或 `null` |
| `platform_code` | `null` |
| `platform_scope` | `overall` |
| `metric_code` | `share_of_voice` |
| `data_date` | `scope.run_dates[run_id]` |
| `is_comparable` | **不返回**（仅 comprehensive_rank 使用） |
| `metric_value` 精度 | **直接 `str(compute_share_of_voice(...)[brand])`**，6 位小数（`_RATE_QUANT=0.000001`），**禁止二次 quantize** |
| `average_mention_rank` 精度 | 同理 6 位（`_SCORE_QUANT=0.000001`），直接 `str(...)` |

说明：实时路径**显式回填 num/den**，即使历史快照是 null。这使后续若有客户端做诊断或二次聚合具备可加总事实，但不把 num/den 写回 DB。

### 9.3 average_mention_rank

```python
rank = compute_average_mention_rank(organic, brand_id=target_brand_id)
```

| 字段 | 值 |
| --- | --- |
| `numerator` | `null`（平均秩不是简单比率；不伪造） |
| `denominator` | `null` 或观测次数（若纯函数可暴露 observation_count 则填观测数，否则 null） |
| `metric_value` | 平均秩字符串或 `null` |
| 其余 | 同 §9.2 的 scope 字段 |

禁止对平均秩做跨平台 `sum/sum` 或简单平均平台快照。

### 9.4 完整率

`completeness_rate`（不读 metric 快照）：

- 在当页已加载的 task/Answer 事实内计算：  
  `所选平台 success 且正文非空的 Answer 对应 task 数 / 所选平台未删除 task 数`（分母为 0 时 `"0"`）。
- 若实现为控制成本仅基于已加载 Answer 侧近似，必须在测试中固定一种策略并写死期望。
- 不得用实时 SOV 值冒充完整率；不得回查 `MetricSnapshot.completeness_rate`。

## 10. 空值与可比性

| 情况 | `metric_value` | 是否保留点 |
| --- | --- | --- |
| organic 池为空（无有效自然回答） | `null` | **是**（scope 内 run 仍占时间点） |
| SOV 全品牌提及总量为 0 | `null` | 是 |
| 平均排名无观测 | `null` | 是 |
| 请求 `platform_codes` 仅部分平台有有效 Answer | 按实际并集计算 | 是 |
| 有合法计算结果 | 正常值 | 是 |

本路径**不返回** `is_comparable`（见 §2.1）。  
空值只通过 `metric_value: null`（及 num/den 为 `"0"` 或 `null`）表达。

禁止：

- 回读或回退 `MetricSnapshot` 的 SOV / 平均排名值；
- 用平台 SOV 平均值冒充 overall；
- 删除空值时间点造成“曲线假连续”。

## 11. 响应契约

成功：`code=0`，`data` 保持现有分页 envelope：

```json
{
  "items": [
    {
      "run_id": 50,
      "platform_code": null,
      "brand_id": 1,
      "metric_code": "share_of_voice",
      "numerator": "4",
      "denominator": "20",
      "metric_value": "0.2000",
        "prompt_set_version": "setup-xxx",
      "snapshot_at": "2026-07-30T12:54:26",
      "completeness_rate": "1.0000",
      "platform_scope": "overall",
      "data_date": "2026-07-30"
    }
  ],
  "total": 1,
  "page": 1,
  "page_size": 200,
  "data_scope": { "...": "resolve_history_scope 原样" }
}
```

错误码：

| code | 场景 |
| --- | --- |
| `40061` | overall + `platform_code` |
| `40062` | `brand_id` + `brand_ids` |
| `40063` | 品牌不属于项目 |
| `40064` | **不再**用于 SOV/平均排名的 overall；其它仍不支持 overall 的指标保留 |
| `40065` | `platform_code` + `platform_codes` |
| `422` | 非法 `platform_scope` 等 |

## 12. 与其它路径的关系

```text
build_project_trends
├─ brand_comprehensive_rank → 预计算 / 多平台实时（现有）
├─ share_of_voice | average_mention_rank + overall → 本 spec 实时
├─ 其它 + overall → 快照 GROUP BY 聚合（现有）
└─ per_platform → 快照直读（现有）
```

与 `trends-prompt-realtime`：

| 主题 | 触发 | 计算池 |
| --- | --- | --- |
| 本 spec | 标量 + overall | 全 Prompt，按平台集合过滤 |
| prompt 实时 | 传 `prompt_ids` | 再按 Prompt 过滤 |

若两参数组合（未来）：先 Prompt 过滤再 overall 并集；共享 `load_trend_answer_inputs_by_run`。  
**本 spec 落地时若 `prompt_ids` 尚未存在，忽略该组合。**

## 13. 性能与容量

| 项 | 策略 |
| --- | --- |
| 候选分页 | 先分页 `(run_id,brand_id)`，再只加载当页 run 的 Answer |
| 查询次数 | O(1) 量级主查询 + select-in；非 O(runs) |
| 内存 | 仅当页 run；单 run 多平台 Answer 全量进内存可接受 |
| CPU | 每 run 一次纯函数；SOV 为 O(answers × brands) |
| 超时风险 | 极大 page_size + 超多平台时升高；沿用现有 page_size≤200 |

一年按日一点、page_size=200 时，最坏约 200 run × 当页 Answer，需在测试中用量级 fixture 验证可接受延迟（目标：单请求 P95 与现有 comprehensive 多平台实时同级，不设新 SLA 硬编码）。

## 14. 测试要求

### 14.1 API / 服务测试

1. `share_of_voice` + `overall` 不再 `40064`，返回 `platform_scope=overall` 且 `platform_code=null`。
2. 两平台 SOV：整体值等于**合并 Answer 池**上 `compute_share_of_voice`，**不等于**两平台快照 SOV 平均。
3. `platform_codes` 子集过滤改变分母/分子，结果随集合变化。
4. `platform_codes` 顺序不影响结果。
5. 无 `brand_id`：目标品牌；`brand_ids`：多品牌点且 SOV 分母仍为全 cohort。
6. scope 内 run 在所选平台无有效 organic Answer：仍出点，`metric_value=null`；**不含** `is_comparable`。
7. 部分平台缺 Answer：值按实际并集；不引入 `is_comparable`。
8. 分析从未写过 SOV 快照、但 scope 含该 run 且有 Answer：仍出点（证明不依赖 metric 快照）。
9. 删除/不存在 metric 快照行不影响 overall SOV 结果（只读 Answer 断言）。
10. `average_mention_rank` + `overall` 同构覆盖（合并池重算，非平均）。
11. `per_platform` + SOV 仍走现网快照路径，不受本改动回归。
12. overall + `platform_code` 仍 `40061`。
13. 批量加载：每个请求加载器调用次数为 1（或固定上限），非 per-run。
14. 只读：路径前后 `MetricSnapshot` 行数与内容不变。
15. 响应字段对齐普通 overall 比率点（含 num/den），**不得**出现 `is_comparable`。

### 14.2 非目标验证

- `brand_top1_mention_rate` overall 仍走快照加权，不被误切实时。
- 未知 `metric_code` overall 仍空列表或既有行为，不误报 SOV 专用错误。

## 15. 实现落点（指导，非代码）

| 模块 | 变更 |
| --- | --- |
| `services/dashboard.py` | 分流；候选归并；响应组装；从 `_OVERALL_UNSUPPORTED_METRICS` 移除二者在 overall 实时路径上的拦截（保留对其它错误路径的明确处理） |
| 新建或抽到 `services/trend_realtime.py`（可选） | `load_trend_answer_inputs_by_run` + `recompute_overall_scalar_trend_page`，避免 `dashboard.py` 继续膨胀 |
| `analysis/brands.py` / metrics | 只复用，不改公式 |
| `api/dashboard.py` | 原则上无契约参数变更 |
| 测试 | `test_dashboard_api.py` 新增 overall SOV/平均排名用例 |
| 文档 | 功能分支 `docs/change-notes/...`；总 API 文档集成阶段同步：删除“SOV/平均排名 overall 恒 40064”表述，改为“overall 实时重算” |

## 16. 风险与已确认决策

| 风险 | 处理 |
| --- | --- |
| 历史 run 无 Answer 或 Answer 已删 | 仍出点，`metric_value=null`；不读、不回退 metric 快照 |
| 与报告/竞品 SOV 分母口径 | **对齐 `_collect_brand_ids`**：分母含 organic 中被提及的全部品牌，与竞品分析/快照一致；候选品牌集变更会导致历史 SOV 分母随数据漂移（属预期，change-note 明示） |
| `average_mention_rank` 是否要 num/den | 默认都不填；若纯函数可返回观测数再补 denominator |
| 与「仅快照 trends」时间轴可能不完全一致 | 本路径以 history scope run 为准，可包含从未写过 SOV 快照的日期点；change-note 明示 |
| 排名来源 | molizhishu run **必须**用 `collection_source=scope.collection_source` 调 `_answer_input_from_row`，否则静默退回本地 `first_position` 排名（与 provider `effective_rank` 分叉） |

**已确认决策（评审）：**

1. SOV 分母品牌集合：**对齐分析链路 `_collect_brand_ids`**（target+competitor 为种子，并纳入 organic 中被提及的全部品牌），与竞品分析/快照一致；请求 `brand_id(s)` 与 cohort 取并集后传入。
2. **不依赖** `geo_metric_snapshot` 定候选或取值；以 history scope 的 run + Answer（及任务/品牌/排名关联）计算。
3. `is_comparable`：**不返回**（仅综合排名使用，见 §2.1）。
4. `metric_value` 精度：直接 `str(纯函数返回值)`（6 位），禁止二次 quantize。

### 16.1 本路径用什么算（替代 metric 快照）

| 用途 | 数据来源 |
| --- | --- |
| 选哪些天/哪些 run | `resolve_history_scope` → `MonitorRun`（同 PromptSet、同 collection_source、按日去重） |
| 平台过滤 | 请求 `platform_codes` → 过滤 `Answer.platform_code` |
| 是否有效回答 | `QueryTask.status=success` + 正文非空 + 未软删 |
| 自然样本池 | `QueryTask.request_json.contains_brand is False` |
| 品牌是否提及 | `AnswerBrandResult` / `build_brand_mentions` |
| 平均排名用的秩 | molizhishu：`AnswerProviderBrandRanking.effective_rank`；其它：本地相对排名 |
| SOV / 平均排名值 | `compute_share_of_voice` / `compute_average_mention_rank` |
| `data_date` / 排序时间 | `scope.run_dates`、`MonitorRun.completed_at` |
| **不使用** | `geo_metric_snapshot` 的存在性、`metric_value`、`numerator`、`denominator` |

## 17. 验收标准

1. `share_of_voice` + `platform_scope=overall` 返回 `code=0`，不再 `40064`。
2. overall SOV 与合并 Answer 池手算一致，证明不是平台 SOV 平均。
3. 无 metric 快照、仅有 Answer 的 run：只要在 history scope 内即可出点。
4. `average_mention_rank` + `overall` 同上。
5. `per_platform` 与比率类 overall 无回归。
6. 路径不写、不改 `MetricSnapshot`；响应无 `is_comparable`。
7. change-note 完整；相关 pytest 通过（`backend/.venv`）。

## 18. 推荐落地顺序

1. 抽/写批量 Answer 加载器 + 单测。  
2. 实现 `recompute_overall_scalar_trend_page`（候选=scope runs，先 SOV，再平均排名）。  
3. 接入 `build_project_trends` 分流，去掉二者 overall 的 `40064`。  
4. API 测试（含「无快照有 Answer」）与只读断言。  
5. change-note。

---

**一句话：**  
对 `share_of_voice` / `average_mention_rank` 的 `overall`，用 history scope 的 run 做时间轴，用所选平台 Answer 并集 + 现有纯函数实时重算；**不读、不写** `geo_metric_snapshot`；不返回 `is_comparable`；禁止平台 SOV 平均。

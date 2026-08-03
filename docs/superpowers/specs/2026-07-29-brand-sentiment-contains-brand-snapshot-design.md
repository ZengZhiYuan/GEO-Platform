# 品牌情感提取改用 contains_brand 冻结快照设计

## 背景

品牌情感提取当前在分析阶段读取目标品牌和启用别名，再对 `Prompt.prompt_text` 执行一次简化的子串匹配。这与项目中已经存在的 `geo_prompt.contains_brand` 服务端只读分类重复，并且两者的匹配语义不同：后者复用 `match_brand_text`，支持别名的 `contains`、`exact`、`context` 规则。

本设计将 Prompt 是否品牌导向的判断收口为 `geo_prompt.contains_brand`，并在 Run 创建时使用既有 `QueryTask.request_json.contains_brand` 冻结该判断。品牌情感提取只读取冻结值，不再重新匹配 Prompt 文本。

## 目标

- 让 `geo_prompt.contains_brand` 成为 Prompt 品牌导向分类的唯一配置事实。
- 让品牌情感提取按 Run 创建时的冻结分类决定是否进入 LLM 提取，避免品牌或别名后续变更改变历史 Run 口径。
- 维持既有趋势、词云与原始问答接口的请求和响应契约。
- 在趋势聚合中按当前目标 `brand_id` 过滤情感明细，防止异常或历史残留记录混入结果。
- 不为本次改造新增 `geo_brand_sentiment_extraction` 列或迁移。

## 非目标

- 不回填历史 `QueryTask.request_json.contains_brand` 缺失或类型不合法的数据；现有严格校验和历史修复要求保持不变。
- 不重新分析历史 Run，不重写既有 extraction 或 phrase 数据。
- 不改动前端、报告导出、接口路径、响应字段或情感短语抽取模型。
- 不将 `provider_sentiment` 或回答级品牌三分类指标接入本模块。

## 当前事实与问题

`geo_prompt.contains_brand` 是不可为空的服务端字段。普通 Prompt 的创建、更新和监测设置保存路径会按当前活动目标品牌及启用别名计算它；Run 创建时，仓储会将该值复制到每条 QueryTask 的 `request_json.contains_brand`。

但通过品牌 API 单独创建、编辑、启用、禁用或软删除目标品牌别名时，既有 Prompt 不会重新计算该字段。因此直接在分析时读取 `geo_prompt.contains_brand` 仍可能出现过期值。当前品牌情感模块又会按分析时的当前别名重新匹配，造成同一 Run 的历史范围随配置变化而漂移。

## 决策

### 1. 两级事实模型

| 层级 | 字段 | 语义 | 可变性 | 消费方 |
| --- | --- | --- | --- | --- |
| 配置层 | `geo_prompt.contains_brand` | 当前 Prompt 按当前目标品牌/别名的服务端分类 | 随配置同步更新 | Prompt 编辑、Run 创建 |
| Run 事实层 | `geo_query_task.request_json.contains_brand` | Run 创建瞬间的分类快照 | 不更新 | 分析、品牌情感提取 |

`geo_prompt.contains_brand` 解决“当前配置下是否品牌导向”；QueryTask 快照解决“本次 Run 创建时是否品牌导向”。品牌情感分析必须使用第二层，且必须严格读取布尔值，不得在缺失时回退为 Prompt 文本重匹配或默认值。

### 2. 配置层同步

新增一个由 Prompt 服务拥有的项目级刷新函数，使用统一 `match_brand_text` 内核重新计算项目下未删除 Prompt 的 `contains_brand`。它不得创建 Run、不得修改既有 QueryTask 快照、不得提交事务。

下列变化必须在同一事务内触发刷新：

- 创建目标品牌；
- 更新目标品牌的名称、类型或状态，以及删除目标品牌；
- 创建、更新、启用、禁用或删除目标品牌别名；
- 监测设置保存路径继续在生成 Prompt 时使用相同的计算语义。

竞品及其别名变化不触发刷新。没有活动目标品牌时，项目下 Prompt 的 `contains_brand` 全部为 `false`。

### 3. 情感提取范围

`agents.nodes.load_run_data` 已严格读取 QueryTask 快照并把它序列化到每个回答状态。品牌情感节点继续只接收正文非空回答，但服务层的准入条件改为：

```python
if item["contains_brand"] is not True:
    # extraction=skipped；不发起 LLM 请求
```

该条件为 `false` 时写入 `skipped`，错误原因使用稳定代码 `query_task_contains_brand_false`。Prompt 仍会被读取，以向 LLM 提供 `prompt_text` 和 `prompt_type`；但不再根据它判断是否调用 LLM。

`matched_alias` 为历史审计字段。新记录不再推断或伪造命中词，统一写 `null`；已有历史记录保持原值。Agent 提示词中移除 `matched_alias` 输入，仍保留目标品牌、启用别名、Prompt 与回答正文，确保短语语义不变。

### 4. 趋势隔离

趋势、词云和短语下钻在查询 extraction / phrase 明细时都必须过滤当前活动目标 `brand_id`。这与表中已有 `brand_id` 的建模一致，避免同一项目中遗留或异常写入的其他品牌记录参与当前目标品牌结果。

没有活动目标品牌时，查询返回空 `items` 和正常 `data_scope`，而不是回退到全项目的品牌情感记录。

## 数据流

```text
目标品牌 / 启用别名变更
  -> 刷新 geo_prompt.contains_brand
  -> 创建 Run
  -> 将字段冻结为 QueryTask.request_json.contains_brand
  -> load_run_data 严格读取快照
  -> 品牌情感提取只按快照决定 LLM 准入
  -> extraction / phrase 按 brand_id 落库
  -> 趋势、词云、下钻按当前 target brand_id 查询
```

## geo_brand_sentiment_extraction 表评估

本次不需要修改表结构。

- `answer_id + brand_id` 的唯一约束可以保证同一回答对同一品牌只有一份当前提取结果。
- `project_id`、`run_id`、`prompt_id`、`platform_code` 和 `brand_id` 已能支撑 Run、平台、Prompt 和品牌维度的聚合与追溯。
- Run 级 `contains_brand` 快照已经在 QueryTask JSON 中存在；再复制一份到 extraction 会制造冗余和更新风险。
- `matched_alias` 保留以兼容历史审计，但不再作为新口径的数据来源。

若未来真实数据量证明“项目 + Run + 品牌”筛选成为热点，再以慢查询证据决定是否增加组合索引；本次不凭假设新增索引或 Alembic migration。

## 错误处理与兼容性

- QueryTask 快照缺失、不是对象或 `contains_brand` 不是严格 `bool` 时，沿用现有 `read_contains_brand_snapshot` 抛错；不得静默跳过或文本回退。
- `contains_brand=false` 是正常业务跳过，不是提取失败，也不改变主 Run 的 `analysis_status`。
- LLM 调用、证据校验、短语去重、重跑清理和指标快照计算保持既有行为。
- 接口路径、筛选参数、响应字段和普通 envelope 均不变，因此无需修改总 API 文档；功能分支须新增 change-note 说明口径变化。

## 验收标准

1. 目标品牌或目标别名的任意有效变更会刷新该项目既有 Prompt 的 `contains_brand`；竞品变更不会刷新。
2. Run 创建后改变品牌/别名或 Prompt 当前分类，不会改变该 Run 品牌情感提取的准入结果。
3. `contains_brand=false` 的成功非空回答不调用情感 LLM，且写入 `skipped` 与 `query_task_contains_brand_false`。
4. `contains_brand=true` 的回答即使当前别名已禁用，仍按该 Run 快照进入提取。
5. 任何缺失或不合法快照继续在分析入口失败，不发生重匹配回退。
6. 趋势、词云和短语下钻不会纳入非当前目标 `brand_id` 的记录。
7. `geo_brand_sentiment_extraction` 无新增列、约束、索引或 Alembic migration。


# 骨架组合程序提取与结构化合成 SPEC

> 日期：2026-08-13
>
> 状态：已实施
>
> API 前缀：`/api/geo-generate`
>
> 实施计划：[PLAN.md](./PLAN.md)
>
> 关联文档：
>
> - [信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)
> - [骨架 Agent 输出 Markdown SPEC](../2026-08-10-骨架Agent输出Markdown/SPEC.md)
> - [骨架分析逐任务化与同步初始化 SPEC](../2026-08-13-骨架分析逐任务化与同步初始化/SPEC.md)
> - [生成文章工作台数据库设计说明书](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)
> - [生成文章工作台 API 接口文档](../API接口文档.md)

## 1. 文档目标

替换 Stage C 组合分析的内部算法与产出契约。一次「信源 × 文章类型」组合产出两类结果：

1. `guide_json`：结构化骨架与骨架填充建议。
2. `guide_markdown`：完整写作指导 Markdown 纯文本。

目标流程：

```text
按规则从 combo URL 快照中最多选出 N 条
  → 抓取入选 URL 正文
  → 根据上下文预算淘汰低优先级 URL（兜底）
  → LLM 第一次输出 guide_json
  → LLM 第二次基于原始输入 + guide_json 输出 guide_markdown
  → 短事务持久化 guide_json / guide_markdown / 最终参与 LLM 的 URL 集合
```

不改变 Stage A/B、父 run、`geo_skeleton_task` 认领、lease 与 finalize 机制。

## 2. 背景结论

当前 fetch 的 `text` 无法稳定做程序化章节提取：正文抽取质量不稳定，部分站点容易抽到侧栏或导航内容。因此本方案放弃程序化抽标题树、共识节与 ReAct 按 URL 工具调用，改为「引用加权选 URL + 抓正文 + LLM 结构化归纳」。

## 3. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | `guide_json` 与 `guide_markdown` 分两次 LLM 调用产出；正常路径共 2 次请求 |
| D2 | `guide_json` 是结构化骨架和填充建议；`guide_markdown` 是完整写作指导，不由 JSON 确定性渲染 |
| D3 | JSON 阶段使用 JSON object 模式，提示词内嵌 JSON Schema，服务端用 Pydantic 做最终校验 |
| D4 | JSON parse / schema validation 失败时，走带错误原因的修正重试；不做内容类业务校验 |
| D5 | Markdown 阶段直接返回纯文本，不包 JSON，不返回 `applied_tactics`，不做结构化解析 |
| D6 | Markdown 阶段不做内容类业务校验；仅做非空、可存储等技术校验 |
| D7 | 不校验「保证排名提升」、`schema.org`、因果承诺等内容；这些内容不触发失败或修正重试 |
| D8 | combo 内先按快照选出最多 N 条 URL；N 来自配置 `GEO_GENERATE_SKELETON_SELECT_K`（默认 30） |
| D9 | 入选 URL 先抓取；抓取成功后如上下文超预算，从低优先级尾部淘汰 URL，直到 JSON 与 Markdown 两阶段可使用同一最终 URL 集 |
| D10 | 因上下文预算被淘汰的 URL 不算抓取失败，不新增分析排除计数字段 |
| D11 | 被淘汰但抓取成功的 URL 保持 fetch 成功事实；最终参与 LLM 的 URL id 集合单独持久化 |
| D12 | 禁止 ReAct，禁止按 URL 调 LLM；1M 上下文下 JSON 阶段预期一次完成，不设计正常路径 map/reduce |
| D13 | 失败日志保持现有全量失败日志策略，不为本功能单独脱敏或裁剪 |
| D14 | 新增 geo-generate 统一 LLM transport retry helper；`GEO_GENERATE_LLM_MAX_ATTEMPTS` 默认 3；退避基准固定 2 秒，不新增 delay 配置 |

## 4. 范围

纳入：

- 快照选择最多 N 条 URL。
- 抓取入选 URL 正文。
- 抓取后按上下文预算淘汰低优先级 URL。
- 两阶段 LLM：先 `guide_json`，后纯文本 `guide_markdown`。
- `guide_json` Pydantic schema、JSON Schema prompt、JSON 修正重试。
- geo-generate 统一 LLM transport retry helper 与调用方迁移。
- 生成 Prompt 改为消费 `guide_json` + `guide_markdown`。
- `GEO_GENERATE_SKELETON_SELECT_K`、`GEO_GENERATE_LLM_MAX_ATTEMPTS` 进配置说明。

不纳入：

- 改 Stage A/B。
- 改父 run / task 调度模型。
- 站点级正文解析器。
- 内容类承诺、`schema.org`、因果话术的机器审核。
- Markdown 结构化 wrapper。
- map/reduce 正常路径。
- 前端改造。
- 失败补跑 API。

## 5. URL 选择

N = 本 run 冻结的 `params.select_k`，来自 `GEO_GENERATE_SKELETON_SELECT_K`，默认 30。候选为该 combo 分类成功的 URL。不足 N 则全取。

选择只基于快照字段，不抓取、不调 LLM。排序后取前 N，不以引用覆盖率提前停。

| 次序 | 键 |
| --- | --- |
| 1 | `citation_count` 降序 |
| 2 | `len(ai_platform_counts)` 降序 |
| 3 | 有非空 `quoted_texts` 优先 |
| 4 | `quoted_texts` 条数降序 |
| 5 | `quoted_texts` 去空白总字符数降序 |
| 6 | `normalized_url` 升序；无该字段时用 `url` |

标题近重复在入选时跳过，避免 N 条里塞满同一稿。归一化规则：`casefold()` 后去掉空白、常见标点和括号；归一化后相同或互为包含视为近重复。第一遍保留排序更高者；若跳过后不足 N，再按原排序回填（已按用户拍板细化）：与已入选归一化相同者排除，仅包含变体可补入，直至补足 N 或候选耗尽。

未入选 URL：`fetch_status` 保持 `not_attempted`。

## 6. 抓取与正文

只抓取 §5 入选 URL。httpx 优先，失败时才 Playwright。抓取在数据库事务外执行。

抓取目标是尽量获得正文文本，不再按「像不像攻略」「标题数量」「H2 命中率」淘汰 URL。正文抽取候选可包括：

- JSON-LD `articleBody`。
- `article` / `main` / `[role=main]` / 站点主内容容器。
- Trafilatura markdown。
- Trafilatura 纯文本。

候选选择可用 `quoted_texts` 命中加权、侧栏词降权、文本长度轻微加权。全部候选为空时，该 URL 抓取失败；否则得到一份正文文本。

禁止把 HTML 或正文作为业务数据持久化。失败日志策略见 §12。

## 7. 上下文预算与 URL 淘汰

抓取成功后，以实际 prompt 组装结果计算上下文预算。JSON 阶段与 Markdown 阶段必须使用同一套最终 URL 集合。

若两阶段 prompt 都能放下全部抓取成功 URL，则不淘汰。

若超预算，则从已抓取成功 URL 的低优先级尾部开始淘汰，直到两阶段 prompt 都能放下。淘汰顺序复用 §5 的选择排序反序。淘汰是兜底机制，不新增数据库字段，不新增分析排除计数。

被淘汰 URL 的语义：

- 抓取台账仍记录抓取成功事实。
- 不进入最终 LLM 输入。
- 不进入最终 `llm_input_url_ids`。
- 不影响 combo 成功判定。

至少 1 条 URL 进入最终 LLM 输入才调用 LLM。0 条可用 URL 时，combo `skipped`，原因 `all_urls_fetch_failed` 或等价原因。

## 8. LLM 调用

### 8.1 统一 transport retry

`geo_generate/core` 增加统一 LLM transport retry helper，供生成域内 LLM 调用复用。

配置：

| 配置 | 默认 | 说明 |
| --- | ---: | --- |
| `GEO_GENERATE_LLM_MAX_ATTEMPTS` | 3 | 每个 LLM 阶段最多实际请求次数 |

不新增 `GEO_GENERATE_LLM_RETRY_DELAY_SECONDS` 配置项。重试基础等待秒数固定为 2，指数退避：第二次请求前等待 2 秒，第三次请求前等待 4 秒。

transport retry 只处理现有 `GenerateLlmError.retryable=True` 的错误，例如 timeout、connection、429、5xx。4xx、空响应等非 retryable 错误不做 transport retry。

文章生成、优化 reason、骨架分类等既有重复 retry 逻辑后续迁移到同一 helper；业务修正逻辑仍由各调用方控制。

### 8.2 JSON 阶段

输入：

- 文章类型先验。
- 最终 URL 集合的 title / URL / `citation_count` / `ai_platform_counts` / `quoted_texts`。
- 最终 URL 集合的正文文本。
- 原始组合上下文。
- 完整 JSON Schema。

调用要求：

- 使用 JSON object 模式。
- `temperature=0`。
- 无工具。
- 提示词明确只返回一个 JSON object。
- 服务端用 Pydantic 做最终结构校验。

失败处理：

- JSON parse 失败或 Pydantic schema validation 失败，进入带错误原因的修正重试。
- 修正 prompt 带原始输入、目标 JSON Schema、错误摘要。
- 不需要带上一轮完整错误输出。
- transport retry 与结构修正重试共享本阶段实际请求预算。
- 本阶段默认最多 3 次实际请求。

### 8.3 Markdown 阶段

输入：

- 原始组合上下文。
- 最终 URL 集合及正文。
- 已通过校验的 `guide_json`。

输出：

- 纯 Markdown 文本。
- 不包 JSON。
- 不返回 `applied_tactics`。
- 不做结构化解析。

校验：

- strip 后非空。
- 可持久化。
- 不做内容类业务校验。

失败处理：

- 空文本、调用异常、可存储性异常可按本阶段预算重试。
- 文本内容本身不触发失败。
- 本阶段默认最多 3 次实际请求。

### 8.4 请求数量

正常路径：

- JSON 阶段 1 次。
- Markdown 阶段 1 次。
- 共 2 次实际请求。

最坏路径：

- JSON 阶段最多 3 次实际请求。
- Markdown 阶段最多 3 次实际请求。
- 共 6 次实际请求。

## 9. `guide_json` Schema

> 替代说明（2026-08-17）：新合成已升级为 `schema_version=2`，正式契约见
> [骨架 JSON 结构精简 SPEC](../2026-08-17-骨架JSON结构精简/SPEC.md)。
> 本节保留为历史 v1 契约，文章生成仅为兼容历史数据继续读取。

当前没有需要兼容的外部旧消费者。`guide_json` 采用新的正式 `schema_version=1` 契约。

### 9.1 顶层

| 路径 | 类型 | 约束 |
| --- | --- | --- |
| `schema_version` | int | 必须为 `1` |
| `title_pattern` | object | 标题模式 |
| `sections` | array | 至少 1 条 |
| `overall_fill_guidance` | array[string] | 全文填充建议，至少 1 条 |
| `source_observations` | array[string] | 从样本中归纳的观察，至少 1 条 |

### 9.2 `title_pattern`

| 路径 | 类型 | 约束 |
| --- | --- | --- |
| `template` | string | 非空 |
| `examples` | array[string] | 1–8 条，每条非空 |
| `notes` | string | 非空 |

### 9.3 `sections[]`

| 路径 | 类型 | 约束 |
| --- | --- | --- |
| `order` | int | 从 1 开始连续递增 |
| `role` | enum | 见 §10 |
| `heading_pattern` | string | 非空 |
| `purpose` | string | 该节写作目的，非空 |
| `fill.information_types` | array[string] | 至少 1 条；写信息类型，不写事实断言 |
| `fill.sentence_patterns` | array[string] | 至少 1 条；写句式建议 |
| `fill.evidence_usage` | array[string] | 至少 1 条；写如何使用样本证据 |
| `citation_hotspot.is_hotspot` | bool | 是否为引用热点 |
| `citation_hotspot.evidence` | string | 观察句，非空 |
| `dropped_from_prior` | bool | 是否来自对类型先验的删除或替换，默认 false |

服务端结构校验只检查 JSON 可解析、字段类型、必填字段、枚举值、数量边界、`order` 连续性。不校验内容承诺、`schema.org`、因果话术。

## 10. 类型先验与 section role

`role` 闭合枚举：

`hook` / `steps` / `cautions` / `faq` / `definition` / `opinion` / `criteria` / `list_item_pattern` / `closing` / `comparison` / `review_dims` / `news_lead` / `notice` / `specs` / `case_story`

| code | 先验 `role` |
| --- | --- |
| `form_howto` | `hook`, `steps`, `cautions`, `faq` |
| `form_explainer` | `definition`, `opinion`, `cautions`, `faq` |
| `form_ranked_list` | `criteria`, `list_item_pattern`, `closing` |
| `form_roundup` | `hook`, `list_item_pattern`, `closing` |
| `form_compare` | `hook`, `comparison`, `cautions` |
| `form_review` | `hook`, `review_dims`, `closing` |
| `form_faq` | `faq` |
| `form_news` | `news_lead`, `opinion`, `closing` |
| `form_notice` | `notice`, `cautions` |
| `form_product_spec` | `hook`, `specs`, `faq` |
| `form_case` | `case_story`, `closing` |
| `form_opinion` | `opinion`, `cautions`, `closing` |

## 11. 持久化

组合成功时持久化：

- `guide_json`：完整结构化 JSON。
- `guide_markdown`：Markdown 纯文本。
- `llm_input_url_ids`：最终实际参与 JSON 与 Markdown 两阶段 LLM 输入的 URL id 集合。

历史 guide 若没有 `guide_json`，对新生成链路不可用。新生成链路必须同时存在非空 `guide_json` 与非空 `guide_markdown`。

未入选 URL 不 attempted。入选但抓取失败的 URL 记录抓取失败事实。入选、抓取成功但因上下文预算淘汰的 URL 记录抓取成功事实，但不进入最终 `llm_input_url_ids`。

## 12. 失败日志

保持现有全量 LLM 失败日志策略，不为该功能单独脱敏或裁剪。

风险说明：

- 失败日志可能包含网页正文。
- 失败日志可能包含原始样本输入。
- 失败日志可能包含模型输出。
- 本功能不新增专用日志字段、不新增专用裁剪逻辑。
- 数据暴露面依赖现有 `llm_failure_log` 访问控制、保留策略和运维边界。

若后续要降低风险，应作为统一 LLM 失败日志治理处理，而不是在本功能中建立平行策略。

## 13. 终态与错误语义

| 场景 | 组合终态 | 原因 |
| --- | --- | --- |
| 0 条 URL 抓取成功或预算淘汰后 0 条可用 | `skipped` | `all_urls_fetch_failed` 或等价原因 |
| JSON 阶段超过请求预算仍无法通过结构校验 | `skipped` | `invalid_output` |
| Markdown 阶段超过请求预算仍为空或不可存储 | `skipped` | `invalid_output` |
| LLM 非 retryable 调用错误 | `failed` 或现有等价失败态 | 保留现有错误处理语义 |
| 部分 URL 抓取失败但至少 1 条进入最终 LLM 输入，且两阶段产出成功 | `succeeded` | 部分失败不阻断 |
| 部分 URL 因上下文预算淘汰但两阶段产出成功 | `succeeded` | 淘汰为预算兜底，不是失败 |

## 14. 配置

| 配置 | 默认 | 约束 | 说明 |
| --- | ---: | --- | --- |
| `GEO_GENERATE_SKELETON_SELECT_K` | 30 | `ge=1, le=200` | 每个 combo 最多入选并尝试抓取的 URL 数 |
| `GEO_GENERATE_LLM_MAX_ATTEMPTS` | 3 | `ge=1` | 每个 LLM 阶段最多实际请求次数，供生成域统一 retry helper 使用 |

`GEO_GENERATE_LLM_RETRY_DELAY_SECONDS` 不进入配置。统一 retry helper 内部固定基础等待 2 秒，并使用指数退避。

`SELECT_K` 实施要求：

1. 写在 `backend/app/core/config.py` 的 `Settings` 上，与现有 `GEO_GENERATE_SKELETON_*` 并列；非法值启动 fail-fast。
2. 写入 `.env.example` 与 README 配置表，注释说明：每个「信源 × 文章类型」最多抓这么多页；默认 30；调大费抓取和 token，调小省成本但样本更少。
3. `prepare_skeleton_run` 冻结 `params.select_k`。combo Worker 只读冻结值。运行中改环境变量不影响已创建的 run。
4. 新 run 用新值；不回写历史 run 的 `params`。

## 15. 验收

1. 同一 combo 快照下，URL 选择稳定可复现。
2. 未入选 URL 不抓取、不进 LLM。
3. 抓取成功后如上下文超预算，按低优先级尾部淘汰 URL；JSON 与 Markdown 使用同一最终 URL 集。
4. JSON 阶段使用 JSON object 模式，prompt 内含 JSON Schema，服务端 Pydantic 校验。
5. JSON 结构失败会带错误原因修正重试，并与 transport retry 共享阶段预算。
6. Markdown 阶段返回纯文本，不包 JSON，不做内容业务校验。
7. 正常路径每个 combo 两次 LLM 请求；默认最坏不超过六次实际请求。
8. `guide_json`、`guide_markdown`、最终参与 LLM 的 URL id 集合正确持久化。
9. 生成链路按 `sections` 与 `guide_markdown` 写作；无 `guide_json` 的历史行不参与新生成。
10. 全量失败日志策略保持现状。

## 16. 与逐任务化的边界

08-13 已落地的认领、lease、fencing、父计数、Playwright 进程单例、`combo_skipped` vs `combo_failed` **全部保留**（实现并入 `services/skeleton/combo_execution.py` 任务化执行器）。

本主题替换 `combo_execution` 事务外的组合执行实现（`analyze_combo` → 快照选 URL → 抓正文 → 预算淘汰 → 两阶段 synthesize），以及 guide 列与生成 Prompt。`GEO_GENERATE_SKELETON_AGENT_MAX_STEPS` 仅在不再走 ReAct 后不再被消费；`select_k` 冻结在 run 创建时（`params.select_k`），combo Worker 只读。

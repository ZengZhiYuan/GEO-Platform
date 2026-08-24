# 2026-08-24 竞争周期报告：基于监测事实的 LLM 信源优化分析设计

## 1. 背景与目标

`competitive_periodic_v2` 当前将「2 指标分析（优化哪个信源）」置于作品引用追踪之前，并从生成域报告投影读取优化问题、优先级和生成文章。产品确认后，该边界不成立：生成域不再是本报告的事实或策略来源。

本设计将报告重组为「先呈现事实、后给出分析」：

1. **第 1 章 数据概览**：监测指标、竞品与趋势等确定性监测事实；
2. **第 2 章 文章引用追踪（原第 3 章）**：已发布作品、铺设网站/渠道、AI 引用事件与引用趋势；
3. **第 3 章 指标分析（优化哪个信源，原第 2 章）**：LLM 基于第 1、2 章的冻结事实，输出总体判断、信源优先级和逐信源优化方案。

LLM 是监测域报告 Worker 的一个步骤，不依赖、不调用、不读取 `geo_generate`。它只能解释和规划，不能生成、覆盖或修改确定性指标。

## 2. 范围与非目标

### 2.1 纳入范围

- 二期周期报告模板 `competitive_periodic_v2` 的章节重排和第 3 章重构；
- 以 `TrackedWork`、`WorkCitationEvent`、`WorkCitationDaily` 和第 1 章确定性 context 作为 LLM 输入；
- 在既有 `report` 队列的 `report-worker` 内同步调用 LLM，再渲染、上传 PDF；
- 对 LLM 输入、结构化输出、模型与生成时间做报告级审计持久化；
- LLM 失败时将报告标记为 `failed`，允许按既有报告重试链路用同一份输入再次生成。

### 2.2 非目标

- 不修改 Metric Engine 的提及率、排名、情感、SOV、引用率等计算口径；
- 不由 LLM 生成任何已实现指标、历史数据或引用事实；
- 不把生成域 `OptimizationAnalysis`、`GenerateArticle` 或 `GeoReportGenerationProjection` 接入该模板；
- 不新增前端接口、前端轮询协议或新的独立 LLM Worker / 队列；
- 不自动将生成文章同步为已发布作品；已发布作品仍须以真实 URL 登记到 `geo_tracked_work`。

## 3. 现状与设计决策

### 3.1 已有运行模型

报告 API 已经采用异步模式：创建 `GeoReport(status=pending)` 后投递 `generate_report_task` 到 `report` 队列，客户端轮询报告状态。`worker-report` 是专用的后台进程，默认一个进程、一个线程，负责 Chromium PDF 渲染和 OSS 上链。

**决策 D1：保持 API 异步，LLM 在 `report-worker` 中同步等待。**

这里的「同步」只指后台 Actor 等待一次有超时的 LLM 调用；API 请求不等待。LLM 输出是 PDF 必备内容，因此不拆成另一个独立任务/状态机，避免「PDF 已生成而分析尚未到达」、报告与分析事实窗口不一致，以及双队列重试协调的问题。

### 3.2 领域边界

**决策 D2：第 3 章只读取监测域事实。**

- 作品库存、真实铺设网站和渠道分类：`geo_tracked_work` 的标题、URL、域名、信源名称、`source_type`、发布时间；
- AI 引用效果：`geo_work_citation_event` 与 `geo_work_citation_daily`，即 URL/别名与监测回答引用匹配后的事实；
- 监测基线：现有第 1 章 context 和 Metric Engine 输出。

`publication_source` 之类的生成文章候选来源不是实际发稿 URL，不能替代作品引用追踪数据。

### 3.3 LLM 客户端

**决策 D3：复用监测域 Agent LLM 客户端与失败审计。**

报告服务复用 `build_agent_llm_config` / `resolve_agent_llm_client` 和既有失败日志机制；不复制 API key、base URL 或模型配置到生成域。新增的报告专项开关、超时和有限重试配置只控制此能力，生产环境仍以 `AGENT_LLM_BASE_URL`、`AGENT_LLM_API_KEY`、`AGENT_LLM_MODEL` 的显式配置为前提。

## 4. 报告数据流与事务边界

```text
创建/订阅触发
  -> GeoReport(pending)
  -> report-worker 认领 generating
  -> 短会话：构建第 1、2 章确定性 context，提炼并持久化 LLM 输入快照
  -> 事务外：LLM 结构化调用（有超时、有限重试）
  -> 短会话：校验并持久化 LLM 输出
  -> 合并同一批 context + LLM 输出，渲染 HTML/PDF
  -> 事务外 OSS 上传/确认
  -> 短会话：GeoReport(completed)；任一步失败则 failed
```

LLM、Chromium 和 OSS 均不得位于数据库长事务内。首次调用完成后，重试 PDF 渲染或 OSS 确认必须复用已持久化的 LLM 输入/输出，不得因重试重复付费或改变建议。若 LLM 调用本身失败，报告重试只能使用原始输入快照再次调用，不能重新读取变化后的事实。

报告现有 `data_scope_snapshot` 继续只保存范围、选中 Run、完整度和订阅封面信息；不得被 LLM 输入/输出滥用。新增报告专用审计字段（具体列名以实施为准）至少包括：

- `report_llm_input_snapshot`：已脱敏、JSON 可序列化的事实输入；
- `report_llm_input_hash`、`report_llm_schema_version`：输入与结构版本；
- `report_llm_result_json`：经 Pydantic 校验后的结构化结果；
- `report_llm_model`、`report_llm_generated_at`：模型与时间。

这些字段需要 Alembic migration；它们属于 `GeoReport` 的本次报告审计信息，不建立平行的报告分析主表。

## 5. LLM 输入契约

输入是一个有版本的、只读的事实包，按项目时区格式化展示时间，但数值保留确定性计算结果。它至少包括：

- 报告元数据：`report_id`、项目、周期、时区、模板、数据完整度；
- 第 1 章：目标品牌的指标快照、上期对比、趋势、平台/竞品差异和指标缺失状态；
- 第 2 章：每个已发布信源的 `source_key`、显示名、域名、信源类型、发稿数、被引用作品数、引用次数、引用率、关联 Prompt 数、覆盖 AI 平台、引用趋势和数据范围状态；
- 可分析候选信源的稳定键列表。LLM 只能选择此列表中的 `source_key`，不得自行发明网站、渠道、平台或已发布作品；
- 数据不足、`partial`、`unavailable` 的明确标记，要求 LLM 使用保守措辞。

输入不包含完整 Prompt、原始回答正文、完整作品 URL、LLM trace、密钥、token 或生成域数据。标题、域名和聚合数值只在报告分析确有必要时提供，并遵守租户边界。

## 6. LLM 输出契约与展示

新增监测域 Pydantic 输出模型及专属提示词，例如 `report_source_optimization`。服务拒绝非 JSON、未知字段、候选外 `source_key`、重复信源、超长文本或无效枚举。

```json
{
  "overall_analysis": "基于输入事实的总体分析文字",
  "priority_rows": [
    {
      "source_key": "candidate-from-input",
      "priority": "P0",
      "core_problem": "基于事实的核心问题",
      "expected_platforms": ["platform-code-from-input"],
      "expected_metric": "建议目标，不是已实现指标"
    }
  ],
  "source_strategies": [
    {
      "source_key": "candidate-from-input",
      "source_problem": "信源问题",
      "how_to_optimize": "怎么优化",
      "article_plan": ["建议发布的文章主题/类型"],
      "expected_platforms": ["platform-code-from-input"],
      "expected_metric": "建议目标，不是预测事实"
    }
  ]
}
```

输出规则：

- 优先级仅允许 `P0`、`P1`、`P2`，按 P0 → P2 展示；同一 `source_key` 至多一行、一个策略卡；
- 总体分析、核心问题和策略文字必须引用输入中的事实，不得将缺失值当作零；
- 「预期上升的平台」只能是输入中已有的 AI 平台；
- 「预期指标」是 LLM 建议目标，模板显式标为「建议目标」，不得命名为当前指标、不得写入 Metric Engine、不得作为绩效事实参与排序；
- 不允许输出无法从输入定位的精确历史数值或百分比；如建议包含数值目标，须明确是目标值并与当前事实分行展示；
- 对 `partial` / `unavailable` 数据，LLM 必须披露范围限制而非下确定性结论。

第 3 章页面结构为：总体分析段 → 3.1 本期优化优先级表 → 3.2 逐信源优化方案卡。优先级表固定展示「优先级、信源、类型、当前引用、核心问题、预期拉动平台、建议目标」；策略卡固定展示「信源问题、怎么优化、发什么文章、预期上升的平台、建议目标」。其中信源、类型和当前引用由确定性 context 渲染，LLM 只提供分析与建议字段。

## 7. 失败、重试与完整度

**决策 D4：第 3 章 LLM 是本模板的必备内容。**

- Agent LLM 未配置、超时、网络/服务端失败、JSON 校验失败或候选引用越界：报告进入 `failed`，记录脱敏错误摘要和既有 LLM 失败审计；不输出伪造的第 3 章；
- 报告重试沿用 `GeoReport` 的 `failed -> generating` 认领协议。若已有有效 LLM 结果，只重试渲染/OSS；若无结果，只按持久化输入快照再发起有限次数的 LLM 调用；
- `partial` 的作品引用事实不是 LLM 失败：报告可继续生成，但第 2、3 章均展示范围限制，LLM 使用审慎结论；
- 没有有效作品时，第 2 章保持「未登记作品」；第 3 章不调用 LLM，显示「缺少已发布作品引用事实，无法形成信源优化分析」，报告仍完成；
- 不改变已有 API 的 `pending/generating/completed/failed` 语义，前端继续轮询同一报告 ID。

### 7.1 决策 D5：废止分析阶段旧洞察任务

运行分析阶段不再承担「优化哪个信源」的解释与建议职责，以下旧 LLM 任务及其消费路径一并废止：

- `classify_recommendation`：逐回答的推荐意图判断；
- `assess_risk`：按平台生成风险等级；
- `generate_insights`：按平台写入总结、问题和建议；
- 只为上述洞察组装数据的瞬态 `calculate_metrics` 路径。

新的运行分析链路仅保留：运行级信源类型分类 → 事实归一化和上下文加载 → 品牌情感短语提取 → 状态及审计持久化。`classify_domain_source_types` 和 `extract_brand_sentiment_phrases` 仍是独立且有效的 LLM 能力；Metric Engine 的提及率、排名、情感、SOV、引用率及其他确定性结果不受影响，也不改由 LLM 计算。

报告第 3 章的信源优化将由 `report-worker` 在报告生成阶段，基于已冻结的第 1、2 章监测事实调用报告专用 LLM 完成，不能回退或复用上述运行分析阶段任务。

**兼容与保留策略：**不执行删除数据或表结构的 migration。历史 `geo_platform_insight` 与三类旧 `geo_agent_execution` 记录继续保留在数据库中供审计，但新运行不再写入；`GET /runs/{run_id}/analysis` 保留 `improvement_json`、`summary_json` 字段并返回 `null`，`GET /runs/{run_id}/agent-executions` 过滤三类旧任务，报告 context 与模板也不再读取或展示历史洞察内容。

## 8. 代码、迁移与文档影响

| 位置 | 变更职责 |
| --- | --- |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 先构建第 1、2 章事实，接入经审计的 LLM 分析结果，移除生成域投影 context |
| `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py` | 复用既有作品/引用聚合，补足报告 LLM 所需的稳定信源候选与事实包，不平行计算 |
| `backend/app/geo_monitoring/reports/report_source_optimization.py`（新增） | 输入快照构建、提示词变量、结构化结果校验、结果合并；不负责 PDF 渲染 |
| `backend/app/geo_monitoring/agents/schemas.py`、`agents/prompts.py` | 注册报告专用结构化 Schema 和抗幻觉提示词 |
| `backend/app/geo_monitoring/reports/storage.py` | 在 `process_report_generation` 中编排「冻结事实 → LLM → 渲染」；复用结果的重试逻辑 |
| `backend/app/geo_monitoring/reports/storage.py::GeoReport` 与 Alembic | 增加报告 LLM 审计字段和迁移 |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 调整为 1 数据概览 → 2 文章引用追踪 → 3 指标分析，渲染总体、优先级表和策略卡 |
| `backend/app/geo_monitoring/reports/competitive_periodic_sources.py` | 删除本模板对 `GeoReportGenerationProjection` / 生成域优化快照的读取；若该文件无其他职责则删除 |
| `backend/app/geo_generate/services/report_projection.py`、`generation_report_projection.py` | 不再是本模板的依赖；是否整体删除须在确认没有其他消费者后另行决策，避免越界清理 |
| `backend/app/geo_monitoring/agents/graph.py`、`agents/nodes.py` | 删除运行分析阶段的推荐、风险、平台洞察节点及 `PlatformInsight` 写入，保留信源分类、事实归一化、品牌情感和运行审计 |
| `backend/app/geo_monitoring/agents/schemas.py`、`agents/prompts.py` | 删除三类废止任务的 Schema 和提示词；报告专用 Schema 另按本设计新增 |
| `backend/app/geo_monitoring/services/observation_readers.py`、报告 context/模板 | 不再读取、透传或渲染历史 `PlatformInsight`；确定性 KPI 与既有兜底建议保持不变 |
| `backend/app/geo_monitoring/api/analysis.py` | 分析指标接口保留空兼容字段；Agent 执行审计列表过滤三类废止任务 |
| 数据库迁移 | 本次旧洞察任务下线不删表、不删历史数据，因此不新增 destructive migration |
| `docs/change-notes/` | 新增监测侧 change-note，记录模板数据来源、报告失败语义、配置和验证；功能分支不改总 API/原型文档 |

## 9. 验收与测试

- Red-Green：先为「生成域投影不再影响模板」「LLM 成功结果按固定位置渲染」「候选外信源/平台被拒绝」「LLM 失败报告为 failed」「重试复用同一输入/结果」写失败测试；
- 作品事实：空作品、未引用、`partial`、`unavailable`、多渠道、多平台、同渠道多作品与趋势异常均覆盖；
- LLM：Fake Agent LLM 返回结构化 fixture；断言发送给模型的输入不含完整 Prompt、回答正文、URL、token 或生成域字段；
- 分析链路：断言新运行不调用 `classify_recommendation`、`assess_risk`、`generate_insights`，且不写入 `PlatformInsight`；信源类型分类和品牌情感的成功、降级与 fencing 语义持续覆盖；
- 兼容：为历史 `PlatformInsight` 与历史三类 AgentExecution 种子断言分析接口、执行审计列表和报告均不展示其内容，兼容字段为 `null`；
- 报告生命周期：API 仍立即返回 `pending`；Worker 内完成 LLM 后再渲染；LLM、PDF、OSS 分别失败时短事务和状态可恢复；
- 可视化：用既有二期报告种子生成 HTML/PDF，确认章节顺序、表格列、策略卡和「建议目标」标记符合确认稿；
- 回归：运行竞争周期报告、作品引用追踪、报告 storage/actor 和 Agent LLM 客户端的相关专项测试；执行 Alembic `heads` 与 `upgrade head --sql`；最后 `git diff --check`。

## 10. 发布与运维

- 无新外部服务；继续使用 `worker-report` 消费 `report` 队列，保持单线程 Chromium 约束；吞吐不足时增加进程数/副本，而非提高线程数；
- 周期订阅批次只负责建档和投递。单报告 Actor 在后台调用 LLM，API 与 Scheduler 不等待；
- `APP_ENV=prod` 下，启用该模板前必须验证 Agent LLM 配置、超时、失败日志和报告 Worker 的网络可达性；
- 监控 LLM 调用耗时、失败类型、报告 `failed` 比例与同一输入哈希的重试次数；日志只记录报告 ID、模型名、schema 版本、耗时和脱敏错误，不能记录完整输入或输出正文。

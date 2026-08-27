# 竞争周期报告 LLM 信源优化分析（数据来源收口 + 章节重排）

## 变更摘要

`competitive_periodic_v2` 周期报告（PDF）的第 3 章「指标分析（优化哪个信源）」
改为由 `report-worker` 在报告生成阶段调用 Agent LLM，基于**监测域确定性事实**
生成总体分析、优先级表和逐信源优化方案。章节顺序固定为：

1. 数据概览（确定性指标，不变）；
2. 文章引用追踪（GEO 作品，原第 3 章前移）；
3. 指标分析（优化哪个信源，原第 2 章重构）。

**提示词模板对齐（2026-08-26）：** `report_source_optimization` 升级至
`1.1.0`，将模型输出明确约束为当前第 3 章的「总体分析 → 3.1 本期优化优先级
→ 3.2 逐信源优化方案」展示语义：优先级行对应核心问题、预期拉动平台、建议目标；
方案卡对应信源问题、怎么优化、发什么文章、预期上升的平台、建议目标。逐信源
`article_plan` 限定为 1～3 条可执行且互异的文章方向；不改变 JSON Schema、事实
快照、校验边界、API 或数据库结构。

报告不再读取生成域 `GeoReportGenerationProjection` / 生成域优化快照；不再依赖
`geo_generate`、`OptimizationAnalysis`、`GenerateArticle`。生成域投影表与服务
保留，仅移除本模板对它的读取。

**消费者调查（2026-08-24）：** 投影服务的剩余生产代码消费者仅为生成域写入端
`backend/app/geo_generate/services/report_projection.py` 与监测域服务/模型本身
（`generation_report_projection.py`、`models.py`），以及两者的服务测试与
`test_competitive_periodic_sources.py` 中的负向断言（写入投影验证报告不再读取它）。
报告模板的读取依赖已完全移除（`competitive_periodic_sources.py` 已删除）。
因此投影表与服务**不能删除**，保留决策成立。

> **废止（2026-08-24，`geo_monitoring_0050`）：** 上述“保留决策”仅反映
> `geo_monitoring_0049` 实施时的消费者调查，现已被 0050 废止。随后确认投影表
> 没有任何读取消费者，生成域写入端也已随模型、服务与回填脚本一并删除；0050
> 删除 `geo_report_generation_projection`，并兼容清理历史行动项表残留。当前事实与
> 升级影响见 [报告投影与历史行动项表清理](report-projection-retirement.md)。

## 数据来源边界

LLM 输入只来自监测域：

- 第 1 章确定性指标（KPI、环比、趋势、平台、竞品、数据完整度）；
- `geo_tracked_work`（标题、域名、信源名称、信源类型、发布时间）；
- `geo_work_citation_event` 与 `geo_work_citation_daily` 的确定性聚合
  （`geo_work_citation_daily` 由既有投影聚合链路提供口径）。

`source_key` 固定为 `TrackedWork.normalized_domain`；展示名/类型/引用计数均为
SQL/Python 确定性计算。LLM 不得生成、覆盖或篡改任何 KPI、引用事实或历史数值。

## API 契约

- 创建/订阅触发语义不变：只创建 `GeoReport(status=pending)` 并投递既有
  `generate_report_task`；API 立即返回 `pending`，HTTP 请求内不调用 LLM。
- 不新增队列、Actor、前端轮询状态、外部服务或前端页面改动。
- 报告详情 payload 不新增字段：`report_llm_input_snapshot` /
  `report_llm_result_json` 等审计正文只存库，不进普通 API 响应。
- `pending / generating / completed / failed` 状态语义不变，前端继续轮询同一报告 ID。

## 数据库审计（迁移 geo_monitoring_0049）

`geo_report` 新增六列（仅新增列，无数据删除、无表操作）：

| 列 | 说明 |
| --- | --- |
| `report_llm_input_snapshot` | 已脱敏、JSON 可序列化的事实输入（不含完整 Prompt、回答正文、完整作品 URL、密钥/token） |
| `report_llm_input_hash` | 输入快照规范 JSON SHA256（重试复用判据） |
| `report_llm_schema_version` | 事实包/输出 Schema 版本 |
| `report_llm_result_json` | 经 Pydantic 校验后的结构化结果 |
| `report_llm_model` | 调用模型 |
| `report_llm_generated_at` | 生成时间（时区感知） |

迁移文件：`backend/alembic/versions/20260824_0049-geo_monitoring_0049_report_llm_source_optimization.py`
（`revision=geo_monitoring_0049`，`down_revision=geo_monitoring_0048`）。

## 失败与重试语义

- LLM 输入先冻结落库；数据库事务外调用既有 Agent LLM 客户端；校验成功后
  持久化结构化结果，再进行 HTML/PDF 渲染与 OSS 上传/确认。
- PDF 渲染或 OSS 重试复用已保存的输入与结果，**不重复调用 LLM**；
  LLM 失败后的报告重试只用原始输入快照再次请求，不重新读取可变事实。
- Agent LLM 未配置、报告 LLM 开关关闭（存在候选信源时）、超时、传输失败、
  解析失败或候选越界（候选外信源/平台、重复信源、未知字段、非法优先级）：
  报告进入既有 `failed` 状态，不交付缺失第 3 章的 PDF。
- 没有可分析的已发布信源：不调用 LLM，报告正常完成，第 3 章显示
  「缺少已发布作品引用事实，无法形成信源优化分析」。
- 失败审计复用 `geo_llm_call_log`：新增来源 `geo_monitoring.report`，
  操作 `report_source_optimization`，biz_type=`geo_report`；日志只记录报告 ID、
  模型名、schema 版本、耗时与脱敏错误。

## 配置

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED` | `true` | 报告 LLM 开关；有候选信源时关闭会导致报告失败 |
| `REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS` | `90` | 本次调用超时（正整数） |
| `REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS` | `2` | 本次调用有限重试（1..5） |

provider / base URL / 模型 / 密钥仍只来自 `AGENT_LLM_*`；报告专用配置只覆盖
本次调用的超时与重试次数。生产启用前需确认 `AGENT_LLM_*` 显式配置、报告专用
开关、超时/重试、`geo_llm_call_log` 与 `worker-report` 网络可达。

## 章节与展示

- 第 2 章：2.1 作品引用概览 / 2.2 发布来源统计（按 `normalized_domain` 聚合，
  `partial`/`unavailable` 引用计数显示 `—` 而非 0）/ 2.3 作品引用明细 /
  2.4 有效引用样例 / 2.5 作品引用总结与行动建议。
- 第 3 章：总体分析段 → 3.1 本期优化优先级表（优先级、信源、类型、当前引用、
  核心问题、预期拉动平台、建议目标）→ 3.2 逐信源优化方案卡（信源问题、怎么优化、
  发什么文章、预期上升的平台、建议目标）。
- 信源、类型、当前引用只取事实快照；LLM 只提供分析与建议字段；
  「预期指标」统一标注「建议目标」，不显示为当前 KPI。
- 页脚来源改为「监测数据大盘、作品引用追踪、报告 LLM 信源优化分析」。

## 原型与前端影响

页面覆盖不变（报告中心查看 PDF/HTML 预览）；仓库不改前端。监测侧总 API 文档与
原型映射总文档本次未修改（功能分支不直接改总文档）。

## 实现位置

- 报告 LLM 服务：`backend/app/geo_monitoring/reports/report_source_optimization.py`（新增）
- 结构化 Schema：`backend/app/geo_monitoring/agents/schemas.py`（`report_source_optimization`）
- Prompt：`backend/app/geo_monitoring/agents/prompts.py`
- 失败来源：`backend/app/core/llm_failure_log.py`（`geo_monitoring.report`）
- Worker 编排：`backend/app/geo_monitoring/reports/storage.py`
  （`_ensure_competitive_report_llm_result`）
- 作品引用事实：`backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py`
- context：`backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- 模板：`backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- 已删除：`backend/app/geo_monitoring/reports/competitive_periodic_sources.py`
  （唯一职责是读取生成域投影）
- 配置：`backend/app/core/config.py`、`.env.example`

## 验证

```powershell
backend\.venv\Scripts\python.exe -m pytest -q --basetemp .pytest-tmp\report-llm-source-optimization `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_api.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py `
  backend\tests\geo_monitoring\reports\test_report_source_optimization.py `
  backend\tests\geo_monitoring\reports\test_report_model_migration.py `
  backend\tests\geo_monitoring\reports\test_report_generation_oss.py `
  backend\tests\geo_monitoring\reports\test_api.py `
  backend\tests\geo_monitoring\agents\test_llm.py `
  backend\tests\geo_monitoring\agents\test_prompts.py `
  backend\tests\geo_monitoring\test_llm_call_log.py `
  backend\tests\test_config.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

## 生命周期 / 部署影响

- 无新外部服务；继续使用 `worker-report` 消费 `report` 队列（单线程 Chromium 约束不变）。
- `worker-report` 现在会在报告生成阶段同步等待一次有超时的 Agent LLM 调用；
  周期订阅批次只负责建档和投递，API 与 Scheduler 不等待。
- 监控项：LLM 调用耗时、失败类型、报告 `failed` 比例与同一输入哈希的重试次数；
  日志只记录报告 ID、模型名、schema 版本、耗时和脱敏错误。

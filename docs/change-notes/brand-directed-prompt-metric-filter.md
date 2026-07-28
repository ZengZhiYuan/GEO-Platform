# 品牌导向 Prompt 自然指标过滤：contains_brand 收口为只读分类并双样本池分母

**分支：** `test`

**关联 spec：** `docs/superpowers/specs/2026-07-27-brand-directed-prompt-metric-filter-design.md`

**关联历史 change-note：** `competitor-analysis-average-rank-scope-and-trend-removal.md`、`global-brand-comprehensive-ranking-trends.md`、`brand-comprehensive-rank-platform-scope.md`、`conversation-questions-export-format.md`

## 背景

`Prompt.contains_brand` 原本由前端在创建/更新时显式传入，语义为「Prompt 文本中是否包含目标品牌标准名的子串」，**大小写敏感**。该口径存在两个问题：

1. **前端误填与口径漂移**：客户端可以传任意 `contains_brand`，且只匹配标准品牌名，遗漏启用别名（`enabled=true`、`is_deleted=false`）。
2. **品牌导向问题污染自然指标分母**：在显式包含品牌名的 Prompt 下采集的回答（`contains_brand=true`）本应只用于评估「给定品牌名后的引用率、推荐率」，但旧实现把它们与自然问题（不含品牌名）混在一起计算自然品牌可见度、TopN、平均排名、SOV、`brand_score` 与综合排名，导致自然提及分布被人为抬高。

本次变更把 `contains_brand` **收口为后端只读分类**：在 Prompt 创建/更新与监测设置保存时由服务端基于共享 `match_brand_text` 内核（标准品牌名 + 启用别名）计算并冻结，并在 Run 扇出 QueryTask 时把该标记快照进 `request_json.contains_brand`，作为分析期不可变事实。

分析侧引入**双样本池**：

- **自然样本池**（`metric_scope=organic_brand`）：`contains_brand is False` 的有效回答；驱动可见度、TopN、排名、SOV、品牌得分、综合排名等「自然提及」类指标。
- **全量有效回答**：引用率、信源覆盖、情感、推荐率等指标仍基于全量有效回答（`contains_brand` 不影响是否计入）。

## 发布信息

| 项 | 值 |
| --- | --- |
| 发布日期 | `2026-07-27` |
| 计算口径版本 | `calculation_version=2`（Task 3 起从 `1` 升到 `2`，常量 `analysis/scopes.py::CALCULATION_VERSION`） |
| 自然指标作用域 | `metric_scope=organic_brand`（常量 `analysis/scopes.py::BRAND_METRIC_SCOPE`） |
| 全量有效回答作用域 | `metric_scope=all_valid`（常量 `analysis/scopes.py::ALL_VALID_METRIC_SCOPE`） |
| 数据库 migration | **无**（无新增表、字段、索引；仅复用既有 `geo_prompt.contains_brand`、`geo_query_task.request_json`、`geo_metric_snapshot.metric_json`） |
| 新增请求开关 | **无**（未新增 `brand_metric_eligible` 或任何请求参数；调用方不能切换作用域，作用域由后端按指标类型自动选择） |

## 行为变化（本分支）

### 一、`contains_brand` 收口为后端只读分类

`backend/app/geo_monitoring/services/prompts.py` / `monitor_setup.py`：

- 新增 `_compute_contains_brand(prompt_text, target_brand, enabled_aliases)`，复用 `match_brand_text`（与 `brand_matcher` 同一匹配内核），覆盖标准品牌名 + 当前 `enabled=true`、`is_deleted=false` 别名。
- `PromptCreate` / `PromptUpdate` / `MonitorSetupQuestionInput` **不再接受 `contains_brand` 入参**（已从 Schema 移除）；后端在创建/更新时按最终 `prompt_text` 重新计算并写库。
- 即使本次未修改 `prompt_text`（例如只改了 `enabled` 或 `sort_order`），更新时也以最终文本重算，保证服务端事实一致。
- 无目标品牌时 `contains_brand=false`（与「无目标品牌即不可命中」判定一致）。
- `PromptOut.contains_brand` **保留**，作为只读出参字段透出服务端事实。

监测设置 `GET/PUT /projects/{id}/monitor-setup` 的 `ai_questions[]` **新增只读出参 `contains_brand`**（来源于已落库 `Prompt.contains_brand`），便于前端在配置页直接展示分类标签，无需再次调用 Prompt 详情。

### 二、Run 扇出冻结 `request_json.contains_brand`

`backend/app/geo_monitoring/repositories/runs.py::build_query_tasks()`：

- 扇出 QueryTask 时把 `Prompt.contains_brand` 冻结写入 `request_json["contains_brand"]`，作为分析期严格只读快照。
- Worker 不再读取 `Prompt` 表的实时值，分析侧严格读取 `QueryTask.request_json.contains_brand`，避免运行期品牌别名增删导致口径漂移。

### 三、分析侧严格读取 + 双样本池

`backend/app/geo_monitoring/analysis/scopes.py`：

- `read_contains_brand_snapshot(request_json)` 使用 `type(value) is bool` **严格校验**：`request_json` 非 dict、缺字段、或值非严格 bool（`None`/`0`/`1`/`"false"`/`"true"` 等）一律抛 `ValueError`，**不悄悄归一化**。错误信息提示「需要历史修复」，但不会输出完整 `request_json` 避免泄露其它字段。
- `filter_organic_brand_answers(answers)` = `filter_valid_answers(answers)` 后再保留 `contains_brand is False`（严格身份比较），作为自然样本池。
- `metric_snapshot_json(value, metric_scope, counts)` 在快照 `metric_json` 上统一注入 `calculation_version`、`metric_scope` 与三个样本池计数：
  - `valid_answer_count`：全量有效回答；
  - `brand_metric_answer_count`：自然样本池大小（自然指标分母）；
  - `excluded_brand_answer_count`：被排除（品牌导向）回答数。
- 三者满足不变式 `valid_answer_count == brand_metric_answer_count + excluded_brand_answer_count`。

### 四、品牌导向问题自然指标返回 `null`

`backend/app/geo_monitoring/services/conversations.py` / `dashboard.py` / `competitor_analysis.py`：

- 问题级（`contains_brand=true`）的 `visibility_rate`、`top1_rate`、`top3_rate`、`top10_rate`、`share_of_voice`、`brand_score`、`average_rank` 等自然指标统一返回 `null`（前端按 `contains_brand` 标记展示「品牌导向问题不参与自然排名」）。
- 引用率、信源覆盖、情感率、推荐率等仍按全量有效回答计算，不受 `contains_brand` 影响。

### 五、Provider 原始排名保持全量（诊断口径）

`backend/app/geo_monitoring/services/provider_brand_analysis.py`：

- `GET /provider-brand-rankings` 与 `GET /provider-brand-rankings/trends` 显式传入 `ProviderAnswerScope.ALL_VALID`，`contains_brand` 快照**不影响是否计入**，仍展示 provider 侧全部有效观测。
- 业务综合排名（竞品分析全品牌榜、Dashboard 业务排名趋势、`brand_comprehensive_rank` 快照）显式传入 `ProviderAnswerScope.ORGANIC_BRAND`，等价于在 `request_json["contains_brand"] == False` 上加 SQL 过滤。
- 任一 Run 若存在 `missing_snapshot_count > 0`（快照缺失或非严格 bool 的 QueryTask），业务综合排名路径抛 `BusinessException`，强制先执行历史修复。

### 不变项

- 接口路径、HTTP 方法、统一响应结构 `{ code, message, data }`、错误码集合均不变。
- `/api/geo-monitoring` 与兼容前缀 `/api/v1/geo-monitoring` 复用同一 router 与 service，行为一致。
- 引用率、信源覆盖、情感、推荐率等指标仍基于全量有效回答，**未变更口径**。
- 报告 9 模块渲染顺序、`md`/`html`/`pdf` 三格式共用 `ReportDocument` 的契约不变；仅在自然样本池为空时省略对应品牌排名模块。

## 接口影响

### 监测设置 `GET/PUT /projects/{project_id}/monitor-setup`

- `ai_questions[]` **新增只读出参 `contains_brand`**（boolean）：来源于已落库 `Prompt.contains_brand`，前端可直接展示「是否包含品牌」标签。
- `PUT` 入参不接受 `contains_brand`；保存时后端按最终 `prompt_text` 自动计算并落库。

### Prompt 创建/更新 `POST /prompt-sets/{id}/prompts`、`PUT /prompts/{id}`

- **入参表移除 `contains_brand`**（`PromptCreate` / `PromptUpdate` 不再含该字段，传入会被 Pydantic 默认行为忽略或拒绝）。
- **出参 `PromptOut.contains_brand` 保留**（boolean，只读），透出服务端计算结果。

### Run 分析 `GET /runs/{run_id}/analysis`

- `platforms[]` **新增** `brand_metric_answer_count`（integer/null）与 `excluded_brand_answer_count`（integer/null），暴露该平台自然样本池与被排除回答数；未完成分析时为 `null`。
- 与 `valid_answer_count` 共同满足 `valid = brand_metric + excluded`。

### Dashboard / Overview

- `GET /projects/{id}/dashboard` 的 `summary` 与 `platforms[].analysis` 新增 `brand_metric_answer_count` / `excluded_brand_answer_count`。
- `GET /projects/{id}/dashboard/overview` 的 `kpis` 新增两计数。
- 无运行/未分析时两计数为 `null`；恒等式 `valid_answer_count = brand_metric_answer_count + excluded_brand_answer_count` 在有分析数据时成立。

### 对话列表/详情/导出

- `GET /conversation-questions` 的 `items[]` 新增 `contains_brand`（boolean，问题级标志，来自 Run 快照聚合并校验跨平台一致性）。
- `GET /conversation-questions/{prompt_id}/answers` 的 `data.contains_brand` 同上。
- `GET /conversation-questions/export`（csv / xlsx）新增「是否包含品牌」列（取值「是」/「否」）。
- **null 语义**：`contains_brand=true` 的问题行，`visibility_rate`/`top1_rate`/`top3_rate`/`top10_rate`/`share_of_voice`/`brand_score`/`average_rank` 等自然指标单元格为 `null`（csv/xlsx 留空），引用率/情感/推荐率等仍正常输出。

### 趋势、竞品分析、综合排名

- `GET /trends`：**只比较相同 PromptSet、相同 `calculation_version` 与相同 `metric_scope` 的快照**。`calculation_version=1`（历史）与 `calculation_version=2`（本变更后）**不混合比较**；前端应在 `is_comparable=false` 时提示「计算口径变更，不可比」。
- `GET /competitor-analysis`：业务榜单与综合排名均基于自然样本池（`metric_scope=organic_brand`）；`boards.*[]` 与 `global_rank_competitiveness` 的分母为 `brand_metric_answer_count`，不再是全量有效回答。
- `brand_comprehensive_rank` 快照口径：`metric_json.calculation_version=2`、`metric_json.metric_scope=organic_brand`。

### Provider 原始接口（不变）

- `GET /provider-brand-rankings` 与 `GET /provider-brand-rankings/trends` 仍为**全量原始数据**（`ProviderAnswerScope.ALL_VALID`），`contains_brand` 快照不影响是否计入；**不代表自然品牌指标**，仅供 provider 原始排名诊断与未知品牌追溯。

### 报告

- 报告 9 模块在自然样本池为空（`brand_metric_answer_count=0`）时省略对应品牌排名/得分模块，不输出空壳、不调用 LLM 编造指标；引用源、情感等基于全量有效回答的模块仍正常渲染。
- 报告简介中标注「自然品牌样本 N 条 · 排除品牌导向回答 M 条」（`brand_metric_answer_count` / `excluded_brand_answer_count`）。
- 接口路径、入参（`formats`）、出参（`ReportOut` 列表）、错误码不变。

## 调用方影响

- **前端**：
  - 监测设置页与 Prompt 编辑表单移除 `contains_brand` 输入控件，改为只读展示后端计算结果。
  - 对话列表/详情/导出按 `contains_brand` 标记展示「品牌导向问题」标签，并在 `contains_brand=true` 时将自然指标单元格展示为「—」或「N/A」。
  - Dashboard/Overview/Run analysis 新增两个分母计数展示（如「自然样本 N · 排除 M」），帮助用户理解指标分母。
- **趋势/对比页**：跨 `calculation_version` 的对比点会标记 `is_comparable=false`，前端应展示不可比提示。
- **后端**：无其他服务读取 `Prompt.contains_brand` 入参；分析侧统一通过 `read_contains_brand_snapshot` 读取快照。

## 测试

- `analysis/test_scopes.py`：严格 bool 校验、双样本池过滤、`metric_snapshot_json` 注入三件套。
- `analysis/test_metrics.py`：自然样本池口径指标计算。
- `test_dashboard_api.py`：两计数恒等式、品牌导向问题自然指标 null、综合排名快照 `metric_scope=organic_brand`。
- `test_competitor_analysis_api.py`：业务榜单分母为 `brand_metric_answer_count`。
- `services/test_prompts.py` / `test_monitor_setup.py`：`contains_brand` 收口为只读、更新时重算、监测设置出参。
- `test_brand_directed_prompt_scope_audit.py`：审计脚本只读无副作用。
- 覆盖 Prompt 入参移除、双样本池、严格快照读取、null 语义、跨版本不可比。

## 历史数据与不可混合比较

- **历史数据不能与版本 2 混合比较**：`calculation_version=1` 的历史快照分母为全量有效回答，`calculation_version=2` 的快照分母为自然样本池，**跨版本趋势对比无意义**，前端应在 `is_comparable=false` 时阻断或提示。
- 历史数据可能存在 `request_json.contains_brand` 缺失或非严格 bool 脏值；分析侧遇到这类数据会抛错（业务综合排名路径）或返回空（自然样本池为空），需要先运行 §9.5 dry-run 审计。
- dry-run 审计工具 `backend/scripts/audit_brand_directed_prompt_scope.py`（详见 `docs/采集任务生命周期说明.md` §9.5）只读输出每 Prompt 的 old/new 值、受影响 run_ids 与快照统计；**实际 apply 需基于 dry-run JSON 单独确认与执行**，不在本工具范围。

## 跨分支待办（集成分支已同步）

本 change-note 在 `test` 集成分支已同步至：

- `docs/API接口文档.md`：§2.7 PromptOut、§8.1 监测设置出参、§9.8/§9.9 Prompt CRUD、§14.2 Run analysis、§15.1/§15.2 Dashboard、§15.3 趋势跨版本说明、§16.1/§16.2/§16.4 对话列表/详情/导出、§18.1/§18.2/§18.3 竞品与 Provider 排名、§19.1 报告。
- `docs/采集任务生命周期说明.md`：§1.3 扇出冻结、分析阶段严格读取与双样本池、§9.5 dry-run 审计。
- `docs/change-notes/_integration-log.md`：已追加集成记录。

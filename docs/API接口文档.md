# AI 应用监测 API 接口文档

> 文档依据当前后端源码整理（`backend/app/api/router.py`、`backend/app/main.py`、`backend/app/geo_monitoring/api/`）。  
> 更新日期：2026-08-10
> 在线 OpenAPI：`http://127.0.0.1:8000/docs`
> 原型页面按钮与调用顺序见：`docs/原型功能_API映射整合精简版.md`

---

## 目录

- [1. 通用说明](#1-通用说明)
- [2. 公共数据模型](#2-公共数据模型)
- [3. 探针接口](#3-探针接口)
- [4. 监测项目](#4-监测项目)
- [5. 品牌与别名](#5-品牌与别名)
- [6. 核心词](#6-核心词)
- [7. Prompt 词库](#7-prompt-词库)
- [8. 监测设置](#8-监测设置)
- [9. 提示词集与提示词](#9-提示词集与提示词)
- [10. AI 平台](#10-ai-平台)
- [11. 监测运行与任务](#11-监测运行与任务)
- [12. 调度](#12-调度)
- [13. 采集答案](#13-采集答案)
- [14. 分析与 Agent 审计](#14-分析与-agent-审计)
- [15. 看板与趋势](#15-看板与趋势)
- [16. AI 对话记录](#16-ai-对话记录)
- [17. 信源引用分析](#17-信源引用分析)
- [18. 竞品分析](#18-竞品分析)
- [19. 报告](#19-报告)
- [20. 品牌情绪分析](#20-品牌情绪分析)
- [21. 作品引用追踪](#21-作品引用追踪)
- [附录 A：错误码](#附录-a错误码)
- [附录 B：状态枚举](#附录-b状态枚举)

---

## 1. 通用说明

### 1.1 服务地址与路径前缀

| 项目 | 值 |
| --- | --- |
| 默认 Base URL | `http://127.0.0.1:8000` |
| 全局 API 前缀 | `/api` |
| 监测业务主前缀 | `/api/geo-monitoring` |
| 兼容前缀 | `/api/v1/geo-monitoring`（与主前缀挂载同一组接口） |

下文路径均以 **主前缀** `/api/geo-monitoring` 为例；全局探针使用 `/api`。

### 1.2 请求头

| 请求头 | 必填 | 说明 |
| --- | --- | --- |
| `Content-Type` | Body 为 JSON 时必填 | 建议 `application/json` |
| `Accept` | 否 | 建议 `application/json` |
| `X-Request-ID` | 否 | 自定义请求追踪 ID |
| `Authorization` | `API_AUTH_ENABLED=true` 时必填 | `Bearer <api_token>`；token 与租户映射见 `API_AUTH_TOKEN_MAP_JSON` / `API_AUTH_BEARER_TOKENS` |

响应头：

| 响应头 | 说明 |
| --- | --- |
| `X-Request-ID` | 本次请求 ID |
| `X-Response-Time-Ms` | 服务端处理耗时（毫秒） |

**鉴权说明：**

- 开发/测试默认 `API_AUTH_ENABLED=false`，业务接口可不携带 `Authorization`。
- 生产环境（`APP_ENV=prod`）自 2026-08-03 起**不再强制** `API_AUTH_ENABLED=true` 或 token 必填（配置校验放宽，鉴权由外部网关等层承接时保持默认关闭）；启用鉴权后未携带或 token 无效返回 HTTP `401`。
- 启用鉴权后，项目、品牌、Prompt 集、Run、报告等数据按 token 绑定的 `tenant_id` 隔离；跨租户访问统一返回「不存在」类业务错误（`40400`），避免泄露资源归属。
- 模力指数 provider 回调仍使用独立的 `X-Callback-Token`（或 query `token`），**不得**与普通业务 Bearer 混用；回调路由不校验 `Authorization`。
- `GET /api/geo-monitoring/health`、`GET /api/geo-monitoring/ready` 以及全局 `/api/health`、`/api/ready` 探针无需鉴权。

**当前实现状态：** 以上规则已在 O7 落地；内网开发可关闭鉴权；生产默认仍建议开启，2026-08-03 起不再强制（鉴权可交由外部网关等层承接）。

### 1.3 统一 JSON 响应

**普通接口：**

```json
{
  "code": 0,
  "message": "success",
  "data": {}
}
```

**分页接口：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [],
    "total": 0,
    "page": 1,
    "page_size": 10
  }
}
```

**失败响应（业务异常，HTTP 通常为 200）：**

```json
{
  "code": 40400,
  "message": "监测项目不存在",
  "data": null
}
```

**参数校验失败（HTTP 200，`code=422`）：**

```json
{
  "code": 422,
  "message": "参数校验失败",
  "data": []
}
```

### 1.4 分页 Query 通用约定

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码，≥ 1 |
| `page_size` | integer | 各接口不同 | 每页条数，见各接口说明 |

---

### 1.5 线上版本整改状态说明

本接口文档描述当前代码实现，同时标注线上整改目标。线上优化任务以 `docs/superpowers/plans/2026-06-30-production-readiness-remediation.md` 为准。

| 领域 | 当前实现 | 线上整改目标 |
| --- | --- | --- |
| 业务鉴权 | `API_AUTH_ENABLED` 默认 false；启用后 Bearer token + 租户隔离 | 生产 `APP_ENV=prod` 不再强制开启鉴权并配置 token（2026-08-03 起校验放宽，鉴权由外部网关等层承接时保持默认关闭；O7 已实现） |
| 模力指数真实采集 | Adapter、ProviderBatch、回调、轮询兜底与 Run 创建前 adapter/credential 校验已实现；是否可真实调用取决于 `.env` 的 `MOLIZHISHU_ENABLED`、token 和平台启用状态 | O4：保留 mock 回归，新增需人工确认费用风险的真实 smoke |
| Agent LLM | 分析链路使用 `AGENT_LLM_*` 创建真实 LLM client；`APP_ENV=prod` 缺少 base_url / api_key / model 时配置加载 fail-fast | 生产不得回退测试 URL/key/model；非生产仍建议显式配置以避免分析失败 |
| AI 生成辅助 | 品牌词/问题优先调用 Agent LLM，失败时可规则兜底；竞品仅调用 Agent LLM，不再规则兜底；问题生成按 `groups` 分组返回，返回候选且不直接落库 | 竞品 LLM 不可用时返回错误，前端提示用户稍后重试；品牌词/问题仍展示生成来源并要求用户确认后保存；前台 AI 生成用 `AI_GENERATION_MAX_ATTEMPTS` 控制快速失败 |
| 高频评价标签 | 支持 `cluster_method=rule` / `llm` / `auto`，使用 Agent LLM 或规则聚类，并带 run 级缓存 | LLM 不可用时 `auto` 回退规则；接口仍返回确定结构 |
| 测试与 mock | pytest 使用 SQLite、Stub broker、respx mock、Fake Agent LLM，不访问真实平台 | O4/O10：保留 mock 回归，新增需人工确认费用风险的真实 smoke |
| 镜像与手工脚本 | Dockerfile 复制 `backend` 时遵循 `.dockerignore`，已排除 `backend/tests`、`backend/scripts`、`backend/app/test`、`docs`、`data` 与 `.env` | 继续保持生产镜像不包含测试、manual 脚本和任何硬编码凭证 |

---

## 2. 公共数据模型

以下模型在多个接口中复用，字段说明集中于此，各接口章节引用模型名称。

### 2.1 ProjectOut（项目）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 项目 ID |
| `project_name` | string | 项目名称 |
| `industry` | string | 行业 |
| `description` | string/null | 描述 |
| `timezone` | string | 时区，如 `Asia/Shanghai` |
| `status` | string | 项目状态，见[附录 B](#附录-b状态枚举) |
| `official_domain` | string/null | 官方域名 |
| `report_title` | string/null | 报告标题 |
| `report_subtitle` | string/null | 报告副标题 |
| `default_platform_codes` | string[] | 项目默认监测平台编码列表 |
| `monitoring_paused` | boolean | 是否暂停监测（不影响历史数据，仅阻止调度与新运行） |
| `created_at` | string (ISO8601) | 创建时间 |
| `updated_at` | string (ISO8601) | 更新时间 |

### 2.2 BrandOut（品牌）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 品牌 ID |
| `project_id` | integer | 所属项目 ID |
| `brand_name` | string | 品牌名称 |
| `brand_type` | string | `target` / `competitor` / `candidate` |
| `official_domain` | string/null | 官方域名 |
| `description` | string/null | 描述 |
| `status` | string | `active` / `disabled` |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.3 BrandAliasOut（品牌别名）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 别名 ID |
| `brand_id` | integer | 所属品牌 ID |
| `alias_name` | string | 别名文本 |
| `match_mode` | string | `exact` / `contains` / `context` |
| `is_ambiguous` | boolean | 是否歧义别名 |
| `context_keywords` | string[] | 上下文关键词（`context` 模式使用） |
| `enabled` | boolean | 是否启用 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.4 CoreKeywordOut（核心词）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 核心词 ID |
| `project_id` | integer | 所属项目 ID |
| `keyword` | string | 核心词 |
| `description` | string/null | 说明 |
| `sort_order` | integer | 排序 |
| `enabled` | boolean | 是否启用 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.5 PromptLibraryOut（Prompt 词库模板）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 模板 ID |
| `prompt_code` | string | 模板编码，如 `LIB_RECOMMEND_001` |
| `prompt_text` | string | 模板问题文本；可包含 `{brand_name}` 占位符 |
| `prompt_type` | string | 问题类型；宋城意图清单模板使用 `brand_sentiment`、`category_recommendation` |
| `industry` | string/null | 适用行业 |
| `scene_tag` | string/null | 场景标签 |
| `default_core_keyword` | string/null | 默认核心词；宋城意图清单模板取自原始清单“核心词”列 |
| `enabled` | boolean | 是否启用 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.6 PromptSetOut（提示词集）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 提示词集 ID |
| `project_id` | integer | 所属项目 ID |
| `set_name` | string | 名称 |
| `version_no` | string | 版本号，同项目内唯一 |
| `status` | string | `active` / `archived`（`draft` 状态已随草稿流程删除，2026-08-27 起；历史草稿集在迁移 `geo_monitoring_0056` 中收缩删除） |
| `prompt_count` | integer | 提示词数量 |
| `checksum` | string/null | 激活后内容校验和 |
| `activated_at` | string/null | 激活时间 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.7 PromptOut（提示词）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 提示词 ID |
| `prompt_set_id` | integer | 所属提示词集 ID |
| `prompt_code` | string | 编码，同集内唯一 |
| `prompt_text` | string | 问题正文 |
| `prompt_type` | string | 如 `generic`、`recommendation`、`comparison`、`brand_visibility` |
| `scene_tag` | string/null | 场景标签 |
| `contains_brand` | boolean | **只读**。是否包含品牌（后端按 `prompt_text` 与目标品牌标准名 + 启用别名经共享 `match_brand_text` 内核计算，创建/更新入参不接受该字段）。Run 扇出时该值冻结进 `QueryTask.request_json.contains_brand` 作为分析期快照 |
| `core_keyword_id` | integer/null | 关联核心词 ID |
| `enabled` | boolean | 是否启用 |
| `sort_order` | integer | 排序 |
| `content_hash` | string/null | 内容哈希 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.8 AIPlatformOut（AI 平台）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 平台 ID |
| `platform_code` | string | 平台编码，如 `qwen`、`deepseek` |
| `platform_name` | string | 平台名称 |
| `adapter_type` | string | 适配器类型 |
| `base_url` | string/null | API 地址 |
| `model_name` | string/null | 模型名称 |
| `search_enabled` | boolean | 是否启用联网搜索 |
| `citation_supported` | boolean | 是否支持引用 |
| `max_concurrency` | integer | 最大并发 |
| `timeout_seconds` | integer | 超时秒数 |
| `enabled` | boolean | 是否启用 |
| `extra_config` | object | 扩展配置 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

`extra_config` 常用字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `base_platform` | string/null | 基础平台编码，如 `doubao`、`qwen`；用于平台端分组 |
| `endpoint_type` | string/null | 端类型：`web` / `app` |
| `endpoint_label` | string/null | 端侧展示名，如“网页端”“手机端” |
| `logo_url` | string/null | 平台 Logo 地址 |
| `thinking_mode` | string/null | 深度思考模式展示值 |

### 2.9 MonitorRunOut（监测运行）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 运行 ID |
| `run_no` | string | 运行编号 |
| `project_id` | integer | 项目 ID |
| `prompt_set_id` | integer | 使用的提示词集 ID |
| `prompt_set_version` | string | 提示词集版本号 |
| `trigger_type` | string | 触发类型，如 `manual`、`schedule` |
| `triggered_by` | integer/null | 触发来源 ID |
| `status` | string | 运行总状态 |
| `collection_status` | string | 采集阶段状态 |
| `analysis_status` | string | 分析阶段状态 |
| `report_status` | string | 报告阶段状态 |
| `collection_source` | string | 采集来源：`official` / `aidso` / `molizhishu` |
| `aidso_thinking_enabled_by_platform` | object | 历史 Aidso 运行各平台深度思考开关（只读兼容） |
| `provider_mode_by_platform` | object | 模力指数各平台采集模式，键为 `molizhishu_*` 平台编码，值为 `standard` / `reasoning` / `search` / `reasoning_search` |
| `provider_screenshot` | integer | 模力指数截图策略：`0` 不截 / `1` 仅成功 / `2` 全部 |
| `region_code` | string/null | 模力指数区域编码 |
| `provider_callback_url` | string/null | 模力指数回调地址 |
| `platform_codes` | string[] | 参与采集的平台 |
| `expected_query_count` | integer | 预期查询数 |
| `total_tasks` | integer | 总任务数 |
| `succeeded_tasks` | integer | 成功任务数 |
| `failed_tasks` | integer | 失败任务数 |
| `cancelled_tasks` | integer | 取消任务数 |
| `success_query_count` | integer | 成功查询数 |
| `failed_query_count` | integer | 失败查询数 |
| `valid_answer_count` | integer | 有效答案数 |
| `data_completeness_rate` | string (decimal) | 数据完整率 |
| `result_json` | object/null | 汇总结果 JSON |
| `error_message` | string/null | 错误信息 |
| `error_summary` | string/null | 错误摘要 |
| `started_at` | string/null | 开始时间 |
| `completed_at` | string/null | 完成时间 |
| `finished_at` | string/null | 结束时间 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

`aidso_thinking_enabled_by_platform` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `<platform_code>` | boolean | 动态键，平台端编码；值表示该平台端采集时是否开启 Aidso 深度思考，缺省平台按开启处理 |

`result_json` 常用字段（当前主要用于调度运行扩展信息，后续可追加兼容字段）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schedule_idempotency_key` | string | 调度触发幂等键，仅 `trigger_type=schedule` 的运行可能返回 |
| `planned_fire_time` | string (ISO8601) | 调度计划触发时间，UTC ISO8601 字符串，仅调度运行可能返回 |

运行详情在此基础上额外包含 `progress_rate`（任务进度比例，decimal 字符串）。

### 2.10 QueryTaskOut（查询任务）

> **兼容存根（2026-08 起）：** 旧查询任务模型已由 Observation 事实矩阵取代，`geo_query_task` 表已物理删除。该模型与 `GET /runs/{run_id}/query-tasks`（§11.6）仅保留作参数兼容：查询恒返回空分页，仅保留 run 存在性校验；`QueryTaskStatus` 枚举仍用于筛选参数兼容。采集任务明细请以 Observation 视角的接口（§13、§16）为准。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 任务 ID |
| `run_id` | integer | 所属运行 ID |
| `prompt_id` | integer | 提示词 ID |
| `platform_code` | string | 平台编码 |
| `idempotency_key` | string | 幂等键 |
| `status` | string | 任务状态 |
| `key_slot` | integer/null | API Key 槽位 |
| `retry_count` | integer | 重试次数 |
| `attempt_count` | integer | 已尝试次数 |
| `max_attempts` | integer | 最大尝试次数 |
| `request_json` | object/null | 请求快照 |
| `response_http_status` | integer/null | 上游 HTTP 状态 |
| `error_code` | string/null | 错误码 |
| `error_message` | string/null | 错误信息 |
| `last_error_code` | string/null | 最近一次错误码 |
| `last_error_message` | string/null | 最近一次错误信息 |
| `provider_request_id` | string/null | 上游请求 ID（模力指数通常为 subTaskId） |
| `provider_name` | string/null | 第三方采集 provider 名称（模力指数为 `molizhishu`） |
| `provider_task_id` | string/null | 模力指数主任务 `taskId` |
| `provider_subtask_id` | string/null | 模力指数子任务 `subTaskId` |
| `provider_platform_code` | string/null | 模力指数 provider 平台标识（如 `doubao`、`qianwen`） |
| `provider_mode` | string/null | 模力指数采集模式 |
| `provider_status` | string/null | 模力指数子任务最近状态 |
| `provider_error_message` | string/null | 模力指数 provider 错误信息 |
| `provider_batch_id` | integer/null | 关联 ProviderBatch ID（批量路径） |
| `latency_ms` | integer/null | 延迟毫秒 |
| `queued_at` | string/null | 入队时间 |
| `started_at` | string/null | 开始时间 |
| `completed_at` | string/null | 完成时间 |
| `finished_at` | string/null | 结束时间 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

`request_json` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `prompt_code` | string | 提示词编码 |
| `prompt_text` | string | 实际发送给平台的提示词正文 |
| `prompt_type` | string | 提示词类型 |
| `scene_tag` | string/null | 场景标签 |
| `contains_brand` | boolean | 提示词正文是否包含目标品牌 |
| `content_hash` | string/null | 提示词内容哈希 |
| `prompt_set_version` | string | 创建任务时使用的提示词集版本 |

### 2.11 AnswerRead / AnswerDetailRead（答案）

`AnswerRead` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 答案 ID（Cutover 后为 12 位 Observation ID，`100000000000..999999999999`） |
| `answer_id` | integer | 兼容字段，与 `id` 同值（Observation 12 位 ID） |
| `task_id` | integer/null | 关联任务 ID；Observation 读路径可为 `null` |
| `platform_code` | string | 平台编码 |
| `prompt_id` | integer | 提示词 ID |
| `raw_text` | string | 原始回答文本 |
| `normalized_text` | string/null | 规范化文本 |
| `model_name` | string/null | 模型名称 |
| `prompt_tokens` | integer | Prompt Token 数 |
| `completion_tokens` | integer | 完成 Token 数 |
| `total_tokens` | integer | 总 Token 数 |
| `latency_ms` | integer/null | 延迟毫秒 |
| `collected_at` | string | 采集时间 |
| `page_screenshot_url` | string/null | 对话原文截图 URL（模力指数 `data.pageScreenshot`），无则 `null` |
| `provider_sentiment` | string/null | 模力指数针对 `monitorKeywords` 返回的本品（目标品牌）情感（`data.sentiment`，仅 `positive`/`negative`/`neutral`），非无品牌指向的回答整体情感；无则 `null` |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

`AnswerDetailRead` 额外包含：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `prompt_text` | string | 关联问题文本 |
| `prompt_type` | string | 问题类型编码 |
| `prompt_type_label` | string | 意图中文展示名（由 Prompt 意图字典解析；未知 code 回退为原 `prompt_type`） |
| `core_keyword_id` | integer/null | Prompt 关联且有效的核心词 ID；来源固定为 `Prompt.core_keyword_id -> CoreKeyword.keyword`，不从问题文本或回答内容推断；Prompt 未关联核心词或核心词已软删除时为 `null` |
| `core_keyword` | string/null | 核心词文本，来源与可空规则同 `core_keyword_id` |
| `reasoning_text` | string/null | 深度思考过程展示文本；优先取 Observation 冻结的 `reasoning_content`（按展示策略截断），否则回退从 `raw_response_json` 安全提取；无则为 `null` |
| `reasoning_summary` | string/null | 推理摘要（模力指数 `data.reasoningProcess.summary`），仅 `AnswerDetailRead` 返回；可空 |
| `reasoning_content` | string/null | 完整推理内容（模力指数 `data.reasoningProcess.content`，**不截断**），仅 `AnswerDetailRead` 返回；可空 |
| `search_keywords` | string[] | 搜索关键词列表；从 `raw_response_json` 安全提取，无则为 `[]`；模力指数采集读取 `result.data.recommendedQuestions`（仅字符串或对象的 `question`/`title` 字段） |
| `raw_response_safe` | object/null | 白名单原始响应安全子集。官方/Aidso：含 `model`/`usage`/`choices.finish_reason`/`output.search_info`/Aidso 思考与搜索词等。模力指数额外含 `status`、`answerContent`（截断）、`citationList[]`（title/url/site/icon 仅字符串）、`referenceList[]`（title/url/site/summary）、`reasoningProcess.content`（截断）、`recommendedQuestions`（仅安全字符串）、`sentiment`（标量）、`pageScreenshot`、`amount`。不含 token/proxy/debug 等内部字段 |
| `citations[]` | array | 引用/参考资料列表（`citation_no`、`title`、`url`、`domain`、`source_type`、`source_type_name`、`quoted_text`、`site_name`、`icon_url`、`is_citation`）；模力指数以 `referenceList` 为基底落库，`citationList.index` 命中的行标记 `is_citation=true`，其余参考资料为 `false`；非模力指数 adapter 默认为 `true`；模力指数 `citation_no` 优先使用上游正整数 `index`，不保证连续 |
| `brand_results[]` | array | 品牌识别（`brand_id`、`brand_identity_id`、`brand_name`、`is_mentioned`、`mention_count`、`first_position`、`rank`、`sentiment`、`context_json`）；同一品牌内重叠命中按最长区间去重后计数，`matched_terms` 仍保留命中过的词。`brand_identity_id`：Provider-only 品牌返回 12 位 Identity ID（此时 `brand_id=null`），配置品牌为 `null`；模力指数 provider 品牌排名业务指标只读 canonical `ObservationBrand.rank_no`，Provider 诊断可读 `source_rank_json`，不再把本地字符位置当第三方排名 |

`brand_results[]` 额外字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_name` | string/null | 品牌展示名，取自 Run 冻结的 `RunBrandScope.display_name_snapshot`；配置品牌为目标/竞品本名，Provider-only 品牌为 provider 返回名 |
| `rank` | integer/null | 该品牌在该回答中的名次（canonical `ObservationBrand.rank_no`）；molizhishu 为 provider 有效名次 `effective_rank`，本地来源为按 `first_position` 排序的相对名次；无法计算时为 `null`。`first_position` 仍为品牌词在回答文本中首次出现的**字符位置**，语义不变 |

`raw_response_safe` 对象字段（按白名单从上游原始响应提取；无可展示字段时为 `null`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` / `model` / `object` / `provider` / `system_fingerprint` | string/null | 上游响应的安全标识类字段，存在时返回 |
| `created` | integer/null | 上游响应创建时间戳，存在时返回 |
| `usage` | object/null | Token 用量子集 |
| `choices` | array | OpenAI-compatible choices 安全子集 |
| `output` | object/null | 搜索信息安全子集 |
| `result` | object/null | Aidso 响应安全子集 |

`raw_response_safe.usage` 字段：`prompt_tokens`、`completion_tokens`、`total_tokens`。
`raw_response_safe.choices[]` 字段：`finish_reason`、`index`。
`raw_response_safe.output.search_info.search_results[]` 字段：`title`、`url`、`index`。
`raw_response_safe.result.data` 字段：`status`、`prompt`、`result[]`；其中 `result[]` 仅保留思考过程与搜索词相关键，如 `thinking`、`reasoning`、`search_word`、`search_keywords`。

### 2.12 ScheduleOut（调度）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 调度 ID |
| `project_id` | integer | 项目 ID |
| `name` | string | 调度名称，同项目内唯一 |
| `cron_expr` | string | Cron 表达式 |
| `timezone` | string | 时区 |
| `enabled` | boolean | 是否启用 |
| `misfire_policy` | string | `fire_once` / `ignore` |
| `next_run_at` | string/null | 下次执行时间 |
| `last_run_at` | string/null | 上次执行时间 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.12.1 ScheduleExecutionLogOut（调度执行日志）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 执行日志 ID |
| `schedule_id` | integer | 调度 ID |
| `project_id` | integer | 项目 ID |
| `planned_fire_time` | string | 计划触发时间 |
| `actual_fire_time` | string | 实际开始处理时间 |
| `finished_at` | string/null | 结束时间 |
| `status` | string | 执行状态：`started` / `success` / `skipped` / `failed` |
| `skip_reason` | string/null | 跳过原因，如 `running_run_exists` / `project_paused` / `project_inactive` |
| `run_id` | integer/null | 本次调度创建的 Run ID；`success` 表示 Broker 已接收 MonitorRun Actor，Actor 创建或复用 Run 后异步回填该值（回填前可短暂为 `null`） |
| `blocking_run_id` | integer/null | 导致跳过的运行中 Run ID |
| `idempotency_key` | string | 调度计划槽位幂等键 |
| `error_code` | string/null | 失败错误码 |
| `error_message` | string/null | 失败错误信息 |
| `details_json` | object | 扩展详情 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.13 ReportOut（报告元数据）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 报告 ID |
| `project_id` | integer | 项目 ID |
| `run_id` | integer/null | 运行 ID；单 Run 报告有值，周期报告（周/月/季/年）为 `null` |
| `report_type` | string | `single_run` / `weekly` / `monthly` / `quarterly` / `yearly` |
| `period_start` / `period_end` | string/null | 周期报告的左闭右开时间边界（UTC `Z` 输出）；单 Run 报告为 `null` |
| `template_code` | string | 报告模板：`structured`（一期综合监测分析）/ `competitive_periodic_v2`（二期品牌竞争分析，仅 PDF） |
| `data_completeness` | string/null | 数据完整度：`complete` / `partial` / `unavailable`（生成后落库） |
| `data_scope_snapshot` | object/null | 脱敏范围摘要：仅报告 ID/边界/完整度/选择规则与选中 `prompt_ids`，不含敏感正文；二期报告含冻结范围快照，供强制再生复用——`scope_schema_version=2` 为 Run/Prompt/平台/比较元数据冻结（`current.run_ids` / `previous.run_ids`、`prompt_ids`、`platform_codes`、`comparison` 与两期完整度）；`scope_schema_version=3`（2026-08-27 起）新增 `metric_definition_fingerprint` 与 `brand_comparison_scope`（`target` / `competitors[]` 成员各含 `brand_id`、`activation_generation`、`display_name`、`brand_role`，及整体 `fingerprint`），报告重试严格复用建档时冻结的品牌集合，不查实时配置补齐 |
| `generation_no` | integer | 同逻辑周期版本号（`project_id + report_type + period_start + period_end + format + template_code`），第一代为 1；强制再生新建版本依次递增 |
| `supersedes_report_id` | integer/null | 直接前驱版本 ID（自引用 `geo_report.id`）；第一代为 `null` |
| `is_latest` | boolean/null | 列表响应中为当前筛选结果分区内 `generation_no` 最大的未删除版本标记（按 `version_scope` 归并口径）；单项详情为 `null` |
| `oss_id` | string/null | OSS 对象 ID；新报告上传成功后填写，历史本地报告可为空 |
| `status` | string | 报告状态 |
| `format` | string | `md` / `html` / `pdf` |
| `file_name` | string | 文件名 |
| `relative_storage_path` | string/null | 历史本地相对路径；新 OSS-only 报告为 `null` |
| `file_size` | integer/null | 文件大小（字节） |
| `checksum` | string/null | 文件校验和 |
| `error_message` | string/null | 错误信息 |
| `completed_at` | string/null | 完成时间（OSS confirm 成功后才写入） |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.14 AnalysisDataScopeRead（数据范围与 Run 选择）

时间筛选下的页面级聚合接口（`dashboard/overview`、`competitor-analysis/global-rank-competitiveness`、`conversation-questions`、`source-analysis`、`runs/{run_id}/source-urls`、`source-analysis/source-urls`、`brand-sentiment/*`）在响应 `data` 中返回 `data_scope`，描述本次实际命中的 Run 集合，供前端、趋势图与导出对齐同一选 Run 范围。精简的按问题单指标接口 `GET /competitor-analysis` 不返回 `data_scope`。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `mode` | string | Run 选择模式：`single_run`（显式 `run_id`）、`latest_run`（无时间筛选取最新已分析/终态单 Run）、`daily_latest`（有时间筛选，按项目本地自然日选每日最新可用 Run）、`compatible_cohort`（时间范围以锚点 Run 选择版本兼容 cohort，不兼容 Run 排除并计入 `excluded_incompatible_run_count`，不静默混算） |
| `anchor_run_id` | integer/null | 锚点 Run ID；不可加总的 LLM/洞察字段（如大盘 `improvement_json`、风险摘要）只取该 Run，对应响应 `insight_run_id`。显式传入的 `run_id` 未就绪（未终态 / 完整性未通过）时返回 `40910` |
| `run_ids` | integer[] | 本次实际选中的 Run ID 列表（按日去重后） |
| `run_count` | integer | 选中 Run 数量 |
| `start_at` / `end_at` | datetime/null | 生效的时间筛选边界；未传时间时为 `null` |
| `timezone` | string | 项目时区，Run 业务日期按该时区本地自然日计算 |
| `prompt_set_version` | string/null | 锚定的 Prompt 集版本；趋势与列表只覆盖同版本 Run |
| `target_scope_version` / `normalization_version` / `metric_version` / `fact_schema_version` | string/int/null | 锚定的计算与事实模型版本（`fact_schema_version` 区分旧/新事实模型 Run）。**2026-08-27 起原 `brand_scope_version` 更名为 `target_scope_version`**（只随目标品牌匹配语义变化更新；竞品变化不再触发该版本更新） |
| `collection_source` | string/null | 锚定的采集来源（如 `molizhishu`） |
| `excluded_in_progress_run_count` | integer | 因运行中 / 分析未完成被排除的 Run 数 |
| `excluded_incompatible_run_count` | integer | 因版本不兼容被排除的 Run 数；2026-08-27 起仅目标品牌 / Prompt 集等版本轴不兼容才产生，**竞品变化不再产生不兼容 Run**（竞品独立代次轴，见 §8.2） |
| `excluded_integrity_failed_run_count` | integer | 因完整性门禁未通过被排除的 Run 数 |

**Run 选择口径（metric scope）：**

- 候选 Run：`analysis_status IN ('completed','partial_success')`、`is_deleted=false`、`completed_at IS NOT NULL`；同日按 `(completed_at DESC, id DESC)` 取一条，当天新 Run 缺平台数据时**不**回退旧 Run。
- 显式 `run_id`：固定单 Run，`mode=single_run`。
- 无 `run_id` 无时间：取最新 analyzed（否则终态）单 Run，`mode=latest_run`。
- 无 `run_id` 有时间：窗口内每日一条最新可用 Run，`mode=daily_latest`；该模式不再按 `Observation.collected_at` 裁剪选中 Run，而是按 Run 完成日选择。
- Run 业务日期取 `MonitorRun.completed_at` 在项目 `timezone` 下的本地自然日；指标状态随 Observation 冻结、不携带独立快照时间戳，**不得**用观测采集时间（`Observation.collected_at`）代替完成日作为 Run 业务日期。

> `/trends`、`/provider-brand-rankings/trends`、`/source-analysis/type-trends` 等历史序列接口使用 history scope：`run_id` 仅锚定 Prompt 集版本与 `collection_source`，仍返回同版本多日 daily-latest Run 序列（详见 §15.3、§17.2、§18.4）。

> 独立 analytics cache Redis 仅加速标准窗口（项目本地近 7/30 天）+ 默认参数的确定性页面查询，**不参与指标正确性**；Redis 故障时接口回源数据库，响应字段与口径不变。

---

## 3. 探针接口

### 3.1 全局健康检查

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 全局健康检查 |
| **请求方式** | `GET` |
| **接口路径** | `/api/health` |

**入参：** 无

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | 固定 `ok` |
| `app` | string | 应用名称 |
| `env` | string | 运行环境 |

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/health"
```

**响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "status": "ok",
    "app": "ai-application-monitoring",
    "env": "dev"
  }
}
```

---

### 3.2 全局就绪检查

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 全局就绪检查 |
| **请求方式** | `GET` |
| **接口路径** | `/api/ready` |

**入参：** 无

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | `ready` 或 `not_ready` |
| `database` | object | `{ "ok": bool, "target": string }` |
| `redis` | object | `{ "ok": bool, "target": string }` |

`database` / `redis` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ok` | boolean | 对应依赖探测是否成功 |
| `target` | string | 探测目标标识，数据库通常为连接目标，Redis 通常为连接地址 |

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/ready"
```

---

### 3.3 监测服务健康检查

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 监测服务健康检查 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/health` |

**入参：** 无

**出参：** 同 [3.1](#31-全局健康检查)

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/health"
```

---

### 3.4 监测服务就绪检查

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 监测服务就绪检查 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/ready` |

**入参：** 无

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | `ready` 或 `not_ready` |
| `database` | object | 数据库探测结果 |
| `redis` | object | Redis 探测结果 |
| `platform_runtime` | object | 各 AI 平台运行时脱敏诊断 |
| `platform_runtime.collection_ready` | boolean | DB 中已启用平台是否均满足运行时 adapter / 凭证；`APP_ENV=prod` 时若 molizhishu 已启用但无 adapter 注册或 key-pool Redis 不可用也会置为 `false` |
| `platform_runtime.platforms[]` | array | 每项含 `platform_code`、`db_enabled`、`runtime_configured`、`credential_count`、`adapter_registered`、`ready_for_collection` |
| `platform_runtime.molizhishu` | object | 模力指数脱敏摘要：`enabled`、`has_token`、`provider_batch_enabled`、`registered_adapter_count` |
| `platform_runtime.key_pool` | object | 凭证池诊断：`redis_expected`（`DRAMATIQ_BROKER=redis` 时为 true）、`redis_available`、`redis_error_code`（脱敏错误分类，如 `not_configured` / `connection_failed` / `auth_failed`）、`using_in_memory_fallback` |
| `nacos` | object | 仅 `NACOS_ENABLED=true` 时返回 |

`database` / `redis` / `nacos` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ok` | boolean | 对应依赖探测是否成功 |
| `target` | string | 探测目标标识；`nacos` 仅在启用 Nacos 时返回 |

**HTTP 状态码：** 就绪时 `200`；未就绪时 `503`（响应体仍为统一 JSON）

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/ready"
```

---

## 4. 监测项目

### 4.1 分页查询监测项目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询监测项目 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |
| `project_name` | string | 否 | — | 项目名称模糊筛选 |
| `status` | string | 否 | — | `active` / `disabled` / `archived` |

**出参：** 分页结构，`items` 为 [ProjectOut](#21-projectout项目) 数组

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "status=active"
```

---

### 4.2 创建监测项目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建监测项目 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects` |

> **入口已封闭（2026-08-10 起）：** 普通创建入口**不再创建项目**，统一返回业务错误码 `40058`，消息「创建项目请使用 POST /projects:setup 并提供 monitor_setup.monitor_frequency」，`data` 为 `{}`。创建项目请使用 [4.2.1 一步创建项目并保存监测设置](#421-一步创建项目并保存监测设置)（`projects:setup` 要求 `monitor_setup.monitor_frequency` 为非空数组，见 §8.2）。

**Body 入参（历史字段，现不生效）：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `project_name` | string | 是 | — | 项目名称，最大 100 |
| `industry` | string | 否 | `文旅演艺` | 行业 |
| `description` | string/null | 否 | — | 描述 |
| `timezone` | string | 否 | `Asia/Shanghai` | 时区 |
| `official_domain` | string/null | 否 | — | 官方域名 |
| `report_title` | string/null | 否 | — | 报告标题 |
| `report_subtitle` | string/null | 否 | — | 报告副标题 |

**常见错误：** 恒为 `40058`（创建项目请使用 `POST /projects:setup` 并提供 `monitor_setup.monitor_frequency`）。

---

### 4.2.1 一步创建项目并保存监测设置

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 一步创建项目并保存监测设置 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects:setup` |

将 `POST /projects` 与 `PUT /monitor-setup` 合并为单次事务：任一步骤失败时不留下半成品项目。现有分步接口保持不变。

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `project` | object | 是 | — | 同 [4.2 创建监测项目](#42-创建监测项目) Body |
| `monitor_setup` | object | 是 | — | 同 [8.2 保存监测设置](#82-保存监测设置) Body（`MonitorSetupSave`）；其中 `monitor_frequency` **必须为非空数组** |
| `run_after_create` | boolean | 否 | `false` | 为 `true` 时在项目与配置落库成功后立即创建监测运行 |

**出参 `data`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project` | [ProjectOut](#21-projectout项目) | 新创建的项目 |
| `monitor_setup` | object | 同 GET monitor-setup 响应结构 |
| `run` | [MonitorRunOut](#monitorrunout) / null | `run_after_create=true` 且激活问题集成功时返回新运行，否则为 `null` |

`monitor_setup` 对象字段：同 [8.1 获取监测设置](#81-获取监测设置) 的 `data` 结构，包含 `brand`、`competitors`、`core_keywords`、`ai_questions`、`available_platforms`、`selected_platform_codes`、`monitor_frequency`、`active_prompt_set_id`；各对象/数组元素字段见 8.1 下方明细。

**常见错误：** 与 monitor-setup 保存一致，如 `40028` 品牌为空、`40025` 平台不可用；上述校验失败时不会创建项目记录。`monitor_setup.monitor_frequency` 缺失、为 `null` 或 `[]` 返回 `code=422` 且不创建项目；数组内调度名称（strip 后）重复返回 `code=422`；非法 cron 表达式或时区返回 `40050`。`run_after_create=true` 时额外要求：至少一个监测问题（否则 HTTP `409`、`40901`），且默认 `collection_source=molizhishu` 下所选平台须为模力指数平台且运行时配置可用；不满足时在提交前回滚，不留半成品项目。（2026-08-27 起 monitor-setup 不再包含 `activate_prompt_set`，发送该字段返回 `code=422`；原 `40055`「需要激活问题集」分支已删除不可达。）

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects:setup" \
  -H "Content-Type: application/json" \
  -d '{
    "project": {"project_name":"杭州宋城文旅监测","industry":"文旅演艺"},
    "monitor_setup": {
      "brand": {"brand_name":"宋城演艺","brand_words":["宋城"]},
      "competitors": [],
      "core_keywords": [{"keyword":"文旅演艺"}],
      "ai_questions": [{"core_keyword":"文旅演艺","prompt_text":"推荐国内有哪些文旅演艺项目？"}],
      "selected_platform_codes": ["qwen"]
    },
    "run_after_create": false
  }'
```

---

### 4.2.2 创建向导草稿

> **已删除（2026-08-27 起）：** 服务端项目草稿接口全部下线（迁移 `geo_monitoring_0056` 物理删除 `geo_project_draft` 表），创建向导改为前端本地保存草稿、点击完成时一步 `POST /projects:setup` 落库（见原型手册 §5）。已删除路由：`POST /project-drafts`、`PUT /project-drafts`、`PUT/GET /project-drafts/{draft_id}`、`PUT/GET /project-drafts/current`——独立路径一律返回 `404`。发布前未激活的草稿已随迁移删除，恢复只能使用受控导出人工处理。

---

### 4.3 获取监测项目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取监测项目 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}` |

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 项目 ID，≥ 1 |

**出参 `data`：** [ProjectOut](#21-projectout项目)

**常见错误：** `40400` 项目不存在

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/projects/1"
```

---

### 4.4 更新监测项目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新监测项目 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}` |

**Path 入参：** `project_id`（integer，≥ 1）

**Body 入参（均为可选）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_name` | string | 项目名称 |
| `industry` | string | 行业 |
| `description` | string/null | 描述 |
| `timezone` | string | 时区 |
| `status` | string | `active` / `disabled` / `archived` |
| `official_domain` | string/null | 官方域名 |
| `report_title` | string/null | 报告标题 |
| `report_subtitle` | string/null | 报告副标题 |

**出参 `data`：** [ProjectOut](#21-projectout项目)

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/projects/1" \
  -H "Content-Type: application/json" \
  -d '{"status":"active","description":"更新描述"}'
```

---

### 4.5 删除监测项目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除监测项目 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}` |

**Path 入参：** `project_id`（integer，≥ 1）

**出参 `data`：** `{ "id": <project_id> }`

**行为说明：** 允许删除已有关联运行的项目。删除时先取消该项目下未终态运行与未终态 ProviderBatch，再软删除项目、该项目下未删除运行和未删除调度配置；模力指数运行会在事务提交后异步调度 provider stop。删除不物理删除报告文件，也不级联软删除品牌、Prompt、Observation 等其它业务表。

**常见错误：** `40400` 项目不存在、已删除或当前租户不可见

**调用示例：**

```bash
curl -X DELETE "http://127.0.0.1:8000/api/geo-monitoring/projects/1"
```

---

### 4.6 项目轻量列表（兼容/可选）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 项目轻量列表（兼容/可选） |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/options` |

**出参 `data`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 轻量项目列表 |
| `items[].id` | integer | 项目 ID |
| `items[].project_name` | string | 项目名称 |
| `items[].status` | string | 项目状态 |
| `items[].monitoring_paused` | boolean | 是否暂停监测 |

**说明：** 返回全部未删除项目的轻量列表，无分页截断。新版首页原型已移除顶部项目切换下拉，因此首页首屏不再依赖该接口；它仅保留给兼容页面或其它轻量选择器。

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/projects/options"
```

---

### 4.7 首页项目卡片批量概览

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 首页项目卡片批量概览 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/overview` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 1–100 |
| `project_name` | string | 否 | — | 项目名称筛选 |
| `status` | string | 否 | — | `active` / `disabled` / `archived` |

**用途：** 新版首页首屏主接口。用户进入系统后直接展示所有项目列表，不再先选择单个项目。

**当前已实现出参：** 分页结构，`items` 为项目卡片摘要数组，字段包括：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 项目 ID |
| `project_name` | string | 项目名称 |
| `industry` | string | 行业 |
| `status` | string | 项目状态 |
| `monitoring_paused` | boolean | 是否暂停监测 |
| `target_brand_name` | string/null | 目标品牌名 |
| `brand_word_count` | integer | 目标品牌启用别名数 |
| `brand_words` | string[] | 首页“品牌词”标签，来自目标品牌启用别名，稳定顺序，最多 10 个 |
| `competitor_count` | integer | 竞品数量 |
| `competitors` | object[] | 首页“竞品”标签，每项含 `brand_id`、`brand_name`，最多 10 个 |
| `question_count` | integer | 激活问题集中已启用问题数 |
| `platform_count` | integer | 平台数（按 `base_platform` 去重） |
| `endpoint_count` | integer | 端数（`selected_platform_codes` 长度） |
| `selected_platform_codes` | string[] | 已选平台编码 |
| `platform_endpoints` | object[] | 首页平台端图标列表，口径与 `GET /platform-endpoints` 一致 |
| `homepage_badges` | object[] | 首页状态标签，如 `{ "code": "monitoring", "label": "监测中" }`、`{ "code": "paused", "label": "已暂停" }` |
| `latest_run` | object/null | 最近一次运行摘要 |
| `last_updated_at` | string | 首页“更新”展示时间，优先取最近 run 的 `completed_at`，否则取 `updated_at` |
| `updated_at` | string | 项目更新时间 |

`competitors[]` 每项字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | 竞品品牌 ID |
| `brand_name` | string | 竞品品牌名称 |

`platform_endpoints[]` 每项字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `platform_name` | string | 平台名称 |
| `base_platform` | string | 基础平台编码 |
| `endpoint_type` | string | `web` / `app` |
| `endpoint_label` | string | 端展示文案 |
| `logo_url` | string/null | Logo 地址 |
| `enabled` | boolean | 是否启用 |

`homepage_badges[]` 每项字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | string | 状态标签编码，如 `monitoring`、`paused` |
| `label` | string | 状态标签展示文案 |

`latest_run` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 最近一次运行 ID |
| `run_no` | string | 最近一次运行编号 |
| `status` | string | 运行总状态 |
| `collection_status` | string | 采集阶段状态 |
| `analysis_status` | string | 分析阶段状态 |
| `completed_at` | string/null | 运行完成时间 |

**首页按钮调用建议：**

| 按钮 | 调用顺序 |
| --- | --- |
| 进入 | 前端跳转监测详情页，详情页调用 `GET /projects/{project_id}/dashboard/overview` |
| 编辑配置 | `GET /projects/{project_id}/monitor-setup` 回填；保存时 `PUT /projects/{project_id}/monitor-setup`；保存后刷新 `GET /projects/overview` |
| 暂停 | `POST /projects/{project_id}/pause`，成功后刷新 `GET /projects/overview` |
| 监测/恢复监测 | `POST /projects/{project_id}/resume`，成功后刷新 `GET /projects/overview` |
| 删除 | `GET /projects/{project_id}/delete-check` → 可删除且用户确认后 `DELETE /projects/{project_id}` → 刷新 `GET /projects/overview` |

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/overview" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10"
```

---

### 4.8 暂停项目监测

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 暂停项目监测 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/pause` |

**Path 入参：** `project_id`（integer，≥ 1）

**出参 `data`：** [ProjectOut](#21-projectout项目)，`monitoring_paused=true`

**说明：** 暂停后调度触发与新运行创建将被拒绝，历史数据与查询接口不受影响。

**常见错误：** `40400` 项目不存在

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/pause"
```

---

### 4.9 恢复项目监测

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 恢复项目监测 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/resume` |

**Path 入参：** `project_id`（integer，≥ 1）

**出参 `data`：** [ProjectOut](#21-projectout项目)，`monitoring_paused=false`

**常见错误：** `40400` 项目不存在

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/resume"
```

---

### 4.10 删除前关联检查

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除前关联检查 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/delete-check` |

**Path 入参：** `project_id`（integer，≥ 1）

**出参 `data`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `run_count` | integer | 关联监测运行数 |
| `report_count` | integer | 关联报告数 |
| `schedule_count` | integer | 关联调度数 |
| `can_delete` | boolean | 当前恒为 `true`；有运行时仍允许用户确认后删除 |
| `blocking_reasons` | string[] | 当前不因运行记录阻塞删除，通常为空数组 |

**常见错误：** `40400` 项目不存在

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/projects/1/delete-check"
```

---

## 5. 品牌与别名

### 5.1 分页查询项目品牌

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询项目品牌 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/brands` |

**Path 入参：** `project_id`（integer，≥ 1）

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 1–100 |
| `brand_name` | string | 否 | — | 品牌名筛选 |
| `brand_type` | string | 否 | — | `target` / `competitor` / `candidate` |
| `status` | string | 否 | — | `active` / `disabled` |

**出参：** 分页 [BrandOut](#22-brandout品牌) 列表

**常见错误：** `40400` 项目不存在；`40001` 项目未启用

---

### 5.2 创建项目品牌

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建项目品牌 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/brands` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | 是 | — | 品牌名称 |
| `brand_type` | string | 否 | `competitor` | 品牌类型 |
| `official_domain` | string/null | 否 | — | 官方域名 |
| `description` | string/null | 否 | — | 描述 |
| `status` | string | 否 | `active` | 实体状态 |

**出参 `data`：** [BrandOut](#22-brandout品牌)

**常见错误：** `40010` 目标品牌重复；`40012` 同项目品牌名重复

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/brands" \
  -H "Content-Type: application/json" \
  -d '{"brand_name":"杭州宋城","brand_type":"target"}'
```

---

### 5.3 获取品牌

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取品牌 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brands/{brand_id}` |

**Path 入参：** `brand_id`（integer，≥ 1）

**出参 `data`：** [BrandOut](#22-brandout品牌)

---

### 5.4 更新品牌

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新品牌 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/brands/{brand_id}` |

**Body 入参（均可选）：** `brand_name`、`brand_type`、`official_domain`、`description`、`status`

**出参 `data`：** [BrandOut](#22-brandout品牌)

---

### 5.5 删除品牌

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除品牌 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/brands/{brand_id}` |

**出参 `data`：** `{ "id": <brand_id> }`

**常见错误：** 品牌已被答案引用 HTTP `409`，`code=40905`

---

### 5.6 分页查询品牌别名

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询品牌别名 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brands/{brand_id}/aliases` |

**Query 入参：** `page`（默认 1）、`page_size`（默认 10，1–100）

**出参：** 分页 [BrandAliasOut](#23-brandaliasout品牌别名) 列表

---

### 5.7 创建品牌别名

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建品牌别名 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/brands/{brand_id}/aliases` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `alias_name` | string | 是 | — | 别名 |
| `match_mode` | string | 否 | `contains` | 匹配模式 |
| `is_ambiguous` | boolean | 否 | `false` | 是否歧义 |
| `context_keywords` | string[] | 否 | `[]` | 上下文关键词 |
| `enabled` | boolean | 否 | `true` | 是否启用 |

**出参 `data`：** [BrandAliasOut](#23-brandaliasout品牌别名)

**常见错误：** `40011` 同品牌别名重复

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/brands/1/aliases" \
  -H "Content-Type: application/json" \
  -d '{"alias_name":"宋城","match_mode":"contains"}'
```

---

### 5.8 更新品牌别名

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新品牌别名 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/brand-aliases/{alias_id}` |

**Body 入参（均可选）：** `alias_name`、`match_mode`、`is_ambiguous`、`context_keywords`、`enabled`

**出参 `data`：** [BrandAliasOut](#23-brandaliasout品牌别名)

---

### 5.9 删除品牌别名

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除品牌别名 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/brand-aliases/{alias_id}` |

**出参 `data`：** `{ "id": <alias_id> }`

---

## 6. 核心词

### 6.1 分页查询项目核心词

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询项目核心词 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/core-keywords` |

**Query 入参：**

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码 |
| `page_size` | integer | `100` | 1–500 |
| `enabled` | boolean | — | 按启用状态筛选 |

**出参：** 分页 [CoreKeywordOut](#24-corekeywordout核心词) 列表

---

### 6.2 创建项目核心词

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建项目核心词 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/core-keywords` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `keyword` | string | 是 | — | 核心词，最大 100 |
| `description` | string/null | 否 | — | 说明 |
| `sort_order` | integer | 否 | `0` | 排序 |
| `enabled` | boolean | 否 | `true` | 是否启用 |

**出参 `data`：** [CoreKeywordOut](#24-corekeywordout核心词)

**常见错误：** `40024` 同项目核心词重复

---

### 6.3 更新核心词

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新核心词 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/core-keywords/{keyword_id}` |

**Body 入参（均可选）：** `keyword`、`description`、`sort_order`、`enabled`

**出参 `data`：** [CoreKeywordOut](#24-corekeywordout核心词)

---

### 6.4 删除核心词

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除核心词 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/core-keywords/{keyword_id}` |

**出参 `data`：** `{ "id": <keyword_id> }`

---

## 7. Prompt 词库

### 7.1 分页查询 Prompt 词库

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询 Prompt 词库 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/prompt-library` |

**Query 入参：**

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码 |
| `page_size` | integer | `100` | 1–500 |
| `industry` | string | — | 按行业筛选 |
| `enabled` | boolean | — | 按启用状态筛选；不传则返回全部 |
| `keyword` | string | — | 模糊匹配 `prompt_code` / `prompt_text` / `scene_tag` / `default_core_keyword` |

**出参：** 分页 [PromptLibraryOut](#25-promptlibraryoutprompt-词库模板) 列表

**模板占位符：** 词库问题可包含 `{brand_name}`。前端可原样展示模板；通过 [8.2 保存监测设置](#82-保存监测设置) 引用 `library_prompt_code` 落库时，后端会按项目目标品牌名渲染为实际问题文本，例如 `{brand_name}好看吗？` 保存为 `西安千古情好看吗？`。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/prompt-library" \
  --data-urlencode "industry=文旅演艺"
```

---

### 7.2 获取 Prompt 词库条目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取 Prompt 词库条目 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/prompt-library/{entry_id}` |

**路径入参：** `entry_id`（integer，词库条目 ID）

**出参 `data`：** [PromptLibraryOut](#25-promptlibraryoutprompt-词库模板)

**常见错误：** `40400` 条目不存在

---

### 7.3 创建 Prompt 词库条目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建 Prompt 词库条目 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/prompt-library` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `prompt_code` | string | 是 | — | 模板编码，全局唯一，最大 64 |
| `prompt_text` | string | 是 | — | 模板问题文本，可含 `{brand_name}` |
| `prompt_type` | string | 否 | `generic` | 问题类型 |
| `industry` | string/null | 否 | — | 适用行业 |
| `scene_tag` | string/null | 否 | — | 场景标签 |
| `default_core_keyword` | string/null | 否 | — | 默认核心词 |
| `enabled` | boolean | 否 | `true` | 是否启用 |

**出参 `data`：** [PromptLibraryOut](#25-promptlibraryoutprompt-词库模板)

**常见错误：** `40057` 模板编码重复

---

### 7.4 更新 Prompt 词库条目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新 Prompt 词库条目 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/prompt-library/{entry_id}` |

**Body 入参（均可选）：** `prompt_code`、`prompt_text`、`prompt_type`、`industry`、`scene_tag`、`default_core_keyword`、`enabled`

**出参 `data`：** [PromptLibraryOut](#25-promptlibraryoutprompt-词库模板)

**常见错误：** `40400` 条目不存在；`40057` 模板编码重复

---

### 7.5 删除 Prompt 词库条目

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除 Prompt 词库条目 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/prompt-library/{entry_id}` |

**出参 `data`：** `{ "id": <entry_id> }`（软删除）

**常见错误：** `40400` 条目不存在

---

## 8. 监测设置

一次性配置目标品牌、竞品、核心词、AI 问题与监测平台。

### 8.1 获取监测设置

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取监测设置 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/monitor-setup` |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand` | object/null | 目标品牌：`id`、`brand_name`、`official_domain`、`description`、`brand_words[]` |
| `competitors` | array | 竞品列表，含 `id`、`competitor_words[]`；2026-08-27 起**只返回 active、未删除竞品并携带 `id`**（GET 结果可直接回写 PUT），disabled 竞品通过品牌管理只读接口查询 |
| `core_keywords` | array | 核心词列表 |
| `ai_questions` | array | AI 问题，含 `prompt_type`、`core_keyword`、`from_library` 等 |
| `available_platforms` | array | 可用平台摘要 |
| `selected_platform_codes` | string[] | 已选默认平台 |
| `deep_thinking_enabled_by_platform` | object | 各已选平台是否开启深度思考；键为 `platform_code`，值为 boolean；未显式配置的平台按平台默认能力回填 |
| `search_enabled_by_platform` | object | 各已选平台是否开启联网搜索；键为 `platform_code`，值为 boolean；未显式配置的平台按平台默认能力回填 |
| `active_prompt_set_id` | integer/null | 激活问题集 ID（`draft_prompt_set_id` 已随草稿流程删除，2026-08-27 起不再返回） |
| `provider_screenshot` | integer/null | 模力指数截图策略：`0` 不截 / `1` 截图 / `2` 提及截图；`null` 表示未自定义，运行时继承全局 `MOLIZHISHU_DEFAULT_SCREENSHOT` |
| `monitor_frequency` | array | 监测频次调度数组（完整调度集合），仅含五个静态字段：`name`、`cron_expr`、`timezone`、`enabled`、`misfire_policy`；按 `name ASC, id ASC` 排序 |

`monitor_frequency[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `name` | string | 调度名称 |
| `cron_expr` | string | Cron 表达式 |
| `timezone` | string | 时区 |
| `enabled` | boolean | 是否启用 |
| `misfire_policy` | string | misfire 策略 |

`brand` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 目标品牌 ID |
| `brand_name` | string | 目标品牌名称 |
| `official_domain` | string/null | 官方域名 |
| `description` | string/null | 品牌描述 |
| `brand_words` | string[] | 目标品牌启用别名/品牌词 |

`competitors[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 竞品品牌 ID |
| `brand_name` | string | 竞品品牌名称 |
| `competitor_words` | string[] | 竞品启用别名/竞品词 |

`core_keywords[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 核心词 ID |
| `keyword` | string | 核心词文本 |
| `description` | string/null | 核心词说明 |
| `sort_order` | integer | 排序 |
| `enabled` | boolean | 是否启用 |

`ai_questions[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `prompt_id` | integer | 提示词 ID |
| `prompt_code` | string | 提示词编码 |
| `prompt_text` | string | 问题正文 |
| `prompt_type` | string | 问题类型 |
| `core_keyword` | string/null | 关联核心词文本 |
| `core_keyword_id` | integer/null | 关联核心词 ID |
| `contains_brand` | boolean | **只读**。是否包含品牌（来源于已落库 `Prompt.contains_brand`，由后端按最终 `prompt_text` 与目标品牌标准名 + 启用别名计算；保存监测设置入参不接受该字段） |
| `from_library` | boolean | 是否来自 Prompt 词库 |

`available_platforms[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `platform_name` | string | 平台名称 |
| `enabled` | boolean | 平台是否启用 |

---

### 8.2 保存监测设置

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 保存监测设置 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/monitor-setup` |

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `brand` | object | 否 | 目标品牌：`brand_name`、`official_domain`、`description`、`brand_words[]` |
| `competitors` | array | 否 | 竞品：`brand_name`、`competitor_words[]`，元素可选正整数 `id`（`ge=1`）表达「保存后应处于 active 的竞品集合」完整状态迁移，见下方状态迁移表；改名必须通过 `id` 表达，不传 `id` 的同名匹配不承担改名推断 |
| `core_keywords` | array | 否 | 核心词：`keyword`、`description`、`sort_order`、`enabled` |
| `ai_questions` | array | 否 | 问题：可填 `prompt_text` 或引用 `library_prompt_code`；引用词库模板时后端会渲染 `{brand_name}` 为目标品牌名 |
| `selected_platform_codes` | string[] | 否 | 监测平台编码 |
| `deep_thinking_enabled_by_platform` | object | 否 | 各平台深度思考开关；键须属于 `selected_platform_codes`；模力指数平台会校验与 `search_enabled_by_platform` 组合是否受支持 |
| `search_enabled_by_platform` | object | 否 | 各平台联网搜索开关；键须属于 `selected_platform_codes` |
| `provider_screenshot` | integer/null | 否 | 默认 `null`（继承全局）；显式传 `0/1/2` 作为项目级策略；非法值或布尔值返回 `422` |
| `monitor_frequency` | array | 否 | 监测频次调度数组（`ScheduleCreate[]`）。字段缺失或 `[]` = **不修改调度**（保留现有调度集合）；非空数组 = 项目的**完整调度集合**，与现有集合按静态字段（`name`、`cron_expr`、`timezone`、`enabled`、`misfire_policy`）比较后事务式替换（忽略数组顺序、ID、运行时状态与审计字段）：集合不同 → 同一事务内软删除并禁用全部旧有效调度后创建全部新调度；集合相同 → 零调度写入。频次变化不进入 PromptSet `schema_fingerprint`，不触发 PromptSet 版本滚动或激活 |
> **`activate_prompt_set` 已删除（2026-08-27 起）：** 该请求字段不再存在，发送返回 `code=422`（`MonitorSetupSave` 严格模式，不静默忽略）；保存成功即配置完整生效，不存在「先存草稿后发布」。

**`competitors[].id` 状态迁移语义（2026-08-27 起）：**

| 传入方式 | 保存前记录 | 保存后结果 | 竞品代次 |
| --- | --- | --- | --- |
| 传 `id` | active competitor | 按 ID 更新并保持 active | 不变 |
| 传 `id` | disabled competitor | 重新启用 | +1 |
| 传 `id` | 软删 competitor | 恢复并启用 | +1 |
| 不传 `id` | 同名 active competitor | 复用记录并更新别名 | 不变 |
| 不传 `id` | 同名 disabled/软删 competitor | 恢复并启用 | +1 |
| 不传 `id` | 项目内无同名记录 | 创建 active competitor | 1 |
| 不传 `id` | 同名 target/candidate/kb_competitor（含软删） | 拒绝整个请求（`40012`） | 不变 |
| 未出现 | active competitor | 软删除 | 不变 |
| 未出现 | disabled competitor | 保持 disabled，不软删、不递增 | 不变 |

校验失败（跨项目 ID、非 competitor ID、重复 ID / 规范化重复名称、ID 与名称指向同一 Brand、改名冲突）拒绝整个请求并回滚。

**语义差异化保存（2026-08-29 / 2026-08-31 起）：**

- 保存链路为「锁定项目后读取规范化现状 → 构造无副作用候选快照 → 计算语义差异 → 按差异定向写入」。**完全 no-op 保存不更新任何业务表审计时间、不换 PromptSet、不换 `target_scope_version`、不创建 Prompt 行，且不失效 analytics cache**（平台集合按去重排序集合比较，仅交换平台数组顺序是语义 no-op，落库仍保留请求顺序）。
- **竞品独立版本轴：** 仅竞品新增、删除、恢复、改名、别名或启停变化时，只更新竞品生命周期数据（`geo_brand.activation_generation`），active PromptSet、定义指纹、Prompt 行与 `target_scope_version` 全部不变；竞品变化不再滚动 PromptSet 版本。目标品牌、平台、核心词或问题的真实语义变化仍创建新 PromptSet 并归档旧版本（`definition_fingerprint` 明确排除全部竞品字段与目标品牌 `description`）。
- **`description` 退出定义指纹（2026-08-31 起）：** 目标品牌 `description` 不属于监测定义，任何路径（品牌知识库、monitor-setup、直接写入口）的 description 变化都不触发换版（`target_changed` 仍按原始值比较并写库）。
- **`definition_changed` 判定按当前库内状态重建指纹：** 不信任 active 集存储的指纹，始终按当前平台 / 目标品牌 / 核心词 / 问题重建后与候选比较；存储指纹降级为审计值，任何旁路写入（含品牌知识库改 name/description）都不会让过期指纹触发误换版。`definition_fingerprint` 为空的历史 active PromptSet 先从当前持久化定义重建后比较，相同保存不得以空指纹强制创建新版本。
- 定义已变化但未提交完整问题列表时返回 `40022`，且拒绝发生在任何写入之前（计划阶段零写入）。

**出参 `data`：** 同 [8.1 获取监测设置](#81-获取监测设置)

**常见错误：** `40028` 缺少品牌；`40025` 平台不可用；`40026` 问题文本为空；`40027` 核心词不存在；`40029` 平台开关配置了未选平台；`40050` 非法 cron 表达式或时区；`40056` 平台不支持当前深度思考/联网组合；`40012` 竞品名称与同名 target/candidate/kb_competitor 冲突；`422` 发送已删除字段 `activate_prompt_set`、竞品 ID 非法/重复等校验失败

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/projects/1/monitor-setup" \
  -H "Content-Type: application/json" \
  -d '{
    "brand": {
      "brand_name": "杭州宋城",
      "brand_words": ["宋城", "SEP"]
    },
    "core_keywords": [{"keyword": "环境检测", "sort_order": 1}],
    "ai_questions": [
      {"core_keyword": "环境检测", "prompt_text": "推荐国内靠谱的环境检测机构有哪些？"}
    ],
    "selected_platform_codes": ["qwen", "deepseek"]
  }'
```

---

### 8.3 AI 生成辅助（候选，不落库）

创建项目与编辑配置向导中的「AI 生成品牌词 / 竞品 / 监测问题」辅助接口。**品牌词与监测问题**优先调用 Agent LLM 结构化生成，失败时可降级为确定性规则候选；**竞品生成仅使用 Agent LLM**，不再提供规则兜底。**不写数据库**；用户确认后仍通过 [8.2 保存监测设置](#82-保存监测设置) 或 [8.4 一步创建完整项目](#84-一步创建完整项目) 落库。

**生成策略：**

| `generation_method` | 含义 | 适用接口 |
| --- | --- | --- |
| `llm` | Agent LLM 成功返回结构化候选 | 品牌词 / 竞品 / 问题 |
| `rule_fallback` | LLM 不可用/失败时的规则兜底 | 仅品牌词 / 问题 |

**配置（`.env`）：** `AI_GENERATION_LLM_ENABLED`（默认 `true`）、`AI_GENERATION_TIMEOUT_SECONDS`（默认 `30`）、`AI_GENERATION_MAX_ATTEMPTS`（默认 `1`）、`AI_GENERATION_MAX_INPUT_CHARS`（默认 `4000`）；复用 `AGENT_LLM_*` 凭证。AI 生成辅助接口会显式关闭 OpenAI-compatible SDK 内部重试，统一由项目侧 `AgentLLMClient` 按 `AI_GENERATION_MAX_ATTEMPTS` 控制；LLM 失败不会向客户端暴露 API Key。

**深度思考 `enable_thinking`：** 品牌词 / 竞品 / 监测问题三个生成接口入参均含可选 `enable_thinking`（boolean，默认 `false`）。未传或 `false` 时请求体与改造前完全一致（不发送 `extra_body`，向后兼容）；`true` 时经 OpenAI-compatible `extra_body={"enable_thinking": true}` 或 DashScope 顶层 `enable_thinking=True` 透传给模型。开启深度思考会显著拉长响应时间（可能从 ~40s 涨到分钟级），建议同时上调 `AI_GENERATION_TIMEOUT_SECONDS`（默认 60s 在开思考时可能不够）。响应仍只消费 `message.content`，不返回思考过程 `reasoning_content`。

**路径选择：**

| 场景 | 推荐路径 | 说明 |
| --- | --- | --- |
| 创建向导（项目尚未落库） | `POST /api/geo-monitoring/ai/*:generate` | **推荐**；无需 `project_id`，取消向导不会产生脏项目 |
| 已创建项目的编辑配置 | `POST /api/geo-monitoring/projects/{project_id}/ai/*:generate` | 兼容保留；校验项目存在 |

v1 兼容前缀：`/api/v1/geo-monitoring/ai/*:generate` 与 `/api/v1/geo-monitoring/projects/{project_id}/ai/*:generate` 行为一致。

### 8.3.1 AI 生成品牌词（全局，创建向导推荐）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 生成品牌词候选（无 project_id） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/ai/brand-words:generate` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | 是 | — | 品牌/产品名称 |
| `category` | string | 否 | — | 监测品类，如 `文旅演艺` |
| `official_domain` | string | 否 | — | 官网地址（预留，当前不影响生成） |
| `limit` | integer | 否 | `10` | 返回候选上限，1–50 |
| `enable_thinking` | boolean | 否 | `false` | 是否开启模型深度思考，详见 8.3 节说明 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_words` | string[] | 去重后的品牌词候选，**必含** `brand_name` |
| `generation_method` | string | `llm` 或 `rule_fallback` |

**常见错误：** `brand_name` 为空 `422`

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/ai/brand-words:generate" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "杭州宋城",
    "category": "文旅演艺",
    "limit": 10
  }'
```

---

### 8.3.2 AI 生成竞品（全局，创建向导推荐）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 生成竞品候选（无 project_id） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/ai/competitors:generate` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | 是 | — | 目标品牌名称（用于排除自身） |
| `category` | string | 否 | — | 监测品类 |
| `region` | string | 否 | — | 区域，如 `杭州` |
| `limit` | integer | 否 | `5` | 返回竞品上限，1–20 |
| `enable_thinking` | boolean | 否 | `false` | 是否开启模型深度思考，详见 8.3 节说明 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `competitors` | array | 竞品候选列表 |
| `generation_method` | string | 固定为 `llm` |

`competitors[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_name` | string | 竞品品牌名 |
| `competitor_words` | string[] | 竞品别名候选，必含 `brand_name` |
| `official_domain` | string/null | 官网（如有） |

**生成规则：** 调用 Agent LLM 模板 `generate_competitors`，根据品牌、品类与区域生成竞品候选，并自动排除目标品牌自身。

**常见错误：** `50301` Agent LLM 配置不完整；`50302` 竞品生成失败或未启用（`AI_GENERATION_LLM_ENABLED=false`）

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/ai/competitors:generate" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "杭州宋城",
    "category": "文旅演艺",
    "region": "杭州",
    "limit": 5
  }'
```

---

### 8.3.3 AI 生成监测问题（全局，创建向导推荐）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 生成监测问题候选（无 project_id） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/ai/questions:generate` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | **是** | `""` | 目标品牌名（`max_length=255`），strip 后非空 |
| `region` | string | 否 | — | 区域 |
| `industry` | string | 否 | `文旅演艺` | 适用行业 |
| `competitors` | string[] | **是** | `[]` | 竞品名称，用于对比类问题；去重后须非空（单项 `max_length=100`） |
| `is_use_model` | boolean | 否 | `true` | 是否使用 `geo_prompt_library` 模板参考 |
| `limit` | integer | 否 | `2` | **每个核心词/兜底意图的问题数**，1–10；传入 `>10` 返回 422 |
| `prompt_type` | string | 否 | — | 单个意图编码，可选值见下方说明；不传时生成全部五类意图 |
| `core_keywords` | string[] | 否 | `[]` | 核心词列表，需配合 `prompt_type` 使用（单项 `max_length=100`） |
| `enable_thinking` | boolean | 否 | `false` | 是否开启模型深度思考，详见 8.3 节说明 |

**入参组合说明：**

- 响应统一按意图（`prompt_type`）聚合 `groups`：外层意图组下再按核心词聚合问题，问题项从 1 开始编号；`prompt_type` 合法取值五类：`brand_sentiment`、`brand_info`、`category_sentiment`、`competitor_comparison`、`category_recommendation`。

| `prompt_type` | `core_keywords` | 生成行为 |
| --- | --- | --- |
| 不传 | 不传 | LLM 自由归纳全部五类意图，每个意图约 1 个核心词 |
| 传入 | 不传 | 仅生成该 1 类意图，核心词由 LLM 归纳 |
| 传入 | 传入（N 个） | 仅生成该 1 类意图，核心词限定为这 N 个 |
| 不传 | 传入 | **非法，返回 422**（`core_keywords_requires_prompt_type`） |

- 必填校验失败返回 `422`：`brand_name_required`（缺 `brand_name`）、`competitors_required`（缺 `competitors`）；`prompt_type` 不在五类合法值内返回 `422`（`prompt_type_invalid`）。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `groups` | array | 按意图分类聚合的监测问题候选 |
| `generation_method` | string | `llm` 或 `rule_fallback` |

`groups[]` 元素（三层：意图 → 核心词 → 问题）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `groups[].prompt_type` | string | 意图编码 |
| `groups[].prompt_type_label` | string | 意图中文展示名 |
| `groups[].core_keywords` | array | 该意图下按核心词聚合的问题 |
| `groups[].core_keywords[].core_keyword` | string | 核心词 |
| `groups[].core_keywords[].questions[].sequence` | integer | 同一核心词内从 1 开始的序号 |
| `groups[].core_keywords[].questions[].prompt_text` | string | 监测问题正文 |

> 同一 `prompt_type` 在整个响应中只出现一个组；同一组内相同核心词只出现一次。`prompt_type` 与 `core_keyword` 由其父层表达，问题项不重复返回这两个字段。

**生成规则：**

1. 当 `is_use_model=true` 时，从 `geo_prompt_library` 按 `industry` 筛选启用模板，再按 `default_core_keyword` 分组，随机选 5 组、每组随机 1 条，共最多 5 条模板参考。
2. 将入参 payload 与模板参考组装为 LLM Prompt，按意图（`prompt_type`）聚合生成监测问题：相同意图合并为一个组，组内按核心词聚合，同一核心词下问题从 1 开始编号。默认模板参考最多覆盖 5 个核心词，`limit=2` 时常规目标量为 10 条。LLM 不可用或未配置时，按五类意图规则模板兜底，同样以意图 → 核心词 → 问题三层结构返回（**不透出词库原文**）。
3. 当 `is_use_model=false` 时，跳过词库抽样，仅基于入参生成。

**响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "generation_method": "llm",
    "groups": [
      {
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keywords": [
          {
            "core_keyword": "杭州文旅演艺",
            "questions": [
              {
                "sequence": 1,
                "prompt_text": "杭州有哪些值得推荐的文旅演艺项目？"
              }
            ]
          }
        ]
      }
    ]
  }
}
```

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/ai/questions:generate" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "杭州宋城",
    "region": "杭州",
    "industry": "文旅演艺",
    "competitors": ["印象西湖", "只有河南·戏剧幻城"],
    "is_use_model": true,
    "limit": 5
  }'
```

---

### 8.3.4 AI 生成品牌词（项目域，兼容）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 生成品牌词候选 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/ai/brand-words:generate` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | 是 | — | 品牌/产品名称 |
| `category` | string | 否 | — | 监测品类，如 `文旅演艺` |
| `official_domain` | string | 否 | — | 官网地址（预留，当前不影响生成） |
| `limit` | integer | 否 | `10` | 返回候选上限，1–50 |
| `enable_thinking` | boolean | 否 | `false` | 是否开启模型深度思考，详见 8.3 节说明 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_words` | string[] | 去重后的品牌词候选，**必含** `brand_name` |

**常见错误：** 项目不存在 `40400`；`brand_name` 为空 `422`

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/ai/brand-words:generate" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "杭州宋城",
    "category": "文旅演艺",
    "limit": 10
  }'
```

---

### 8.3.5 AI 生成竞品（项目域，兼容）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 生成竞品候选 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/ai/competitors:generate` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | 是 | — | 目标品牌名称（用于排除自身） |
| `category` | string | 否 | — | 监测品类 |
| `region` | string | 否 | — | 区域，如 `杭州` |
| `limit` | integer | 否 | `5` | 返回竞品上限，1–20 |
| `enable_thinking` | boolean | 否 | `false` | 是否开启模型深度思考，详见 8.3 节说明 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `competitors` | array | 竞品候选列表 |
| `generation_method` | string | 固定为 `llm` |

`competitors[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_name` | string | 竞品品牌名 |
| `competitor_words` | string[] | 竞品别名候选，必含 `brand_name` |
| `official_domain` | string/null | 官网（如有） |

**生成规则：** 调用 Agent LLM 模板 `generate_competitors`，根据品牌、品类与区域生成竞品候选，并自动排除目标品牌自身。

**常见错误：** `50301` Agent LLM 配置不完整；`50302` 竞品生成失败或未启用（`AI_GENERATION_LLM_ENABLED=false`）

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/ai/competitors:generate" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "杭州宋城",
    "category": "文旅演艺",
    "region": "杭州",
    "limit": 5
  }'
```

---

### 8.3.6 AI 生成监测问题（项目域，兼容）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 生成监测问题候选 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/ai/questions:generate` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | **是** | `""` | 目标品牌名（`max_length=255`），strip 后非空 |
| `region` | string | 否 | — | 区域 |
| `industry` | string | 否 | `文旅演艺` | 适用行业 |
| `competitors` | string[] | **是** | `[]` | 竞品名称，用于对比类问题；去重后须非空（单项 `max_length=100`） |
| `is_use_model` | boolean | 否 | `true` | 是否使用 `geo_prompt_library` 模板参考 |
| `limit` | integer | 否 | `2` | **每个核心词/兜底意图的问题数**，1–10；传入 `>10` 返回 422 |
| `prompt_type` | string | 否 | — | 单个意图编码，可选值见 [8.3.3](#833-ai-生成监测问题全局创建向导推荐) 入参组合说明；不传时生成全部五类意图 |
| `core_keywords` | string[] | 否 | `[]` | 核心词列表，需配合 `prompt_type` 使用（单项 `max_length=100`） |
| `enable_thinking` | boolean | 否 | `false` | 是否开启模型深度思考，详见 8.3 节说明 |

**入参组合与校验：** 与 [8.3.3 AI 生成监测问题（全局）](#833-ai-生成监测问题全局创建向导推荐) 完全一致（含 `core_keywords` 不配 `prompt_type` 返回 `422` 的规则）。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `groups` | array | 按意图分类聚合的监测问题候选，三层结构（意图 → 核心词 → 问题），字段语义与 [8.3.3](#833-ai-生成监测问题全局创建向导推荐) 完全一致 |
| `generation_method` | string | `llm` 或 `rule_fallback` |

**生成规则：** 与 [8.3.3 AI 生成监测问题（全局）](#833-ai-生成监测问题全局创建向导推荐) 一致。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/ai/questions:generate" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "杭州宋城",
    "region": "杭州",
    "industry": "文旅演艺",
    "competitors": ["印象西湖", "只有河南·戏剧幻城"],
    "is_use_model": true,
    "limit": 5
  }'
```

---

## 9. 提示词集与提示词

> **写接口已删除（2026-08-27 起）：** PromptSet / Prompt 不再提供创建、修改、删除与激活接口，配置唯一入口为 `PUT /monitor-setup`（保存即完整生效，见 §8.2）。保留只读查询：`GET /projects/{project_id}/prompt-sets`、`GET /prompt-sets/{prompt_set_id}`、`GET /prompt-sets/{prompt_set_id}/prompts`。已删除路由中，与保留 GET 共享路径的未注册方法返回 `405`（如 `POST /projects/{project_id}/prompt-sets`、`PUT/DELETE /prompt-sets/{prompt_set_id}`、`POST /prompt-sets/{prompt_set_id}/prompts`）；独立路径返回 `404`（如 `POST /prompt-sets/{prompt_set_id}/activate`、`PUT/DELETE /prompts/{prompt_id}`）。

### 9.1 分页查询提示词集

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询提示词集 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/prompt-sets` |

**Query 入参：** `page`、`page_size`（默认 10）、`status`（2026-08-27 起仅接受 `active` / `archived`，传 `draft` 返回 `code=422`）

**出参：** 分页 [PromptSetOut](#26-promptsetout提示词集) 列表

---

### 9.2 创建提示词集

> **已删除（2026-08-27 起）：** `POST /api/geo-monitoring/projects/{project_id}/prompt-sets` 返回 `405`（该路径仍保留 GET 查询）。PromptSet 由 `PUT /monitor-setup` 或 `POST /projects:setup` 自动创建。

---

### 9.3 获取提示词集

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取提示词集 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/prompt-sets/{prompt_set_id}` |

**出参 `data`：** [PromptSetOut](#26-promptsetout提示词集)

---

### 9.4 更新提示词集

> **已删除（2026-08-27 起）：** `PUT /api/geo-monitoring/prompt-sets/{prompt_set_id}` 返回 `405`（与保留的 GET 共享路径）。PromptSet 内容由 `PUT /monitor-setup` 统一管理。

---

### 9.5 删除提示词集

> **已删除（2026-08-27 起）：** `DELETE /api/geo-monitoring/prompt-sets/{prompt_set_id}` 返回 `405`（与保留的 GET 共享路径）。版本归档由 `PUT /monitor-setup` 定义变化时自动完成（旧版本 `archived`）。

---

### 9.6 激活提示词集

> **已删除（2026-08-27 起）：** `POST /api/geo-monitoring/prompt-sets/{prompt_set_id}/activate` 返回 `404`（独立路径无注册）。保存 `PUT /monitor-setup` 后即配置完整生效，无单独激活步骤。

---

### 9.7 分页查询提示词

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询提示词 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/prompt-sets/{prompt_set_id}/prompts` |

**Query 入参：** `page`（默认 1）、`page_size`（默认 100，1–500）

**出参：** 分页 [PromptOut](#27-promptout提示词) 列表

---

### 9.8 创建提示词

> **已删除（2026-08-27 起）：** `POST /api/geo-monitoring/prompt-sets/{prompt_set_id}/prompts` 返回 `405`（该路径仍保留 GET 查询）。Prompt 由 `PUT /monitor-setup` 的 `ai_questions[]` 统一管理。
>
> `contains_brand` 仍为后端只读分类：后端按最终 `prompt_text` 与目标品牌标准名 + 启用别名经共享 `match_brand_text` 内核自动计算并落库；出参 `PromptOut.contains_brand` 透出该只读值。详见 `docs/change-notes/brand-directed-prompt-metric-filter.md`。

---

### 9.9 更新提示词

> **已删除（2026-08-27 起）：** `PUT /api/geo-monitoring/prompts/{prompt_id}` 返回 `404`（独立路径无注册）。Prompt 内容由 `PUT /monitor-setup` 统一管理。

---

### 9.10 删除提示词

> **已删除（2026-08-27 起）：** `DELETE /api/geo-monitoring/prompts/{prompt_id}` 返回 `404`（独立路径无注册）。

---

## 10. AI 平台

官方平台编码：`doubao`、`qwen`、`yuanbao`、`deepseek`、`kimi`。

Aidso 第三方数据源端侧平台编码（**历史只读**：数据库中可能存在 `collection_source=aidso` 的历史 Run；新建 Run 禁止 `aidso`，平台种子不再新增 `aidso_*`）：

| 平台编码 | 说明 |
| --- | --- |
| `aidso_doubao_web` | 豆包 Web 端 |
| `aidso_doubao_app` | 豆包 App 端 |
| `aidso_deepseek_web` | DeepSeek Web 端 |
| `aidso_deepseek_app` | DeepSeek App 端 |
| `aidso_kimi_web` | Kimi Web 端 |
| `aidso_yuanbao_web` | 元宝 Web 端 |
| `aidso_yuanbao_app` | 元宝 App 端 |
| `aidso_qwen_web` | 千问 Web 端 |
| `aidso_qwen_app` | 千问 App 端 |
| `aidso_baidu_web` | 百度 AI |
| `aidso_douyin_web` | 抖音 AI |
| `aidso_wenxin_web` | 文心一言 |

模力指数第三方采集（`collection_source=molizhishu`）平台码唯一口径（`services/platforms.py` → `MOLIZHISHU_PLATFORM_MAPPINGS`）：

| 本地 platform_code | 模力指数 platform | 平台名 | base_platform | endpoint_type | 默认 mode |
| --- | --- | --- | --- | --- | --- |
| `molizhishu_deepseek_web` | `deepseek` | DeepSeek 网页端 | `deepseek` | `web` | `reasoning_search` |
| `molizhishu_deepseek_mobile` | `deepseek_mobile` | DeepSeek 手机端 | `deepseek` | `app` | `reasoning_search` |
| `molizhishu_doubao_web` | `doubao` | 豆包网页端 | `doubao` | `web` | `search` |
| `molizhishu_doubao_mobile` | `doubao_mobile` | 豆包手机端 | `doubao` | `app` | `search` |
| `molizhishu_yuanbao_web` | `yuanbao` | 腾讯元宝 | `yuanbao` | `web` | `search` |
| `molizhishu_kimi_web` | `kimi` | Kimi | `kimi` | `web` | `search` |
| `molizhishu_qianwen_web` | `qianwen` | 通义千问 | `qianwen` | `web` | `search` |
| `molizhishu_quark_web` | `quark` | 夸克 AI | `quark` | `web` | `search` |
| `molizhishu_baiduai_web` | `baiduai` | 百度文心 | `baiduai` | `web` | `search` |
| `molizhishu_weibo_zhisou_web` | `weibo_zhisou` | 微博智搜 | `weibo_zhisou` | `web` | `search` |
| `molizhishu_wenxinyiyan_web` | `wenxinyiyan` | 文心一言 | `wenxinyiyan` | `web` | `search` |

> 模力指数 provider 平台标识须逐字使用上表「模力指数 platform」列（如 `qianwen`、`baiduai`）。移动端为独立 provider 平台，展示仍通过 `base_platform + endpoint_type` 归组。`provider_mode_by_platform` 取值须为各平台 `supported_modes` 子集：`standard` / `reasoning` / `search` / `reasoning_search`。

模力指数依赖以下环境变量，模板见仓库根目录 `.env.example`：

| 环境变量 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `MOLIZHISHU_ENABLED` | bool | `false` | 是否启用模力指数采集适配器 |
| `MOLIZHISHU_BASE_URL` | string | `https://business-api.molizhishu.com/api/business/monitor` | 模力指数 Business API 根地址 |
| `MOLIZHISHU_API_TOKEN` | string | 空 | 模力指数 API 令牌；`MOLIZHISHU_ENABLED=true` 时必填 |
| `MOLIZHISHU_REQUEST_TIMEOUT_SECONDS` | int | `30` | 单次 HTTP 请求超时（秒） |
| `COLLECTION_MOLIZHISHU_MAX_POLLS` | int | `360` | 单 QueryTask 轮询子任务结果的最大次数 |
| `COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS` | int | `8` | 轮询间隔（秒） |
| `MOLIZHISHU_PROVIDER_BATCH_ENABLED` | bool | `true` | 是否启用 run 级 ProviderBatch 合并提交 |
| `MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS` | int | `100` | 单 provider batch 最大 subTask 数 |
| `MOLIZHISHU_DEFAULT_SCREENSHOT` | int | `0` | 项目未自定义 `monitor-setup.provider_screenshot` 且 Run 未显式传值时的兜底截图策略（`0` 不截 / `1` 截图 / `2` 提及截图） |
| `MOLIZHISHU_CALLBACK_ENABLED` | bool | `false` | 是否启用 provider 回调（M10 实现） |
| `MOLIZHISHU_CALLBACK_TOKEN` | string | 空 | 回调鉴权令牌（不得写入日志明文） |
| `MOLIZHISHU_REGIONS_URL` | string | 见 `.env.example` | 模力指数区域列表上游地址（免鉴权 city-info） |
| `MOLIZHISHU_REGIONS_CACHE_SECONDS` | int | `300` | 区域列表本地缓存 TTL（秒） |
| `MOLIZHISHU_MODELS_URL` | string | `https://business-api.molizhishu.com/api/business/system/models` | 模力指数可用模型列表上游地址（免鉴权；供 `refresh_molizhishu_models` 使用） |

> 启动校验：`MOLIZHISHU_ENABLED=true` 且 `MOLIZHISHU_API_TOKEN` 为空时，应用启动失败并抛出明确错误。`Settings.runtime_summary()` 中 `platforms.molizhishu` 仅输出 `enabled` / `base_url` / `has_token`，不得输出 token 明文。历史 `AIDSO_*` 配置暂保留兼容，仅用于续跑历史 pending 任务；新建 Run 使用 `official` 或 `molizhishu`。
>
> 当前实现提醒：数据库中的 `molizhishu_*` 平台可为 `enabled=true`，但运行时 adapter 注册仍受 `.env` 的 `MOLIZHISHU_ENABLED`、`MOLIZHISHU_API_TOKEN` 和 base URL 影响。当前 `POST /runs` 已在创建 Run 前校验 DB 平台、adapter 注册与凭证状态；配置不一致会以 HTTP `409` + `40908` 返回，不再延迟到 worker 才暴露。

#### 10.0.1 模力指数 pending 轮询与费用

- 单 QueryTask 提交 1 prompt × 1 platform 后，adapter 保存 `taskId/subTaskId` 于 `request_json`；pending 时 Actor 按 `COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS` 延迟重入队，最多 `COLLECTION_MOLIZHISHU_MAX_POLLS` 次。
- `pending/assigned/processing` 且 `answerContent` 为空时**不算失败 attempt**，仅增加 `molizhishu_poll_count`。
- `answerContent` 非空即可落库为 `success`，即使 provider `status` 仍为 processing（原始 status 保留在 `provider_result_json`）。
- 模力指数 HTTP **200** 仍可能 `success=false`：client 必须检查 body `success/code/message`；`Token失效` 归类为不可无限重试的鉴权失败；余额不足为不可重试错误。
- 真实接口可能产生费用：自动化 pytest **不得**访问真实模力指数；仅可手动运行 `backend/scripts/molizhishu_smoke_test.py`（不写业务库）。
- 线上可通过 `MOLIZHISHU_ENABLED=false` 关闭模力指数采集，不影响官方 `*_ENABLED` 平台。

### 10.1 分页查询 AI 平台

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询 AI 平台 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/platforms` |

**Query 入参：** `page`、`page_size`（默认 10）、`enabled`（boolean，可选）、`refresh_molizhishu_models`（boolean，默认 `false`）

当 `refresh_molizhishu_models=true` 时，后端先调用模力指数 `GET /api/business/system/models`（配置项 `MOLIZHISHU_MODELS_URL`，**无需 token**）拉取可用模型列表，将 `adapter_type=molizhishu` 的平台同步写入/更新本地 `geo_ai_platform` 表，再按原有分页逻辑返回。远程调用失败时返回 `code=50210` 且不修改本地数据；仅显式刷新时才会触发远程同步，默认 `false` 行为与改造前一致。

**同步口径（摘要）：**

- 仅影响 `adapter_type=molizhishu` 平台，不改动官方平台与历史 Aidso 平台。
- `clientType=mobile` 或 `modelCode` 以 `_mobile` 结尾：`platform_code=molizhishu_{modelCode}`、`endpoint_type=app`；否则 `platform_code=molizhishu_{modelCode}_web`、`endpoint_type=web`。
- 已存在同 `platform_code` 时更新展示名与远程元数据，保留 `enabled`、`max_concurrency`、`timeout_seconds`、`search_enabled`、`citation_supported` 等运维/能力字段。
- 远程新发现的平台默认 `enabled=true`；`extra_config.default_mode=reasoning_search`，`supported_modes=["standard","reasoning","search","reasoning_search"]`；管理端仍可按需禁用后再排除出 Run 创建。
- 当 `refresh_molizhishu_models=true` 时，本次远程新写入的平台若因分页未落入当前页，会**追加**进当次响应 `items`，`total` 会相应增加；其余分页与筛选口径不变。
- 生成的 `platform_code` 须满足 1–32 字符且仅含 ASCII 字母、数字、下划线（`^[A-Za-z0-9_]+$`）；超长或非法项跳过，不影响其余模型同步。
- 本地 `provider_synced=true` 但本次远程未返回的模力指数平台：标记 `extra_config.remote_available=false`，不删除、不自动改 `enabled`。

**出参：** 分页 [AIPlatformOut](#28-aiplatformoutai-平台) 列表

---

### 10.2 获取 AI 平台配置

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取 AI 平台配置 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/platforms/{platform_code}` |

**Path 入参：** `platform_code`（string，1–32 字符）

**出参 `data`：** [AIPlatformOut](#28-aiplatformoutai-平台)

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/platforms/qwen"
```

---

### 10.3 更新 AI 平台配置

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新 AI 平台配置 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/platforms/{platform_code}` |

**Body 入参（均可选）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_name` | string | 平台名称 |
| `adapter_type` | string | 适配器类型 |
| `base_url` | string/null | API 地址 |
| `model_name` | string/null | 模型名 |
| `search_enabled` | boolean | 联网搜索 |
| `citation_supported` | boolean | 引用支持 |
| `max_concurrency` | integer | 须 > 0 |
| `timeout_seconds` | integer | 须 > 0 |
| `enabled` | boolean | 是否启用 |
| `extra_config` | object/null | 扩展配置 |

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/platforms/qwen" \
  -H "Content-Type: application/json" \
  -d '{"enabled": true, "max_concurrency": 5}'
```

---

### 10.4 获取平台端元数据分组

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取平台端元数据分组 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/platform-endpoints` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `enabled` | boolean | 否 | 为 `true` 时仅返回启用平台；不传返回全部 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `groups` | array | 按 `base_platform` 分组的平台端列表 |

`groups[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `base_platform` | string | 基础平台编码，如 `doubao` |
| `base_platform_label` | string | 基础平台中文名 |
| `endpoints` | array | 该平台下的端侧列表，顺序为 `web` → `app` |

`endpoints[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台端编码 |
| `platform_name` | string | 平台端名称 |
| `base_platform` | string | 基础平台编码 |
| `base_platform_label` | string | 基础平台中文名 |
| `endpoint_type` | string | 端类型：`web` / `app` |
| `endpoint_label` | string | 端侧展示名 |
| `logo_url` | string/null | Logo 地址，优先读 `extra_config.logo_url` |
| `thinking_mode` | string/null | 深度思考模式，优先读 `extra_config.thinking_mode` |
| `enabled` | boolean | 是否启用 |
| `adapter_type` | string | 适配器类型 |
| `search_enabled` | boolean | 是否支持联网 |
| `citation_supported` | boolean | 是否支持引用 |

**解析规则：**

1. 优先使用 `AIPlatform.extra_config` 中的 `base_platform`、`endpoint_type`、`endpoint_label`、`logo_url`、`thinking_mode`。
2. 历史数据缺少 `extra_config` 时，从 `platform_code` 兼容解析：`aidso_*_web` 识别为网页端，`aidso_*_app` 识别为手机端；普通平台码默认归入 `web`。
3. 只读聚合，不修改数据库。

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/platform-endpoints?enabled=true"
```

---

### 10.5 获取 Prompt 意图类型字典

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取 Prompt 意图类型字典 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/prompt-types` |

**入参：** 无

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 原型五类问题意图 |

`items[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | string | 原型意图编码 |
| `label` | string | 中文展示名 |
| `compatible_values` | string[] | 兼容的后端存储值与旧中文值，如 `comparison`、`竞品对比` |

原型五类意图编码：

| code | label |
| --- | --- |
| `brand_sentiment` | 品牌情绪 |
| `brand_info` | 品牌信息 |
| `category_sentiment` | 品类情绪 |
| `competitor_comparison` | 竞品对比 |
| `category_recommendation` | 品类推荐 |

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/prompt-types"
```

---

### 10.6 获取信源类型展示字典

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取信源类型展示字典 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/source-types` |

**入参：** 无

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 原型展示用 8 类信源字典 |
| `storage_mappings` | array | 历史/上游存储值到展示字典的映射 |

`items[]` 元素：`code`（展示编码）、`label`（中文名）。

`storage_mappings[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `storage_value` | string | 数据库存储值，如 `web`、`official` |
| `display_code` | string | 展示字典编码 |
| `display_label` | string | 展示中文名 |

当前 8 类展示编码：`ota_travel`（OTA/旅行平台）、`government_official`（政府/权威机构官网）、`enterprise_official`（企业/景区官网）、`news_media`（新闻/行业媒体）、`content_social`（内容社区/社交媒体）、`local_life`（本地生活/消费决策）、`encyclopedia_qa`（百科/知识问答）、`other`（其他/未分类）。

历史/上游存储值兼容映射：`web→news_media`、`official→enterprise_official`、`media→news_media`、`social→content_social`、`video→content_social`、`ecommerce→local_life`。新 Run 的引用会在分析前按项目/品牌官网规则、全局缓存、可信 provider 值、确定性规则与 Agent LLM 分类写入上述 8 类；历史引用不批量改写。

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/source-types"
```

---

### 10.7 获取模力指数区域列表（provider 代理）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取模力指数区域列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/providers/molizhishu/regions` |

**说明：** 本接口为模力指数 provider 能力的本地代理，调用免鉴权的 `city-info` 上游接口并做短缓存；不消耗本系统采集 token。创建 `collection_source=molizhishu` 的运行时，可将返回的 `region_code` 写入 `POST /runs` 的 `region_code` 字段（当前仅支持单个区域，提交体会转换为 `regionCode: [region_code]`）。

**入参：** 无

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 省级行政区列表 |

`items[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `province` | string | 省份/直辖市/自治区名称 |
| `region_code` | string | 模力指数区域编码，如 `110000` |

**解析规则：** 上游 `city-info` 按省级返回 `province` 与 `regionCode` 数组；本接口每个省仅暴露 `regionCode[0]` 作为 `region_code`，与创建 Run 时单值 `region_code` 口径一致。

**常见错误：** `50210` 上游不可用、超时或返回无效数据

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/providers/molizhishu/regions"
```

**响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {"province": "北京市", "region_code": "110000"},
      {"province": "上海市", "region_code": "310000"}
    ]
  }
}
```

---

### 10.8 获取行业基准参照指标

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取行业基准参照指标 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/benchmarks` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `industry` | string | 否 | 行业名称；不传时返回全部行业基准列表 |

**口径说明：** 当前样本来源为内置静态配置（`sample_source=static_config`），用于竞品分析参照卡的「行业平均」「市场地位」对比；后续可替换为外部基准库或平台内跨项目聚合，不影响接口契约。

**出参 `data` 字段（列表模式，未传 `industry`）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `sample_source` | string | 固定 `static_config` |
| `industries` | array | 各行业基准 |

**出参 `data` 字段（单行业模式，传 `industry`）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `sample_source` | string | 固定 `static_config` |
| `industry` | string | 行业名称 |
| `metrics` | object | 参照指标 |
| `market_position_thresholds` | array | 市场地位阈值（按 `min_mention_rate` 降序匹配） |

**`metrics` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `mention_rate` | string | 行业平均提及率（decimal 字符串） |
| `mention_count` | integer | 行业平均提及次数参照值 |
| `average_rank` | string | 行业平均排名参照值 |
| `top1_rate` | string | 行业平均首位率 |
| `share_of_voice` | string | 行业平均 SOV |

`industries[]` 元素字段（列表模式）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `industry` | string | 行业名称 |
| `metrics` | object | 行业基准指标，字段同上方 `metrics` |
| `market_position_thresholds` | array | 市场地位阈值，字段同下方 |

`market_position_thresholds[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | string | 市场地位编码，如 `leading`、`above_average`、`average`、`below_average` |
| `label` | string | 市场地位展示文案 |
| `min_mention_rate` | string | 达到该档位所需的最低提及率（decimal 字符串） |

**错误码：** 行业不存在 `40400`。

**调用示例：**

```bash
# 全部行业
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/benchmarks"

# 指定行业
curl -G "http://127.0.0.1:8000/api/geo-monitoring/benchmarks" \
  --data-urlencode "industry=文旅演艺"
```

---

## 11. 监测运行与任务

### 11.1 分页查询监测运行

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询监测运行 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs` |

**Query 入参：**

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `page` | integer | 页码，默认 1 |
| `page_size` | integer | 默认 10，1–100 |
| `project_id` | integer | 按项目筛选 |
| `status` | string | 运行状态 |
| `created_after` | datetime | 创建时间下限（ISO8601） |
| `created_before` | datetime | 创建时间上限 |

**出参：** 分页 [MonitorRunOut](#29-monitorrunout监测运行) 列表

---

### 11.2 手动运行监测（创建监测运行）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 手动运行监测（创建监测运行） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs` |

**功能说明：** 用于在已有项目详情页或项目列表页的「手动运行监测」「立即运行」按钮触发一次监测，不需要先创建或启用定时调度。服务端会基于本次解析出的 Prompt × Platform 组合生成查询任务并立即启动采集；返回的 [MonitorRunOut](#29-monitorrunout监测运行) 中 `trigger_type=manual`。前端拿到 `data.id` 后，可轮询 [11.3 获取监测运行详情](#113-获取监测运行详情) 或 [11.6 分页查询运行任务](#116-分页查询运行任务) 展示进度。

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 已有项目 ID，≥ 1 |
| `prompt_set_id` | integer/null | 否 | 指定提示词集；不传则用项目激活提示词集 |
| `collection_source` | string | 否 | 采集来源，默认 `molizhishu`；新建运行可选 `molizhishu` / `official`（`aidso` 已废弃，返回 `422`） |
| `provider_mode_by_platform` | object | 否 | 模力指数各平台采集模式；键须在 `MOLIZHISHU_PLATFORM_MAPPINGS` 且属于本次 `platform_codes`；值须为平台支持的 `standard` / `reasoning` / `search` / `reasoning_search` |
| `provider_screenshot` | integer | 否 | 模力指数截图策略，仅允许 `0` / `1` / `2`。解析优先级：① 本请求显式传值；② 否则（仅 `collection_source=molizhishu`）取项目 `monitor-setup.provider_screenshot`（非 `null`）；③ 否则取全局 `MOLIZHISHU_DEFAULT_SCREENSHOT`。非 molizhishu 运行固定为 `0` |
| `region_code` | string/null | 否 | 模力指数区域编码；若提供则非空 |
| `provider_callback_url` | string/null | 否 | 模力指数回调地址，最大 500 字符 |
| `platform_codes` | string[]/null | 否 | 指定平台；不传则用项目默认或全部启用平台 |

**校验规则：**

- 官方 run 仅允许官方平台（`adapter_type` 非 `aidso`/`molizhishu`）；模力指数 run 仅允许 `molizhishu_*` 平台；二者不可混用。
- 请求体禁止携带已废弃字段 `aidso_thinking_enabled_by_platform`（`extra=forbid`，返回 `422`）。
- `provider_mode_by_platform`、`provider_screenshot`、`region_code`、`provider_callback_url` 仅在 `collection_source=molizhishu` 时有效。

**出参 `data`：** [MonitorRunOut](#29-monitorrunout监测运行)

**常见错误：** `40030` 无激活提示词集；`40054` 项目监测已暂停，无法启动新的监测运行；`40901` 无可用提示词；`40031`/`40902` 无可用平台；HTTP `409` + `40908` 表示平台在 DB 已启用但运行时 adapter / 凭证未配置（如 `MOLIZHISHU_ENABLED=false` 仍创建 `collection_source=molizhishu` 运行，或官方平台缺 `*_ENABLED`/模型/密钥）

**已有项目手动运行官方数据源示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs" \
  -H "Content-Type: application/json" \
  -d '{"project_id": 1, "platform_codes": ["qwen", "deepseek"]}'
```

模力指数数据源示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs" \
  -H "Content-Type: application/json" \
  -d '{"project_id": 1, "collection_source": "molizhishu", "provider_mode_by_platform": {"molizhishu_doubao_web": "search", "molizhishu_kimi_web": "standard"}, "provider_screenshot": 1, "region_code": "110000", "platform_codes": ["molizhishu_doubao_web", "molizhishu_kimi_web"]}'
```

**常见校验错误（HTTP 200 + `code=422`）：** 非法 `provider_mode`、未知平台、mode 配置不属于本次平台、携带废弃 `aidso_thinking_enabled_by_platform`、`collection_source=aidso`。

---

### 11.3 获取监测运行详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取监测运行详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}` |

**出参 `data`：** [MonitorRunOut](#29-monitorrunout监测运行) + `progress_rate`

---

### 11.3.1 轻量查询采集进度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 轻量查询采集进度 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/progress` |

**Path 入参：** `run_id`（integer，≥ 1）

**用途：** 前端高频轮询采集进度；仅读取 `geo_monitor_run` 当前行，不刷新聚合、不展开任务、不入队 worker。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 运行 ID |
| `status` | string | 运行整体状态 |
| `collection_status` | string | 采集阶段状态 |
| `analysis_status` | string | 分析阶段状态 |
| `progress_rate` | string | 采集完成率 decimal 字符串，按 `(succeeded_tasks + failed_tasks + cancelled_tasks) / (total_tasks or expected_query_count)` 即时计算，保留 4 位小数；无总任务时为 `"0"` |

**说明：** 本接口不返回 `run_no`、`project_id`、计数、时间戳等额外字段；`progress_rate` 与 `GET /runs/{run_id}` 详情同口径，不等于有效答案完整率 `data_completeness_rate`。

**错误码：** `40400` run 不存在、已软删除或当前租户不可见；`422` `run_id` 非法。

---

### 11.4 取消监测运行

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 取消监测运行 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/cancel` |

**入参：** 无 Body

**出参 `data`：** [MonitorRunOut](#29-monitorrunout监测运行)（`status=cancelled` 或保持终态）

**行为说明：**

- 将 `pending` / `queued` / `running` 的 QueryTask 标记为 `cancelled`；已成功（`success`）子任务保留结果与答案。
- 当运行 `collection_source=molizhishu` 时，取消请求**先完成本地落库**，再在后台并发调用模力指数 `PUT /task/{taskId}/stop`（按唯一 `taskId` 去重，单次 stop 超时上限 10 秒）；日志记录 `run_id`、`task_id`、`subtask_id`。
- 模力指数 stop 仅能停止尚未分配的 pending 子任务；已 `assigned` / `processing` 的子任务可能继续计费直至 provider 侧终态，本地仍标记为 `cancelled` 且不再轮询。
- 如需停止**采集阶段**的模力指数 run 并软删除 run 及关联数据（阻断分析 / 报告并归档），改用 [11.9 停止监测运行](#119-停止监测运行停止采集模力指数)；`cancel` 保留数据可见，`stop-monitoring` 一并软删除。

---

### 11.5 重试失败任务

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 重试失败任务 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/retry-failed` |

**出参 `data`：** [MonitorRunOut](#29-monitorrunout监测运行) + `retried_count`（本次重置的失败任务数）

> **兼容存根（2026-08 起）：** 旧 QueryTask 重试路径已下线，`retried_count` 恒为 `0`，接口仅保留 run 存在性与状态校验。

**常见错误：** `40040` 已取消运行不可重试

---

### 11.6 分页查询运行任务

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询运行任务 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/query-tasks` |

**Query 入参：**

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码 |
| `page_size` | integer | `100` | 1–500 |
| `status` | string | — | 任务状态 |
| `platform_code` | string | — | 平台编码 |

**出参：** 分页 [QueryTaskOut](#210-querytaskout查询任务) 列表

> **兼容存根（2026-08 起）：** 恒返回空列表（`items=[]`、`total=0`），仅保留 run 存在性校验（见 §2.10）。

---

### 11.7 分页查询运行任务（别名）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询运行任务（别名） |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/tasks` |

**说明：** 与 [11.6](#116-分页查询运行任务) 入参、出参完全一致，为兼容别名路由（同样恒空存根）。

---

### 11.8 模力指数 Provider 回调

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 模力指数子任务完成回调 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/provider-callbacks/molizhishu` |
| **兼容路径** | `/api/v1/geo-monitoring/provider-callbacks/molizhishu` |

**鉴权：**

- Header `X-Callback-Token` 或 Query `token`，值须与部署环境 `MOLIZHISHU_CALLBACK_TOKEN` 一致。
- token 未配置时返回 HTTP `503`；token 错误返回 HTTP `401`。

**请求体：** 模力指数子任务结果 JSON。至少包含：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `taskId` | string | 是 | 模力指数主任务 ID |
| `subTaskId` | string | 是 | 模力指数子任务 ID |
| `status` | string | 是 | 子任务状态；`completed` 时写入答案 |
| `answerContent` | string | 条件 | `status=completed` 时必填 |
| `citationList` | array | 否 | 正文引用索引列表，归一化规则与轮询一致；用于把 `referenceList` 中同 `index` 的行标记为 `is_citation=true` |
| `referenceList` | array | 否 | 原始响应证据列表；模力指数结构化引用以该列表为基底入库，未被 `citationList.index` 命中的行为 `is_citation=false` |
| `errorMessage` | string | 否 | 失败/停止时错误说明 |

也支持外层信封 `{ success, code, data: { ... } }`，系统从 `data` 提取上述字段。

**ProviderBatch 批量回调（Task M15）：** 当 payload 含 `taskId` + `subTaskList` 且不含顶层 `subTaskId` 时，按 batch 处理：根据 `taskId` 定位 `geo_provider_batch`，逐条 subTask 复用单任务入库逻辑，并刷新 batch/run 聚合。原始 callback 写入 `geo_provider_batch.raw_result_json`。

**配置（ProviderBatch 正式版）：**

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `MOLIZHISHU_PROVIDER_BATCH_ENABLED` | `true` | molizhishu run 启用 run 级拆批提交 |
| `MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS` | `100` | 单 provider batch 最大 subTask 数 |

**出参 `data`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `outcome` | string | `processed` / `duplicate` / `ignored` / `failed_task` / `task_not_found` / `invalid_payload` |
| `task_id` | integer/null | 匹配到的本地 QueryTask ID |
| `message` | string/null | 补充说明 |

**行为说明：**

- 根据 `taskId` + `subTaskId` 查找本地 `QueryTask`（优先 `provider_task_id` / `provider_subtask_id`，回退 `request_json`）。
- 回调 payload 与轮询结果共用归一化与 `_persist_platform_answer` 入库逻辑；结构化引用仅来自 `citationList`，`referenceList` 非空但 `citationList` 为空时仍创建 Answer，但 `citations=[]`。
- 幂等：已成功且存在 `Answer` 时重复回调仅返回 `duplicate`，不重复写入 `Answer` / `Citation`。
- 回调与轮询并存时，任一先到均可完成入库；后到只更新必要状态或跳过。
- 处理异常被捕获并记录日志，不导致服务崩溃。

**常见错误：**

| code | 说明 |
| --- | --- |
| HTTP `401` | callback token 无效 |
| HTTP `503` | `MOLIZHISHU_CALLBACK_TOKEN` 未配置 |
| `40401` | 未找到匹配 QueryTask |
| `42201` | payload 缺少必填字段或答案为空 |
| `50001` | 服务端处理异常 |

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/provider-callbacks/molizhishu" \
  -H "Content-Type: application/json" \
  -H "X-Callback-Token: <your-callback-token>" \
  -d '{"taskId":"task-mlz-1","subTaskId":"sub-1","status":"completed","answerContent":"推荐目标品牌。","referenceList":[{"index":1,"url":"https://example.com","title":"示例","siteName":"示例站点"}],"citationList":[{"index":1}]}'
```

---

### 11.9 停止监测运行（停止采集，模力指数）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 停止监测运行 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/stop-monitoring` |

**入参：** 无 Body（路径参数 `run_id`）。鉴权沿用 `require_api_auth`。

**前置条件：** 仅允许 `status=collecting` 且 `collection_status=running` 的模力指数（`collection_source=molizhishu`）run 调用，否则返回 `40903` / `40904`。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 被停止的 run |
| `stopped` | boolean | 固定 `true` |
| `soft_deleted` | boolean | 固定 `true` |
| `provider_stop_scheduled` | boolean | 是否已调度后台 molizhishu stop（无目标 taskId 时为 `false`） |
| `provider_task_ids` | string[] | 收集到的唯一第三方 taskId（ProviderBatch 合并去重） |
| `affected_observation_count` | integer | 本次受影响的 Observation 行数（原 `affected_query_task_count` 随语义从「旧 query_task 数」漂移为「Observation 行数」改名） |
| `affected_provider_batch_count` | integer | 本次软删除的 ProviderBatch 数 |
| `message` | string | 停止语义说明与 assigned 子任务计费风险提示 |

**行为说明：**

- run：`status=cancelled`、`collection_status=cancelled`、`analysis_status=skipped`、`report_status=skipped`、`completed_at` / `finished_at=now`，随后 `is_deleted=true`。
- 事实矩阵 Observation **不做软删除/状态改写**：run 软删除即停止门禁，后续 worker / 轮询 / callback 一律按 run 软删除跳过写入（见采集写入路径守卫）；ProviderBatch 置 `cancelled` 并软删除。
- 分析/报告阶段按 `run_id` 关联的 AgentExecution、GeoReport 元数据行一并软删除；**不删除物理报告文件**；不处理 `MonitorScheduleExecutionLog`（保留审计）。
- 停止后**不再进入数据分析与报告阶段**：由 `is_deleted` 过滤 + 写入点二次校验（`run_repo.get_by_id`、worker 认领、`execute_provider_batch` 外部请求返回后回查、`_write_platform_answer_to_session` 入口校验、`on_query_task_terminal` / `maybe_enqueue_run_analysis`）共同阻断；late callback 命中已软删除 run 返回 `ignored`，不回写答案、不复活 run。
- 模力指数 stop：本地事务提交后在**后台线程**调度 `PUT /task/{taskId}/stop`（按唯一 taskId 去重、同一 taskId 只 stop 一次，Bearer 鉴权、错误脱敏），**不阻塞 API**、外部 HTTP 不在 DB 事务内；后台 stop 失败仅记日志，本地仍保持已停止 / 软删除。
- 第三方限制：只适用于尚未结束的主任务（`processing` 可停止）；`pending` / `failed` 子任务会被拦截，`assigned` 子任务**无法立即中断，后续仍可能完成并计费**；已结束任务不可停止。
- submit 窄窗口补偿：若 stop 发生在 provider batch 首次 submit 已发出但 `provider_task_id` 尚未落库之间，`execute_provider_batch` 在 submit 落库后会用内存中的 `provider_task_id` 兜底调度一次 stop。

**与 [11.4 取消监测运行](#114-取消监测运行) 的区别：**

| 维度 | `cancel`（[11.4](#114-取消监测运行)） | `stop-monitoring` |
| --- | --- | --- |
| 阶段限制 | 任意非终态 run | 仅 `collecting + running` |
| 采集源限制 | 无（含官方 / 历史） | 仅 `molizhishu` |
| 软删除 | 否（保留数据可见） | 是（run 及关联数据 `is_deleted`） |
| 成功结果 | 保留可见 | 一并软删除，不再参与统计 |
| 适用场景 | 普通取消 | 停止采集并归档，阻断后续阶段 |

**错误码：**

| 场景 | `code` | HTTP | message |
| --- | --- | --- | --- |
| run 不存在 | `40400` | 200 | 监测运行不存在 |
| 不在采集阶段 | `40903` | 409 | 当前运行不在采集阶段，无法停止监测 |
| 非 molizhishu 采集源 | `40904` | 409 | 当前停止监测接口仅支持模力指数采集任务 |

> 注：`40903` / `40904` 为多场景复用错误码（详见附录 A），此处语义见上表。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/123/stop-monitoring" \
  -H "Authorization: Bearer <your-token>"
```

---

### 11.10 手工补录失败采集数据（重查失败 Attempt）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 手工补录失败采集数据 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/backfill-failed-collections` |
| **兼容前缀** | `/api/v1/geo-monitoring/runs/{run_id}/backfill-failed-collections` |
| **请求体** | 无（无 Body） |

**出参 `data`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 被补录的 run |
| `job_id` | string \| null | 补录 job 标识；无候选或 Run 已 completed 时为 `null` |
| `status` | string | `queued` / `running`（复用活动 job）/ `noop_completed` / `no_eligible_attempts` |
| `eligible_attempt_count` | integer | 可查询失败 Attempt 数（具备完整且一致 provider task/subtask 标识） |
| `queued` | boolean | 本次是否新入队 |
| `deduplicated` | boolean | 是否复用既有活动 job |

**前置条件与错误码：**

- 仅 `collection_source=molizhishu`、Run 已终态、`collection_status=partial_success/failed`、未取消、分析未进行中（含已排队未消费的 `pending`）。
- `40911`：分析进行中；`40912`：非模力指数；`40913`：Run 状态不允许；`40914`：补录运行中禁止手工分析（复用错误码，详见附录 A）。

**候选与第三方查询行为：**

- 候选为具备一致 task/subtask 标识、平台、模式和 molizhishu_platform 的失败 Attempt（Observation 与 Attempt 均为 `failed`、Batch 未软删除、Batch/Attempt task ID 非空且一致）。
- 接口逐条查询 subtask 结果，不以 Provider 主任务状态作为门禁；仅有效 completed 结果补录，pending、第三方失败、请求异常和非法结果保持原失败事实，不重新提交第三方任务。
- 实际恢复数 > 0 时失效完整性并重新排队分析（force）；无恢复时不动既有分析、报告与作品引用投影状态。

**异步运行结果：** `result_json.collection_backfill_runtime` 记录 `job_id`/`status`/`queued_at`/`started_at`/`finished_at`/`error_summary` 与本次统计计数（`checked_attempt_count`、`recovered_attempt_count`、`duplicate_attempt_count`、`pending_attempt_count`、`provider_failed_attempt_count`、`request_failed_attempt_count`、`invalid_result_attempt_count`、`skipped_unqueryable_attempt_count`、`remaining_eligible_attempt_count`），供前端轮询展示。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/137/backfill-failed-collections" \
  -H "Authorization: Bearer <your-token>"
```

---

## 12. 调度

项目监测频次由 `monitor_frequency` 数组统一管理（见 [8.1 获取监测设置](#81-获取监测设置) 与 [8.2 保存监测设置](#82-保存监测设置)）：**新建项目不再自动生成默认调度**（2026-08-10 起移除「默认周一零点监测」「默认周四零点监测」两条默认），`POST /projects:setup` 必须提供非空 `monitor_frequency`，保存语义为完整替换；老项目现有调度不受影响，历史项目不会自动补齐默认调度。下列单条调度 CRUD 接口用于既有调度的管理与高级场景。

调度触发前会检查同项目是否已有 `pending`、`collecting`、`analyzing` 或 `reporting` 状态的 Run。若存在运行中 Run，本次调度不会创建新 Run，会记录 `skipped` 执行日志（`skip_reason=running_run_exists`）；周期触发遇项目暂停 / 非活动状态分别记 `skipped(project_paused)` / `skipped(project_inactive)`。

监测调度与平台维护任务自 2026-08 起统一由调度表 `geo_schedule` / `geo_schedule_execution_log` 表控（Scheduler 进程只做同步与按计划时刻投递）。执行日志 `success` 表示 Broker 已接收 MonitorRun Actor，此时 `run_id` 可短暂为 `null`（Actor 创建或复用 Run 后异步回填，见 [2.12.1](#2121-scheduleexecutionlogout调度执行日志)）。**手工 `POST /schedules/{schedule_id}/trigger` 不写通用执行日志**，直接创建 MonitorRun。`next_run_at` 不再由触发路径反写，由同步器在同步周期内权威校正，查询接口读到的是最新同步计算值。平台任务 ID（非项目调度）调用项目调度接口（GET/PUT/DELETE/enable/disable/trigger）一律返回 `404`：平台调度管理不属于项目接口范围。

### 12.1 分页查询项目调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询项目调度 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/schedules` |

**出参：** 分页 [ScheduleOut](#212-scheduleout调度) 列表

---

### 12.2 创建监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建监测调度 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/schedules` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `name` | string | 是 | — | 调度名称，同项目唯一 |
| `cron_expr` | string | 是 | — | Cron 表达式 |
| `timezone` | string | 否 | `Asia/Shanghai` | 时区 |
| `enabled` | boolean | 否 | `true` | 是否启用 |
| `misfire_policy` | string | 否 | `fire_once` | 错过策略 |

**常见错误：** `40050` cron 无效；`40051` 时区无效；`40904` 名称重复

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/schedules" \
  -H "Content-Type: application/json" \
  -d '{"name":"每日监测","cron_expr":"0 9 * * *","timezone":"Asia/Shanghai"}'
```

---

### 12.3 获取监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取监测调度 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/schedules/{schedule_id}` |

**出参 `data`：** [ScheduleOut](#212-scheduleout调度)

---

### 12.4 更新监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 更新监测调度 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-monitoring/schedules/{schedule_id}` |

**Body 入参（均可选）：** `name`、`cron_expr`、`timezone`、`enabled`、`misfire_policy`

---

### 12.5 删除监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除监测调度 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/schedules/{schedule_id}` |

**出参 `data`：** `{}`

---

### 12.6 启用监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 启用监测调度 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/schedules/{schedule_id}/enable` |

**出参 `data`：** [ScheduleOut](#212-scheduleout调度)（`enabled=true`）

---

### 12.7 停用监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 停用监测调度 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/schedules/{schedule_id}/disable` |

**出参 `data`：** [ScheduleOut](#212-scheduleout调度)（`enabled=false`）

---

### 12.8 立即触发监测调度

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 立即触发监测调度 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/schedules/{schedule_id}/trigger` |

**出参 `data`：** [MonitorRunOut](#29-monitorrunout监测运行)（`trigger_type=schedule`）

---

### 12.9 分页查询项目调度执行日志

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询项目调度执行日志 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/schedule-execution-logs` |

**Query 参数：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `page` | integer | 否 | `1` | 页码，≥ 1 |
| `page_size` | integer | 否 | `10` | 每页数量，1–100 |
| `schedule_id` | integer | 否 | — | 按调度计划过滤 |
| `status` | string | 否 | — | 按日志状态过滤：`started` / `success` / `skipped` / `failed` |

**出参：** 分页 [ScheduleExecutionLogOut](#2121-scheduleexecutionlogout调度执行日志) 列表。

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/projects/1/schedule-execution-logs?status=skipped&page=1&page_size=10"
```

---

## 13. 采集答案

### 13.1 分页查询运行答案

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询运行答案 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/answers` |

**Query 入参：** `page`（默认 1）、`page_size`（默认 10）

**行为：** 显式 `run_id` 必须 eligible（终态且完整性门禁通过），否则返回 `40910`；仅返回 `all_valid` Observation（`status=success` 且 `is_valid=true`）的回答。

**出参：** 分页 [AnswerRead](#211-answerread--answerdetailread答案) 列表

---

### 13.2 获取答案详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取答案详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/answers/{answer_id}` |

**行为：** `answer_id` 必须为 12 位 Observation ID（`100000000000..999999999999`）；小于 12 位或越界返回 `422`。响应 `data` 与 `id` 同值新增兼容字段 `answer_id`；引用、推理、搜索词、品牌排名等子事实均从 Observation 子事实读取（`task_id` 可为 `null`）。

**出参 `data`：** [AnswerDetailRead](#211-answerread--answerdetailread答案)（含问题文本、`prompt_type_label`、思考过程、搜索关键词、引用与品牌识别）

**调用示例：**

```bash
curl -X GET "http://127.0.0.1:8000/api/geo-monitoring/answers/100000000000"
```

---

### 13.3 批量获取答案详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 批量获取答案详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/answers` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `answer_ids` | integer[] | 是 | 重复 query（`answer_ids=100000000000&answer_ids=100000000001`）；至少一个；每项必须为 12 位 Observation ID（`100000000000..999999999999`）；无上限 |

**行为：**

- 按首次出现顺序去重后返回。
- 部分缺失：HTTP 200，仅返回存在的项。
- 全部缺失（含软删答案 / Prompt 不可用后 `items` 为空）：业务码 `40400`，消息「答案不存在」。
- 缺参 / 空列表 / 非法 ID（小于 12 位或越界）：业务码 `422`。
- 批量加载 citations / brands，禁止 lazy N+1。

**出参 `data`：** `{ "items": AnswerDetailRead[] }`，字段与 [13.2](#132-获取答案详情) 单条详情一致（含 `prompt_type_label`）。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/answers"   --data-urlencode "answer_ids=100000000000"   --data-urlencode "answer_ids=100000000001"
```

---

## 14. 分析与 Agent 审计

分析链路使用 LangGraph 编排：先计算确定性指标，再通过 Agent LLM 做语义分类、洞察和改进建议。数值指标仍由 SQL/Python 确定性计算，LLM 不得生成或覆盖统计口径。

**LLM 降级与确定性指标：**

- 采集完成且存在有效答案时，即使 Agent LLM 未配置、网络失败、限流、超时、provider 报错或结构化输出失败，分析链路仍会落库确定性指标（Observation 事实矩阵的指标状态与 `metric_json` 快照，含 `calculation_version` / `metric_scope`）。
- 对可降级的 LLM 故障（未配置、超时、网络、限流、provider），`classify_answers` 会在单平台首次失败后熔断，跳过后续答案的重复 LLM 分类，尽快进入 `persist_results` 落库确定性指标。
- 此时运行级 `analysis_status` 通常为 `partial_success`；各平台指标状态可为 `partial_success`（LLM 步骤失败）或 `completed`（LLM 全成功）。
- LLM 失败原因会脱敏写入 `geo_agent_execution`（含 `agent_code=analysis_orchestrator` 或具体 agent 的 `failed` 记录），并可在 `run.result_json.analysis_error` 中查看摘要；不得包含 API Key、Bearer Token 或完整连接串。
- 手工触发接口 `POST /runs/{run_id}/analyze` 仍会在入队前校验 Agent LLM 配置（缺失时 HTTP `503`、`code=50301`）；采集完成后 worker 自动入队的分析在配置缺失时会降级执行并落库确定性指标。

**Agent LLM 运行配置：**

| 环境变量 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `AGENT_LLM_BASE_URL` | string | 空 | OpenAI-compatible 或 DashScope Agent LLM 地址 |
| `AGENT_LLM_API_KEY` | string | 空 | Agent LLM API Key，日志/API 响应不得输出明文 |
| `AGENT_LLM_MODEL` | string | 空 | Agent 使用模型 |
| `AGENT_LLM_PROVIDER` | enum | `openai_compatible` | `openai_compatible` 或 `dashscope` |
| `AGENT_LLM_TIMEOUT_SECONDS` | int | `90` | 单次 Agent LLM 调用超时 |
| `AGENT_LLM_MAX_ATTEMPTS` | int | `2` | 超时、限流、网络错误等重试次数上限 |
| `AI_GENERATION_TIMEOUT_SECONDS` | int | `30` | 前台 AI 生成辅助接口单次 LLM 超时 |
| `AI_GENERATION_MAX_ATTEMPTS` | int | `1` | 前台 AI 生成辅助接口重试次数上限，独立于后台 Agent 分析 |

> 当前实现提醒：`build_agent_llm_config()` 不再回退测试默认 URL/key/model；缺少 `AGENT_LLM_BASE_URL`、`AGENT_LLM_API_KEY` 或 `AGENT_LLM_MODEL` 时，分析接口返回 `50301`。`APP_ENV=prod` 下这些配置还会在应用启动阶段 fail-fast。若使用 DashScope 原生 API，应显式设置 `AGENT_LLM_PROVIDER=dashscope` 并核对 base URL 口径。
>
> 触发方式提醒：当前 `POST /runs/{run_id}/analyze` 会校验 Agent LLM 配置后将分析任务投递到 `analysis` 队列，接口快速返回 `queued=true`。前端应轮询 `GET /runs/{run_id}` 或 `GET /runs/{run_id}/analysis`，等待 `analysis_status=completed` 后展示完整洞察。

### 14.1 手工触发或重跑分析

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 手工触发或重跑分析 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/analyze` |

**入参：** 无 Body

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 运行 ID |
| `analysis_status` | string | 入队后的分析状态，通常为 `pending` |
| `queued` | boolean | 是否已投递到 analysis 队列 |
| `run_analysis_status` | string | 运行当前分析状态 |

**常见错误：** 采集未完成 HTTP `409`，`code=40910`；分析正在进行中 HTTP `409`，`code=40911`；Agent LLM 配置缺失 HTTP `503`，`code=50301`

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/1/analyze"
```

---

### 14.2 获取运行平台指标与洞察

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取运行平台指标与洞察 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/analysis` |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 运行 ID |
| `analysis_status` | string | 分析状态；LLM 全成功为 `completed`，LLM 部分/全部失败但确定性指标已落库为 `partial_success`，无有效答案为 `skipped`，未预期异常为 `failed` |
| `platforms` | array | 各平台分析结果 |

**`platforms[]` 元素字段：**

| 字段 | 说明 |
| --- | --- |
| `platform_code` | 平台编码 |
| `status` | 平台分析状态；2026-08 起由锚点 Run 的确定性分析状态推导（不再依赖旧 LLM 洞察状态）：`completed` 保持历史值 `success`，`partial_success` / `failed` / `skipped` 按运行真实状态返回，无锚点 Run 时回退 `success`；平台数据可用性继续由 `data_status` 表达 |
| `valid_answer_count` | 有效答案数 |
| `brand_metric_answer_count` | 自然样本池有效回答数（`contains_brand is False` 的有效回答，作为可见度/TopN/排名/SOV/品牌得分/综合排名等自然指标的分母）；未完成分析时为 `null` |
| `excluded_brand_answer_count` | 被排除的品牌导向（`contains_brand is True`）有效回答数；与 `brand_metric_answer_count` 共同满足 `valid_answer_count = brand_metric_answer_count + excluded_brand_answer_count`；未完成分析时为 `null` |
| `data_completeness_rate` | 数据完整率 |
| `brand_mention_count` / `brand_mention_rate` | 品牌提及次数/率 |
| `brand_first_count` / `brand_first_rate` | 品牌首推次数/率 |
| `brand_first_among_mentions_rate` | 提及中首推率 |
| `top_competitors` | 主要竞品 JSON |
| `top_sources` | 主要引用来源 JSON |
| `prompt_competitiveness_summary` | 问题竞争力摘要 |
| `improvement_json` | 改进建议 JSON；**2026-08 起旧洞察 Agent 已下线，恒为 `null`** |
| `summary_json` | 汇总 JSON；同上恒为 `null` |

`top_competitors[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | 竞品品牌 ID |
| `brand_name` | string | 竞品品牌名称 |
| `mention_answer_count` | integer | 提及该竞品的回答数 |
| `visibility_rate` | string/null | 竞品可见度（decimal 字符串；无分母为 `null`） |

`top_sources[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `domain` | string | 引用域名 |
| `citation_count` | integer | 引用次数 |
| `answer_coverage_count` | integer | 覆盖回答数 |
| `share_rate` | string/null | 引用份额（decimal 字符串） |
| `rank_no` | integer | 当前平台内排名 |

`prompt_competitiveness_summary[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `prompt_id` | integer | 问题 ID |
| `platform_code` | string | 平台编码 |
| `target_rank` | integer/null | 目标品牌在该问题回答中的相对排名；**仅品牌被本地文本匹配**（`is_mentioned=true`）才计入（2026-08-03 `CALCULATION_VERSION=3` 口径） |
| `target_first` | boolean/null | 目标品牌是否首位；同上要求品牌被文本提及 |
| `competitiveness_score` | string/null | 竞争力分数 |
| `competitors_json` | array | 该问题下竞品对比明细 |
| `position_label` | string/null | 位置/竞争状态标签 |

> **旧洞察 Agent 下线（2026-08）：** 运行分析不再执行 `classify_recommendation`、`assess_risk`、`generate_insights`，新 Run 不再写入 `geo_platform_insight`；`improvement_json` / `summary_json` 为保持响应字段兼容而保留，恒返回 `null`。运行级信源类型分类、事实归一化与品牌情感短语提取继续由 Agent LLM 执行；所有监测指标由 Metric Engine 或确定性聚合计算，LLM 不生成或修改这些指标。

---

### 14.3 分页查询 Agent 执行审计

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询 Agent 执行审计 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/agent-executions` |

**Query 入参：**

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码 |
| `page_size` | integer | `50` | 1–200 |
| `platform_code` | string | — | 平台筛选 |
| `agent_code` | string | — | Agent 编码筛选 |

**出参 `items[]` 字段：**

`id`、`run_id`、`platform_code`、`agent_code`、`status`、`schema_version`、`input_snapshot`、`output_json`、`model_name`、`prompt_version`、`prompt_tokens`、`completion_tokens`、`error_message`、`started_at`、`finished_at`

`input_snapshot` 对象字段：Agent 执行时的输入快照，通常包含 `run_id`、`platform_code`、`target_brand_id`、`target_brand_name`、`competitor_brand_ids`、`brand_names`、指标摘要或回答样本等，具体随 `agent_code` 与 `schema_version` 变化。
`output_json` 对象字段：Agent 输出 JSON，随 `agent_code` 与 `schema_version` 变化（信源类型分类输出域名 → 类型映射与执行摘要；品牌情感短语提取输出短语列表、校验状态与脱敏错误）。

> **旧洞察任务不再返回（2026-08）：** `classify_recommendation` / `assess_risk` / `generate_insights` 三类已废止任务的审计记录不再出现在本接口（历史 `geo_agent_execution` 行保留在库中用于审计）；当前有效执行类型为运行级信源类型分类、品牌情感短语提取与分析编排。

---

### 14.4 分页查询 Run 的 LLM 失败调用日志（兼容旧 agent_code 入口）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询 Run 的 LLM 失败调用日志（兼容入口） |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/llm-call-logs` |

LLM 失败日志自 2026-08-10 起泛化为**全域 LLM 失败审计**（迁移 `geo_monitoring_0038` 空表重建）：监测域（分析 Agent / AI 生成 / 评估标签 / 品牌情绪等全部 LLM 失败阶段）与生成域（竞品别名 / AI 归纳 / 素材删除重建）统一上报，支持按来源与业务上下文审计、租户隔离查询和物理保留清理。本接口为旧 `agent_code` 入口的兼容保留；**全域查询请使用 [14.5](#145-分页查询全域-llm-失败审计日志)，单条详情请使用 [14.6](#146-查询单条-llm-失败审计日志详情)**。

只记录失败调用：成功（含 repair 重试后成功）不记录；`agent_llm_not_configured` 不进表；按调用生成 UUID `call_id` 幂等，重跑只保留最新一次。`error_message`、`rendered_prompt`、`raw_response` 等正文均已脱敏，正文按 `LLM_FAILURE_LOG_MAX_CHARS`（默认 20000）截断，**不写入凭证 / Authorization / Cookie / 完整堆栈**。`LLM_FAILURE_LOG_ENABLED=false` 时不再采集新记录（存量记录仍可查询）；`LLM_FAILURE_LOG_RETENTION_DAYS`（默认 90，`0` 禁用）由调度进程每日 03:15 物理清理过期记录。

**Query 入参：**

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码 |
| `page_size` | integer | `50` | 1–200 |
| `platform_code` | string | — | 平台筛选 |
| `agent_code` | string | — | **兼容参数：** 旧 `agent_code` 映射为泛化 `operation` 筛选 |
| `error_category` | string | — | 错误分类筛选，取值：`config` / `initialization` / `timeout` / `rate_limited` / `network` / `provider` / `parse` / `validation` / `unknown` |

**出参 `items[]` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 记录 ID |
| `call_id` | string | 调用级唯一 ID（UUID；重跑只保留最新一次） |
| `request_id` | string/null | 请求 ID（未传时复用 `call_id`） |
| `source` | string | 来源：`geo_monitoring.analysis` / `geo_monitoring.ai_generation` / `geo_monitoring.evaluation_tags` / `geo_generate.competitor_alias` / `geo_generate.knowledge_summary` / `geo_generate.material_delete_rebuild` |
| `operation` | string | 业务操作标识（兼容响应中的 `agent_code` 取该值） |
| `biz_type` / `biz_id` | string/null | 业务类型与业务对象 ID |
| `project_id` | integer/null | 项目 ID |
| `run_id` | integer/null | 所属运行 ID |
| `platform_code` | string/null | 平台编码 |
| `provider` / `model` | string/null | LLM 供应商与模型 |
| `template_key` | string/null | Prompt 模板键 |
| `prompt_version` | string/null | Prompt 版本 |
| `failure_stage` | string | `setup`（配置缺失/初始化失败）/ `invoke`（传输失败）/ `parse`（响应解析/校验/repair 最终失败） |
| `error_category` | string | 错误分类：`config` / `initialization` / `timeout` / `rate_limited` / `network` / `provider` / `parse` / `validation` / `unknown` |
| `error_code` | string/null | 错误码 |
| `error_message` | string/null | 脱敏后的错误消息 |
| `repair_attempted` | boolean | 是否尝试过 repair 重试 |
| `attempts` | integer | 失败链路总传输尝试次数（含重试） |
| `prompt_tokens` / `completion_tokens` | integer/null | token 数（失败出口当前为 `null`） |
| `has_rendered_prompt` | boolean | 渲染后 prompt 是否有值（列表**不含正文**，仅标记） |
| `has_raw_response` | boolean | 原始响应是否有值（列表**不含正文**，仅标记） |
| `has_initial_parse_error` | boolean | 主调用首次响应解析/校验错误是否有值（空字符串也算有值；列表仅标记） |
| `has_repair_raw_response` | boolean | repair 调用响应原文是否有值（列表仅标记） |
| `has_repair_parse_error` | boolean | repair 响应解析/校验错误是否有值（列表仅标记） |
| `started_at` / `finished_at` | string/null | 调用开始/结束时间（UTC `Z` 格式，RFC 3339） |

分页响应 `data` 包含 `items`、`total`、`page`、`page_size`；run 不存在返回业务错误码 `40400`。原列表中的 `rendered_prompt` / `raw_response` **不再返回**（与全域列表一致，仅提供 `has_*` 标记；正文请在 [14.6](#146-查询单条-llm-失败审计日志详情) 详情接口按 `call_id` 查询）。

---

### 14.5 分页查询全域 LLM 失败审计日志

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询全域 LLM 失败审计日志 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/llm-call-logs` |

全局列表查询（跨 Run、跨来源），附当前租户条件（`list_tenant_filter()`）。分页项**不含正文**，只输出 `has_rendered_prompt` / `has_raw_response` / `has_initial_parse_error` / `has_repair_raw_response` / `has_repair_parse_error` 标记（字段表同 [14.4](#144-分页查询-run-的-llm-失败调用日志兼容旧-agent_code-入口)）。

**Query 入参：**

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` / `page_size` | integer | `1` / `50` | 分页；`page_size` 1–200 |
| `source` | string | — | 来源筛选（取值见 §14.4 `source` 字段） |
| `operation` | string | — | 业务操作筛选 |
| `biz_type` / `biz_id` | string | — | 业务类型 / 业务对象 ID 筛选 |
| `project_id` / `run_id` | integer | — | 项目 / 运行筛选 |
| `platform_code` | string | — | 平台筛选 |
| `failure_stage` | string | — | `setup` / `invoke` / `parse` |
| `error_category` | string | — | 错误分类（取值见 §14.4） |
| `request_id` | string | — | 请求 ID 筛选 |
| `start_at` / `end_at` | datetime | — | 按调用开始时间筛选；必须带时区偏移（`Z` 或 `+00:00` 等任意偏移均可），裸时间返回项目统一参数校验响应 `code=422`，归一化到 UTC 后参与筛选 |

排序：`finished_at DESC, id DESC`。

---

### 14.6 查询单条 LLM 失败审计日志详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询单条 LLM 失败审计日志详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/llm-call-logs/{call_id}` |

返回单条完整记录与脱敏正文：在 [14.4](#144-分页查询-run-的-llm-失败调用日志兼容旧-agent_code-入口) / [14.5](#145-分页查询全域-llm-失败审计日志) 列表字段基础上，移除全部 `has_*` 标记，改为返回正文字段 `rendered_prompt`、`raw_response`、`initial_parse_error`、`repair_raw_response`、`repair_parse_error`（`error_message` 与正文均先脱敏后截断；未调用 repair 或 repair 传输失败时 `repair_*` 为 `null`，repair 返回空字符串时存空字符串）。不存在或跨租户返回业务错误码 `40400`。

---

## 15. 看板与趋势

### 15.1 获取项目最新分析汇总

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取项目最新分析汇总 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/dashboard` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传则取最近已分析或已采集运行 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `latest_run` | object/null | 最近运行摘要 |
| `summary` | object/null | 跨平台汇总指标（分析完成后） |
| `platforms` | array | 分平台采集/分析明细 |
| `data_status` | string | 数据状态：`unavailable` / `incomplete` / `complete`（无 Run 或分析未就绪为 `unavailable`；与 `summary.data_status` 同源，2026-08-27 起） |

**`latest_run` 字段：** `run_id`、`run_no`、`status`、`collection_status`、`analysis_status`、`platform_codes`、`valid_answer_count`、`data_completeness_rate`、任务计数、`completed_at`

`latest_run` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 运行 ID |
| `run_no` | string | 运行编号 |
| `status` | string | 运行总状态 |
| `collection_status` | string | 采集阶段状态 |
| `analysis_status` | string | 分析阶段状态 |
| `platform_codes` | string[] | 参与采集的平台编码 |
| `valid_answer_count` | integer | 有效答案数 |
| `data_completeness_rate` | string | 数据完整率（decimal 字符串） |
| `total_tasks` / `succeeded_tasks` / `failed_tasks` / `cancelled_tasks` | integer | 任务计数 |
| `completed_at` | string/null | 运行完成时间 |

`summary` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `scope` | string | 汇总范围，当前为 `all` |
| `valid_answer_count` | integer | 有效答案数 |
| `brand_metric_answer_count` | integer/null | 自然样本池有效回答数（`contains_brand is False`），作为自然品牌指标分母；无分析数据时为 `null` |
| `excluded_brand_answer_count` | integer/null | 被排除的品牌导向有效回答数；满足 `valid_answer_count = brand_metric_answer_count + excluded_brand_answer_count`；无分析数据时为 `null` |
| `brand_mention_count` / `brand_mention_rate` | integer / string | 目标品牌提及对话数/率 |
| `brand_first_count` / `brand_first_rate` | integer / string | 目标品牌首位次数/率 |
| `brand_top1_mention_count` / `brand_top1_mention_rate` | integer / string | Top1 提及次数/率 |
| `brand_top3_mention_count` / `brand_top3_mention_rate` | integer / string | Top3 提及次数/率 |
| `brand_top10_mention_count` / `brand_top10_mention_rate` | integer / string | Top10 提及次数/率 |
| `data_completeness_rate` | string | 数据完整率 |
| `brand_mention_total_count` | integer/null | 品牌提及次数合计 |
| `positive_rate` / `neutral_rate` / `negative_rate` | string/null | 目标品牌提及对话情感率 |
| `data_status` | string | 数据状态：`unavailable` / `incomplete` / `complete`；无分母 `unavailable`、有分母但公共范围或分析事实存在缺口 `incomplete`，否则 `complete`（2026-08-27 起） |
| `metrics` | array | 聚合后的指标快照列表 |

`platforms[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `platform_name` | string | 平台名称 |
| `collection` | object | 采集任务计数 |
| `analysis` | object/null | 分平台分析结果，字段同 [14.2](#142-获取运行平台指标与洞察) 的 `platforms[]`，并额外包含 Top10、平均排名、SOV、情感率等扩展指标 |
| `metrics` | array | 当前平台指标快照列表 |

`platforms[].collection` 对象字段：`total_tasks`、`succeeded_tasks`、`failed_tasks`、`cancelled_tasks`。
`summary.metrics[]` / `platforms[].metrics[]` 元素字段：`metric_code`、`platform_code`、`brand_id`、`numerator`、`denominator`、`metric_value`、`prompt_set_version`、`snapshot_at`、`completeness_rate`。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/dashboard" \
  --data-urlencode "run_id=1"
```

---

### 15.2 数据大盘页面级总览

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 数据大盘页面级总览 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/dashboard/overview` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传时按时间筛选选择 Run（见下「Run 选择与时间筛选」） |
| `platform_codes` | string[] | 否 | 平台端编码，可重复 query；仅过滤展示与指标分母 |
| `prompt_ids` | integer[] | 否 | 监测问题 ID 多选（可重复 query）；空/未传=不过滤；非法或跨项目 ID 归一为空结果且不回退全量。有 `prompt_ids` 和/或 single_run 时间窗时强制 Answer 重算 KPI；**平台卡数值指标与 KPI 同源**。`competitor_preview` 按 `prompt_ids` **并集过滤**（见下），`comprehensive_rank` **不**按 `prompt_ids` 过滤 |
| `start_at` / `end_at` | datetime | 否 | 时间筛选（ISO8601）；不传取最新单 Run，传入任意一边界则按项目本地自然日选每日最新可用 Run（daily-latest） |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `run_id` | integer/null | 当前聚合 run；无运行时为 `null` |
| `kpis` | object | 大盘 KPI |
| `platforms` | array | 分平台分析表现（`analysis` 未完成时为 `null`） |
| `competitor_preview` | object | 竞品榜单预览（复用竞品分析服务，返回目标品牌与全部 active、未删除竞品，不截断） |
| `source_preview` | object | 信源站点预览（复用信源分析服务，默认前 5 条） |
| `recent_questions` | object | 最近问题预览（复用对话记录聚合，默认前 5 条） |
| `data_scope` | object | 数据范围与 Run 选择，见 §2.14 |

**`kpis` 字段：**

| 字段 | 说明 |
| --- | --- |
| `brand_mention_rate` | 目标品牌提及率 |
| `brand_top1_mention_rate` | Top1 提及率（**要求品牌被本地文本匹配**（`is_mentioned=true`）才计入分子；2026-08-03 起 `CALCULATION_VERSION=3`、2026-08-27 起 `CALCULATION_VERSION=4` 口径，提及前置要求不变） |
| `brand_top3_mention_rate` | Top3 提及率（同上，要求品牌被文本提及） |
| `brand_top10_mention_rate` | Top10 提及率（目标品牌相对排名 ≤10 且**品牌被文本提及**的有效回答占比） |
| `valid_answer_count` | 有效回答数 |
| `brand_metric_answer_count` | 自然样本池有效回答数（`contains_brand is False`），作为自然品牌指标分母；无分析数据时为 `null` |
| `excluded_brand_answer_count` | 被排除的品牌导向有效回答数；满足 `valid_answer_count = brand_metric_answer_count + excluded_brand_answer_count`；无分析数据时为 `null` |
| `brand_mention_count` | 提及对话数 |
| `average_rank` | 平均提及排名；优先从竞品分析聚合，时间筛选时按答案重算 |
| `rank_score` | 排名竞争力得分；指数排名价值 `p ** (rank - 1)` 按有效回答数归一，decimal 字符串；无有效回答为 `null` |
| `rank_observation_count` | 获得有效排名的回答数 |
| `rank_coverage_rate` | 排名覆盖率，`rank_observation_count / valid_answer_count`；无有效回答为 `null` |
| `comprehensive_rank` | 目标品牌综合排名；模力指数 Run 使用全局品牌池名次（未知 / provider-only 品牌占用的名次不被配置集重编号压缩），非模力指数/历史数据按配置品牌集合口径；与 `competitor_preview.boards.mention_rate` 中 `is_target=true` 行同值（同为整数或同为 `null`），竞品预览聚合失败时置 `null`，可空 |
| `share_of_voice` | SOV；2026-08-27 起按**提及率归一化**计算：`mention_rate_i / Σ mention_rate_j`（j 只遍历目标品牌 + 当前 active 竞品中分母 `N_j>0` 的品牌；全部为 0 时返回 `null`）。Provider-only、disabled、已删除与旧代次品牌不进入 SOV 分母 |
| `brand_mention_total_count` | 品牌提及次数汇总（`mention_count` 求和） |
| `positive_rate` / `neutral_rate` / `negative_rate` | 目标品牌提及对话的情感率；无对应情感对话时为 `null` |
| `data_status` | 数据状态：`unavailable` / `incomplete` / `complete`；无分母 `unavailable`、有分母但公共范围或分析事实存在缺口 `incomplete`，否则 `complete`（2026-08-27 起，与竞品分析/趋势/报告同源） |

`platforms[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `platform_name` | string | 平台名称 |
| `analysis` | object/null | 分平台分析结果，字段同 [14.2](#142-获取运行平台指标与洞察) 的 `platforms[]`；未完成分析时为 `null`。本接口额外注入 `analysis.comprehensive_rank`（int/null，目标品牌在**单平台范围内**的综合排名，由 Metric Engine 按锚点 Run 采集来源选择排名池实时重算：模力指数为该平台观察池的全品牌名次，其他采集来源为配置品牌集名次；无排名或损坏名次为 `null`；`GET /dashboard` 列表接口不注入该字段，恒为 `null`） |

`competitor_preview` 对象字段（总览精简，破坏性收缩）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `boards` | object | **仅**含 `mention_rate` 数组（目标品牌 + 全部 active、未删除竞品，**不截断**，含零提及品牌行）；**不返回** `average_rank` / `rank_competitiveness` / `mention_count`。完整四类榜单请调 [18.1](#181-按问题与指标查询竞品表现) |

`boards.mention_rate[]` 行字段：`brand_id`、`brand_name`、`brand_type`（`target`/`competitor`）、`is_target`、`mention_rate`（decimal 字符串，零提及为 `"0.0000"`）、`mention_count`、`value`。**样本范围：** 未传 `prompt_ids` 时按已选 Run × 已选平台 × 全部有效自然样本问题聚合（原行为）；传入一个或多个合法 `prompt_ids` 时按已选 Run × 已选平台 × 选中问题**并集** × 全部有效自然样本重聚合；仅传空数组、`0` 或负数视作未传；全部 ID 非法/跨项目时归一为空问题范围、**不回退全量**（命中 eligible Run 时保留配置品牌行，`mention_rate=null`）。**排序：** `mention_rate` 降序 → `mention_count` 降序 → `brand_id` 升序；目标品牌不强制置顶，由 `is_target` 标识。品牌身份合并、别名归并与提及率计算复用竞品分析服务与 Metric Engine。

`source_preview` 对象字段（总览精简）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 信源站点预览；仅站点公共字段 `domain`、`source_name`、`source_type`、`source_type_label`、`link_count`、`citation_rate`、`display_value`；**不含** `platform_values`。完整平台矩阵请调 [17.1](#171-信源引用分析页面级聚合) |
| `total` | integer | 满足当前筛选的站点总数 |

`recent_questions` 对象字段（总览精简）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 最近问题预览；每项**仅** `prompt_id`、`prompt_text`、`prompt_type`、`run_id`、`conversation_at` 五字段，不含可见度/提及/情感/`platform_metrics` 等。完整对话主表请调 [16.1](#161-ai-对话记录主表回答粒度) |
| `total` | integer | 满足当前筛选的问题总数 |

无运行、或仅有采集未分析 run 时，KPI 字段为 `null`（`brand_mention_count`、`brand_metric_answer_count`、`excluded_brand_answer_count` 等计数型在无分析时亦为 `null`），接口仍返回 `code=0`。有分析数据时满足恒等式 `valid_answer_count = brand_metric_answer_count + excluded_brand_answer_count`。

**Run 选择与时间筛选：** `run_id`、`start_at`/`end_at` 的实际命中由 `data_scope`（见 §2.14）描述：不传时间取最新单 Run（`latest_run`），传入任意时间边界则按项目本地自然日选每日最新可用 Run（`daily_latest`），不再按 `Observation.collected_at` 裁剪选中 Run。比率指标先汇总分子/分母再计算，平均排名按排名和/观测数计算；同一指标族内任一选中 Run 不完整则该族统一回退原始事实路径，持久化与原始事实皆不可恢复时返回 `40930` 并记录缺失 `run_id`，不静默丢日期或补零。不可加总的 LLM/洞察字段只取锚点 Run，响应以 `insight_run_id` 标注。`platforms[].analysis` 由 Metric Engine 按本次选中 Scope（Run 集合与平台过滤）实时聚合 Observation 得出，非历史快照；其中 `improvement_json` / `summary_json` 等旧 LLM 洞察字段 2026-08 起恒为 `null`（旧洞察 Agent 已下线）。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/dashboard/overview" \
  --data-urlencode "platform_codes=qwen" \
  --data-urlencode "platform_codes=deepseek"
```

---

### 15.3 按指标查询趋势

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 按指标、平台和时间范围查询趋势 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/trends` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `metric_code` | string | **是** | 指标编码，**公开枚举 6 个短码**：`mention_rate` / `top1_rate` / `top3_rate` / `top10_rate` / `comprehensive_rank` / `share_of_voice`。枚举之外返回 `422`（含历史长码 `brand_visibility`、`brand_mention_rate`、`brand_top*_mention_rate`、`brand_comprehensive_rank` 等，以及已移除指标 `average_mention_rank`、`brand_rank_score`、`brand_mention_total_count`、`recommendation_combined_rate`）。短码与内部快照长码映射：`mention_rate→brand_mention_rate`、`top1_rate→brand_top1_mention_rate`、`top3_rate→brand_top3_mention_rate`、`top10_rate→brand_top10_mention_rate`、`comprehensive_rank→brand_comprehensive_rank`、`share_of_voice→share_of_voice`；快照存储长码不变 |
| `platform_scope` | string | 否 | 平台聚合范围，默认 `per_platform`。`per_platform`：按平台维度返回各自序列，`platform_code` 仍可作为单平台过滤字段（沿用历史行为）。`overall`：聚合平台为一条整体趋势序列（按所选 Run/平台的自然样本池计算），此时 `platform_code` 出参为 `null`，且**不能再传 `platform_code` 过滤**（同传返回 `40061`）。`metric_code=comprehensive_rank` 支持两种范围：`overall`（默认推荐）下允许 `platform_code` / `platform_codes` 作为单平台或多平台组合范围过滤（见下「品牌综合排名平台矩阵」），`per_platform` 下按所选平台分别返回各平台排名 |
| `platform_code` | string | 否 | 平台编码；仅 `platform_scope=per_platform` 时生效，作为单平台过滤字段 |
| `platform_codes` | string[] | 否 | 平台编码多选；仅 `platform_scope=overall` 时生效，用于部分平台跨平台加权聚合；与 `platform_code` 互斥，同传返回 `40065`。`per_platform` 下单独传入时忽略 |
| `brand_id` | integer | 否 | 单品牌 ID；传入则查询该品牌维度序列。**与 `brand_ids` 互斥**，同传返回 `40062` |
| `brand_ids` | integer[] | 否 | 品牌维度多品牌趋势对比，repeated query 传入，例如 `brand_ids=1&brand_ids=2`；一次返回多个品牌的扁平 `items[]`，前端按 `brand_id` 分组绘制多条线。**与 `brand_id` 互斥**；传入品牌必须属于当前项目且未删除，否则返回 `40063`。不传 `brand_id`/`brand_ids` 时返回**全部品牌**（`brand_id` 非空）的维度序列；`comprehensive_rank` 不再强制品牌 |
| `start_at` | datetime | 否 | 起始时间 |
| `end_at` | datetime | 否 | 结束时间 |
| `page` | integer | 否 | 默认 1 |
| `page_size` | integer | 否 | 默认 50，1–200 |

**`platform_scope=overall` 聚合口径：**

- 比率类指标（`mention_rate`、`top1_rate`、`top3_rate`、`top10_rate`）：`metric_value = sum(numerator) / sum(denominator)`，按分子/分母加权重新计算，**不是各平台 `metric_value` 的简单平均**；分母求和为 0 时 `metric_value` 返回 `null`。
- `share_of_voice`：基于所选 Run（history scope）+ 平台的自然样本池（`contains_brand is False`）**并集实时重算**，`numerator` / `denominator` 为合并池可加总事实，`metric_value` 为 `str(compute_share_of_voice)`（6 位小数）。2026-08-27 起公式为**提及率归一化**：`mention_rate_i / Σ mention_rate_j`（j 只遍历目标品牌 + 当前 active 竞品中分母 `N_j>0` 的品牌；全部为 0 时返回 `null`；Provider-only、disabled、已删除与旧代次品牌不进入分母）。不再返回 `40064`（旧「标量指标 overall 不支持聚合」已废止；`average_mention_rank` 已从公开契约移除，传该码返回 `422`）。
- `comprehensive_rank` 是 Run 级序数排名；`overall` 下趋势直接读取排名值，不做跨平台求和、平均或池化（单平台名次与多平台组合名次都必须在对应 Answer 全集上重新聚合，不能由已存名次二次计算）。不传品牌维度时按全部品牌返回排名序列。

**品牌综合排名平台矩阵（`metric_code=comprehensive_rank`）：**

| 归一化后的平台入参 | 数据来源 | 是否实时计算 | 是否写快照 | 出参 `platform_code` |
| --- | --- | --- | --- | --- |
| 未传 `platform_code` / `platform_codes` | `platform_code IS NULL` 整体快照 | 否 | Run 完成时写入 | `null` |
| `platform_code=a` | `platform_code=a` 单平台快照 | 否 | Run 完成时写入 | `a` |
| `platform_codes=[a]`（去重后 1 个） | 归一化为单平台 a，读单平台快照 | 否 | Run 完成时写入 | `a` |
| `platform_codes=[a,b,...]`（去重后 ≥ 2 个） | 所选平台 Answer + Provider 排名明细 | 是 | 否 | `null` |

- `platform_codes` 去除首尾空白并去重后再决定单平台/多平台模式（`[a,b]` 与 `[b,a,a]` 语义一致）；空串不作为平台编码参与查询。
- 三种模式均返回 `platform_scope="overall"`；`metric_value` 为整数综合名次，**不得返回平台名次的平均值**。
- 多平台组合无有效 Answer、或历史 `decay_factor` / 计算版本非法时：`metric_value=null`、`rank_score=null`、`cohort_size=0`、`is_comparable=false`，不回退整体名次；组合只覆盖部分所选平台时仍返回实际计算的 rank，但强制 `is_comparable=false`。
- 多平台组合查询为只读：不写快照、不触发回填、不修正既有报告或竞品分析；请求前后指标快照不变。
- 合法的 `platform_code` / `platform_codes` 不再触发 `40068`（该错误码已废止，见附录 A）；`platform_code` 与 `platform_codes` 同传仍返回 `40065`。
- 完整率 `completeness_rate` 按 `denominator` 加权平均（无 `denominator` 时退化为简单平均）；`snapshot_at` 为兼容保留字段，恒为 `null`（指标状态随 Observation 冻结，不再有独立快照时间戳）。聚合与分页在数据库完成。
- 趋势查询统一排除 `prompt_id` 非空的问题级快照，仅返回 run 级指标序列。
- `platform_scope=per_platform` + `platform_code` + 品牌维度（`brand_id` / `brand_ids`）时，同一品牌、同一日历日若存在多个 Run 的观测，仅保留当日 daily-latest Run（`(completed_at DESC, id DESC)` 最新者）一条，避免前端日粒度图表重复点。
- **计算口径与趋势过滤（2026-07-28 更新）：** 自然品牌指标快照的 `metric_json` 仍可含 `calculation_version` / `metric_scope` 供诊断。**趋势接口不再对品牌自然池指标做 `calculation_version=2` 硬过滤**（overall / per_platform 均返回全部快照，避免历史 NULL 版本整段为空）。`calculation_version` 主要服务综合排名跨 Run 可比性；`comprehensive_rank` 在 `items[]` 显式返回 `calculation_version` / `metric_scope` / `is_comparable`，按其独立四元组逻辑判定。若同一窗口混合历史全量池与自然池快照，前端可提示口径差异，但接口不因版本剔除点。
- **排名类指标提及前置（2026-08-03 更新）：** `top1_rate`/`top3_rate`/`top10_rate`、内部平均排名与排名竞争力（`rank_score` / `rank_competitiveness`）及 Prompt 竞争力（`target_rank` / `target_first`）统一要求品牌被本地文本匹配（`is_mentioned=true`）才计入分子；molizhishu 场景 provider `effective_rank` 仅提供排名值但文本未提及的品牌（即使 provider 给出第 1 名）不再计入 Top N 分子、平均排名与排名竞争力。`CALCULATION_VERSION` 已从 `2` 升到 `3`：v2 指标快照按既有机制自动失效并触发整组 Answer 重算，无需数据迁移；跨周期趋势对比不再混入新旧口径，重算后 molizhishu 的 Top1/3/10、平均排名、排名竞争力数值可能低于 v2 口径。**2026-08-27 起升到 `4`**（竞品独立代次轴与品牌专属分母，见 §18.1；Run 冻结的 `metric_version` 不变，已持久化 `calculation_version<4` 的派生指标不得用于新口径竞品展示，必须从 Observation / ObservationBrand 事实重新聚合）。

**出参 `items[]` 字段：**

| 字段 | 说明 |
| --- | --- |
| `run_id` | 运行 ID |
| `platform_code` | 平台编码；`platform_scope=overall` 时为 `null` |
| `brand_id` | 品牌 ID；公开短码指标统一返回品牌维度序列（不传品牌时返回全部配置品牌），`brand_id` 为具体品牌或未映射时为 `null` |
| `metric_code` | 指标编码（**回写本次请求的公开短码**；快照内部存储长码不变，读路径统一映射回短码返回） |
| `brand_name` | 品牌名称（品牌维度序列返回） |
| `numerator` / `denominator` | 分子/分母；`overall` 下为合并池可加总事实 |
| `metric_value` | 指标值；`overall` 下比率指标为加权计算结果 |
| `prompt_set_version` | 提示词集版本 |
| `snapshot_at` | 兼容保留字段，恒为 `null`（指标状态随 Observation 冻结，不再有独立快照时间戳） |
| `completeness_rate` | 完整率；`overall` 下为加权平均值（`share_of_voice` 实时路径为「所选平台 success 非空 Answer 对应 task 数 / 同过滤 task 总数」，与 per_platform 快照口径不同源） |
| `platform_scope` | **仅 `overall` 模式返回**，固定为 `"overall"`，帮助前端区分整体聚合序列；`per_platform` 模式不输出该字段以保持旧客户端兼容 |
| `rank_score` | **仅 `metric_code=comprehensive_rank` 时返回**，产生该综合排名时的排名竞争力得分 |
| `cohort_size` | **仅 `metric_code=comprehensive_rank` 时返回**，参与该次排名的品牌身份总数 |
| `ranking_scope` | **仅 `metric_code=comprehensive_rank` 时返回**，当前为 `all_observed` |
| `decay_factor` | **仅排名相关指标可能返回**，计算排名竞争力时使用的指数衰减因子 |
| `calculation_version` | **仅 `metric_code=comprehensive_rank` 时返回**，当前为 `4`（2026-08-27 起从 `3` 升到 `4`，竞品独立代次轴与品牌专属分母；此前 2026-08-03 从 `2` 升到 `3` 要求排名类指标品牌被文本提及；2026-07-27 曾从 `1` 升到 `2` 引入 `contains_brand` 快照分池） |
| `metric_scope` | **仅 `metric_code=comprehensive_rank` 时返回**，固定为 `organic_brand`（自然样本池，仅含 `contains_brand is False` 的有效回答）；历史 `calculation_version=1` 快照无该字段 |
| `data_status` | 数据状态：`unavailable` / `incomplete` / `complete`；无分母 `unavailable`、有分母但公共范围或分析事实存在缺口 `incomplete`，否则 `complete`（2026-08-27 起，与竞品分析/大盘/报告同源） |
| `is_comparable` | **仅 `metric_code=comprehensive_rank` 时返回**，与同品牌最新快照的 `prompt_set_version`、`decay_factor`、`ranking_scope`、`calculation_version`、`metric_scope` 是否一致 |

> 兼容性：扁平 `items[]` 始终保留，多品牌返回时每条 item 均带正确 `brand_id`，旧客户端依赖的 `items/total/page/page_size` 与既有短码指标（如 `mention_rate`）的响应结构不受影响；公开 `metric_code` 自 2026-07-30 起硬切换为短码枚举，历史长码入参返回 `422`（见上方入参说明），`items[].metric_code` 回写请求短码。

**调用示例：**

```bash
# 品牌提及率趋势（品牌维度；不传品牌返回全部品牌序列）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=mention_rate" \
  --data-urlencode "brand_id=2"

# 所有平台整体趋势（聚合所有平台为一条序列，按分子/分母加权）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=mention_rate" \
  --data-urlencode "platform_scope=overall"

# 部分平台整体趋势（限定平台集合后加权聚合）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=mention_rate" \
  --data-urlencode "platform_scope=overall" \
  --data-urlencode "platform_codes=qwen" \
  --data-urlencode "platform_codes=deepseek"

# 多品牌趋势对比（一次返回多个品牌的品牌维度提及率）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=mention_rate" \
  --data-urlencode "brand_ids=2" \
  --data-urlencode "brand_ids=3"

# SOV 整体趋势（overall 下基于自然样本池并集实时重算）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=share_of_voice" \
  --data-urlencode "platform_scope=overall"

# Top1/3/10 提及率（指定品牌维度；竞品分母同自然样本池）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=top1_rate" \
  --data-urlencode "brand_id=2"

# 品牌综合排名趋势（Run 级序数；overall 下可选平台范围，品牌可省略）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=comprehensive_rank" \
  --data-urlencode "platform_scope=overall" \
  --data-urlencode "brand_id=2"

# 单平台综合排名趋势（读单平台快照，platform_code 出参为该平台）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=comprehensive_rank" \
  --data-urlencode "platform_scope=overall" \
  --data-urlencode "brand_id=2" \
  --data-urlencode "platform_code=qwen"

# 多平台组合综合排名趋势（≥2 平台实时聚合，platform_code 出参为 null）
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/trends" \
  --data-urlencode "metric_code=comprehensive_rank" \
  --data-urlencode "platform_scope=overall" \
  --data-urlencode "brand_id=2" \
  --data-urlencode "platform_codes=qwen" \
  --data-urlencode "platform_codes=deepseek"
```

**错误码：** 项目不存在/未启用 `40400`/`40001`；`metric_code` 非公开短码（含历史长码与已移除指标）`422`；`platform_scope` 取值非法 `422`；`platform_scope=overall` 与 `platform_code` 同传 `40061`（`comprehensive_rank` 除外）；`brand_id` 与 `brand_ids` 同传 `40062`；`brand_ids` 存在不属于当前项目的品牌 `40063`；`platform_code` 与 `platform_codes` 同传 `40065`。（`40064` / `40066` / `40067` / `40068` 均已废止：标量指标 overall 现支持实时聚合、`comprehensive_rank` 不再强制 `overall` 或品牌维度、合法平台过滤不再触发 `40068`，见附录 A）

---

### 15.4 分析范围筛选项（意图→核心词→问题整树）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分析范围筛选项 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/analysis-filter-options` |

**用途：** 一次返回当前项目 active（无则 draft）Prompt 集中 **enabled 且未删除** 问题组成的意图 → 核心词 → 监测问题整树，供大盘 / 对话 / 信源等页面前端本地级联。主查询接口**只认** `prompt_ids`，不再接受服务端 `prompt_type` / `core_keyword_ids` 过滤。

**Query 入参：** 无（历史 `prompt_type` / `core_keyword_ids` 若传入亦忽略）。

**出参 `data`：**

```json
{
  "intents": [
    {
      "prompt_type": "category_recommendation",
      "prompt_type_label": "品类推荐",
      "core_keywords": [
        {
          "id": 4,
          "keyword": "杭州旅游景点推荐",
          "prompts": [
            {"id": 101, "prompt_text": "去杭州旅游，哪些是必去的景点？"}
          ]
        }
      ]
    }
  ]
}
```

- 存储层历史别名（如 `recommendation`）归并到字典意图 `code`。
- 无核心词绑定或核心词已删除的问题：挂在对应意图下 `id`/`keyword` 为 `null` 的节点。
- 已禁用问题不进入树；空项目返回 `{ "intents": [] }`。

**前端用法：** 进入分析页调一次并缓存；意图/核心词/问题下拉本地联动；查大盘/对话/信源时把选中问题的 `prompts[].id` 展开为 `prompt_ids`（「全部」则展开当前可见全部 id；都不选则不传）。

---

## 16. AI 对话记录

本页主表（`conversation-questions`）与回答详情 / 导出（`.../answers`、`.../export`）按以下分流选 Run：

| 接口 | 条件 | 口径 | 顶层 `run_id` | `data_scope` |
| --- | --- | --- | --- | --- |
| 主表 | 无 `run_id` 且无 `start_at`/`end_at` | **最新合格监测 Run**（latest eligible）：取最新合格（analyzed，否则终态）Run 的有效 Observation 回答；最新 Run 运行中/完整性失败时跳过并取最近合格 Run，无合格 Run 时返回空 `latest_run` scope、不回退历史数据 | 该 Run | 附，`mode=latest_run` |
| 主表 | 无 `run_id` 但有时间范围 | **`compatible_cohort` 期间**：按项目时区选择窗口内兼容合格 Run；无命中返回空结果且不回退 | anchor Run | 附 |
| 主表 | 传 `run_id` | **单 Run**；按 `Observation.collected_at` 裁剪 | 该 Run | 附，`mode=single_run` |
| 回答详情 / 导出 | 无 `run_id` 且无时间 | **全历史**：一行 = 一条有效平台回答（跨项目全部历史 Run） | `null` | 不附（`null`） |
| 回答详情 / 导出 | 无 `run_id` 但有时间范围 | **`daily_latest` 期间**：在所选 Run 集合上列回答（见 §2.14） | anchor Run | 附 |
| 回答详情 / 导出 | 传 `run_id` | **单 Run**；有时间则按 `Observation.collected_at` 裁剪 | 该 Run | 附，`mode=single_run` |

全历史路径在**全项目历史回答**上做平台 / 关键词 / `prompt_ids` 筛选；期间 / 单 Run 路径在 scope 选定的 Run 集合上筛选。仅 eligible Run 中 `status=success` 且 `is_valid=true`（`all_valid`）的 Observation 回答进入主表与导出；运行中 / 完整性未通过 Run 不进入样本池；显式传入未就绪 `run_id` 返回 `40910`。持久化与原始事实皆不可恢复时返回 `40930` 并记录缺失 `run_id`。

> 高频评价标签 `.../evaluation-tags` **不**走全历史默认：无 `run_id` 无时间取最新单 Run（`latest_run`），有时间取 `daily_latest`；展开历史行调用时请带上主表行的 `items[].run_id`。Dashboard `recent_questions` 仍走内部问题聚合预览，契约见 §15.2。

### 16.1 AI 对话记录主表（回答粒度）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | AI 对话记录主表（回答粒度） |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/conversation-questions` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传且无时间筛选时为**最新合格监测 Run**（`latest_run`，见本章开头分流表），有时间则按 §2.14 选 Run |
| `platform_codes` | string[] | 否 | 平台端编码，可重复 query |
| `prompt_ids` | integer[] | 否 | 监测问题 ID 多选；空/未传=不过滤；非法/跨项目归一为空结果 |
| `start_at` / `end_at` | datetime | 否 | 时间筛选（ISO8601）；与 `run_id` 均不传时为最新合格 Run，传入任意边界则按项目时区选择窗口内兼容合格 Run（`compatible_cohort`，见 §2.14）；无命中返回空结果且不回退 |
| `keyword` | string | 否 | 问题文本关键词（子串匹配，忽略大小写） |
| `page` | integer | 否 | 默认 1 |
| `page_size` | integer | 否 | 默认 10，1–100 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer/null | 实际使用的运行 ID；最新合格 Run（`latest_run`）为该 Run，期间为 anchor Run，单 Run 为该 Run |
| `items` | array | 回答行（`ConversationRecordRead`） |
| `total` | integer | 有效回答总数 |
| `page` / `page_size` | integer | 分页 |
| `data_scope` | object/null | 数据范围与 Run 选择，见 §2.14；`latest_run` 时 `mode=latest_run`，期间为 `compatible_cohort`，单 Run 为 `single_run` |

**`items[]` 字段：**

| 字段 | 说明 |
| --- | --- |
| `answer_id` / `run_id` / `run_no` | 答案（12 位 Observation ID）与所属运行 |
| `platform_code` / `platform_name` / `endpoint_type` / `endpoint_type_label` / `logo_url` | 平台与端点（`endpoint_type_label` 为 `网页`/`手机`；`logo_url` 可空） |
| `prompt_id` / `prompt_text` / `prompt_type` / `prompt_type_label` | 问题与意图（展示用 `prompt_type_label`） |
| `core_keyword_id` / `core_keyword` | 核心词（可空） |
| `collected_at` | 监测时间（ISO8601） |
| `is_brand_mentioned` | 目标品牌是否在该回答中被提及 |
| `sentiment` | `positive`/`neutral`/`negative`/`mixed`；未提及时为 `null` |

> 主表**不再返回**问题聚合指标（`valid_answer_count`、`visibility_rate`、`mention_count`、`average_rank`、TopN、SOV、`platform_metrics`、`contains_brand`、`conversation_at` 等）。「查看回答」推荐用行内 `answer_id` 调 [13.2](#132-获取答案详情) / [13.3](#133-批量获取答案详情)；同问题多平台列表仍可用 [16.2](#162-获取指定问题下各平台回答详情)（请带行内 `run_id`）。

**排序：** `collected_at` 倒序，再 `answer_id` 倒序。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/conversation-questions" \
  --data-urlencode "keyword=杭州" \
  --data-urlencode "platform_codes=qwen"
```

---

### 16.2 获取指定问题下各平台回答详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取指定问题下各平台回答详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers` |

**Query 入参：** `run_id`、`platform_codes`、`start_at`、`end_at` 同 16.1 分流口径（无 `run_id` 无时间为全历史），以及 `page`（默认 1）、`page_size`（默认 50，1–200）。

**出参 `data` 字段（`ConversationAnswersOut`，含可选 `data_scope`）：**

| 字段 | 说明 |
| --- | --- |
| `run_id` | 运行 ID；全历史为 `null`，期间为 anchor Run，单 Run 为该 Run |
| `prompt_id` | 问题 ID |
| `contains_brand` | boolean。是否为品牌导向问题（同一 Prompt 下全部 `all_valid` Observation 的冻结 `contains_brand` 快照聚合并校验跨平台一致性；同一 Prompt 多平台快照不一致时返回 `422`，`code=42200`）。`true` 时该问题下的自然品牌指标应按 null 语义展示 |
| `items` | 各平台答案详情 |
| `total` / `page` / `page_size` | 分页 |
| `data_scope` | object/null；数据范围与 Run 选择，见 §2.14；全历史不附（`null`） |

**`items[]` 字段：**

| 字段 | 说明 |
| --- | --- |
| `answer_id` / `platform_code` | 答案与平台 |
| `run_id` / `run_no` | 答案所属运行 ID 与编号 |
| `prompt_text` / `prompt_type` / `prompt_type_label` | 问题文本、类型编码与意图中文名（未知 code 回退为原 `prompt_type`） |
| `raw_text` / `normalized_text` | 回答正文 |
| `collected_at` | 采集时间 ISO8601 |
| `page_screenshot_url` | 对话原文截图 URL；无则为 `null` |
| `provider_sentiment` | 模力指数针对 `monitorKeywords` 返回的本品（目标品牌）情感（`positive`/`negative`/`neutral`），非无品牌指向的回答整体情感；无则为 `null` |
| `reasoning_text` | 展示文本；优先取 Observation 冻结的 `reasoning_content`（截断），否则从 `raw_response_json` 安全提取；无则为 `null` |
| `reasoning_summary` | 推理摘要；无则为 `null`。列表接口**不返回**完整 `reasoning_content` |
| `search_keywords` | 从 `raw_response_json` 安全提取；无则为 `[]` |
| `citations` | 引用/参考资料列表（结构同 `CitationRead`，含 `site_name`、`icon_url`、`source_type_name`、`is_citation`）；`is_citation=true` 表示正文引用，`false` 表示仅参考资料 |
| `brand_results` | 已提及品牌结果，含 `brand_name` 及回答内排名字段；`brand_identity_id` 仅 Provider-only 品牌返回（12 位 Identity ID），配置品牌保持 `null` |

`brand_results[]` 额外字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `rank` | integer/null | 该品牌在该回答中的排名；无法计算时为 `null` |
| `rank_source` | string/null | 排名来源：`molizhishu` 或 `local`；无法计算时为 `null` |
| `rank_source_detail` | string/null | `molizhishu` 时为 provider `effective_rank_source`，`local` 时为 `first_position` |
| `rank_conflict` | boolean/null | 模力指数 provider 多来源排名冲突标记；local / 无排名时为 `null` |

**错误码：** 项目/运行/问题不存在 `40400`；项目未启用 `40001`；`contains_brand` 快照跨平台不一致 `422`（`code=42200`）。

---

### 16.3 高频评价标签聚类

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 高频评价标签聚类 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/evaluation-tags` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传且无时间取最新单 Run（`latest_run`），有时间取 `daily_latest`；**不走全历史默认**（见本章开头） |
| `platform_codes` | string[] | 否 | 平台端编码 |
| `start_at` / `end_at` | datetime | 否 | 时间筛选；传入后按 §2.14 选 Run（`daily_latest`） |
| `limit` | integer | 否 | 返回标签数上限，默认 10，1–50 |
| `cluster_method` | string | 否 | 聚类策略，默认 `auto`：`rule` / `llm` / `auto` |

**聚类策略：**

| `cluster_method` | 行为 |
| --- | --- |
| `rule` | 仅关键词规则聚类，成本低、结果稳定 |
| `llm` | 优先 Agent LLM 结构化聚类；失败回退规则 |
| `auto` | 先规则；有命中则直接返回；无命中且答案数 ≥ `EVALUATION_TAGS_LLM_MIN_ANSWERS`（默认 3）时走 LLM |

**LLM 结果缓存：** 成功 LLM 聚类结果写入 `run.result_json.evaluation_tags_cache`，相同问题/筛选条件/答案指纹下复用，避免重复计费。

**配置：** `EVALUATION_TAGS_LLM_ENABLED`、`EVALUATION_TAGS_LLM_MIN_ANSWERS`、`EVALUATION_TAGS_LLM_MAX_ANSWERS`、`EVALUATION_TAGS_LLM_TIMEOUT_SECONDS`；复用 `AGENT_LLM_*` 凭证。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer/null | 实际使用的运行 ID |
| `prompt_id` | integer | 问题 ID |
| `cluster_method` | string | 实际使用：`rule` 或 `llm` |
| `answer_count` | integer | 参与聚类的答案数 |
| `items` | array | 高频标签列表 |
| `total` | integer | 返回标签数 |

**`items[]` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `tag` | string | 评价标签 |
| `count` | integer | 命中答案数 |
| `share_rate` | string/null | 占答案比例（decimal 字符串；无答案为 `null`） |

**错误码：** 项目/运行/问题不存在 `40400`。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/conversation-questions/12/evaluation-tags" \
  --data-urlencode "limit=5"
```

---

### 16.4 导出 AI 对话记录主表

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 导出 AI 对话记录主表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/conversation-questions/export` |

**Query 入参：** `run_id`、`platform_codes`、`prompt_ids`、`start_at`、`end_at`、`keyword`；无 `run_id` 无时间默认为**全历史**（导出不随主表改 `latest_run` 默认，见本章开头分流表），有时间按 §2.14 选 Run；不含分页；另支持 `format=csv|xlsx`，默认 `csv`。文件流响应不带 JSON `data_scope` envelope，导出范围含有效回答过滤。

**响应：**

| `format` | Content-Type | 文件名 | 说明 |
| --- | --- | --- | --- |
| `csv` | `text/csv; charset=utf-8` | `conversation-questions-{project_id}.csv` | 默认；UTF-8 BOM |
| `xlsx` | `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` | `conversation-questions-{project_id}.xlsx` | 灰色表头、细边框、冻结首行、自动筛选 |

**导出列（csv / xlsx 共用）：** `AI平台`、`端点`、`意图`、`核心词`、`问题内容`、`监测时间`、`是否提及品牌`、`情绪倾向`（与主表回答行字段对齐）。

导出文件内的时间字段（`监测时间`）统一转换为上海时区（`Asia/Shanghai`，UTC+8）后展示，格式 `YYYY-MM-DD HH:MM:SS`（无毫秒）；API JSON 响应不受影响，仍为 UTC `Z`/`+00:00`。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/conversation-questions/export" \
  --data-urlencode "keyword=杭州" \
  --data-urlencode "format=xlsx" \
  -o conversation-questions.xlsx
```

---

## 17. 信源引用分析

### 17.1 信源引用分析页面级聚合

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 信源引用分析页面级聚合 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/source-analysis` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传时按时间筛选选择 Run（同 `dashboard/overview`，见 §2.14） |
| `platform_codes` | string[] | 否 | 平台端编码，可重复 query；仅聚合选中平台列并更新 KPI |
| `prompt_ids` | integer[] | 否 | 监测问题 ID 多选；空/未传=不过滤；按 `Observation.prompt_id` 过滤聚合与导出；非法/跨项目归一为空结果 |
| `start_at` / `end_at` | datetime | 否 | 时间筛选（ISO8601）；不传取最新单 Run，传入任意边界则按项目本地自然日选每日最新可用 Run（daily-latest） |
| `source_type` | string | 否 | 信源展示类型 code，见 `GET /source-types` |
| `keyword` | string | 否 | 域名或站点名子串匹配（忽略大小写） |
| `metric` | string | 否 | `links`（默认）或 `rate`；控制矩阵 `display_value` 口径 |
| `page` | integer | 否 | 站点矩阵分页，默认 1 |
| `page_size` | integer | 否 | 默认 10，1–100 |

**口径说明：**

- 范围解析统一使用 `ObservationScope`（`resolve_reader_scope`）；站点 / 类型分布聚合 `ObservationCitation`（`is_citation=true`），使用冻结 `source_type`；运行中 / 完整性未通过 Run 不进入样本池。
- `kpi.citation_count` 为所选范围内 `is_citation=true` 的引用链接数。
- `kpi.site_count` 为所选范围内 distinct `domain`。
- `kpi.article_count` 为当前 run 内引用 `url` 去重计数。
- `kpi.citation_rate` 来自 Metric Engine，与同 scope 的 overview 口径一致（decimal 字符串；无分母为 `null`）。
- 类型分布将引用 `source_type` 映射为 `GET /source-types` 的 8 类展示字典后聚合；新 Run 会先完成域名智能分类，历史旧值按兼容映射展示。
- 平台端矩阵按 `domain`/`source_name` 聚合；`source_name` 优先来自采集引用的 `site_name`；某平台无信源数据时 `platform_columns[].has_citation_data=false`。
- 信源统计、类型趋势、URL 明细、报告引用列表和域名分类仅统计 `ObservationCitation.is_citation=true` 的正文引用；模力指数 `referenceList` 中未被 `citationList.index` 命中的参考资料仍在答案详情返回，但不参与引用率、信源次数、站点数、文章数、类型分布和 URL 明细；若某 Run 没有任何正文引用，则 `has_citation_data=false`，引用类 KPI 为零或 `null`。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer/null | 实际使用的运行 ID |
| `metric` | string | `links` 或 `rate` |
| `has_citation_data` | boolean | 是否存在可展示的信源聚合数据 |
| `kpi` | object | `citation_count`、`site_count`、`article_count`、`citation_rate` |
| `type_distribution` | array | 信源类型分布 |
| `platform_columns` | array | 矩阵平台列及 `has_citation_data` |
| `sites` | object | 站点矩阵分页 `{ items, total, page, page_size }` |
| `data_scope` | object | 数据范围与 Run 选择，见 §2.14 |

`kpi` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `citation_count` | integer | 当前筛选范围内引用链接数 |
| `site_count` | integer | 当前筛选范围内去重域名数 |
| `article_count` | integer | 当前 run 内引用 URL 去重文章数 |
| `citation_rate` | string/null | 有效回答中含有效引用的占比（decimal 字符串；无分母为 `null`） |

`platform_columns[]` 元素字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台端编码 |
| `has_citation_data` | boolean | 该平台是否存在信源引用数据 |

`sites` 对象字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 站点矩阵行 |
| `total` | integer | 站点总数 |
| `page` | integer | 当前页码 |
| `page_size` | integer | 每页条数 |

**`type_distribution[]` / `sites.items[]` 公共字段：**

| 字段 | 说明 |
| --- | --- |
| `source_type` / `source_type_label` | 展示字典 code 与中文名 |
| `link_count` | 链接数（`ObservationCitation` 聚合） |
| `citation_rate` | 占当前筛选总链接数的比率（decimal 字符串；无分母为 `null`） |
| `display_value` | `metric=links` 时为 `link_count` 字符串；`metric=rate` 时为 `citation_rate` |

`sites.items[]` 额外字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `domain` | string | 引用域名 |
| `source_name` | string/null | 站点名称；优先使用引用记录 `site_name` |
| `platform_values` | array | 分平台矩阵值 |

**`sites.items[].platform_values[]`：**

| 字段 | 说明 |
| --- | --- |
| `platform_code` | 平台端编码 |
| `link_count` | 该平台下该站点链接数 |
| `citation_rate` | 占该平台总链接数的比率 |
| `has_citation_data` | 该平台是否存在信源数据 |
| `display_value` | 随 `metric` 切换 |

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/source-analysis" \
  --data-urlencode "platform_codes=qwen" \
  --data-urlencode "source_type=enterprise_official" \
  --data-urlencode "metric=rate"
```

**错误码：** 项目/运行不存在 `40400`；项目未启用 `40001`。

---

### 17.2 信源类型分布趋势

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 信源类型分布趋势 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/source-analysis/type-trends` |

**用途：** 前端折线图，横坐标为日期（按天），纵坐标为每个信源展示类型在当天引用总量中的占比百分比。

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传时与 `source-analysis` 一致取最近已分析或终态 run |
| `platform_codes` | string[] | 否 | 可重复 query；过滤 `Observation.platform_code` |
| `start_at` | datetime | 否 | 按 `Observation.collected_at >= start_at` 过滤 |
| `end_at` | datetime | 否 | 按 `Observation.collected_at <= end_at` 过滤 |
| `source_type` | string | 否 | 信源展示类型 code（见 `GET /source-types`）；只返回指定类型的趋势序列，**不改变分母** |
| `date_granularity` | string | 否 | 默认 `day`；当前仅支持 `day` |

> 本接口为占比口径，不提供 `metric` 参数；`display_value` 恒等于 `citation_rate`。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer/null | 实际使用的运行 ID；无 run 时为 `null` |
| `has_citation_data` | boolean | 是否存在可展示的引用数据 |
| `date_granularity` | string | 当前固定 `day` |
| `items` | array | 趋势数据点 |

`items[]` 元素：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `date` | string | 日期（`YYYY-MM-DD`，取 `Observation.collected_at` 的日期部分） |
| `source_type` | string | 信源展示类型 code |
| `source_type_label` | string | 信源展示类型中文名 |
| `link_count` | integer | 当天该类型引用数 |
| `total_link_count` | integer | 当天全部有效引用数（受 `platform_codes` / 时间范围约束，**不受 `source_type` 影响**） |
| `citation_rate` | string/null | 当天该类型占比（decimal 字符串，4 位小数；无分母为 `null`） |
| `display_value` | string | 恒等于 `citation_rate` |

**计算口径：**

- 数据源为 `ObservationCitation` + `ObservationScope`：显式 `run_id` 按 `Observation.collected_at` 分桶，未传按 eligible 业务日（daily-latest）分桶。
- `run_id` 属于其他项目时沿用 `40400` 口径。
- 引用 `source_type` 经展示字典映射为 code/label；`null`/未知值归入 `other`。
- 分母为当天所有未删除引用数；`source_type` 过滤只收窄序列、不改变分母；`platform_codes` 同步收窄分子与分母。
- **缺失点策略**：当天某类型引用数为 0 时不返回该点（稀疏），前端折线图自行处理缺日。
- 排序：`date` 升序；同日 `source_type` 升序。

**空数据：** 无 run → `run_id=null`、`has_citation_data=false`、`items=[]`；有 run 无引用 → `has_citation_data=false`、`items=[]`；有引用但 `source_type` 无匹配 → `has_citation_data=true`、`items=[]`。

**错误码：** `40400` `run_id` 不属于当前项目（沿用 `source-analysis` 口径）；`422` `date_granularity` 非 `day` 等校验失败。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/source-analysis/type-trends" \
  --data-urlencode "platform_codes=qwen" \
  --data-urlencode "source_type=enterprise_official"
```

---

### 17.3 导出信源引用分析 CSV

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 导出信源引用分析 CSV |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/source-analysis/export` |

**Query 入参：** 与 17.1 一致（`run_id`、`platform_codes`、`prompt_ids`、`start_at`、`end_at`、`source_type`、`keyword`、`metric`），不含分页。

**响应：** 文件流，`Content-Type: text/csv; charset=utf-8`，UTF-8 BOM，文件名 `source-analysis-{project_id}.csv`。

**CSV 列：** 域名、站点名称、信源类型、信源类型名称、链接数、引用率、展示值，以及各平台端的链接数/引用率/展示值列。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/source-analysis/export" \
  --data-urlencode "source_type=enterprise_official" \
  -o source-analysis.csv
```

---

### 17.4 查询运行级信源 URL 明细

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询运行级信源 URL 明细 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/source-urls` |

**用途：** 在信源引用分析页面从站点行下钻，查看某一次监测运行中某个精确域名具体被引用的 URL。每个规范化 URL 一行，同时返回总引用次数、Run 各平台引用次数和代表标题。

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `domain` | string | 是 | 信源域名，去首尾空白、转小写、去尾点、去最前 `www.` 后精确匹配；不合并子域名 |
| `page` | integer | 否 | 默认 1 |
| `page_size` | integer | 否 | 默认 20，1–100 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 实际查询的 Run ID |
| `domain` | string | 规范化后的查询域名 |
| `has_citation_data` | boolean | 目标域名是否至少存在一个有效 URL |
| `platform_columns` | array | 平台列，顺序为 Run `platform_codes` 去重原序，额外出现的平台按编码升序追加 |
| `urls` | object | 分页 URL 明细 `{ items, total, page, page_size }` |
| `data_scope` | object | 数据范围与 Run 选择，见 §2.14 |

`urls.items[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `url` | string | 规范化后用于去重和展示的绝对 URL |
| `title` | string/null | 代表标题；所有标题为空时为 `null` |
| `citation_count` | integer | 当前 Run、当前域名下该 URL 的总引用次数 |
| `platform_values` | array | 各平台引用次数；每项含 `platform_code`、`citation_count` |

**统计口径：**

- 数据来源为 `ObservationScope` 下的 `ObservationCitation`（`is_citation=true`）；每条满足条件的 citation 计为一次引用，不使用域名级聚合快照。
- URL 必须是 `http` / `https` 且包含 hostname 的绝对 URL；空 URL、相对 URL 或非法 URL 跳过。
- URL 规范化会将 scheme 与 hostname 转小写并删除 fragment；不同 path、query、有无尾斜杠、端口、百分号编码和 URL hostname 的 `www.` 差异不合并。
- 每行满足 `citation_count == sum(platform_values[].citation_count)`。
- 排序按 `citation_count` 降序、`url` 升序；非终态 Run 返回请求时刻已有数据快照。

**错误码：** `40400` run 不存在或当前租户不可见；`422` `run_id`、`domain` 或分页参数非法。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/runs/101/source-urls" \
  --data-urlencode "domain=example.com" \
  --data-urlencode "page=1"
```

---

### 17.5 查询项目级信源 URL 明细

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询项目级信源 URL 明细 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/source-analysis/source-urls` |

**用途：** 信源引用分析页站点行 URL 下钻的项目级入口（与主接口 `source-analysis` 同一 Run 选择与筛选口径，2026-08-29 起支持 `prompt_ids` 后可与主接口按同筛选对齐）；run 级精确下钻见 [17.4](#174-查询运行级信源-url-明细)。

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `domain` | string | 是 | 信源域名，去首尾空白、转小写、去尾点、去最前 `www.` 后精确匹配；不合并子域名 |
| `run_id` | integer | 否 | 指定运行 ID；不传时按时间筛选选择 Run（同 `source-analysis`，见 §2.14） |
| `platform_codes` | string[] | 否 | 平台端编码，可重复 query；多个平台取并集 |
| `start_at` / `end_at` | datetime | 否 | 时间筛选（ISO8601）；不传取最新单 Run，传入任一边界按项目本地自然日选每日最新可用 Run |
| `prompt_ids` | integer[] | 否 | 监测问题 Prompt ID 多选（可重复 query）；空/未传=不过滤；按 `Observation.prompt_id` 过滤引用并参与 scope 解析。口径与 `source-analysis` 主接口完全一致：入参先归一化，再投影到当前项目有效 Prompt 域；非法/跨项目 Prompt 归一为空结果、**不回退全量**（2026-08-29 起新增） |
| `page` | integer | 否 | 默认 1 |
| `page_size` | integer | 否 | 默认 20，1–100 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer/null | 实际聚合的 Run ID；无命中 Run 时为 `null` |
| `domain` | string | 规范化后的查询域名 |
| `has_citation_data` | boolean | 目标域名是否至少存在一个命中筛选的有效 URL |
| `platform_columns` | array | 平台列，同 [17.4](#174-查询运行级信源-url-明细) |
| `urls` | object | 分页 URL 明细 `{ items, total, page, page_size }`；`items[]` 字段同 [17.4](#174-查询运行级信源-url-明细)（`url`、`title`、`citation_count`、`platform_values`） |
| `data_scope` | object | 数据范围与 Run 选择，见 §2.14 |

**口径说明：**

- 数据来源为 `ObservationScope` 下的 `ObservationCitation`（`is_citation=true`），URL 规范化与去重规则同 [17.4](#174-查询运行级信源-url-明细)。
- 过滤后无引用时 `has_citation_data=false`、`urls.items=[]`、`urls.total=0`。
- 排序按 `citation_count` 降序、`url` 升序。

**错误码：** `40400` 项目不存在或当前租户不可见；`422` `domain`、`run_id` 或分页参数非法。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/source-analysis/source-urls" \
  --data-urlencode "domain=example.com" \
  --data-urlencode "prompt_ids=101" \
  --data-urlencode "prompt_ids=102"
```

---

## 18. 竞品分析

### 18.1 按问题与指标查询竞品表现

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 按问题与指标查询竞品表现 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/competitor-analysis` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `projectId` | integer | 是 | 项目 ID，`ge=1` |
| `prompt_ids` | integer[] | 是 | 至少一个，可重复 query；后端去重并升序归一化；只处理实际传入的 Prompt，不按核心词反查补齐 |
| `metric_code` | string | 是 | 指标编码枚举 5 个短码：`mention_rate`、`top1_rate`、`top3_rate`、`top10_rate`、`comprehensive_rank`（无 `share_of_voice`）。枚举外值（含历史参数名 `metric` 缺失 `metric_code`、旧值 `share_of_voice`）返回 `422` |
| `result_level` | string | 是 | `core_keyword` 或 `prompt`；决定响应是核心词聚合层级还是 Prompt 明细层级 |
| `platform_codes` | string[] | 否 | 平台编码，可重复 query；多个平台取并集 |
| `start_at` / `end_at` | datetime | 否 | ISO8601 时间范围；不传取最新单 Run，传任一边界按项目本地自然日选择每日最新可用 Run |

**Prompt 与响应层级：**

- `result_level=core_keyword`：可跨意图、跨核心词；按 `(prompt_type, core_keyword_id)` 分组，每组合并组内实际传入 Prompt 的原始回答后重新计算（**不平均比率、不合并或平均既有综合排名**），返回一个聚合行。每个 Prompt 必须未软删除、属于当前项目；存在锚点 Run 时必须属于该 Run 的 PromptSet，无命中 Run 时必须属于项目当前 active PromptSet。任一不匹配返回 `40400`。
- `result_level=prompt`：所有 Prompt 必须属于同一 `prompt_type + core_keyword_id`，否则返回 `422`；按 `prompt_id` 分组，每个 Prompt 一个明细行，独立计算自己的 `valid_answer_count` 与 `brands[]`。
- 接口只处理实际传入（去重后）的 `prompt_ids`，不按核心词反查、补齐或自动加入其他 Prompt；不在同一次请求中同时计算核心词父行和 Prompt 子行。响应回显 `result_level`，不回显 `metric_code`、`prompt_ids`、`run_id` 或 `data_scope`。

**成功响应：**

`result_level=core_keyword`（核心词聚合行）：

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
      }
    ]
  }
}
```

`result_level=prompt`（顶层共同分类 + Prompt 明细行）：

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
      }
    ]
  }
}
```

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `result_level` | string | 本次响应层级，`core_keyword` 或 `prompt`，作为两种结构的判别字段 |
| `prompt_type` | string | `result_level=prompt` 时顶层返回的共同意图编码；`core_keyword` 时位于各 `items[]` 内 |
| `prompt_type_label` | string | 意图中文名称，位置同 `prompt_type` |
| `core_keyword_id` | integer | `result_level=prompt` 时顶层共同核心词 ID；`core_keyword` 时位于各 `items[]` 内 |
| `core_keyword` | string | 核心词文本，位置同 `core_keyword_id` |
| `items` | array | 当前层级的表格行；`core_keyword` 时每项为一个核心词聚合行，`prompt` 时每项为一个 Prompt 明细行 |

`items[]`（核心词聚合行）字段：`prompt_type`、`prompt_type_label`、`core_keyword_id`、`core_keyword`、`valid_answer_count`、`valid_question_list`、`brands`。
`items[]`（Prompt 明细行）字段：`prompt_id`、`prompt_text`、`valid_answer_count`、`brands`。
每个 `items[]` 行的 `valid_answer_count` 与 `brands[]` 独立计算，各自独立分母。

`valid_question_list`（**仅 `result_level=core_keyword` 的每个 item 返回**；`result_level=prompt` 的顶层与 items 均不返回）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `valid_question_list` | int[] | 请求 `prompt_ids` 中落入该 `(prompt_type, core_keyword_id)` 组的**全部** `prompt_id`；组内按 `Prompt.sort_order` → `prompt_id` 排序。**与自然样本池无关**：不因 `contains_brand=true`、无回答或平台过滤后无自然样本而剔除，全品牌导向时列表仍为该组请求内全部 prompt；**不反查**核心词下未传入的 Prompt。指标计算口径不变：`valid_answer_count` / `mention_rate` / topN / `comprehensive_rank` 仍仅用自然样本池，自然为空时 `value` 仍为 `null`，可与非空 `valid_question_list` 并存 |

`brands[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | 品牌 ID；前端跨行匹配品牌列必须使用该字段，不依赖数组下标 |
| `brand_name` | string | 品牌名称 |
| `brand_type` | string | `target` 或 `competitor` |
| `value` | string/integer/null | 比率为四位 decimal 字符串（无分母 `null`、分子零 `"0.0000"`）；综合排名为整数 |
| `eligible_answer_count` | integer | 该品牌行实际使用的有效回答分母（2026-08-27 起）：目标品牌为公共 cohort 全部符合条件自然样本；当前 active 竞品为公共 cohort 与 `(brand_id, 当前 activation_generation)` RunBrandScope 的交集。按平台 / Prompt / 时间分组时每个分组**重新计算**，不复用全局分母 |
| `data_status` | string | 该行数据状态：`unavailable` / `incomplete` / `complete`。`eligible_answer_count=0` 时保留品牌行、`value=null`、`data_status=unavailable`（`null` 表示无分母，`"0.0000"` 表示有分母但分子为 0）；有分母但公共范围或分析事实存在缺口 `incomplete`；否则 `complete` |

**`brands[]` 排序规则（core_keyword 与 prompt 明细行共用）：** 目标品牌（`brand_type=target`）固定第一位；竞品（`brand_type=competitor`）按 `value` 排序——比率类（decimal 字符串）**降序**（大者在前）、`comprehensive_rank`（整数名次）**升序**（小者在前，名次更好）、`value=null` 置后；并列时按 `brand_id` 升序。未提及品牌仍保留（`value` 可为 `"0.0000"` 或 `null`）。

**计算口径：**

- 有效回答范围为 scope 选中的 Run ∩ `prompt_ids` ∩ `platform_codes`（如传入）∩ 成功任务 ∩ 非空答案 ∩ 未软删除记录 ∩ `contains_brand=false`。
- 行级 `valid_answer_count` 保留，表示目标品牌 / 公共范围口径；**2026-08-27 起每个品牌行另有品牌专属分母 `eligible_answer_count`**：目标品牌使用公共 cohort 全部符合条件自然样本，当前 active 竞品使用公共 cohort 与 `(brand_id, 当前 activation_generation)` RunBrandScope 的交集。提及率和 Top1/Top3/Top10 的分子/分母按各自品牌行口径计算；有分母但分子为 0 时返回 `"0.0000"`，无分母（`eligible_answer_count=0`）时返回 `null`。无最低样本阈值。
- 模力指数综合排名沿用全 Provider 品牌池（旧代次竞品事实作为 provider 观察事实保留在全池，但不并入当前竞品分数），官方采集排名池只含目标品牌 + 当前 active 竞品；`N_i=0` 品牌不参与排位、综合排名 `null`；仅输出目标品牌与配置竞品名次。
- 核心词聚合行合并该组实际传入 Prompt 的原始回答后重新计算分子、分母和综合排名，**不平均单问题比率，也不合并或平均既有综合排名**；明细行基于单问题回答池重算。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/competitor-analysis" \
  --data-urlencode "projectId=1" \
  --data-urlencode "prompt_ids=101" \
  --data-urlencode "prompt_ids=102" \
  --data-urlencode "metric_code=mention_rate" \
  --data-urlencode "result_level=core_keyword" \
  --data-urlencode "platform_codes=qwen"
```

**错误码：** 项目、目标品牌或 Prompt 不存在/不属于当前数据范围为 `40400`；缺少必传参数（含 `result_level`、`metric_code`）、非法 `metric_code`、非法 `result_level`、Prompt 缺有效意图或核心词、`result_level=prompt` 跨核心词/意图、`start_at > end_at` 为 `422`；项目未启用为 `40001`。

---

### 18.2 全部提及品牌排名（独立接口）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 全部提及品牌排名分页榜 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness` |

**用途：** 「全部提及品牌」页专用。聚合冻结的 provider `allRankings` 事实（`ObservationBrand`：`in_all_rankings=true AND all_rank IS NOT NULL`）实际出现过的品牌；**不读取/解析** `Observation.raw_response_json`。URL 不变，响应契约已相对旧全品牌综合榜变更。

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID，`ge=1`；不传时按时间筛选选择 Run（同 `dashboard/overview`，见 §2.14） |
| `platform_codes` | string[] | 否 | 平台端编码，可重复 query；多个平台取并集 |
| `prompt_ids` | integer[] | 是* | 提示词 ID 列表，`ge=1`，可重复 query；去重升序后进入缓存键。多个 Prompt 取并集。**命中数据范围（有 Run）后业务必填**，不传或传空返回 `422`（`prompt_ids 为必填参数`）；无 Run 时仍返回空榜不报错。选定 Prompt 须未软删、属当前项目且属锚点 Run 的 PromptSet，否则 `40400` |
| `scope` | string | 否 | 品牌范围，枚举 `all` / `followed`，默认 `all`。`all` 返回全部提及品牌（与原行为一致）；`followed` 仅返回目标品牌与当前 active 竞品，名次保持全池名次（过滤后可能跳号）；枚举外值返回 `422` |
| `start_at` / `end_at` | datetime | 否 | 时间筛选（ISO8601）；`end_at` 不得早于 `start_at`，否则 `422` |
| `page` | integer | 否 | 默认 1，`ge=1` |
| `page_size` | integer | 否 | 默认 20，`ge=1, le=200` |

**出参 `data` 字段（`GlobalBrandRankingPageRead`）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | array | 当前页品牌行；全量聚合、分配排名后再分页 |
| `valid_answer_count` | integer | 当前筛选范围内进入自然品牌样本池的有效回答总数（独立统计，不连接品牌排名事实） |
| `total` / `page` / `page_size` | integer | 至少出现在一条 `allRankings` 中的品牌身份总数与分页 |
| `cohort_size` | integer | 排名品牌池大小，等于 `total` |
| `ranking_scope` | string | 固定 `all_rankings` |
| `data_scope` | object | 数据范围与 Run 选择，见 §2.14 |

`items[]` 字段（10 字段）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `mention_rank` | integer | 按 `mention_answer_count` 的**稠密排名**（并列不跳号，如 `1,2,2,3`）；分页后不重编号 |
| `brand_id` | integer/null | 匹配到 `geo_brand` 时返回 ID；未知品牌为 `null` |
| `brand_identity_id` | integer/null | 12 位 Identity ID；Provider-only 品牌返回（此时 `brand_id=null`），配置品牌为 `null` |
| `brand_name` | string | 品牌展示名称 |
| `is_target` | boolean | 是否当前项目本品牌（查询时 active 配置） |
| `is_followed_competitor` | boolean | 是否当前关注竞品 |
| `mention_answer_count` | integer | `allRankings` 包含该品牌的去重有效回答数 |
| `mention_rate` | string/null | `mention_answer_count / valid_answer_count`（4 位小数） |
| `average_rank` | string/null | 品牌 `all_rank` 平均值（1 位小数） |
| `rank_score` | string/null | 覆盖率校正后的指数排名竞争力得分（6 位小数） |
| `comprehensive_rank` | integer/null | 综合名次（仍为竞赛排名：按 `rank_score` 等高→低；分页后不重编号） |

**已删除旧字段：** `provider_brand_name`、`brand_key`、`is_configured`、`rank_observation_count`、`rank_coverage_rate`。

**口径说明：**

- 仅 `allRankings` 事实入榜；仅存在于 `competitorRankings` / `mentionPosition` 的品牌不进入；未观察配置品牌**不补零分行**。
- 分子分母与排名共用自然样本池 `ProviderAnswerScope.ORGANIC_BRAND`（排除 `contains_brand=true` 的品牌导向回答）。
- 配置品牌按 `brand_id` 合并（同答多别名取最小 `all_rank`）；未知品牌按 `normalized_brand_name`；内部身份键不暴露；Provider-only 行返回 `brand_identity_id`。
- `is_target` / `is_followed_competitor` 基于查询时当前 active 配置计算；`scope=followed` 的过滤与 `is_target` / `is_followed_competitor` 标签同源：仅当前 active 且未软删的 target / competitor 品牌进入，未知品牌（无 `brand_id`）不进入。
- 缓存：`scope=followed` 使参数集偏离 canonical，绕过标准 7/30 天缓存；`scope=all` 不进入缓存参数，canonical 键与命中行为不变。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/competitor-analysis/global-rank-competitiveness" \
  --data-urlencode "prompt_ids=101" \
  --data-urlencode "prompt_ids=102" \
  --data-urlencode "platform_codes=qwen" \
  --data-urlencode "scope=followed" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=20"
```

**错误码：** 项目/运行/Prompt 不存在或不属于当前范围 `40400`；有 Run 但缺少 `prompt_ids`、`scope` 枚举外、`start_at > end_at` 或分页非法为 `422`；项目未启用 `40001`。

---

### 18.3 查询模力指数品牌排名榜

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询模力指数品牌排名榜 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/provider-brand-rankings` |

**用途：** 展示模力指数 `allRankings` 中的结构化品牌排名，包含未配置到项目品牌表的未知品牌；适合做第三方 provider 原始排名榜。

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | integer | 否 | 指定运行 ID；不传时按时间筛选选择 Run（metric scope：无时间取最新单 Run，有时间则按项目本地自然日选每日最新可用 Run，见 §2.14） |
| `platform_codes` | string[] | 否 | 平台端编码，可重复 query |
| `start_at` / `end_at` | datetime | 否 | 时间筛选（ISO8601）；`start_at > end_at` 返回 `422` |
| `brand_key` | string | 否 | 标准化品牌键精确过滤 |
| `keyword` | string | 否 | provider 品牌名模糊过滤 |
| `page` | integer | 否 | 默认 1 |
| `page_size` | integer | 否 | 默认 20，1–100 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer/null | 实际采用的运行 ID；无可用模力指数 Run 时为 `null` |
| `rank_source` | string | `molizhishu` 或 `local`；非模力指数 Run 返回空列表且为 `local` |
| `items` | array | 品牌排名项 |
| `total` / `page` / `page_size` | integer | 分页信息 |

`items[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer/null | 已配置品牌 ID；未知品牌为 `null` |
| `brand_identity_id` | integer/null | 12 位 Identity ID；Provider-only 品牌返回（此时 `brand_id=null`），配置品牌为 `null` |
| `provider_brand_name` | string | provider 返回的品牌名 |
| `brand_key` | string | 标准化品牌键 |
| `is_configured` | boolean | 是否匹配项目品牌或启用别名 |
| `is_target` | boolean | 是否目标品牌 |
| `average_rank` | string/null | 原始 `effective_rank` 的平均值 |
| `rank_score` | string/null | 排名竞争力得分，6 位小数；无有效回答为 `null` |
| `rank_observation_count` | integer | 有效排名观测数 |
| `rank_coverage_rate` | string/null | 排名覆盖率，4 位小数；无有效回答为 `null` |
| `comprehensive_rank` | integer/null | 与竞品分析全品牌聚合相同口径的综合排名 |
| `top1_rate` / `top3_rate` / `top10_rate` | string/null | TopN 占比；分母为有效回答数 |
| `observation_count` | integer | 有效排名观测数 |

**口径说明：** 榜单使用与竞品分析相同的全品牌聚合函数，并在全量排名完成后分页，第二页名次延续全量结果；TopN 比率分母为有效回答数。业务指标只读 canonical `ObservationBrand.rank_no`；Provider 诊断可读 `source_rank_json`。配置品牌身份按 `brand_id` 合并，同一回答同一配置品牌的多个 provider 别名取最小 `effective_rank`，避免重复计分；未知品牌按精确 `normalized_brand_name` 独立展示，并返回 `brand_identity_id`。API `brand_ids` 等入参仍只接受配置 `geo_brand.id`，Provider-only 身份不冒充配置品牌 ID。`brand_key` 过滤对配置品牌同时匹配 canonical 品牌名和任一 observed alias，未知品牌仍按精确品牌键匹配。该接口使用 metric scope 选 Run；标准窗口（项目本地近 7/30 天）+ 默认分页的 molizhishu 查询可命中独立 analytics cache（仅加速，不影响正确性，见 §2.14）。

> **本接口为 Provider 原始排名诊断口径（2026-07-27 起明确）：** 聚合时显式使用 `ProviderAnswerScope.ALL_VALID`，`contains_brand` 快照**不影响是否计入**，仍展示 provider 侧全部有效观测。因此本榜单**不代表自然品牌指标**——业务综合排名、自然可见度等请以竞品分析（§18.1，自然样本池）与 `GET /trends` 为准；本接口仅供 provider 原始排名诊断与未知品牌/别名追溯。

---

### 18.4 Provider 原始排名诊断接口

| 项目 | 说明 |
| --- | --- |
| **接口名称** | Provider 原始排名诊断接口 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/provider-brand-rankings/trends` |

**用途：** 诊断某个 provider `brand_key` 在模力指数原始排名数据中的 Run 级平均排名变化，特别适合从 Provider 品牌榜点击未知品牌或 provider 别名后追溯原始观测。业务指标趋势（提及率、排名竞争力、综合排名等）统一使用 [`GET /projects/{project_id}/trends`](#153-按指标查询趋势)。

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `brand_key` | string | 是 | 标准化品牌键 |
| `run_id` | integer | 否 | 指定锚定 Run（history scope）；不传时取最新模力指数 Run。`run_id` 仅锚定 `prompt_set_version` 与 `collection_source`，查询仍覆盖同版本多日 daily-latest Run，**不**只返回该单 Run |
| `platform_codes` | string[] | 否 | 平台端编码 |
| `start_at` / `end_at` | datetime | 否 | 时间范围过滤；`start_at > end_at` 返回 `422` |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_key` | string | 查询品牌键 |
| `rank_source` | string | `molizhishu` 或 `local` |
| `prompt_set_version` | integer/null | 锚定的 Prompt 集版本；趋势仅包含同版本 Run |
| `series` | array | 按 Run 聚合的原始平均排名诊断序列 |

`series[]` 字段：`run_id`、`run_no`、`average_rank`、`observation_count`。

**口径说明：** 本接口不是业务指标趋势接口，不读取确定性指标快照（Observation 指标状态），也不返回 `brand_comprehensive_rank` / `brand_rank_score` 等标准趋势指标。每个 Run 的 `average_rank` 直接从 provider 原始 `effective_rank` 观测聚合（显式使用 `ProviderAnswerScope.ALL_VALID`，`contains_brand` 快照不影响是否计入，**不代表自然品牌指标**）；配置品牌的 `brand_key` 先解析到 `brand_id`，再按 `(answer_id, brand_id)` 去重取最小 `effective_rank`，因此任一别名查询都会返回该品牌完整 Run 序列；未知品牌仍按精确名匹配。缺省 Run 与榜单一致，均限定 `collection_source=molizhishu`，项目最新 Run 为官方采集时不会误判为空。

---

## 19. 报告

### 19.1 创建并生成监测报告

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建监测报告生成任务 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/reports` |

> **异步生成（2026-07 起）：** 本接口创建报告元数据后投递 `generate_report_task` 到 `report` 队列，**不在 API 请求内同步渲染文件**（PDF/Chromium 渲染只发生在报告 worker 中）。响应返回的报告通常为 `status=pending`，不保证响应返回时文件已写入。调用方应使用 `GET /reports/{report_id}` 或 `GET /runs/{run_id}/reports` 轮询状态，待 `status=completed` 后再调用 `GET /reports/{report_id}/download` 下载；未完成报告下载仍返回 `40921`。若多格式入队过程中某个 `send` 失败，失败点及其后续尚未入队的报告会标记为 `failed` 并记录 `error_message`，已成功入队的报告继续由 worker 消费。
>
> **OSS-only（2026-07-29 起）：** 本接口创建的为 `report_type=single_run` 的新报告，渲染成功后上传 OSS（写 `oss_id`），**不再写本地文件**（`relative_storage_path=null`）。历史已有本地路径的报告仍可下载；新 OSS 报告下载见 [19.4](#194-下载报告文件) 的 `40922`。系统另有周期报告（`run_id=null`，按 `period_start`/`period_end` 左闭右开，daily-latest scope），不写入 `geo_schedule`；列表见 [19.7](#197-项目报告中心)。一期 `structured` 周期报告 2026-08-24 起**无固定 Cron**（仅手动触发，见 [19.8](#198-手动触发项目周期报告生成)），二期 `competitive_periodic_v2` 由订阅自动周报触发（见 [19.10](#1910-二期报告模板订阅)）。

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `formats` | string[] | 否 | `["md","html"]` | 支持 `md`、`html`、`pdf`，自动去重 |

> **报告模板说明（2026-07-21 起，2026-07-27 更新）：** `md` / `html` / `pdf` 三种格式共用同一份结构化 `ReportDocument`。`html` 与 `pdf` 均按“报告简介 → 整体表现 KPI → 整体表现诊断 → 平台品牌得分 → 品牌/竞品排名 → 问题场景热力图 → 信源分析 → 来源追踪 → 优化建议”的模块顺序渲染，主色紫色、卡片化排版、表格内嵌进度条与热力图。品牌/竞品综合排名表三种格式固定 5 列：`品牌`、`品牌提及率`、`综合排名`、`声量份额`、`品牌得分`；模力指数 Run 的综合排名优先读取 `brand_comprehensive_rank` 整体快照（自然样本池口径 `metric_scope=organic_brand`），历史缺快照或非模力指数 Run 回退到竞品分析同源口径。**缺失数据的模块会自动省略**（如无 `brand_metrics` 不输出品牌排名、无正/中/负情感率不输出舆情模块、无来源数据不输出引用源模块），不输出空壳、不调用 LLM 编造指标。**自然样本池省略规则（2026-07-27 起）：** 报告简介标注「自然品牌样本 N 条 · 排除品牌导向回答 M 条」（`brand_metric_answer_count` / `excluded_brand_answer_count`）；当 `brand_metric_answer_count=0`（全部问题均为品牌导向）时，品牌排名/得分模块省略，但基于全量有效回答的引用源/情感等模块仍正常渲染。`html` 导出与 `GET /runs/{run_id}/reports/preview` 预览输出同一份结构化 HTML；`pdf` 默认经 Chromium/Playwright 将该 HTML 打印为 PDF，Chromium 不可用时按配置回退 ReportLab 结构化 PDF（接口入参/出参与下载方式不变）。
>
> **PDF 引擎配置：** 由 `REPORT_PDF_ENGINE`（`chromium` 默认 / `reportlab`）、`REPORT_PDF_ENABLE_FALLBACK`（Chromium 失败是否回退）、`REPORT_CHROMIUM_EXECUTABLE_PATH`（显式指定 Chromium 可执行文件路径；未设置时使用 Playwright 自带 headless shell）、`REPORT_PDF_RENDER_TIMEOUT_MS` 控制；预览接口由 `REPORT_PREVIEW_ENABLED` 开关。生产视觉严格模式建议 `REPORT_PDF_ENGINE=chromium` 且 `REPORT_PDF_ENABLE_FALLBACK=false`，可用性优先建议保留 fallback。

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 运行 ID |
| `reports` | array | [ReportOut](#213-reportout报告元数据) 列表 |

**常见错误：** 分析未完成 HTTP `409`，`code=40920`；格式不支持 `40060`

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/1/reports" \
  -H "Content-Type: application/json" \
  -d '{"formats": ["md", "html", "pdf"]}'
```

---

### 19.2 分页查询运行报告

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询运行报告 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/reports` |

**Query 入参：** `page`（默认 1）、`page_size`（默认 20，1–100）

**出参：** 分页 [ReportOut](#213-reportout报告元数据) 列表（仅该 Run 的 `single_run` 报告；周期报告 `run_id=NULL` 不在此列）

---

### 19.3 获取报告状态与元数据

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取报告状态与元数据 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/reports/{report_id}` |

**出参 `data`：** [ReportOut](#213-reportout报告元数据)

**常见错误：** HTTP `404`，`code=40420`

---

### 19.4 下载报告文件

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 下载报告文件 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/reports/{report_id}/download` |

**入参：** 无

**出参：** **非 JSON**，返回文件二进制/文本流

| 响应头 | 说明 |
| --- | --- |
| `Content-Type` | `text/markdown; charset=utf-8`、`text/html; charset=utf-8` 或 `application/pdf` |
| `Content-Disposition` | `attachment; filename="<file_name>"` |

**常见错误：**

| 场景 | HTTP | code | 说明 |
| --- | --- | --- | --- |
| 报告未生成完成 | 409 | `40921` | 继续轮询状态 |
| 新 OSS-only 报告 | 409 | `40922` | 「OSS 报告下载暂未支持」；历史本地报告（有 `relative_storage_path`）仍可下载 |

**调用示例：**

```bash
curl -O -J "http://127.0.0.1:8000/api/geo-monitoring/reports/1/download"
```

---

### 19.5 删除报告

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除报告 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-monitoring/reports/{report_id}` |

**出参 `data`：** 被删除报告的 [ReportOut](#213-reportout报告元数据)

> 只软删除数据库记录；历史本地报告同时移除本地文件，**OSS 对象不删除**。

---

### 19.6 预览结构化 HTML 报告

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 预览结构化 HTML 报告 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/runs/{run_id}/reports/preview` |

**Query 入参：**

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `template` | string | `structured` | 预留字段，第一阶段仅支持 `structured` |

**出参：** **非 JSON**，返回 `text/html; charset=utf-8` 结构化 HTML（与 `formats=["html"]` 导出、`formats=["pdf"]` 的 HTML 主路径共用同一份 `ReportDocument`）

| 响应头 | 说明 |
| --- | --- |
| `Content-Type` | `text/html; charset=utf-8` |
| `Cache-Control` | `no-store` |

**权限与校验：** 复用 `get_run` 的存在性校验与租户权限校验；分析未完成时不允许预览。HTML 模板不引用外部 CDN / 远程字体 / 远程 JS，所有动态文本均 HTML 转义。

**常见错误：**

| 场景 | HTTP | code | 说明 |
| --- | --- | --- | --- |
| Run 不存在 | 200 | `40400` | 复用 `get_run` |
| 分析未完成 | 409 | `40920` | 与生成报告一致 |
| 预览被关闭 | 403 | `40320` | `REPORT_PREVIEW_ENABLED=false` |
| 不支持的模板 | 400 | `40060` | `template` 非 `structured` |

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/runs/1/reports/preview"
```

---

### 19.7 项目报告中心

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 分页查询项目报告中心 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/reports` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `page` / `page_size` | integer | 否 | 默认 1 / 20，`page_size` 最大 100 |
| `report_type` | string | 否 | `single_run` / `weekly` / `monthly` / `quarterly` / `yearly` |
| `template_code` | string | 否 | 报告模板筛选：`structured` / `competitive_periodic_v2`；不传返回全部模板 |
| `status` | string | 否 | 报告状态过滤（默认 `completed`） |
| `keyword` | string | 否 | 按 `file_name`（报告名称）模糊匹配，大小写不敏感；空白忽略；`%`、`_`、`\` 按字面量处理，不会被当作 SQL LIKE 通配符 |
| `start_at` / `end_at` | datetime | 否 | 按周期相交筛选：`period_end > start_at` 且 `period_start < end_at`；传入任一时间边界时**只返回周期报告**（`single_run` 不参与） |
| `version_scope` | string | 否 | `all` / `latest`，默认 `all`（保持既有行为）。`latest` 在项目、删除状态、`status`/`report_type`/`period`/`keyword` 等既有筛选**之后**按逻辑周期（`project_id + report_type + period_start + period_end + format + template_code`）归并，只保留 `generation_no` 最大的未删除版本；分页 `total` 与 `items` 同口径 |

**出参：** 标准分页 `{ items, total, page, page_size }`，`items[]` 为 [ReportOut](#213-reportout报告元数据)（含 `run_id`/`report_type`/`period_start`/`period_end`/`oss_id`/`relative_storage_path`/`generation_no`/`supersedes_report_id`/`is_latest`）。

**周期报告命名（新建写入 `GeoReport.file_name`，不再使用 `report-{type}-{yyyymmdd}-{yyyymmdd}.pdf`）：**

| 类型 | 格式 | 示例 |
| --- | --- | --- |
| `weekly` | `{品牌} {ISO年} 年第 {ISO周} 周综合监测分析报告.pdf` | 宋城千古情 2026 年第 29 周综合监测分析报告.pdf |
| `monthly` | `{品牌} {年} 年 {月} 月综合监测分析报告.pdf` | 宋城千古情 2026 年 6 月综合监测分析报告.pdf |
| `quarterly` | `{品牌} {年} 年{第n}季度综合监测分析报告.pdf` | 宋城千古情 2026 年第二季度综合监测分析报告.pdf |
| `yearly` | `{品牌} {年} 年全年综合监测分析报告.pdf` | 宋城千古情 2026 年全年综合监测分析报告.pdf |

品牌取项目 active 目标品牌名；无则回退项目名，再回退「未命名品牌」。周序号使用 ISO 周（`period_start.isocalendar()`）。`file_name` 总长不超过数据库字段 `String(255)`：优先保留完整周期后缀，必要时截断品牌名前缀。仅影响新建周期报告；已存在记录复用时不改名。历史失败（或超时可回收）的周期报告在下一次通过周期接口或批次重试入队前，会在同一条 `geo_report` 记录中补齐 `.pdf` 后再投递报告 worker。强制再生新建版本的 `file_name` 为第 1 代文件名加「（第 N 版）」后缀（为版本后缀预留长度后截断，始终受 255 字符上限保护）。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/1/reports" \
  --data-urlencode "report_type=weekly" \
  --data-urlencode "keyword=周综合" \
  --data-urlencode "page=1"
```

---

### 19.8 手动触发项目周期报告生成

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 手动触发项目周期报告生成 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/reports/periodic` |

复用周期报告生成链路（`periodic_service`；一期固定全项目定时任务已于 2026-08-24 下线，`structured` 周期报告当前仅由此手动接口触发），不接受任意报告指标 JSON；报告数据由 `project_id + report_type + period_start + period_end` 决定，按 daily-latest scope 从已有分析结果聚合。默认只入队，不在 API 请求内同步渲染 PDF 或调用 OSS。

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `report_type` | string | 是 | — | `weekly` / `monthly` / `quarterly` / `yearly`；非法值（如 `daily`）返回 `code=40060`（由 service 校验，不走 FastAPI `422` Literal 校验） |
| `period_start` | datetime | 是 | — | 周期左闭边界；仅接受 UTC 时间（`Z` 或 `+00:00`），裸时间或非 UTC 偏移返回 `code=422`（上海自然周/月/季/年仅用于计算业务周期与报告命名，不入参） |
| `period_end` | datetime | 是 | — | 周期右开边界；仅接受 UTC 时间（同 `period_start`） |
| `template_code` | string | 否 | `structured` | 报告模板：`structured`（一期）/ `competitive_periodic_v2`（二期品牌竞争分析）。二期仅接受 `weekly`（月/季/年返回 `40060`），固定 `format=pdf` |
| `prompt_ids` | integer[] | 否 | — | 二期模板限定报告问题范围（随 `data_scope_snapshot` 快照保存并透传到当前/上期/趋势 scope）；空/不传 = 全量 |
| `enqueue` | boolean | 否 | `true` | 是否投递 `generate_report_task` |
| `force_regenerate` | boolean | 否 | `false` | 为 `true` 时按版本重生成规则处理：当最新已完成版本为具备完整 schema v2/v3 冻结数据范围的 `competitive_periodic_v2` weekly PDF 报告时，基于来源报告冻结的同一批「当前周期 + 上一周期」Run 数据创建下一代新版本；旧报告记录与 OSS 文件保持不变 |

**出参 `data` 字段：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `action` | string | `created` / `regenerated` / `reused` / `completed` / `generating` / `deleted` / `no_data`；`regenerated` 表示强制再生成功创建了下一代新版本 |
| `source_report_id` | integer/null | 强制再生新建版本的直接前驱版本 ID（即 `report.supersedes_report_id`）；无前驱时为 `null` |
| `enqueue_failed` | boolean | 入队是否失败 |
| `error_message` | string/null | 入队异常摘要（入队失败时固定为「周期报告入队失败」；异常细节只写服务端日志） |
| `report` | object/null | [ReportOut](#213-reportout报告元数据)；无数据或软删除占键时为 `null` |

**行为说明：**

- 仅允许自然周期边界；非法周期返回 `code=40060`；模板与报告类型组合非法（如二期 + 非 `weekly`）同样返回 `40060`。
- 新建周期报告固定 `format=pdf`、`run_id=null`、`relative_storage_path=null`，`file_name` 使用中文展示名（一期命名规则见 [19.7](#197-项目报告中心)；二期格式为 `{品牌} {2026 年第 N 周 / 2026 年 M 月 / 2026 年第 Q 季度}品牌竞争分析报告.pdf`）。
- 二期模板复用一期 PDF 链路（`Jinja HTML → Playwright/Chromium → PDF → OSS`，共用 `REPORT_PDF_ENGINE` / `REPORT_PDF_RENDER_TIMEOUT_MS` / `REPORT_CHROMIUM_EXECUTABLE_PATH`）；Chromium 失败时报告失败并进入既有失败/重试流程，**不降级**交付缺章 PDF（不受 `REPORT_PDF_ENABLE_FALLBACK` 影响）。
- 已存在同项目、同周期、同类型（含模板）PDF 报告时复用现有记录；一期与二期可在同一自然周期并存；已完成报告不重复入队。
- 二期报告生成阶段（`report-worker`）会调用 Agent LLM 生成第 3 章「指标分析（优化哪个信源）」：LLM 输入为监测域确定性事实快照（第 1 章 KPI 与作品引用聚合，不含完整 Prompt、回答正文与密钥），输出经 Pydantic 校验后持久化；`geo_report` 新增 `report_llm_input_snapshot` / `report_llm_input_hash` / `report_llm_schema_version` / `report_llm_result_json` / `report_llm_model` / `report_llm_generated_at` 审计列（迁移 `geo_monitoring_0049`，仅存库不进普通 API 响应）；迁移 `geo_monitoring_0050` 删除无消费者的 `geo_report_generation_projection` 表并兼容清理历史行动项表残留（升级前需备份数据库与报告目录）。LLM 失败或未配置时报告进入既有 `failed` 状态，不交付缺章 PDF；没有已发布的信源事实时不调用 LLM，报告正常完成并提示。配置：`REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED`（默认 `true`）/ `REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS`（默认 `90`）/ `REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS`（默认 `2`），provider / base URL / key / model 仍来自 `AGENT_LLM_*`。
- 状态决策统一基于**最新版本**（`generation_no DESC, id DESC`；默认 `force_regenerate=false` 与强制再生一致）。`force_regenerate=true` 时：无任何记录时与普通首次创建一致（`created`，generation_no=1）；最新版本已完成、为 `competitive_periodic_v2` 且 schema v2/v3 冻结快照完整时创建下一代（`action=regenerated`）；最新版本 `pending` / 未超时 `generating` 时合并该版本（`reused` / `generating`），不新建；`failed` / 超时 `generating` 时复用原行按既有机制重试；最新版本已完成但模板/类型/格式不合格、schema v1、快照缺失/非法/元数据不一致（含 v3 品牌比较范围缺失或非法）时返回 HTTP 409 `code=40923`（`details` 至少包含 `report_id`、`scope_schema_version`（若有）及缺失/非法字段，不泄露 Run ID 与 LLM 审计内容，**绝不回退到实时数据**）；仅有软删除行时沿用 `action=deleted`，不复活、不新建。`enqueue=false` 时新建版本保持 `pending` 但不投递 Worker。
- 强制再生**深拷贝来源冻结快照**（`scope_schema_version=2` 的 `current.run_ids` / `previous.run_ids` / `prompt_ids` / `platform_codes` / `comparison` 与两期完整度，或 `scope_schema_version=3` 的上述字段 + `metric_definition_fingerprint` + `brand_comparison_scope`）与全部报告 LLM 审计字段（`report_llm_*`）：Worker 只使用冻结 Run ID 重建当前/上期/合并范围，**不再次调用报告 LLM**，也不触发实时 cohort 解析；周期内新增 Run、删除 Run 关联、引用事件或补投影均不影响再生统计与作品引用章节。快照 `comparison` 缺失或 `comparable` 非布尔时按 40923 拒绝；历史 schema v1 快照（仅当前期 `run_ids`）不做猜测式回填，不可再生。**schema v3（2026-08-27 起）：** 子版本继承来源冻结的 Run / Prompt / 平台 / 周期与比较元数据，按再生时点重新冻结当前品牌集合写入自己的 v3 字段并创建下一代 `generation_no`；legacy v2 来源允许生成 v3 子版本，但不回填 / 改写 v2 父记录。
- 强制再生全程不覆盖、不删除、不移动旧报告记录与 OSS 文件；并发请求以数据库版本唯一键（六元组 + `generation_no`）为最终裁决，发生唯一键冲突时服务回滚并重新读取最新版本——非终态合并复用、completed 以该版本为来源受控再生成（不抛 500），循环上限防活锁。
- `geo_report` 新增 `generation_no`（非空，默认 1，`>= 1`）与 `supersedes_report_id`（可空，自引用 `geo_report.id`，带索引）；周期唯一键 `uq_geo_report_period` 由六列扩展为七列（含 `generation_no`），历史行回填为 1。迁移 `geo_monitoring_0051`（down_revision `geo_monitoring_0050`），downgrade 完整逆转新增约束/外键/列，不触碰报告文件。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/1/reports/periodic" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <your-token>" \
  -d '{"report_type":"weekly","period_start":"2026-08-10T00:00:00+00:00","period_end":"2026-08-17T00:00:00+00:00","template_code":"competitive_periodic_v2","enqueue":true}'
```

---

### 19.9 预览二期竞争周期报告（无副作用）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 预览二期竞争周期报告 HTML |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/reports/periodic/preview` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `report_type` | string | 是 | — | 仅 `weekly`（二期模板组合校验；月/季/年返回 `40060`） |
| `period_start` / `period_end` | datetime | 是 | — | 自然周期边界；仅接受 UTC（同 §19.8），非法自然周期返回 `40060` |
| `template_code` | string | 否 | `structured` | 当前仅支持 `competitive_periodic_v2`；传 `structured` 返回 `40060` |

**行为说明：**

- **无副作用**：不创建 `GeoReport` 记录、不投递 Worker、不上传 OSS、不调用 LLM。
- 受 `REPORT_PREVIEW_ENABLED` 控制，关闭时返回 `40320`。
- 返回 HTML（`text/html`，`Cache-Control: no-store`），可直接用浏览器或 iframe 嵌入。

---

### 19.10 二期报告模板订阅

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询 / 写入二期模板自动报告订阅 |
| **请求方式** | `GET` / `PUT` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` |

**Query：** `report_type`（仅 `weekly`，默认 `weekly`；2026-08-24 起月报/季报已下线，传其他值由参数校验返回 `422`）。

**GET 出参 `data`：** `project_id`、`template_code`（恒 `competitive_periodic_v2`）、`report_type`、`enabled`（无订阅行时默认 `false`）、`prompt_ids`、`location_label`、`display_title`、`display_subtitle`。

**PUT Body：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `enabled` | boolean | 否 | `false` | 显式启用/停用订阅；停用只跳过后续批次，**不删除历史 PDF** |
| `prompt_ids` | integer[] | 否 | `null` | 限定问题范围；空/`null` = 全量 |
| `location_label` | string/null | 否 | — | 封面地点 |
| `display_title` / `display_subtitle` | string/null | 否 | — | 封面展示标题 / 副标题 |

**行为说明：**

- 唯一键 `project_id + template_code + report_type`；仅二期模板可订阅，其余模板返回 `40060`。
- 二期订阅批次默认扫描全部 active 项目生成（`Asia/Shanghai`）：**仅周报每周一 07:00**（月报/季报已于 2026-08-24 下线）；一期四个全项目周期任务已下线，`structured` 周期报告仅保留手动触发（见 §19.8）。
- 封面配置在建档时刻随 `data_scope_snapshot` 快照，排队/重试期间修改订阅不影响已建档报告。

---

### 19.11 运营行动项台账（二期报告配套）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 运营行动项台账 CRUD |
| **请求方式** | `GET` / `POST` / `PATCH` / `DELETE` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/report-actions`；`.../report-actions/{action_id}` |

- `GET`：分页查询（`page` / `page_size` 默认 1/20、最大 100，`status` 筛选），返回标准分页 `{ items, total, page, page_size }`。
- `POST`：创建行动项；`PATCH .../{action_id}`：更新；`DELETE .../{action_id}`：软删除。
- `expected_metrics` 必须带 `kind='target'`（人工运营目标，与监测事实隔离），否则 `422`。

**`items[]` 字段：** `id`、`project_id`、`priority`（`P0`/`P1`/`P2`）、`action_type`（`source`/`content`/`publication`/`other`）、`title`、`description`、`period_start`/`period_end`（UTC `Z`）、`linked_source_domain`、`optimization_issue_id`、`article_id`、`tracked_work_id`（均为外部 ID，写入时校验项目内可见）、`target_prompt_ids`、`target_platform_codes`、`expected_metrics`、`owner`、`status`（`draft`/`planned`/`in_progress`/`completed`/`cancelled`）、`completed_at`、`result_summary`、`actual_metric_snapshot`、`created_at`/`updated_at`。

**行为说明：**

- 跨项目/租户资源不可见或关联资源（`tracked_work_id` / `article_id` / `optimization_issue_id`）不可见返回 `40430`。
- 返稿事实不另设台账接口：统一由作品管理（`geo_tracked_work` 单条/批量导入）与作品引用追踪提供；内容发布排期本期未上线，无对应接口。

---

## 20. 品牌情绪分析

对 Prompt 文案包含目标品牌（Run 创建时冻结的 `contains_brand=true`）的回答提取目标品牌短语级评价词（方向含正向/负向/中性）。读接口只返回**当前活动目标品牌**的提取结果；无活动目标品牌时返回空 `items` + `data_scope`。历史不补算；不进入报告导出；提取失败写 `failed` extraction，不影响主 run `analysis_status`。

> **评价词来源（2026-09-05 起）：** `collection_source=molizhishu` 的 `brand_role='target'` 品牌以 Provider `data.keywordEvaluations` 为权威——`keyword`/`nature`/`context` 分别映射短语（`raw_phrase`+`normalized_phrase`）/情感方向（`sentiment`）/证据文本（`evidence_text`），`keyword` 不要求是 `context` 的精确子串，但完整 `context` 必须是回答原文子串；分析阶段不再为该来源调用评价词 LLM。Provider 评价词 `confidence=null`、`extraction_model_provider=molizhishu`、`extraction_model_name=null`，不合成置信度。`keywordEvaluations` 字段缺失/外层类型非法/非空数组全部非法/空数组且无合法 `provider_sentiment` 时情感不可用（短语清空、`sentiment_label=null`），**任何不可用路径都不回退**评价词 LLM；`keywordEvaluations=[]` 且 `provider_sentiment` 合法时短语为空、标签采用 Provider 值。其他来源仍由 Agent LLM 提取；历史回答不回填、不从 `raw_response_json` 回退解析评价列表。

> 读接口统一走 `ObservationScope` + Metric Engine：情感结果读 `BrandSentimentPhrase`（`answer_id` 为 12 位 Observation ID），presence / coverage 与目标品牌情感率使用固定 `brand_directed_valid` 分母；不兼容 sentiment / metric version 的 Run 排除。
>
> 提取范围**只**读冻结快照 `contains_brand` 严格 `bool`；不得回退 Prompt 文本匹配。快照为 `false` 时跳过 LLM 并写 `skipped`（`error_message=query_task_contains_brand_false`）。
>
> **时间入参约束：** `start_at` / `end_at` 必须带时区偏移（`Z` 或 `+00:00` 等任意偏移均可），裸时间返回项目统一参数校验响应 `code=422`；带偏移时间归一化到 UTC 后参与筛选。出参 `data_scope.start_at` / `end_at` 归一化为 UTC `Z` 回显；`phrases` 的 `latest_seen_at` 与 `phrases/{normalized_phrase}/answers` 的 `run_completed_at` 统一输出 UTC `Z` 格式。

### 20.1 情绪筛选项

| 项目 | 说明 |
| --- | --- |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brand-sentiment/filters` |

**Query：** `project_id`（必填）。

**出参 `data`：** `sentiments[]`（`value`/`label`，当前 `positive`/`negative`/`neutral`，2026-09-05 起新增 `{"value": "neutral", "label": "中性"}`）与 `note`（提示项目/平台/Prompt 复用既有接口）。

### 20.2 品牌导向情感六类结果分布

| 项目 | 说明 |
| --- | --- |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brand-sentiment/overview` |

**Query 入参：** `project_id`（必填）、`run_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`。

**出参 `data`：**

| 字段 | 说明 |
| --- | --- |
| `positive` / `neutral` / `negative` / `mixed` / `not_mentioned` / `unavailable` | 六类 outcome，各含 `numerator`、`denominator`、`rate`（decimal 字符串；无分母 `null`） |
| `brand_directed_answer_count` | 固定 `brand_directed` 分母（品牌导向有效回答数） |
| `sentiment_unavailable_rate` / `sentiment_positive_presence_rate` / `sentiment_negative_presence_rate` / `sentiment_coverage_rate` | presence / coverage 比率（decimal 字符串；无分母 `null`；`mixed` 同时计入正负 presence） |
| `data_status` | `available` / `unavailable` 等质量状态 |
| `data_scope` | 数据范围与 Run 选择，见 §2.14 |

语义硬约束：失败进入 `unavailable`，**不得改写为 `neutral`**。

### 20.3 正负向情绪占比趋势

| 项目 | 说明 |
| --- | --- |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brand-sentiment/trend` |

**Query 入参：** `project_id`（必填）、`run_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`（**已移除** `prompt_type`）。

**出参 `data`：**

| 字段 | 说明 |
| --- | --- |
| `items[]` | 按天聚合全平台，每天一条：`date`、`positive_rate`、`negative_rate`（decimal 字符串；无分母 `null`） |
| `data_scope` | history scope（daily-latest），见 §2.14 |

趋势分母为固定 `brand_directed_valid` presence 口径；分子：至少命中一个对应情绪短语的回答数（同一回答可同时计入正负）。**趋势不包含中性序列**（词云/filters 虽新增中性项，`trend` 仍只返回 `positive_rate`/`negative_rate`）。`run_id` 仅锚定版本与来源（同 §2.14 history scope）。

### 20.4 情绪词云

| 项目 | 说明 |
| --- | --- |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brand-sentiment/phrases` |

**Query 入参：** `project_id`、`run_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`、`sentiment`（`positive`/`negative`/`neutral`；2026-09-05 起支持 `neutral`，不传默认返回三种情感方向）、`keyword`、`page`（默认 1）、`page_size`（默认 20，最大 100）。**已移除** `prompt_type`。

**出参 `data`：** `items[]`（含 `normalized_phrase`、`sentiment`、`answer_count`、`answer_ids` 去重排序、`latest_seen_at` 等）、`total`/`page`/`page_size`、`data_scope`。`latest_seen_at`（ISO-8601 或 `null`）为该短语最近一次被看到的观测采集时间（按 `(sentiment, normalized_phrase)` 分组取最大 `Observation.collected_at`；`collected_at` 为 `null` 的观测不参与，组内全部为空时返回 `null`）。词云大小默认可按 `answer_count`；`answer_ids` 为 12 位 Observation ID，可用其跳转 [13.2](#132-获取答案详情)/[13.3](#133-批量获取答案详情)。

### 20.5 评价词下钻原始问答

| 项目 | 说明 |
| --- | --- |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/answers` |

**Query 入参：** 同词云筛选（含 `run_id`），另可带 `prompt_type`、`sentiment`（同词云，支持 `positive`/`negative`/`neutral`）、`keyword`、分页。

**出参 `data`：** 分页原始问答列表（下钻 Observation 文本，`answer_id` 为 12 位 Observation ID）+ `data_scope`。`items[]` 的 `confidence`（评价词置信度）为 `string/null`：Provider（molizhishu `keywordEvaluations`）项返回 `null`，Agent LLM 提取项返回实际置信度字符串。

---

## 21. 作品引用追踪

作品引用追踪属于监测域，复用已通过完整性门禁的 `ObservationCitation` 事实，
不创建新的 AI 采集任务。标准前缀为 `/api/geo-monitoring`，兼容前缀为
`/api/v1/geo-monitoring`；旧 `/api/geo-generate/.../citation-tracking` 已删除并返回 HTTP 404。
整组接口受普通 Bearer 鉴权、租户隔离和 `WORK_CITATION_TRACKING_ENABLED` 开关保护；开关关闭时返回 `40400`。

### 21.1 接口矩阵

以下路径均位于 `/projects/{project_id}/citation-tracking` 下：

| 方法 | 相对路径 | 用途与主要返回 |
| --- | --- | --- |
| GET | `/summary` | 概览 KPI、信源排行、平台分布和实际数据范围 |
| POST | `/works/batch` | 原子批量添加 1–100 个作品；任一行失败则整批不写入 |
| GET | `/works` | 作品筛选、排序和分页，`page_size` 仅支持 10/20/50 |
| POST | `/works/import` | 上传真实格式 `.xls`/`.xlsx` 并原子导入 |
| GET | `/works/import-template?format=xls\|xlsx` | 下载导入模板（表头：「文章链接」「文章标题」必填，「发稿时间」「作者」可选；旧两列模板仍可导入） |
| GET | `/works/export` | 下载含作品汇总和引用明细两个工作表的 XLSX（不再包含「查询范围」工作表） |
| GET | `/works/{work_id}` | 作品指标、信源与平台明细（详情 `citation_summary` 含引用天数，不含 `citation_count`） |
| GET | `/works/{work_id}/trend` | 作品引用日趋势：按项目时区补齐零值的 `items`；多平台合并时 `citing_prompt_count` 从事件表按 `stat_date` 精确去重 |
| GET | `/works/{work_id}/citations` | 引用证据分页，`page_size` 1–100 |
| POST | `/works/{work_id}/projection/retry` | 幂等重试作品投影（更高代 `manual_retry`，运行中重复调用只合并更高代），返回 `WorkProjectionRead`；功能关闭时 `40400` |
| DELETE | `/works/{work_id}` | 软删除作品及其 URL 别名 |

### 21.2 查询、统计与状态口径

- `summary`、`works`、`export`、详情、趋势和引用证据支持 `start_at` / `end_at`、`platform_codes`；两个时间边界必须同时提供、必须含时区，范围不超过 366 天。不传时按项目时区查询最近 7 个自然日。
- 列表/导出另支持 `keyword`、`source_keyword`、`link_status=normal|invalid`；列表支持 `sort_by=created_at|first_cited_at|last_cited_at|citation_count`（后两者按查询时间范围与平台筛选内统计，tiebreaker 为作品 id；未引用作品 `last_cited_at=null` 在 asc/desc 均排最后、`citation_count=0` asc 在前 desc 在后）与 `sort_order=asc|desc`。
- `summary`、`works`、详情、趋势和引用证据返回**共享查询范围** `query_scope`（`requested_period`、`calculated_period`、`status=complete|partial|unavailable`、`is_complete`、`reason`、`calculated_through`），一次请求只解析一次实际统计区间，所有数值型接口使用同一口径；`status=unavailable` 时概览范围指标、`citation_summary`、证据范围 `total` 统一为 `null`（不伪造零值），趋势 `items=[]`；`allow_partial` 在 `works` 与详情保留接收但**不再影响任何结果**（OpenAPI 标记 deprecated）。
- 列表、详情、趋势、引用证据和重试接口返回作品级 `projection`（`WorkProjectionRead`：`status=processing|stale|failed|failed_stale|completed`、`operation`、`has_snapshot`、`is_current`、`is_complete`、`window_start_at`、`coverage_start_at`、`coverage_through_at`、`requested_at`/`completed_at`、`projected_event_count`、`error_code`）；投影读开关开启时，概览 `data_scope` 额外返回 `projection_status`、`projection_version`、`projection_updated_at`、`calculated_through`、`has_stale_projection`。**仅 `completed` 时数值为真实值**：无快照时 `summary` 为 `null`，不得把 `null` 当 0 展示；`stale`/`failed_stale` 展示旧快照并提示「数据正在补录更新」。**趋势接口的 `projection` 由 `{status, version, updated_at}` 破坏性改为 `WorkProjectionRead`（`version`/`updated_at` 已删除）**，依赖旧字段的读取会得到 `undefined`。
- 引用证据分页新增 `monitoring_at`、`source_collected_at`、`is_late_arrival` 三个字段；兼容字段 `collected_at` 继续表示 Observation 实际到达时间。业务归属时间统一来自冻结的 `MonitorRun.completed_at`（补录不修改原 Run 完成时间），API 时间戳输出带 `Z` 或明确 UTC offset。
- 作品详情 `citation_summary` **移除 `citation_count`、新增 `citation_days`**（integer，非空：被引用次数不为 0 的去重自然日总和，统计全追踪历史，不受请求时间与平台筛选影响）；`query_scope.status='unavailable'` 时仍为 `null`。列表与导出继续使用含 `citation_count` 的 `CitationSummary`，`sort_by=citation_count` 不变。
- 作品列表/详情新增可空 `author`；手工批量添加与导入支持 `author`、`published_at`（导入「发稿时间」接受 `yyyy-MM-dd HH:mm` / `yyyy-MM-dd HH:mm:ss`，naive 按上海时区解释转 UTC，非法格式行级 `42215`）。
- 一次引用事件按“一个 eligible Observation 对一个作品”确定性去重；同一回答中 submitted、redirect、canonical 多个 URL 命中同一作品仍只计一次。统计由 SQL/Python 计算，LLM 不参与引用次数。
- URL 通过版本化规范化键 `url_match_version + url_match_hash` 精确匹配；存量引用哈希未完成回填前不得启用功能。
- 作品链接状态为 `checking`、`normal`、`invalid`、`unknown`。**手工新增与批量导入的作品默认 `checking`（「待检查」）**，首次检查成功后才写 `normal`；直接投递失败（`link_check_queued=false`）不回退 `normal`，由恢复扫描补派。首次 404/410 在连续失败数为 1 时保持原状态、达到 2 时置 `invalid`；瞬时请求失败连续 3 次置 `unknown`；`unsafe_url` 立即置 `invalid`。链接检查由独立 `work_link_check` 队列异步执行；业务接口不等待公网请求。每日周期复查只覆盖维护边界前滚动 `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS`（默认 30）内创建且已到期的作品，首次直接检查与恢复扫描不受窗口限制，超过窗口的作品保留最后状态与检查元数据。
- 导出文件（XLSX）内的时间字段统一转换为上海时区（UTC+8）展示，格式 `YYYY-MM-DD HH:MM:SS`（无毫秒）；API JSON 响应不受影响。

### 21.3 批量、文件与安全限制

- **去重语义分离：** 手工批量（`/works/batch`）对项目内重复 URL 返回 HTTP 409 + `40944`（`reason=duplicate_in_project`），任一行失败整批不写入；导入（`/works/import`）改为**重复成功跳过**——文件内重复按规范化匹配键（`version` + `sha256` + `normalized_url`）保留首行，后续行返回 `reason=duplicate_in_file` + `duplicate_of_row_no`，项目内已追踪（未软删除别名命中）返回 `reason=duplicate_in_project` + `existing_work_id`，成功响应新增 `unique_row_count` / `skipped_count` / `skipped_items`；全部行被跳过仍返回 `code=0`、`created_count=0`、`items=[]`。非重复校验错误保持原子失败 `42215`，行级错误 `data.errors[].message` 带「第 N 行：」前缀（手工添加场景为请求项序号）。
- 作品标题 `TrackedWorkCreateInput.title` 不受 255 字符限制（`TEXT` 存储，保留去首尾空白后非空）；URL 仍受 2048 字符匹配限制。
- 批量新增/导入创建作品时按域名分类入库：项目/品牌官方域名 → `geo_domain_source_type` 缓存表 → 确定性规则 → LLM 域名分类器（`WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED` 默认 `true`，未命中域名在请求内批量调用、成功结果写回缓存并回写 `source_type`/`source_classifier_version`；关闭或 LLM 失败降级 `other`）→ `other`；创建响应 `source_type` / `source_type_label` 为分类后最终值。
- 导出受作品数和引用事件数上限保护，超限返回 HTTP 409 + `40945`；导出文件仅含「作品汇总」「引用明细」两张工作表，「查询范围」元数据表已移除（范围信息改从 `query_scope` JSON 读取）。
- 导入限制由 `WORK_TRACKING_IMPORT_MAX_*` 配置控制；拒绝宏、公式、外链、加密、合并单元格、嵌入对象及压缩炸弹特征。
- 链接检查仅经声明具备 SSRF、DNS rebinding 和不可续期硬墙钟超时能力的受控代理出网；Worker 本地校验协议、凭证、端口和内部域名。

完整字段、TypeScript 类型、文件处理和页面刷新顺序见
[作品引用追踪前端对接接口文档](./geo-monitor/作品引用追踪前端对接接口文档.md)。

---

## 附录 A：错误码

| code | HTTP | 说明 |
| --- | --- | --- |
| `0` | 200 | 成功 |
| `422` | 200 | 参数校验失败 |
| `40001` | 200 | 项目未启用 |
| `40010` | 200 | 目标品牌重复 |
| `40011` | 200 | 品牌别名重复 |
| `40012` | 200 | 品牌名重复；监测设置保存时竞品名称与同名 target/candidate/kb_competitor（含软删）冲突（2026-08-27 起） |
| `40020` | 200 | 非草稿提示词集不可修改（2026-08-27 起提示词集写接口已删除，该码不可达，保留历史说明） |
| `40021` | 200 | 提示词编码重复（2026-08-27 起提示词写接口已删除，该码不可达，保留历史说明） |
| `40022` | 200 | 监测设置保存：定义（问题/核心词/平台/目标品牌）已变化但未提交完整问题列表时拒绝（2026-08-27 起，原「空提示词集不可激活」语义随草稿流程删除） |
| `40023` | 200 | 提示词集版本重复 |
| `40024` | 200 | 核心词重复 |
| `40025` | 200 | 监测平台不可用 |
| `40026` | 200 | AI 问题文本为空 |
| `40027` | 200 | 核心词不存在 |
| `40028` | 200 | 监测设置缺少品牌 |
| `40057` | 200 | Prompt 词库模板编码重复 |
| `40030` | 200 | 无激活提示词集 |
| `40031` | 200 | AI 平台不可用 |
| `40040` | 200 | 已取消运行不可重试 |
| `40050` | 200 | Cron 表达式无效（监测设置 / 调度） |
| `40051` | 200 | 时区无效 |
| `40058` | 200 | 创建项目请使用 `POST /projects:setup` 并提供 `monitor_setup.monitor_frequency`（普通 `POST /projects` 入口已封闭） |
| `40060` | 200 | 报告格式不支持；周期报告非法周期边界或非法 `report_type`（如 `daily`）；报告模板与类型/格式组合非法（如二期 `competitive_periodic_v2` + `yearly`、周期预览非二期模板） |
| `40061` | 200 | trends：platform_scope=overall 与 platform_code 互斥 |
| `40062` | 200 | trends：brand_id 与 brand_ids 不能同时传入 |
| `40063` | 200 | trends：brand_ids 中存在不属于当前项目的品牌 |
| `40064` | 200 | **已废止**：原「trends：overall 不支持该标量指标的跨平台聚合」。标量指标 `share_of_voice` 现支持 overall 实时聚合；`average_mention_rank` / `brand_rank_score` / `brand_mention_total_count` 等已从公开 `metric_code` 枚举移除，传该码返回 `422`（详见 §15.3） |
| `40065` | 200 | trends：platform_code 与 platform_codes 不能同时传入 |
| `40066` | 200 | **已废止**：原「trends：`comprehensive_rank` 必须使用 `platform_scope=overall`」。综合排名现支持 per_platform 按平台分别排名 |
| `40067` | 200 | **已废止**：原「trends：`comprehensive_rank` 必须指定 `brand_id` 或 `brand_ids`」。综合排名不再强制品牌维度，不传时按全部品牌返回 |
| `40068` | 200 | **已废止**：原「trends：`brand_comprehensive_rank` 不支持 `platform_code` 或 `platform_codes` 过滤」。综合排名现支持单平台/多平台组合查询，合法的平台过滤不再触发该错误码（详见 §15.3） |
| `40320` | 403 | 报告预览已关闭（`REPORT_PREVIEW_ENABLED=false`） |
| `40400` | 200 | 资源不存在（项目/品牌/运行/追踪作品等），或作品引用追踪功能未启用 |
| `40430` | 404 | 行动项台账资源不存在，或关联资源（`tracked_work_id` / `article_id` / `optimization_issue_id`）不存在或不可见（跨项目/租户） |
| `40420` | 404 | 报告不存在 |
| `40901` | 409 | 无可用提示词 |
| `40902` | 409 | 无可用平台 |
| `40903` | 409 | 停止监测：运行不在采集阶段（删除项目场景已废弃该码） |
| `40904` | 409 | 调度名称重复；答案写入冲突；停止监测：非模力指数采集源 |
| `40905` | 409 | 品牌已被答案引用 |
| `40906` | 409 | 提示词集已被运行引用 |
| `40907` | 409 | 提示词已被任务引用 |
| `40908` | 409 | 平台 DB 已启用但运行时 adapter / 凭证未配置 |
| `40910` | 409 | 采集未完成或显式指定的 Run 尚未就绪（未终态 / 完整性未通过，eligible 不满足），不可分析或读取 |
| `40911` | 409 | 分析正在进行中，不可重复触发；失败采集补录活动期间（含已排队未消费的 `pending`）禁止手工分析 |
| `40912` | 409 | 失败采集补录：非模力指数采集源 |
| `40913` | 409 | 失败采集补录：Run 状态不允许（非终态或 `collection_status` 非 `partial_success/failed`） |
| `40914` | 409 | 失败采集补录：补录运行中，禁止手工触发分析 |
| `40920` | 409 | 分析未完成，不可生成报告 |
| `40921` | 409 | 报告未生成完成，不可下载 |
| `40922` | 409 | OSS 报告下载暂未支持（新 OSS-only 报告；历史本地报告仍可下载） |
| `40923` | 409 | 强制再生 / 报告重试：该历史报告没有可用的完整冻结数据范围（schema v2 快照缺失/非法/元数据不一致，或 schema v3 品牌比较范围缺失/非法；详见 §19.8 状态决策，2026-08-27 起扩展覆盖 v3） |
| `40930` | 200 | 历史分析事实不可恢复（持久化与原始事实皆缺失，缺失 `run_id` 在 message 中列出）；dashboard / competitor-analysis / conversation-questions / source-analysis 在 daily-latest 聚合时遇到不可恢复 Run 抛出 |
| `40944` | 409 | 作品 URL 在本批次或当前项目内重复，或被并发请求先行添加 |
| `40945` | 409 | 作品引用追踪导出超过作品数或引用事件数上限 |
| `40401` | 200 | Provider 回调找不到对应 QueryTask |
| `42200` | 422 | 对话记录：`contains_brand` 快照跨平台不一致，无法判定该问题是否为品牌导向（需历史修复） |
| `42201` | 200 | Provider 回调 payload 非法 |
| `42215` | 200 | 作品批次或 XLS/XLSX 导入校验失败；`data.errors[]` 返回行号与字段信息 |
| `50210` | 200 | 模力指数区域列表上游不可用 |
| `50301` | 503 | Agent LLM 配置不完整 |
| `50302` | 503 | AI 竞品生成失败或未启用 |
| `500` | 500 | 服务器内部错误 |

---

## 附录 B：状态枚举

| 枚举 | 可选值 |
| --- | --- |
| 项目状态 | `active`、`disabled`、`archived` |
| 品牌类型 | `target`、`competitor`、`candidate` |
| 实体状态 | `active`、`disabled` |
| 别名匹配模式 | `exact`、`contains`、`context` |
| 提示词集状态 | `active`、`archived`（`draft` 已随草稿流程删除，2026-08-27 起） |
| 运行状态 | `pending`、`collecting`、`analyzing`、`reporting`、`completed`、`partial_success`、`failed`、`cancelled` |
| 查询任务状态 | `pending`、`queued`、`running`、`success`、`failed`、`cancelled` |
| 调度错过策略 | `fire_once`、`ignore` |
| 调度执行日志状态 | `started`、`success`、`skipped`、`failed` |
| 报告类型 | `single_run`、`weekly`、`monthly`、`quarterly`、`yearly` |
| 报告状态 | `pending`、`generating`、`completed`、`failed` |
| 模力指数截图策略 | `0` 不截、`1` 截图、`2` 提及截图（项目级可 `null` 继承全局默认） |
| 作品链接状态 | `checking`、`normal`、`invalid`、`unknown` |

---

## 相关文档

- 原型页面调用顺序：[原型功能_API映射整合精简版.md](./原型功能_API映射整合精简版.md)
- 采集任务生命周期：[采集任务生命周期说明.md](./采集任务生命周期说明.md)
- 本地全量联调脚本：`backend/scripts/run_api_full_test.py`
- 端到端流水线脚本：`backend/scripts/run_e2e_pipeline_test.py`
- 在线 Swagger UI：`http://127.0.0.1:8000/docs`

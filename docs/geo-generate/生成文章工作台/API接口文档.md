# 生成文章工作台 API 接口文档

> 文档依据当前后端源码整理（`backend/app/geo_generate/api/optimization_issues.py`、`optimization_analysis.py`、`skeleton_analysis.py`、`article_generation.py`、`articles.py`；`schemas/articles.py`；`services/articles.py`、`optimization_analysis.py`、`skeleton_pipeline.py`）。
> 更新日期：2026-10-22
> 接口规模：工作台相关 **10** 个接口（均挂载于 `/api/geo-generate`）
> 在线 OpenAPI：`http://127.0.0.1:8000/docs`（Tag：`GEO 生成与分析`）
> 生成域总文档（含品牌知识库 + 本工作台全文）：[`../API接口文档.md`](../API接口文档.md)
> **维护约定：** 本文件与总文档中的工作台章节为**双份完整正文**；变更时两处同步更新。事实以当前源码为准。
> 功能变更：[`../FEATURE_CHANGES.md`](../FEATURE_CHANGES.md)
> 相关规格：
> - [`2026-08-08-生成文章工作台查询与编辑API/SPEC.md`](2026-08-08-生成文章工作台查询与编辑API/SPEC.md)
> - [`2026-08-08-生成文章工作台创作闭环API/SPEC.md`](2026-08-08-生成文章工作台创作闭环API/SPEC.md)
> - [`2026-08-08-生成文章工作台优化分析执行/SPEC.md`](2026-08-08-生成文章工作台优化分析执行/SPEC.md)
> - [`2026-08-10-待优化问题列表冷启动ensure/SPEC.md`](2026-08-10-待优化问题列表冷启动ensure/SPEC.md)
> - [`2026-08-10-发布配置候选骨架接入/SPEC.md`](2026-08-10-发布配置候选骨架接入/SPEC.md)
> - [`2026-08-11-骨架与优化分析人工触发/SPEC.md`](2026-08-11-骨架与优化分析人工触发/SPEC.md)

---

## 目录

- [1. 通用说明](#1-通用说明)
- [2. 公共数据模型](#2-公共数据模型)
- [3. 资源与路由总览](#3-资源与路由总览)
- [4. 待优化问题与优化分析](#4-待优化问题与优化分析)
- [5. 发布配置候选与批量生成](#5-发布配置候选与批量生成)
- [6. 文章](#6-文章)
- [附录 A：错误码](#附录-a错误码)
- [附录 B：状态枚举](#附录-b状态枚举)

---

## 1. 通用说明

### 1.1 服务地址与路径前缀

| 项目 | 值 |
| --- | --- |
| 默认 Base URL | `http://127.0.0.1:8000` |
| 全局 API 前缀 | `/api` |
| GEO 生成业务前缀 | `/api/geo-generate` |

下文路径均以 **主前缀** `/api/geo-generate` 为例。

### 1.2 请求头

| 请求头 | 必填 | 说明 |
| --- | --- | --- |
| `Content-Type` | Body 为 JSON 时必填 | 建议 `application/json` |
| `Accept` | 否 | 建议 `application/json` |
| `X-Request-ID` | 否 | 自定义请求追踪 ID |
| `Authorization` | `API_AUTH_ENABLED=true` 时必填 | `Bearer <api_token>` |

响应头：`X-Request-ID`、`X-Response-Time-Ms`。

**鉴权说明：**

- 本模块全部接口依赖 `require_api_auth`。
- 开发/测试默认 `API_AUTH_ENABLED=false`。
- 启用鉴权后按 token 绑定的 `tenant_id` 隔离；跨租户访问统一返回「不存在」类业务错误（`40400`）。
- 鉴权开启且无有效 `tenant_id` → `40101`。

### 1.3 统一 JSON 响应

与生成域总文档一致：

```json
{
  "code": 0,
  "message": "success",
  "data": {}
}
```

分页：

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

参数校验失败：HTTP 200，`code=422`，`message="参数校验失败"`。

### 1.4 分页、排序与时间

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码，≥ 1 |
| `page_size` | integer | `10` | 每页条数，1–100 |

- 文章列表排序：`updated_at DESC, id DESC`；排除软删。
- 待优化问题列表：`id ASC`；**非分页**，一次返回全量。
- 时间为项目统一 ISO 8601 JSON 格式；空字段使用 JSON `null`。

### 1.5 当前实现边界

| 领域 | 当前实现 |
| --- | --- |
| 待优化问题列表 | `GET .../optimization-issues`：有最新 `succeeded` 批次则返回其 issues；否则冷启动 `ensure`（零记录时异步建批）；broker 不可用时投影 `analysis_run_status=none`，**不抛** `50343` |
| 人工优化分析 | `POST .../optimization-analysis-runs`：异步入队；进行中冲突 → `40948`；broker 不可用 **抛** `50343` |
| 人工骨架分析 | `POST .../skeleton-analysis-runs`：请求内同步 Stage A（冻结窗口 / Top N / 分类 task 清单并首轮分发），分类与组合异步；绕过间隔幂等；进行中冲突 → `40948`；broker 预检失败 → `50343` 零写入；不新增骨架 run 列表查询接口 |
| 发布配置候选 | `POST .../article-config-candidates`：从骨架分析结果只读投影；无可用骨架 → `50346`；分析非成功 → `40946` |
| 手动推送中台 | `POST .../skeleton-analysis-runs/{run_id}/week-config-push`：按 run 强制重推骨架分析结果；每次落新推送记录；run 不存在/跨项目 → `40400`；非终态/无 payload → `40946`；配置未配齐 → `50346`；推送失败 → `50347` |
| 批量生成文章 | `POST .../generate-articles`：创建前复验后写 `pending` 文章并异步投递；写库前 broker 不可用 → `50343`；信源/类型失效 → `40947` |
| 文章查询/编辑 | 列表/详情/保存已实装；仅 `completed` 可保存（否则 `40944`） |
| 文章删除 | 任意未软删状态可软删；仅数据库，不联动 OSS |

---

## 2. 公共数据模型

### 2.1 OptimizationPlatform（待优化平台）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `platform_name` | string | 平台名称 |

由 issue 的 `platform_results` 中 `needs_optimization=true` 且 code/name 为字符串的项派生；不暴露原始 `platform_results`。

### 2.2 OptimizationIssueItem（待优化问题）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 问题 ID |
| `prompt_id` | integer | Prompt ID |
| `prompt_text` | string | Prompt 文本 |
| `prompt_type` | string | Prompt 类型编码 |
| `prompt_type_label` | string | Prompt 类型展示名 |
| `core_keyword_id` | integer/null | 核心词 ID |
| `core_keyword` | string/null | 核心词文本 |
| `contains_brand` | boolean | 是否含品牌 |
| `priority` | string | 优先级（库约束常见 `high` / `medium` / `low`；Schema 为 string） |
| `optimization_reason` | string | 优化理由 |
| `analyzed_at` | string | 分析时间 |
| `optimization_platforms` | [OptimizationPlatform](#21-optimizationplatform待优化平台)[] | 需优化平台列表 |

不返回 `platform_results`、`reason_prompt` 等内部字段。

### 2.3 OptimizationAnalysisMeta（分析批次摘要）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 分析批次 ID |
| `period_start` | string | 分析窗口起点 |
| `period_end` | string | 分析窗口终点 |
| `monitor_run_ids` | integer[] | 纳入的监测 Run ID |
| `analyzed_range_count` | integer | `= len(monitor_run_ids)` |

### 2.4 OptimizationIssuesResponse（待优化问题响应）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `analysis` | [OptimizationAnalysisMeta](#23-optimizationanalysismeta分析批次摘要)/null | 无成功批次时为 `null` |
| `issues` | [OptimizationIssueItem](#22-optimizationissueitem待优化问题)[] | 问题列表 |
| `total` | integer | `= len(issues)`（非分页 total） |
| `analysis_run_status` | string | 见 [附录 B.2](#b2-分析运行投影-analysis_run_status) |

### 2.5 OptimizationAnalysisRunResponse（人工触发分析响应）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 新建分析批次 ID |
| `status` | string | 创建后为 `pending` |
| `period_start` | string | 窗口起点（约 `now-7d`） |
| `period_end` | string | 窗口终点（`now`） |

### 2.5a SkeletonAnalysisRunResponse（人工触发骨架分析响应）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 新建骨架 run ID |
| `status` | string | 同步 Stage A 完成后的父状态：`running`（已提交分类清单，分类/组合异步）/ `succeeded`（窗口内无信源）/ `failed`（Stage A 受控失败） |
| `window_start` | string | 分析窗口起点（约 `now-window_days`） |
| `window_end` | string | 分析窗口终点（`now`） |
| `source_count` | integer | 已冻结的 Top N 信源数（= 分类 task 数） |
| `url_total` | integer | 这些信源的去重 URL 总数 |
| `combo_total` | integer | 组合 task 数；初始化为 `0`，随分类成功递增 |
| `combo_succeeded` | integer | 组合写出成功骨架数；POST 返回时通常为 `0` |
| `combo_skipped` | integer | 组合业务跳过数（guide `skipped`，对应 task `succeeded`） |
| `combo_failed` | integer | 组合执行失败数（lease 耗尽或未捕获基础设施失败；不写成功骨架） |
| `initialization_elapsed_ms` | integer | 本请求内 Stage A 初始化耗时（毫秒，≥ 0） |
| `error_message` | string/null | Stage A 失败时的脱敏 `error_summary.message`；成功为 `null`。不返回 task `error_summary` / `input_snapshot` |

`partial_success` 是分类/组合全部终态后的父 run 终态（存在分类失败或 `combo_skipped`/`combo_failed`，且至少一条组合成功）；本接口成功返回时通常尚未到达该终态。本主题不新增骨架 run 列表查询接口。

### 2.5b SkeletonWeekConfigPushResponse（手动推送中台结果）

手动推送接口成功响应 `data`，为本次推送记录摘要。失败时接口返回业务异常，`data` 字段形态相同。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `record_id` | integer | 本次推送记录 ID（`geo_skeleton_week_config_push`） |
| `run_id` | integer | 骨架分析 run ID |
| `project_id` | integer | 本平台监测项目 ID（中台 PUT 路径 `projectId`） |
| `week_start` | string(date) | 本次推送的 `weekStart`（run 创建时冻结，`YYYY-MM-DD`） |
| `status` | string | 成功响应恒为 `succeeded`；失败异常 `data` 中为 `failed` |
| `http_status` | integer/null | PUT 响应 HTTP 状态码；登录未到达 PUT 时为空 |
| `business_code` | integer/null | PUT 响应业务 `code` |
| `response_summary` | string/null | 脱敏后的上游 `msg` |
| `error_message` | string/null | 脱敏后的失败摘要；业务失败追加完整上游响应原文 |

### 2.6 ArticleListItem（文章列表项）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 文章 ID |
| `title` | string/null | 标题 |
| `status` | string | 见 [附录 B.1](#b1-文章状态-articlestatus) |
| `publication_source` | object | 发布信源快照 JSON，原样透传 |
| `adapted_platform` | object[] | 适配平台快照 JSON 列表，原样透传 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

列表不返回 `content_markdown`。

### 2.7 ArticleDetail（文章详情 / 保存回显）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 文章 ID |
| `title` | string/null | 标题 |
| `content_markdown` | string/null | 正文 Markdown |
| `status` | string | 文章状态 |
| `updated_at` | string | 更新时间 |
| `oss_ids` | string[] | 当前仍有效的配图 OSS 对象 ID；按文章 `image` 快照业务 ID 实时查目标品牌未软删图片，保序去重；可空 |

仅编辑回显字段；完整 `image` 与列表展示用的选题/配置快照不在此暴露。`PUT` 不接受 `oss_ids` 入参；`PUT` 保存时正文中的 `![OssImage](oss://...)` 占位符图片会合并进 `image` 快照并反映到 `oss_ids`（见 §6.3）。

### 2.8 ArticleContentUpdate（保存请求）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `title` | string | 必填；strip；1–500 | 标题 |
| `content_markdown` | string | 必填；strip；min_length=1 | 正文 |

`extra=forbid`。

### 2.9 ArticleConfigCandidatesRequest / Result

**请求：**

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `optimization_analysis_id` | integer | `> 0` |
| `optimization_issue_ids` | integer[] | 长度 1–5；元素正整数；不得重复 |

**响应：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `optimization_analysis_id` | integer | 回传 |
| `optimization_issue_ids` | integer[] | 回传 |
| `publication_sources` | [PublicationSourceCandidate](#210-publicationsourcecandidate)[] | 候选信源 |

### 2.10 PublicationSourceCandidate

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source_id` | string | 规范化域名 |
| `source_name` | string | 信源名称 |
| `source_category_code` | string | 当前固定 `cited_web` |
| `source_category_name` | string | 当前固定 `被引网页信源` |
| `adapted_platforms` | `{platform_code, platform_name}[]` | 适配平台 |
| `article_types` | `{article_type_code, article_type_name}[]` | 文章类型候选 |

### 2.11 ArticleCreateRequest / ArticleCreateResult

**请求：**

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `optimization_analysis_id` | integer | `> 0` |
| `optimization_issue_ids` | integer[] | 长度 1–5；正整数；不重复 |
| `articles` | object[] | 长度 1–5；元素见下 |

**`articles[]`：**

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `publication_source_id` | string | strip；min_length=1 |
| `article_type_code` | string | strip；min_length=1 |
| `image_ids` | integer[] | 默认 `[]`；正整数；不重复 |

**成功响应 `ArticleCreateResult`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | `{id, status, created_at}[]` | 已创建文章；`status` 多为 `pending`，个别投递失败可为 `failed` |
| `total` | integer | 条数 |

### 2.12 ArticleDeleted（删除结果）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `article_id` | integer | 文章 ID |
| `deleted` | boolean | 恒为 `true` |

---

## 3. 资源与路由总览

路径均相对 `/api/geo-generate`。

### 3.1 优化问题与分析

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/optimization-issues` | 查询待优化问题（含冷启动 ensure） |
| POST | `/projects/{project_id}/optimization-analysis-runs` | 人工触发优化分析（异步） |
| POST | `/projects/{project_id}/skeleton-analysis-runs` | 人工触发骨架分析（同步 Stage A，分类/组合异步） |
| POST | `/projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push` | 手动触发骨架分析结果推送中台（强制重推，同步） |

### 3.2 创作闭环

| Method | Path | 说明 |
| --- | --- | --- |
| POST | `/projects/{project_id}/article-config-candidates` | 发布配置候选（骨架投影） |
| POST | `/projects/{project_id}/generate-articles` | 批量生成文章（异步创建与投递） |

### 3.3 文章

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/articles` | 文章分页列表 |
| GET | `/projects/{project_id}/articles/{article_id}` | 文章详情 |
| PUT | `/projects/{project_id}/articles/{article_id}` | 保存文章内容 |
| DELETE | `/projects/{project_id}/articles/{article_id}` | 软删除文章 |

---

## 4. 待优化问题与优化分析

### 4.1 查询待优化问题

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询待优化问题（创作向导第一步） |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/optimization-issues` |

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 监测项目 ID，≥ 1 |

无 Query / Body。

**出参 `data`：** [OptimizationIssuesResponse](#24-optimizationissuesresponse待优化问题响应)

**行为要点：**

1. 存在最新 `succeeded` 分析批次：返回该批次 `analysis` + `issues`，`analysis_run_status=succeeded`。
2. 否则走冷启动 ensure：项目零分析记录时异步创建批次并 dispatch；已有 `pending` / `running` / `failed` 只投影状态，不新建。
3. broker 不可用导致冷启动失败时：`analysis=null`、`issues=[]`、`analysis_run_status=none`，**不抛** `50343`。
4. `issues` 按 `id ASC`；非分页。

**错误码：** `40400`（项目/跨租户）、`40101`（鉴权开启无租户）。

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/optimization-issues"
```

**成功响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "analysis": {
      "id": 7,
      "period_start": "2026-08-01T00:00:00+08:00",
      "period_end": "2026-08-08T00:00:00+08:00",
      "monitor_run_ids": [101, 102],
      "analyzed_range_count": 2
    },
    "issues": [
      {
        "id": 1,
        "prompt_id": 88,
        "prompt_text": "哪家品牌口碑更好？",
        "prompt_type": "compare",
        "prompt_type_label": "对比类",
        "core_keyword_id": 3,
        "core_keyword": "口碑",
        "contains_brand": true,
        "priority": "high",
        "optimization_reason": "目标品牌提及不足",
        "analyzed_at": "2026-08-08T12:00:00+08:00",
        "optimization_platforms": [
          {"platform_code": "doubao", "platform_name": "豆包"}
        ]
      }
    ],
    "total": 1,
    "analysis_run_status": "succeeded"
  }
}
```

---

### 4.2 人工触发优化分析

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 人工触发优化分析（异步） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/optimization-analysis-runs` |

**Path 入参：** `project_id`（integer，≥ 1）
无 Body。

**出参 `data`：** [OptimizationAnalysisRunResponse](#25-optimizationanalysisrunresponse人工触发分析响应)

**行为要点：**

- 绕过周幂等与 pre-filter；`period_end=now`，`period_start=end-7d`；`monitor_run_ids=[]`；状态 `pending` 后入队异步执行。
- 同项目已有 `pending`/`running` 批次 → HTTP `409` / `40948`（`优化分析任务执行中`），`data={"id","status"}`；不新建。
- 需要项目内 active 目标品牌；缺失 → `40400`（`目标品牌不存在`）。
- broker 不可用 → `50343`（`生成分发器不可用`），与列表冷启动吞掉错误不同。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/optimization-analysis-runs"
```

---

### 4.3 人工触发骨架分析

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 人工触发骨架分析（同步 Stage A，分类/组合异步） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/skeleton-analysis-runs` |

**Path 入参：** `project_id`（integer，≥ 1）
无 Body。

**出参 `data`：** [SkeletonAnalysisRunResponse](#25a-skeletonanalysisrunresponse人工触发骨架分析响应)

**行为要点：**

- 绕过定时批次间隔天数幂等。请求内同步完成 Stage A：冻结窗口 / Top N / `params`，提交全部分类 `geo_skeleton_task`，并首轮分发 `skeleton_task` 队列；**不等待**分类 LLM 与组合 Agent。
- 成功 `status`：`running`（分类清单已提交）/ `succeeded`（窗口内无信源）/ `failed`（Stage A 受控失败，`error_message` 为脱敏摘要）。
- 同项目已有 `pending`/`running` run → HTTP `409` / `40948`（`骨架分析任务执行中`），`data={"id","status"}`；不新建。
- broker 预检失败 → `50343`，零写入、不创建 run。prepare 过程中单条发送失败不把已提交的 `running` run 改回失败，由 reconciliation 补投。
- 本主题不新增骨架 run 列表查询接口；联调可用本响应计数、worker 日志（前缀 `[骨架分析]`）或查库。下游继续使用最新 `succeeded` / `partial_success` run（新 run `running` 时仍指向上一可用快照）。`partial_success` 含分类失败或 `combo_skipped` / `combo_failed`，且至少一条组合成功。
- 建议客户端 timeout **≥ 60 秒**。本请求只做引用聚合 SQL 与分类清单提交，不含分类 LLM / 抓取；生产 Stage A 墙钟需上线后用真实 PostgreSQL 观察。

**错误码：** `40400`、`40948`、`50343`、`422`、`40101`。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/skeleton-analysis-runs"
```

**成功响应示例（有信源，分类/组合尚未执行）：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": 1201,
    "status": "running",
    "window_start": "2026-07-14T10:00:00",
    "window_end": "2026-08-13T10:00:00",
    "source_count": 20,
    "url_total": 180,
    "combo_total": 0,
    "combo_succeeded": 0,
    "combo_skipped": 0,
    "combo_failed": 0,
    "initialization_elapsed_ms": 420,
    "error_message": null
  }
}
```

### 4.4 手动触发骨架分析结果推送中台

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 手动触发骨架分析结果推送中台（按 run 强制重推，同步返回结果） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push` |

**Path 入参：** `project_id`、`run_id`（integer，均 ≥ 1）
无 Body。

**出参 `data`：** [SkeletonWeekConfigPushResponse](#25b-skeletonweekconfigpushresponse手动推送中台结果)

**行为要点：**

1. 按 `run_id` 指定 run，`project_id` 用于租户与归属校验；run 不属于该项目按不存在处理 → `40400`。
2. 仅 `succeeded` / `partial_success` run 可推；其他状态 → `40946`（`data={"id","status"}`）。
3. 固定绕过「同 run 已成功则跳过」的自动幂等：手动调用即重推，每次落新 `geo_skeleton_week_config_push` 记录。中台 PUT 按 `weekStart` 覆盖同一周配置。
4. 推送内容使用 run 冻结的 `weekStart`、已落库 guide（v4–v7）与已生成的 `analysisReason`；不重算分析、不触发新 run、不回填历史。
5. 无可推 payload（零可用骨架 / 新版 run 整体分析理由未生成）→ `40946`。
6. 中台配置未配齐 → `50346`（`data.missing_keys` 列出缺失键名）。
7. 登录或 PUT 失败 → `50347`（`data` 为本次推送记录摘要，`error_message` 含脱敏上游响应原文）。
8. 同步执行：一次登录 + 一次 PUT，各 30 秒超时；建议客户端 timeout **≥ 60 秒**。

**错误码：** `40400`、`40946`、`50346`、`50347`、`422`、`40101`。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/skeleton-analysis-runs/1201/week-config-push"
```

**成功响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "record_id": 88,
    "run_id": 1201,
    "project_id": 13,
    "week_start": "2026-10-19",
    "status": "succeeded",
    "http_status": 200,
    "business_code": 200,
    "response_summary": "操作成功",
    "error_message": null
  }
}
```

**失败响应示例（未配置中台凭据）：**

```json
{
  "code": 50346,
  "message": "中台推送能力未配置",
  "data": {
    "missing_keys": ["GEO_GENERATE_COPYWRITING_PASSWORD"]
  }
}
```

---

## 5. 发布配置候选与批量生成

### 5.1 获取发布配置候选

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 获取发布配置候选（骨架分析结果投影） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/article-config-candidates` |

**Body：** [ArticleConfigCandidatesRequest](#29-articleconfigcandidatesrequest--result)

**出参 `data`：** [ArticleConfigCandidatesResult](#29-articleconfigcandidatesrequest--result)

**行为要点：**

1. 校验 analysis 存在且归属项目；`status != succeeded` → `40946`。
2. 校验 issue 均存在且属于该 analysis；否则 `40400`（`资源不存在`）。
3. 合并所选 issue 中 `needs_optimization=true` 的平台；若无待优化平台 → 返回空 `publication_sources`，不查骨架。
4. 可用骨架 run：`status ∈ {succeeded, partial_success}` 且 `completed_at` 非空，取最新；无可用 → `50346`。
5. 仅投影 `status=succeeded` 的 guides；按域名聚合排序后返回。

**错误码：** `40400`、`40946`、`50346`、`422`、`40101`。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/article-config-candidates" \
  -H "Content-Type: application/json" \
  -d '{"optimization_analysis_id":7,"optimization_issue_ids":[1,2]}'
```

**成功响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "optimization_analysis_id": 7,
    "optimization_issue_ids": [1, 2],
    "publication_sources": [
      {
        "source_id": "example.com",
        "source_name": "示例站",
        "source_category_code": "cited_web",
        "source_category_name": "被引网页信源",
        "adapted_platforms": [
          {"platform_code": "doubao", "platform_name": "豆包"}
        ],
        "article_types": [
          {"article_type_code": "howto", "article_type_name": "教程"}
        ]
      }
    ]
  }
}
```

---

### 5.2 批量生成文章

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 批量生成文章（异步） |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/generate-articles` |

**Body：** [ArticleCreateRequest](#211-articlecreaterequest--articlecreateresult)

**当前实现：**

1. 创建前校验：项目闸门 → broker 可用（`stub|redis` 且已注册）→ 最新成功优化分析与选题归属 → 按发布候选规则复验信源/类型 → 图片属当前目标品牌。
2. 短事务写入 1–5 篇 `pending` 文章，保存既有选题/配置快照（`optimization_snapshot` / `publication_source` / `adapted_platform` / `article_type` / `image`）；**不**快照品牌知识与骨架正文。
3. 提交后逐篇投递 `article_generation` 队列；单篇投递失败将该篇置 `failed`，不回滚其他篇。
4. Worker 执行时**实时**读取确定性上下文（选题/配置/骨架 guide/品牌档案/品牌链接/竞品名单）与五视角品牌知识大纲，经 LangGraph agent 的 `search_knowledge` RAG 工具按需检索外部知识库补全素材/竞品事实后调用生成域 LLM，条件流转 `pending → generating → completed/failed`。Worker 不触网（无 websearch/网页抓取）、不读图片字节、不自动插入 Markdown 配图；素材/竞品可见性以外部知识库已向量化数据为准。
5. 写库前 broker 不可用 → `50343`，零写入；预检通过后个别投递失败仍 HTTP `code=0`，对应 item 可为 `failed`。

**出参 `data`：** [ArticleCreateResult](#211-articlecreaterequest--articlecreateresult)

```json
{
  "items": [
    {
      "id": 7001,
      "status": "pending",
      "created_at": "2026-08-10T10:00:00"
    }
  ],
  "total": 1
}
```

**错误码：** `40400`（项目/分析/issue/图片）、`40946`（分析非最新成功）、`40947`（信源/类型失效）、`50343`（写库前分发器不可用）、`422`、`40101`。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/generate-articles" \
  -H "Content-Type: application/json" \
  -d '{
    "optimization_analysis_id": 7,
    "optimization_issue_ids": [1],
    "articles": [
      {
        "publication_source_id": "example.com",
        "article_type_code": "howto",
        "image_ids": []
      }
    ]
  }'
```

---

## 6. 文章

### 6.1 文章分页列表

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 文章分页列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `keyword` | string | 否 | — | 按标题模糊搜索（strip 后空则不过滤） |
| `status` | string | 否 | — | `pending` / `generating` / `completed` / `failed` |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 1–100 |

**出参：** 分页结构，`items` 为 [ArticleListItem](#26-articlelistitem文章列表项) 数组。
排序：`updated_at DESC, id DESC`；排除软删。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/articles" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "status=completed"
```

---

### 6.2 文章详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 文章详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

**出参 `data`：** [ArticleDetail](#27-articledetail文章详情--保存回显)

不存在、跨项目或已软删 → `40400`（`文章不存在`）。

---

### 6.3 保存文章内容

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 保存文章内容 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

**Body：** [ArticleContentUpdate](#28-articlecontentupdate保存请求)

**出参 `data`：** [ArticleDetail](#27-articledetail文章详情--保存回显)

仅 `status=completed` 可保存；否则 `40944`（`文章当前状态不可编辑保存`）。

**正文图片占位符与配图快照合并：** 保存时从 `content_markdown` 精确匹配 `![OssImage](oss://<oss_id>)` 占位符（其它 Markdown 图片语法不解析），将有效 `oss_id` 实时反查（同项目、同目标品牌、未软删）合并进文章 `image` 快照：MD 有效占位符图片按 MD 首次出现顺序在前（去重），既有快照中未出现在 MD 的项按原相对顺序追加；同一图片以业务 ID 去重。越权 / 已软删 / 不存在 `oss_id` 静默跳过，接口仍 `code=0`；MD 无占位符时 `image` 列不写回，既有配图不回退。`oss_ids` 出参仍为合并后快照实时投影。

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-generate/projects/13/articles/9" \
  -H "Content-Type: application/json" \
  -d '{"title":"示例标题","content_markdown":"正文 ![OssImage](oss://oss-abc) 结尾"}'
```

---

### 6.4 删除文章

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除文章（软删，任意状态） |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

**出参 `data`：** [ArticleDeleted](#212-articledeleted删除结果)

- 任意未软删状态（`pending` / `generating` / `completed` / `failed`）均可删。
- 仅数据库软删（`is_deleted` / `deleted_at`），**不调用 OSS**。
- 软删后列表/详情/再删均不可见 → `40400`。

**调用示例：**

```bash
curl -X DELETE "http://127.0.0.1:8000/api/geo-generate/projects/13/articles/9"
```

---

## 附录 A：错误码

工作台与生成域共用全局 `code` 空间。下表为本 10 个接口可出现的业务码（另含全局 `422` / `401`）。

| code | HTTP | 场景 |
| --- | --- | --- |
| `401` | 401 | token 缺失或无效（全局鉴权） |
| `40101` | 401 | 鉴权开启但租户上下文无效 |
| `40400` | 200 | 项目不存在/跨租户；目标品牌不存在；分析/issue 资源不存在；文章不存在（含已软删） |
| `40944` | 409 | 文章非 `completed`，禁止编辑保存 |
| `40946` | 409 | 优化分析批次存在但非 `succeeded` / 非当前最新成功批次，不可用于创作或候选 |
| `40947` | 409 | 发布配置已失效（信源或文章类型不再是当前候选），请重新选择 |
| `40948` | 409 | 同项目同类型任务执行中（骨架或优化分析 `pending`/`running`）；`data` 含进行中 `id`/`status`；靠 `message` 区分类型 |
| `422` | 200 | Pydantic/结构校验失败（含 ID 列表重复、非法枚举、长度等） |
| `50343` | 503 | 生成分发器不可用：人工触发优化/骨架分析，或批量生成写库前 broker 预检失败（零写入）——靠 `message` 区分 |
| `50346` | 503 | 暂无可用的信源骨架分析结果（候选投影）；亦用于手动推送中台配置未配齐（靠 `message` 区分） |
| `50347` | 503 | 手动推送骨架分析结果到中台失败（登录 / PUT / 网络异常）；`data` 为推送记录摘要 |

说明：

- `GET .../optimization-issues` 冷启动遇到 broker 不可用时**不抛** `50343`，改为 `analysis_run_status=none`。
- `POST .../generate-articles` 仅在写库前 broker 不可用时返回 `50343` 且零写入；创建成功后文章由 Worker 异步生成。
- `POST .../optimization-analysis-runs` 与 `POST .../skeleton-analysis-runs` 在进行中冲突时返回 `40948`（HTTP 409）。
- `POST .../skeleton-analysis-runs/{run_id}/week-config-push` 在中台登录或 PUT 失败时返回 `50347`（HTTP 503），失败记录仍落库供追溯。
- `POST .../skeleton-analysis-runs` 仅 broker 预检失败返回 `50343` 且零写入；请求内同步 Stage A，分类/组合异步，不在本请求内等待父终态。
- 本期未提供失败文章人工重试、取消/终止、发布到信源平台等能力。
- 本期不新增骨架 run 列表查询接口。

---

## 附录 B：状态枚举

### B.1 文章状态 `ArticleStatus`

| 值 | 说明 |
| --- | --- |
| `pending` | 待生成 |
| `generating` | 生成中 |
| `completed` | 已完成（唯一允许保存正文） |
| `failed` | 生成失败 |

### B.2 分析运行投影 `analysis_run_status`

| 值 | 说明 |
| --- | --- |
| `none` | 无可用投影（含冷启动 broker 失败） |
| `pending` | 分析批次排队中 |
| `running` | 分析执行中 |
| `succeeded` | 已有成功批次（列表可带 issues） |
| `failed` | 最近批次失败 |

分析批次库内状态同样为 `pending` / `running` / `succeeded` / `failed`（无 `none`）。

### B.3 骨架可用 Run（候选内部）

| 值 | 说明 |
| --- | --- |
| `succeeded` | 可用 |
| `partial_success` | 可用（需 `completed_at` 非空） |

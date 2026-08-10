# 生成文章工作台查询与编辑 API 接口文档

> 文档依据当前后端源码整理（`backend/app/geo_generate/api/{articles,optimization_issues}.py`、`schemas/articles.py`、`services/articles.py`）。  
> 更新日期：2026-08-08  
> 接口规模：本主题 **4** 个接口（相对前缀 `/api/geo-generate`）  
> 在线 OpenAPI：`http://127.0.0.1:8000/docs`（Tag：`GEO 生成与分析`）  
> Apifox 导入：同目录 [`article-workbench.openapi.json`](./article-workbench.openapi.json)（说明见 [`apifox-README.md`](./apifox-README.md)；可用 [`export_openapi.py`](./export_openapi.py) 重导）  
> 规格与计划：同目录 [`SPEC.md`](./SPEC.md) / [`PLAN.md`](./PLAN.md)  
> 业务真源：[`../生成文章工作台需求说明书.md`](../生成文章工作台需求说明书.md)  
> 功能变更：[`../../FEATURE_CHANGES.md`](../../FEATURE_CHANGES.md)  
> 生成域总接口文档（品牌知识库等）：[`../../API接口文档.md`](../../API接口文档.md)（**本文件不合并进总文档**；本主题独立维护）

---

## 目录

- [1. 通用说明](#1-通用说明)
- [2. 公共数据模型](#2-公共数据模型)
- [3. 资源与路由总览](#3-资源与路由总览)
- [4. 待优化问题](#4-待优化问题)
- [5. 生成文章](#5-生成文章)
- [附录 A：错误码](#附录-a错误码)
- [附录 B：文章状态枚举](#附录-b文章状态枚举)

---

## 1. 通用说明

### 1.1 服务地址与路径前缀

| 项目 | 值 |
| --- | --- |
| 默认 Base URL | `http://127.0.0.1:8000` |
| 全局 API 前缀 | `/api` |
| GEO 生成业务前缀 | `/api/geo-generate` |

下文路径均以主前缀 `/api/geo-generate` 为例。

### 1.2 请求头

| 请求头 | 必填 | 说明 |
| --- | --- | --- |
| `Content-Type` | Body 为 JSON 时必填 | 建议 `application/json` |
| `Authorization` | 鉴权开启时必填 | `Bearer <token>`；本地默认 `API_AUTH_ENABLED=false` 可省略 |

整组路由依赖 `require_api_auth`。

### 1.3 统一 JSON 响应

成功：

```json
{ "code": 0, "message": "success", "data": {} }
```

分页（文章列表）：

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

参数 / 类型校验失败使用全局 `code=422`（HTTP 200）。跨租户 / 跨项目 / 不存在资源统一 `40400`，不泄露真实存在性。

### 1.4 项目隔离

- 所有接口为项目级；`project_id` 路径参数，`ge=1`。
- Service 先调用 `ensure_project_tenant_access(db, project_id)`；仓储按 `project_id` 过滤且仅未软删行。
- 本主题不向仓储额外传 `tenant_id`。

### 1.5 本主题边界

纳入：下表 4 个查询 / 编辑接口。

明确不做：发布信源候选、文章创建、删除、DOCX 导出、优化分析触发 / 重跑、文章生成与重试（见 SPEC §2.3）。

操作可用性（编辑保存）：

| 文章状态 | PUT 保存 |
| --- | --- |
| `completed` | 允许 |
| `pending` / `generating` / `failed` | 拒绝 → `40944` |

---

## 2. 公共数据模型

### 2.1 OptimizationPlatform（待优化平台）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `platform_name` | string | 平台展示名 |

由问题行 `platform_results` 中 `needs_optimization === true` 的项投影；不另存第二份集合。

### 2.2 OptimizationAnalysisMeta（分析批次元信息）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 分析批次 ID |
| `period_start` | datetime | 分析周期起 |
| `period_end` | datetime | 分析周期止 |
| `monitor_run_ids` | integer[] | 纳入分析的监测 run ID |
| `analyzed_range_count` | integer | `len(monitor_run_ids)`，便于前端展示统计范围 |

### 2.3 OptimizationIssueItem（待优化问题）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 问题 ID |
| `prompt_id` | integer | Prompt ID |
| `prompt_text` | string | 问题文本 |
| `prompt_type` | string | 意图类型编码 |
| `prompt_type_label` | string | 意图类型展示名 |
| `core_keyword_id` | integer/null | 核心词 ID |
| `core_keyword` | string/null | 核心词 |
| `contains_brand` | boolean | 是否含品牌 |
| `priority` | string | 优先级 |
| `optimization_reason` | string | 优化理由 |
| `analyzed_at` | datetime | 分析时间 |
| `optimization_platforms` | OptimizationPlatform[] | 待优化平台（派生） |

不返回：`platform_results`（完整指标）、`reason_prompt`（内部审计）。

### 2.4 OptimizationIssuesResponse

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `analysis` | OptimizationAnalysisMeta/null | 当前成功批次；无成功批次为 `null` |
| `issues` | OptimizationIssueItem[] | 完整问题列表，`id ASC` |
| `total` | integer | `len(issues)` |
| `analysis_run_status` | string | `none` / `pending` / `running` / `succeeded` / `failed`；冷启动与轮询信号 |

### 2.5 ArticleListItem（文章列表项）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 文章 ID |
| `title` | string/null | 当前标题；未完成态可能为 `null` |
| `status` | ArticleStatus | 见附录 B |
| `publication_source` | object | 发布信源展示快照（JSON 原样透传） |
| `adapted_platform` | object[] | 适配平台快照（JSON 原样透传） |
| `created_at` | datetime | 创建时间 |
| `updated_at` | datetime | 更新时间 |

列表不返回 `content_markdown`；选题/配置快照亦不在列表暴露。发布信源与适配平台仅列表展示。

### 2.6 ArticleDetail（文章详情 / 编辑回显）

仅编辑回显字段（不继承列表项）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 文章 ID |
| `title` | string/null | 当前标题 |
| `content_markdown` | string/null | 当前 Markdown 正文 |
| `status` | ArticleStatus | 文章状态 |
| `updated_at` | datetime | 更新时间 |

不返回：`publication_source`、`adapted_platform`、`article_type`、`image`、`optimization_*`、`error_message`、生成时间、`created_at`。库内快照仍持久化，本接口不外泄。

### 2.7 ArticleContentUpdate（保存入参）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `title` | string | 是 | 去首尾空白后长度 1–500 |
| `content_markdown` | string | 是 | 去首尾空白后非空 |

`extra=forbid`：禁止其它字段。

---

## 3. 资源与路由总览

路径均相对 `/api/geo-generate`。

### 3.1 待优化问题

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/optimization-issues` | 当前成功批次完整待优化问题（前端本地筛选） |

### 3.2 生成文章

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/articles` | 文章分页列表（标题包含搜索、状态过滤） |
| GET | `/projects/{project_id}/articles/{article_id}` | 文章详情（编辑回显） |
| PUT | `/projects/{project_id}/articles/{article_id}` | 覆盖保存标题 + Markdown 正文（仅 `completed`） |

---

## 4. 待优化问题

### 4.1 查询待优化问题（创作向导第一步）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询待优化问题 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/optimization-issues` |

一次性返回当前项目**最新成功分析批次**的完整待优化问题，不分页、不按筛选裁剪；意图 / 核心词 / 优先级 / 问题文本筛选由前端本地执行（需求 §10.2.2、BR-009 / BR-010）。

数据层：`get_latest_succeeded` + `list_by_analysis`；无成功且零记录时异步 ensure；`optimization_platforms` 由 `platform_results` 派生。

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 监测项目 ID，≥ 1 |

**Query 入参：** 无（不接受 `page` / `page_size` / 筛选参数）。

**出参 `data`：** [OptimizationIssuesResponse](#24-optimizationissuesresponse)

- 零分析记录：异步 ensure，`analysis=null`、`issues=[]`、`total=0`、`analysis_run_status=pending`（前端应展示「分析中」并轮询）。
- 无成功但有 pending/running/failed：列表为空，回报对应 `analysis_run_status`；failed 不自动重试。
- 有成功批次：`analysis_run_status=succeeded`，返回该批次全部未软删问题，按 `id ASC`；`issues=[]` 时才是真·「暂无待优化问题」。

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/optimization-issues"
```

---

## 5. 生成文章

### 5.1 文章分页列表

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 文章分页列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles` |

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 监测项目 ID，≥ 1 |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `keyword` | string | 否 | — | 按当前 `title` 包含匹配（`ilike`）；去首尾空白后为空视为不过滤 |
| `status` | string | 否 | — | `pending` / `generating` / `completed` / `failed` |
| `page` | integer | 否 | `1` | 页码，≥ 1 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |

默认排序：`created_at DESC, id DESC`。软删除文章不出现。

**出参：** 分页结构，`items` 为 [ArticleListItem](#25-articlelistitem文章列表项) 数组。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/articles" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "status=completed" \
  --data-urlencode "keyword=亲子游"
```

---

### 5.2 文章详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 文章详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

供在线编辑器打开时回显标题与正文；编辑页不展示发布信源/选题上下文（列表页展示信源与适配平台）。

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 监测项目 ID，≥ 1 |
| `article_id` | integer | 是 | 文章 ID，≥ 1 |

**出参 `data`：** [ArticleDetail](#26-articledetail文章详情)

不存在 / 跨项目 / 跨租户 → `40400`（`message`：`文章不存在`）。

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/articles/7001"
```

---

### 5.3 保存文章内容

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 保存文章内容 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

覆盖保存当前标题与 Markdown 正文（需求 §13.4、BR-023）。仅短事务持久化，无 OSS / LLM / 向量调用。

**Path 入参：** 同 [5.2](#52-文章详情)。

**Body 入参：** [ArticleContentUpdate](#27-articlecontentupdate保存入参)

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `title` | string | 是 | 去首尾空白后 1–500 |
| `content_markdown` | string | 是 | 去首尾空白后非空 |

**行为：**

1. 文章不存在 / 不可见 → `40400`。
2. `status != completed` → `40944`（HTTP 409），`message`：`文章当前状态不可编辑保存`。
3. 成功：更新 `title`、`content_markdown`；`status` 保持 `completed`；`updated_at` 刷新；快照字段不变。
4. 出参 `data`：更新后的 [ArticleDetail](#26-articledetail文章详情)。

空标题 / 空正文 / 多余字段 / 非法类型 → 全局 `422`。

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-generate/projects/13/articles/7001" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "杭州亲子游全攻略",
    "content_markdown": "# 杭州亲子游全攻略\n\n正文……"
  }'
```

---

## 附录 A：错误码

本主题复用生成域号段；新增 `40944`。

| code | HTTP | 场景 |
| --- | --- | --- |
| `401` | 401 | token 缺失或无效（全局鉴权） |
| `40101` | 401 | 鉴权开启但租户上下文无效 |
| `40400` | 200 | 项目 / 文章不存在；跨租户 / 跨项目同等 |
| `40944` | 409 | 文章当前状态不可编辑保存（非 `completed`） |
| `422` | 200 | Pydantic / 结构校验失败（空标题、超长、空正文、非法 `status`、多余字段等） |

不复用监测侧已占用的 `42200` / `40930`；空标题 / 空正文不另映射 `4221x` 业务码。

---

## 附录 B：文章状态枚举

### B.1 `ArticleStatus`

| 值 | 说明 |
| --- | --- |
| `pending` | 待生成 |
| `generating` | 生成中 |
| `completed` | 已完成（唯一允许 PUT 保存） |
| `failed` | 生成失败 |

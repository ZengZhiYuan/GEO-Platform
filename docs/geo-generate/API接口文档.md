# GEO 生成与分析 API 接口文档

> 文档依据当前后端源码整理（`backend/app/api/router.py`、`backend/app/geo_generate/api/`、`backend/app/geo_generate/schemas/`）。  
> 更新日期：2026-08-08
> 接口规模：`/api/geo-generate` 共 **38** 个接口（含作品引用追踪 9 个接口）
> 在线 OpenAPI：`http://127.0.0.1:8000/docs`（Tag：`GEO 生成与分析`）  
> Apifox 导入：`docs/geo-generate/apifox/geo-generate.openapi.json`（说明见同目录 `README.md`；可用 `export_openapi.py` 重导）  
> 规格与计划：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/`（`SPEC.md` / `PLAN.md`）；向量服务见 `docs/geo-generate/品牌知识库/2026-08-06-向量服务接入/SPEC.md`；素材上传与解析解耦见 `docs/geo-generate/品牌知识库/2026-08-06-素材上传与解析解耦/`（`SPEC.md` / `PLAN.md`）；品牌形象见 `docs/geo-generate/品牌知识库/2026-08-06-品牌形象编辑/SPEC.md`；素材解析与 AI 归纳见 `docs/geo-generate/品牌知识库/2026-08-05-素材解析与AI归纳执行器/SPEC.md`；素材已使用状态见 `docs/geo-generate/品牌知识库/2026-08-07-素材已使用状态/`（`SPEC.md` / `PLAN.md`）；同步关注竞品见 `docs/geo-generate/品牌知识库/2026-08-05-同步关注竞品/SPEC.md`；知识库私有竞品隔离见 `docs/geo-generate/品牌知识库/2026-08-07-知识库私有竞品隔离/SPEC.md`；竞品别名智能生成见 `docs/geo-generate/品牌知识库/2026-08-06-竞品别名智能生成/SPEC.md`；作品引用追踪见 `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/`（`SPEC.md` / `PLAN.md`）
> 功能变更：`docs/geo-generate/FEATURE_CHANGES.md`  
> 监测侧接口总文档：`docs/API接口文档.md`（本文件不覆盖监测域）

---

## 目录

- [1. 通用说明](#1-通用说明)
- [2. 公共数据模型](#2-公共数据模型)
- [3. 资源与路由总览](#3-资源与路由总览)
- [4. 素材](#4-素材)
- [5. 品牌知识](#5-品牌知识)
- [6. 品牌形象](#6-品牌形象)
- [7. 图片分组](#7-图片分组)
- [8. 图片](#8-图片)
- [9. 链接](#9-链接)
- [10. 竞品](#10-竞品)
- [11. 统一处理任务](#11-统一处理任务)
- [12. 作品引用追踪](#12-作品引用追踪)
- [附录 A：错误码](#附录-a错误码)
- [附录 B：状态与任务枚举](#附录-b状态与任务枚举)
- [附录 C：OSS 与异步边界](#附录-coss-与异步边界)
- [附录 D：向量服务配置](#附录-d向量服务配置)

---

## 1. 通用说明

### 1.1 服务地址与路径前缀

| 项目 | 值 |
| --- | --- |
| 默认 Base URL | `http://127.0.0.1:8000` |
| 全局 API 前缀 | `/api` |
| GEO 生成业务前缀 | `/api/geo-generate` |

下文路径均以 **主前缀** `/api/geo-generate` 为例。监测域使用 `/api/geo-monitoring`，见监测侧总文档。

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

- 本模块全部接口依赖 `require_api_auth`。
- 开发/测试默认 `API_AUTH_ENABLED=false`，业务接口可不携带 `Authorization`。
- 生产环境（`APP_ENV=prod`）必须开启鉴权并配置 token；未携带或 token 无效返回 HTTP `401`。
- 启用鉴权后按 token 绑定的 `tenant_id` 隔离；跨租户访问统一返回「不存在」类业务错误（`40400`），不泄露资源真实存在性。
- 新增/更新记录在鉴权开启时写入 `tenant_id`、`created_by`、`updated_by`。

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

**失败响应（业务异常，HTTP 通常为 200；冲突/OSS 类见附录 A）：**

```json
{
  "code": 40400,
  "message": "目标品牌不存在",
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

### 1.4 分页、排序与时间

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | integer | `1` | 页码，≥ 1 |
| `page_size` | integer | `10` | 每页条数，1–100；图片列表前端可显式传 `12` |

- 素材、链接、竞品、任务默认排序：`updated_at DESC, id DESC`。
- 图片分组：`sort_order ASC, id ASC`。
- 图片：`sort_order ASC, id ASC`。
- 时间为项目统一 ISO 8601 JSON 格式。
- 空字段使用 JSON `null`，不使用空字符串代替。

### 1.5 目标品牌与图片品牌寻址

**目标品牌 API**（素材、知识、链接等）路径形态：

```text
/projects/{project_id}/brand-kb/...
```

服务端按 `project_id` 解析 `brand_type=target` 且未删除的有效品牌；响应中返回实际 `brand_id`。不存在目标品牌时返回 `40400`。

**竞品 API** 使用竞品品牌 ID：

```text
/projects/{project_id}/competitors/{competitor_brand_id}
```

**图片 API** 统一按 `brand_id` 归属（目标或竞品）：

- 请求必传 `brand_id`，须属于当前项目内有效品牌（`brand_type ∈ {target, competitor}` 且未删除）。
- 跨项目、跨租户或无效品牌一律 `40400`。
- `brand_type=target`：`group_id` 可选。
- `brand_type=competitor`：`group_id` 固定为空；传非空返回全局 `422`。

### 1.6 当前实现边界

| 领域 | 当前实现 |
| --- | --- |
| 素材解析 | `POST .../parse` **同步**执行到 `ready` / `parse_failed`（不建任务）；成功后同请求内同步执行 `material_vectorize` 到终态；请求体 `multipart/form-data` 字段 `file`；`pdf` / `doc` 解析器未实现 |
| AI 归纳 | `POST .../ai-summaries` **同步**执行到任务终态 `success` / `failed`，全量覆盖写 `origin_type=ai` 知识版本 |
| 向量化 | 素材 `material_vectorize`、竞品 `competitor_vectorize` **同步**执行到终态；落库 `vector_raw_id`；`KnowledgeBaseClient.search` 契约已落地，产品检索调用仍不在本期 |
| 素材删除联动 | `DELETE .../materials/{id}`：OSS 删除 → **先**向量清理（有 `vector_raw_id`）→ 再同步 `kb_rebuild`；成功素材 `deleted`，向量或知识失败 `deletion_failed` |
| OSS 上传 | 前端直传 OSS；生成域统一 `confirm-batch`（素材 / Logo 单条 bindings；图片整批原子）；报告侧 `/confirm` 不变 |
| OSS 删除客户端 | 已实现 `delete-batch`（≤50）；服务层「先 OSS 删除受理后提交、失败回滚」 |
| 品牌知识正文 | 人工版本与 AI 重构产出正文不写入向量知识库 |
| 竞品图片 | 与目标品牌共用统一图片接口；图片增删不刷新竞品 `vector_content` / `content_hash` |
| 品牌形象 | `GET/PUT .../brand-kb/profile` 读写目标品牌名称、介绍与 `logo_oss_id`；换 Logo 经 `confirm-batch` 确认新对象后尽力删除旧对象（删除失败不回滚） |

---

## 2. 公共数据模型

以下模型在多个接口中复用，字段说明集中于此，各接口章节引用模型名称。

### 2.1 MaterialListItem（素材列表项）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 素材 ID |
| `project_id` | integer | 项目 ID |
| `brand_id` | integer | 目标品牌 ID |
| `name` | string | 素材名称 |
| `material_type` | string | `txt` / `markdown` / `pdf` / `doc` / `docx` |
| `file_size_bytes` | integer | 文件大小（字节），非负 |
| `oss_id` | string/null | OSS 对象 ID |
| `status` | string | 见 [附录 B](#附录-b状态与任务枚举) |
| `error_message` | string/null | 受控错误信息 |
| `parsed_at` | string/null | 解析完成时间 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

列表不返回 `parsed_content`、`content_hash`、`source_url`。

### 2.2 MaterialDetail（素材详情）

在 [MaterialListItem](#21-materiallistitem素材列表项) 基础上增加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source_url` | string/null | 原始来源 URL（不代替文件上传） |
| `parsed_content` | string/null | 当前解析全文（无历史版本） |
| `content_hash` | string/null | 解析内容哈希 |

### 2.3 MaterialDeletionAccepted（素材删除受理）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `material_id` | integer | 素材 ID |
| `status` | string | 同步终态多为 `deleted` / `deletion_failed`；已删除幂等为 `deleted` |
| `task_id` | integer/null | 关联 `kb_rebuild` 任务 ID；已删除幂等为 `null` |
| `accepted` | boolean | 是否受理删除联动（执行失败仍为 `true`；已是 `deleted` 为 `false`） |

### 2.4 KnowledgeSaveResult（知识整体保存结果）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `saved_count` | integer | 本次实际保存（新增版本或清空）的知识项数 |
| `saved_item_ids` | integer[] | 对应知识项 ID |
| `task_ids` | integer[] | 本次新增的 `kb_manual` 任务 ID（均为真实 `pending`） |
| `warnings` | object[] | 容错明细，见下表 |

`warnings[]` 项：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `kb_key` | string | 模板项缺失时为 `kb_key`；模板外块时为块标题 |
| `reason` | string | `missing_block` / `unknown_block` |

### 2.5 AiSummaryAccepted（AI 归纳结果）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `task_id` | integer | 任务 ID |
| `status` | string | 成功响应时为终态 `success` / `failed`（同步执行完毕或命中既有终态） |
| `source_material_ids` | integer[] | 勾选素材 ID（升序） |
| `accepted` | boolean | 成功响应时为 `true`（含命中既有终态直返）；执行中冲突走 `40943`，无此 `data` |

### 2.6 ImageGroupItem（图片分组）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 分组 ID |
| `project_id` | integer | 项目 ID |
| `name` | string | 分组名，最大 64 |
| `sort_order` | integer | 排序 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.7 ImageListItem / ImageDetail（图片）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 图片 ID |
| `project_id` | integer | 项目 ID |
| `brand_id` | integer | 归属品牌 ID |
| `group_id` | integer/null | 分组 ID；竞品恒为 `null` |
| `file_name` | string | 文件名 |
| `description` | string/null | 描述（创建接口不入参，当前为 `null`） |
| `oss_id` | string | OSS 对象 ID |
| `sort_order` | integer | 排序（创建接口不入参，当前为 `0`） |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

API 不生成 OSS 访问 URL。

### 2.8 ImageCreateResult（图片批量创建结果）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | object[] | 全部成功项：`oss_id`、`image_id`、`file_name` |

整批原子：成功时 `data` 仅含 `items`；任一张确认失败则整请求业务错误（如 `50220`），不返回 `failed` 部分成功结构。

### 2.9 ImageDeleteResult（图片批量删除结果）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `deleted` | boolean | 是否删除成功 |
| `deleted_count` | integer | 删除条数 |

### 2.10 LinkItem / LinkDetail（链接）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 链接 ID |
| `project_id` | integer | 项目 ID |
| `brand_id` | integer | 目标品牌 ID |
| `name` | string | 名称 |
| `url` | string | 绝对 URL（入库前规范化） |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

### 2.11 CompetitorItem / CompetitorDetail（竞品）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | `geo_brand.id` |
| `competitor_kb_id` | integer | `geo_competitor_kb.id` |
| `brand_name` | string | 竞品名称 |
| `aliases` | string[] | 别名列表 |
| `description` | string/null | 描述，最长 500 |
| `url` | string/null | 官网 URL |
| `content_hash` | string | 派生内容哈希（64 字符 hex） |
| `vector_task_status` | string/null | 最新向量任务状态；无任务为 `null` |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

`vector_content` 为服务端派生缓存，不对页面返回。详情不内嵌图片列表。

### 2.12 CompetitorSyncItem / CompetitorSyncResult（同步关注竞品）

**CompetitorSyncResult：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `created_count` | integer | 本次新建 `geo_competitor_kb` 条数 |
| `reactivated_count` | integer | 本次软删复活条数 |
| `skipped_count` | integer | 已有活动 KB、未改动条数 |
| `items` | array | 仅本次新建或复活项；按配置 Brand `id` 升序 |

**CompetitorSyncItem（`items[]`）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | `geo_brand.id`，供编辑/删除 |
| `brand_name` | string | 竞品名称 |
| `aliases` | string[] | 别名；无则为 `[]` |
| `description` | string/null | 描述 |
| `url` | string/null | URL |

### 2.13 CompetitorAliasGenerateRequest / CompetitorAliasGenerateResult（竞品别名智能生成）

**请求 Body（`CompetitorAliasGenerateRequest`）：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `brand_name` | string | 是 | strip 后 1–255 |
| `description` | string/null | 否 | strip 后空视为 `null`；非空 1–500 |
| `url` | string/null | 否 | 省略或 `null` 允许；若提供须为合法 `http`/`https` URL |

禁止未声明额外字段（`extra=forbid`）。

**响应 `data`（`CompetitorAliasGenerateResult`）：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `aliases` | string[] | 规范化后的建议别名，至少 1 个、至多 8 个 |

预览接口：**不写库**、**不创建**向量任务。前端成功时用 `aliases` **整表替换**别名字段；失败展示 `message`，不改动现有别名。

### 2.14 KbTaskListItem（任务列表项）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 任务 ID |
| `project_id` | integer | 项目 ID |
| `brand_id` | integer | 品牌 ID |
| `task_type` | string | 见 [附录 B](#附录-b状态与任务枚举) |
| `trigger_type` | string | 业务触发类型 |
| `trigger_id` | integer/null | 触发资源 ID |
| `status` | string | 任务状态 |
| `retry_count` | integer | 当前阶段自动重试次数；**本版始终为 `0`**（字段预留，不递增） |
| `error_message` | string/null | 受控错误信息 |
| `completed_at` | string/null | 完成时间 |
| `created_at` | string | 创建时间 |
| `updated_at` | string | 更新时间 |

列表不返回 `source_material_ids`、`input_hash`。

### 2.15 KbTaskDetail（任务详情）

在 [KbTaskListItem](#214-kbtasklistitem任务列表项) 基础上增加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source_material_ids` | integer[] | 输入素材 ID 快照 |
| `input_hash` | string | 输入哈希 |

### 2.16 BrandProfile（品牌形象）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | `geo_brand.id` |
| `project_id` | integer | 项目 ID |
| `brand_name` | string | 品牌名称 |
| `description` | string/null | 品牌介绍。GET 原样返回库值（存量可能为 `null`）；PUT 成功后恒为非空字符串 |
| `logo_oss_id` | string/null | Logo OSS 对象 ID；不返回 URL |
| `updated_at` | string | 更新时间（ISO） |

---

## 3. 资源与路由总览

路径均相对 `/api/geo-generate`。

### 3.1 素材

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/materials` | 素材分页列表 |
| POST | `/projects/{project_id}/brand-kb/materials` | 创建单份素材并确认 OSS |
| GET | `/projects/{project_id}/brand-kb/materials/{material_id}` | 素材详情 |
| POST | `/projects/{project_id}/brand-kb/materials/{material_id}/parse` | 同步解析素材（multipart `file`） |
| DELETE | `/projects/{project_id}/brand-kb/materials/{material_id}` | 受理素材删除联动 |

### 3.2 品牌知识

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/knowledge-items` | 查询品牌知识（整份 Markdown） |
| PUT | `/projects/{project_id}/brand-kb/knowledge-items` | 整体保存品牌知识 |
| POST | `/projects/{project_id}/brand-kb/ai-summaries` | 同步执行 AI 归纳 |

### 3.3 品牌形象

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/profile` | 查询目标品牌形象 |
| PUT | `/projects/{project_id}/brand-kb/profile` | 全量保存目标品牌形象 |

### 3.4 图片分组与图片

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/image-groups` | 分组列表 |
| POST | `/projects/{project_id}/image-groups` | 创建分组 |
| DELETE | `/projects/{project_id}/image-groups/{group_id}` | 删除空分组 |
| GET | `/projects/{project_id}/brand-kb/images` | 图片分页列表 |
| POST | `/projects/{project_id}/brand-kb/images` | 批量创建图片，一次 `confirm-batch` 整批原子 |
| GET | `/projects/{project_id}/brand-kb/images/{image_id}` | 图片详情 |
| POST | `/projects/{project_id}/brand-kb/images/delete` | 批量软删除图片 |

### 3.5 链接

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/links` | 链接分页列表 |
| POST | `/projects/{project_id}/brand-kb/links` | 创建链接 |
| DELETE | `/projects/{project_id}/brand-kb/links/{link_id}` | 删除链接 |

### 3.6 竞品

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/competitors` | 竞品分页和搜索 |
| POST | `/projects/{project_id}/competitors` | 创建或重新启用竞品信息 |
| POST | `/projects/{project_id}/competitors/sync` | 同步关注竞品（从监测配置写入 KB；须注册在动态路径之前） |
| POST | `/projects/{project_id}/competitors/generate-aliases` | 智能生成竞品别名（预览，不写库；须注册在动态路径之前） |
| GET | `/projects/{project_id}/competitors/{competitor_brand_id}` | 竞品详情 |
| PUT | `/projects/{project_id}/competitors/{competitor_brand_id}` | 编辑竞品 |
| DELETE | `/projects/{project_id}/competitors/{competitor_brand_id}` | 删除竞品知识信息 |

### 3.7 任务

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/kb-tasks` | 任务分页列表 |
| GET | `/projects/{project_id}/kb-tasks/{task_id}` | 任务详情 |

第一版不提供手工「重试任务」接口。

---

## 4. 素材

### 4.1 分页查询素材

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 素材分页列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/materials` |

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | 监测项目 ID，≥ 1 |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `keyword` | string | 否 | — | 按素材名称模糊搜索 |
| `status` | string | 否 | — | 素材物理状态枚举 |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |

**出参：** 分页结构，`items` 为 [MaterialListItem](#21-materiallistitem素材列表项) 数组

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/materials" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "status=ready"
```

---

### 4.2 创建素材

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建素材并确认 OSS |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/materials` |

前端先直传 OSS 取得 `oss_id`，再调用本接口。后端创建 `status=pending` 记录，经 `confirm_oss_entities` 调用 OSS `confirm-batch`（bindings 单元素）；失败回滚（`50220`）。

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `name` | string | 是 | — | 去除首尾空白后长度 1–255 |
| `material_type` | string | 是 | — | `txt` / `markdown` / `pdf` / `doc` / `docx` |
| `file_size_bytes` | integer | 是 | — | 非负；第一版不做后端大小上限 |
| `oss_id` | string | 是 | — | 去除首尾空白后长度 1–128 |
| `source_url` | string/null | 否 | `null` | 绝对 http(s) URL，仅保存来源 |

**出参 `data`：** [MaterialDetail](#22-materialdetail素材详情)

创建后素材为 `pending`，**不自动解析**。调用方需再调 [4.4 同步解析](#44-同步解析素材) 推进到 `ready` / `parse_failed`。本接口不创建 AI 归纳任务；解析成功后在 `/parse` 请求内同步执行 `material_parsed` → `material_vectorize`。

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/materials" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "杭州宋城品牌介绍.pdf",
    "material_type": "pdf",
    "file_size_bytes": 5242880,
    "oss_id": "OSS-OBJECT-ID",
    "source_url": null
  }'
```

---

### 4.3 获取素材详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 素材详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/materials/{material_id}` |

**出参 `data`：** [MaterialDetail](#22-materialdetail素材详情)

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/materials/101"
```

---

### 4.4 同步解析素材

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 同步解析素材 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/materials/{material_id}/parse` |
| **Content-Type** | `multipart/form-data` |

请求内同步完成：认领 `parsing` → 事务外读取 `file` 并解析 → 短事务落 `ready` / `parse_failed`。不创建 `geo_brand_kb_task`。

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `file` | file | 是 | 待解析文件字节；缺字段或空文件 → 全局 `422`，不进入 `parsing` |

**允许进入：**

| 当前状态 | 行为 |
| --- | --- |
| `pending` | 认领并解析 |
| `parse_failed` | 认领并重新解析（失败重试与首次解析同一接口） |
| `parsing` 且已超时 | 回收重入（刷新 `updated_at` 后走同一链路） |
| `parsing` 未超时 | `40941` |
| `ready` / `used` / `deleting` / `deleted` / `deletion_failed` | `40941` |

超时阈值：`GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS`（默认 `300`），时钟为认领时刷新的 `updated_at`。

解析规则摘要：

- 按 `material_type` 选择解析器；当前实现 `txt` / `markdown` / `docx`；`pdf` / `doc` 未实现 → `parse_failed`。
- 弱校验：不强制与创建时 `file_size_bytes` / 文件名一致。
- 空全文、解析异常统一 `parse_failed`；成功写入 `parsed_content` / `content_hash` / `parsed_at`。
- 解析成功不触发 AI 归纳；同请求内创建并同步执行 `material_vectorize`（`trigger_type=material_parsed`）；成功写入 `vector_raw_id`；向量任务 `failed` 时素材仍保持 `ready`。

**出参 `data`：** [MaterialDetail](#22-materialdetail素材详情)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/materials/101/parse" \
  -F "file=@./brief.txt;type=text/plain"
```

---

### 4.5 受理素材删除

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 受理素材删除 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/materials/{material_id}` |

首次受理（`ready` / `used`，路径相同）：

1. OSS 删除该素材 `oss_id`；失败回滚并返回 `50221`。
2. 素材置为 `deleting`。
3. **先**向量清理：有 `vector_raw_id` 时调用知识库 Client `delete`；失败则素材 `deletion_failed`（`accepted=true`），不进入 kb_rebuild。
4. 以同品牌其余 `ready` 素材生成 `source_material_ids` / `input_hash`（删除联动知识重构当前注释停用；`list_ready_materials_excluding` 语义本次不改）。
5. 创建或复用 `trigger_type=material_deleted` → `task_type=kb_rebuild` 任务，认领为 `rebuilding`。
6. **同步**执行知识重构到任务终态：有剩余素材则 LLM 全量覆盖；无剩余则跳过 LLM、清空全部知识项。
7. 成功：素材 `deleted`（软删除）；失败：素材 `deletion_failed`（`accepted=true`，带 `task_id`）。

**幂等 / 并发：**

| 当前状态 | 行为 |
| --- | --- |
| `deleting` | 不重复调 OSS；按任务认领规则继续同步执行或收敛终态；未超时执行中 → `40943` |
| `deleted` | `accepted=false`，`status=deleted` |
| `deletion_failed` | 不重复调 OSS；重建/认领任务后再次同步执行 |
| 其他 | `40941` |

向量清理在 kb_rebuild 之前执行；向量失败时响应 `deletion_failed`，不表示知识已重构完成。

**出参 `data`：** [MaterialDeletionAccepted](#23-materialdeletionaccepted素材删除受理)

**调用示例：**

```bash
curl -X DELETE "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/materials/101"
```

---

## 5. 品牌知识

品牌知识采用**整份 Markdown 读写**：GET 返回模板结构渲染的 md，PUT 提交整份 md，后端按模板标题解析回各知识项后逐项保存。

固定模板定义在生成域代码（当前 5 个平行内容单元：品牌视角、销售视角、好评素材、官方宣传物料、红线事件；见 `品牌知识库/2026-08-07-品牌知识模板五视角重定义/`）。首次 GET 幂等补齐缺失项（`status=empty`、`update_mode=auto`、`current_revision_id=null`），不覆盖已有项，不删除旧键残留。

### 5.1 查询品牌知识（整份 Markdown）

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询品牌知识（整份 Markdown） |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items` |

首次访问触发模板初始化。响应 `data` **直接为 Markdown 字符串**（仍由统一 `code`/`message` 包裹）：

- `# {title}` 内容单元标题，空行后为当前生效正文
- 空单元只渲染标题占位、正文为空，可直接回传编辑
- 不使用 `##` 作为模板骨架

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/knowledge-items"
```

**成功响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": "# 品牌视角\n\n\n# 销售视角\n\n\n# 好评素材\n\n\n# 官方宣传物料\n\n\n# 红线事件\n"
}
```

---

### 5.2 整体保存品牌知识

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 整体保存品牌知识（整份 Markdown） |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items` |

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `content` | string | 是 | 整份品牌知识 Markdown；去除首尾空白后不得为空（否则 `42210`） |

**解析与保存规则：**

| 情况 | 行为 |
| --- | --- |
| 缺块（md 未含某模板项） | 保留原内容；`warnings` 记 `missing_block` |
| 多余块（标题不匹配模板） | 忽略；`warnings` 记 `unknown_block` |
| 空正文 | 清空该项：`status=empty`、`update_mode=auto`、`current_revision_id=null` |
| 内容未变化 | 跳过（幂等） |
| 内容变化 | 创建 `kb_manual` 任务与 `origin_type=manual` 版本，切换当前指针，`update_mode=manual_locked` |

并发不做逐项乐观锁；靠内容哈希幂等 + 后写覆盖。`warnings` 前端必须展示。

**出参 `data`：** [KnowledgeSaveResult](#24-knowledgesaveresult知识整体保存结果)

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/knowledge-items" \
  -H "Content-Type: application/json" \
  -d '{"content":"# 品牌视角\n\n人工维护后的品牌视角\n\n# 销售视角\n\n\n# 好评素材\n\n\n# 官方宣传物料\n\n\n# 红线事件\n"}'
```

---

### 5.3 同步执行 AI 归纳

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 使用勾选素材同步执行 AI 归纳 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/ai-summaries` |

请求内同步完成：校验 → 认领/创建任务并置 `rebuilding` → 事务外调用生成域 LLM → 短事务全量覆盖知识并落任务终态。

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `material_ids` | integer[] | 是 | 至少一个；去重后数量须与请求一致，重复返回 `42211` |

校验规则：

- 所有素材属于当前项目目标品牌，`status` 为 `ready` 或 `used`（`ready ∪ used`）且未软删除；否则 `40400` / `40941`（文案：「只有待使用或已使用素材可以执行 AI 归纳」）。
- 不自动加入未勾选的 `ready` / `used` 素材。
- `trigger_type=ai_summarize` → `task_type=kb_rebuild`。

执行与认领（同 `input_hash`）：

| 命中情况 | 行为 |
| --- | --- |
| 终态 `success` | 不新建、不执行 LLM；仍按本次勾选集幂等重算素材 `used` / `ready` 后返回该任务 |
| 终态 `failed` | 直接返回该任务，不新建、不执行 LLM，不做素材状态变更 |
| 非终态且未超时 | `40943`（执行中），不双跑、不做素材状态变更 |
| 非终态且已超时 | 回收认领，复用任务同步执行到终态（不递增 `retry_count`）；成功后重算 |
| 未命中 | 创建任务并置 `rebuilding`，同步执行到终态；成功后重算 |

超时阈值：`GEO_GENERATE_AI_SUMMARY_STALE_SECONDS`（默认 `300`，须 `> GEO_GENERATE_LLM_TIMEOUT_SECONDS`）。

执行次数：同步路径对 LLM **单次执行**，无阶段内自动重试（本版暂缓；`retry_count` 恒为 `0`）。

知识写入语义：

- 成功：按 LLM 输出的整份 Markdown **全量覆盖**各模板知识项，写 `origin_type=ai` 版本并切换当前指针；含覆盖 `manual_locked` 人工项，覆盖后 `update_mode` 置回 `auto`；空内容项清空为 `empty`；内容未变化跳过。
- 成功后素材状态重算（幂等）：本次勾选集内有效素材 → `used`；同品牌原为 `used` 且本次未勾选者 → `ready`；其余状态（`pending` / `parsing` / `parse_failed` / `deleting` / `deleted` / `deletion_failed`）不触碰。
- LLM 失败或输出不可解析：任务 `failed` + 受控 `error_message`，**不改动**任何知识项与素材状态。
- 同 `input_hash` 的 `failed` 再次调用直返该失败任务（不原地重跑）；变更勾选或素材重解析导致 `input_hash` 变化后创建新任务。
- 不写向量知识库；无候选版本 / 人工确认步骤。

**出参 `data`：** [AiSummaryAccepted](#25-aisummaryacceptedai-归纳结果)

**成功响应示例：**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "task_id": 9002,
    "status": "success",
    "source_material_ids": [101, 102],
    "accepted": true
  }
}
```

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/ai-summaries" \
  -H "Content-Type: application/json" \
  -d '{"material_ids":[101,102]}'
```

---

## 6. 品牌形象

品牌知识库页顶部「品牌形象」卡片专用接口：按 `project_id` 解析唯一目标品牌，读写 `brand_name`、`description`（品牌介绍，PUT 必填 1–500）与 `logo_oss_id`。不返回 Logo URL、不联动品牌知识 Markdown 知识项、不创建 `geo_brand_kb_task`。规格详见 [`品牌知识库/2026-08-06-品牌形象编辑/SPEC.md`](品牌知识库/2026-08-06-品牌形象编辑/SPEC.md)。

Logo 由前端直传 OSS 取得 `oss_id` 后提交；换 Logo 时服务端经 `confirm-batch` 确认新对象（`biz_id=brand.id`，bindings 单元素），commit 成功后尽力删除旧 OSS 对象——**旧对象删除失败只记日志，接口仍返回成功**。

### 6.1 查询品牌形象

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询品牌形象 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/profile` |

**Path：** `project_id` integer，≥ 1。

**出参 `data`：** [BrandProfile](#216-brandprofile品牌形象)

无目标品牌或跨租户 → `40400`。

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/profile"
```

---

### 6.2 保存品牌形象

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 保存品牌形象（全量 PUT） |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/profile` |

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `brand_name` | string | 是 | 去除首尾空白后长度 1–255 |
| `description` | string | 是 | 品牌介绍；去除首尾空白后长度 1–500 |
| `logo_oss_id` | string/null | 是（键必须出现） | `null` 表示清空；非 null 时 trim 后长度 1–128；空串非法 |

禁止额外未声明字段（`extra=forbid`）。

**Logo 保存编排：**

| 条件 | OSS confirm-batch | 写库 | 旧对象删除 |
| --- | --- | --- | --- |
| `new_logo == old_logo`（含均为 null） | 否 | 更新名称/介绍 | 否 |
| `new_logo` 非 null 且 ≠ `old_logo` | 是（bindings 单元素）；失败 → `50220` 回滚 | confirm-batch 成功后 commit | commit 后尽力删除旧 id |
| `new_logo` 为 null 且 `old_logo` 非 null | 否 | 清空 `logo_oss_id` | commit 后尽力删除旧 id |

**错误码：** 同项目品牌重名 → `40012`；新 Logo confirm-batch 失败 → `50220`；confirm-batch 成功 commit 失败 → `50020`；参数校验 → `422`。不因旧 Logo 删除失败新增错误码。

**出参 `data`：** 与 GET 相同 [BrandProfile](#216-brandprofile品牌形象)

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/profile" \
  -H "Content-Type: application/json" \
  -d '{"brand_name":"杭州宋城","description":"主题乐园品牌介绍","logo_oss_id":"OSS-LOGO-NEW"}'
```

清空 Logo：

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/profile" \
  -H "Content-Type: application/json" \
  -d '{"brand_name":"杭州宋城","description":"主题乐园品牌介绍","logo_oss_id":null}'
```

---

## 7. 图片分组

分组不支持修改：创建后只能删除；删除前存在未删除图片时拒绝（`40942`）。页面「全部」不创建数据库记录。

### 7.1 图片分组列表

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 图片分组列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/image-groups` |

**出参 `data`：** [ImageGroupItem](#26-imagegroupitem图片分组) 数组（非分页）

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/image-groups"
```

---

### 7.2 创建图片分组

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建图片分组 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/image-groups` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `name` | string | 是 | — | 去除首尾空白后长度 1–64；同项目未删除名称唯一（冲突 `40070`） |
| `sort_order` | integer | 否 | `0` | 排序 |

**出参 `data`：** [ImageGroupItem](#26-imagegroupitem图片分组)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/image-groups" \
  -H "Content-Type: application/json" \
  -d '{"name":"景区","sort_order":10}'
```

---

### 7.3 删除空图片分组

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除空图片分组 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/image-groups/{group_id}` |

分组下仍有未删除图片时返回 `40942`。

**出参 `data`：**

```json
{"deleted": true, "group_id": 1}
```

**调用示例：**

```bash
curl -X DELETE "http://127.0.0.1:8000/api/geo-generate/projects/13/image-groups/1"
```

---

## 8. 图片

目标品牌与竞品图片共用本接口，按 `brand_id` 归属。图片不支持修改；变更通过删除后重新创建。目标品牌与竞品图片均**不创建向量任务**。

### 8.1 分页查询图片

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 图片分页列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/images` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_id` | integer | 是 | — | 项目内有效目标/竞品品牌 ID |
| `group_id` | integer | 否 | — | 省略表示全部分组；对竞品过滤恒空结果 |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |

**出参：** 分页结构，`items` 为 [ImageListItem](#27-imagelistitem--imagedetail图片) 数组

**调用示例：**

```bash
# 目标品牌
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/images" \
  --data-urlencode "brand_id=42" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=12"

# 竞品
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/images" \
  --data-urlencode "brand_id=43" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10"
```

---

### 8.2 批量创建图片

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 批量创建图片，一次 `confirm-batch` 整批原子 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/images` |

请求级校验 `brand_id` / `group_id` / `fileList` 后，同一事务创建全部图片行并 flush，再一次 OSS `confirm-batch`；成功则一次 commit，失败整批回滚（`50220`）。无效分组整请求 `40400`。成功响应仅含 `items`，无 `failed`。

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_id` | integer | 是 | — | 项目内有效目标/竞品品牌 |
| `group_id` | integer/null | 否 | `null` | 仅目标品牌可用；竞品传非空 → `422` |
| `fileList` | object[] | 是 | — | 长度 1–50；项内 `oss_id` 不得重复 |

`fileList[]` 项：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `oss_id` | string | 是 | 长度 1–128；同项目内不得与已有图片重复 |
| `file_name` | string | 是 | 长度 1–255；扩展名限 `.jpg` / `.jpeg` / `.png` / `.webp`（不区分大小写） |

`description` / `sort_order` 不入参。

**出参 `data`：** [ImageCreateResult](#28-imagecreateresult图片批量创建结果)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/images" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_id": 42,
    "group_id": null,
    "fileList": [
      {"oss_id": "OSS-IMAGE-1", "file_name": "宋城景区入口.webp"},
      {"oss_id": "OSS-IMAGE-2", "file_name": "宋城夜景.webp"}
    ]
  }'
```

---

### 8.3 获取图片详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 图片详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/images/{image_id}` |

**Query 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `brand_id` | integer | 是 | 图片必须属于该品牌与项目，否则 `40400` |

**出参 `data`：** [ImageDetail](#27-imagelistitem--imagedetail图片)

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/images/601?brand_id=42"
```

---

### 8.4 批量删除图片

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 批量软删除图片 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/images/delete` |

唯一删除接口（单张删除传单元素 `image_ids`）。全有或全无：任一 ID 不存在或越权则整批失败。一次 OSS `delete-batch`（`oss_ids` ≤50）；失败回滚 `50221`。无关联 `oss_id` 时跳过 OSS 调用。

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `brand_id` | integer | 是 | 项目内有效目标/竞品品牌 |
| `image_ids` | integer[] | 是 | 长度 1–50，不得重复；禁止额外字段 |

**出参 `data`：** [ImageDeleteResult](#29-imagedeleteresult图片批量删除结果)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/images/delete" \
  -H "Content-Type: application/json" \
  -d '{"brand_id":42,"image_ids":[601,602]}'
```

---

## 9. 链接

不抓取、不解析、不向量化。第一版允许同一目标品牌保存重复 URL。

### 9.1 分页查询链接

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 链接分页列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/links` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |

列表不提供搜索。

**出参：** 分页结构，`items` 为 [LinkItem](#210-linkitem--linkdetail链接) 数组

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/links" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10"
```

---

### 9.2 创建链接

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建链接 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/links` |

**Body 入参：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 去除首尾空白后长度 1–255 |
| `url` | string | 是 | 绝对 `http`/`https` URL；非法格式走全局 `422` |

**出参 `data`：** [LinkDetail](#210-linkitem--linkdetail链接)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/links" \
  -H "Content-Type: application/json" \
  -d '{"name":"杭州宋城官方网站","url":"https://example.com"}'
```

---

### 9.3 删除链接

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除链接 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/brand-kb/links/{link_id}` |

软删除。链接不属于当前项目目标品牌时返回 `40400`。

**出参 `data`：**

```json
{"link_id": 123, "deleted": true}
```

**调用示例：**

```bash
curl -X DELETE "http://127.0.0.1:8000/api/geo-generate/projects/13/brand-kb/links/123"
```

---

## 10. 竞品

路径使用 `geo_brand.id`（`competitor_brand_id`）；响应同时返回 `brand_id` 与 `competitor_kb_id`。竞品名称在 `geo_brand`；别名、描述、URL 在 `geo_competitor_kb`。

竞品图片不走独立路由，统一使用 [第 8 章 图片](#8-图片)（`brand_id` 传竞品品牌 ID，`group_id` 恒空）。

### 10.1 分页查询竞品

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 竞品分页列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `keyword` | string | 否 | — | 按竞品名称或 URL 模糊搜索 |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |

**出参：** 分页结构，`items` 为 [CompetitorItem](#211-competitoritem--competitordetail竞品) 数组  
`vector_task_status` 一次批量回填，避免 N+1。

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "keyword=乌镇"
```

---

### 10.2 创建或重新启用竞品

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 创建或重新启用竞品信息 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_name` | string | 是 | — | 去除首尾空白后长度 1–255 |
| `aliases` | string[] | 否 | `[]` | 去空白、去重；项内不得含逗号（否则 `42212`） |
| `description` | string/null | 否 | `null` | 最长 500 |
| `url` | string | 是 | — | 绝对 `http`/`https` URL |

处理要点：

1. 活动竞品品牌（`competitor` / `kb_competitor`）且已有活动竞品信息 → 名称重复 `40012`。
2. 活动竞品品牌但竞品信息已软删 → 复用并恢复（监测侧 `competitor` 保持原类型）。
3. 同名品牌已整体软删 → 复用原品牌 ID / 竞品信息 ID，并将 `brand_type` 写为 `kb_competitor`。
4. 否则新建 `brand_type=kb_competitor` 品牌与竞品信息（不进入监测项目配置；见 [`品牌知识库/2026-08-07-知识库私有竞品隔离/SPEC.md`](品牌知识库/2026-08-07-知识库私有竞品隔离/SPEC.md)）。
5. 确定性生成 `vector_content` / `content_hash`（不含图片）。
6. 创建 `competitor_created` → `competitor_vectorize` 任务，同请求内同步执行到终态；成功写入 `vector_raw_id`。

创建接口不接收图片；创建成功后前端用统一图片 API 上传。

**出参 `data`：** [CompetitorDetail](#211-competitoritem--competitordetail竞品)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "乌镇景区",
    "aliases": ["乌镇", "Wuzhen"],
    "description": "竞品描述",
    "url": "https://example.com"
  }'
```

---

### 10.3 获取竞品详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 竞品详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors/{competitor_brand_id}` |

无活动 `geo_competitor_kb` 时返回 `40400`（即使监测侧 `geo_brand` 仍存在）。详情不含图片列表。

**出参 `data`：** [CompetitorDetail](#211-competitoritem--competitordetail竞品)

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors/701"
```

---

### 10.4 编辑竞品

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 编辑竞品 |
| **请求方式** | `PUT` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors/{competitor_brand_id}` |

**Body 入参：** 与 [9.2 创建](#92-创建或重新启用竞品) 相同（`url` 必填）。

内容哈希变化时创建 `competitor_updated` 任务并同请求内同步执行到终态；无变化不重复创建任务。写响应与列表/详情一致，回填最新 `vector_task_status`（`success` / `failed` / `vectorizing` 等）。

**出参 `data`：** [CompetitorDetail](#211-competitoritem--competitordetail竞品)

**调用示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors/701" \
  -H "Content-Type: application/json" \
  -d '{
    "brand_name": "乌镇景区",
    "aliases": ["乌镇"],
    "description": "更新后的描述",
    "url": "https://example.com"
  }'
```

---

### 10.5 删除竞品知识信息

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 删除竞品知识信息 |
| **请求方式** | `DELETE` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors/{competitor_brand_id}` |

处理：

1. 收集该竞品全部活动图片 `oss_id` 后一次 OSS `delete-batch`（无 `oss_id` 则跳过）；若数量 **>50**，调用 OSS 前返回 `422`。OSS 失败回滚 `50221`。
2. 软删除 `geo_competitor_kb` 及该竞品下全部图片。
3. **保留**监测侧 `geo_brand`，不影响监测关注关系。
4. 创建 `competitor_deleted` → `competitor_vectorize` 任务，同请求内同步执行向量清理到终态；成功清空 `vector_raw_id`。

响应表示业务软删与向量清理已在同请求内执行到终态。

**出参 `data`：**

```json
{"brand_id": 701, "competitor_kb_id": 801, "deleted": true}
```

**调用示例：**

```bash
curl -X DELETE "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors/701"
```

---

### 10.6 同步关注竞品

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 同步关注竞品 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors/sync` |

无请求体（不解析 body）。

**出参 `data`：** [CompetitorSyncResult](#212-competitorsyncitem--competitorsyncresult同步关注竞品)

```json
{
  "created_count": 1,
  "reactivated_count": 0,
  "skipped_count": 3,
  "items": [
    {
      "brand_id": 701,
      "brand_name": "乌镇景区",
      "aliases": [],
      "description": null,
      "url": null
    }
  ]
}
```

处理要点：

1. 读取项目下活动竞品 Brand（`brand_type=competitor`、`status=active`、未删除），枚举全部匹配行；**不**读取 `kb_competitor`。
2. **已有活动 KB** → `skipped_count += 1`，不改库。
3. **无 KB 行** → 新建；尽量回填监测别名 / `description` / `official_domain`（URL 须带 `http://` 或 `https://` scheme，否则 `url=null`）；`created_count += 1`。
4. **软删 KB** → 复活并复用原 `competitor_kb_id`；**清空** `aliases` / `description` / `url`；`reactivated_count += 1`。
5. **不创建** `geo_brand_kb_task`；GET 竞品列表为空时不自动回填。
6. 配置无竞品 → 三计数为 `0`、`items=[]`，仍 `code=0`。
7. 跨租户或项目不可见 → `40400`。

规格详情：[`品牌知识库/2026-08-05-同步关注竞品/SPEC.md`](品牌知识库/2026-08-05-同步关注竞品/SPEC.md)；私有类型隔离：[`品牌知识库/2026-08-07-知识库私有竞品隔离/SPEC.md`](品牌知识库/2026-08-07-知识库私有竞品隔离/SPEC.md)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors/sync"
```

---

### 10.7 智能生成竞品别名

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 智能生成竞品别名 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/competitors/generate-aliases` |

**Path 入参：**

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `project_id` | integer | 是 | `≥ 1` |

**Body 入参：** [CompetitorAliasGenerateRequest](#213-competitoraliasgeneraterequest--competitoraliasgenerateresult竞品别名智能生成)

```json
{
  "brand_name": "西湖景区",
  "description": "杭州著名景点",
  "url": "https://example.com"
}
```

**出参 `data`：** [CompetitorAliasGenerateResult](#213-competitoraliasgeneraterequest--competitoraliasgenerateresult竞品别名智能生成)

```json
{
  "aliases": ["杭州西湖", "西湖景区", "西湖"]
}
```

处理要点：

1. 短读：`ensure_project_tenant_access(project_id)` 后结束读事务，**不得在开放 DB 事务内调 LLM**。
2. 同步调用生成域 `GenerateLlm`；模型输出 JSON 字符串数组，服务端规范化（去空、去逗号项、去与名称全等项、去超长、保序去重、截断至 8）。
3. **不写库**（不插入/更新 `geo_competitor_kb` / `geo_brand` / `geo_brand_alias`）；**不创建** `geo_brand_kb_task`。
4. 跨租户或项目不可见 → `40400`；Body 校验失败 → `422`。
5. 生成域 LLM 未配置 → `50340`（`message`：`生成服务未配置`）。
6. LLM 调用失败、输出不可解析或规范化后为空 → `50341`（`message`：`别名生成失败`）。
7. 前端约定：成功时用 `aliases` **整表替换**别名字段；用户点「确定」仍走创建/编辑接口落库。

规格详情：[`品牌知识库/2026-08-06-竞品别名智能生成/SPEC.md`](品牌知识库/2026-08-06-竞品别名智能生成/SPEC.md)

**调用示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-generate/projects/13/competitors/generate-aliases" \
  -H "Content-Type: application/json" \
  -d '{"brand_name":"西湖景区","description":"杭州著名景点"}'
```

---

## 11. 统一处理任务

### 11.1 分页查询任务

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询统一处理任务列表 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/kb-tasks` |

**Query 入参：**

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `brand_id` | integer | 否 | — | 按品牌过滤 |
| `task_type` | string | 否 | — | `material_vectorize` / `kb_rebuild` / `kb_manual` / `competitor_vectorize` |
| `status` | string | 否 | — | `pending` / `rebuilding` / `vectorizing` / `success` / `failed` |
| `page` | integer | 否 | `1` | 页码 |
| `page_size` | integer | 否 | `10` | 每页条数，1–100 |

**出参：** 分页结构，`items` 为 [KbTaskListItem](#214-kbtasklistitem任务列表项) 数组

**调用示例：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-generate/projects/13/kb-tasks" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "task_type=kb_rebuild" \
  --data-urlencode "status=pending"
```

---

### 11.2 获取任务详情

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 查询统一处理任务详情 |
| **请求方式** | `GET` |
| **接口路径** | `/api/geo-generate/projects/{project_id}/kb-tasks/{task_id}` |

**出参 `data`：** [KbTaskDetail](#215-kbtaskdetail任务详情)

失败任务的 `error_message` 为受控信息，不得包含密钥、完整提示词、素材全文或向量服务原始响应。

**调用示例：**

```bash
curl "http://127.0.0.1:8000/api/geo-generate/projects/13/kb-tasks/9002"
```

---

## 12. 作品引用追踪

基础路径：`/api/geo-generate/projects/{project_id}/citation-tracking`。整组接口受 `WORK_CITATION_TRACKING_ENABLED` 控制且默认关闭；关闭时返回业务码 `40400`。本模块读取监测域已经持久化的引用事实，不创建新的 AI 采集任务。

### 12.1 接口清单

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/summary` | 返回数据范围、四项概览和发布信源排行 |
| POST | `/works/batch` | 原子添加 1～100 条作品 |
| GET | `/works` | 作品筛选、排序和标准分页 |
| POST | `/works/import` | `multipart/form-data` 的 `file` 字段，原子导入 XLS/XLSX |
| GET | `/works/import-template?format=xls\|xlsx` | 下载真实格式模板 |
| GET | `/works/export` | 导出“作品汇总”“引用明细”XLSX |
| GET | `/works/{work_id}` | 作品、别名、链接检查和引用汇总详情 |
| GET | `/works/{work_id}/citations` | 引用证据标准分页 |
| DELETE | `/works/{work_id}` | 软删除作品和 URL 别名，不删除监测事实 |

### 12.2 筛选与统计口径

`start_at/end_at` 必须同传、包含时区、采用左闭右开区间且最长 366 天；不传时按项目时区取近 7 个自然日。`platform_codes` 可重复传入。作品列表另支持 `keyword`、`source_keyword`、`link_status=normal|invalid`、`sort_by=created_at|first_cited_at`、`sort_order=asc|desc` 和 `page_size=10|20|50`。

引用只统计成功、有效、完整性门禁通过且事实版本兼容的 Observation 中 `is_citation=true` 的 Citation。URL 使用版本化哈希精确匹配，同一 `work_id + observation_id` 只计一次；历史哈希为空时仅按规范化 URL 精确兜底。追踪作品数与发布作品数是当前活跃库存，不受时间和平台筛选影响。

### 12.3 添加、导入和导出

批量添加请求示例：

```json
{"items":[{"url":"https://example.com/article","title":"文章标题"}]}
```

项目内或批次内 URL 重复返回 `40944`。XLS/XLSX 第一张数据表使用 `文章链接`、`文章标题` 两列表头；导入限制上传/解压大小、ZIP 成员、压缩比、工作表、行列并拒绝宏、外链、公式和合并单元格，任一错误整批回滚并返回 `42215.data.errors[]`。同步导出超过 10,000 个作品或 50,000 个引用事件返回 `40945`，不截断。

### 12.4 链接检查

链接状态为 `checking/normal/invalid/unknown`；页面筛选只暴露 `normal/invalid`，另外两种展示为“待检查”。链接检查默认关闭，开启后由独立 `work_tracking` 队列消费并使用到期租约去重。应用拒绝 IP 字面量、内部域名和非 80/443 端口；生产代理必须逐跳阻断非公网地址与 DNS rebinding，并为每次请求强制不可续期的墙钟总时限，显式设置 `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=true` 与 `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true`。

---

## 附录 A：错误码

本模块错误码与监测侧共用全局 `code` 空间，**禁止复用**已占用的 `40930`、`42200`。生成域号段：`40070`、`40940+`、`42210+`、`50220+` / `50020+`、`50340+`（LLM / 知识库向量服务未配置；`50340` 与 LLM、KB 共用，靠 `message` 区分）。

| code | HTTP | 场景 |
| --- | --- | --- |
| `401` | 401 | token 缺失或无效（全局鉴权） |
| `40101` | 401 | 鉴权开启但租户上下文无效 |
| `40400` | 200 | 项目/品牌/业务资源不存在；跨租户同等；归属不匹配 |
| `40012` | 200 | 项目内品牌名称重复（复用监测侧既有码） |
| `40070` | 200 | 同项目图片分组名称重复 |
| `40941` | 409 | 素材状态不允许该操作（如非 `ready`/`used` 不可 AI 归纳、非 `ready`/`used` 不可删、`ready`/`used`/`deleting`/`deleted`/`deletion_failed` 不可再解析、未超时 `parsing` 不可重入） |
| `40942` | 409 | 图片分组仍有图片占用，禁止删除 |
| `40943` | 409 | AI 归纳任务执行中（同 `input_hash` 未超时非终态；禁止双跑） |
| `40944` | 409 | 作品 URL 在批次内或当前项目活跃作品中重复 |
| `40945` | 409 | 作品引用追踪同步导出超过作品/引用事件上限 |
| `422` | 200 | Pydantic/结构校验失败；含非法 URL、枚举、长度、竞品图片指定分组等 |
| `42210` | 200 | 知识内容不能为空 |
| `42211` | 200 | 素材 ID 列表存在重复 |
| `42212` | 200 | 竞品别名格式错误（含逗号等） |
| `42213` | 200 | 服务层不支持的素材/文件类型（Schema 兜底；优先走全局 `422`） |
| `42215` | 200 | 作品手工批量或 XLS/XLSX 导入校验失败，整批未写入 |
| `50220` | 502 | OSS 业务确认失败，数据库已回滚 |
| `50020` | 500 | OSS 已确认但数据库提交失败，需运维对账 |
| `50221` | 502 | OSS 对象删除失败，数据库已回滚 |
| `50021` | 500 | OSS 对象已删除但数据库提交失败，需运维对账 |
| `50340` | 503 | 生成域依赖服务未配置：LLM（`GEO_GENERATE_LLM_*` 缺失，`message`：`生成服务未配置`）或知识库向量（`GEO_GENERATE_KB_*` 缺失，`message`：`知识库服务未配置`）；共用码，靠 `message` 区分 |
| `50341` | 503 | LLM 调用失败、输出不可解析或规范化后为空（竞品别名智能生成等） |

任务去重键：`project_id` + `brand_id` + `task_type` + `trigger_type` + `input_hash`。

- **AI 归纳（同步）**：勾选允许 `ready ∪ used`；终态 `success` 直返但仍幂等重算素材 `used`/`ready`；终态 `failed` 直返且不改素材状态；未超时非终态 → `40943`；超时非终态 → 回收后执行到终态，成功后重算。
- **删除联动 kb_rebuild（同步）**：`DELETE .../materials/{id}` 同请求内完成向量清理（若有 `vector_raw_id`）与重建到终态；素材 `deleted` / `deletion_failed`。
- **竞品向量化（同步）**：create/update/delete 同请求内 `competitor_vectorize` 到终态。
- **其余仅落库、尚无同步执行器的任务类型**（如 `kb_manual`）：命中非终态时返回已有任务，不抛冲突码。

---

## 附录 B：状态与任务枚举

作品链接状态：`checking`、`normal`、`invalid`、`unknown`。

### B.1 素材状态 `MaterialStatus`

| 值 | 说明 |
| --- | --- |
| `pending` | 已创建，待解析 |
| `parsing` | 解析中 |
| `ready` | 解析成功（页面「待使用」映射此状态） |
| `used` | 已使用（属于当前生效品牌知识的素材集合，页面「已使用」映射此状态） |
| `parse_failed` | 解析最终失败 |
| `deleting` | 删除受理中（同请求内同步执行向量清理与 kb_rebuild） |
| `deleted` | 已删除 |
| `deletion_failed` | 删除联动失败 |

`ready` 与 `used` 均可勾选进入 AI 归纳；任务终态 `success`（含命中 `input_hash` 去重的既有成功任务）后按本次勾选集重算：勾选集 → `used`，同品牌原 `used` 未勾选者 → `ready`。`used` 允许删除（路径同 `ready`），不可再次触发 `/parse`。

### B.2 任务类型 `task_type`

| 值 | 由 `trigger_type` 推导 |
| --- | --- |
| `material_vectorize` | `material_parsed` |
| `kb_rebuild` | `ai_summarize`、`material_deleted` |
| `kb_manual` | `manual_edited` |
| `competitor_vectorize` | `competitor_created`、`competitor_updated`、`competitor_deleted` |

调用方不得传入 `task_type`；服务只接收业务 `trigger_type` 并调用 `resolve_task_type`。

### B.3 任务状态 `KbTaskStatus`

| 值 | 说明 |
| --- | --- |
| `pending` | 已创建，待执行器领取 |
| `rebuilding` | 知识重建中 |
| `vectorizing` | 向量化中 |
| `success` | 成功（终态） |
| `failed` | 失败（终态） |

非终态：`pending` / `rebuilding` / `vectorizing`。

---

## 附录 C：OSS 与异步边界

### C.1 前端直传 + 后端确认

```text
1. 前端上传文件/图片到 OSS，取得 oss_id
2. 前端调用本模块创建接口
3. 后端校验 → 创建记录并 flush → OSS 确认
4. 确认成功：commit；失败：rollback（50220）
```

- 素材：单次一个 `oss_id`，经 `confirm-batch`（bindings 单元素）确认；禁止单对象 `/confirm`。
- 图片：`fileList`（1–50）同一事务 flush 后一次 `confirm-batch`，整批原子；无 `failed` 部分成功。
- Logo 换新：单条 `confirm-batch`（`bizId=brand.id`）。

### C.2 删除编排

删除素材或图片必须先 OSS `delete-batch` 受理成功，再提交数据库软删除/状态变更；OSS 删除失败回滚（`50221`）。图片批量删除 `image_ids` ≤50；竞品删除关联活动图片 >50 时返回 `422`。前端不得把数据库软删除解释为 OSS 对象已物理删除。

### C.3 API 与执行边界

| 同步完成（请求内到终态） | 仍不在本期 / 未接入 |
| --- | --- |
| 素材 `/parse`（multipart `file`）→ `ready` / `parse_failed` + 同请求 `material_vectorize` | 生成文章工作台等产品侧 `search` 调用 |
| `POST /ai-summaries` → 任务 `success` / `failed` + 知识全量覆盖 | 任务阶段自动重试循环（`retry_count` 恒 `0`） |
| `DELETE .../materials/{id}` → 向量清理 + `kb_rebuild` 终态 + 素材 `deleted` / `deletion_failed` | PDF / `doc` 解析器 |
| 竞品 create / update / delete → `competitor_vectorize` 终态 | |

- `/parse`、`/ai-summaries` 的成功响应表示本请求承诺的同步处理已结束（素材终态或任务终态）；不得把进行中的 `parsing` / `rebuilding` 当作完成。

### C.4 品牌形象 Logo 编排

- 换 Logo：`confirm-batch(biz_id=brand.id, oss_id=new)` → commit → 尽力 `delete` 旧 `oss_id`。
- 清空 Logo：`logo_oss_id=null` → commit → 尽力删除旧对象。
- Logo 不变：不调用 confirm-batch/delete。
- 旧对象删除失败：**不回滚**已成功的写库，不新增错误码（与素材/图片删除的 `50221` 路径不同）。
- 新对象 confirm-batch 失败：回滚写库 → `50220`。
- 旧 Logo 对象删除为受理后尽力执行，不在本接口响应内等待；写库与 confirm-batch 成功即返回，不得把旧对象仍存于 OSS 解释为写库失败。

---

## 附录 D：向量服务配置

| 配置项 | 说明 |
| --- | --- |
| `GEO_GENERATE_KB_BASE_URL` | 知识库服务根 URL（可含 `/api/v1` 前缀；Client 负责规范化拼接） |
| `GEO_GENERATE_KB_TENANT_ID` | 对方要求的 tenant UUID（HTTP 查询参数；与 tags 内业务 `tenant_id` 分离） |
| `GEO_GENERATE_KB_API_KEY` | 可选；有则写入 Authorization 或约定 Header |
| `GEO_GENERATE_KB_TIMEOUT_SECONDS` | 单次 HTTP 超时，默认 `60` |
| `GEO_GENERATE_VECTORIZE_STALE_SECONDS` | `vectorizing` 超时回收阈值，默认 `300`；时钟为任务认领时刷新的 `updated_at` |

`APP_ENV=prod`：`GEO_GENERATE_KB_BASE_URL` 与 `GEO_GENERATE_KB_TENANT_ID` 必填。测试 / 本地可用 Fake 注入，不连真实向量服务。

规格详见 [`品牌知识库/2026-08-06-向量服务接入/SPEC.md`](品牌知识库/2026-08-06-向量服务接入/SPEC.md)。

# 生成文章工作台查询与编辑 API SPEC

> 日期：2026-08-08
> 状态：待确认
> API 前缀：`/api/geo-generate`
> 关联文档：
>
> - [生成文章工作台需求说明书.md](../生成文章工作台需求说明书.md)（业务真源）
> - [生成文章工作台数据库设计说明书_V1.0.md](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（字段 / CHECK / JSON / TODO 真源）
> - [生成文章工作台数据库设计 SPEC](../2026-08-07-生成文章工作台数据库设计/SPEC.md)（仓储契约、隔离约定）
> - [品牌知识库 API 设计 SPEC](../../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md)（生成域 API 通用约定、错误码空间）
> - 联调文档（本主题独立，不并入生成域总文档）：[API接口文档.md](./API接口文档.md)；Apifox：[article-workbench.openapi.json](./article-workbench.openapi.json) / [export_openapi.py](./export_openapi.py) / [apifox-README.md](./apifox-README.md)

## 1. 文档目标

本文档定义生成文章工作台**当前即可实现**的 4 个 HTTP API 的契约，以及 API 层的鉴权、租户与项目隔离、状态校验和响应结构。这 4 个接口的数据访问层（`geo_optimization_analysis` / `geo_optimization_issue` / `geo_generate_article` 的 ORM 与函数式仓储）已在 [数据库设计主题](../2026-08-07-生成文章工作台数据库设计/) 落地，本主题只补齐 service + schema + router，不实现任何数据库设计说明书 §18 的 TODO 能力。

字段、约束、物理枚举与 JSON 结构以数据库设计说明书为唯一真源；本文档只定义 API 契约与应用服务行为。

## 2. 交付边界

### 2.1 纳入（4 个 API）

| # | Method | Path | 说明 |
| --- | --- | --- | --- |
| 1 | GET | `/projects/{project_id}/optimization-issues` | 一次性返回当前成功分析批次的**完整**待优化问题（供创作向导第一步前端本地筛选） |
| 2 | GET | `/projects/{project_id}/articles` | 文章分页列表（标题包含搜索、状态过滤） |
| 3 | GET | `/projects/{project_id}/articles/{article_id}` | 文章详情（编辑回显：仅 `id` / `title` / `content_markdown` / `status` / `updated_at`） |
| 4 | PUT | `/projects/{project_id}/articles/{article_id}` | 覆盖保存文章当前标题与 Markdown 正文（仅 `completed`） |

### 2.2 操作可用性口径（已确认）

相对需求说明书 §11.4 / §22 第 14 条原先“尚未最终确定”的表述，本主题采纳并固化如下业务口径：

| 文章状态 | 编辑（保存） | 导出 DOCX | 删除 |
| --- | --- | --- | --- |
| `completed` | 可用 | 可用 | 可用 |
| `pending` / `generating` / `failed` | 不可用 | 不可用 | 可用 |

本主题只实现编辑保存门禁（PUT：仅 `completed`；其余 → `40944`）。删除与导出接口本身不在本期交付，但后续专项须遵守上表，不得另行默认放宽编辑/导出或限制删除。

数据库设计说明书 §18 的 `resolve_non_completed_operation_policy_todo` 在本口径下视为**已决议**；后续删除 / 导出主题直接按上表实现，无需再等待该 TODO。

### 2.3 明确不做

- 发布信源 / 文章类型候选接口（`get_publication_config_candidates_todo`）。
- 文章创建（`validate_publication_config_todo` / `dispatch_article_generation_todo`）。
- 文章删除（`delete_article_todo`）与 DOCX 导出（`load_article_image_bytes_todo`）的 HTTP 实装（可用性口径见 §2.2）。
- 优化分析的触发、重跑、优先级计算（`schedule_optimization_analysis_todo` / `select_analysis_scope_todo` / `resolve_optimization_priority_todo`）。
- 文章生成与重试（`generate_article_todo` / `retry_article_generation_todo`）。
- 配图选择器、正文插图、新增图片：直接复用既有图片库 API（`/projects/{project_id}/brand-kb/images`、`/projects/{project_id}/image-groups`），本主题不新增。
- Alembic 迁移、模型或仓储改动：数据层已就绪，本主题零 DB 变更。

### 2.4 结构风格

对齐既有生成域（[品牌知识库 API SPEC](../../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md) §15）：

- Router：`backend/app/geo_generate/api/articles.py`、`backend/app/geo_generate/api/optimization_issues.py`；在 `api/__init__.py` 注册。
- Schema：`backend/app/geo_generate/schemas/articles.py`（Pydantic v2、`from_attributes`、`StrEnum`）。
- Service：`backend/app/geo_generate/services/articles.py`（事务、归属、状态机）。
- Repository：复用已落地的 `repositories/{optimization_analyses,optimization_issues,articles}.py`，不新增仓储函数。

## 3. 通用 API 约定

沿用生成域既有约定（[品牌知识库 API SPEC](../../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md) §4），要点：

- 路由前缀 `/api/geo-generate`；整组依赖 `require_api_auth`。
- 统一响应 `{"code":0,"message":"success","data":...}`；分页 `data` 为 `{items,total,page,page_size}`（`app.core.response.success` / `paginate`）。
- 参数与类型校验失败使用全局 `code=422`（HTTP 200）。
- 项目与租户隔离：service 层先调 `ensure_project_tenant_access(db, project_id)`（`app.geo_monitoring.services.tenant_access`）；仓储按 `project_id` 过滤。**与既有 8 个生成域仓储一致，本主题 service 不额外向仓储传 `tenant_id`**；数据库设计 SPEC §5 保留的仓储层可选 `tenant_id` 纵深防御参数在本主题不启用，避免形成平行隔离路径。
- 跨租户 / 跨项目 / 不存在的资源统一返回 `40400`，不泄露真实存在性。
- 时间字段使用项目统一 ISO 8601 JSON 序列化。
- 本主题所有接口均为项目级；`project_id` 为路径参数，`ge=1`。

## 4. 数据来源与派生

| 数据 | 来源仓储函数 | 说明 |
| --- | --- | --- |
| 当前成功分析批次 | `optimization_analyses.get_latest_succeeded(db, project_id=...)` | 数据库设计说明书 §6.5：`status=succeeded` 按 `period_end DESC, completed_at DESC, id DESC` 取 1 |
| 批次待优化问题 | `optimization_issues.list_by_analysis(db, project_id=..., analysis_id=...)` | 按 `id ASC`；仅未软删除行 |
| 文章分页 | `articles.list_articles(db, project_id=..., status=, keyword=, page=, page_size=)` | `title ilike %keyword%`；默认 `updated_at DESC, id DESC` |
| 文章单行 | `articles.get_by_id(db, article_id, project_id=...)` | 仅未软删除行 |
| 文章内容更新 | `articles.update_article_fields(db, article, **fields)` | service 负责状态门禁与 `stamp_updated_by` |

**待优化平台派生**（数据库设计说明书 §8.4）：`optimization_platforms` 必须由 `platform_results` 过滤 `needs_optimization == true` 后投影 `platform_code` / `platform_name` 得到，不额外维护第二份持久化集合。

## 5. API #1：待优化问题查询

`GET /projects/{project_id}/optimization-issues`

用于创作向导第一步。**一次性返回当前项目完整待优化问题**，不分页、不按筛选裁剪；意图 / 核心词 / 优先级 / 问题文本筛选由前端在本响应上本地执行（需求 §10.2.2、BR-009 / BR-010）。

### 5.1 处理

1. `ensure_project_tenant_access(db, project_id)`。
2. `get_latest_succeeded(db, project_id=project_id)`。
3. 有成功批次：`list_by_analysis`，投影出站结构与 `optimization_platforms`；`analysis_run_status=succeeded`。
4. 无成功批次：按冷启动规则投影 / ensure（详见 [待优化问题列表冷启动 ensure SPEC](../2026-08-10-待优化问题列表冷启动ensure/SPEC.md)）：
   - 零分析记录 → 异步 `trigger_manual_run` 一次，当次仍 `analysis=null`、`issues=[]`、`analysis_run_status=pending`；
   - 已有 pending/running → 不新建，回报对应状态；
   - 最新为 failed → 不新建，`analysis_run_status=failed`（引导人工重跑）；
   - broker 不可用且零记录 → `analysis_run_status=none`（不抛 503）。
5. 前端须用 `analysis_run_status` 区分「分析中 / 失败 / 真·空态」；仅当 `succeeded` 且 `issues=[]` 时展示「暂无待优化问题」。

### 5.2 响应 `data`

```json
{
  "analysis": {
    "id": 9001,
    "period_start": "2026-08-01T00:00:00",
    "period_end": "2026-08-08T00:00:00",
    "monitor_run_ids": [1001, 1002],
    "analyzed_range_count": 2
  },
  "issues": [
    {
      "id": 9101,
      "prompt_id": 301,
      "prompt_text": "杭州亲子游怎么玩？",
      "prompt_type": "category_recommendation",
      "prompt_type_label": "品类推荐",
      "core_keyword_id": 21,
      "core_keyword": "亲子游",
      "contains_brand": false,
      "priority": "high",
      "optimization_reason": "……",
      "analyzed_at": "2026-08-08T02:00:00",
      "optimization_platforms": [
        { "platform_code": "deepseek", "platform_name": "DeepSeek" }
      ]
    }
  ],
  "total": 1,
  "analysis_run_status": "succeeded"
}
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `analysis` | 当前成功批次元信息；无成功批次时为 `null`。`analyzed_range_count` = `len(monitor_run_ids)`，便于前端展示统计范围 |
| `issues[]` | 完整待优化问题；顺序即 `id ASC` |
| `issues[].optimization_platforms` | 由 `platform_results` 派生的待优化平台（仅 `needs_optimization=true`），供问题卡片展示 |
| `total` | `len(issues)`，与 `issues` 数量一致 |
| `analysis_run_status` | `none` / `pending` / `running` / `succeeded` / `failed`；冷启动与轮询信号 |

不返回字段与原因：

- `platform_results`（完整指标）、`reason_prompt`（内部 LLM Prompt）不进本响应：卡片只需待优化平台，`reason_prompt` 属内部审计数据（数据库设计说明书 §9 / §15）。完整平台指标若需对外暴露，由专项分析接口按需提供；文章详情不承担该职责。

### 5.3 约束

- 不接受 `page` / `page_size` / 筛选参数：一次性完整返回是本接口硬契约（BR-009）。性能 SLA 见需求 §20.5，本期不以裁剪事实换取达标。
- 意图（`prompt_type` / `prompt_type_label`）与核心词（`core_keyword`）选项集合由前端从 `issues` 派生并固定展示（BR-010）；后端不单独返回选项枚举。

## 6. API #2：文章列表

`GET /projects/{project_id}/articles`

### 6.1 查询参数

| 参数 | 规则 |
| --- | --- |
| `keyword` | 可空；按文章当前 `title` 做包含匹配（`ilike`），去首尾空白后为空视为不过滤 |
| `status` | 可空；枚举 `pending` / `generating` / `completed` / `failed` |
| `page` | 默认 `1`，`ge=1` |
| `page_size` | 默认 `10`，范围 `1..100` |

### 6.2 处理

1. `ensure_project_tenant_access(db, project_id)`。
2. `articles.list_articles(db, project_id=project_id, status=status, keyword=keyword, page=page, page_size=page_size)`。

### 6.3 响应

标准分页结构，`items` 为 `ArticleListItem`：

```json
{
  "id": 7001,
  "title": "杭州亲子游全攻略",
  "status": "completed",
  "publication_source": { "...": "创建时保存的发布信源展示快照" },
  "adapted_platform": [ { "...": "适配平台快照" } ],
  "created_at": "2026-08-08T03:00:00",
  "updated_at": "2026-08-08T03:10:00"
}
```

| 字段 | 说明 |
| --- | --- |
| `title` | 当前已保存标题；`pending` / `generating` / `failed` 可能为 `null` |
| `status` | 文章状态 |
| `publication_source` | 创建时保存的发布信源展示快照（JSON 原样透传；契约随候选接口 TODO 确定，本接口不解释内部字段） |
| `adapted_platform` | 快照中的适配平台集合（JSON 原样透传，需求 §12.2） |
| `created_at` / `updated_at` | 记录时间 |

列表不返回 `content_markdown` 与选题/配置快照明细；发布信源与适配平台仅在列表展示（需求 §12.2）。

## 7. API #3：文章详情

`GET /projects/{project_id}/articles/{article_id}`

供在线编辑器打开时回显标题与正文。编辑对话框只展示文章内容，不展示发布信源、适配平台或选题上下文；列表页才展示信源/平台/状态/时间等元数据。

### 7.1 处理

1. `ensure_project_tenant_access(db, project_id)`。
2. `articles.get_by_id(db, article_id, project_id=project_id)`；`None` → `40400`。

### 7.2 响应 `data`（`ArticleDetail`）

仅返回编辑回显字段：

| 字段 | 说明 |
| --- | --- |
| `id` | 文章 ID |
| `title` | 当前已保存标题；未完成时可能为 `null` |
| `content_markdown` | 当前已保存 Markdown 正文；未完成时可能为 `null` |
| `status` | 文章状态（前端门禁参考；保存仍以后端 `40944` 为准） |
| `updated_at` | 最近更新时间 |
| `oss_ids` | 当前仍有效的配图 OSS 对象 ID（`string[]`，可空）；按 `image` 快照业务 ID 实时查目标品牌未软删图片，保序投影。`PUT` 保存后按合并的新快照投影（MD 占位符图片会并入快照，见 §8.3）。完整契约见 [`../2026-08-10-文章详情返回配图oss_ids/SPEC.md`](../2026-08-10-文章详情返回配图oss_ids/SPEC.md) |

**不返回**：`publication_source`、`adapted_platform`、`article_type`、完整 `image` 快照、`optimization_analysis_id`、`optimization_issue_ids`、`optimization_snapshot`、`error_message`、`generation_started_at`、`generation_completed_at`、`created_at`。选题与配置快照仍按数据库设计持久化（创建与审计不变），本接口不外泄完整快照；配图仅投影为 `oss_ids`。

## 8. API #4：保存文章内容

`PUT /projects/{project_id}/articles/{article_id}`

覆盖保存当前标题与 Markdown 正文（需求 §13.4、BR-023）。

### 8.1 请求

```json
{
  "title": "杭州亲子游全攻略",
  "content_markdown": "# 杭州亲子游全攻略\n\n正文……"
}
```

| 字段 | 规则 |
| --- | --- |
| `title` | 必填，去首尾空白后长度 `1..500` |
| `content_markdown` | 必填，去首尾空白后非空 |

- Schema `extra=forbid`：不接受除上述两字段外的入参；快照、状态、时间戳不可经本接口修改。
- 空白 / 超长 / 多余字段一律全局 `422`，不映射业务码。

### 8.2 状态门禁

- 仅 `status=completed` 的文章可保存：符合需求 §21.7 与本 SPEC §2.2 已确认口径。
- 非 `completed`（`pending` / `generating` / `failed`）返回 `40944`（HTTP 409）“文章当前状态不可编辑保存”。
- 非完成态不可编辑、不可导出，但允许删除；删除 / 导出由后续主题实装，本接口不处理删除与导出。

### 8.3 处理

1. `ensure_project_tenant_access(db, project_id)`。
2. `articles.get_by_id(db, article_id, project_id=project_id)`；`None` → `40400`。
3. 状态门禁：非 `completed` → `40944`。
4. `stamp_updated_by(article)`（`app.geo_monitoring.services.tenant_access`）。
5. 从 `content_markdown` 精确匹配 `![OssImage](oss://<oss_id>)` 占位符（其它 Markdown 图片语法不解析），将有效 `oss_id` 实时反查（同项目、同目标品牌、未软删）合并进 `image` 快照：MD 有效占位符图片按 MD 首次出现顺序在前（去重），既有快照中未出现在 MD 的项按原相对顺序追加；同一图片以业务 ID 去重。越权 / 已软删 / 不存在 `oss_id` 静默跳过；MD 无占位符时 `image` 列不写回。随后 `articles.update_article_fields(db, article, title=..., content_markdown=..., image=新快照)`，`db.commit()`。
6. 保存后 `status` 保持 `completed`（覆盖保存不改变状态）；`updated_at` 由 ORM `onupdate` 刷新。
7. 返回更新后的 `ArticleDetail`（前端据此提示保存成功，需求 §13.4）。

### 8.4 失败语义

- 保存失败（如提交异常）不更新数据库内容与更新时间，返回失败响应，不返回模拟成功（需求 §13.6、EX-011、BR-027）。
- 本接口只做短事务持久化，不含 OSS / LLM / 向量调用；正文中的图片以 Markdown 引用形式保存，图片字节导出由后续 DOCX 导出主题处理。
- 正文图片占位符的解析与快照合并在同一短事务内完成；无占位符时不写回 `image` 列，既有配图不回退（D7 语义）。

## 9. Schema 设计

`backend/app/geo_generate/schemas/articles.py`：

| Schema | 类型 | 用途 |
| --- | --- | --- |
| `ArticleStatus(StrEnum)` | `pending` / `generating` / `completed` / `failed` | 状态枚举，供列表过滤与出站 |
| `OptimizationPlatform` | `platform_code` / `platform_name` | 派生待优化平台项 |
| `OptimizationIssueItem` | 出站 | API #1 单条问题（§5.2 字段） |
| `OptimizationAnalysisMeta` | 出站 | API #1 批次元信息 |
| `OptimizationIssuesResponse` | 出站 | `{analysis, issues, total}` |
| `ArticleListItem` | 出站，`from_attributes` | API #2 列表项 |
| `ArticleDetail` | 出站，`from_attributes` | API #3 / #4 编辑回显（瘦身，不继承列表项） |
| `ArticleContentUpdate` | 入站，`extra=forbid` | API #4 请求体 |

`publication_source` / `adapted_platform` 仅在 `ArticleListItem` 中以宽松 JSON 类型原样透传；其内部字段契约随候选接口 TODO 确定，本主题不固化内部结构，也不校验或补齐。`ArticleDetail` 不包含上述快照字段。

## 10. 错误码

复用生成域既有号段（[品牌知识库 API SPEC](../../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md) §14），本主题仅新增 1 个：

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目、文章不存在或跨租户 / 跨项目不可见（复用） |
| `40944` | 409 | 文章当前状态不可编辑保存（非 `completed`）（本主题新增，落在 `40940+` 状态/并发冲突段） |
| `422` | 200 | 请求体 / 查询参数校验失败（全局；标题为空或超长、正文为空、`status` 非法枚举、多余字段） |

不复用监测侧已占用的 `42200` / `40930`；空标题 / 空正文经 Pydantic 表达为 `422`，不新增 `4221x` 业务空值码。

## 11. 安全与隔离

- 所有查询限定当前 `project_id` 且 `is_deleted=false`；service 先经 `ensure_project_tenant_access` 校验项目归属当前租户。
- 跨项目 / 跨租户文章、批次、问题一律 `40400`，不泄露标题、正文、快照或批次是否存在。
- 响应不返回 `reason_prompt`、OSS Token、账号密码或未脱敏错误堆栈；`error_message` 原样透传数据库中已受控截断的文本，本接口不额外拼接敏感信息。
- 本主题不写入任何凭证类字段，不新增日志中的敏感输出。

## 12. 测试与验收

### 12.1 契约

- 4 个接口均在 `/api/geo-generate` 前缀下、受 `require_api_auth` 保护。
- 响应与分页符合统一结构；OpenAPI 可见请求 / 响应 / 枚举。

### 12.2 待优化问题（#1）

- 响应必含 `analysis_run_status`。
- 零分析记录首次 GET → 异步 ensure，`analysis_run_status=pending`，列表为空。
- 无成功但有 pending/running/failed → 对应 status，不重复 ensure（failed 不自动重试）。
- 有成功批次 → `analysis_run_status=succeeded`，返回该批次全部未软删问题，按 `id ASC`；`optimization_platforms` 仅含 `needs_optimization=true` 平台。
- 不返回 `platform_results` / `reason_prompt`。
- 存在更旧成功批次与更新成功批次时，只返回 `period_end` 最新批次的问题。

### 12.3 文章列表（#2）

- 分页、`status` 过滤、`title` `keyword` 包含匹配生效；默认 `updated_at DESC, id DESC`（最近编辑的文章置顶）。
- 软删除文章不出现在列表。
- 列表项不含 `content_markdown` / `optimization_snapshot`。

### 12.4 文章详情（#3）

- 返回 `id` / `title` / `content_markdown` / `status` / `updated_at` / `oss_ids`。
- 不返回列表展示字段、完整选题/配置/`image` 快照、生成时间与 `error_message`。
- 不存在 / 跨项目 / 跨租户 → `40400`。

### 12.5 保存内容（#4）

- `completed` 文章保存标题 + 正文成功，`status` 保持 `completed`，`updated_at` 刷新。
- 非 `completed`（`pending` / `generating` / `failed`）→ `40944`（409）。
- 空标题 / 空正文 / 多余字段 → `422`。
- 跨项目 / 跨租户文章 → `40400`。
- 保存更新 `title` / `content_markdown`；正文含 `![OssImage](oss://...)` 占位符时，有效图片按 MD 顺序并入 `image` 快照（越权 / 已删 / 不存在静默跳过，同图去重），`oss_ids` 反映合并后快照；无占位符时 `image` 列不写回。其余快照字段（选题 / 配置 / 信源）不变。

### 12.6 隔离与失败

- 跨租户读取、保存均失败（`40400`），不泄露资源存在性。
- 不存在模拟成功、伪文章或静默降级（BR-027）。
- 测试使用 SQLite；无 OSS / LLM / 向量真实调用。

## 13. 后续边界

本主题只交付上述 4 个查询 / 编辑接口。发布配置候选、文章创建、删除、DOCX 导出、优化分析执行与文章生成分发均为独立后续主题，须复用本主题的 Schema、隔离、错误码与 §2.2 操作可用性口径，不得新建平行结构或返回模拟结果。

后续删除接口：任意未软删文章状态均可删除（含 `pending` / `generating` / `failed` / `completed`）；删除语义见创作闭环 API SPEC（仅 DB 软删，不删 OSS）。原草案 DOCX 导出接口在创作闭环主题中已废弃，本主题不再要求后续导出专项按原 DOCX 口径交付。

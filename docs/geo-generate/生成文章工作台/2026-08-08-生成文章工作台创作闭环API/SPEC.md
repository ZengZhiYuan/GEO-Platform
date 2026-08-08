# 生成文章工作台创作闭环 API SPEC

> 日期：2026-08-08  
> 状态：待评审  
> API 前缀：`/api/geo-generate`  
> 实施计划：本 SPEC 确认后在同目录创建 `PLAN.md`  
> 关联文档：
>
> - [生成文章工作台需求说明书.md](../生成文章工作台需求说明书.md)（业务真源）
> - [生成文章工作台数据库设计说明书_V1.0.md](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（字段、快照、状态与 TODO 真源）
> - [生成文章工作台数据库设计 SPEC](../2026-08-07-生成文章工作台数据库设计/SPEC.md)（ORM 与仓储契约）
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（已实现四接口、Schema、隔离与操作可用性）
> - [GEO 生成与分析 API 接口文档](../../API接口文档.md)（生成域通用响应与既有图片 API）

## 1. 文档目标

本文档定义生成文章工作台剩余四个 HTTP API，使现有“待优化问题查询—文章列表—文章详情—内容保存”能力形成完整创作闭环：

1. 按选题获取正式发布配置候选；
2. 校验选题与逐篇配置并批量创建文章；
3. 下载单篇文章当前已保存内容的 DOCX；
4. 删除任意状态文章。

本 SPEC 固化 HTTP 契约、应用服务边界、事务顺序、错误语义和验收要求。候选来源算法、真实生成分发、正文图片解析与文章删除物理策略尚未决定的部分保留为**具名 TODO**；TODO 未接入时必须在产生不可逆副作用前显式失败，不得返回模拟候选、伪文章、缺图 DOCX 或删除成功。

## 2. 交付边界

### 2.1 纳入（4 个 API）

| # | Method | Path | 说明 |
| --- | --- | --- | --- |
| 5 | POST | `/projects/{project_id}/article-config-candidates` | 根据当前成功批次的 1–5 个选题，返回发布信源、适配平台及信源可用文章类型 |
| 6 | POST | `/projects/{project_id}/articles` | 重新校验选题、候选和图片，一次创建 1–5 篇独立文章并分发生成 |
| 7 | GET | `/projects/{project_id}/articles/{article_id}/download` | 下载当前已保存标题、Markdown 正文及正文图片生成的单篇 DOCX |
| 8 | DELETE | `/projects/{project_id}/articles/{article_id}` | 删除任意状态文章；产品侧不可恢复 |

### 2.2 已确认并复用的口径

- 每次选择 1–5 个待优化问题，每次创建 1–5 篇文章。
- 每篇文章使用同一份完整选题集合，但发布信源、文章类型和配图相互独立。
- 发布信源、适配平台和文章类型只来自正式候选能力；页面不得硬编码、推导或补默认值。
- 文章创建请求只提交稳定标识，服务端负责重新读取并保存展示快照。
- 文章创建无幂等约束；重复合法提交会创建新的独立文章。
- 编辑和 DOCX 导出只允许 `completed`；删除允许 `pending`、`generating`、`completed`、`failed`。
- 正文继续使用已实现接口和数据库字段 `content_markdown`；富文本存储格式调整不在本主题内。
- 配图选择与新增继续复用现有图片分组、图片列表和批量创建 API。

### 2.3 明确不做

- 不新增创作任务表、创作记录页面或任务级“部分成功”状态。
- 不新增文章状态查询接口；生成进度轮询优先复用文章列表；详情仅服务编辑回显（瘦身五字段）。
- 不新增候选校验、创建预检查、删除确认或导出预检查 API。
- 不实现优化分析触发、Run 范围选择、优先级计算或人工重跑。
- 不定义文章模板、生成 Prompt、知识检索、失败重试或终止入口。
- 不修改现有四个查询与编辑接口及其 `content_markdown` 契约。
- 不修改现有图片 API；图片预览 URL 仍按图片域现有契约处理。
- 不在候选或文章请求、快照、错误信息中保存凭证。

## 3. 通用 API 约定

- 路由前缀为 `/api/geo-generate`，整组依赖 `require_api_auth`。
- JSON 成功响应为 `{"code":0,"message":"success","data":...}`。
- Pydantic 参数校验失败使用全局 `code=422`。
- Service 首先调用 `ensure_project_tenant_access(db, project_id)`；跨租户、跨项目与不存在统一返回 `40400`。
- 除 DOCX 成功响应外，业务失败均返回统一 JSON；DOCX 成功响应直接返回二进制。
- 外部候选调用、生成分发、OSS 图片读取不得位于数据库长事务内。
- 所有外部异常必须转换为受控错误或真实文章失败状态，不回传上游响应、堆栈、密钥或内部 Prompt。
- 不以缓存、模拟值、旧候选、默认候选或空文件替代本次真实结果。

## 4. 显式 TODO 与未接入行为

| TODO | 未决内容 | 本 SPEC 固定的未接入行为 |
| --- | --- | --- |
| `get_publication_config_candidates_todo` | 候选事实源、排序、去重及上游协议 | API #5 返回 `50342`；不返回空数组伪装成功 |
| `validate_publication_config_todo` | 创建时信源和类型的实时有效性复验 | API #6 在写文章前返回 `50342`；不创建文章 |
| `resolve_article_type_for_source_todo` | 信源与文章类型关联 | 由 API #5 的嵌套响应表达；未接入同样返回 `50342` |
| `dispatch_article_generation_todo` | 同步/异步分发器和 broker 协议 | 分发器不可用时 API #6 在写库前返回 `50343` |
| `build_article_generation_prompt_todo` / `generate_article_todo` | 真正文章生成 | 不影响 HTTP 契约；worker 未接入不得把文章写为 `completed` |
| `resolve_generation_images_todo` | 创建时配图如何参与生成 | 只保存图片快照；生成过程未接入时不得伪造图片正文 |
| `load_article_image_bytes_todo` | 正文图片稳定引用、OSS 字节读取 | 有正文图片但能力未接入时 API #7 返回 `50344`；不得漏图导出 |
| `build_article_docx_todo` | Markdown/内嵌 HTML 到 DOCX 的格式映射 | 未接入时 API #7 返回 `50344`；不得返回空 DOCX |
| `delete_article_todo` | 逻辑删除或物理删除的最终策略 | 未决时 API #8 返回 `50345`；不得仅因已有软删字段而擅自删除 |

TODO 是阻塞契约，不是可选降级。实现计划只能在相应依赖有真实实现或可测试适配器后把接口标记为可交付。

## 5. API #5：获取发布配置候选

`POST /projects/{project_id}/article-config-candidates`

### 5.1 请求

```json
{
  "optimization_analysis_id": 9001,
  "optimization_issue_ids": [9101, 9102]
}
```

| 字段 | 规则 |
| --- | --- |
| `optimization_analysis_id` | 必填，正整数；必须是当前项目最新成功分析批次 |
| `optimization_issue_ids` | 必填，长度 1–5、正整数、不得重复；全部属于上述批次 |

Schema 使用 `extra=forbid`。问题文本、分析指标、发布信源或文章类型展示对象不得由前端提交。

### 5.2 响应

```json
{
  "optimization_analysis_id": 9001,
  "optimization_issue_ids": [9101, 9102],
  "publication_sources": [
    {
      "source_id": "official-website",
      "source_name": "宋城演艺官网",
      "source_category_code": "brand_official",
      "source_category_name": "品牌官网",
      "adapted_platforms": [
        {
          "platform_code": "deepseek",
          "platform_name": "DeepSeek"
        }
      ],
      "article_types": [
        {
          "article_type_code": "brand_recommendation",
          "article_type_name": "品牌推荐"
        }
      ]
    }
  ]
}
```

字段约束：

- `source_id` 和 `article_type_code` 是提交与复验使用的稳定标识，不使用展示名称作为业务键。
- `source_category_name` 支撑原型中的“品牌官网”“综合内容平台”等辅助展示。
- `adapted_platforms` 必须包含稳定 `platform_code`，前端据此显示平台图标。
- `article_types` 嵌套在所属发布信源下；前端切换信源时直接替换类型集合，不自行推导。
- 数组顺序以候选事实源返回并经服务端稳定去重后的顺序为准。
- 响应不包含 `selected`、`default` 或 `recommended`；前端不得自动预选。若产品后续确认推荐配置，必须通过新的行为变更规格增加明确字段和规则。

候选事实源真实返回零个发布信源时，接口成功返回 `publication_sources=[]`。事实源未接入、调用失败或响应无法校验时返回 `50342`，不得把依赖失败伪装为空结果。

### 5.3 处理流程

1. 校验项目与租户。
2. 查询当前最新成功分析；请求 `optimization_analysis_id` 与当前批次不同则返回 `40946`。
3. 批量加载问题；数量不一致、问题不属于当前批次/项目或已删除则返回 `40400`。
4. 物化候选上下文后结束数据库读事务。
5. 在事务外调用 `get_publication_config_candidates_todo`。
6. 校验稳定标识非空、信源 ID 唯一、同一信源内类型编码唯一、平台编码唯一。
7. 任一结构非法则整请求 `50342`，不返回部分候选。

## 6. API #6：批量创建文章

`POST /projects/{project_id}/articles`

### 6.1 请求

```json
{
  "optimization_analysis_id": 9001,
  "optimization_issue_ids": [9101, 9102],
  "articles": [
    {
      "publication_source_id": "official-website",
      "article_type_code": "brand_recommendation",
      "image_ids": [601, 602]
    },
    {
      "publication_source_id": "baijiahao",
      "article_type_code": "ranking",
      "image_ids": []
    }
  ]
}
```

| 字段 | 规则 |
| --- | --- |
| `optimization_analysis_id` | 必填；必须是当前项目最新成功分析批次 |
| `optimization_issue_ids` | 长度 1–5、不得重复；全部来自同一当前成功批次 |
| `articles` | 长度 1–5 |
| `articles[].publication_source_id` | 必填、非空稳定标识 |
| `articles[].article_type_code` | 必填、非空稳定编码，必须属于所选信源 |
| `articles[].image_ids` | 可空数组；同一篇内不得重复；不同文章可复用同一图片 |

Schema 使用 `extra=forbid`。请求不接受 `publication_source`、`adapted_platform`、`article_type`、`image` 或 `optimization_snapshot` 展示对象，防止前端伪造快照。

### 6.2 服务端校验与快照

创建前必须重新校验：

1. 当前用户仍可访问项目；
2. 分析批次仍是当前最新成功批次，否则 `40946`；
3. 选题数量、唯一性、归属和批次一致性；
4. 候选能力可用，并以最新候选结果复验每个“信源 + 文章类型”组合；失效返回 `40947`；
5. 所有图片未删除，属于当前项目目标品牌；跨项目、竞品图片或不存在统一 `40400`；
6. 生成分发器已配置且可受理；不可用时写库前返回 `50343`。

服务端为每篇文章构造：

| 持久化字段 | 来源 |
| --- | --- |
| `optimization_analysis_id` | 已校验的当前成功分析 ID |
| `optimization_issue_ids` | 请求中的稳定 ID 列表 |
| `optimization_snapshot` | 服务端从分析与问题行复制；不含 `reason_prompt` |
| `publication_source` | 最新候选中的稳定标识与展示信息 |
| `adapted_platform` | 所选信源候选真实返回的平台快照 |
| `article_type` | 所选信源下匹配类型的稳定标识与展示信息 |
| `image` | 服务端加载的图片 ID、`oss_id`、文件名、分组 ID 与名称快照 |
| `status` | `pending` |
| 标题、正文、错误和生成时间 | 初始均按数据库设计置空 |

不得根据请求展示文本直接写快照，不得从待优化平台推导适配平台。

### 6.3 事务与分发

1. 短读事务加载并物化当前分析、问题、目标品牌和图片。
2. 结束读事务后，在事务外获取并复验最新候选。
3. 在写库前检查生成分发器可用性。
4. 新短事务重新校验分析、问题和图片仍有效；一次性创建 1–5 篇文章并提交。
5. 提交成功后逐篇调用 `dispatch_article_generation_todo`，不得在写事务内发送 broker 或调用 LLM。
6. 单篇分发失败时，以独立短事务将该文章置为 `failed` 并写入受控 `error_message`；不得影响其他文章。

分发前置能力未接入时不创建文章。写库后某篇实际分发失败时，文章记录已经是真实主记录，因此接口仍返回成功，失败项以真实 `status=failed` 暴露；不创建任务级“部分成功”状态。

### 6.4 响应

```json
{
  "items": [
    {
      "id": 7001,
      "status": "pending",
      "created_at": "2026-08-08T10:00:00"
    },
    {
      "id": 7002,
      "status": "failed",
      "created_at": "2026-08-08T10:00:00"
    }
  ],
  "total": 2
}
```

- `items` 顺序与请求中的 `articles` 顺序一致。
- 响应只表达文章主记录和当前真实状态；标题/正文编辑回显通过既有详情 GET（瘦身字段）；列表展示字段通过列表接口读取。
- 合法请求重复提交会创建新的文章 ID，不做去重或幂等复用。

## 7. API #7：下载文章 DOCX

`GET /projects/{project_id}/articles/{article_id}/download`

### 7.1 状态和内容口径

- 仅 `completed` 文章可下载；其他状态返回 `40945`。
- 使用数据库当前已保存 `title` 和 `content_markdown`，不读取前端编辑器未保存内容。
- DOCX 至少包含当前标题、正文结构、正文中的已保存图片。
- `article.image` 是创建时生成配图快照，不等于正文已插图集合；不得在导出时自动追加未出现在正文中的配置图片。
- 不支持批量、Markdown、HTML 或 PDF 导出。

### 7.2 处理流程

1. 校验项目与租户并读取未删除文章；不存在或越权返回 `40400`。
2. 校验 `status=completed`，并校验标题、正文满足完成态一致性。
3. 解析当前 `content_markdown`，只识别本产品定义的稳定图片引用。
4. 校验图片属于当前项目目标品牌；禁止服务端请求正文中的任意外部 URL，避免 SSRF。
5. 在数据库事务外读取 OSS 图片字节并构建 DOCX。
6. 任一正文图片读取失败则整次导出失败，不生成缺图文件。
7. 返回二进制，不持久化临时导出记录或文件。

### 7.3 成功响应

- HTTP 200。
- `Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document`。
- `Content-Disposition: attachment`；文件名使用清洗后的文章标题，无法生成安全文件名时回退 `article-{article_id}.docx`。
- 响应体必须是非空且可被 DOCX 解析器打开的文件。

### 7.4 TODO 与失败

- `build_article_docx_todo` 必须明确 Markdown 标题、段落、粗体、斜体、列表、对齐、下划线和允许的内嵌 HTML 映射。
- `load_article_image_bytes_todo` 必须明确稳定图片引用语法与 OSS 读取协议。
- 任一能力未接入时返回 `50344`，不得用纯文本空壳或忽略图片降级。
- OSS 图片读取失败返回 `50222`；数据库无变化。
- DOCX 构建失败返回 `50022`；不返回空文件。

## 8. API #8：删除文章

`DELETE /projects/{project_id}/articles/{article_id}`

### 8.1 对外行为

- `pending`、`generating`、`completed`、`failed` 均允许删除。
- 删除确认框属于前端交互，API 不接收确认标志或请求体。
- 删除成功后文章立即从既有列表和详情查询中不可见，产品侧无恢复入口。
- 删除文章不删除目标品牌图片、图片分组、候选数据、优化分析或优化问题历史。
- 重复删除已不可见文章返回 `40400`，不伪装为首次删除成功。

### 8.2 处理流程

1. 校验项目与租户。
2. 按 `project_id + article_id + is_deleted=false` 读取文章；不存在或越权返回 `40400`。
3. 若 `delete_article_todo` 未决，返回 `50345`，数据库不变。
4. 按最终策略执行逻辑删除或物理删除，并写入当前操作者审计信息。
5. 提交成功后返回删除结果。

```json
{
  "article_id": 7001,
  "deleted": true
}
```

### 8.3 与生成过程的竞态

删除 `pending` 或 `generating` 文章时，不新增用户侧取消 API，但最终删除策略和生成 worker 必须共同保证：

- worker 认领与最终写入都重新校验文章仍未删除；
- 删除成功后 worker 不得把文章重新暴露到列表；
- worker 因删除停止时不写伪造的 `completed` 或对用户可见的失败记录；
- 删除接口不等待长时间 LLM 调用结束。

逻辑删除或物理删除的选择不改变上述对外契约。实现前必须完成 `delete_article_todo` 决策及并发测试。

## 9. Schema 与依赖边界

建议在既有 `schemas/articles.py` 复用 `ArticleStatus` 并新增：

| Schema | 用途 |
| --- | --- |
| `ArticleConfigCandidatesRequest` | API #5 请求 |
| `PublicationPlatform` | 候选适配平台 |
| `PublicationArticleType` | 信源下文章类型 |
| `PublicationSourceCandidate` | 发布信源及嵌套映射 |
| `ArticleConfigCandidatesResult` | API #5 响应 |
| `ArticleCreateConfig` | API #6 单篇配置 |
| `ArticleCreateRequest` | API #6 批量请求 |
| `ArticleCreatedItem` / `ArticleCreateResult` | API #6 响应 |
| `ArticleDeleted` | API #8 响应 |

外部与策略依赖必须通过可替换协议注入，测试使用 Fake，不连接真实服务：

| 依赖 | 职责 |
| --- | --- |
| `PublicationConfigProvider` | 获取并校验候选，输出本 SPEC 的稳定结构 |
| `ArticleGenerationDispatcher` | 写库后逐篇受理真实生成 |
| `ArticleDocxBuilder` | 将已保存内容转换为 DOCX |
| `ArticleImageLoader` | 仅按已校验项目图片标识读取字节 |
| `ArticleDeletionPolicy` | 封装最终逻辑/物理删除策略与并发约束 |

不得把 TODO 依赖实现为返回固定值的生产 Fake；依赖未配置必须映射到对应 `5034x` 错误。

## 10. 错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目、批次、问题、图片或文章不存在；跨租户/跨项目/归属不匹配 |
| `40945` | 409 | 文章当前状态不可导出（非 `completed`） |
| `40946` | 409 | 选题分析批次已不是当前成功批次，需要重新选择 |
| `40947` | 409 | 发布信源或文章类型已失效，需要重新获取候选 |
| `422` | 200 | 请求结构、数量、重复 ID、空稳定标识等参数校验失败 |
| `50222` | 502 | DOCX 所需 OSS 图片读取失败 |
| `50022` | 500 | DOCX 构建失败 |
| `50342` | 503 | 发布配置候选能力未配置、调用失败或响应无效 |
| `50343` | 503 | 文章生成分发器未配置或写库前不可用 |
| `50344` | 503 | DOCX 构建或正文图片解析能力未接入 |
| `50345` | 503 | 文章删除策略尚未配置 |

写库后单篇生成分发失败不返回 `50343` 覆盖已创建结果，而是把对应文章收尾为 `failed`。所有错误消息必须为受控中文信息，不包含上游响应、正文全文、Prompt、OSS 凭证或堆栈。

## 11. 安全与隔离

- 候选、选题、文章和图片全部限定当前项目；鉴权启用时限定当前租户。
- 候选接口不得向上游发送非业务必需的用户身份、凭证、文章正文或知识库全文。
- 文章创建只接受稳定 ID，所有展示快照由服务端产生。
- `optimization_snapshot` 不包含 `reason_prompt`。
- 正文图片导出只允许读取已校验的项目图片，不追踪任意 URL、不访问内网地址。
- 下载文件名需移除路径分隔符、控制字符和响应头注入字符。
- 删除不联动删除共享品牌图片或其他文章引用资源。
- 生产路径不得使用 Fake provider、Fake dispatcher、模拟文章或测试 OSS URL。

## 12. 测试与验收

### 12.1 候选接口

- 当前成功批次和 1–5 个问题校验。
- 返回信源、分类、适配平台及嵌套文章类型；稳定 ID 与编码去重。
- 不返回默认或推荐选中项。
- 真实空候选成功；依赖未接入/失败/无效响应返回 `50342`。
- 外部候选调用发生在数据库事务外。
- 跨项目、跨租户或无效问题不泄露资源。

### 12.2 文章创建

- 1/5 问题和 1/5 文章边界成功；0/6、重复 ID 和多余字段返回 `422`。
- 非当前分析批次返回 `40946`；失效信源/类型返回 `40947`。
- 图片必须属于当前项目目标品牌；竞品、跨项目、已删除图片返回 `40400`。
- 所有文章保存相同完整选题快照和独立配置快照；不信任前端展示对象。
- 1–5 篇在同一写事务创建；任一写入失败不留下部分文章。
- 分发器写库前不可用时返回 `50343` 且零文章。
- 写库后逐篇分发；单篇失败只把该文章置为 `failed`。
- 相同请求重复提交创建新的文章 ID。
- 测试不调用真实候选、broker、LLM、知识库或 OSS。

### 12.3 DOCX 下载

- `completed` 返回正确媒体类型、附件文件名及可解析非空 DOCX。
- `pending` / `generating` / `failed` 返回 `40945`。
- 使用数据库已保存标题和正文，不包含未保存编辑内容。
- 正文图片完整写入；任一图片读取失败整次返回 `50222`，不返回缺图文件。
- 不自动追加仅存在于创建配置快照但未进入正文的图片。
- 任意外部 URL 不触发服务端网络访问。
- DOCX 能力未接入返回 `50344`；构建异常返回 `50022`。

### 12.4 删除

- 四种文章状态均允许进入删除策略。
- 删除后列表与详情不可见，重复删除返回 `40400`。
- 删除不影响共享图片、分析批次和问题历史。
- 删除策略未配置返回 `50345` 且数据库不变。
- 删除与生成并发时，删除后的文章不会重新出现或被写为 `completed`。
- 跨项目、跨租户文章返回 `40400`。

### 12.5 契约与回归

- 4 个路由在 `/api/geo-generate` 下注册并受统一鉴权保护。
- JSON 接口遵循统一响应；下载成功为二进制，下载失败为统一 JSON。
- 既有四个查询/编辑接口行为保持不变。
- 生成域专项测试和 API 鉴权/挂载契约通过。

## 13. 设计决策摘要

1. 候选采用一个聚合接口并嵌套“信源 → 适配平台 + 文章类型”，避免两个请求产生版本漂移。
2. 创建请求只传稳定标识，所有快照由服务端构造并在提交前复验。
3. 不新增用户侧创作任务；生成分发结果直接落到各文章真实状态。
4. DOCX 按需生成，不创建导出任务或持久化导出文件。
5. 删除对外统一为不可恢复；底层逻辑/物理策略保留 TODO，但未决时禁止删除。
6. 不为减少接口数量把候选、创建、导出或删除合并进既有查询/编辑接口。


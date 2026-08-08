# 生成文章工作台创作闭环 API SPEC

> 日期：2026-08-08  
> 状态：待确认（已按评审决议修订：骨架两接口 + 软删实装；DOCX 废弃）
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

本文档定义生成文章工作台创作闭环剩余 HTTP 能力的本期交付：

1. **发布配置候选**接口：先落 API 骨架（鉴权、租户/项目隔离、请求/响应 Schema），业务逻辑为具名 TODO，后续填充；
2. **批量生成文章**接口：路径定为 `POST .../generate-articles`，同样先落骨架，写库与分发逻辑为具名 TODO；
3. **文章删除**接口：实装**仅数据库软删除**（不删 OSS；文章内容不进 OSS）；
4. **DOCX 下载**：本期明确**废弃**，不注册路由、不实现。

本 SPEC 固化 HTTP 契约、应用服务边界、错误语义和验收要求。候选事实源与真实生成分发未接入时，必须在产生不可逆副作用前显式失败，不得返回模拟候选或伪文章。

## 2. 交付边界

### 2.1 纳入

| # | Method | Path | 本期行为 |
| --- | --- | --- | --- |
| 5 | POST | `/projects/{project_id}/article-config-candidates` | API 骨架；业务逻辑 `get_publication_config_candidates_todo` 未接入 → `50342` |
| 6 | POST | `/projects/{project_id}/generate-articles` | API 骨架（原草案 `/articles` 创建路径改名）；业务逻辑未接入 → `50343`，零文章 |
| 8 | DELETE | `/projects/{project_id}/articles/{article_id}` | 实装软删；任意未软删状态可删；不调用 OSS |

### 2.2 明确不做 / 废弃

| 项 | 说明 |
| --- | --- |
| DOCX 下载 | 原草案 `GET .../articles/{article_id}/download` **废弃**；不注册、不实现、不保留 TODO 阻塞码 `50344` / `50222` / `50022` |
| 候选 / 生成真实逻辑 | 本主题只接骨架与失败契约；完整校验、快照构造、写库、分发另开填充或后续修订 |
| 物理删除 / OSS 联动 | 文章不进 OSS；删除不删品牌图片或其他 OSS 对象 |
| 优化分析触发、Run 范围、优先级 | 见优化分析执行主题 |
| 修改既有四查询/编辑接口 | 列表/详情/保存契约不变；删除后既有列表与详情因 `is_deleted` 过滤自然不可见 |

### 2.3 已确认口径

- 每次选题 1–5、每次创建配置 1–5 篇的 Schema 边界在骨架中保留（Pydantic 校验仍生效）。
- 创建请求只接受稳定标识字段；展示快照对象禁止由前端提交（`extra=forbid`）。
- 文章创建无幂等约束（真实逻辑接入后仍适用）；骨架阶段不写库。
- 编辑仅 `completed`（既有 PUT）；删除允许 `pending` / `generating` / `completed` / `failed`。
- `delete_article_todo` 在本主题**已决议**：数据库软删除，无 OSS 步骤（勾销「逻辑或物理未决」）。

## 3. 通用 API 约定

- 路由前缀 `/api/geo-generate`；整组依赖 `require_api_auth`。
- JSON 成功响应 `{"code":0,"message":"success","data":...}`。
- Pydantic 参数校验失败使用全局 `code=422`（HTTP 200）。
- Service 首先调用 `ensure_project_tenant_access(db, project_id)`；跨租户、跨项目与不存在统一 `40400`。
- **与既有查询主题一致**：service 不向仓储额外传 `tenant_id`；隔离以 service 层项目归属校验 + 仓储 `project_id` 过滤为准。
- 外部候选调用、生成分发不得位于数据库长事务内（真实逻辑接入后仍适用；骨架阶段无外部调用）。
- 所有错误消息为受控中文；不回传上游响应、堆栈、密钥或内部 Prompt。
- 生产路径不得使用返回固定成功值的 Fake 伪装候选或伪文章。

## 4. 显式 TODO 与未接入行为

| TODO | 未决内容 | 本 SPEC 固定的未接入行为 |
| --- | --- | --- |
| `get_publication_config_candidates_todo` | 候选事实源、排序、去重及上游协议 | API #5 在 Schema/隔离通过后返回 `50342`；不返回空数组伪装成功 |
| `validate_publication_config_todo` | 创建时信源和类型的实时有效性复验 | 属 API #6 真实逻辑一部分；骨架未接入时整请求 `50343` |
| `resolve_article_type_for_source_todo` | 信源与文章类型关联 | 由 API #5 嵌套响应表达；未接入同 `50342` |
| `dispatch_article_generation_todo` | 同步/异步分发器和 broker 协议 | 属 API #6 真实逻辑；骨架未接入时 `50343`，不写库 |
| `build_article_generation_prompt_todo` / `generate_article_todo` | 真正文章生成 | 不影响本主题 HTTP 骨架；worker 未接入不得把文章写为 `completed` |
| `resolve_generation_images_todo` | 创建时配图如何参与生成 | 真实逻辑接入时再定；骨架不写库 |

已决议、不再作为阻塞 TODO：

| 原 TODO | 决议 |
| --- | --- |
| `delete_article_todo` | 软删文章行；`stamp_updated_by` + `soft_delete_article`；不删 OSS |
| DOCX 相关（`load_article_image_bytes_todo` / `build_article_docx_todo`） | 本期废弃下载能力，不实现 |

## 5. API #5：获取发布配置候选（骨架）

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
| `optimization_analysis_id` | 必填，正整数 |
| `optimization_issue_ids` | 必填，长度 1–5、正整数、不得重复 |

Schema 使用 `extra=forbid`。问题文本、发布信源或文章类型展示对象不得由前端提交。

### 5.2 目标响应结构（真实逻辑接入后）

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

字段约束（接入后生效，骨架 Schema 可先定义出站模型）：

- `source_id` / `article_type_code` 为稳定业务键；不以展示名为键。
- `article_types` 嵌套在所属信源下；响应不含 `selected` / `default` / `recommended`。
- 事实源真实返回零信源时允许 `publication_sources=[]`；**依赖未接入或调用失败不得伪装为空成功**。

### 5.3 本期处理流程（骨架）

1. 校验项目与租户（`ensure_project_tenant_access`）。
2. 校验请求 Schema（数量、重复、`extra=forbid`）。
3. 调用业务入口；`get_publication_config_candidates_todo` 未接入 → 返回 `50342`，数据库无写入。

> 真实逻辑填充时应在事务外取候选，并校验：当前最新成功批次、问题归属、稳定标识唯一性等（原完整流程保留为后续实现清单，不在本期强制编码）。

## 6. API #6：批量生成文章（骨架）

`POST /projects/{project_id}/generate-articles`

> 路径相对原草案 `POST .../articles` **已改名**，避免与文章列表 `GET .../articles` 在「创建语义」上混淆；列表/详情/保存/删除仍使用 `/articles` 资源路径。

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
| `optimization_analysis_id` | 必填，正整数 |
| `optimization_issue_ids` | 长度 1–5、不得重复 |
| `articles` | 长度 1–5 |
| `articles[].publication_source_id` | 必填、非空稳定标识 |
| `articles[].article_type_code` | 必填、非空稳定编码 |
| `articles[].image_ids` | 可空数组；同一篇内不得重复 |

Schema 使用 `extra=forbid`。不接受展示快照对象入参。

### 6.2 目标成功响应（真实逻辑接入后）

```json
{
  "items": [
    {
      "id": 7001,
      "status": "pending",
      "created_at": "2026-08-08T10:00:00"
    }
  ],
  "total": 1
}
```

### 6.3 本期处理流程（骨架）

1. 校验项目与租户。
2. 校验请求 Schema。
3. 业务未接入（校验/快照/写库/分发）→ 返回 `50343`，**零文章写入**。

真实逻辑接入后必须遵守（实现清单，本期不编码）：

- 复验当前最新成功批次、选题归属、候选有效性、图片属目标品牌；
- 服务端构造快照（含 `target_brand_id` 等必填字段）；`optimization_snapshot` 不含 `reason_prompt`；
- 短写事务一次性创建 1–5 篇；外部候选与分发在事务外；
- 写库后逐篇分发；单篇分发失败将该篇置 `failed`，不回滚其他篇；写库前分发器不可用仍用 `50343` 且零文章。

## 7. API #7：DOCX 下载（废弃）

原草案：

`GET /projects/{project_id}/articles/{article_id}/download`

**本期废弃。** 不注册路由；不实现 builder / 图片字节加载；不占用错误码段。若产品后续恢复导出，须新开 SPEC 并更新本主题状态。

## 8. API #8：删除文章（软删实装）

`DELETE /projects/{project_id}/articles/{article_id}`

### 8.1 对外行为

- `pending` / `generating` / `completed` / `failed` 均允许删除。
- 无请求体；确认框属前端交互。
- 成功后文章立即从既有列表与详情查询中不可见（仓储默认 `is_deleted=false`）。
- **仅软删除文章行**；不删除 OSS；不删除目标品牌图片、图片分组、优化分析或优化问题。
- 重复删除已不可见文章 → `40400`。

### 8.2 处理流程

对齐知识库删除接口的「校验 → 审计戳 → 软删 → commit」节奏，**省略 OSS 步骤**：

1. `ensure_project_tenant_access(db, project_id)`。
2. `articles.get_by_id(db, article_id, project_id=project_id)`；`None` → `40400`。
3. `stamp_updated_by(article)`。
4. `articles.soft_delete_article(db, article)`。
5. `db.commit()`。
6. 返回：

```json
{
  "article_id": 7001,
  "deleted": true
}
```

### 8.3 与生成过程的竞态

删除 `pending` / `generating` 时不新增取消 API。生成 worker（后续主题）必须：

- 认领与最终写入前重新校验文章未软删；
- 删除后不得把文章重新暴露或写为用户可见的 `completed`；
- 删除接口不等待 LLM 结束。

本主题删除实现本身只保证软删提交后查询不可见。

## 9. Schema 与落点

建议扩展既有 `schemas/articles.py`，复用 `ArticleStatus`，新增：

| Schema | 用途 |
| --- | --- |
| `ArticleConfigCandidatesRequest` | API #5 请求 |
| `PublicationPlatform` / `PublicationArticleType` / `PublicationSourceCandidate` | 候选出站嵌套（骨架可先定义） |
| `ArticleConfigCandidatesResult` | API #5 出站模型 |
| `ArticleCreateConfig` / `ArticleCreateRequest` | API #6 请求 |
| `ArticleCreatedItem` / `ArticleCreateResult` | API #6 出站模型 |
| `ArticleDeleted` | API #8 响应 |

路由建议：

- 候选与生成骨架：可置于 `api/articles.py` 或新建 `api/article_generation.py`，在 `api/__init__.py` 注册；
- 删除：与既有文章路由同模块，保持 `/articles/{article_id}` 资源一致性。

Service：

- 骨架函数可立即返回受控业务错误（或调用未配置的 provider 协议）；
- `delete_article`：短事务软删，无 OSS / LLM。

## 10. 错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目或文章不存在；跨租户/跨项目 |
| `422` | 200 | 请求结构、数量、重复 ID、空稳定标识等参数校验失败 |
| `50342` | 503 | 发布配置候选能力未接入 / 调用失败 / 响应无效 |
| `50343` | 503 | 文章生成创建能力未接入，或（接入后）写库前分发器不可用 |

本期不使用：`40945`（导出状态）、`50344` / `50222` / `50022`（DOCX）、`50345`（删除策略未决——已决议软删）。

骨架阶段 #5/#6 在隔离与 Schema 通过后固定返回上表 `50342` / `50343`。真实逻辑接入后可叠加 `40946`（批次非当前成功）、`40947`（信源/类型失效）等，届时修订本表。

## 11. 安全与隔离

- 候选、选题、文章全部限定当前项目；鉴权启用时经 `ensure_project_tenant_access` 限定租户。
- 创建骨架与未来真实逻辑均不得在请求中接受展示快照伪造。
- `optimization_snapshot`（接入后）不含 `reason_prompt`。
- 删除不联动共享品牌图片或其他文章资源，不调用 OSS。
- 生产路径不得用 Fake provider 返回伪造成功候选或伪文章。

## 12. 测试与验收

### 12.1 候选骨架（#5）

- 非法 Schema（0/6 个 issue、重复 ID、多余字段）→ `422`。
- 跨租户/跨项目 → `40400`。
- 合法请求 → `50342`，数据库无副作用。

### 12.2 生成骨架（#6）

- 路径为 `/generate-articles`（不是 `POST /articles`）。
- 非法 Schema → `422`；跨租户/项目 → `40400`。
- 合法请求 → `50343`，文章表零新增。

### 12.3 删除（#8）

- 四种文章状态均可软删成功；响应 `deleted=true`。
- 删除后列表与详情不可见；重复删除 → `40400`。
- 不调用 OSS 客户端（测试可断言无 delete 调用）。
- 跨项目/跨租户 → `40400`。
- 不影响共享图片行与分析/问题历史。

### 12.4 废弃与回归

- OpenAPI / 路由注册中**不出现** download。
- 既有四个查询/编辑接口行为不变。
- 生成域专项测试与 API 鉴权/挂载契约通过。

## 13. 设计决策摘要

1. 候选与生成先交骨架，用 `50342` / `50343` 阻塞伪造成功，便于后续填充真实逻辑而不改路由。
2. 创建路径改为 `/generate-articles`，与 `GET/PUT/DELETE /articles...` 读写资源分离。
3. DOCX 下载本期废弃，降低未决导出依赖。
4. 删除已决议为软删且无 OSS，关闭 `delete_article_todo` / `50345` 争议。
5. 不为骨架伪造部分成功或空候选成功。

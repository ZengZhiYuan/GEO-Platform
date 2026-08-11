# 生成文章工作台创作闭环 API SPEC

> 日期：2026-08-08  
> 状态：已演进（骨架两接口 + 软删实装；DOCX 废弃；#5 / #6 已由后续 2026-08-10 主题填充）
> API 前缀：`/api/geo-generate`  
> 实施计划：本 SPEC 确认后在同目录创建 `PLAN.md`  
> 关联文档：
>
> - [生成文章工作台需求说明书.md](../生成文章工作台需求说明书.md)（业务真源）
> - [生成文章工作台数据库设计说明书_V1.0.md](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（字段、快照、状态与 TODO 真源）
> - [生成文章工作台数据库设计 SPEC](../2026-08-07-生成文章工作台数据库设计/SPEC.md)（ORM 与仓储契约）
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（已实现四接口、Schema、隔离与操作可用性）
> - [发布配置候选骨架接入 SPEC](../2026-08-10-发布配置候选骨架接入/SPEC.md)（API #5 真实投影行为真源）
> - [文章生成异步执行 SPEC](../2026-08-10-文章生成异步执行/SPEC.md)（API #6 真实创建与异步生成行为真源）
> - [GEO 生成与分析 API 接口文档](../../API接口文档.md)（生成域通用响应与既有图片 API）

## 1. 文档目标

本文档定义生成文章工作台创作闭环剩余 HTTP 能力的本期交付：

1. **发布配置候选**接口：路由与 Schema 由本主题落地；**真实只读投影**已由 [发布配置候选骨架接入](../2026-08-10-发布配置候选骨架接入/SPEC.md) 填充（不再恒返 `50342`）；
2. **批量生成文章**接口：路径定为 `POST .../generate-articles`；本主题曾先落 HTTP 骨架；**真实写库、分发与 Worker**已由 [文章生成异步执行](../2026-08-10-文章生成异步执行/SPEC.md) 填充；
3. **文章删除**接口：实装**仅数据库软删除**（不删 OSS；文章内容不进 OSS）；
4. **DOCX 下载**：本期明确**废弃**，不注册路由、不实现。

本 SPEC 固化 HTTP 契约、应用服务边界、错误语义和验收要求。历史骨架阶段要求：真实生成分发未接入时，必须在产生不可逆副作用前显式失败，不得返回伪文章。候选接口不得返回模拟/伪造候选。当前 #6 行为以异步执行主题为准。

## 2. 交付边界

### 2.1 纳入

| # | Method | Path | 本期行为 |
| --- | --- | --- | --- |
| 5 | POST | `/projects/{project_id}/article-config-candidates` | 真实投影骨架结果（见 [2026-08-10 主题 SPEC](../2026-08-10-发布配置候选骨架接入/SPEC.md)）；无可用骨架 run → `50346`；分析非成功 → `40946`；不再返回 `50342` |
| 6 | POST | `/projects/{project_id}/generate-articles` | **已由本主题后续填充**：见 [文章生成异步执行](../2026-08-10-文章生成异步执行/SPEC.md)。历史行为/已废止：本主题骨架阶段固定 `50343`（`文章生成创建能力未接入`）、零文章 |
| 8 | DELETE | `/projects/{project_id}/articles/{article_id}` | 实装软删；任意未软删状态可删；不调用 OSS |

### 2.2 明确不做 / 废弃

| 项 | 说明 |
| --- | --- |
| DOCX 下载 | 原草案 `GET .../articles/{article_id}/download` **废弃**；不注册、不实现、不保留 TODO 阻塞码 `50344` / `50222` / `50022` |
| 生成真实逻辑 | API #6 本主题只接骨架与失败契约；完整校验、快照构造、写库、分发已由 [文章生成异步执行](../2026-08-10-文章生成异步执行/SPEC.md) 填充。API #5 真实投影已另主题交付 |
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
| ~~`get_publication_config_candidates_todo`~~ | ~~候选事实源、排序、去重及上游协议~~ | **已勾销**：由 [2026-08-10-发布配置候选骨架接入](../2026-08-10-发布配置候选骨架接入/SPEC.md) 实装只读投影；不再返回 `50342` |
| ~~`validate_publication_config_todo`~~ | ~~创建时信源和类型的实时有效性复验~~ | **已勾销**：由 [文章生成异步执行](../2026-08-10-文章生成异步执行/SPEC.md) 创建前复验；失效 → `40947`。历史行为/已废止：骨架未接入时整请求 `50343` |
| ~~`resolve_article_type_for_source_todo`~~ | ~~信源与文章类型关联~~ | **已勾销**：同主题由 succeeded guides 嵌套在信源下表达 |
| ~~`dispatch_article_generation_todo`~~ | ~~同步/异步分发器和 broker 协议~~ | **已勾销**：异步 `article_generation` 队列投递；写库前 broker 不可用仍 `50343` 零写入。历史行为/已废止：骨架未接入时固定 `50343` 且不写库 |
| ~~`build_article_generation_prompt_todo` / `generate_article_todo`~~ | ~~真正文章生成~~ | **已勾销**：Worker 实时知识+骨架 Prompt 与 LLM 生成；见异步执行主题 |
| ~~`resolve_generation_images_todo`~~（创建侧） | ~~创建时配图归属与快照~~ | **已勾销（部分）**：创建复验图片并写入 `image` 快照；Worker 不读图片、不自动配图。仍未做：图片字节读取/导出排版 |

已决议、不再作为阻塞 TODO：

| 原 TODO | 决议 |
| --- | --- |
| `delete_article_todo` | 软删文章行；`stamp_updated_by` + `soft_delete_article`；不删 OSS |
| DOCX 相关（`load_article_image_bytes_todo` / `build_article_docx_todo`） | 本期废弃下载能力，不实现 |
| `get_publication_config_candidates_todo` / `resolve_article_type_for_source_todo` | 已由 [2026-08-10-发布配置候选骨架接入](../2026-08-10-发布配置候选骨架接入/SPEC.md) 勾销并实装 |

## 5. API #5：获取发布配置候选（真实投影）

`POST /projects/{project_id}/article-config-candidates`

> 行为真源见 [发布配置候选骨架接入 SPEC](../2026-08-10-发布配置候选骨架接入/SPEC.md)。本节保留路由与 Schema 边界；投影规则、过滤与错误语义以该主题为准。

### 5.1 请求

```json
{
  "optimization_analysis_id": 9001,
  "optimization_issue_ids": [9101, 9102]
}
```

| 字段 | 规则 |
| --- | --- |
| `optimization_analysis_id` | 必填，正整数；须为本项目未软删且 `status=succeeded` 的分析批次 |
| `optimization_issue_ids` | 必填，长度 1–5、正整数、不得重复；须全部属于该批次且未软删 |

Schema 使用 `extra=forbid`。问题文本、发布信源或文章类型展示对象不得由前端提交。

### 5.2 成功响应结构

```json
{
  "optimization_analysis_id": 9001,
  "optimization_issue_ids": [9101, 9102],
  "publication_sources": [
    {
      "source_id": "example.com",
      "source_name": "示例站",
      "source_category_code": "cited_web",
      "source_category_name": "被引网页信源",
      "adapted_platforms": [
        {
          "platform_code": "deepseek",
          "platform_name": "DeepSeek"
        }
      ],
      "article_types": [
        {
          "article_type_code": "form_howto",
          "article_type_name": "攻略类"
        }
      ]
    }
  ]
}
```

字段约束（详见 2026-08-10 主题）：

- `source_id` = `normalized_domain`；`article_type_code` 为稳定业务键；不以展示名为键。
- `source_category_code` / `source_category_name` 固定为 `cited_web` / `被引网页信源`。
- `article_types` 嵌套在所属信源下，仅 succeeded guides；响应不含 `selected` / `default` / `recommended`。
- 平台交集过滤后零信源时允许 `publication_sources=[]`（合法成功）；**无可用骨架 run 不得伪装为空成功**（应 `50346`）。

### 5.3 处理流程

1. 校验项目与租户（`ensure_project_tenant_access`）。
2. 校验请求 Schema（数量、重复、`extra=forbid`）。
3. 只读投影最新可用骨架分析 succeeded guides（规范步骤与错误码见 [2026-08-10 主题 §5.3 / §6](../2026-08-10-发布配置候选骨架接入/SPEC.md)）：分析非 `succeeded` → `40946`；无可用骨架 run → `50346`；过滤后可返回空信源列表。
4. 全程只读，数据库无写入；**不再**返回 `50342`。

## 6. API #6：批量生成文章

`POST /projects/{project_id}/generate-articles`

> 路径相对原草案 `POST .../articles` **已改名**，避免与文章列表 `GET .../articles` 在「创建语义」上混淆；列表/详情/保存/删除仍使用 `/articles` 资源路径。
>
> **当前行为真源：** [文章生成异步执行 SPEC](../2026-08-10-文章生成异步执行/SPEC.md)（已由本主题填充）。下列 Schema 仍有效；处理流程以该主题为准。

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

### 6.2 成功响应（`ArticleCreateResult`）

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

### 6.3 处理流程

**当前（已由异步执行主题填充）：** 创建前复验 → 短事务写 `pending` 与既有快照 → 逐篇投递 `article_generation` → Worker 实时读取知识与骨架生成。详见该主题 §4–§5。

**历史行为/已废止（本主题骨架阶段）：** 校验项目与 Schema 后固定返回 `50343`（`文章生成创建能力未接入`），**零文章写入**。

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
| `PublicationPlatformCandidate` / `PublicationArticleType` / `PublicationSourceCandidate` | 候选出站嵌套 |
| `ArticleConfigCandidatesResult` | API #5 出站模型 |
| `ArticleCreateConfig` / `ArticleCreateRequest` | API #6 请求 |
| `ArticleCreatedItem` / `ArticleCreateResult` | API #6 出站模型 |
| `ArticleDeleted` | API #8 响应 |

路由建议：

- 候选与生成骨架：可置于 `api/articles.py` 或新建 `api/article_generation.py`，在 `api/__init__.py` 注册；
- 删除：与既有文章路由同模块，保持 `/articles/{article_id}` 资源一致性。

Service：

- API #5：`get_publication_config_candidates` 委托只读投影（见 2026-08-10 主题）；
- API #6：`create_generated_articles` 真实创建与异步投递（见文章生成异步执行主题）；
- `delete_article`：短事务软删，无 OSS / LLM。

## 10. 错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目、文章、图片或不属于本批次的优化问题不存在；跨租户/跨项目 |
| `40946` | 409 | 优化分析批次存在但非 `succeeded` / 非当前最新成功批次（不可用于创作或候选） |
| `40947` | 409 | API #6：发布配置已失效（信源或文章类型不再是当前候选） |
| `422` | 200 | 请求结构、数量、重复 ID、空稳定标识等参数校验失败 |
| `50343` | 503 | API #6 写库前分发器不可用（零写入）；亦用于人工触发分析 broker 不可用 |
| `50346` | 503 | API #5：项目无可用骨架分析 run（尚无 `succeeded`/`partial_success` 完成结果） |

`50342` **不再用于**发布配置候选接口（API #5）；历史骨架「未接入恒返 `50342`」已由 [2026-08-10 主题](../2026-08-10-发布配置候选骨架接入/SPEC.md) 废止。

本期不使用：`40945`（导出状态）、`50344` / `50222` / `50022`（DOCX）、`50345`（删除策略未决——已决议软删）。

历史行为/已废止：骨架阶段 #6 在隔离与 Schema 通过后固定返回 `50343`（`文章生成创建能力未接入`）。
## 11. 安全与隔离

- 候选、选题、文章全部限定当前项目；鉴权启用时经 `ensure_project_tenant_access` 限定租户。
- 创建骨架与未来真实逻辑均不得在请求中接受展示快照伪造。
- `optimization_snapshot`（接入后）不含 `reason_prompt`。
- 删除不联动共享品牌图片或其他文章资源，不调用 OSS。
- 生产路径不得用 Fake provider 返回伪造成功候选或伪文章。

## 12. 测试与验收

### 12.1 发布配置候选（#5）

- 非法 Schema（0/6 个 issue、重复 ID、多余字段）→ `422`。
- 跨租户/跨项目 / 分析或问题不存在 → `40400`。
- 分析非 `succeeded` → `40946`；无可用骨架 run → `50346`。
- 合法请求且有可用骨架 → 只读投影成功（可为空信源列表）；数据库无写入；**不得**再返回 `50342`。
- 验收细则见 [2026-08-10 主题](../2026-08-10-发布配置候选骨架接入/SPEC.md)。

### 12.2 批量生成（#6）

- 路径为 `/generate-articles`（不是 `POST /articles`）。
- 非法 Schema → `422`；跨租户/项目 → `40400`。
- **当前验收**见 [文章生成异步执行](../2026-08-10-文章生成异步执行/SPEC.md)：合法请求创建 `pending` 文章并投递；写库前 broker 不可用 → `50343` 零写入；信源/类型失效 → `40947`。
- 历史行为/已废止：骨架阶段合法请求固定 `50343`（`文章生成创建能力未接入`），文章表零新增。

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

1. 候选与生成先交骨架；#5 已由 2026-08-10 主题填充为骨架分析结果投影；#6 已由 [文章生成异步执行](../2026-08-10-文章生成异步执行/SPEC.md) 填充。历史行为/已废止：#6 骨架阶段用固定 `50343` 阻塞伪造成功。
2. 创建路径改为 `/generate-articles`，与 `GET/PUT/DELETE /articles...` 读写资源分离。
3. DOCX 下载本期废弃，降低未决导出依赖。
4. 删除已决议为软删且无 OSS，关闭 `delete_article_todo` / `50345` 争议。
5. 候选接口：无可用骨架 run 用 `50346`，不得伪装空成功；平台交集过滤后的空信源列表为合法成功。

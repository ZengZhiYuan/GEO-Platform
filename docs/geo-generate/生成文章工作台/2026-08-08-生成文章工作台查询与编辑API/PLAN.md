# 生成文章工作台查询与编辑 API PLAN

> 日期：2026-08-08
> 状态：待确认
> 关联：同目录 [SPEC.md](./SPEC.md)（契约真源）；数据层见 [../2026-08-07-生成文章工作台数据库设计/](../2026-08-07-生成文章工作台数据库设计/)

本 PLAN 只落地 SPEC §2.1 的 4 个查询 / 编辑 API，复用已存在的 ORM 与仓储，零 DB 迁移、零仓储新增函数。采用 Red-Green TDD：每阶段先写失败测试，再最小实现转绿。

## 1. 前置确认

- 数据层已就绪：`OptimizationAnalysis` / `OptimizationIssue` / `GenerateArticle` 及三个仓储模块（`get_latest_succeeded`、`list_by_analysis`、`list_articles`、`get_by_id`、`update_article_fields`）均已合入 `geo_generate_0005`。
- 依赖方向：`geo_generate → geo_monitoring`（`ensure_project_tenant_access` / `stamp_updated_by`）允许。
- 运行环境：所有 Python / pytest 使用 `backend/.venv` 显式可执行文件。



## 2. 交付物清单


| 文件                                                    | 动作  | 内容                            |
| ----------------------------------------------------- | --- | ----------------------------- |
| `backend/app/geo_generate/schemas/articles.py`        | 新增  | SPEC §9 全部 Schema             |
| `backend/app/geo_generate/services/articles.py`       | 新增  | 4 个 service 函数 + scope / 状态门禁 |
| `backend/app/geo_generate/api/optimization_issues.py` | 新增  | API #1 router                 |
| `backend/app/geo_generate/api/articles.py`            | 新增  | API #2 / #3 / #4 router       |
| `backend/app/geo_generate/api/__init__.py`            | 修改  | 注册两个新 router                  |
| `backend/tests/geo_generate/test_article_api.py`      | 新增  | 4 个 API 的契约与隔离测试              |
| `docs/geo-generate/FEATURE_CHANGES.md`                | 修改  | 落地后追加变更条目                     |
| 同目录 `API接口文档.md`                                  | 新增  | 本主题 4 接口联调说明（独立，不并入生成域总文档） |
| 同目录 `export_openapi.py` / `article-workbench.openapi.json` / `apifox-README.md` | 新增 | 本主题独立 Apifox OpenAPI（operations=4） |


不改动：`models.py`、`repositories/*`、`alembic/*`、`frontend/*`、两份监测侧总文档、`docs/geo-generate/API接口文档.md`、`docs/geo-generate/apifox/geo-generate.openapi.json`。

## 3. Service 契约

`backend/app/geo_generate/services/articles.py`：


| 函数                       | 签名                                                                                           | 职责                                                                                                                                                                      |
| ------------------------ | -------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `get_workbench_issues`   | `(db, *, project_id) -> tuple[OptimizationAnalysis | None, list[OptimizationIssue]]`         | scope → `get_latest_succeeded` → 有则 `list_by_analysis`，否则 `(None, [])`                                                                                                  |
| `list_articles`          | `(db, *, project_id, status, keyword, page, page_size) -> tuple[list[GenerateArticle], int]` | scope → `articles.list_articles`                                                                                                                                        |
| `get_article_detail`     | `(db, *, project_id, article_id) -> GenerateArticle`                                         | scope → `get_by_id`；`None` → `BusinessException(40400)`                                                                                                                 |
| `update_article_content` | `(db, *, project_id, article_id, title, content_markdown) -> GenerateArticle`                | scope → `get_by_id`（`None`→40400）→ 状态门禁（非 `completed`→`BusinessException(40944, status_code=409)`）→ `stamp_updated_by` → `update_article_fields` → `commit` → `refresh` |


`optimization_platforms` 派生放在 Schema 或 service 的投影辅助函数（`_derive_optimization_platforms(platform_results)`：过滤 `needs_optimization is True`，投影 `platform_code` / `platform_name`）。放在 service，保证 API #1 出站构造集中。

所有 scope 统一 `ensure_project_tenant_access(db, project_id)`，不向仓储传 `tenant_id`（SPEC §3）。

## 4. 分阶段实施（TDD）



### P0 Schema

1. 写 `schemas/articles.py`：`ArticleStatus`、`OptimizationPlatform`、`OptimizationIssueItem`、`OptimizationAnalysisMeta`、`OptimizationIssuesResponse`、`ArticleListItem`、`ArticleDetail`、`ArticleContentUpdate`。
2. `ArticleListItem` / `ArticleDetail` 用 `ConfigDict(from_attributes=True)`；列表项 JSON 快照字段用宽松类型透传；`ArticleDetail` 仅含编辑回显五字段，不继承列表项。
3. 验证：`backend/.venv/bin/python -c "import app.geo_generate.schemas.articles"` 通过导入。

> P0 为纯类型定义，无独立行为测试；行为在 P1–P4 端到端覆盖。



### P1 API #1 待优化问题查询

- Red：`test_article_api.py` 增：
  - 无成功批次 → `data.analysis is None`、`issues == []`、`total == 0`。
  - 预置一个 `succeeded` 批次 + 2 条问题（含各自 `platform_results`：一条 `needs_optimization=true`、一条 `false`）→ 返回 2 条问题，`optimization_platforms` 只含 `true` 平台；响应不含 `platform_results` / `reason_prompt`。
  - 预置更旧 + 更新两个成功批次 → 只返回更新批次问题。
- Green：`services.get_workbench_issues` + `api/optimization_issues.py`（`GET /projects/{project_id}/optimization-issues`），组装 `OptimizationIssuesResponse`。



### P2 API #2 文章列表

- Red：
  - 预置多篇文章（不同 `status` / `title` / 一条软删）→ 默认分页返回未软删项，按 `updated_at DESC`。
  - `status=completed` 过滤生效。
  - `keyword` 包含匹配生效；空 `keyword` 不过滤。
  - 列表项不含 `content_markdown` / `optimization_snapshot`。
- Green：`services.list_articles` + `api/articles.py` `list_articles`（`paginate(...)`）。



### P3 API #3 文章详情

- Red：
  - 预置一篇 `completed` 文章 → 仅返回 `id` / `title` / `content_markdown` / `status` / `updated_at`；不含列表字段与选题/配置快照。
  - 不存在 / 跨项目 id → `40400`。
- Green：`services.get_article_detail` + `api/articles.py` `get_article`。



### P4 API #4 保存内容

- Red：
  - `completed` 文章 PUT 合法 `title` + `content_markdown` → 成功，`status` 仍 `completed`，正文被覆盖，`updated_at` 变化。
  - 非 `completed`（`pending` / `generating` / `failed`）→ `40944`（HTTP 409）。
  - 空 `title` / 空 `content_markdown` / 多余字段 → `422`。
  - 跨项目 / 跨租户文章 → `40400`。
  - 保存不改动快照字段（断言 `optimization_snapshot` / `publication_source` 不变）。
- Green：`services.update_article_content` + `api/articles.py` `update_article`。



### P5 注册与隔离回归

1. `api/__init__.py` 的 `_SUB_ROUTERS` 追加 `optimization_issues_router`、`articles_router`。
2. Red/验证：
  - 跨租户鉴权 client 访问他租户项目的 4 个接口全部 `40400`（复用 `conftest` 的 `tenant_b_client` / `tenant_a_resources` 模式，必要时补文章类夹具）。
  - `test_api_contract.py` 或本文件断言路由挂载在 `/api/geo-generate` 且受鉴权保护。
3. Green：确保注册顺序不与既有动态路径冲突（本主题均为静态 `articles` / `optimization-issues` 前缀，无 `{id}` 抢占问题）。



## 5. 测试夹具

- 复用 `conftest.py` 的 `target_brand`（含 `project_id` / `id`）、`db`、`client`、`auth_enabled_client`、`tenant_b_client`、`tenant_a_resources`。
- 新增局部夹具（置于 `test_article_api.py`）：
  - `succeeded_analysis_with_issues(db, target_brand)`：写 `OptimizationAnalysis(status="succeeded", ...)` + 2 条 `OptimizationIssue`（合法 `platform_results` / `reason_prompt` / `priority` / `analyzed_at`）。
  - `completed_article(db, target_brand)`：写 `GenerateArticle(status="completed", title=..., content_markdown=..., 各快照非空)`。
- 构造 `OptimizationIssue` / `GenerateArticle` 时按模型 NOT NULL 约束补齐：`reason_prompt`（非空 dict）、`optimization_reason`、`priority`、`analyzed_at`；文章 `optimization_snapshot` / `publication_source` / `article_type` 非空。



## 6. 验证命令

```powershell
# 专项
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_generate\test_article_api.py

# 生成域回归（确认未破坏既有）
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate
```

（macOS 开发机等价使用 `backend/.venv/bin/python`。）后台执行单测设置最大超时 60s。

## 7. 完成标准

- 4 个 API 契约、隔离、状态门禁与错误码与 SPEC 一致，测试全绿。
- 无 DB 迁移、无仓储改动、无监测侧总文档改动、无 `frontend/` 改动。
- `api/__init__.py` 已注册两个 router；`/api/geo-generate` 前缀与鉴权生效。
- `FEATURE_CHANGES.md` 追加本主题变更（摘要 / 影响范围 / 验证方式）。
- 本主题独立联调文档与 OpenAPI 齐全：`API接口文档.md`、`export_openapi.py --from-app` → `article-workbench.openapi.json`（`operations=4`）；不并入生成域总文档 / 总 OpenAPI。
- 局部目录检查通过：主题目录命名 `2026-08-08-生成文章工作台查询与编辑API`，含 `SPEC.md` / `PLAN.md` / `API接口文档.md`，内部引用有效；`git diff --check` 无异常，无敏感信息或乱码。



## 8. 风险


| 风险 | 处理 |
| --- | --- |
| 待优化问题一次性全量返回的数据规模 | 遵循 BR-009 硬契约不分页；性能 SLA 属需求 §20.5 后续事项，本期不裁剪事实 |
| 非完成态操作可用性 | 已确认（SPEC §2.2）：编辑/导出仅 `completed`；删除全状态可用。本主题 PUT 非完成态 → `40944`；删除/导出实装留给后续主题并遵守该表 |
| JSON 快照内部字段契约未定（发布信源等） | 出站原样透传，Schema 用宽松类型；候选接口 TODO 落地后再约束内部结构 |
| 路由注册顺序 | 新增均为静态前缀，避免与动态 `{article_id}` 冲突；`generate-aliases` 先于 `{id}` 的既有教训在本主题不涉及 |



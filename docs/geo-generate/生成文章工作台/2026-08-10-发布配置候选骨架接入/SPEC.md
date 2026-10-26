# 发布配置候选骨架接入 SPEC

> 日期：2026-08-10
> 状态：待评审
> API 前缀：`/api/geo-generate`
> 实施计划：[PLAN.md](./PLAN.md)
> 关联文档：
>
> - [生成文章工作台创作闭环 API SPEC](../2026-08-08-生成文章工作台创作闭环API/SPEC.md)（API #5 路由与出站 Schema）
> - [信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)（骨架 run / guide 事实源）
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（待优化平台派生）
> - [生成文章工作台需求说明书](../生成文章工作台需求说明书.md)（候选必须来自正式接口）

## 1. 文档目标

将 `POST /projects/{project_id}/article-config-candidates` 从「未接入恒返回 `50342`」填充为**只读投影**：以项目最新可用骨架分析落库结果为事实源，按所选待优化问题的 AI 平台过滤信源，再按信源返回已成功产出的文章类型候选。

本主题**不**实现文章生成（API #6 仍为 `50343`），**不**新建域名→产品发布渠道映射表，**不**改骨架分析流水线本身。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 实现路径：候选 API 内同步只读投影骨架结果（无物化候选索引表、不按请求重聚监测引用） |
| D2 | 信源过滤：所选问题的待优化 AI 平台集合 ∩ 指南行 `ai_platform_counts` 键集合非空，才进入候选 |
| D3 | 文章类型：仅该信源下 `geo_skeleton_article_guide.status = 'succeeded'` 的类型；不含 `skipped`、不含仅有分类无指南的类型 |
| D4 | `source_id = normalized_domain`；`source_name = site_name`（空则回退域名）；`source_category_code = "cited_web"`，`source_category_name = "被引网页信源"`（固定占位） |
| D5 | `adapted_platforms` 只返回交集平台（待优化平台 ∩ 该信源有引用计数的平台）；名称优先取问题 `platform_results` 中的 `platform_name`，缺失则回退为 `platform_code` |
| D6 | 骨架 run 取项目最新 `status IN ('succeeded','partial_success')` 且已 `completed_at` 的记录；无可用 run → `50346`（不再用 `50342` 表示「未接入」） |
| D7 | 过滤后零信源属合法成功：`publication_sources = []`，不得伪装为错误 |
| D8 | 勾销创作闭环中的 `get_publication_config_candidates_todo` / `resolve_article_type_for_source_todo`（由本主题实装）；`validate_publication_config_todo` 仍属 API #6，本主题不碰 |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| API #5 真实逻辑 | 替换 `get_publication_config_candidates` 内恒抛 `50342` |
| 分析/问题校验 | `optimization_analysis_id` 与 `optimization_issue_ids` 归属、状态、完整性 |
| 骨架仓储查询 | 最新可用 run + 该 run 下 succeeded guides |
| 投影与排序 | 域名分组、平台交集、类型嵌套、稳定排序 |
| 错误码 | 启用 `40946`（分析批次不可用）、`50346`（无可用骨架结果）；`50342` 不再用于本接口成功路径前的「未接入」 |
| 测试与文档 | 契约测试；`FEATURE_CHANGES.md`；路由 summary；创作闭环 SPEC 交叉修订说明 |

### 3.2 明确不做

- API #6 `generate-articles` 真实逻辑与 `validate_publication_config_todo`
- 骨架分析触发（scheduler / 触发 API / CLI）
- 域名 → 产品侧 `publication_source` 目录映射、可配置分类体系
- 修改骨架 Agent、分类 prompt、12 类常量语义
- 前端改动
- 监测侧两份总文档；生成域总 `API接口文档.md` 仅在本主题明确要求时局部补一句交叉引用（默认只更新 `FEATURE_CHANGES.md` 与本目录）
- Alembic 迁移 / 新表

## 4. 数据流

```text
POST article-config-candidates
  → ensure_project_tenant_access
  → 加载 OptimizationAnalysis(id, project_id)；校验 status=succeeded
  → 按 ids 加载 OptimizationIssue；校验全部存在且 analysis_id 匹配
  → 合并待优化平台集合 need_platforms
       = ∪ issues.platform_results[needs_optimization=true].platform_code
  → 加载最新可用 SkeletonAnalysisRun（succeeded|partial_success）
  → 加载该 run 全部 status=succeeded 的 SkeletonArticleGuide
  → 按 normalized_domain 分组：
       若 guide.ai_platform_counts 的键与 need_platforms 有交集 → 保留
       article_types = 组内类型（去重）
       adapted_platforms = 交集平台（带名称）
  → 排序后组装 ArticleConfigCandidatesResult
```

约束：

- 全程只读；不写库、不调 LLM、不触网抓取。
- 不在数据库长事务内做外部调用（本主题无外部调用）。
- ~~Top N 规模已由骨架分析写入时的 `GEO_GENERATE_SKELETON_TOP_SOURCES` 决定~~（**2026-10-16 起**：信源规模由 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 白名单决定）；候选 API **不再截断**，只做平台交集过滤。

## 5. HTTP 契约

### 5.1 路由

`POST /projects/{project_id}/article-config-candidates`

既有路径与请求 Schema 不变：

```json
{
  "optimization_analysis_id": 9001,
  "optimization_issue_ids": [9101, 9102]
}
```

| 字段 | 规则 |
| --- | --- |
| `optimization_analysis_id` | 必填正整数；须为本项目未软删且 `status=succeeded` 的分析批次 |
| `optimization_issue_ids` | 长度 1–5、正整数、不重复；须全部属于该批次且未软删 |

`extra=forbid`。

### 5.2 成功响应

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

字段规则：

| 字段 | 规则 |
| --- | --- |
| `source_id` | `normalized_domain`，稳定业务键 |
| `source_name` | 组内任一条非空 `site_name`；若皆空则等于 `source_id` |
| `source_category_*` | 固定 `cited_web` / `被引网页信源` |
| `adapted_platforms` | 交集平台；`platform_code` 去重；排序按 code 升序 |
| `article_types` | 仅 succeeded guide；同 code 去重；`article_type_name` 取指南行名称 |
| 信源排序 | 组内 `citation_count` 合计降序，同分 `source_id` 升序 |
| 类型排序 | 该类型 guide 的 `citation_count` 降序，同分 `article_type_code` 升序 |
| 请求回写 | `optimization_analysis_id` / `optimization_issue_ids` 原样回写（issue ids 保持请求顺序） |

响应不含 `selected` / `default` / `recommended`，不含骨架正文 `guide`。

### 5.3 处理步骤（规范性）

1. `ensure_project_tenant_access(db, project_id)`。
2. `optimization_analyses.get_by_id(..., project_id=project_id)`：
   - `None` → `40400`「资源不存在」；
   - `status != "succeeded"` → `40946`「优化分析批次不可用」。
3. `optimization_issues.list_by_ids(..., project_id=..., issue_ids=...)`：
   - 返回数量 ≠ 请求去重后数量 → `40400`；
   - 任一条 `analysis_id != optimization_analysis_id` → `40400`。
4. 用既有 `_derive_optimization_platforms` 语义合并 `need_platforms` 与 `platform_code → platform_name` 映射（后者后写覆盖前写，稳定即可）。
5. 若 `need_platforms` 为空：返回成功且 `publication_sources=[]`（防御性；正常成功批次问题应至少有一个待优化平台）。
6. 查询最新可用骨架 run；无 → `50346`「暂无可用的信源骨架分析结果」。
7. 查询该 run 下全部 `status="succeeded"` guides；按 §4 过滤与投影。
8. 返回 `ArticleConfigCandidatesResult`。

## 6. 仓储契约（新增）

在 `repositories/skeleton.py` 增加只读查询（仅 flush 语义不适用；只 `select`，由 service 决定是否 commit——本接口不 commit）：

| 函数 | 行为 |
| --- | --- |
| `get_latest_usable_run(db, *, project_id: int) -> SkeletonAnalysisRun \| None` | `project_id` 匹配、`status IN ('succeeded','partial_success')`、`completed_at IS NOT NULL`；排序 `completed_at DESC, id DESC`；取 1 |
| `list_succeeded_guides(db, *, project_id: int, run_id: int) -> list[SkeletonArticleGuide]` | `status='succeeded'`；建议按 `citation_count DESC, normalized_domain ASC, article_type_code ASC` 预排序（service 仍可再分组） |

不向仓储传 `tenant_id`（与生成域既有约定一致）。

## 7. 错误码

| code | HTTP | 含义 |
| --- | --- | --- |
| `40400` | 200 | 项目不可见；分析/问题不存在；问题不属于该批次；跨租户 |
| `40946` | 409 | 分析批次存在但非 `succeeded`（不可用于创作候选） |
| `422` | 200 | 请求 Schema 校验失败（全局） |
| `50346` | 503 | 项目无可用骨架分析 run（尚无 `succeeded`/`partial_success` 完成结果） |

本主题**不再**在 API #5 成功路径前返回 `50342`。`50342` 若仍出现在历史文档中，标注为已由本主题废止于候选接口。

API #6 继续 `50343`，不受影响。

## 8. 与既有主题关系

| 主题 | 关系 |
| --- | --- |
| 创作闭环 API | 路由/Schema 复用；本主题填充 #5；修订其 SPEC 中 #5「恒 50342」与 TODO 表 |
| 骨架分析 | 只读消费 `geo_skeleton_*`；不改流水线；映射仍按 SPEC「生成消费侧」在本主题以 domain 直出完成第一版 |
| 查询与编辑 API | 复用待优化平台派生口径（`needs_optimization is True`） |
| 文章生成 | 仍未接入；创建时校验可在后续主题复用本投影规则 |

## 9. 验收

- 合法请求 + 可用骨架 + 平台有交集 → `code=0`，信源/类型/适配平台符合 §5.2。
- 无可用骨架 run → `50346`，无写库。
- 分析非 succeeded → `40946`。
- 问题缺失/跨分析 → `40400`。
- 有骨架但交集为空 → `code=0` 且 `publication_sources=[]`。
- 跨租户 → `40400`。
- `skipped` guide 与分类失败 URL 不出现在 `article_types`。
- 既有生成接口仍 `50343`。
- SQLite + fixture，不连真实 LLM/抓取。

## 10. 开放后续（非本主题）

- API #6 创建时复验候选是否仍落在最新骨架投影内（`validate_publication_config_todo` / `40947`）。
- 产品级发布渠道目录与 `cited_web` 占位替换。
- 候选响应是否附带骨架摘要供前端预览。

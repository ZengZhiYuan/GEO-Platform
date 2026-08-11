# 文章详情返回配图 oss_ids SPEC

> 日期：2026-08-10
> 状态：已实施
> API 前缀：`/api/geo-generate`
> 实施计划：[PLAN.md](./PLAN.md)
> 关联文档：
>
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（`GET/PUT articles/{id}` / `ArticleDetail`）
> - [生成文章工作台创作闭环 API SPEC](../2026-08-08-生成文章工作台创作闭环API/SPEC.md)（创建入参 `image_ids`）
> - [生成文章工作台数据库设计说明书](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（§12.4 `image` 快照）
> - [生成文章工作台 API 接口文档](../API接口文档.md)

## 1. 文档目标

编辑页打开文章时，前端需要用配图 `oss_id` 拼装预览。既有 `ArticleDetail` 故意不返回 `image` 快照；本期在 **不扩大快照外泄面** 的前提下，为详情 / 保存回显追加精简出参 `oss_ids`。

本主题**不**支持通过 `PUT` 改配图；**不**改列表；**不**新增路由。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 出参形状仅为 `oss_ids: string[]`；不返回完整 `image`、`image_ids`、URL、文件名或分组 |
| D2 | 覆盖 `GET` 与 `PUT`（同一 `ArticleDetail`）；列表 `ArticleListItem` 不变 |
| D3 | 以文章行 `image` 快照中的**图片业务 ID** 为线索，**实时**查 `geo_kb_image`；不以快照内历史 `oss_id` 为准 |
| D4 | 仅返回：同 `project_id`、同文章 `target_brand_id`、`is_deleted=false` 的图片之 `oss_id`；已删 / 越权 / 找不到 → **静默跳过**，接口仍 `code=0` |
| D5 | `PUT` 请求体仍仅 `title` + `content_markdown`；`oss_ids` **只出参**，`extra=forbid` 不变 |
| D6 | `oss_ids` 顺序与快照中有效业务 ID 首次出现顺序一致；重复 ID 去重保首项 |
| D7 | 快照为空、非数组、项无法解析出正整数业务 ID → 对应项跳过；全部无效则 `[]` |
| D8 | 无新表、无 Alembic、无新错误码；不调用 OSS HTTP |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| `ArticleDetail.oss_ids` | Schema / OpenAPI / 工作台 API 文档 / 根 API 文档对应节 |
| 解析与实时查询 | 从 `GenerateArticle.image` 抽 ID → 批量查库 → 组装 |
| GET / PUT 组装 | 禁止继续 `ArticleDetail.model_validate(row)` 直接 dump（缺计算字段） |
| 测试 | 有图 / 部分已删 / 空快照 / PUT 回显含 `oss_ids`；仍断言不返回 `image` |
| 文档 | 本目录 SPEC/PLAN、`FEATURE_CHANGES.md`；交叉修订查询与编辑 SPEC §7 / §8 |

### 3.2 明确不做

- 列表返回 `oss_ids`
- `PUT` 接受或更新配图
- 透传完整 `image` JSON
- 图片库已删时的错误码 / 警告字段
- 前端实现、DOCX 导出、OSS confirm/delete
- 监测侧两份总文档
- 文章创建落库快照物化（仍属创作闭环 TODO）

## 4. 数据流

```text
GET|PUT /projects/{project_id}/articles/{article_id}
  → 既有租户 / 文章加载 /（PUT 时）状态与写库逻辑不变
  → ids = extract_image_ids(article.image)   # 保序去重
  → rows = list_active_by_ids(
        project_id=article.project_id,
        brand_id=article.target_brand_id,
        image_ids=ids,
      )
  → id→oss_id map
  → oss_ids = [map[id] for id in ids if id in map]
  → ArticleDetail(..., oss_ids=oss_ids)
```

### 4.1 快照业务 ID 解析

对 `article.image`（期望 `list`）：

1. 非 `list` → 视为无配图，`oss_ids=[]`。
2. 遍历元素：仅处理 `dict`。
3. 业务 ID 取值优先级：`id` → 若缺省再试 `image_id`（兼容历史/测试夹具）。
4. 值为正整数（`int` 或可无损转为正整数的十进制数字字符串）才采纳；否则跳过。
5. 已出现过的 ID 跳过（去重保序）。

> 落库规范（创作闭环物化时）应以 `id` 为业务 ID 键，并含 `oss_id` / `file_name` / 分组快照（DB §12.4）；本主题只消费 ID，不校验快照其它键是否齐全。

### 4.2 实时查询

- 条件：`id IN (...)` AND `project_id = article.project_id` AND `brand_id = article.target_brand_id` AND `is_deleted = false`。
- 单次批量查询；禁止按 ID N+1。
- 不 `FOR UPDATE`（只读路径）。
- 查询结果无顺序要求；出参顺序由快照 ID 序列决定。

约束：

- 短事务只读（GET）或沿用既有 PUT 短事务；无 OSS / LLM。
- 日志可记 `article_id` / 解析到的 ID 个数 / 命中个数；不记 Token、不拼 URL。

## 5. HTTP 契约

### 5.1 路由（不变）

| 方法 | 路径 |
| --- | --- |
| GET | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |
| PUT | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

鉴权、路径校验、`40400` / `40944` 等既有错误语义不变。

### 5.2 成功响应 `data`：`ArticleDetail`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | integer | 文章 ID |
| `title` | string/null | 标题 |
| `content_markdown` | string/null | 正文 |
| `status` | string | 状态 |
| `updated_at` | string | 更新时间 |
| `oss_ids` | string[] | **新增**；当前仍有效的配图 OSS 对象 ID，可空数组 |

**仍不返回**：`publication_source`、`adapted_platform`、`article_type`、`image`、`optimization_*`、`error_message`、生成时间、`created_at` 等（查询与编辑 SPEC §7 原列表，从「不返回 image」改为「不返回完整 image 快照，仅投影 `oss_ids`」）。

### 5.3 PUT 请求体（不变）

`ArticleContentUpdate`：`title`、`content_markdown`；`extra=forbid`。不得新增 `oss_ids` / `image_ids` 入参。

> 交叉修订（2026-08-11 文章 MD 图片占位符保存）：`PUT` 保存会从 `content_markdown` 解析 `![OssImage](oss://<oss_id>)` 占位符并将有效图片合并进 `image` 快照（见 [文章 MD 图片占位符保存 SPEC](../2026-08-11-文章MD图片占位符保存/SPEC.md)）；请求体仍不含 `oss_ids`，本主题 D5 只出参语义不变，`oss_ids` 从合并后快照实时投影。

## 6. 实现要点

| 层 | 要求 |
| --- | --- |
| Repository | 新增只读 `list_active_by_ids(db, *, project_id, brand_id, image_ids) -> list[KbImage]`；空 `image_ids` 直接 `[]` |
| Service | `extract_image_ids` + `resolve_article_oss_ids`；`build_article_detail(db, row) -> ArticleDetail`；GET/PUT 出口统一走 builder |
| Schema | `ArticleDetail` 增加 `oss_ids: list[str]`（必填，可为 `[]`）；去掉「仅能 from_attributes 直接 validate ORM」的隐含假设 |
| API | `success(build_article_detail(...).model_dump(mode="json"))` |
| 测试 | 修正 `test_get_article_detail_returns_edit_fields_only`：夹具改用含 `id` 的快照 + 真实 `KbImage`；断言含 `oss_ids`、仍无 `image`；补部分软删与 PUT 回显用例 |

## 7. 交叉文档修订

实施时同步：

1. `2026-08-08-生成文章工作台查询与编辑API/SPEC.md` §7 / 验收：详情允许 `oss_ids`；完整 `image` 仍不返回。
2. `生成文章工作台/API接口文档.md` §2.7 `ArticleDetail`。
3. `docs/geo-generate/API接口文档.md` 中对应 `ArticleDetail` 节（若存在）。
4. `docs/geo-generate/FEATURE_CHANGES.md` 追加本变更。

## 8. 验收

- [x] GET 详情：快照含有效目标品牌图片 ID → `oss_ids` 按序等于库中 `oss_id`。
- [x] GET 详情：快照 ID 对应图片已软删或不属本项目/本目标品牌 → 该项不出现在 `oss_ids`，HTTP 仍成功。
- [x] GET 详情：`image=[]` 或无法解析 → `oss_ids=[]`。
- [x] PUT 保存成功响应含同一规则算出的 `oss_ids`；请求体带 `oss_ids` → 422（forbid）。
- [x] 响应仍不含 `image` 及 §5.2 所列其它快照字段。
- [x] 无 Alembic；相关 pytest 通过。

## 9. 局部目录检查

- [x] 分组目录：`生成文章工作台/`
- [x] 主题目录：`2026-08-10-文章详情返回配图oss_ids/`
- [x] `SPEC.md` / `PLAN.md` 成对
- [x] `FEATURE_CHANGES.md`（实施 Task 同步）
- [x] 内部相对链接有效

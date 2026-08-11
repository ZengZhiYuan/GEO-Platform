# 文章 MD 图片占位符保存 SPEC

> 日期：2026-08-11
> 状态：已实施
> API 前缀：`/api/geo-generate`
> 实施计划：[PLAN.md](./PLAN.md)
> 关联文档：
>
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（`PUT articles/{id}` / `ArticleContentUpdate`）
> - [文章详情返回配图 oss_ids SPEC](../2026-08-10-文章详情返回配图oss_ids/SPEC.md)（`ArticleDetail.oss_ids` 只出参投影）
> - [生成文章工作台数据库设计说明书](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（§12.4 `image` 快照）
> - [文章生成异步执行 SPEC](../2026-08-10-文章生成异步执行/SPEC.md)（创建侧 `image_ids` → `image` 快照）

## 1. 文档目标

编辑页用户在文章正文中间插入图片，前端将图片以**固定 OSS 占位符**写回 Markdown：

```markdown
![OssImage](oss://<oss_id>)
```

既有 `PUT` 保存只落 `title` / `content_markdown`，`image` 快照（创建时按 `image_ids` 写入）**不随编辑更新**，导致插入图片无法进入文章的 `oss_ids` 回显。

本期：`PUT` 保存时**从 `content_markdown` 解析 OSS 图片占位符**，将有效 `oss_id` 合并进文章 `image` 快照；`oss_ids` 出参机制不变，仍返回文章全部有效配图 `oss_id` 列表。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 占位符格式固定为 `![OssImage](oss://<oss_id>)`；仅匹配该精确格式，其它 Markdown 图片（不同 alt / http(s) / 相对路径）一律**不解析、不干预** |
| D2 | **合并保留**：新快照 = MD 中有效占位符图片（按 MD 首次出现顺序、去重）+ 既有快照中未出现在 MD 的项（保持原相对顺序）。创建时选的配图不会被清掉 |
| D3 | MD 中的 `oss_id` 不属于当前项目 / 目标品牌、已软删或不存在 → **静默跳过**（对齐文章详情 oss_ids 的既有隔离语义），接口仍 `code=0`，MD 原文原样保存 |
| D4 | 快照项结构保持 `{id, oss_id, file_name, group_id, group_name}`；MD 提取的 oss_id 需**实时反查** `geo_kb_image`（同项目、同目标品牌、未删）补全快照项 |
| D5 | 去重合并以**业务 ID（`id`）**为键；MD 中同一张图多次引用只算一次 |
| D6 | 顺序：MD 有效占位符首次出现顺序在前；既有快照中未出现在 MD 的项按原快照相对顺序追加 |
| D7 | `content_markdown` 无占位符 → 快照**保持既有不变**（不重建、不新增、不清空） |
| D8 | 不新增 API、不新增请求/响应字段、不新增错误码；`PUT` 请求体仍仅 `title` + `content_markdown`（`extra=forbid` 不变）；无 Alembic（`image` JSON 列已存在） |
| D9 | 仅 `PUT` 保存时执行解析与合并；`GET` 详情组装不变；创建侧 `image_ids` → 快照逻辑不变 |
| D10 | 解析过程为短事务内只读查询 + 字段写回；**不调用 OSS HTTP**、不调用 LLM |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| 占位符解析 | 从 `content_markdown` 提取有序去重 `oss_id` 列表（D1 / D6 顺序规则） |
| 快照合并 | MD 有效图片 ∪ 既有快照（D2 / D4 / D5 / D7） |
| PUT 落库 | `update_article_content` 在保存 title / content_markdown 的同一短事务内写回新 `image` 快照 |
| 仓储查询 | `geo_kb_image` 按 `oss_id` 批量查询（对称既有 `list_active_by_ids`） |
| 测试 | 解析单测、合并单测、PUT API 契约（含非法 oss_id 静默跳过、无占位符快照不变、`extra=forbid` 回归） |
| 文档 | 本目录 SPEC/PLAN、`FEATURE_CHANGES.md`（实施时）、交叉修订查询与编辑 SPEC §7 / 文章详情 oss_ids SPEC §5.3 |

### 3.2 明确不做

- 解析 / 渲染其它 Markdown 图片语法（http、相对路径、其它 alt 文本）
- `oss_ids` 入参（请求体带 `oss_ids` 仍 `422`）；新增图片删除语义（MD 中删图不联动移除快照）
- 前端实现（编辑器渲染占位符属前端主题）
- OSS 上传 / confirm / delete 联动
- 创建侧 `image_ids` → 快照逻辑变更；`GET` / 列表接口变更
- Alembic 迁移（无结构变化）

## 4. 数据流

```text
PUT /projects/{project_id}/articles/{article_id}  {title, content_markdown}
  → 既有校验：租户 / 文章存在（40400）/ 状态 completed（40944）不变
  → oss_ids_md = extract_oss_ids_from_markdown(content_markdown)   # D1/D6：保序去重
  → if oss_ids_md:
        rows = image_repo.list_active_by_oss_ids(
            project_id, brand_id=row.target_brand_id, oss_ids=oss_ids_md)  # D3 过滤
        md_snapshot = [ 按 MD 顺序构建 {id, oss_id, file_name, group_id, group_name} ]  # D4
        new_snapshot = merge_image_snapshot(md_snapshot, row.image)   # D2/D5/D7
    else:
        new_snapshot = row.image                                      # D7
  → update_article_fields(title, content_markdown, image=new_snapshot)  # 同一短事务
  → db.commit() → refresh
  → 响应 build_article_detail(db, row)   # oss_ids 从新快照实时投影，机制不变
```

### 4.1 占位符解析规则

1. 正则 `!\[OssImage\]\(oss://([^()\s]+)\)` 全量匹配 `content_markdown`。
2. 捕获组为非空字符串时采纳为 `oss_id`；空捕获组跳过。
3. 已出现过的 `oss_id` 跳过（去重保序）。
4. 不对 `oss_id` 做字符白名单强校验（以库内存在性为准，见 4.2）；解析失败即不匹配。

### 4.2 有效性过滤（反查）

- 条件：`oss_id IN (...)` AND `project_id = article.project_id` AND `brand_id = article.target_brand_id` AND `is_deleted = false`。
- 单次批量查询；禁止按 `oss_id` N+1。
- 同一 `oss_id` 命中多行时取第一条（项目内 `oss_id` 语义唯一，`find_by_oss_id` 已按单行处理）。
- 未命中 → 静默跳过（D3），不报错、不记录失败。

### 4.3 快照合并规则

1. `md_snapshot` 已按 MD 顺序构建且业务 ID 不重复（反查行 `id`）。
2. `seen_ids = {item.id for item in md_snapshot}`。
3. 顺序遍历既有 `row.image`（非 list 视为空，跳过）：
   - 仅处理 `dict`；按既有 `extract_image_ids` 同规则抽业务 ID（`id` 优先、兼容 `image_id`）。
   - ID 有效且 `not in seen_ids` → 原样追加到结果，并加入 `seen_ids`。
   - ID 无效或已在 `seen_ids` → 跳过（MD 图片位置以 MD 顺序为准，既有重复项不保留）。
4. 结果即新快照；无占位符时结果等于既有快照（D7）。

约束：

- 短事务只读（反查）+ 字段写回，无 OSS / LLM。
- 日志可记 `article_id` / 解析到的 `oss_id` 个数 / 命中个数；不记完整 MD、不拼 URL。

## 5. HTTP 契约

### 5.1 路由（不变）

| 方法 | 路径 |
| --- | --- |
| GET | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |
| PUT | `/api/geo-generate/projects/{project_id}/articles/{article_id}` |

鉴权、路径校验、`40400` / `40944` 等既有错误语义不变。

### 5.2 PUT 请求体（不变）

`ArticleContentUpdate`：`title`、`content_markdown`；`extra=forbid`。**不得**新增 `oss_ids` / `image_ids` 入参（带之 → `422`）。

### 5.3 成功响应 `data`：`ArticleDetail`（不变）

字段不变；`oss_ids` 仍为 string[]，值为合并后快照实时投影的当前有效配图 `oss_id`（机制见文章详情 oss_ids SPEC）。**仍不返回**完整 `image` 快照。

## 6. 实现要点

| 层 | 要求 |
| --- | --- |
| Service | 新增 `extract_oss_ids_from_markdown(markdown: str) -> list[str]`；新增 `merge_image_snapshot_with_markdown(db, *, project_id, brand_id, current_snapshot, markdown) -> list[dict]`；`update_article_content` 保存前计算新快照并随 title / content_markdown 一并写回 |
| Repository | 新增只读 `list_active_by_oss_ids(db, *, project_id, brand_id, oss_ids) -> list[KbImage]`；空列表直接 `[]`；`oss_id → 行` 映射用 setdefault 取首条 |
| Schema | 不变（`ArticleContentUpdate` / `ArticleDetail` 均不改） |
| API | 不变（`update_article_content` 返回 `row` 后由既有 `build_article_detail` 组装） |
| 测试 | 解析单测（多占位符 / 重复 / 空捕获 / 其它图片语法不解析）；合并单测（MD 图 + 既有图并集保序、越权与已删静默跳过、无占位符快照不变、MD 与既有同图去重）；API 契约（PUT 后 `oss_ids` 含 MD 图 + 既有图、快照落库、请求带 `oss_ids` → 422） |

## 7. 交叉文档修订

实施时同步：

1. `2026-08-08-生成文章工作台查询与编辑API/SPEC.md` §7：`PUT` 保存行为补充「保存时从 `content_markdown` 解析 OSS 占位符并合并 `image` 快照」。
2. `2026-08-10-文章详情返回配图oss_ids/SPEC.md` §5.3：注明 `PUT` 保存会更新 `image` 快照（请求体仍不含 `oss_ids`，D5 语义不变）。
3. `生成文章工作台/API接口文档.md`：`PUT` 保存说明补充占位符解析行为。
4. `docs/geo-generate/FEATURE_CHANGES.md`：实施完成时追加本变更。

## 8. 验收

- [ ] PUT 保存含占位符 MD：响应 `oss_ids` 包含 MD 有效图片（按 MD 顺序在前）+ 既有快照图片（原顺序在后）；`image` 快照落库含完整 `{id, oss_id, file_name, group_id, group_name}`。
- [ ] MD 占位符 `oss_id` 越权 / 已软删 / 不存在：该项静默跳过，HTTP 仍 `code=0`，MD 原文原样保存。
- [ ] MD 无占位符：快照与 PUT 前一致（既有配图不回退）。
- [ ] 同一图片在 MD 出现多次：仅一次进入快照；MD 图与既有快照同图：不重复。
- [ ] 请求体带 `oss_ids` / `image_ids` → `422`（forbid）。
- [ ] GET 详情 `oss_ids` 与 PUT 后快照投影一致；响应仍不含完整 `image` 快照。
- [ ] 无 Alembic；解析 / 合并 / API 相关 pytest 通过；既有 PUT / 详情回归通过。

## 9. 局部目录检查

- [ ] 分组目录：`生成文章工作台/`
- [ ] 主题目录：`2026-08-11-文章MD图片占位符保存/`
- [ ] `SPEC.md` / `PLAN.md` 成对
- [ ] `FEATURE_CHANGES.md`（实施 Task 同步）
- [ ] 内部相对链接有效

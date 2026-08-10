# 同步关注竞品 · 规格说明书

## 1. 背景与目标

品牌知识库竞品页提供「同步关注竞品」按钮。点击后，将监测项目配置中的竞品品牌同步为知识库侧 `geo_competitor_kb` 记录，供列表展示与后续编辑补全。

本规格交付**显式同步接口**；**不**在竞品分页列表（GET）为空时自动回填。

需求依据：

- [`../目标品牌素材与知识库管理/品牌知识库页面功能说明.md`](../目标品牌素材与知识库管理/品牌知识库页面功能说明.md) §9.2
- [`../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`](../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md) §3.6 / §11（同步未补全字段可空；第一版至少可创建仅含名称的记录）

## 2. 范围

### 2.1 包含

- `POST /api/geo-generate/projects/{project_id}/competitors/sync`
- 从项目监测配置（`geo_brand`，`brand_type=competitor`）读取竞品并写入/恢复 `geo_competitor_kb`
- 同步结果计数与本次变更项的精简列表（对齐 UI 列表列 + `brand_id`）

### 2.2 不包含

- GET 竞品列表为空时的自动回填
- 竞品「智能生成」
- 同步过程创建或触发竞品向量化任务
- 覆盖已有活动竞品知识库字段
- 新建监测侧 `geo_brand`（只消费已有配置品牌）
- 前端实现

### 2.3 与既有竞品 API 的关系

| 能力 | 既有 `POST /competitors` | 本接口 `POST .../sync` |
| --- | --- | --- |
| 入口 | 页面「添加竞品」 | 页面「同步关注竞品」 |
| `url` | 必填 | 可空 |
| 向量任务 | 创建 `competitor_created` → pending | **不创建** |
| 品牌来源 | 可新建 Brand | 仅使用已有配置 Brand |

从本期起，[`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md) §2.2「同步关注竞品」不再属于排除项；实现后同步更新该节与竞品路由表。

## 3. 决策记录（产品确认）

| 决策 | 结论 |
| --- | --- |
| 与空列表回填 | 只做显式同步 |
| 已有活动 KB | 跳过，不覆盖 |
| 软删 KB | 复活，复用原 `competitor_kb_id` |
| 复活字段 | 重置为同步最小集：别名/描述/URL **清空**（不回填监测字段） |
| 首次新建字段 | 名称 + 尽量回填监测别名 / `description` / `official_domain` |
| 向量任务 | 不创建 |
| `items` 字段 | UI 列 + `brand_id`（编辑/删除需要） |

## 4. 接口契约

### 4.1 同步关注竞品

| 项目 | 说明 |
| --- | --- |
| 接口名称 | 同步关注竞品 |
| 请求方式 | `POST` |
| 接口路径 | `/api/geo-generate/projects/{project_id}/competitors/sync` |
| 请求体 | 无（不解析 body） |

**路径参数：**

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID，`ge=1` |

**鉴权 / 租户：** 与其它 geo-generate 竞品接口相同；`ensure_project_tenant_access`；跨租户或项目不可见 → `40400`。

**成功响应 `data`：**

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

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `created_count` | integer | 本次新建 `geo_competitor_kb` 条数 |
| `reactivated_count` | integer | 本次软删复活条数 |
| `skipped_count` | integer | 已有活动 KB、未改动条数 |
| `items` | array | **仅**本次 `created` / `reactivated` 的项；顺序稳定（按配置 Brand `id` 升序处理并追加） |
| `items[].brand_id` | integer | `geo_brand.id`，供编辑/删除 |
| `items[].brand_name` | string | 竞品名称 |
| `items[].aliases` | string[] | 别名；无则为 `[]`（前端展示「—」） |
| `items[].description` | string/null | 描述 |
| `items[].url` | string/null | URL |

配置中无符合条件的竞品 Brand 时：三计数为 `0`，`items=[]`，仍 `code=0`。

**错误码：** 不新增业务码；沿用 `40400` 与通用异常。同步过程对单条可容错的字段问题（见 §5.3）不导致整单失败。

## 5. 同步算法

### 5.1 配置来源

读取项目下同时满足以下条件的 `geo_brand`：

- `project_id` 匹配
- `is_deleted = false`
- `brand_type = 'competitor'`
- `status = 'active'`

必须枚举**全部**匹配行，禁止静默截断（不得固定 `page_size=500` 后丢弃剩余）。

> 知识库页面「添加竞品」新建的 Brand 使用 `brand_type=kb_competitor`，**不是**本接口配置来源。隔离规则见 [`../2026-08-07-知识库私有竞品隔离/SPEC.md`](../2026-08-07-知识库私有竞品隔离/SPEC.md)。

### 5.2 逐品牌处理（按 `brand.id` 升序）

对每个配置 Brand：

1. 查询该 `brand_id` 的 `geo_competitor_kb`（含软删行，复用现有 `get_by_brand_id_including_deleted`）。
2. **活动 KB 存在**（`is_deleted=false`）→ `skipped_count += 1`，不改库。
3. **无 KB 行** → **新建**：
   - 按 §5.3 从监测侧映射 `aliases` / `description` / `url`
   - 写入 `project_id`、`brand_id`，生成 `vector_content` / `content_hash`
   - `stamp_tenant_fields`
   - `created_count += 1`，将精简项追加到 `items`
4. **软删 KB 存在** → **复活**：
   - `is_deleted=false`，清除 `deleted_at`
   - **清空** `aliases` / `description` / `url`（不回填监测字段）
   - 按当前品牌名与空可选字段重算 `vector_content` / `content_hash`
   - `stamp_updated_by`（及必要的 `project_id` 校正）
   - `reactivated_count += 1`，将精简项追加到 `items`（此时 aliases=`[]`，description/url=`null`）

整次同步在同一数据库事务中提交；**不**调用 OSS；**不**创建 `geo_brand_kb_task`。

### 5.3 新建时的字段映射

| KB 字段 | 来源 | 规则 |
| --- | --- | --- |
| 名称 | `geo_brand.brand_name` | 已在 Brand 上，不写入 KB |
| `aliases` | `geo_brand_alias`（未删除） | strip、去重；含英文逗号的别名**丢弃该项**并继续，不抛 `42212`；结果用英文逗号拼接入库，出参为 `list` |
| `description` | `geo_brand.description` | strip 后空则 `null`；长度超过 500 则截断至 500 |
| `url` | `geo_brand.official_domain` | 仅当值（strip 后）以 `http://` 或 `https://` 开头（大小写不敏感 scheme）时写入，否则 `null`。不自动补 `https://` |

### 5.4 `vector_content` / `content_hash`

复用竞品派生规则，但允许 `url` 为空：无 URL 时不输出「竞品 URL」行（与可选别名/描述一致）。`content_hash = sha256_text(vector_content)`。同步不创建向量任务，哈希仍须正确落库，供后续编辑触发任务时比较。

### 5.5 并发

两次并发 sync 可能对同一软删行竞争；依赖 `uq_geo_competitor_kb_brand` 与事务。实现应在单事务内处理完所有品牌；若唯一约束冲突，整单失败并回滚（不部分提交）。不引入分布式锁。

## 6. 数据与依赖

- 读：`geo_brand`、`geo_brand_alias`
- 写：`geo_competitor_kb`（新建或复活）
- 不写：`geo_brand`、`geo_brand_kb_task`、`geo_kb_image`
- 复用：`ensure_project_tenant_access`、`stamp_tenant_fields`、`stamp_updated_by`、`competitor_kb` 仓储、品牌别名查询

## 7. 测试验收

- 仅配置 Brand、无 KB → 新建并回填监测字段；无向量任务
- 已有活动 KB → skipped，字段不变
- 软删 KB → 复活且 aliases/description/url 为空；无向量任务；`competitor_kb_id` 不变
- `official_domain` 无 scheme → `url=null`；有 `https://` → 写入
- 别名含逗号 → 该项丢弃，其余别名保留，接口仍成功
- 配置无竞品 → 空结果 `code=0`
- 跨租户 → `40400`
- GET 列表行为不变（空列表不自动写库）

## 8. 文档交付（实现时）

- 本目录 `SPEC.md` / `PLAN.md`（本文件）
- 更新 `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：§2.2 移除「同步关注竞品」排除；§6.5 / §11 增加 sync 路由
- 更新 `docs/geo-generate/API接口文档.md` 竞品章节
- 更新 `docs/geo-generate/FEATURE_CHANGES.md`
- 实现后按需重导 `docs/geo-generate/apifox/geo-generate.openapi.json`

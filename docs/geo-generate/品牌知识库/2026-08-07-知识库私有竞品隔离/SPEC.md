# 知识库私有竞品隔离 · 规格说明书

## 1. 背景与目标

品牌知识库「添加竞品」与监测「项目配置」竞品共用 `geo_brand`（`brand_type=competitor`），导致：

- 知识库新建的竞品出现在项目配置 GET 中；
- 项目配置保存时的全量替换可能软删这些 Brand，进而使知识库列表（join 未删 Brand）丢失可见性；
- 监测分析 / 报告 / 采集品牌范围也会把它们当作配置竞品。

目标：

1. **项目配置竞品 → 知识库**：现有 `POST .../competitors/sync` 行为保持不变；
2. **知识库「添加竞品」新建的 Brand**：不出现在项目配置，也不进入监测分析 / 报告 / 采集竞品范围；
3. **项目内品牌名称**：仍全项目唯一（target / competitor / kb_competitor / candidate 共享命名空间）；
4. **存量数据**：不做自动迁移；仅改变新创建/复活写路径。

## 2. 范围

### 2.1 包含

- 新增 Brand 类型值 `kb_competitor`（知识库私有竞品）
- Alembic：扩展 `ck_geo_brand_type` 允许 `kb_competitor`
- 知识库「添加竞品」新建/软删复活 Brand 时写入 `kb_competitor`
- 知识库竞品读改删、向量化、图片归属：同时接受 `competitor` 与 `kb_competitor`
- 回归：项目配置 GET/保存不触及 `kb_competitor`；sync 仍只消费 `competitor`
- 文档：`FEATURE_CHANGES.md`、相关 API/父 SPEC 交叉引用

### 2.2 不包含

- 前端改动
- 存量 Brand 批量改类型或数据修复脚本
- 改变 sync 字段映射、向量任务策略、竞品 API 路径或响应字段集合
- 允许配置竞品与知识库私有竞品同名并存
- 删除 `CompetitorKb` 时级联软删 Brand（保持现状）

### 2.3 产品决策（已确认）

| 决策 | 结论 |
| --- | --- |
| 隔离范围 | 项目配置 + 监测分析/报告/采集品牌范围（完全不进监测侧配置竞品语义） |
| 命名 | 全项目唯一 |
| 存量 | 不自动迁移 |
| 实现手段 | `brand_type=kb_competitor`（非新列、非可空 brand_id） |

## 3. 类型语义

| `brand_type` | 含义 | 项目配置 | sync 来源 | 监测分析/报告/采集竞品范围 | 知识库竞品 API |
| --- | --- | --- | --- | --- | --- |
| `competitor` | 监测关注竞品 | 是 | 是 | 是 | 是（通常由 sync 或同名添加复用） |
| `kb_competitor` | 知识库私有竞品 | 否 | 否 | 否 | 是 |
| `target` / `candidate` | 既有 | 不适用本规格 | 否 | 既有规则 | 否（竞品 API 40400） |

监测侧既有代码普遍过滤 `brand_type == "competitor"`。引入 `kb_competitor` 后，**无需**改监测查询即可天然隔离；本规格要求用测试锁住该不变量，防止后续监测代码扩大为「所有非 target」。

## 4. 写路径规则

### 4.1 `POST /projects/{project_id}/competitors`（添加竞品）

在现有去重 / 复活 / 向量化语义上，仅调整 Brand 类型写入：

| 情形 | Brand 处理 | `brand_type` |
| --- | --- | --- |
| 无活动同名 Brand | 新建或软删复活 | **写入 `kb_competitor`**（复活时覆盖为 `kb_competitor`，`status=active`） |
| 活动同名且类型为 `competitor` | 复用该 Brand，创建或复活 `CompetitorKb`（与现逻辑一致） | **保持 `competitor`**（不改为私有） |
| 活动同名且类型为 `kb_competitor` | 无活动 KB → 复活/创建 KB；已有活动 KB → `40012` | 保持 `kb_competitor` |
| 活动同名且类型为 `target` / `candidate` | `40012` 项目内品牌名称不能重复 | 不变 |

说明：同名复用 `competitor` 表示用户在为**已关注竞品**补知识库行，等价于 sync 后的可编辑状态；这不是「私有竞品泄漏进配置」，配置侧本来就有该 Brand。

### 4.2 `POST .../competitors/sync`

不变：只枚举 `brand_type=competitor` 且 `status=active` 且未删除的 Brand。不得读取或改写 `kb_competitor`。

### 4.3 项目配置保存（`monitor_setup` 全量替换竞品）

不变：只列举/软删/写入 `brand_type=competitor`。不得软删或改写 `kb_competitor`。

### 4.4 知识库竞品 update / get / delete / vectorize

路径参数仍为 `competitor_brand_id`（`geo_brand.id`）。归属校验改为：项目内、未删除、`status=active`、且 `brand_type ∈ {competitor, kb_competitor}`。类型不匹配 → `40400`（与现「品牌不存在」一致，不泄露）。

### 4.5 图片 API

`require_kb_image_brand` 允许的类型由 `{target, competitor}` 扩展为 `{target, competitor, kb_competitor}`。  
业务规则中「竞品图片不能指定分组」对 `kb_competitor` 与 `competitor` 同等生效。

## 5. 数据与迁移

### 5.1 约束

`geo_brand` 检查约束 `ck_geo_brand_type` 现为：

```text
brand_type IN ('target', 'competitor', 'candidate')
```

改为：

```text
brand_type IN ('target', 'competitor', 'candidate', 'kb_competitor')
```

ORM `Brand` 模型上的同名 `CheckConstraint` 同步更新。

### 5.2 Alembic

- 必须提供 migration；`down_revision` 为实现时的当前 head（编写 PLAN 时 head 为 `geo_generate_0003`；若工作台等主题已占用下一序号，按实际 head 串行，revision id 建议含 `brand_type_kb_competitor`）。
- PostgreSQL：drop / create check constraint（或等价 `ALTER`）。
- SQLite 测试库：按仓库既有 migration 模式处理（batch 或 recreate，与邻近 geo_generate migration 一致）。
- **不做**数据 UPDATE（存量仍为 `competitor`）。

### 5.3 无 API 契约字段变更

列表/详情/写响应**不**新增 `brand_type` 出参（除非后续产品要求；本期 YAGNI）。隔离由服务端类型与监测过滤保证。

## 6. 代码触点（实现清单）

| 区域 | 要求 |
| --- | --- |
| `geo_monitoring.models.Brand` | 扩展 check |
| Alembic revision | 扩展 DB check |
| `geo_generate.services.competitors` | 新建/复活写 `kb_competitor`；list 接受两种类型；get/update/delete 用双类型校验 |
| `geo_generate.services.scope` | 图片品牌与（可选）通用 `require_brand` 支持类型集合；或新增 `require_competitor_kb_brand` |
| `geo_generate.services.vectorize` | `execute_competitor_vectorize` 接受两种类型 |
| `geo_generate.services.assets` | 竞品分组禁则覆盖 `kb_competitor` |
| `geo_generate.task_types` | 若仍暴露 `required_brand_type("competitor_vectorize")`：文档/测试改为「竞品类」语义；推荐改为返回允许集合或新增 `allowed_brand_types`，避免单值误导 |
| 监测侧 | **默认不改**；用测试证明 GET setup / 保存替换 / 竞品范围不含 `kb_competitor` |

## 7. 测试验收

### 7.1 生成域

- 添加竞品新建 Brand → `brand_type == "kb_competitor"`；向量化仍可 success
- 同名活动 `competitor` Brand 无 KB → 添加竞品复用该 Brand，类型仍为 `competitor`，创建 KB
- 同名活动 `kb_competitor` + 活动 KB → `40012`
- 软删 Brand 复活 → 类型为 `kb_competitor`
- get / update / delete / 图片创建 对 `kb_competitor` 可用
- sync **不**把 `kb_competitor` 计入 created/skipped/reactivated 来源枚举（仅 `competitor`）

### 7.2 监测侧（隔离锁）

- 仅存在 `kb_competitor` + 活动 `CompetitorKb` 时：`GET monitor-setup` 的 `competitors` 不含该项
- 保存 monitor-setup 且 payload `competitors=[]`（或仅含其他配置竞品）后：该 `kb_competitor` Brand 仍 `is_deleted=false`
- （可选抽样）`resolve_competitor_brand_ids` / 项目概览竞品计数不把孤立 `kb_competitor` 当作配置竞品——若现有单测易挂接则写入；否则以 monitor-setup 两条为核心验收

### 7.3 回归

- 现有 sync、competitor API、monitor_setup 主路径测试全绿
- 原「create → brand_type==competitor」断言改为 `kb_competitor`（及上述复用情形）

## 8. 文档交付

- 本目录 `SPEC.md` / `PLAN.md`
- 更新 `docs/geo-generate/FEATURE_CHANGES.md`
- 更新 `docs/geo-generate/品牌知识库/2026-08-05-同步关注竞品/SPEC.md`：注明配置来源仅为 `competitor`，知识库新建为 `kb_competitor`
- 更新 `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` 竞品章节类型语义（简短交叉引用即可）
- 实现后按需更新 `docs/geo-generate/API接口文档.md`（说明私有类型不进项目配置；无新路由时可为一段行为说明）

## 9. 非目标与风险

- **存量泄漏**：历史经知识库创建、仍为 `competitor` 的 Brand 继续出现在项目配置；需产品/人工清理，本期不做脚本。
- **同名占用**：私有竞品占用名称后，项目配置无法再添加同名关注竞品（`40012`），符合「全项目唯一」。
- **删除 KB 不删 Brand**：删除私有竞品 KB 后可能留下活动 `kb_competitor` Brand（与现 competitor 行为一致）；名称仍占用。若后续要回收名称，另开主题。

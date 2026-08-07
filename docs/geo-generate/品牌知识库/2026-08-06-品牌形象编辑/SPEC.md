# 品牌形象编辑 · 规格说明书

> 日期：2026-08-06  
> 状态：已确认（头脑风暴收敛）  
> API 前缀：`/api/geo-generate`

关联文档：

- [`../目标品牌素材与知识库管理/品牌知识库页面功能说明.md`](../目标品牌素材与知识库管理/品牌知识库页面功能说明.md) §4
- [`../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`](../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md) §6.0（`geo_brand.logo_oss_id`）
- [`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md)（原 §2.2 排除「品牌形象独立维护 API」，本规格将其移出排除项）
- [`../../2026-08-05-生成域OSS确认与删除/SPEC.md`](../../2026-08-05-生成域OSS确认与删除/SPEC.md)
- [`../../2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md`](../../2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md)（Logo 换新经 `confirm_oss_entities` → `confirm_batch`，bindings 单元素）

## 1. 背景与目标

品牌知识库页顶部「品牌形象」卡片展示并编辑目标品牌的名称、介绍与图标。知识库 V1 曾将独立维护 API 列为范围外，但库表已预留并落地 `geo_brand.logo_oss_id`；监测侧 `BrandOut` 不含该字段，也无法承载知识库页契约（介绍必填 ≤500、图标 OSS 编排）。

本规格在 **geo-generate** 交付目标品牌形象的查询与全量保存接口，供知识库页专用。

## 2. 范围

### 2.1 包含

- `GET /api/geo-generate/projects/{project_id}/brand-kb/profile`
- `PUT /api/geo-generate/projects/{project_id}/brand-kb/profile`
- 服务端按项目解析唯一目标品牌（`brand_type=target`、未删除）
- Logo：前端直传 OSS 取得 `oss_id` 后，由本接口在变更时经 `confirm_oss_entities` 做 OSS `confirm_batch`（bindings 单元素）；替换或清空时尽力删除旧 OSS 对象
- 品牌名称唯一性校验（同项目未删除品牌）

### 2.2 不包含

- 监测侧 `BrandOut` / `PUT /geo-monitoring/brands/{id}` 改造
- 生成或返回 Logo 访问 URL / 签名地址
- Logo 文件名、扩展名、像素尺寸、文件大小的后端校验（由前端/中台约束；建议 JPG/PNG/WebP）
- 与品牌知识 Markdown「品牌介绍」知识项的任何联动或回填
- 竞品形象、独立「仅换 Logo」子接口
- 前端实现
- 新表或新 migration（复用已有 `geo_brand.logo_oss_id`）

### 2.3 与监测品牌 API 的关系

| 能力 | 监测 `PUT /brands/{id}` | 本接口 `PUT .../profile` |
| --- | --- | --- |
| 页面入口 | 监测/品牌配置 | 品牌知识库「编辑品牌形象」 |
| `description` | 可空、无 500 上限 | 必填，1–500 |
| `logo_oss_id` | 不暴露 | 读写 + OSS 编排 |
| 寻址 | `brand_id` | `project_id` → 目标品牌 |

双入口可并存：知识库页必须走本接口；本接口不代理监测 HTTP。

## 3. 决策记录（产品确认）

| 决策 | 结论 |
| --- | --- |
| 接口归属 | geo-generate Profile 资源（方案 1） |
| 操作集合 | GET + 全量 PUT |
| PUT 形态 | `brand_name`、`description` 必填；`logo_oss_id` 键必出现，可为 `null` |
| 清空图标 | `logo_oss_id=null` 表示清空 |
| 换 Logo | `confirm_oss_entities` → `confirm_batch`（bindings 单元素）→ commit 成功 → 删除旧 OSS |
| 旧对象删除失败 | 不回滚已成功的写库；记日志，接口仍成功 |
| `confirm_batch` 失败 | 回滚写库，`50220` |
| 响应 URL | 不返回 |
| 扩展名校验 | 本接口不做 |
| 与知识项 | 不联动 |
| 改名 | 允许；同项目重名 → `40012` |

## 4. 接口契约

统一响应外壳与鉴权与其它 geo-generate 接口相同（`require_api_auth`、`ensure_project_tenant_access`；跨租户/不可见项目 → `40400`）。

### 4.1 查询品牌形象

| 项目 | 说明 |
| --- | --- |
| 请求方式 | `GET` |
| 接口路径 | `/api/geo-generate/projects/{project_id}/brand-kb/profile` |
| 请求体 | 无 |

**Path：** `project_id` integer，`≥ 1`。

**成功 `data`：** 见 [§4.3 BrandProfile](#43-brandprofile)。

无目标品牌 → `40400`。

### 4.2 保存品牌形象

| 项目 | 说明 |
| --- | --- |
| 请求方式 | `PUT` |
| 接口路径 | `/api/geo-generate/projects/{project_id}/brand-kb/profile` |

**Body：**

| 字段 | 类型 | 必填 | 规则 |
| --- | --- | --- | --- |
| `brand_name` | string | 是 | 去除首尾空白后长度 1–255 |
| `description` | string | 是 | 去除首尾空白后长度 1–500（原型「品牌介绍」） |
| `logo_oss_id` | string \| null | 是（键必须出现） | `null`=清空；非 null 时去除首尾空白后长度 1–128 |

禁止额外未声明字段（`extra=forbid` 或与同模块一致策略）。

**成功 `data`：** 与 GET 相同 [BrandProfile](#43-brandprofile)。

### 4.3 BrandProfile

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_id` | integer | `geo_brand.id` |
| `project_id` | integer | 项目 ID |
| `brand_name` | string | 品牌名称 |
| `description` | string \| null | 品牌介绍。GET 原样返回库值（存量可能为 `null`）；PUT 成功后恒为非空字符串 |
| `logo_oss_id` | string \| null | Logo OSS 对象 ID；不返回 URL |
| `updated_at` | string | 更新时间（ISO） |

PUT 必须提交非空介绍（1–500）。前端若 GET 到 `description=null`，编辑回显按空串处理，保存前须由用户填写。

## 5. 保存编排

记 `old_logo = brand.logo_oss_id`（事务开始时快照），请求体解析后为 `new_logo`（已 trim；空串视为非法，不得当作 null——清空必须显式 JSON `null`）。

### 5.1 校验顺序

1. 租户/项目可见性。
2. `require_target_brand`；不存在 → `40400`。
3. Pydantic/字段校验（长度等）→ 全局 `422` 或模块既有参数错误码。
4. 若 `brand_name` 与当前不同：同项目存在其它未删除品牌同名 → `40012`。

### 5.2 Logo 分支

| 条件 | OSS confirm | 写库 | 旧对象删除 |
| --- | --- | --- | --- |
| `new_logo == old_logo`（含均为 null） | 否 | 更新名称/介绍（及不变的 logo 字段）后 commit | 否 |
| `new_logo` 非 null 且 ≠ `old_logo` | 是：换 Logo 前先 `flush` 暴露唯一约束冲突 → `40012`（避免被 `confirm_oss_entities` 误标为 `50220`）；再 `confirm_oss_entities(db, items=[(brand, new_logo)], confirmer)` → 一次 `confirm_batch(bindings=[(str(brand.id), new_logo)])`；失败 → rollback + `50220` | `confirm_batch` 成功后 `commit_after_oss_confirm`；commit 失败 → `50020` | commit 成功后尽力删除 `old_logo`（若非 null） |
| `new_logo` 为 null 且 `old_logo` 非 null | 否 | 清空 `logo_oss_id` 并更新文案后 commit | commit 成功后尽力删除 `old_logo` |
| `new_logo` 为 null 且 `old_logo` 已为 null | 否 | 仅文案 commit | 否 |

「尽力删除」：调用生成域 OSS deleter（单对象 delete 或等价）；**失败只打日志（含 brand_id / old oss_id），不抛给调用方、不回滚、不将本接口改为错误码。** 不得使用会 `rollback` 并返回 `50221` 的「删除失败即失败」路径。

### 5.3 其它规则

- 生成域禁止单对象 `confirm`；`confirm_batch` 的 `bizId` 使用目标品牌 `geo_brand.id`（品牌行已存在；换 Logo 路径先独立 `flush` 再经 `confirm_oss_entities` 编排）。
- 不创建 `geo_brand_kb_task`。
- 不修改知识项、素材、图片库数据。
- `stamp_updated_by` / 租户字段策略与同模块写接口一致。

## 6. 错误码

| code | HTTP | 说明 |
| --- | --- | --- |
| `40400` | 200 或模块惯例 | 项目不可见 / 无目标品牌 |
| `40012` | 200 或模块惯例 | 同项目品牌名称重复 |
| `422` / 既有参数码 | 422 | 缺字段、空名称、介绍超长/为空、`logo_oss_id` 非 null 但空串等 |
| `50220` | 502 | 新 Logo OSS `confirm_batch` 失败 |
| `50020` | 500 | `confirm_batch` 成功但 commit 失败（需对账） |

不因旧 Logo 删除失败新增错误码。

## 7. 测试要求

至少覆盖：

1. GET：返回目标品牌形象字段；无目标品牌 → `40400`；跨租户 → `40400`。
2. PUT：更新名称与介绍；`logo_oss_id` 不变时不调用 confirmer / delete。
3. PUT：更换 Logo → 调用 `confirm_batch`（bindings 单元素）+ commit 后调用 delete(旧)；响应为新 `logo_oss_id`；不得调用单对象 `confirm`。
4. PUT：`logo_oss_id=null` 清空 → 库为 null，并对旧 id 调用 delete。
5. PUT：`confirm_batch` 失败 → `50220`，库未改。
6. PUT：旧 delete 失败 → 接口仍 `code=0`，库已是新值。
7. PUT：重名 → `40012`。
8. PUT：介绍空/超 500 → 校验失败。
9. PUT 后 GET 一致；不写入任何知识项版本/任务。

## 8. 文档与收口

实现交付时同步：

- 本目录 `PLAN.md` 任务勾选
- [`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md)：§2.2 移除「品牌形象独立维护 API」排除；路由表登记 profile
- [`../../API接口文档.md`](../../API接口文档.md)：新增 profile 章节，更新接口数量
- [`../../FEATURE_CHANGES.md`](../../FEATURE_CHANGES.md)
- 可选重导 [`../../apifox/geo-generate.openapi.json`](../../apifox/geo-generate.openapi.json)

## 9. 验收清单

- [ ] GET/PUT 契约与 §4–§5 一致
- [ ] 旧 Logo 删除失败不导致保存失败
- [ ] 不返回 URL、不联动知识项、无新 migration
- [ ] 测试 §7 通过
- [x] 主 SPEC / API 文档 / FEATURE_CHANGES 已更新

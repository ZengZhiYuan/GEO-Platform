# 生成域 OSS 确认统一 confirm-batch · 规格说明书

> 日期：2026-08-06  
> 状态：已落地（代码与文档已于 2026-08-06 同步）
> 关联：[`../2026-08-05-生成域OSS确认与删除/SPEC.md`](../2026-08-05-生成域OSS确认与删除/SPEC.md)（本主题修订其生成域确认编排；不改报告侧）

## 1. 背景与目标

AI 中台弃用单对象 `POST /resource/oss/v2/business/confirm`，统一使用 `POST /resource/oss/v2/business/confirm-batch`。

当前生成域：

| 路径 | 现状 |
| --- | --- |
| 图片创建 | 已走 `confirm_batch` |
| 素材创建 | 经 `confirm_oss_entity` 调单对象 `confirm` |
| 品牌 Logo（PUT profile） | 同上 |

目标：生成域**全部** OSS 业务确认只调用 `confirm_batch`；素材 / Logo / 图片共用同一编排函数，禁止再走 `/confirm`。

## 2. 范围

### 2.1 包含

- 将 `confirm_oss_entity` 替换为统一的 `confirm_oss_entities`（名称以实现为准，语义如下）
- 素材创建、品牌 Logo 换新、图片批量创建均调用该编排
- 生成域测试与 fake 断言改为 `confirm_batch`；禁止断言或依赖单对象 `confirm`
- 同步修订：本主题 SPEC/PLAN、旧 OSS SPEC 生成域编排段、品牌知识库 API SPEC 相关句、`FEATURE_CHANGES.md`、生成域 API 文档中「素材单对象 confirm」表述

### 2.2 不包含

- 报告侧 `reports/storage.py` 与 `OSSClient.confirm`（仍可保留给报告；本主题不改其行为）
- 删除 `/confirm` 客户端方法或上游兼容层
- `delete` / `delete-batch` 行为变更
- 前端直传 upload
- 错误码新增（沿用 `50220` / `50020`）

## 3. 决策记录

| 决策 | 结论 |
| --- | --- |
| 范围 | **仅生成域**；报告侧暂不动 |
| 编排 | **统一函数**：素材 / Logo / 图片均走同一 batch 编排（方案 C / 方案 1） |
| 单条确认 | `bindings` 长度为 1 的 `confirm_batch`，不回退 `/confirm` |
| `OSSClient.confirm` | 保留供报告侧；生成域业务代码与测试不得调用 |
| 错误码 | 不变：`confirm_batch` 失败 → `50220` + rollback；其后 commit 失败 → `50020` |
| 品牌 Logo | `bizId=brand.id`，`ossId=logo_oss_id`（与现网一致） |

## 4. 编排契约

### 4.1 `confirm_oss_entities`

模块：`backend/app/geo_generate/services/oss_confirmation.py`

```text
confirm_oss_entities(db, *, items: Sequence[tuple[entity, oss_id]], confirmer) -> None
```

行为：

1. 对 `items` 中每个 `entity` 执行 `db.add(entity)`（已 add 的幂等无害）。
2. `db.flush()` 分配 / 确认主键。
3. 一次 `confirmer.confirm_batch(bindings=[(str(entity.id), oss_id), ...])`。
4. 任一步异常：`db.rollback()`，抛 `BusinessException(code=50220, status_code=502, message="OSS 业务确认失败")`。

约束：

- `items` 长度必须在 `1..50`（与 `OSSClient.confirm_batch` 一致）；越界由 `confirm_batch` 本地失败并映射为 `50220`，或不发起 HTTP 的等价失败。
- **禁止**在本函数或生成域调用方使用 `confirmer.confirm(...)`。
- `commit_after_oss_confirm` **不变**；调用方在本函数成功后再 commit。

删除旧 API：`confirm_oss_entity` 删除（不保留薄封装调 `/confirm`）。

### 4.2 调用方

| 调用方 | `items` | 备注 |
| --- | --- | --- |
| `create_material` | `[(material_row, payload.oss_id)]` | 创建后仍 `commit_after_oss_confirm` |
| `update_brand_profile`（换 Logo） | `[(brand, new_logo)]` | **保持**现有：先独立 `flush` 把 `IntegrityError` 映射为 `40012`，再调本函数；本函数内再次 flush 无副作用 |
| `create_images` | `[(row, row.oss_id), ...]` | 请求级校验（品牌/分组/oss 去重/`fileList` 1..50）仍在 service 内；去掉内联 try/`confirm_batch`，改调本函数 |

### 4.3 流程（统一）

```text
业务校验与组行
→ confirm_oss_entities（add → flush → confirm_batch）
→ commit_after_oss_confirm
```

图片成功响应契约不变（仅 `items`，无部分成功）。

## 5. 与旧规格的关系

[`../2026-08-05-生成域OSS确认与删除/SPEC.md`](../2026-08-05-生成域OSS确认与删除/SPEC.md)：

- §6.2「素材创建（单对象 confirm）」由本主题废止，改为「单条亦走 confirm_batch」。
- §8 测试条「素材创建仍调 confirm」改为「素材 / Logo / 图片均只调 confirm_batch，且不得调用 confirm」。
- §5.1 `OSSClient.confirm` 仍可为报告侧保留；文中「生成域素材真实单对象 confirm」表述删除或改为指向本主题。

品牌知识库 API SPEC 中「素材单对象 confirm / 图片 confirm_batch」对照句改为「生成域统一 confirm_batch」。

## 6. 测试要求

Red-Green；SQLite + fake OSS；禁止打真实中台。

1. **编排单元**（`test_oss_confirmation.py`）：
   - 成功：只调用一次 `confirm_batch`，`bindings` 与 flush 后 id 一致；**不**调用 `confirm`。
   - 失败：`confirm_batch` 抛错 → `50220`，行回滚。
   - 多实体：一次 `confirm_batch`，bindings 长度 = items 长度。
2. **素材 API**：创建成功断言 `confirm_batch` 一次（bindings 单元素）；失败回滚语义不变。
3. **Profile API**：换 Logo 断言 `confirm_batch`；confirm 失败 → `50220` 且库未改；不换 Logo 仍不调 confirmer。
4. **图片 API**：既有 `confirm_batch` 用例保持；实现改为走公共编排后行为不变（仍可断言 `confirm` 未被调用）。

## 7. 文档与验收

实现完成后：

- 本目录 `SPEC.md` / `PLAN.md` 齐全
- 更新旧 OSS SPEC 生成域编排与测试要求
- 更新 [`../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`](../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md) 相关句
- 更新 [`../FEATURE_CHANGES.md`](../FEATURE_CHANGES.md)
- 更新 [`../API接口文档.md`](../API接口文档.md) 中素材/Logo「单对象 confirm」表述（若有）
- 相关 pytest 通过并按实际输出汇报

## 8. 非目标与风险

- 报告侧若上游也强制弃用 `/confirm`，另开主题改造 `storage.py`，不在本范围静默改动。
- confirm 成功后 commit 失败的对账项（`50020`）语义不变。

# 生成域 OSS 确认与删除 · 规格说明书

## 1. 背景与目标

品牌知识库素材与图片由**前端直传** AI 中台 OSS，拿到 `ossId` 后调用 GEO 创建接口。后端在落库后调用 OSS 业务确认，将 `ossId` 绑定到业务记录；删除时先调用 OSS 批量删除受理，再软删业务行。

报告侧已有 `OSSClient`（login / upload / confirm）与 `OSS_*` 配置。本主题在同一客户端上补齐 `confirm-batch`、`delete-batch`，并将图片创建从「逐张 confirm + 部分成功」改为「一次 confirm-batch + 整批原子」。生成域与报告侧共用 `OSS_*` 与同一 `get_oss_client()`（配置合并见 [`../2026-08-06-生成域OSS配置合并/SPEC.md`](../2026-08-06-生成域OSS配置合并/SPEC.md)）。

外部契约依据：本目录 [`./AI中台.apifox.json`](./AI中台.apifox.json)（`auth/login` / `upload` / `confirm` / `confirm-batch` / `delete-batch`）。已对照导出内容核对：

- `confirm-batch`：请求体 `purposeCode` / `bizService` / `bizType` / `fieldCode` 均必填，`bindings[]`（`{bizId, ossId}`）上限 50；200 响应为 `RVoid`，无逐条成败明细。
- `delete-batch`：请求体 `purposeCode` / `ossIds` 均必填，`ossIds` 上限 50；200 响应 `data` 含 `acceptedIds` / `alreadyDeletingIds` / `alreadyDeletedIds`。

与 §5.2 / §5.3 一致。

关联规格：

- [`../品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`](../品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md) §3.0 / MAT-001A / MAT-024 / IMG-012 / IMG-013 / CMP-012（业务需求真源）
- [`../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`](../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md) §5（OSS 上传与确认）、§9（图片）
- 监测侧报告 OSS：`docs/superpowers/specs/2026-07-29-periodic-report-oss-storage-design.md`（背景参考，不改报告行为）

## 2. 范围

### 2.1 包含

- 扩展 `backend/app/geo_monitoring/reports/oss_client.py`：
  - 保持 `confirm`
  - 新增 `confirm_batch`
  - 新增 `delete_batch`；`delete` / `delete_many` 薄封装到 `delete_batch`
- 生成域依赖注入：`get_oss_confirmer` / `get_oss_deleter` 使用与报告侧共用的 `get_oss_client()`（`OSS_*`）
- 素材创建：经 `confirm_oss_entities` 走 `confirm_batch`（bindings 单元素）；生成域禁止单对象 `/confirm`（见 [`../2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md`](../2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md)）
- 品牌 Logo（PUT profile 换新）：同上，单条 `confirm_batch`（`bizId=brand.id`）
- 图片创建：一次 `confirm_batch`，整批成功或整批失败（共用 `confirm_oss_entities` 编排）
- 素材/图片/竞品关联图片删除：真实 `delete-batch`
- Schema：`ImageDelete.image_ids` 上限 `100 → 50`
- 同步更新品牌知识库 API SPEC、`FEATURE_CHANGES.md`、`.env.example`、生成域 API 文档 / OpenAPI（实现阶段）

### 2.2 不包含

- 前端直传 upload 实现（仍由前端调 AI 中台）
- 报告侧 upload / confirm 行为变更
- 生成域自建平行 OSS HTTP 栈
- `confirm-batch` 按条部分成功（上游无逐条成败明细时不做）
- 删除超过 50 时服务端自动切块
- OSS 物理删除完成态轮询 / 回调

## 3. 决策记录（产品确认）

| 决策 | 结论 |
| --- | --- |
| 多文件确认 | 调用 `POST .../confirm-batch`，禁止循环单对象 `confirm` |
| 图片批量失败语义 | **整批原子**：失败则全部回滚，无 `items`/`failed` 部分成功 |
| confirm 业务字段 | 与报告相同：`bizService=geoService`，`bizType=geo-document`，`fieldCode=oss_id`，`purposeCode=geo-document` |
| `bizId` | 上传文件对应的**业务记录主键**（素材/图片 flush 后的 id） |
| 删除批量上限 | API 收紧为单次最多 50；一次请求对应一次 `delete-batch` |
| 配置形态 | 报告与生成共用 `OSS_*` 账号与同一 `get_oss_client()` |
| 本轮接口 | 打通 `confirm`、`confirm-batch`、`delete-batch` |

## 4. 配置

报告与生成共用：

| 键 | 说明 |
| --- | --- |
| `OSS_BASE_URL` | AI 中台 baseUrl |
| `OSS_CLIENT_ID` | clientid |
| `OSS_USERNAME` | 登录用户名 |
| `OSS_PASSWORD` | 登录密码（SecretStr） |
| `OSS_RSA_PUBLIC_KEY` | 登录 RSA 公钥 |
| `OSS_TENANT_ID` | 默认 `000000` |
| `OSS_CONNECT_TIMEOUT_SECONDS` | 连接超时 |
| `OSS_READ_TIMEOUT_SECONDS` | 读写超时 |
| `OSS_TOKEN_SAFETY_WINDOW_SECONDS` | token 提前失效窗口 |
| `OSS_UPLOAD_PURPOSE_CODE` | 默认 `geo-document`（Apifox：只能填此值） |

生产 `APP_ENV=prod`：`OSS_BASE_URL` 与账号五项（client/username/password/rsa；tenant 可默认）必填；公钥须通过既有可解析校验。非生产：公钥非空时同样校验。

`.env.example` 与 Nacos 配置模板同步列出上述键；禁止把真实密码/私钥写入仓库。不再使用 `GEO_GENERATE_OSS_*`。

## 5. OSSClient 契约

客户端类复用；生成域与报告共用 `get_oss_client()` 进程级单例（含 token 缓存）。

### 5.1 已有：`confirm`

`POST {baseUrl}/resource/oss/v2/business/confirm`

```json
{
  "bizId": "<业务id>",
  "bizService": "geoService",
  "bizType": "geo-document",
  "fieldCode": "oss_id",
  "ossIds": ["<ossId>"],
  "purposeCode": "geo-document"
}
```

### 5.2 新增：`confirm_batch`

`POST {baseUrl}/resource/oss/v2/business/confirm-batch`

```json
{
  "purposeCode": "geo-document",
  "bizService": "geoService",
  "bizType": "geo-document",
  "fieldCode": "oss_id",
  "bindings": [
    { "bizId": "<业务id>", "ossId": "<ossId>" }
  ]
}
```

- `bindings` 长度必须 `1..50`；否则本地抛 `OSSUnrecoverableError`，不发起 HTTP。
- 鉴权头与现有一致：`clientid`、`Authorization: Bearer`；登录 / 401 刷新 / 5xx 重试规则不变。
- 成功：HTTP 2xx 且业务 `code == 200`。

### 5.3 新增：`delete_batch` / `delete` / `delete_many`

`POST {baseUrl}/resource/oss/v2/business/delete-batch`

```json
{
  "purposeCode": "geo-document",
  "ossIds": ["<ossId>", "..."]
}
```

- `ossIds` 长度必须 `1..50`；否则本地不可恢复错误。
- 成功判定同 §5.2（HTTP 2xx + `code == 200`）。响应中的 `acceptedIds` / `alreadyDeletingIds` / `alreadyDeletedIds` **不**做逐条业务校验；非 200 即整批失败。
- `delete(oss_id=...)` → `delete_batch([oss_id])`；`delete_many(oss_ids=...)` → `delete_batch(oss_ids)`。

### 5.4 安全与日志

不记录登录体、密码、token、`Authorization` 或完整上游响应。允许记录步骤名、业务 `code`、受控 `msg` 摘要、`biz_id` / `oss_id`、trace 头。

## 6. 生成域编排

### 6.1 依赖注入

```text
get_oss_confirmer() → get_oss_client()
get_oss_deleter()   → get_oss_client()
```

测试继续 override；默认实现连接真实客户端，自动化测试必须注入 fake，不得打真实 OSS。

### 6.2 素材创建（confirm-batch 单条）

```text
校验 → 创建行 → confirm_oss_entities([(material, oss_id)]) → commit
```

（`confirm_oss_entities` 内：add → flush → confirm_batch(bindings=[(str(material.id), oss_id)])）

- confirm_batch 失败：`50220`，回滚
- confirm_batch 成功后 commit 失败：`50020`（对账）

生成域不得调用单对象 `/confirm`；报告侧 `confirm` 不在本变更范围。

### 6.3 图片创建（批量原子）

```text
请求级校验（品牌/分组/oss_id 去重，fileList 1..50）
→ 同一事务创建全部 KbImage 并 flush
→ confirm_batch(bindings=[{biz_id: image.id, oss_id}, ...])
→ 成功则一次 commit；失败则整批 rollback → 50220
→ commit 失败 → 50020
```

**行为变更（相对品牌知识库 API SPEC 原 §5/§9）：**

- 不再逐张独立短事务、不再循环单 `confirm`
- 不再返回 `code=0` 且带 `failed[]` 的部分成功
- 成功响应 `data` 仅含全部成功项（如 `items: [{oss_id, image_id, file_name}, ...]`）；失败为整请求业务错误

### 6.4 删除

编排保持「先 OSS 删除受理，再软删并 commit」：

- 素材单删：`delete(oss_id)` → `delete-batch` 单元素
- 图片批量删：`delete_many(oss_ids)`；`image_ids` 上限 **50**
- 竞品删除关联图片：收集该竞品全部活动图片 `oss_id` 后一次 `delete_many`；若数量 **>50**，在调用 OSS 前返回明确校验/业务错误（建议 `422`），**不切块、不静默截断**

OSS 删除失败：`50221` 回滚；commit 失败：`50021`。

## 7. API 契约变更摘要

| 项 | 原 | 新 |
| --- | --- | --- |
| 图片创建 OSS | 逐张 `confirm`，允许部分成功 | 一次 `confirm_batch`，整批原子 |
| 图片创建响应 | `items` + `failed` | 成功仅 `items`；失败整请求错误码 |
| `image_ids` | `1..100` | `1..50` |
| OSS delete 客户端 | TODO / NotImplemented | 真实 `delete-batch` |

错误码沿用：`50220` / `50221` / `50020` / `50021` / `422`（含 `image_ids` 超 50）。

## 8. 测试要求

采用与改动相称的 Red-Green 测试（SQLite + fake HTTP / dependency override）：

1. **OSSClient**：`confirm_batch` / `delete_batch` 路径、headers、body 字段；401 刷新一次；业务码非 200 不重试；bindings/ossIds 为空或 >50 本地失败。
2. **配置**：`OSS_*` 可读；prod 缺项 fail-fast；`get_oss_confirmer` / `get_oss_deleter` 与 `get_oss_client()` 为同一实例。
3. **图片创建**：整批成功只调一次 `confirm_batch`；失败无残留行、不调用单对象 `confirm`。
4. **素材 / Logo / 图片 OSS 确认**：生成域只调 `confirm_batch`（素材 / Logo 为 bindings 单元素），**不得**调用单对象 `confirm`；报告侧不在本测试范围。
5. **删除**：`delete_many` 发出 `delete-batch`；`image_ids` >50 → `422`。
6. 删除或改写原「部分成功」用例，改为整批失败语义。

禁止默认测试路径连接真实 AI 中台。

## 9. 文档与验收

实现完成后：

- 需求说明书 [`../品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`](../品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md) 已先按本主题修订（§3.0 等）；实现若再变须同步回写
- 更新 [`../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`](../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md) §5 / §9 / 相关验收条
- 更新 [`../FEATURE_CHANGES.md`](../FEATURE_CHANGES.md)
- 更新 [`../API接口文档.md`](../API接口文档.md) 与 `../apifox/geo-generate.openapi.json`（若导出脚本覆盖）
- 更新 `.env.example`
- 本目录补齐 `PLAN.md` 后再编码
- 运行本主题相关 pytest，按实际输出汇报

## 10. 非目标与风险

- **分布式事务**：confirm/delete 成功后 DB commit 失败仍可能产生对账项（既有 `50020`/`50021`），本主题不引入补偿任务。
- **delete-batch 异步**：AI 中台说明实际 OSS 删除由异步任务执行；业务侧以受理成功（`code==200`）为准推进软删。
- **fieldCode**：Apifox 示例值为占位 `fieldCode`；本规格采用报告已联调的 `oss_id`。若联调失败，单独变更本规格后再改代码。

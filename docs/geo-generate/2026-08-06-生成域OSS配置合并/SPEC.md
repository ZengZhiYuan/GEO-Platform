# 生成域 OSS 配置合并 · 规格说明书

## 1. 背景与目标

生成域素材/图片的 OSS confirm / delete 曾使用独立账号配置 `GEO_GENERATE_OSS_*`，与报告侧 `OSS_*` 凭证分离、token 缓存隔离。实际部署中双方共用同一 AI 中台账号，独立配置多余且增加生产 fail-fast 与运维成本。

**目标：** 删除 `GEO_GENERATE_OSS_*`，生成域与报告侧统一使用既有 `OSS_*` 配置与同一进程级 `OSSClient`（含 token 缓存）。

关联既有规格：[`../2026-08-05-生成域OSS确认与删除/SPEC.md`](../2026-08-05-生成域OSS确认与删除/SPEC.md)（本主题废止其中「独立账号 / 独立 token 缓存」决策；confirm/delete HTTP 契约不变）。

## 2. 范围

### 2.1 包含

- 删除 Settings / `.env.example` / Nacos 模板中的全部 `GEO_GENERATE_OSS_*`
- 删除生成域独立 OSS 工厂与单例（`build_geo_generate_oss_client_from_settings`、`get_geo_generate_oss_client`、`configure_geo_generate_oss_client_factory` 及对应进程级状态）
- `get_oss_confirmer` / `get_oss_deleter` 改为返回 `get_oss_client()`
- 同步测试、`README`、`FEATURE_CHANGES.md`、既有生成域 OSS SPEC 中的配置表述与交叉引用

### 2.2 不包含

- OSS HTTP 契约（login / confirm / confirm-batch / delete-batch）变更
- 报告侧 upload / confirm 业务行为变更
- 对已废弃环境变量的读取回退或启动警告
- 素材/图片业务 API 字段变更

## 3. 决策

| 决策 | 结论 |
| --- | --- |
| 账号来源 | 仅 `OSS_CLIENT_ID` / `OSS_USERNAME` / `OSS_PASSWORD` / `OSS_RSA_PUBLIC_KEY` / `OSS_TENANT_ID` |
| 客户端实例 | 生成域与报告共用 `get_oss_client()`（同一单例、同一 token 缓存） |
| 兼容策略 | 不保留 `GEO_GENERATE_OSS_*` 回退；部署侧改为只配 `OSS_*` |
| 生产 fail-fast | 仍以既有报告侧 `OSS_*` 必填校验为准；不再额外校验生成域独立键 |

## 4. 配置（合并后）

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
| `OSS_UPLOAD_PURPOSE_CODE` | 默认 `geo-document` |

生产 `APP_ENV=prod`：`OSS_BASE_URL` 与账号五项（client/username/password/rsa；tenant 可默认）必填；公钥须通过既有可解析校验。非生产：公钥非空时同样校验。

## 5. 接线

- `backend/app/geo_generate/api/deps.py`：`get_oss_confirmer` / `get_oss_deleter` → `get_oss_client()`
- `backend/app/geo_monitoring/reports/oss_client.py`：移除生成域专用工厂与单例；保留 `get_oss_client` / `configure_oss_client_factory` / `reset_oss_client_factory`
- 测试注入：继续用 FastAPI `dependency_overrides` 或 `configure_oss_client_factory`

## 6. 验收

1. Settings 无 `GEO_GENERATE_OSS_*`；prod 缺生成域独立键不再报错；缺 `OSS_*` 仍 fail-fast。
2. `get_oss_confirmer()` / `get_oss_deleter()` 与 `get_oss_client()` 为同一实例（默认工厂路径）。
3. 既有素材/图片 confirm、delete 相关测试通过；配置与 OSS 客户端专项测试更新并通过。
4. `.env.example`、`README`、本主题与既有 OSS SPEC、`FEATURE_CHANGES.md` 表述一致，无残留「生成域独立 OSS 账号」作为当前事实。

## 7. 文档同步

- 本目录 `SPEC.md`（本文件）；实现前另写 `PLAN.md`
- 修订 [`../2026-08-05-生成域OSS确认与删除/SPEC.md`](../2026-08-05-生成域OSS确认与删除/SPEC.md) 配置与客户端隔离表述
- 交叉引用处（品牌知识库 API SPEC、需求说明书配置段等）改为共用 `OSS_*`
- 追加 `FEATURE_CHANGES.md` 条目

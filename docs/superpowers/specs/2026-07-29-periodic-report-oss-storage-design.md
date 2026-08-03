# 周期报告与 OSS 存储设计

> 日期：2026-07-29  
> 状态：需求与设计已确认  
> 范围：报告生成、周期调度、`geo_report`、OSS 上传确认、报告中心查询  
> 外部契约来源：用户提供的 `oss联调接口.postman_collection.json`

## 1. 背景

当前报告链路具有以下约束：

- 报告按单个 `run_id` 构建，只能表达单次 Run 的数据。
- `geo_report.run_id`、`relative_storage_path` 均为非空。
- 报告文件写入本地 `REPORT_STORAGE_DIR`。
- APScheduler 只同步数据库中的监测计划，没有周报、月报、季报和年报任务。
- 页面时间筛选已经使用 `daily_latest`：在项目时间范围内按自然日选择每日最新可用 Run。
- 当前报告的 `build_report_context(db, run_id)` 未复用跨 Run 的页面时间范围 scope。

本次目标是在保留现有报告渲染能力的基础上，增加四类自然周期报告，并将所有新报告统一改为 OSS-only 存储。

## 2. 已确认需求

### 2.1 周期任务

- 系统固定注册四个全局周期任务，不为每个项目创建四条配置记录。
- 任务扫描 `status='active' AND is_deleted=false` 的项目。
- 统一使用 `Asia/Shanghai` 时区。
- 固定触发时间：
  - 周报：每周一 02:00。
  - 月报：每月 1 日 03:00。
  - 季报：每季度首月 1 日 04:00。
  - 年报：每年 1 月 1 日 05:00。
- 每个周期报告只生成 PDF。
- 周期内没有可用分析数据时，不创建 `geo_report`，只记录 `skipped/no_data` 日志。

### 2.2 数据口径

- 周期报告只使用时间范围筛选。
- 包含全部启用平台和全部监测问题。
- 使用与页面相同的 `daily_latest` Run 选择规则。
- 周期报告不绑定具体 Run，`run_id=NULL`。
- 不保存实际选中的 `run_ids` 快照；单报告任务执行时重新按周期查询。
- 因晚到数据或数据删除，同一失败报告稍后重试时内容可能变化。

### 2.3 OSS

- 所有新报告统一 OSS-only，包括手工单 Run 报告和周期报告。
- `geo_report` 只保存 OSS 返回的 `oss_id`，不保存 URL、token、上传批次 ID 或凭证。
- OSS 业务确认使用：
  - `bizId = geo_report.id`
  - `fieldCode = "oss_id"`
  - `ossIds = [geo_report.oss_id]`
- 三个接口只有在 HTTP 2xx 且响应体 `code=200` 时才算业务成功。
- 上传和确认使用全系统共用的 OSS 服务账号。
- token 按 `expire_in` 缓存，401 时重新登录。
- 临时错误最多自动重试 3 次并指数退避。
- 上传成功后立即保存 `oss_id`；确认失败只重试 `confirm`，不重复上传。

### 2.4 文件生命周期

- 新报告不保留本地文件。
- 历史本地报告不强制迁移 OSS，继续保留原下载能力。
- 本期不实现 OSS 下载或 URL 返回。
- 新 OSS-only 报告的现有下载入口暂不可返回文件。
- 删除和过期清理只软删除 `geo_report`，不删除 OSS 对象。

## 3. 目标与非目标

### 3.1 目标

- 提供周、月、季、年四类固定周期任务。
- 让周期报告与页面相同时间范围的默认全量视图使用同一数据 scope。
- 统一手工报告和周期报告的 OSS 上传、业务确认与失败恢复链路。
- 保证同项目、同类型、同周期只生成一份报告。
- 保持项目间失败隔离，不在调度进程或数据库长事务中执行 PDF 与 OSS 调用。
- 为报告中心提供项目级分页查询。

### 3.2 非目标

- 不提供用户可配置的周期报告计划。
- 不保存或恢复周期报告实际使用的 `run_ids` 快照。
- 不实现 OSS 下载、预览 URL、删除或解绑。
- 不把历史本地报告批量迁移到 OSS。
- 不调整现有 HTML 预览的对外行为。
- 不执行未经用户显式授权的真实 OSS smoke。

## 4. 方案选择

采用“四个全局 Cron + 批次 Actor + 单报告 Actor”：

```text
四类 Cron
  -> 周期报告批次 Actor
  -> 项目筛选、数据检查、幂等建档
  -> 单报告 Actor
  -> 周期数据查询、PDF 渲染
  -> OSS 登录/上传/确认
  -> completed
```

未采用以下方案：

- Cron 直接扫描项目：组件更少，但项目规模增大后会让调度进程承担批量数据库操作。
- Cron 同步生成并上传：PDF 和外部请求会阻塞调度器，且项目间失败不能充分隔离。
- 每项目四条动态计划：任务数量随项目数增长，且与“系统固定四个任务”的已确认需求冲突。

## 5. 组件与职责

### 5.1 APScheduler

直接在系统调度入口注册四个固定任务，不写入 `geo_monitor_schedule`。

每个任务只计算上一个自然周期并投递相应的批次 Actor，不查询报告数据、不渲染 PDF、不调用 OSS。

### 5.2 周期报告批次 Actor

批次 Actor 接收 `report_type`、`period_start` 和 `period_end`，负责：

1. 校验报告类型与自然周期边界。
2. 查询全部有效项目：`status='active' AND is_deleted=false`。
3. 为每个项目解析与页面相同的时间范围 scope。
4. 无可用数据时记录 `skipped/no_data`，不创建报告。
5. 通过数据库唯一约束幂等创建或复用报告记录。
6. 已完成的报告跳过；待执行或失败报告投递单报告 Actor。
7. 记录扫描、跳过、创建、复用和入队失败计数。

并发批次或调度器重复触发时，数据库唯一约束是最终幂等边界。

### 5.3 单报告 Actor

单报告 Actor 同时服务手工单 Run 报告和周期报告：

1. 认领报告并置为 `generating`。
2. 按 `report_type` 选择单 Run 或周期上下文构建入口。
3. 在数据库事务外完成 PDF 或其它手工请求格式的渲染。
4. 当 `oss_id` 为空时上传文件，并在获得 `ossId` 后立即短事务落库。
5. 使用报告 ID 和 `oss_id` 调用业务确认接口。
6. 确认成功后置为 `completed` 并填写 `completed_at`。
7. 按重试策略处理临时错误，重试耗尽后置为 `failed`。

## 6. 周期和数据范围

周期统一使用 `Asia/Shanghai`，采用左闭右开边界：

| 类型 | 数据范围 |
| --- | --- |
| 周报 | `[上周一 00:00, 本周一 00:00)` |
| 月报 | `[上月 1 日 00:00, 本月 1 日 00:00)` |
| 季报 | `[上季度首日 00:00, 本季度首日 00:00)` |
| 年报 | `[上年 1 月 1 日 00:00, 本年 1 月 1 日 00:00)` |

周期上下文构建必须复用页面既有 scope 单一事实来源：

- `project_id` 为当前项目。
- `run_id=None`。
- `start_at=period_start`。
- `end_at=period_end`。
- 按项目自然日选择每日最新可用 Run，即 `daily_latest`。
- Prompt 集版本、`collection_source` 和 anchor Run 规则与页面一致。
- 可加总的确定性指标按选中 Run 集合重算。
- 不可加总的洞察字段只取页面规则确定的 anchor Run。
- 全部启用平台和全部监测问题参与聚合。

不得复制一套相似的周期选 Run 逻辑。现有单 Run `build_report_context(db, run_id)` 保留，同时增加按项目和时间范围构建报告上下文的入口。

报告不保存 `run_ids` 快照，因此以单报告 Actor 实际执行时解析出的 scope 为准。任务重试时若数据发生变化，允许重新生成不同内容。

## 7. `geo_report` 设计

### 7.1 字段变化

| 字段 | 变化与语义 |
| --- | --- |
| `run_id` | 改为可空；单 Run 报告填写，周期报告为 `NULL` |
| `report_type` | 新增非空字段：`single_run/weekly/monthly/quarterly/yearly`；历史数据回填 `single_run` |
| `period_start` | 新增可空字段；周期报告必填 |
| `period_end` | 新增可空字段；周期报告必填且大于 `period_start` |
| `oss_id` | 新增可空字符串字段；上传成功后立即填写 |
| `relative_storage_path` | 改为可空；仅用于历史本地报告 |
| `format` | 保留；周期报告固定为 `pdf`，手工报告保留既有格式能力 |
| `file_name` | 保留 |
| `file_size` | 保留，记录生成字节大小 |
| `checksum` | 保留，记录生成内容校验值 |
| `error_message` | 保留，只保存脱敏错误摘要 |
| `completed_at` | 保留，仅在 OSS 业务确认成功后填写 |

不新增 `oss_url`、`upload_batch_id`、token 或凭证字段。

### 7.2 数据约束

报告类型必须满足：

- `single_run`：`run_id` 非空，周期字段为空。
- `weekly/monthly/quarterly/yearly`：`run_id` 为空，周期字段非空，`format='pdf'`。

周期报告唯一约束：

```text
UNIQUE(project_id, report_type, period_start, period_end, format)
```

单 Run 报告的周期字段为 `NULL`，不受该约束限制。

软删除的周期报告仍占用该唯一键。后续重复批次应识别并跳过该记录，不自动复活或重新上传，以免用户删除后又被后台任务恢复。

### 7.3 状态

继续复用现有四种状态：

| 状态 | 含义 |
| --- | --- |
| `pending` | 已建档，等待执行 |
| `generating` | 正在查询、渲染、上传或确认 |
| `completed` | OSS `confirm` 已成功 |
| `failed` | 不可恢复失败或自动重试耗尽 |

断点规则：

- `oss_id IS NULL`：尚未确认上传成功，重试时重新生成并上传。
- `oss_id IS NOT NULL` 且状态未完成：上传已经成功，只重试 `confirm`。
- `completed_at` 不得早于 OSS 业务确认成功。

## 8. OSS 客户端

### 8.1 配置

至少提供以下运行时配置：

- `OSS_BASE_URL`
- `OSS_CLIENT_ID`
- `OSS_LOGIN_ENCRYPTED_BODY`
- OSS 连接、读取和总超时时间

生产环境缺少必需配置时 fail-fast。自动化测试使用 mock 配置和 mock HTTP。

### 8.2 登录

```http
POST /auth/login
Content-Type: application/json
clientid: <configured client id>
```

请求体使用运行时提供的加密登录体。成功必须同时满足：

- HTTP 2xx。
- 响应体 `code=200`。
- `data.access_token` 非空。
- `data.expire_in` 可用于计算有效期。

token 在 worker 进程内缓存，并预留过期安全窗口。同一进程并发刷新时使用锁。收到 401 后清除缓存、重新登录，并对当前请求重试一次。

### 8.3 上传

```http
POST /resource/oss/v2/business/upload?purposeCode=geo-document
Content-Type: multipart/form-data
clientid: <configured client id>
Authorization: Bearer <access token>
```

报告内容从内存字节上传，不写入报告存储目录；周期报告固定为 PDF，手工单 Run 报告仍可使用既有格式。成功必须同时满足：

- HTTP 2xx。
- 响应体 `code=200`。
- `data.ossId` 非空。

获得 `ossId` 后立即以短事务保存到 `geo_report.oss_id`。

### 8.4 业务确认

```http
POST /resource/oss/v2/business/confirm
Content-Type: application/json
clientid: <configured client id>
Authorization: Bearer <access token>
```

请求体：

```json
{
  "bizId": "<geo_report.id>",
  "bizService": "geoService",
  "bizType": "geo-document",
  "fieldCode": "oss_id",
  "ossIds": ["<geo_report.oss_id>"],
  "purposeCode": "geo-document"
}
```

HTTP 2xx 且响应体 `code=200` 后才能把报告标记为 `completed`。

## 9. 重试、事务与错误处理

- PDF 渲染和三个外部 OSS 请求不得位于数据库长事务中。
- 网络超时、连接错误、HTTP 5xx 等临时错误最多重试 3 次，指数退避。
- 401 先刷新 token，再对当前请求重试一次。
- 其它 HTTP 4xx 和业务 `code != 200` 视为不可恢复错误，不进行无意义重试。
- 上传前失败：`oss_id` 为空，重试时重新生成并上传。
- 上传后、确认前失败：保留 `oss_id`，只重试确认。
- 重试耗尽后置为 `failed`，保留脱敏错误摘要。
- 已完成的周期报告重复触发时直接跳过。
- 删除和过期清理只软删除元数据，不调用 OSS 删除。

无法消除的异常窗口：上传接口成功后、`oss_id` 提交数据库前若进程崩溃，可能产生未关联的 OSS 孤儿文件。当前外部契约没有幂等上传键、查询或删除接口，只能通过收到上传响应后立即落库降低概率。

## 10. API 设计

### 10.1 项目报告中心

新增：

```http
GET /api/geo-monitoring/projects/{project_id}/reports
```

支持：

- `page`
- `page_size`
- `report_type`
- `status`
- `start_at`
- `end_at`

`start_at`、`end_at` 按周期相交筛选：`period_end > start_at` 且 `period_start < end_at`。传入任一时间边界时只返回具有周期字段的周/月/季/年报告，不把 `single_run` 的创建时间混作报告周期。

使用项目级租户访问校验，返回标准分页结构。报告项增加：

- `run_id`，可空。
- `report_type`。
- `period_start`。
- `period_end`。
- `oss_id`。
- `relative_storage_path`，可空。

### 10.2 现有接口

- `POST /runs/{run_id}/reports` 保留，创建 `report_type=single_run` 的 OSS-only 报告。
- `GET /runs/{run_id}/reports` 保留，只查询该 Run 的单 Run 报告。
- `GET /reports/{report_id}` 保留，并返回新增字段。
- `GET /runs/{run_id}/reports/preview` 保持实时 HTML 预览，不创建文件、不调用 OSS。
- `DELETE /reports/{report_id}` 保留，只软删除数据库记录。
- 不新增周期任务配置 API。

### 10.3 下载边界

- 历史本地报告继续通过现有接口下载。
- 新 OSS-only 报告没有本地路径，本期不返回 OSS URL，也不实现 OSS 下载。
- 调用新报告的 `GET /reports/{report_id}/download` 时返回业务错误 `40922`，消息说明“OSS 报告下载暂未支持”，不得返回 500 或伪造文件。

## 11. 安全与日志

- `OSS_LOGIN_ENCRYPTED_BODY`、token 和 Authorization 不进入数据库、响应、错误消息或日志。
- 日志不记录完整外部响应；只记录必要的 HTTP 状态、业务码和脱敏错误摘要。
- 每条报告日志至少携带：
  - `report_id`
  - `project_id`
  - `report_type`
  - `period_start`
  - `period_end`
  - 当前步骤
  - 重试次数
- 批次日志记录扫描项目数、无数据跳过数、创建数、复用数和入队失败数。
- 自动化测试不得连接真实 OSS。
- 真实联调必须使用明确授权的非生产凭证。

## 12. 测试与验收

### 12.1 单元与集成测试

- 周、月、季、年周期计算，包括跨年、季度边界和闰年。
- Scheduler 注册四个固定任务，校验任务 ID、Cron、时区和错峰时间。
- Cron 只投递批次 Actor。
- 批次 Actor 只扫描有效项目。
- 无数据项目记录 `skipped/no_data` 且不创建报告。
- 并发触发只产生一条周期报告记录。
- 周期报告与页面同时间范围的 `daily_latest` scope 一致。
- 全平台、全监测问题聚合一致。
- 不可加总洞察使用相同 anchor Run。
- migration 正确回填历史 `single_run`、放宽可空字段并建立新约束。
- OSS 登录、token 缓存、提前过期和 401 刷新。
- multipart 上传请求与 `ossId` 校验。
- 业务确认请求字段和成功判定。
- 上传成功后立即保存 `oss_id`。
- 已有 `oss_id` 时只重试确认。
- 临时错误重试 3 次，业务失败不盲目重试。
- 手工与周期报告统一 OSS-only。
- 历史报告仍可本地下载，新 OSS 报告返回 `40922`。
- 删除 OSS 报告只软删除元数据。
- 项目报告中心的租户隔离、分页和筛选。

### 12.2 自动化环境

- 使用 SQLite。
- 使用 Stub broker。
- 使用 mock HTTP。
- 不调用真实 OSS。
- 不使用真实凭证。

### 12.3 验收标准

- 同一项目、相同时间范围、无额外平台或问题筛选时，页面和周期报告使用相同的 data scope。
- 报告中的确定性指标与页面同口径结果一致。
- 周/月/季/年任务按约定时间触发且不阻塞 Scheduler。
- 同一项目同一周期不产生重复报告或重复上传。
- 只有 OSS 业务确认成功的报告状态为 `completed`。
- 无数据不是失败，不生成空 PDF。
- 任何日志、数据库行和 API 响应均不泄露 OSS 凭证或 token。

## 13. 数据迁移与文档影响

- 提供 Alembic migration：
  - 回填历史 `report_type='single_run'`。
  - 将 `run_id` 和 `relative_storage_path` 改为可空。
  - 新增 `report_type`、`period_start`、`period_end`、`oss_id`。
  - 更新检查约束和周期唯一约束。
- `.env.example` 增加脱敏 OSS 配置项。
- README 补充 OSS-only 报告依赖与生产 fail-fast 条件。
- 功能分支新增 `docs/change-notes/<topic>.md`，记录 API、表结构、下载限制、配置和测试。
- 按仓库集成规则，本功能分支不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。

## 14. 已知限制

- 周期报告不保存实际 `run_ids`，重试时内容可能随数据变化。
- 新 OSS-only 报告在本期不能预览已生成文件或下载。
- 删除报告不会删除 OSS 对象。
- 上传成功但 `oss_id` 尚未落库时崩溃，可能产生 OSS 孤儿文件。
- OSS 凭证为全系统共享，不支持租户或项目级账号。

# 周期报告 + OSS-only 存储 + 报告中心

> 日期：2026-07-29
> 分支：`dev-feat/zzy-add_report_center`
> 关联设计：`docs/superpowers/specs/2026-07-29-periodic-report-oss-storage-design.md`
> 外部契约来源：`oss联调接口.postman_collection.json`

本变更新增周 / 月 / 季 / 年四类固定周期报告，将所有新报告统一改为 OSS-only 存储，并新增项目报告中心查询接口。**不修改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（由集成阶段依据本 change-note 同步）。

## 1. API 变化

### 新增

- `GET /api/geo-monitoring/projects/{project_id}/reports`：项目报告中心。
  - 查询参数：`page`、`page_size`、`report_type`、`status`（**默认 `completed`**）、`start_at`、`end_at`、`keyword`。
  - 报告中心默认只返回已完成报告；显式传 `status=pending|generating|failed` 可查其它状态。
  - 时间筛选按周期相交：`period_end > start_at` 且 `period_start < end_at`；传入任一时间边界时只返回周期报告（`single_run` 不参与）。
  - 项目级租户隔离；标准分页结构 `items/total/page/page_size`。
  - 报告项新增字段：`run_id`（可空）、`report_type`、`period_start`、`period_end`、`oss_id`、`relative_storage_path`（可空）。

### 保留并调整

- `POST /runs/{run_id}/reports`：保留，创建的为 `report_type=single_run` 的 OSS-only 报告（不再写本地文件）。
- `GET /runs/{run_id}/reports`：保留，仅返回该 Run 的 single_run 报告（周期报告 `run_id=NULL` 不在此列）。
- `GET /reports/{report_id}`：保留，返回上述新增字段。
- `GET /runs/{run_id}/reports/preview`：保留，实时 HTML 预览，不创建文件、不调用 OSS。
- `DELETE /reports/{report_id}`：保留，只软删除数据库记录；历史本地报告同时移除本地文件，OSS 对象不删除。
- `GET /reports/{report_id}/download`：
  - 历史本地报告（有 `relative_storage_path`）继续可下载。
  - 新 OSS-only 报告返回业务错误 **`40922`「OSS 报告下载暂未支持」**（HTTP 409），不返回 500 或伪造文件。

### 不新增

- 不新增周期任务配置 API（四个周期任务为系统固定 Cron，不写入 `geo_monitor_schedule`）。

## 2. 表结构变化（迁移 `geo_monitoring_0028`）

`geo_report`：

- `run_id` 改为可空（周期报告为 `NULL`）。
- `relative_storage_path` 改为可空（OSS-only 报告无本地路径）。
- 新增 `report_type`（非空，默认 `single_run`）：`single_run/weekly/monthly/quarterly/yearly`。
- 新增 `period_start`、`period_end`（可空；周期报告必填，左闭右开 naive 本地时间）。
- 新增 `oss_id`（可空；上传成功后立即填写）。
- 历史数据回填 `report_type='single_run'`（`server_default` + 显式 `UPDATE` 双保险）。
- 新增检查约束 `ck_geo_report_report_type`。
- 新增周期唯一约束 `uq_geo_report_period(project_id, report_type, period_start, period_end, format)`：`single_run` 周期字段为 `NULL` 不参与唯一；软删除行仍占键，不自动复活 / 重建。
- `down_revision = geo_monitoring_0027`，单 head `geo_monitoring_0028`。

兼容策略：历史本地报告保留 `relative_storage_path` 与原下载能力；新报告 `relative_storage_path=NULL`，只走 OSS。

## 3. 周期任务（固定系统 Cron，时区 Asia/Shanghai）

- 周报：每周一 02:00；月报：每月 1 日 03:00；季报：每季度首月（1/4/7/10）1 日 04:00；年报：每年 1 月 1 日 05:00。
- 链路：四类 Cron → `periodic_report_fire_callback`（仅计算上一自然周期 + 投递批次 Actor）→ `run_periodic_report_batch`（扫描有效项目 / daily_latest scope 检查 / 幂等建档 / 投递单报告 Actor）→ `generate_report_task`（渲染 PDF → OSS 登录 / 上传 / 确认 → completed）。
- Cron 不查询报告数据、不渲染 PDF、不调用 OSS；调度进程不被阻塞，项目间失败隔离。

## 4. 数据口径

- 周期报告 `run_id=None`，使用 `period_start` / `period_end`（左闭右开）。
- 复用 `analysis_scope.resolve_metric_scope(run_id=None, start_at, end_at)`，即页面 `daily_latest` scope，不另写选 Run 逻辑。
- 确定性指标按选中 Run 集合重算（复用 dashboard 跨 Run 聚合助手 `_aggregated_platform_analysis_payload`）；不可加总洞察（answers / agent_insights）取 anchor Run。
- 品牌/竞品综合排名与单 Run 报告同源：注入配置品牌 `brand_id_by_brand_name` 与 anchor Run 的 `comprehensive_rank_by_brand_id`；禁止传空 dict（会触发过滤并把排名清空）。
- 不保存实际 `run_ids` 快照；单报告 Actor 执行时按周期重新解析。

## 5. OSS 链路与失败恢复

- 接口：`POST /auth/login`（`clientid` + 运行时生成的 `encrypt-key` 与 AES 加密登录体）、`POST /resource/oss/v2/business/upload?purposeCode=geo-document`（multipart）、`POST /resource/oss/v2/business/confirm`。
- 登录加密与联调 Postman 前置脚本同口径：账号密码明文仅用于运行时构造 JSON，经 AES-128-ECB/PKCS7 + RSA/PKCS1 v1.5 后发送；不在 Nacos 预置密文。
- 三接口均要求 HTTP 2xx 且响应体 `code=200`；登录返回非空 `access_token`，上传返回非空 `data.ossId`。
- confirm 请求体固定：`{bizId: <report.id>, bizService: "geoService", bizType: "geo-document", fieldCode: "oss_id", ossIds: [<report.oss_id>], purposeCode: "geo-document"}`。
- token 按 `expire_in` 在 worker 进程内缓存并预留安全窗口；并发刷新加锁；401 清缓存 + 重新登录 + 当前请求重试一次。
- 网络 / 超时 / 5xx 最多重试 3 次（指数退避）；其它 4xx 与业务 `code != 200` 不重试。
- 断点：`oss_id` 为空 → 重新生成并上传；`oss_id` 非空但未完成 → 只重试 confirm，不重复上传。
- 上传成功后立即短事务落库 `oss_id`；`completed_at` 仅在 confirm 成功后填写。
- PDF 渲染与三个 OSS 请求均位于数据库长事务之外。
- `generating` 超时回收：`updated_at` 超过 30 分钟的 `generating` 可由单报告 Actor 原子重新认领；周期批次对超时 `generating` 重新投递，新鲜 `generating` 仍跳过。

> 已知窗口：上传成功但 `oss_id` 尚未落库时进程崩溃，可能产生未关联的 OSS 孤儿文件（外部契约无幂等上传键 / 查询 / 删除接口，只能靠即时落库降低概率）。

## 6. 配置

`.env.example` / Nacos 新增脱敏 OSS 配置项：`OSS_BASE_URL`、`OSS_CLIENT_ID`、`OSS_USERNAME`、`OSS_PASSWORD`（SecretStr）、`OSS_RSA_PUBLIC_KEY`（各环境可不同；支持多行 PEM / 字面量 `\n` 单行 PEM / 纯 Base64 DER；启动时 fail-fast 校验可解析）、`OSS_TENANT_ID`（默认 `000000`）、`OSS_CONNECT_TIMEOUT_SECONDS`、`OSS_READ_TIMEOUT_SECONDS`、`OSS_TOKEN_SAFETY_WINDOW_SECONDS`、`OSS_UPLOAD_PURPOSE_CODE`。生产 `APP_ENV=prod` 缺失前五项必填配置时启动 fail-fast。不再需要 `OSS_LOGIN_ENCRYPTED_BODY` / `OSS_LOGIN_ENCRYPT_KEY`。README 已补充 OSS-only 报告依赖、周期任务、报告中心、下载限制与 fail-fast 条件。

## 7. 测试

自动化测试使用 SQLite、Stub broker、mock HTTP（注入伪 OSSClient 或 httpx MockTransport），不连接真实 OSS。覆盖：

- 周 / 月 / 季 / 年边界、跨年、季度、闰年（`test_period_bounds.py`）。
- 四个 Scheduler job 的 ID / Cron / 时区 / 触发时间，Cron 只投递批次 Actor（`test_periodic_report_jobs.py`）。
- 有效项目筛选、无数据跳过、并发幂等、completed 跳过、软删除不复活、非法边界 / 类型拒绝、超时 generating 重新投递（`test_periodic_batch_actor.py`）。
- 周期报告与页面 daily_latest scope 一致、跨 Run 确定性聚合、anchor 洞察、品牌排名非空 / 配置品牌口径、无数据抛出（`test_periodic_context.py`）。
- 迁移回填、可空字段、周期唯一约束（`test_report_model_migration.py`）。
- 登录 / token 缓存 / 过期 / 401 刷新、运行时加密请求头、multipart 上传与 ossId、confirm 字段、三次重试与不可恢复错误、日志脱敏（`test_oss_client.py`）。
- 登录 AES/RSA 加密与 Postman 同口径：golden AES body fixture、字面量 `\n` PEM、公钥校验（`test_oss_login_crypto.py` + `fixtures/oss_login_postman_contract.json`）。
- 上传后保存 oss_id、confirm 失败不重复上传、completed 幂等、周期无数据、历史下载兼容、新报告 40922、新鲜 generating 不抢占、超时 generating 可回收（`test_report_generation_oss.py`）。
- 手工与周期均 OSS-only、删除只软删除（`test_api.py`）。
- 报告中心分页 / 筛选 / 周期相交 / 租户校验（`test_report_center_api.py`）。

## 8. 对总文档的影响（待集成阶段同步）

- `docs/API接口文档.md`：新增 `GET /projects/{project_id}/reports`；报告资源模型新增 `report_type/period_start/period_end/oss_id`；下载新增 `40922`；`POST /runs/{id}/reports` 标注 OSS-only。
- `docs/原型功能_API映射整合精简版.md`：补充周期报告（报告中心）页面与接口映射。
- 由 `test` / 指定集成分支依据本 change-note 与已合入代码同步，并记录于 `docs/change-notes/_integration-log.md`。

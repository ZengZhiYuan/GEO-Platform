# 周期报告强制再生（force_regenerate）变更记录

日期：2026-08-25
分支：`dev-feat/zzy-report_template_V2`

## 变更摘要

为 `POST /api/geo-monitoring/projects/{project_id}/reports/periodic` 新增显式
`force_regenerate: bool = false` 参数：当最新已完成版本为具备完整 schema v2
冻结数据范围的 `competitive_periodic_v2` weekly PDF 报告时，基于来源报告冻结的
同一批“当前周期 + 上一周期”Run 数据创建下一代新版本报告；旧报告记录与 OSS
文件保持不变。

## 接口契约变化

### 创建 / 强制再生

请求体新增字段：

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `force_regenerate` | boolean | `false` | 为 `true` 时按版本重生成规则处理 |

- 响应新增顶层 `source_report_id`（新版本 `supersedes_report_id`；无前驱时为 `null`）。
- 成功创建新版本时 `action="regenerated"`；其余 `created` / `completed` /
  `reused` / `generating` / `deleted` / `no_data` 语义保持不变。
- `ReportOut`（报告对象）新增 `generation_no`（同逻辑周期版本号，第一代为 1）、
  `supersedes_report_id`（直接前驱版本 ID，第一代为 `null`）、`is_latest`
  （列表响应中为当前筛选结果分区内最大版本标记；单项详情为 `null`）。

### 报告列表版本范围

`GET /api/geo-monitoring/projects/{project_id}/reports` 新增查询参数：

| 参数 | 可选值 | 默认 | 说明 |
| --- | --- | --- | --- |
| `version_scope` | `all` / `latest` | `all` | `latest` 在项目、删除状态、status/type/period/keyword 等既有筛选之后按逻辑周期（project_id + report_type + period_start + period_end + format + template_code）归并，只保留 `generation_no` 最大的未删除版本；分页 total 与 items 同口径 |

默认 `all` 保持现有客户端行为不变。

### 状态决策（force_regenerate=true）

| 最新同逻辑周期版本状态 | 行为 |
| --- | --- |
| 无任何记录 | 与普通首次创建一致（`created`，generation_no=1） |
| 已完成、`competitive_periodic_v2` 且 schema v2 完整 | 创建下一代（`regenerated`） |
| `pending` / 未超时 `generating` | 合并该版本（`reused` / `generating`），不新建 |
| `failed` / 超时 `generating` | 复用原行按既有机制重试，不创建新版本 |
| 已完成但模板/类型/格式不合格、schema v1、快照缺失/非法/元数据不一致 | HTTP 409，`code=40923` |
| 仅有软删除行 | 沿用 `action=deleted`，不复活、不新建 |

`enqueue=false` 行为不变：新建版本保持 `pending` 但不投递 Worker。

### 新错误码

`40923`（HTTP 409）：该历史报告没有可用于强制再生的完整冻结数据范围。
`details` 至少包含 `report_id`、`scope_schema_version`（若有）及缺失/非法字段；
不泄露 Run ID 与 LLM 审计内容。该错误绝不回退到实时数据。

## 冻结范围与 LLM 复用语义

- 二期首次生成写入 `data_scope_snapshot.scope_schema_version=2`，包含
  `current.run_ids` / `previous.run_ids`（精确 Run 集合）、`prompt_ids`、
  `platform_codes`、`comparison` 与两期完整度。
- 强制再生新建版本深拷贝来源冻结快照与全部报告 LLM 审计字段
  （`report_llm_input_snapshot` / `report_llm_input_hash` /
  `report_llm_schema_version` / `report_llm_result_json` /
  `report_llm_model` / `report_llm_generated_at`），Worker 绝不再次调用报告 LLM。
- Worker 对再生版本只使用冻结 Run ID 重建当前/上期/合并范围
  （`resolve_frozen_observation_scope`），不触发实时 cohort 解析；插入新 Run、
  删除 Run 关联等实时数据变化不影响再生统计。
- **作品引用章节冻结**：再生版本的作品引用/总结章节引用范围固定为请求周期，
  引用事件按冻结 current+previous Run 集合过滤（日汇总表无 Run 维度，冻结
  模式跳过其防御合并）；引用样例的平台名（`insight_facts.platform_names`）
  与事件聚合共用同一冻结 Run 过滤条件，避免「计数来自旧 Run、覆盖平台来自
  新 Run」的数据混用；周期内新增 Run、引用事件或补投影不会改变再生报告
  的作品引用章节。
- **可比性结论冻结**：冻结路径直接复用快照中持久化的 `comparison`
  （comparable / reason_code / reason_text），不按运行时 Run 元数据重算；
  快照 `comparison` 缺失或 `comparable` 非布尔时按 40923 拒绝。
- 历史 schema v1 快照（仅当前期 `run_ids`）不做猜测式回填，不可再生。

## 并发与失败重试

- 数据库版本唯一键（六元组 + `generation_no`）是最终裁决；并发强制请求发生
  唯一键冲突时服务回滚并重新读取最新版本——非终态则合并复用，completed 则
  以该版本为来源受控再生成（不抛 500），循环上限防活锁。
- completed 分支对最新版本行加锁并重读（PostgreSQL 行锁串行决策；SQLite
  测试库由唯一键兜底）。
- 默认（`force_regenerate=false`）请求与强制再生一致基于**最新版本**
  （`generation_no DESC, id DESC`）做状态决策。
- 强制再生全程不覆盖、不删除、不移动旧报告记录与 OSS 文件；新版本文件名为
  第 1 代文件名加“（第 N 版）”后缀，为版本后缀预留长度后截断，始终受
  255 字符上限保护。

## 数据模型与迁移

`geo_report` 新增：

- `generation_no`（integer，非空，默认 1，`>= 1`）；
- `supersedes_report_id`（bigint，可空，自引用 `geo_report.id`，带索引）。

周期唯一约束 `uq_geo_report_period` 由六列扩展为七列（含 `generation_no`）；
历史行回填为 1。迁移版本 `geo_monitoring_0051`（down_revision
`geo_monitoring_0050`），downgrade 完整逆转新增约束/外键/列，不触碰报告文件。

## 原型影响

当前前端没有报告中心调用点，本次**无前端代码变更**；后续新客户端默认请求
`version_scope=latest` 展示最新版本，需要历史时请求 `version_scope=all` 并
按逻辑周期分组、版本号降序展示。

## 测试与验证

- 冻结范围离线重建：仅查询冻结 Run ID、新 Run 不影响统计、软删除冻结 Run 报
  40923、实时解析被替换为抛异常时冻结入口仍可渲染、空 previous.run_ids 为
  明确无对比样本、快照 comparison 结论被直接复用（不可比来源再生后仍不可比）、
  旧 Run 与新 Run 使用不同平台时冻结样例 `platform_names` 只含旧 Run 平台。
- 模型/迁移：同逻辑周期多版本共存、同版本唯一拒绝、`generation_no < 1` 检查
  约束、`supersedes_report_id` 自引用、`alembic heads` 唯一头、
  `upgrade head --sql` 离线 SQL 生成成功，以及 0050→0051 的 SQLite batch
  迁移 upgrade/downgrade 测试（列/唯一键/外键/检查约束齐全、历史数据保留、
  同版本唯一拒绝与版本号下限约束生效）。
- 服务状态机：created/completed/regenerated/reused/deleted、不合格来源 40923、
  并发唯一键冲突回读合并与 completed 受控再生成（不抛 500）、默认请求返回
  最新代、冻结快照与 LLM 审计深拷贝、255 字符品牌名的版本化文件名不超限。
- Worker：再生子版本独立上传、不触发实时快照构建与报告 LLM、来源报告逐项
  不变、损坏快照安全失败、周期内新增带引用事件的 Run 不影响再生作品引用章节。
- API：force_regenerate 缺省兼容、regenerated 响应契约、40923 契约、
  `version_scope=all|latest` 与筛选先行、is_latest 标记、LLM 审计字段不输出。

实际执行命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py backend\tests\geo_monitoring\reports\test_report_center_api.py backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_competitive_periodic_scope.py backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
git status --short
```

## 生命周期 / README / 配置 / 部署影响

- 无需新增配置项，无需 Worker 队列或调度变更。
- 数据库升级前按既有规范备份数据库与报告目录；应用回滚不默认 downgrade 数据库。
- `test_migration_baseline.py` 已同步至当前迁移链：`EXPECTED_MIGRATIONS`
  补入 0049/0050/0051，`get_heads()` 期望更新为 `geo_monitoring_0051`；
  0049/0050 有意使用的 TIMESTAMPTZ 审计/基线列加入豁免名单，基线 22 项断言
  全部通过。
- 全量回归中另有 9 个 GEO Generate 骨架分析与 1 个部署契约（`.env.example`
  缺骨架配置项）失败，均为本次改动范围外预存在问题，未在本任务处理。

## 环境限制说明

- 迁移 0051 按方言分派：PostgreSQL 使用直接 DDL（离线 `upgrade head --sql`
  以 `postgresql+psycopg2` 方言生成，venv 未安装 `psycopg`）；SQLite 使用
  batch 模式重建表，已由专项迁移测试覆盖 0050→0051 的 upgrade/downgrade。
- Worker 集成测试通过替换 `render_competitive_periodic_pdf` 返回假字节绕过
  Chromium（本地无 Chromium），context 构建、LLM 复用与 OSS 上传链路真实执行。
- 注：SQLAlchemy 2.0.51 的 SQLite 唯一约束反射正则不支持 `UNIQUE` 与 `(`
  之间的换行；迁移测试的基线建表 SQL 已将约束与左括号保持同一行。

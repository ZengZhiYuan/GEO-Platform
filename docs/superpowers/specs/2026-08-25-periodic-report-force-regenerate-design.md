# 周期报告强制重生成（保留历史版本）设计

日期：2026-08-25
分支：`dev-feat/zzy-report_template_V2`
状态：已获设计确认，待实施计划

## 1. 背景与目标

当前 `POST /api/geo-monitoring/projects/{project_id}/reports/periodic` 以项目、周期、报告类型、PDF 格式和 `template_code` 作为周期报告的幂等身份。同一身份已有完成报告时，接口直接返回已有行，不能在保持原模板代码的前提下，因模板的小幅改动重新输出一份 PDF。

本次目标是在不覆盖已交付报告、不改变默认幂等语义的前提下，新增显式 `force_regenerate` 能力：

- 仅在调用方明确请求时，为同一模板、同一自然周期创建一份新版本报告；
- 保留旧报告行、旧 OSS 文件和可追溯关系；
- 重生成严格复用旧报告的**完整冻结 scope**与已校验的报告 LLM 结果，不静默改用后续补齐的实时数据；
- 新报告仍由既有 `report` worker 异步渲染和上传，HTTP 请求不执行 PDF 渲染或 OSS 调用；
- 报告中心查询支持最新版本和完整历史；当前仓库没有报告中心前端页面，后续接入方默认请求最新版本。

## 2. 已确认的设计决策

| 编号 | 决策 | 原因 |
| --- | --- | --- |
| D1 | 强制重生成创建新报告版本，不覆盖原行或 OSS 对象 | 保留审计链、历史交付物和回滚能力 |
| D2 | 新版本使用上一份已完成报告的冻结数据，而不是当前周期的实时聚合结果 | 模板小改只应影响呈现，不应混入后续数据变动 |
| D3 | 初期仅支持具有新版完整冻结 scope 的 `competitive_periodic_v2` 已完成周报 | 旧二期快照只有当前期 Run，不能复现上期；历史 `structured` 周期报告同样没有完整冻结范围 |
| D4 | 最新版本为 `pending` 或未超时 `generating` 时合并请求，不重复创建版本 | 防止重复点击和并发请求产生无意义版本 |
| D5 | 最新版本为 `failed` 时复用该行并按既有机制重试，不新建版本 | 失败点可能早于完整 scope 落库，无法保证新版本使用同一冻结数据 |
| D6 | 列表 API 保持默认全量版本以兼容现有调用；前端报告中心显式请求最新版本 | 不以默认值变化破坏外部 API，同时满足页面默认看最新版 |
| D7 | 新生成二期周报写入 scope schema v2，冻结当前期与上期的精确 Run 集合；旧 schema v1 不做猜测式回填 | 旧快照仅有当前期 `run_ids`，重渲染仍会实时选择上期 cohort，不能如实承诺同一批数据 |

## 3. 范围与非目标

### 3.1 纳入范围

- 周期报告创建接口新增显式强制重生成参数；
- `geo_report` 版本链、迁移、版本化文件名和查询筛选；
- 二期竞争周报的冻结 scope 重放与 LLM 审计结果复用；
- 报告中心的最新版/历史版本查询与展示；
- API、迁移、服务、Worker 回归及监测侧 change-note。

### 3.2 非目标

- 不修改 `template_code` 的版本策略，不引入 `competitive_periodic_v3` 等模板代码分叉；
- 不覆盖、删除或复写既有 OSS 对象；
- 不让 `force_regenerate` 使用实时 daily-latest scope，也不新增“刷新数据后重生成”参数；
- 不向历史 `structured` 报告或旧 schema v1 二期报告猜测或回填无法证明正确的冻结 scope；
- 不改变报告 LLM 的提示词、模型配置或安全脱敏边界；
- 不改变调度、租户校验、自然周期校验、OSS-only 存储及 Worker 队列模型。
- 不修改当前 `frontend/`：该目录没有报告中心路由或报告 API 调用，页面接入另行排期。

## 4. 数据模型与迁移

### 4.1 新增字段

在 `geo_report` 增加以下字段：

| 字段 | 类型 | 规则 | 含义 |
| --- | --- | --- | --- |
| `generation_no` | integer | 非空、默认 `1`、`>= 1` | 同一逻辑周期报告的版本号 |
| `supersedes_report_id` | bigint/null | 自引用 `geo_report.id`，建立索引 | 本版本直接重生成自的上一版本 |

第一代报告使用 `generation_no=1`、`supersedes_report_id=null`。强制重生成始终创建下一代，且只指向直接上一代；不能跨代覆盖或回写祖先记录。

### 4.2 唯一性与迁移步骤

当前 `uq_geo_report_period` 唯一键由以下逻辑身份组成：

```text
project_id + report_type + period_start + period_end + format + template_code
```

迁移将其替换为上述六列加 `generation_no`。历史行全部回填为 `1`，随后将字段收紧为非空并加入 `generation_no >= 1` 检查约束。单 Run 报告的周期字段为 `NULL`，沿用数据库现有的 `NULL` 唯一性语义，不因此改变其创建行为。

迁移需使用 Alembic，包含 PostgreSQL 与 SQLite 测试环境均可执行的 DDL；在部署验证中运行 `alembic heads` 与 `upgrade head --sql`。不做 downgrade 即可恢复旧对象，因为升级后可能已经创建新版本与 OSS 文件；生产应用回滚不默认回退数据库。

### 4.3 文件名与存储

第一代继续使用现有文件名。第 2 代及后续版本在 `.pdf` 前追加版本后缀，例如：

```text
某品牌 2026 年第 30 周品牌竞争分析报告（第 2 版）.pdf
```

文件名生成继续受 255 字符上限保护。每一代为独立 `GeoReport` 行，既有 OSS 上传按新 `report_id` 产生独立对象；旧行的 `oss_id`、校验和、大小、完成时间和状态均不可修改。

### 4.4 完整冻结 scope schema v2

`data_scope_snapshot` 不新增数据库列，但二期新生成报告必须写入 `scope_schema_version=2`，至少包含：

```json
{
  "scope_schema_version": 2,
  "template_code": "competitive_periodic_v2",
  "report_type": "weekly",
  "period_start": "...",
  "period_end": "...",
  "current": {"run_ids": [101, 102], "data_completeness": "complete"},
  "previous": {"run_ids": [91, 92], "data_completeness": "complete"},
  "prompt_ids": [11, 12],
  "platform_codes": ["qwen", "deepseek"],
  "comparison": {"comparable": true, "reason_code": null, "reason_text": null}
}
```

实现可保留当前展示/完整度等元数据，但不得再仅依赖旧顶层 `run_ids`。v1 快照没有 `previous.run_ids`，不具备重生成资格；迁移不尝试通过今天的查询结果补写历史行，因为那会伪造“历史冻结”事实。

## 5. API 契约

### 5.1 创建/重生成接口

保留路径与方法：

```text
POST /api/geo-monitoring/projects/{project_id}/reports/periodic
```

请求体新增字段：

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `force_regenerate` | boolean | `false` | 为 `true` 时，按本设计的版本重生成规则处理 |

除该字段外，`report_type`、UTC 周期边界、`enqueue`、`template_code`、`prompt_ids` 的校验和含义不变。

响应继续使用统一 envelope，并新增稳定 `action="regenerated"`。当创建了新版本时，顶层响应增加 `source_report_id`，值为新报告 `supersedes_report_id`；其余既有 action 和字段保持不变。

`ReportOut` 新增：

| 字段 | 说明 |
| --- | --- |
| `generation_no` | 报告版本号 |
| `supersedes_report_id` | 直接来源版本 ID；第一代为 `null` |

报告 LLM 的输入快照、哈希、结果、模型和提示词继续仅保留在服务端审计字段，绝不通过普通报告 API 返回。

### 5.2 状态决策表

| 条件 | `force_regenerate=false` | `force_regenerate=true` |
| --- | --- | --- |
| 不存在任何同逻辑报告 | 创建第 1 代，`action=created` | 同左 |
| 最新报告为已完成、`competitive_periodic_v2` 且 scope schema v2 完整 | 返回已有报告，`action=completed` | 创建下一代，`action=regenerated` |
| 最新报告为 `pending` 或未超时 `generating` | 返回/按既有逻辑入队，`action=generating` 或 `reused` | 返回该进行中版本，不新建 |
| 最新报告为 `failed` | 复用失败行并按既有逻辑重试，`action=reused` | 同左 |
| 最新报告为已完成 `structured`、旧 scope schema v1、缺失快照或快照不合法 | 返回既有完成报告 | HTTP 409，`code=40923` |
| 同逻辑报告仅有软删除行 | 沿用既有 `action=deleted` | 同左，不复活或新建 |

`enqueue=false` 的行为不变：新建版本保持 `pending` 但不投递 Worker；后续普通调用可按既有复用逻辑投递该行。

### 5.3 新错误码

新增 HTTP 409、业务码 `40923`：`报告不具备可复现的冻结数据范围，无法强制重生成`。触发情形包括：模板不在首期支持范围、来源不是 completed、scope schema 不是 v2、`data_scope_snapshot` 缺少当前期或上期 Run 集合，或快照与来源报告的项目/模板/周期不一致。

该错误绝不回退到实时数据；调用方可查看历史报告或使用普通创建流程在适当周期生成新的第 1 代报告。

## 6. 服务与 Worker 数据流

### 6.1 默认路径

`force_regenerate=false` 完全复用当前 `trigger_periodic_report_for_project` 行为，包括现有的查重、软删除占键、数据预检、异步投递和入队失败脱敏。

### 6.2 强制重生成路径

1. API 完成项目租户校验、周期/模板校验后，将 `force_regenerate` 传入周期报告服务。
2. 服务读取同逻辑报告的最新未删除版本，并加行锁。
3. 若该版本正在生成，则直接返回其元数据；若失败，则复用失败行走既有重试；若满足 5.2 的 completed 条件，验证 scope schema v2 的当前期、上期 Run 集合及元数据一致性。
4. 服务在短事务内创建下一代 `GeoReport`：复制模板、周期、冻结 `data_scope_snapshot`、订阅封面配置、报告 LLM 的已校验输入/结果与审计元数据；设置新的版本号、来源 ID、文件名、`pending` 状态和租户字段。
5. 事务提交后按 `enqueue` 调用既有 `generate_report_task.send(report_id)`。异常仅返回既有固定脱敏文案，并将新版本标为 `failed`。
6. Worker 仍只接收 `report_id`。对重生成版本，它通过新的内部“冻结 scope”入口构建当前期、上期和两期组合 scope，严格使用复制的精确 Run、Prompt、平台与比较结论；不得调用实时 cohort 选择。已有 LLM 结果存在时绝不再次调用报告 LLM；随后按最新模板代码渲染并上传独立 OSS 文件。

创建、渲染、LLM、Chromium 和 OSS 的事务边界保持不变：外部调用均不得位于数据库长事务中。

### 6.3 并发控制

服务针对同一逻辑报告的最新版本使用数据库行锁串行决策，数据库版本唯一键是最终裁决。发生唯一冲突时，服务回滚并重新读取最新版本：若最新版本为非终态则复用它；其他异常保持抛出，不吞掉真实数据库错误。

不新增跨请求幂等键。若第一个请求创建的下一代已完成后，第二个明确的强制请求才获得锁，则它是独立的再次重生成，可创建再下一代；这是符合显式操作语义的结果。

## 7. 报告中心与版本查询

`GET /api/geo-monitoring/projects/{project_id}/reports` 新增：

| Query | 可选值 | 默认 | 说明 |
| --- | --- | --- | --- |
| `version_scope` | `all` / `latest` | `all` | `latest` 对每个逻辑周期报告只保留当前筛选结果中的最大 `generation_no` |

为确保与现有 `status=completed` 默认值一致，状态、模板、周期、关键词等筛选先执行，之后才做 `latest` 的版本归并、排序和分页。因此默认报告中心在第 2 代尚未完成时仍显示第 1 代已完成报告；当第 2 代完成后再切换为最新版本。

当前仓库没有报告中心前端页面。本接口为后续页面或外部客户端提供约定：默认展示最新版本时请求 `version_scope=latest`；查看历史时请求 `version_scope=all`，再按逻辑报告分组并按版本号降序展示。既有 API 客户端因默认值为 `all` 继续得到原有全量结果。

## 8. 实施边界与文件影响

| 区域 | 预期变更 |
| --- | --- |
| `backend/app/geo_monitoring/api/reports.py` | 请求/响应 schema、`force_regenerate` 与 `version_scope` 参数、公开 payload |
| `backend/app/geo_monitoring/reports/periodic_service.py` | 版本选择、状态决策、快照复制、并发回读和 action |
| `backend/app/geo_monitoring/reports/storage.py` | `GeoReport` 字段/约束、版本文件名、列表 latest 筛选、冻结 scope 渲染入口 |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 写入/校验 scope schema v2，并消费冻结当前/上期/组合 scope，不走实时 cohort 选择 |
| `backend/app/geo_monitoring/reports/competitive_periodic_scope.py` 与 `services/observation_scope.py` | 从精确 Run ID 构建受验证的 `ObservationScope`，供指标与趋势复用，不复制指标公式 |
| `backend/alembic/versions/` | 新版字段、数据回填、约束替换、索引 |
| `backend/tests/geo_monitoring/reports/` | 服务、API、渲染、列表、并发与迁移回归 |
| `docs/change-notes/` | 实施分支新增监测侧契约/页面/验证/部署影响记录 |

在功能分支不直接修改监测侧总 API 文档或原型映射；集成分支依据 change-note 同步。

## 9. 测试与验收

实施须先为新增行为编写失败测试，再做最小实现。至少覆盖：

1. Alembic 升级：存量报告均变为第 1 代；新唯一约束允许同逻辑的第 2 代，但拒绝同版本重复。
2. 默认请求：既有 `created`、`completed`、`reused`、`generating`、`deleted`、`no_data` 行为与 payload 兼容。
3. 成功重生成：完成的二期周报请求 `force_regenerate=true` 后建第 2 代、指向第 1 代、旧行/旧 OSS 值不变、只投递新报告 ID。
4. 完整冻结性：新二期报告写入当前/上期精确 Run 集合；新版本使用来源两期 Run、Prompt、平台、比较结论、封面配置和 LLM 结果；测试断言不触发实时 cohort 选择及报告 LLM 调用。
5. 状态和失败：进行中请求合并；失败版本按原行重试；旧 schema v1、缺失/非法快照或 `structured` 来源返回 `40923` 且不建行。
6. 并发与数据库兜底：同一逻辑报告并发强制请求最多创建一个进行中下一代；唯一冲突后的重读符合决策表。
7. 列表：`version_scope=all` 保持全量；`latest` 在 completed 筛选下返回最新版；历史、软删除、分页、关键词与租户隔离不回归。
8. Worker：新版本独立上传 OSS；旧版本仍可按自身元数据查询；Worker 原子认领与失败脱敏不变。

完成前运行与改动相称的报告专项测试、Alembic `heads` 与离线 `upgrade head --sql`、`git diff --check`；源码变更完成后按仓库规则同步 CodeGraph 索引。

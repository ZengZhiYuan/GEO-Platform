# 数据库时间字段统一 UTC 迁移设计

**日期：** 2026-08-13  
**状态：** 已完成独立演练，待生产发布；生产变更仍须按第 8 节单独授权  
**范围：** PostgreSQL `sc_geo` schema 的时间字段、SQLAlchemy ORM 时间映射、数据库/连接时区和 API 时间契约  
**不在范围：** `sc_cloud`（当前没有物理时间列）、JSON/JSONB 内的任意时间字符串、业务日期口径重定义、生产数据清理或数据库降级

## 1. 背景与目标

项目需要将所有表达真实时间点的字段统一为可识别时区的 PostgreSQL
`timestamp with time zone`（简称 `timestamptz`），并以 UTC 作为数据库会话、应用和 API 的统一时区。

目标是让所有真实时间点以 UTC 读写和展示，而不是依赖不带时区的“墙上时间”。PostgreSQL 会将 `timestamptz` 规范化为时间点；当会话时区为 UTC 时，
`2026-08-12 16:00:00+00` 显示为 `2026-08-12 16:00:00+00`，API 统一序列化为
`2026-08-12T16:00:00Z`。

对纯日期继续使用 `date`；仅有每天钟点、且不代表具体时间点的未来字段才使用 `time without time zone`。如存在按当地钟点调度的需求，必须同时保存 IANA 时区名。当前盘点中没有这两种物理列，142 个字段均属于时间点或时间区间边界，目标类型均为 `timestamptz`。

## 2. 已验证现状

### 2.1 数据库副本检查结果

以下结论来自 2026-08-13 对两个数据库的只读 `information_schema`、`pg_class` 和 Alembic 版本检查；未读取业务正文，未修改数据或配置。

| 环境 | schema | 时间字段类型 | 会话时区 | Alembic 版本 |
| --- | --- | --- | --- | --- |
| 测试库 `geo-platform` | `public` | 142 个 `timestamp without time zone` | `Etc/UTC` | `geo_monitoring_0042` |
| 生产副本 `sc_geo_prod` | `sc_geo` | 63 个 `timestamptz`，79 个 `timestamp without time zone` | `Etc/UTC` | `geo_monitoring_0042` |
| 生产副本 `sc_geo_prod` | `sc_cloud` | 无物理时间列 | `Etc/UTC` | — |

生产副本中涉及时间字段的表最大约 56 MB；最大行数估计约 32,785 行（`geo_observation_analysis_state`）。规模并不免除迁移锁和写入冻结要求，实际维护窗口应以演练测得的耗时为准。

`Etc/UTC` 与 `UTC` 在 PostgreSQL 中均为零偏移且不使用夏令时，时间语义等价；目标配置统一使用名称更直观的 `UTC`。

### 2.2 结构漂移是前置阻断项

测试库与生产副本使用相同的 Alembic 版本号，但 63 个字段的类型不同。这属于数据库结构漂移，不是正常的版本差异。因此：

1. 不得直接以当前 `geo-platform` 的成功结果作为生产迁移验收。
2. 不得编写“按当前字段类型临时分支”的生产 Alembic 脚本来掩盖漂移。
3. 必须从生产副本恢复一份独立的演练库，并先校验其 schema 指纹、时间列清单和 Alembic 版本与生产副本一致。

### 2.3 应用现有时间语义

- `backend/app/core/timezone.py` 当前固定 `STORE_TIMEZONE = "Asia/Shanghai"`。
- `now_store()` 当前会产生**不带 `tzinfo` 的上海墙上时间**；`to_store()` 也会移除时区。
- `backend/app/core/database.py` 已在 PostgreSQL 新连接上执行 `SET TIME ZONE 'Asia/Shanghai'`。
- `backend/app/models/base.py` 的公共审计字段使用 `DateTime`，没有声明 `timezone=True`。

这意味着：当前应用自产的无时区时间多数预计应解释为上海墙上时间；但直接 SQL、旧版本程序或外部导入是否以相同语义写入，不能从 `timestamp` 类型本身推断，必须逐字段取证。迁移完成后，应用写入和连接会话将切换为 UTC。

## 3. 已确认设计决策

1. `sc_geo` 中 142 个现有时间点字段的最终类型统一为 `timestamptz`。
2. 已经是 `timestamptz` 的 63 列不做 `USING ... AT TIME ZONE ...` 转换；它们仅随会话时区改变显示形式。
3. 当前为 `timestamp without time zone` 的 79 列已由业务负责人确认均为 `Asia/Shanghai` 墙上时间；迁移统一使用 `AT TIME ZONE 'Asia/Shanghai'`，禁止将它们按 UTC 解释。
4. 数据库级默认时区、应用连接时区和 API 输出时区统一为 `UTC`；新时间输入必须是带 `Z` 或 `+00:00` 的 ISO 8601 UTC 时间。
5. 迁移先在“生产副本还原出的独立测试库”完成结构、数据和应用回归验证，再排期生产执行。
6. 生产升级以备份/PITR 恢复点为回退手段；不默认对数据库执行 downgrade。

## 4. 字段范围

### 4.1 已是 `timestamptz` 的 63 列：保留类型，仅验证

这些列位于 16 张表，迁移中不得再次按任何时区解释：

| 表 | 列数 |
| --- | ---: |
| `geo_agent_execution` | 5 |
| `geo_ai_platform`、`geo_brand`、`geo_brand_alias`、`geo_core_keyword`、`geo_monitor_project`、`geo_project_draft`、`geo_prompt`、`geo_prompt_library` | 各 3 |
| `geo_domain_source_type`、`geo_prompt_set`、`geo_report` | 各 4 |
| `geo_monitor_run`、`geo_monitor_schedule_execution_log` | 各 6 |
| `geo_monitor_schedule`、`geo_provider_batch` | 各 5 |

### 4.2 待转换的 79 列：需逐列确认历史语义

| 表 | 待转换列 |
| --- | --- |
| `geo_brand_kb_item` | `created_at`、`updated_at`、`deleted_at` |
| `geo_brand_kb_revision` | `created_at`、`updated_at`、`deleted_at` |
| `geo_brand_kb_task` | `created_at`、`updated_at`、`deleted_at`、`completed_at` |
| `geo_brand_material` | `created_at`、`updated_at`、`deleted_at`、`parsed_at` |
| `geo_collection_attempt` | `started_at`、`finished_at` |
| `geo_competitor_kb` | `created_at`、`updated_at`、`deleted_at` |
| `geo_generate_article` | `created_at`、`updated_at`、`deleted_at`、`generation_started_at`、`generation_completed_at` |
| `geo_id_segment` | `updated_at` |
| `geo_kb_image`、`geo_kb_image_group`、`geo_kb_link` | 各表的 `created_at`、`updated_at`、`deleted_at` |
| `geo_llm_call_log` | `created_at`、`updated_at`、`deleted_at`、`started_at`、`finished_at` |
| `geo_monitor_run` | `fact_integrity_checked_at` |
| `geo_observation` | `collected_at` |
| `geo_observation_analysis_state` | `started_at`、`finished_at` |
| `geo_optimization_analysis` | `created_at`、`updated_at`、`deleted_at`、`period_start`、`period_end`、`started_at`、`completed_at` |
| `geo_optimization_issue` | `created_at`、`updated_at`、`deleted_at`、`analyzed_at` |
| `geo_report` | `period_start`、`period_end` |
| `geo_skeleton_analysis_run` | `created_at`、`updated_at`、`deleted_at`、`window_start`、`window_end`、`started_at`、`completed_at` |
| `geo_skeleton_article_guide`、`geo_skeleton_url_classification` | 各表的 `created_at`、`updated_at`、`deleted_at` |
| `geo_tracked_work` | `created_at`、`updated_at`、`deleted_at`、`published_at`、`last_checked_at`、`next_check_at` |
| `geo_tracked_work_url_alias` | `created_at`、`updated_at`、`deleted_at`、`discovered_at` |

`geo_monitor_run` 和 `geo_report` 是混合类型表，必须特别避免对已是 `timestamptz` 的列执行二次转换。

## 5. 历史语义确认与转换规则

### 5.1 语义清单

实施前生成一份不含业务正文的字段确认记录，至少包含：表名、列名、非空行数、写入来源、历史解释时区、确认人和确认日期。业务负责人已于 2026-08-13 确认本节 79 列均为 `Asia/Shanghai` 墙上时间；该记录是 Alembic `USING` 表达式的唯一依据。

优先核对以下高风险字段：

- 外部采集或来源时间：`geo_observation.collected_at`、`geo_tracked_work.published_at`、`geo_tracked_work_url_alias.discovered_at`。
- 调度和统计边界：`geo_report.period_start` / `period_end`、`geo_optimization_analysis.period_start` / `period_end`、`geo_skeleton_analysis_run.window_start` / `window_end`。
- 可能由旧脚本或直接 SQL 写入的 `created_at`、`updated_at`、`started_at` 和 `finished_at`。

后续新增时间字段或发现历史来源变化时，必须重新取证；没有确认记录的字段不得进入生产迁移。

### 5.2 转换表达式

若原值 `2026-08-13 00:00:00` 是上海本地墙上时间：

```sql
ALTER TABLE sc_geo.example
ALTER COLUMN occurred_at TYPE timestamptz
USING occurred_at AT TIME ZONE 'Asia/Shanghai';
```

转换后的绝对时间为 `2026-08-12 16:00:00+00`，在目标 UTC 会话中显示为 `2026-08-12 16:00:00+00`。

本次已确认的 79 列不使用 `AT TIME ZONE 'UTC'`。若未来有独立确认的 UTC 无时区历史列，必须新增经过评审的迁移，不得修改本迁移的历史语义。

## 6. 实施设计

### 6.1 Alembic 迁移

新增一个位于当前头 `geo_monitoring_0042` 之后的迁移。实施时必须重新确认头版本；若头已前移，按实际线性祖先设置 `down_revision`。

迁移按下列顺序执行：

1. 对 schema、时间列清单和字段类型执行预检；预检不匹配立即失败，不继续 DDL。
2. 按已批准的语义清单仅转换 79 个无时区字段。
3. 对原本使用 `now()` 的字段显式统一默认值为 `CURRENT_TIMESTAMP`；没有默认值的字段不新增默认值。
4. 保留现有可空性、索引、外键、约束和列名。
5. 迁移后断言 `sc_geo` 时间字段统计为 142 个 `timestamptz`、0 个 `timestamp without time zone`。

迁移不得：

- 修改 `sc_cloud`。
- 使用依赖当前环境类型的“若存在则转换”逻辑绕过结构漂移。
- 更改记录的业务日期、删除历史数据或创建平行时间列。
- 在数据库长事务内调用外部服务。

### 6.2 运行时与 API 变更

| 位置 | 目标变更 |
| --- | --- |
| `backend/app/core/timezone.py` | 将 `STORE_TIMEZONE` 改为 `UTC`；`now_store()`、`to_store()` 返回带 `timezone.utc` 的 `datetime`；`from_store()` 仅做 UTC 归一，不再补造存储语义。 |
| `backend/app/models/base.py` | 公共审计列使用 `DateTime(timezone=True)`。 |
| 业务 ORM 模型 | 所有目标时间列使用 `DateTime(timezone=True)`，与迁移后的数据库类型一致。 |
| `backend/app/core/database.py` | 连接级设置改为 `SET TIME ZONE 'UTC'`，并测试连接池复用后的会话设置。 |
| Pydantic Schema 与 API | 本轮新增或调整的周期报告 API：新时间输入仅接受带 `Z` 或 `+00:00` 的 ISO 8601 UTC 时间，输出以 `Z` 结尾。既有 API 保持原有序列化格式；全量输出格式统一需另行走兼容性评审。 |

数据库级设置使用：

```sql
ALTER DATABASE <database_name> SET TimeZone TO 'UTC';
```

设置仅对新会话生效。实施前还必须检查角色级 `TimeZone` 覆盖；角色级设置的优先级高于数据库默认设置。

## 7. 测试环境演练

### 7.1 演练基线

1. 将生产副本恢复为新的、隔离的测试数据库；不得在 `sc_geo_prod` 本身上演练写入。
2. 比对恢复库与生产副本的 Alembic 版本、142 列类型清单、行数、索引和约束。
3. 在迁移前生成 79 个待转换字段的预期绝对时间快照。快照只保存主键、列标识和哈希/校验结果，不导出业务正文。

### 7.2 验证矩阵

| 类别 | 验证项 | 通过条件 |
| --- | --- | --- |
| 结构 | 列类型统计 | 142 个 `timestamptz`，无残留无时区时间列。 |
| 数据 | 79 列逐值校验 | 迁移后绝对时间与迁移前按语义清单计算的预期时间完全一致。 |
| 时区 | 会话显示 | 新建会话的 `SHOW TimeZone` 为 `UTC`；临时切换到其他时区时仅显示变化、绝对时间不变。 |
| 默认值 | 新建记录 | `CURRENT_TIMESTAMP`、Python 写入和数据库写入均产生可识别时区的时间点。 |
| ORM | 读写行为 | Python 读取为 aware `datetime`；禁止无意丢失 `tzinfo`。 |
| 周期报告 API | 输入输出 | `Z` / `+00:00` 时间往返不变且输出为 `Z`；裸时间和非 UTC 偏移的新输入被拒绝。 |
| 业务回归 | 监测、采集、调度、报告、GEO 生成 | 时间筛选、任务状态、报表窗口和定时任务没有八小时偏移。 |
| 发布安全 | 重连与权限 | 新连接显示 `UTC`，角色级配置不覆盖数据库设置。 |

自动化测试采用 Red-Green：先新增断言证明当前 `DateTime` 无时区映射和裸时间输入不满足目标，再实现最小 ORM、Schema 与迁移变更。数据库演练成功不替代后端专项回归。

## 8. 生产发布与回退

### 8.1 发布前门禁

以下条件必须全部满足，才可申请生产窗口：

1. 79 列的历史语义清单已评审通过，所有高风险外部时间均有证据。
2. 独立测试演练库已成功执行迁移和完整验证矩阵。
3. 演练测得锁表时长、备份时长、总窗口时长和应用回归结果已记录。
4. 生产备份/PITR 恢复点已验证可用。
5. 生产 schema 指纹仍与演练基线一致；若不一致，停止发布并重新演练。

### 8.2 生产顺序

1. 开启维护窗口，停止 API、Worker、Scheduler 和所有直连写入者，等待在途事务结束。
2. 创建并确认备份/PITR 恢复点。
3. 执行预检；不匹配则退出且不做 DDL。
4. 执行 Alembic 迁移和数据库 `TimeZone` 设置，断开旧连接。
5. 执行结构与数据校验，重新建立连接池。
6. 部署带时区 ORM/API 的应用版本，按监测、调度、报告和生成链路执行 smoke。
7. 恢复写入并持续监控错误率、时区序列化错误和调度触发时间。

### 8.3 回退原则

迁移或 smoke 失败时，保持写入关闭，优先恢复应用版本与备份/PITR。不得默认执行数据库 downgrade：将 `timestamptz` 再变回 `timestamp` 需要再次选择解释时区，容易重新引入八小时时间偏移。

## 9. 完成标准

- `sc_geo` 的 142 个目标字段均为 `timestamptz`，`sc_cloud` 无非预期改动。
- 数据库、角色、连接池和 API 的默认时区均为 `UTC`，且没有优先级冲突。
- 所有历史无时区数据已按字段语义转换，逐值校验通过。
- 测试环境演练、后端专项回归和生产 smoke 均留有可审计结果。
- Alembic 版本与实际 schema 一致，测试库和生产不再存在已知的时间列类型漂移。
- 变更不包含数据库凭证、业务正文、乱码或无关修改。

## 10. 已验证的演练结论（2026-08-14）

在用户授权的生产副本演练库中，本设计已完成一次完整结构与历史数据演练：79 个 `timestamp` 字段均按 `Asia/Shanghai` 转为 `timestamptz`，63 个既有 `timestamptz` 未被重解释。迁移后类型统计为 142/0，79 列脱敏主键/UTC epoch 哈希与迁移前计算的预期值完全相同，数据库默认时区的新会话显示为 `UTC`。生产环境尚未执行，仍须遵循第 8 节门禁。

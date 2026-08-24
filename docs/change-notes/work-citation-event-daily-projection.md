# 作品引用事件与日汇总投影

## 变更摘要

把作品引用追踪的概览、列表、详情、证据、趋势和导出从「原始事实实时多表聚合」迁移为
「作品引用事件事实 + 按日/平台汇总」投影读模型，支持补录后按原 Run 完成时间修正历史日桶、
作品引用日趋势、精确证据查询和安全灰度切读。

- `geo_observation_citation` 继续作为唯一原始引用事实源。
- 新增 `geo_work_citation_event`（粒度 `work_id + observation_id`，同一回答命中同一作品的多条 Citation 只算一个引用事件）。
- 新增 `geo_work_citation_daily`（粒度 `work_id + stat_date + platform_code`，只存存在引用的稀疏日桶）。
- 新增 `geo_work_citation_projection_state`（Run 级发布状态、版本、租约、重试与水位）。
- 日汇总必须由事件事实表确定性重建，禁止对旧计数 `+N/-N`。
- 跨日、跨平台的精确 Prompt 去重查询事件表，不累加日表的去重数量。

## 时间语义

- 三张新增表的全部时间戳列使用 PostgreSQL `TIMESTAMPTZ`，ORM 使用 `DateTime(timezone=True)`。
- `stat_date` 是业务自然日，保持 `DATE`。
- 业务归属时间统一来自冻结的 `MonitorRun.completed_at`（经 `store_to_utc` 显式解释并转 aware UTC）。
- 不得使用 `Observation.collected_at`、补录时间或 Actor 当前时间替代业务归属时间。
- API 时间戳输出带 `Z` 或明确 UTC offset 的 ISO 8601/RFC 3339 字符串。

## API 契约

保留现有 9 个作品引用追踪接口兼容，新增：

```text
GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/trend
GET /api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/trend
```

趋势第一阶段只支持按天，返回按项目时区补齐零值的 `items`。多平台合并时
`citing_prompt_count` 从事件表按 `stat_date` 精确去重。

证据接口新增 `monitoring_at`、`source_collected_at`、`is_late_arrival` 三个字段；
兼容字段 `collected_at` 继续表示 Observation 实际到达时间。

概览 `data_scope` 在投影读开关开启时新增 `projection_status`、`projection_version`、
`projection_updated_at`、`calculated_through`、`has_stale_projection`。

## 补录触发时序

- 调用 `/runs/{run_id}/backfill-failed-collections` 不立即重算作品引用。
- 没有恢复 Observation 时不触发投影。
- 实际恢复 Observation 后：旧投影标记 stale → 强制重新分析 → 事实完整性门禁重新通过后置 pending → 按 `run_id` 完整替换事件 → 重建原 Run 完成日期对应的旧日桶。
- 补录不修改原 Run 的 `completed_at` / `finished_at`。

## 配置

写/读开关分离，默认均关闭：

```text
WORK_CITATION_PROJECTION_ENABLED=false
WORK_CITATION_PROJECTION_READ_ENABLED=false
WORK_CITATION_PROJECTION_BATCH_SIZE=100
WORK_CITATION_PROJECTION_LEASE_SECONDS=900
WORK_CITATION_PROJECTION_SCAN_SECONDS=60
WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5
WORK_CITATION_PROJECTION_BACKFILL_DAYS=366
```

投影回填、三层对账和容量验收完成前不得开启生产读取。

## 迁移

新增迁移 `geo_monitoring_0044`（文件 `20260813_0044-geo_monitoring_0044_work_citation_projection.py`），
创建三张表及索引，所有时间戳列为 `TIMESTAMP WITH TIME ZONE`，`stat_date` 为 `DATE`。
不修改已发布迁移，不在本功能分支修改监测总 API 文档与原型/API 映射。

## 回填与对账

```text
backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py
backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py --apply
```

- 默认 dry-run，只有显式 `--apply` 才写数据库。
- 支持 `--project-id`、`--run-id`、`--start-at`、`--end-at`、`--batch-size` 筛选。
- 可断点续跑，重复 apply 幂等。
- 三层对账：原始 ObservationCitation 实时匹配 → 事件表 → 日表。
- 输出只包含 ID、数量和稳定错误码，不输出 URL、回答、引用摘要、品牌文本、密钥或 DATABASE_URL。

## 最终一致性

异步投影允许 Run 完成到引用页面更新之间存在短暂延迟。补录恢复后到新投影成功前，
继续展示最后一次成功投影并返回 `has_stale_projection=true`，前端提示「数据正在补录更新」。

## 验证

- 模型、迁移、时间戳、配置、状态机、Actor、Scheduler、回填脚本专项通过。
- 作品引用追踪、链接检查、补录、事实完整性回归通过。
- `backend/tests/geo_monitoring` 回归通过。
- PostgreSQL 查询计划、并发锁与迁移 roundtrip 属部署验收，未配置隔离数据库时 SKIP。
- Alembic 单 head `geo_monitoring_0044`；PostgreSQL 离线 SQL 三张表时间戳均为 `TIMESTAMP WITH TIME ZONE`。
- 未提交、未推送、未连接或修改远程数据库。

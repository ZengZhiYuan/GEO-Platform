# UTC `timestamptz` 时间迁移

## 变更摘要

- 数据库存储语义统一为 UTC：模型时间列使用 SQLAlchemy `DateTime(timezone=True)`，运行时 `now_store()` 返回 UTC aware 时间。
- 新增 Alembic revision `geo_monitoring_0043`。它严格预检 `sc_geo` 的 63/79 类型矩阵，并将 79 个已确认属于上海墙上时间的历史 `timestamp` 列转换为 `timestamptz`：`USING <column> AT TIME ZONE 'Asia/Shanghai'`。
- 周期报告的存储和 API 输出改为 UTC `Z`；上海自然周、月、季、年仍仅用于计算业务周期和报告命名。
- 手动周期报告 API 仅接受 `Z` 或 `+00:00` 的时间边界；裸时间和非 UTC 偏移返回项目统一的参数校验响应（`code=422`）。
- Agent 执行明细、LLM 调用日志等既有 API 保持原有时间序列化格式，避免本次迁移造成接口兼容性变化；全量 `Z` 输出统一另行评审和发布。
- 数据库连接会话使用 UTC；数据库默认时区由发布步骤设置为 UTC。

迁移后，分析 scope 指纹和 analytics 缓存键将按 UTC 墙钟语义自然重建；旧缓存键不会被复用，短暂缓存未命中和重新预热属于预期，不影响时间点的绝对语义。

## 影响范围

- 监测和 GEO 生成的所有实际时间点字段迁移为 `timestamptz`；不修改 `sc_cloud`。
- 直连数据库、API 调用方、Worker、Scheduler 与运维脚本必须使用带 UTC 偏移的 ISO 8601 时间，优先使用 `Z`。
- SQLite 测试库不保留 `timezone=True` 的 `tzinfo`，业务比较通过 `from_store()` 归一化为 UTC，以保持测试与 PostgreSQL 语义一致。
- 调度幂等键由历史的 `+08:00` 表示切换为 UTC `+00:00` 表示；迁移窗口不得手工重放迁移前已执行的调度槽位。若外部系统按该内部键查询，须在生产发布前由其责任方确认兼容性。

## 已完成的演练验证

- 授权演练库从 `geo_monitoring_0042` 成功升级至 `geo_monitoring_0043`。
- 最终结构为 142 个 `timestamptz`、0 个无时区 `timestamp`。
- 79 个历史字段的脱敏主键/UTC epoch 哈希与迁移前基线完全匹配。
- 新建连接的 `SHOW TimeZone` 返回 `UTC`。
- 本地已通过：时区/ORM/配置/迁移基线 146 项、报告 250 项、GEO 生成相关 716 项、监测 adapter/agent 266 项、监测分析/服务 161 项。

## 发布与运维

生产发布前必须重新创建并验证备份/PITR、核对生产 schema 指纹、停止写入者、执行迁移前/后哈希校验，并在应用版本部署后完成 API、采集、调度、报告和 GEO 生成 smoke。该迁移没有自动 downgrade；异常时应恢复备份/PITR，禁止手工加减八小时或直接改回无时区类型。

## 测试环境对齐

`geo_monitoring_0043` 的预检只面向生产副本的 `sc_geo`（63 `timestamptz` + 79 `timestamp`），在测试库（`public`、142 列全 `timestamp`）会安全中止，不做任何 DDL。测试库如需对齐 `timestamptz`，使用专用脚本 `backend/scripts/migrate_test_timestamptz.py`：

1. `alembic upgrade geo_generate_0007`（在 `public` 建 `geo_skeleton_task`，8 个时间列已为 `timestamptz`）；
2. `python backend/scripts/migrate_test_timestamptz.py --dry-run` 预览 142 列；
3. `python backend/scripts/migrate_test_timestamptz.py` 执行转换（单事务，预检/后检失败即回滚）；
4. `alembic stamp geo_monitoring_0043` 对齐版本号。

测试库由应用以 `Asia/Shanghai` 墙钟写入，脚本统一按 `AT TIME ZONE 'Asia/Shanghai'` 转换；若有外部直写或导入的时间字段，执行前须人工确认其历史语义。

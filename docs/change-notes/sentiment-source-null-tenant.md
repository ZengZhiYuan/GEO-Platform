# 评价词引用溯源兼容空租户项目

- `SENTIMENT_SOURCE_ENABLED=true` 且 `API_AUTH_ENABLED=false` 时，空租户项目可查询 `/brand-sentiment/phrases/{normalized_phrase}/sources` 和 `/sources/summary`。原 `40970 / tenant_scope_missing` 不再用于阻断此场景。开启应用鉴权后，项目仍须与请求租户匹配，空租户或跨租户项目返回 `40400`。
- 分析与历史回填可为租户为空的项目生成来源关联。`/answers` 的 `source_citations`、来源列表和覆盖摘要沿用原有字段，前端可沿用既有展示。此前跳过的历史数据可按项目或 Run 重新回填，先 dry-run 确认结果，再决定是否应用。
- 部署时先将数据库升级到 `geo_monitoring_0066`。该迁移仅允许关联表的 `tenant_id` 为 `NULL`，保留已有行和约束。同步部署 API 和分析 Worker，沿用现有配置与队列。应用回滚可保留迁移，数据库降级需恢复备份。
- 验证覆盖空租户项目查询及相互隔离、鉴权后拒绝空租户和跨租户访问、分析写入、回填预演与重复执行，以及 SQLite 迁移保留旧关联。

参见[接口对接文档](../geo-monitor/来源文章分析前端对接接口文档.md)和[分析任务生命周期](../geo-monitor/分析任务生命周期说明.md)。

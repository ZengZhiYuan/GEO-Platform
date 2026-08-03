# 每日最新 Run 时间范围指标与独立 Redis 预热

- 分支：`dev-feat/zzy-add_time_filter`
- Alembic：`geo_monitoring_0025`（`ix_geo_monitor_run_period_selection` partial index）
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

项目级页面在时间筛选下按项目本地自然日选择每日最新可用 Run（daily-latest），基于选中 Run 的持久化分析事实合并指标与趋势；分析完成后可异步预热近 7 / 30 天标准页面 payload 到**独立** analytics cache Redis。缓存只加速标准窗口查询，不参与指标正确性；Redis 故障时 API 回源数据库。

## 接口矩阵

| 接口 | Scope | `run_id` | `start_at` / `end_at` | 缓存 |
| --- | --- | --- | --- | --- |
| `GET .../dashboard/overview` | `resolve_metric_scope` | 单 Run；无则 latest / daily-latest | 无时间 → latest；有任一边界 → daily-latest | 标准 7/30 天 + 默认参数可命中 |
| `GET .../dashboard` | 既有 latest 语义（兼容） | 可选 | 无 | 否 |
| `GET .../trends` | `resolve_history_scope` | **无此参数**（不新增） | 无时间 → 同版本全历史 daily-latest；有边界则裁剪 | 否 |
| `GET .../competitor-analysis` | metric | 同 overview | 同 overview | canonical `brand_scope=top5` |
| `GET .../competitor-analysis/global-rank` | metric | 同 overview | 同 overview | canonical `page=1,page_size=20` |
| `GET .../conversations/questions` | metric | 同 overview | 同 overview | canonical `page=1,page_size=10` |
| `GET .../conversations/...`（answers / export / evaluation-tags） | metric | 同 overview | 同 overview | 否（导出/详情不读截断 canonical page） |
| `GET .../source-analysis` | metric | 同 overview | 同 overview | canonical `metric=links,page=1,page_size=10` |
| `GET .../source-analysis/type-trends` | history（或 metric，见实现） | 见 API | 日期桶来自 `Run.completed_at` | 否 |
| `GET .../provider-brand-rankings` | metric | 单 Run / latest / daily-latest | 同 overview | 仅 molizhishu；canonical 分页 |
| `GET .../provider-brand-rankings/trends` | **history** | **版本锚点**（仍多 Run） | 可选 | 否 |

响应增加 `data_scope`（mode、anchor_run_id、run_ids、timezone、prompt_set_version、collection_source 等），供前端与导出对齐同一选 Run 集合。

## metric / history scope 差异

| | `resolve_metric_scope` | `resolve_history_scope` |
| --- | --- | --- |
| 用途 | 页面指标、列表、导出 | `/trends`、Provider trends、信源 type-trends 等历史序列 |
| 显式 `run_id` | 单 Run；时间过滤该 Run 的 `Answer.collected_at` | Provider trends：`run_id` 仅锚定 `prompt_set_version` / `collection_source`，仍返回多 Run |
| 无 `run_id` 无时间 | 最新 analyzed（否则终态）单 Run | 同版本 / 同来源全历史 daily-latest |
| 无 `run_id` 有时间 | 窗口内每日一条最新 eligible Run | 同上，并受 anchor 版本 / 来源约束 |
| 期间 Answer 裁剪 | daily-latest **不**再按 Answer 时间裁剪选中 Run | 序列点日期取自 `scope.run_dates`（`completed_at` 本地日） |

候选 Run：`analysis_status IN ('completed','partial_success')`、`is_deleted=false`、`completed_at IS NOT NULL`。同日按 `(completed_at DESC, id DESC)` 取一条；当天新 Run 缺平台数据时**不**回退旧 Run。

## Provider trends `run_id` anchor 兼容

`GET .../provider-brand-rankings/trends` 保持既有语义：显式 `run_id` 只决定 Prompt 集版本与 `collection_source` 锚点，查询仍覆盖同版本多日 daily-latest Runs，**不得**改成只返回该单 Run。列表接口 `GET .../provider-brand-rankings` 使用 metric scope（单 Run / latest / daily-latest）。

## Run 日期与时区口径

- 存储时间为 `Asia/Shanghai` naive datetime；读写复用 `from_store` / `to_store`。
- Run 业务日期 = `MonitorRun.completed_at` 在**项目** `timezone` 下的本地自然日。
- **禁止**用 `MetricSnapshot.snapshot_at` 作为 Run 日期（重分析会刷新快照时间）。
- Type trends 按 `scope.run_dates` 分桶；同一 Run 的 Answer 跨午夜不拆成两天。
- 标准缓存窗口（项目本地 `today`）：7 天 = today−6 00:00:00 → today 23:59:59.999999；30 天 = today−29 → today 结束。

## 确定性指标与 anchor LLM 字段边界

- 比率：先汇总分子 / 分母再算；平均排名：rank sum / observation count；综合排名：合并直方图后重排。
- 同一指标族内禁止混用持久化事实与原始 Answer 重算；任一 selected Run 不完整则该族整段 scope 统一走原始事实路径。
- Dashboard 不可加总的 LLM 字段（如 `improvement_json`、风险摘要）**只取 anchor Run**，并返回 `insight_run_id`。
- LLM / provider 品牌字段不得生成或覆盖确定性统计指标。
- 合法零提及 / 零引用 / 零排名视为完整，不得误判为缺失或触发误回填。
- 持久化与原始事实皆不可恢复时：明确业务错误（如 `40930`）并记录缺失 `run_id`，不静默丢日期或补零。

## Redis canonical payload

- Key：`geo:analytics:v1:{tenant_id}:{project_id}:{window_days}:{revision}:{endpoint}:{params_hash}`
- TTL：**固定** `604800` 秒（7 天）；锁 TTL 独立（`ANALYTICS_CACHE_LOCK_SECONDS`），不得当作业务 TTL。
- 仅缓存确定性标准页面（默认参数）：`dashboard_overview`、`competitor_analysis`（top5）、`competitor_global_rank`、`conversation_questions`、`source_analysis`、`provider_brand_rankings`（molizhishu）。
- 不缓存：任意 `/trends`、type-trends、evaluation-tags、URL 详情、导出、非默认分页 / 关键词 / 平台筛选、正文 / 截图 / 推理全文。
- `revision` 含 selection_fingerprint、项目与品牌配置、decay factor、key version；乱序预热经 revision 复核拒绝旧写。
- 独立连接 `ANALYTICS_CACHE_REDIS_*`，**禁止**回退 `REDIS_URL`；JSON only，>8MiB 跳过写入。
- 故障：读写异常记脱敏 warning → miss → API 回源；不改变 Run 状态；`/ready` 中 analytics_cache 为 optional。

## 配置、worker、Jenkins 和迁移

| 项 | 说明 |
| --- | --- |
| `.env` / Nacos | `ANALYTICS_CACHE_ENABLED`、`ANALYTICS_CACHE_REDIS_HOST/PORT/DATABASE/USERNAME/PASSWORD/TIMEOUT_MS/SSL_ENABLED`、`TTL_SECONDS=604800`、`LOCK_SECONDS`、`MAX_VALUE_BYTES`、`KEY_VERSION`；仓库 `.env.example` 仅占位符 |
| Compose | `worker-analytics-cache`：`dramatiq app.worker.actors.analytics_cache -Q analytics_cache`，默认 1 process / 1 thread |
| Jenkins | `RESTART_WORKER_ANALYTICS_CACHE`（默认 true）纳入动态 restart 列表 |
| 预热 | 分析 `completed/partial_success` 且缓存启用时投递；`warm_analytics_cache.py` 为 active 项目入队 |
| 审计 | `audit_period_fact_coverage.py` 只读近 30 天覆盖率（complete / raw_fallback_capable / needs_backfill / unrecoverable） |
| 迁移 | `geo_monitoring_0025`：`ix_geo_monitor_run_period_selection`；应用回滚不要求 downgrade，索引可保留 |

## 性能验收（运维延期项）

以下需在**脱敏生产规模 PostgreSQL** 上执行，本开发环境无法代替，**不作为本分支虚假 PASS**：

```text
Run scope EXPLAIN (ANALYZE, BUFFERS)
7 天/30 天 overview 冷查询 P50/P95
source/competitor/provider 冷查询 P95
Redis 命中 P95
API 峰值内存
analytics_cache 队列耗时
```

目标：30 天标准页面冷查询 P95 ≤ 2s；Redis 命中 P95 ≤ 200ms。不达标时先用 EXPLAIN 查索引 / N+1，**不得**直接新增日汇总表掩盖。

## 发布检查清单

1. 备份数据库与现有配置。
2. 待发布构建对现网跑只读 `audit_period_fact_coverage.py`，保存结果。
3. 仅对审计确认缺口做受控重分析或现有 backfill；不可恢复项上线决策显式确认。
4. 保持 `REDIS_URL` / Dramatiq / 凭证池不变；注入独立缓存 Redis（port=6379、database=0、timeout_ms=10000、ssl=false）。
5. 验证独立 Redis DNS/TCP/AUTH/PING/DB/超时与内存淘汰策略；不改队列 Redis。
6. 执行 `geo_monitoring_0025`。
7. 发布 API、analysis worker、analytics-cache worker。
8. 保持 `ANALYTICS_CACHE_ENABLED=false`，复跑审计并验收 DB daily-latest 路径。
9. 启动 `worker-analytics-cache`，开启 `ANALYTICS_CACHE_ENABLED`。
10. 运行 `warm_analytics_cache.py`；抽查 `geo:analytics:*` TTL ≈ 604800；回填后不得跳过；若 backfill 未更新 Run 则升 `ANALYTICS_CACHE_KEY_VERSION` 或覆盖预热。
11. 观察 API 错误率、冷/热 P95、命中率、独立 Redis 与 `analytics_cache` 队列深度。

**回滚：** 关闭 `ANALYTICS_CACHE_ENABLED` 并停止 `worker-analytics-cache` → API 自动回源；索引可留，库无需 downgrade。

缺口处置：

```text
PlatformAnalysis / MetricSnapshot / SourceStat 缺失或过旧 → 受控重分析
Provider 排名缺失但 payload 可恢复 → backfill_provider_brand_rankings.py
综合排名快照缺失 → backfill_brand_comprehensive_rank.py
原始 Answer/Citation/provider 皆不可恢复 → 记录不可恢复，不伪造
```

## 总文档待集成事项

集成阶段（`test` 或指定文档集成分支）依据本 note 同步：

1. `docs/API接口文档.md`：各页面接口的 `run_id` / 时间筛选 / `data_scope` / `insight_run_id`、Provider trends anchor 语义、错误码 `40930`、缓存无关的正确性说明。
2. `docs/原型功能_API映射整合精简版.md`：大盘 / 竞品 / 对话 / 信源 / Provider 在时间筛选下的 daily-latest 覆盖与导出同 scope。
3. `docs/change-notes/_integration-log.md` 记录同步结果。

## 相关测试

- `backend/tests/geo_monitoring/test_analysis_scope.py`
- `backend/tests/geo_monitoring/test_*_api.py`（dashboard / competitor / conversations / source / provider / evaluation_tags）
- `backend/tests/geo_monitoring/test_analytics_cache.py`
- `backend/tests/worker/test_analytics_cache_actor.py`
- `backend/tests/scripts/test_audit_period_fact_coverage.py`
- `backend/tests/test_deployment_contract.py`、`test_release_observability.py`、`test_config.py`、`test_readiness.py`、`test_migration_baseline.py`

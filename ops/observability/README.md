# GEO 应用可观测性运维材料

> 2026-11-23周报份数增量：请按[每周报告监控增量部署与验收](../../docs/geo-monitor/observability/每周报告监控增量部署与验收.md)执行。本增量只更新单副本state-exporter、对应job保留名单与第7面板，不新增迁移，不重建API/Worker/Scheduler；本文原有“首次接入”全量发布流程不适用于本增量。生产操作须另行确认，不能先应用依赖新指标的面板。

本目录只包含可审阅的 Prometheus / Grafana / 告警材料，**不包含真实 token、私钥或生产地址配置**。完整接入、重启矩阵、验收和回滚步骤见 [docs/geo-monitor/observability/接入与部署说明.md](../../docs/geo-monitor/observability/接入与部署说明.md)，指标口径见 [设计说明](../../docs/geo-monitor/observability/应用内部可观测性设计.md) 与 [核心业务结果监控规格](../../docs/geo-monitor/observability/核心业务结果监控规格与实施计划.md)。

## 文件

| 文件 | 用途 |
| --- | --- |
| `prometheus/scrape.example.yml` | 追加到监控机 `prometheus.yml` 的 `geo-application-metrics` job（30s、Bearer、file_sd、核心指标 `metric_relabel_configs`） |
| `prometheus/targets/geo-application.json` | 11 个主机回环目标与 `component/service` 标签；不含 token |
| `prometheus/alerts.yml` | API / 队列 / 业务结果 / 调度共 11 条核心告警 |
| `prometheus/tests/geo-application.test.yml` | promtool 触发/不触发案例 |
| `grafana/dashboards/geo-test-core-monitoring.json` | 唯一应用核心仪表盘，UID `geo-test-core-monitoring`，8 个面板 |

旧的三张宽表应用仪表盘（API 性能、Worker/队列、业务流程/调度）已移除；不要把它们重新作为默认部署结果。主机、容器和基础健康仪表盘仍由 `docs/geo-monitor/Prometheus与Grafana生产基础监控部署手册.md` 维护。

## 8 个核心面板与指标

| 面板 | 主要指标 |
| --- | --- |
| 1. 项目服务容器在线状态 | cAdvisor `container_last_seen`（`production-containers`） |
| 2. API 健康与依赖就绪 | blackbox `probe_success` |
| 3. 队列待处理消息 | `geo_queue_ready_messages`（按 queue 的当前 ready 数）、`geo_queue_collect_success` |
| 4. API 请求平均耗时 | `geo_api_request_duration_seconds_sum/count` |
| 5. API 精确非 200 请求 | `geo_api_requests_total{status_code=~"[1-5][0-9]{2}"}`、`geo_api_request_exceptions_total` |
| 6. 每日采集/分析 Run 完成情况 | `geo_daily_run_*` |
| 7. 每周报告生成与完成情况（份） | `geo_weekly_report_inventory_*`为主，旧批次另列 |
| 8. 未正常完成定时任务的名称及数量 | `geo_schedule_task_*`、`geo_schedule_unfinished_*`、`geo_schedule_unknown_tasks`、`geo_scheduler_config_errors` |

`geo_schedule_unknown_tasks` 是当前启用未删除任务的去重未知任务数；`geo_schedule_task_unknown` 是未知证据条次，同一任务可累计多条。面板 8 同时保留按 `schedule_id` 去重的备用查询用于一致性核对。

业务结果面板必须同时满足 `geo_observability_db_collect_success == 1` 与 `geo_observability_snapshot_stale == 0`；无数据时显示“未知”，不显示绿色零值。

## 本机校验

```bash
# YAML / JSON 语法
python -m json.tool ops/observability/prometheus/targets/geo-application.json > /dev/null
python -m json.tool ops/observability/grafana/dashboards/geo-test-core-monitoring.json > /dev/null
python - <<'PY'
import yaml
for p in [
    'ops/observability/prometheus/alerts.yml',
    'ops/observability/prometheus/scrape.example.yml',
    'ops/observability/prometheus/tests/geo-application.test.yml',
]:
    yaml.safe_load(open(p, encoding='utf-8'))
    print('YAML OK', p)
PY

# promtool
promtool check config <合并后的 prometheus.yml>
promtool check rules ops/observability/prometheus/alerts.yml
promtool test rules ops/observability/prometheus/tests/geo-application.test.yml
```

## 安全边界

- API `/metrics` 只接受 `Authorization: Bearer <token>`；token 至少 32 字符，只放 `.env` / Nacos / 密钥系统。Prometheus 的 `credentials_file` 必须对容器运行用户可读（官方镜像默认 UID 65534），不要把 token 放到仓库或以全局可读方式暴露。
- 生产宿主端口仅绑定 `127.0.0.1`，监控机通过受限 SSH 隧道抓取；安全组不需要放行 19190–19201。
- 专用 SSH 账号只追加精确 `PermitOpen`，不得改成任意转发或端口范围。
- `worker-work-link-check` 位于隔离网络，不新增宿主机端口；其队列由 state exporter 覆盖。
- 不部署 Alertmanager，不发送外部通知；不新增 Loki/Tempo/OpenTelemetry/Kubernetes。
- 监控异常不改变采集、分析、报告、重试、取消、回调或调度语义。

## 部署增量

1. 先备份数据库与报告目录，执行 `alembic upgrade head`（`geo_monitoring_0069`）。
2. 重建 `api`、全部 Worker、`scheduler`、`state-exporter` 镜像/容器。
3. 在现有 `prometheus.yml` 中**追加** `geo-application-metrics` job 与 `metric_relabel_configs` 名单；不要整份覆盖，不删除 TSDB 历史。若现网曾临时移除 `geo_schedule_unknown_tasks`，升级 state exporter 后只把该名称增量加回。
4. 复制 `alerts.yml` 为规则文件并 reload；复制唯一核心 dashboard JSON。只更新面板 8 查询时不要新增第 9 个面板。
5. 用 `promtool check config`、`check rules`、`test rules` 和接入文档验收 PromQL 完成验证。

## 历史限制

- `geo_api_requests_total` 在本次之前没有 `status_code`；旧 TSDB 序列不能反推精确 HTTP 状态码。非 200 查询必须使用正向匹配，避免负匹配命中缺失标签。
- 旧批次依赖nullable关联/证据列，缺证据仍unknown；周报已有份数和最新状态直接查询报告表，不再被历史关联缺失遮挡，也不证明历史应出齐全。
- 历史计划 Run 缺少执行日志 subject 关联时按创建日保守归属，缺口只计入创建日，不跨日累计；历史日期已缺失的关联不会被补造。
- `geo_schedule_unknown_tasks` 是去重任务数，`geo_schedule_task_unknown` 是未知证据条次；`evidence_complete=0` 表示查询/配置证据不完整，不表示全部任务未知。
- 本地未连接生产机或监控机，未重启远程容器，未调用真实采集平台/LLM。

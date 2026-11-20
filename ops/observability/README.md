# GEO 应用可观测性运维材料

本目录只包含可审阅的 Prometheus / Grafana / 告警材料，**不包含真实 token、私钥或生产地址配置**。完整接入、重启矩阵、验收和回滚步骤见 [docs/geo-monitor/observability/接入与部署说明.md](../../docs/geo-monitor/observability/接入与部署说明.md)，指标口径见 [设计说明](../../docs/geo-monitor/observability/应用内部可观测性设计.md)。

## 文件

| 文件 | 用途 |
| --- | --- |
| `prometheus/scrape.example.yml` | 追加到监控机 `prometheus.yml` 的 `geo-application-metrics` job（30s、Bearer、file_sd） |
| `prometheus/targets/geo-application.json` | 11 个主机回环目标与 `component/service` 标签；不含 token |
| `prometheus/alerts.yml` | API / Worker / 队列 / 业务 / 调度告警规则 |
| `prometheus/tests/geo-application.test.yml` | promtool 触发/不触发案例 |
| `grafana/dashboards/geo-api-request-performance.json` | GEO API 请求性能 |
| `grafana/dashboards/geo-worker-queue.json` | GEO Worker 与队列 |
| `grafana/dashboards/geo-business-scheduler.json` | GEO 业务流程与调度 |

## 本机校验

```bash
# YAML / JSON 语法
python -m json.tool ops/observability/prometheus/targets/geo-application.json > /dev/null
python -m json.tool ops/observability/grafana/dashboards/geo-api-request-performance.json > /dev/null
python -m json.tool ops/observability/grafana/dashboards/geo-worker-queue.json > /dev/null
python -m json.tool ops/observability/grafana/dashboards/geo-business-scheduler.json > /dev/null

# 若已安装 promtool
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

## 本轮本地校验记录（2026-11-14）

- `promtool 3.16.0 check rules ops/observability/prometheus/alerts.yml`：SUCCESS，27 条规则。
- `promtool 3.16.0 test rules ops/observability/prometheus/tests/geo-application.test.yml`：SUCCESS（含触发与不触发案例）。
- YAML/JSON 以 UTF-8 解析通过；三个仪表盘 JSON 均通过 `json.loads`。
- `docker compose config` 使用临时 `.env` 验证通过；随后删除临时 `.env`。
- 使用真实 Dramatiq 2.2.0 CLI + StubBroker + Prometheus 中间件 + 独立临时 multiprocess 目录启动 `--processes 1`，实际抓取 `http://127.0.0.1:19992/metrics`，得到 `dramatiq_messages_total{actor_name="ping",queue_name="default"} 1.0` 与 Histogram buckets；验证了 CLI fork/exposition 路径。本机 Docker daemon 未运行，因此未做真实 Redis 集成。
- 后端可观测性 + scheduler 专项：323 passed。
- 后端完整回归：5608 passed、15 failed、41 skipped。15 个失败均为与本改动无关的既有问题：12 个 `geo_generate` skeleton/article-type/prompt 用例、1 个 `.env.example` skeleton combo 值期望（测试期望 2400/2700，仓库为 1800/2100）、2 个 migration baseline 用例（测试期望 `geo_monitoring_0066`，分支为 `0067`）。
- 配置/部署契约测试：除上述既有 skeleton 值用例外均通过。
- 未在真实 Prometheus/Grafana 实例加载；未验证 Grafana 面板渲染效果。

## 本次未执行

- 未连接或修改生产机 `121.40.156.97`、监控机 `193.1.2.20`。
- 未重启远程 API / Worker / Scheduler / Docker。
- 未调用真实采集平台或 LLM。
- 未在 Grafana / Prometheus 实例中实际加载仪表盘或规则。

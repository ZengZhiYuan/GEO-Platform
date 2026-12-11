# 应用内部可观测性（Prometheus）变更说明

日期：2026-11-14。分支：`dev-feat/zzy-add_promethus_for_whole_project`。

## 变更摘要

- 新增 API `GET /metrics`（裸 Prometheus exposition，不在 `/api` 业务前缀下）：
  - 默认关闭，`METRICS_ENABLED=true` 时启用；
  - 启用时必须配置至少 32 字符的独立 `METRICS_TOKEN`，只接受 `Authorization: Bearer`，不接受查询参数 token；
  - 新增 `geo_api_requests_total`、`geo_api_request_duration_seconds`、`geo_api_requests_in_progress`、`geo_api_request_exceptions_total`、`geo_api_business_errors_total`；
  - 路由标签使用模板，未匹配路由归一化为 `unmatched`；health/ready/docs/openapi/static 和 `/metrics` 自身排除；
  - 可选 API 专用回环指标端口 `9194`（宿主 `127.0.0.1:19190`），与主业务端口共用同一 Bearer 认证。
- 接入 Dramatiq 2.2.0 原生 Prometheus 中间件：每个 Worker 服务独立 multiprocess 目录、独立宿主回环端口；Compose 用 `app.observability.worker_metrics_bootstrap` 在实例启动前清理一次本实例目录。原生指标单位毫秒。
- Scheduler 复用 `ScheduleTelemetry` 导出 `geo_scheduler_*`：新增真实 bootstrap tick 心跳/失败/耗时、misfire、容量拒绝、终态执行、租约恢复、交接延迟摘要；不新建平行调度统计，不伪装 P95。
- 新增单实例 `state-exporter`：
  - Redis 队列 ready/delayed/dead（`LLEN`/`ZCARD`，不使用 KEYS/SCAN）；
  - 数据库业务状态：监测采集→分析→报告、ProviderBatch、作品引用投影、到期链接检查；
  - 周期刷新快照，scrape 只读缓存；失败保留/停止策略与 `geo_observability_snapshot_stale` 明确；
  - 只读聚合 SQL，不写业务表，不触发重试/取消/外部调用。
- 新增 Prometheus scrape 示例、file_sd 目标、SSH PermitOpen 精确增量、Grafana 三个独立仪表盘、告警规则和 promtool 测试材料。
- `worker-work-link-check` 因受控代理隔离网络，不新增宿主机指标端口；其队列由 state exporter 覆盖。

## 契约变化

- 新增非业务端点 `GET /metrics`；成功响应不是统一 `{code,message,data}` JSON，而是 Prometheus exposition。关闭时 404，认证失败时 401。
- `POST /api/geo-monitoring/projects`（迁移指引）与模力指数回调的 HTTP 200 业务失败由直接返回 `fail(...)` 改为抛 `BusinessException(status_code=200)`；HTTP 状态、JSON 结构与码值不变，仅接入统一业务错误指标出口。
- 新增环境变量（详见 `.env.example`）：`METRICS_*`、`API_METRICS_*`、`WORKER_METRICS_*`、`SCHEDULER_METRICS_*`、`STATE_EXPORTER_*`、`OBSERVABILITY_*`。
- `METRICS_ENABLED=true` 时（所有环境，不区分 `APP_ENV`），`METRICS_TOKEN` 缺失或短于 32 字符会使进程启动失败。
- 未修改任何既有业务 API 的路径、请求/响应结构、鉴权或租户边界。
- 未修改采集、分析、报告、重试、取消、回调、调度状态机。

## 原型与页面影响

无。不修改 React 前端；三个新 Grafana 仪表盘属于监控中心，不是产品页面。

## 测试

- 新增 `backend/tests/observability/`：
  - API：路由模板、4xx/5xx/业务失败、流式响应、异常传播、排除路径、认证/开关、重复 `create_app` 隔离、专用端口、Prometheus parser；
  - Worker：multiprocess 目录清理/一次性、Stub broker 不挂载、真实 Dramatiq 中间件成功/异常/重试/死信/耗时、重启隔离、导入不绑定端口；
  - 业务/队列：真实零值、终态/软删除排除、pending/running/stalled、报告/ProviderBatch/投影/作品追踪、查询有界、Redis 键结构、失败不伪造零；
  - state exporter：成功/DB 失败/Redis 失败/过期快照、series 归零、首次失败不输出业务 series、实例隔离；
  - Scheduler：tick 心跳、失败记录后原样抛出、Counter/Gauge 后缀、摘要无 P95、导出口；
  - 配置：token fail-fast、脱敏、队列清单归一化。
- 回归：`backend/tests/test_request_logging.py`、`test_security.py`、`backend/tests/scheduler`、`backend/tests/worker`、`backend/tests/scripts/test_release_observability.py`、`backend/tests/geo_monitoring/test_run_lifecycle.py`。
- 告警：提供 `promtool check rules` 与 `promtool test rules` 材料；执行结果以最终交付记录为准。

## 生命周期、README、配置与部署影响

- `README.md` 增加「应用内部可观测性」入口和关键配置行。
- `.env.example` 增加可观测性配置模板（token 留空，不含真实凭证）。
- `docs/geo-monitor/采集任务生命周期说明.md`、`docs/geo-monitor/分析任务生命周期说明.md` 增加指标准确口径与文档链接。
- `docker-compose.yml` 增加 Worker/Scheduler/API 回环端口和 `state-exporter`；不修改既有业务命令、队列、网络、secret 或链接检查隔离拓扑（链接检查 Worker 仅增加注释说明）。
- `backend/requirements.txt` 增加 `prometheus-client`，Dramatiq extra 改为 `[redis,prometheus]`。
- 新部署材料：`docs/geo-monitor/observability/`、`ops/observability/`。
- 发布必须重建/重启 API、所有 Worker、Scheduler，并启动 state-exporter；仅 reload Prometheus 不会让旧进程具备新埋点。本次未执行远程部署。
- 回滚：关闭 `METRICS_ENABLED`/移除 Worker/Scheduler 指标环境变量并重建对应进程，移除 Prometheus job/规则，撤销新增 PermitOpen/-L；保留 TSDB，不执行 `docker compose down -v`。

## 总文档处理

`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 属于监测侧总文档，当前为功能分支，未在本次直接修改；`/metrics` 为非业务运维端点，已在本 change-note、设计说明和部署说明中记录。集成阶段如需在总文档登记，按仓库规则统一同步。

# Smokescreen fork 补丁清单（基线）

本文件是本 fork（`ops/link-check-proxy/fork/`）计划实施的安全补丁基线清单。
上游基线锁定于 `../upstream.lock.json`（commit `131fba29ce1e3c2b9d78f359a2fb633703d5013d`，
archive_sha256 `c79a7ee3…e57850`），由 `../scripts/import-upstream.ps1` 导入，`fork/` 与上游逐字节一致。

实施约定：每个补丁完成后，在其条目「状态」处勾选 `[x]`，并补记实际提交 / 测试结果。
新增的 Go 测试文件放回对应包目录；测试目标名如未特别说明均指 `fork/` 内同名文件或新增文件。

---

## P1. 协议 / key parser 加固

- **内容**：加固配置解析与 ACL policy 解析器对畸形输入（非法 key、超长 key、异常协议头、错误格式 YAML）的容错与拒绝，避免 panic / 误放行。
- **关联修改文件**：`fork/pkg/smokescreen/config.go`（`parseRanges` / `parseAddresses` / `SetResolverAddresses` / `NewConfig`）、`fork/pkg/smokescreen/config_loader.go`、`fork/cmd/smokescreen.go`（`NewConfiguration`）、`fork/pkg/smokescreen/acl/v1/acl.go`、`fork/pkg/smokescreen/acl/v1/policy.go`、`fork/pkg/smokescreen/acl/v1/yaml_loader.go`。
- **目标测试**：`fork/pkg/smokescreen/config_test.go`（新增）、`fork/pkg/smokescreen/acl/v1/policy_test.go`、`fork/pkg/smokescreen/acl/v1/yaml_loader_test.go`。
- **状态**：`[ ]`

## P2. 生产门禁

- **内容**：生产环境强制校验：必须显式提供凭据/密钥类配置，拒绝缺省空值或回退到测试默认；缺省配置 fail-fast，阻止以不安全默认值启动。
- **关联修改文件**：`fork/pkg/smokescreen/config.go`、`fork/cmd/smokescreen.go`、`fork/pkg/smokescreen/smokescreen.go`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/pkg/smokescreen/prod_guard_test.go`（新增）。
- **状态**：`[ ]`

## P3. DNS 前认证

- **内容**：确保角色识别与 ACL 决策（`role not determined` / `acl.decide_error` 路径）在任何 DNS 解析 / 拨号（`safeResolve` / `dialContext`）之前完成并强制放行/拒绝，杜绝未认证先解析导致的 DNS 外泄。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（`HandleConnectFunc` 附近 role 识别 ~L1345、ACL Decide ~L1399、`dialContext` L475 / `safeResolve` L451）、`fork/pkg/smokescreen/acl/v1/`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/cmd/integration_test.go`。
- **状态**：`[ ]`

## P4. 端口限制

- **内容**：限制可拨号的目标端口集合（仅允许显式配置的端口 / 端口范围，默认拒绝其余），防止通过代理访问任意端口。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（`dialContext` / `selectTargetAddr` / `resolveTCPAddr`）、`fork/pkg/smokescreen/config.go`、`fork/pkg/smokescreen/hostport/`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/pkg/smokescreen/hostport/hostport_test.go`。
- **状态**：`[ ]`

## P5. HTTP deadline

- **内容**：为经代理的普通 HTTP 请求全链路引入截止时间（响应头超时 / 读死等），避免慢速或挂起上游拖死连接。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（`configureTransport` L680 / `HTTPErrorHandler` L597）、`fork/pkg/smokescreen/timeout_conn.go`。
- **目标测试**：`fork/pkg/smokescreen/geo_deadline_test.go`（新增）、`fork/pkg/smokescreen/smokescreen_test.go`。
- **状态**：`[ ]`

## P6. CONNECT 双向 deadline

- **内容**：CONNECT 隧道建立后对双向字节流（客户端↔上游）施加读写截止时间，配合 `timeout_conn` 与 conntrack 防止隧道无限挂起。
- **关联修改文件**：`fork/pkg/smokescreen/timeout_conn.go`、`fork/pkg/smokescreen/conntrack/conn_tracker.go`、`fork/pkg/smokescreen/conntrack/instrumented_conn.go`、`fork/vendor/github.com/stripe/goproxy/https.go`（`handleHttps` / `copyOrWarn` L413）。
- **目标测试**：`fork/pkg/smokescreen/geo_deadline_test.go`（新增）、`fork/pkg/smokescreen/conntrack/conn_tracker_test.go`、`fork/pkg/smokescreen/conntrack/instrumented_conn_test.go`。
- **状态**：`[ ]`

## P7. 上游代理头拒绝

- **内容**：拒绝 / 剥离客户端携带的上游代理指示头（`Proxy-Authorization`、`Proxy-Connection`、`X-Forwarded-*` 等），防止请求被重定向到客户端指定的上游代理（`acl.upstream_proxy_parse_error` L1387 路径需收紧为拒绝而非解析失败放行）。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（role 识别 / ACL Decide 路径）、`fork/vendor/github.com/stripe/goproxy/proxy.go`（`removeProxyHeaders` L129 / `filterRequest` L108）、`fork/vendor/github.com/stripe/goproxy/https.go`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/cmd/integration_test.go`。
- **状态**：`[ ]`

## P8. 健康端点

- **内容**：提供就绪 / 存活健康检查端点（含校验 / 探活语义），供部署探针使用；扩展现有 healthcheck 中间件。
- **关联修改文件**：`fork/pkg/smokescreen/healthcheck.go`（`HealthcheckMiddleware` L15）、`fork/pkg/smokescreen/stats_server.go`、`fork/cmd/smokescreen.go`。
- **目标测试**：`fork/pkg/smokescreen/healthcheck_test.go`（新增）。
- **状态**：`[ ]`

## P9. 指标

- **内容**：补充监测所需指标（拨号耗时、拒绝原因、隧道存活时长、deadline 触发次数等）并确保指标命名与现有 metrics 客户端一致；`ExitStatus` / statsd 标签保持确定性。
- **关联修改文件**：`fork/pkg/smokescreen/metrics/metrics.go`、`fork/pkg/smokescreen/metrics/prometheus_metrics.go`、`fork/pkg/smokescreen/metrics/statsd_metrics.go`、`fork/pkg/smokescreen/smokescreen.go`（`ExitStatus` L113 / `statsdString` L161）。
- **目标测试**：`fork/pkg/smokescreen/metrics/metrics_test.go`、`fork/pkg/smokescreen/metrics/prometheus_metrics_test.go`、`fork/pkg/smokescreen/metrics/statsd_metrics_test.go`。
- **状态**：`[ ]`

## P10. 日志脱敏

- **内容**：日志中脱敏敏感字段（请求头、凭据、查询串、连接对端信息中的敏感片段），确保脱敏发生在所有输出路径。
- **关联修改文件**：`fork/pkg/smokescreen/logruswriter.go`、`fork/pkg/smokescreen/smokescreen.go`（`dialContextLoggerFields` L572 / 各 log 调用点）、`fork/cmd/smokescreen.go`。
- **目标测试**：`fork/pkg/smokescreen/log_redaction_test.go`（新增）、`fork/pkg/smokescreen/smokescreen_test.go`。
- **状态**：`[ ]`

## P11. vendored goproxy hook

- **内容**：在 vendored goproxy（`github.com/stripe/goproxy`）中植入受控钩子：CONNECT 隧道生命周期回调（建立 / 关闭）、deadline 注入点、上游代理头拒绝点；hook 语义须与 P5 / P6 / P7 联动并向后兼容。
- **关联修改文件**：`fork/vendor/github.com/stripe/goproxy/https.go`（`handleHttps` L90 / `dialContext` L75 / `connectDialContext` L83 / `copyOrWarn` L413）、`fork/vendor/github.com/stripe/goproxy/proxy.go`、`fork/vendor/github.com/stripe/goproxy/dispatcher.go`。
- **目标测试**：`fork/pkg/smokescreen/geo_deadline_test.go`（新增）、`fork/pkg/smokescreen/smokescreen_test.go`、`fork/cmd/integration_test.go`。
- **状态**：`[ ]`

---

## 说明

- 基线一致性：任何重新执行 `../scripts/import-upstream.ps1` 都会将 `fork/` 重置回上游基线（仅保留本 PATCHES.md）；实施补丁后重跑导入会丢失补丁，需先导出补丁再重放。
- 补丁验收：全部补丁完成后，必须能通过 `fork/` 内全量 Go 测试与 `ops/link-check-proxy` 集成测试（`backend/` 侧验证按主计划执行）。

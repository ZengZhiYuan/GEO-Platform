# 作品引用链接验活受控代理（配置、部署与受控 smoke）

**分支：** `dev-feat/zzy-optimize_work_citation_tracking_logic`

**设计文档：** `docs/geo-monitor/作品引用链接验活受控代理开发设计.md`（本功能唯一规格入口，含验收矩阵 §15）

## 变更摘要

为作品引用链接检查引入逐跳 SSRF / DNS rebinding 防护与不可续期硬墙钟总时限的受控出网代理（Smokescreen fork + deadline 签名头），并配套宿主机 firewall（iptables / nftables 互斥后端）、Compose 覆盖文件、受控 smoke 脚本与部署/回滚文档。

## 新增配置

- **`WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE`**（Settings 键，`backend/app/core/config.py`）：受控代理 deadline 签名密钥文件容器内路径。`APP_ENV=prod` 且 `WORK_TRACKING_LINK_CHECK_ENABLED=true` 时 fail-fast 必填（非 prod 或链接检查关闭不校验）。文件只被专用 Worker preflight 与代理启动时读取；API、scheduler 和其他 Worker 不挂载 secret 也不读文件（env_file 会将该键带入所有服务的 Settings，但消费方只有专用 Worker 与代理）。
- **部署专用键**（Compose 覆盖文件与宿主机 firewall 使用，不进入 Settings）：`LINK_CHECK_PROXY_IMAGE`（代理镜像不可变 digest，`${VAR:?...}` 强制提供）、`LINK_CHECK_DEADLINE_KEYS_FILE`（secret 宿主机文件路径）、`LINK_CHECK_FIREWALL_BACKEND`（`iptables|nftables`）、`LINK_CHECK_CONTROL_ALLOW_FILE`（control allow 文件路径，默认 `/etc/link-check-proxy/link-check-control.allow`）。
- **固定网络拓扑**（示例网段，部署前必须预检冲突）：control `172.30.249.0/29`（Worker `172.30.249.2`）、client `172.30.250.0/29`（internal；Worker `172.30.250.2`、代理 `172.30.250.3`）、egress `172.30.251.0/29`（代理 `172.30.251.3`）。变更必须同步 `docker-compose.yml` 与 `ops/link-check-proxy/firewall/` 规则。
- `.env.example` 全部使用安全空值/默认，不包含 key、signature、真实内网地址或 registry 凭据。

## 接口与数据库

无 API 契约变化、无数据库结构变化、无迁移。`request_failed` 语义保持：代理不可达、签名门禁失败、DNS 失败、硬超时、限流和防火墙拒绝均按请求失败处理，不直接证明作品 URL 无效；失败次数与 `unknown` 转换沿用现有业务规则；代理故障不写 redirect/canonical 别名，链接状态变化不修改历史引用事件和汇总事实。

## Compose / firewall 影响

- 新增 `docker-compose.link-check-proxy.yml` 覆盖文件：代理 + 三张 /29 网络 + secret + 健康检查 + 资源约束；`worker-work-link-check` 启动链改为 preflight → Dramatiq（失败退出码 2，由 restart policy 拉起）。必须与 `docker-compose.yml` 合并使用（`docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml`）；基础编排保持直接 dramatiq 启动，不合并覆盖文件时行为不变。
- **2026-09-01 更新：** 覆盖文件已并入 `docker-compose.yml` 并删除（代理、三张 /29 网络、secret、专用 Worker 全部内置，`${LINK_CHECK_PROXY_IMAGE:?...}` / `${LINK_CHECK_DEADLINE_KEYS_FILE:?...}` 缺失即 compose 解析 fail-fast）。Jenkinsfile / Jenkinsfile.prod 部署时自动把本次构建的代理镜像 digest 写入部署目录 `.env` 的 `LINK_CHECK_PROXY_IMAGE`，先 `docker compose up -d --no-build link-check-proxy`（digest 未变化 no-op，不停止代理）再拉起后台服务列表，`worker-work-link-check` 的 `depends_on: link-check-proxy: condition: service_healthy` 保证代理健康后才启动专用 Worker。README、设计文档 §8.3/§20、smoke.sh（`SMOKE_COMPOSE_ARGS` 默认单文件）、iptables.sh 提示均已同步。
- Docker Compose 要求 ≥ 2.33.1（`gw_priority`）；宿主机 firewall 仅支持 Linux Docker Engine（Docker Desktop 不受支持）。
- 宿主机 firewall 规则只操作本功能专用对象（带 `geo-link-check` 注释的 `DOCKER-USER` 规则 / `inet geo_link_check` nftables 表），卸载只删专用规则；密钥轮换采用新旧并存窗口。

## smoke

- 新增 `ops/link-check-proxy/scripts/smoke.sh`（Linux shell，宿主机构成，不进入最终镜像）：默认不发起任何公网请求（未提供 URL 打印用法退出 0）；公网 HTTP/HTTPS/慢流/多跳/私网重定向/IPv6-only URL 必须由操作者显式提供；签名门禁（缺失/伪造/未知 key_id → 403、过期 → 504）、私网/元数据拒绝、22/5432/6379 拒绝（`--with-firewall` 附加 Worker 绕过与规则存在性）、代理停止与重启后 IP/路由/规则（`--restart-cycle`）只输出场景、状态码、耗时和低基数原因，不输出签名/secret/完整 URL query。

## 测试

- `backend/tests/test_config.py`：`.env.example` 白名单同步（`_SETTINGS_FIELDS_IN_ENV_EXAMPLE` 增加 `WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE`；`_DEPLOYMENT_ONLY_ENV_EXAMPLE_KEYS` 增加四个 `LINK_CHECK_*` 部署键），与 `.env.example` 原子更新。
- `backend/tests/test_deployment_contract.py`：既有 README / `.env.example` 契约断言保持通过（worker 默认值、链接检查 Worker 与连接预算、发布/回滚 runbook 等）。
- `backend/tests/test_link_check_proxy_deployment_contract.py`、`backend/tests/geo_monitoring/test_work_link_proxy_deadline.py`、`backend/tests/worker/preflight/test_work_link_check.py`：前序任务已落地，本任务未改动。
- smoke.sh 通过 `bash -n` 语法校验；firewall 脚本由 Task 11 的 bats / shellcheck 覆盖。

## 文档

- `README.md`：新增「链接验活受控代理部署」段（前置条件、密钥文件、合并 Compose、发布顺序、指标与日志、回滚）；修正「默认每 300 秒扫描首次检查（28,800 条/天）」的过时描述为当前事实——首次检查扫描由 `WORK_CITATION_PROJECTION_SCAN_SECONDS`（默认 60 秒）驱动，`WORK_TRACKING_LINK_CHECK_SCAN_SECONDS` 不是首次检查来源。
- `.env.example`：新增上述配置键与固定拓扑注释。
- 本功能不修改监测总 API 文档（`docs/API接口文档.md`）与原型映射（`docs/原型功能_API映射整合精简版.md`）。

## 回滚

1. `WORK_TRACKING_LINK_CHECK_ENABLED=false` 并重建或热更新链接检查 Worker；
2. 确认队列不再消费新验活任务、在飞任务在 10 秒上限内结束；
3. 停止代理；
4. 以本功能专用规则标识删除 firewall 规则（`ops/link-check-proxy/firewall/iptables.sh uninstall`）；
5. 删除专用网络前确认没有容器连接；
6. 保留已有作品、别名、链接状态和引用事实，不执行数据库 downgrade 或数据删除。

应用代码需要回退时，必须先关闭链接检查——旧 Worker 不会生成代理强制要求的签名头。

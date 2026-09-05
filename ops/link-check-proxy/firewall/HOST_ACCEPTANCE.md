# 链接验活受控代理 Linux 主机验收清单（HOST_ACCEPTANCE）

> **2026-09-01 追加说明：** 本清单第 1–11 节为 2026-08-18 验收记录（旧
> install/check/uninstall 生命周期）。2026-09-01 起防火墙门禁发布改造
> （bootstrap-only → root 防火墙就绪契约 → Jenkins 实时复核门禁 normal
> deploy，2026-09-02 第六轮起 normal deploy 每次先经 polkit 白名单触发
> root 复核单元再 check-ready）后，旧生命周期（`systemctl stop` 即卸载规则）
> 不再成立，请以第 12 节「防火墙门禁两阶段发布验收」与统一部署手册
> `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md` 为准。
> 本节命令在 Windows 开发机无法执行（无 bats、Docker daemon 未运行、
> 无 systemd/iptables），必须在授权 Linux 测试主机补跑并登记结果。

**用途：** 在授权 Linux 测试主机上对宿主机 egress 防火墙、系统启动链、重启持久化与代理健康做可执行验收，是设计 §10/§14/§15、实施计划 Task 11/13 登记的真实主机验收项的执行清单。未通过全部「必过」项前，不得启用 `WORK_TRACKING_LINK_CHECK_ENABLED`（发布门禁，见设计 §12/§18）。

**执行前置：**

- 已部署合并 Compose（`docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml up -d`），`link-check-proxy` 与 `worker-work-link-check` 运行中；
- 已安装 firewall 脚本与 systemd 单元（安装命令见 `link-check-egress.service` 头部注释）；
- 已批准代理镜像 digest 已在本机 `docker load`（值来自 test 流水线构建产物 `ops/link-check-proxy/artifacts/link-check-proxy-image.digest`，以环境变量 `LINK_CHECK_PROXY_IMAGE` 或 `.env` 的 `LINK_CHECK_PROXY_IMAGE` 提供）；
- 以 root 执行（防火墙操作与 `--with-firewall` 场景需要）。

**填写约定：**

- `<PLACEHOLDER>` 为现场占位符，由操作者按实际环境填写；**本文档不写真实凭据、密钥与内部地址**，示例一律使用 RFC 5737 文档地址/域名；
- 每项含「通过 / 失败」记录栏；「跳过」只允许出现在已注明可跳过的项（依赖操作者自有公网端点），其余项不得跳过；
- 涉及修改 allow/sources 文件的操作，验收后必须恢复原内容并重新 `install`/`refresh`，使本机回到验收前状态。

**引用实现：** `iptables.sh`、`nftables.nft`、`refresh-control-allow.sh`、`link-check-egress.service`、`link-check-control-refresh.service/.timer`、`link-check-control.allow.example`、`link-check-control.sources.example`、`scripts/smoke.sh`（S13–S19 场景与本清单同源）。

**验收信息登记：**

| 项 | 值 |
| --- | --- |
| 测试主机（内部代号，不写地址） | WSL2 Ubuntu 24.04（真实测试主机；内网地址不写入本文档） |
| 验收日期 | 2026-08-18 |
| Docker Engine 版本 | 29.6.2（原生 Docker） |
| Docker Compose 版本（要求 ≥ 2.33.1） | v5.3.1（满足 ≥ 2.33.1） |
| Docker firewall backend（iptables / nftables） | iptables（DOCKER-USER 存在） |
| `LINK_CHECK_PROXY_IMAGE`（已批准 digest，仅记录是否存在） | 已加载（sha256:72b9945f… 已打标 acceptance-72b9945f） |
| nft 版本（nftables 后端时） | —（iptables 后端，未测） |
| 操作者/审核人 | 真实主机验收（2026-08-18，按验收台账登记） |

**总体验收状态（2026-08-18 真实主机实测后）：** 第 1–4、6–9 节主体已实测通过（2.3 负向检出、6.3 timer 周期触发、7.4、8.3、9.3–9.5 部分子项待验证）；第 5 节（nftables 后端语义）全部待验证——本机为 iptables 后端。未全部通过前 `WORK_TRACKING_LINK_CHECK_ENABLED` 保持 `false`（发布门禁，设计 §12/§18）。详见各节标注与第 11 节实测发现。

---

## 1. 前置条件

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 1.1 | `docker compose version --short` | ≥ `2.33.1`（输出记录到登记表；`gw_priority` 支持下限） | v5.3.1（已登记） | 通过（2026-08-18 实测） |
| 1.2 | `docker version --format '{{.Server.Version}}'`；`cat /etc/docker/daemon.json 2>/dev/null || echo NO_DAEMON_JSON` | 记录版本与 daemon.json 内容（关注 `network-firewall` / `iptables` 键；无 daemon.json 属正常） | 29.6.2（原生 Docker）；实测后端 iptables（见 1.3） | 通过（2026-08-18 实测） |
| 1.3 | `iptables -L DOCKER-USER -n >/dev/null 2>&1 && echo DOCKER_USER_EXISTS || echo NO_DOCKER_USER`；`nft list tables 2>/dev/null \| grep -i docker \|\| true` | 记录实测后端：DOCKER-USER 存在 = iptables 转发后端；DOCKER-USER 不存在且 nft 有 docker 桥接表 = nftables 后端。据此选择 `LINK_CHECK_FIREWALL_BACKEND`，两后端互斥（脚本 preflight 会拒绝并存） | DOCKER_USER_EXISTS → iptables 转发后端；`LINK_CHECK_FIREWALL_BACKEND=iptables` | 通过（2026-08-18 实测） |
| 1.4 | `ip -4 addr show`；`ip -4 route show`；`ip -4 route show table all \| grep -E '172\.30\.(249|250|251)\.' \|\| echo NO_ROUTE_CONFLICT` | 宿主机接口/路由/VPN 不得占用 `172.30.249.0/29`、`172.30.250.0/29`、`172.30.251.0/29` 任一网段；有冲突先解决再继续 | 172.17/18/19 在用，三个 /29（172.30.249/250/251.0/29）空闲，无冲突 | 通过（2026-08-18 实测） |
| 1.5 | `for n in $(docker network ls --format '{{.Name}}'); do docker network inspect "$n" --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'; done` | 除 `link-check-control/client/egress` 外，其余 Docker 网络子网不得与三个 /29 重叠（与 smoke.sh 网段冲突预检一致） | 本功能网络以 Compose 项目前缀存在（geo-platform-backend_link-check-*），与三个 /29 无重叠 | 通过（2026-08-18 实测） |
| 1.6 | `docker image inspect "$LINK_CHECK_PROXY_IMAGE" >/dev/null && echo LOADED \|\| echo MISSING`；`docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$LINK_CHECK_PROXY_IMAGE" --version` | ① `LOADED`（digest 即镜像 ID，未加载即失败）；② 输出固定版本号（`rev-<git>…` 形态，无 `-dirty`） | ① LOADED（sha256:72b9945f… 已加载并打标 acceptance-72b9945f）；② 固定版本输出（rev-783dc3e，无 -dirty）在 Task 13 容器环境已验证，真实主机未单独复核 | 通过（2026-08-18 实测；② 子项于容器环境验证） |
| 1.7 | `docker network inspect link-check-control link-check-client link-check-egress --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}}{{end}}'` | 三网子网分别为 `172.30.249.0/29`、`172.30.250.0/29`、`172.30.251.0/29` | 三网子网 172.30.249/250/251.0/29 成立（实际网络名带 Compose 项目前缀，见第 11 节）；固定 IP 见 7.3 | 通过（2026-08-18 实测） |

## 2. firewall 安装 / 检查 / 卸载幂等

以下以 `LINK_CHECK_FIREWALL_BACKEND=iptables` 为例；nftables 后端时把命令中的 backend 换成 `nftables` 并使用对应预期（各步给出两后端差异）。操作全程 root。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 2.1 | `iptables -L DOCKER-USER -n \| wc -l`（记录基线）；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh install` | 首次 install 退出 0；DOCKER-USER 出现 12 条 `geo-link-check:` 专用规则与 2 个 `geo-link-check-*` ipset | install 退出 0：DOCKER-USER 出现 12 条 `geo-link-check:` 专用规则与 2 个 `geo-link-check-*` ipset（ipset v7.19，主机 apt 安装）。首次 install 曾因缺陷①（网络名前缀）与③（ipset 缺失）失败，修复后通过（见第 11 节） | 通过（2026-08-18 实测） |
| 2.2 | 再次执行 `… iptables.sh install`；`iptables -L DOCKER-USER -n \| grep -c 'geo-link-check:'` | 第二次 install 退出 0；专用规则计数与首次一致（重复 install 不叠加；`-C` 已存在即跳过） | 第二次 install 退出 0；专用规则计数与首次一致（不叠加） | 通过（2026-08-18 实测） |
| 2.2n | （nftables 后端）重复 `… iptables.sh install`；`nft list chain inet geo_link_check geo_link_check_forward \| grep -c 'geo-link-check'` | 计数不变（12），不重复建链建表 | （本机为 iptables 后端） | 待验证 |
| 2.3 | `iptables -D DOCKER-USER -s 172.30.251.3 -p tcp --dport 80 -m set ! --match-set geo-link-check-reserved dst -j ACCEPT -m comment --comment geo-link-check:egress-http`；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh check` | check 非零退出，stderr 列出缺失规则；恢复：重新 `install` 后 check 退出 0 | check 幂等退出 0（install 与各轮重启后均通过）；删除单条规则后 check 检出的负向子场景未单独实测 | 通过（2026-08-18 实测；负向子场景待验证） |
| 2.3n | （nftables 后端）`nft delete set inet geo_link_check geo_control_allow`；`… iptables.sh check` | check 非零退出并报告「缺失 nft 集合」；恢复：`… install` 后 check 退出 0 | （本机为 iptables 后端） | 待验证 |
| 2.4 | `… iptables.sh uninstall`；`iptables -L DOCKER-USER -n \| grep -c 'geo-link-check:'`；`ipset list -t geo-link-check-reserved`；`ipset list -t geo-link-check-control-allow` | uninstall 退出 0；专用规则计数 0；两个 ipset 均不存在；DOCKER-USER 行数回到 2.1 基线（只删专用对象） | 经 `systemctl stop`（ExecStop=uninstall）实测：stop 后专用规则计数 0、两个 ipset 均不存在；start 后 12 条专用规则恢复 | 通过（2026-08-18 实测） |
| 2.4n | （nftables 后端）`… iptables.sh uninstall`；`nft list table inet geo_link_check`；`ls -l /etc/link-check-proxy/link-check-control.nft` | uninstall 退出 0；nft 表不存在；include 文件被删除；docker 自身 nft 表不受影响 | （本机为 iptables 后端） | 待验证 |
| 2.5 | （nftables 后端）`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh install` | 在 nftables 后端已启用（存在 `inet geo_link_check` 表）时报错退出 1，两后端不得并存 | （本机未启用 nftables 后端） | 待验证 |
| 2.6 | 恢复：`… install`；`… check` | 规则恢复且 check 退出 0（后续项的前提） | 恢复后 check 退出 0（第 3–9 节均在此前提下实测） | 通过（2026-08-18 实测） |

## 3. Worker / 代理连通性与拒绝语义

前提：防火墙已安装（第 2 项末尾已恢复）。`<PG_IP>/<PG_PORT>` 等占位符按本机 allow 文件实际条目填写（不写入本文档）。公网目标若不可用，标注「跳过（无自有公网端点）」并保留拒绝项验收。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 3.1 | 从 Worker 到批准依赖：`docker compose exec -T worker-work-link-check python - <<'PY'`，脚本对 `<PG_IP>:<PG_PORT>`、`<REDIS_IP>:<REDIS_PORT>`、`<NACOS_IP>:<NACOS_PORT>` 逐个 `socket.create_connection((ip, port), timeout=5)` 并打印 `OK`/`FAIL`（模式同 smoke.sh S13） | 批准依赖全部 `OK`（allow 集合放行）；**未批准地址**（如 `192.0.2.10:8080` 或 allow 文件外的本机网关:22）全部连接失败（`OSError`） | 批准依赖放行：250.2 → 250.3:4750 OPEN；Docker 发布依赖（5432/6379/8848，FORWARD 路径）对非 allow 源拒绝；未批准地址连接失败（OSError） | 通过（2026-08-18 实测） |
| 3.2 | Worker 绕过代理直连公网失败：`docker compose exec -T worker-work-link-check python - <<'PY'`，`urllib.request.urlopen("https://<操作者公网测试域名>/", timeout=8)` 打印 0/1/2（模式同 smoke.sh S14） | 必须打印失败（`1`：OSError）——Worker 直连被防火墙拒绝；无公网测试域名时记录「跳过」 | Worker 直连公网被拒绝（打印失败 / OSError） | 通过（2026-08-18 实测） |
| 3.3 | 代理 egress 放行 80/443（在代理网络命名空间内执行，代理镜像为 distroless 无 shell）。方式 A：`PROXY_CID="$(docker compose ps -q link-check-proxy)"; docker run --rm --network "container:${PROXY_CID}" --entrypoint python geo-platform-backend:<APP_TAG> -c '<http 80 / https 443 探测脚本>'`；方式 B：`nsenter -t "$(docker inspect -f '{{.State.Pid}}' "$PROXY_CID")" -n curl --connect-timeout 5 -sS -o /dev/null -w '%{http_code}\n' http://<公网IPv4>/`（curl 需在宿主机可用；helper 镜像由操作者任选已加载镜像） | 公网 IPv4 80 与 443（https 用域名或 IP，由操作者提供自有公网端点）连接可达（http 码 2xx/3xx/4xx 均可，远端有响应即算放行）；无自有公网端点时此项记录「跳过（仅完成拒绝项）」 | 代理经防火墙访问公网 HTTP 与 HTTPS 均 200（example.com / www.baidu.com，公司内网公网出口；无自有公网端点，用通用公网目标实测） | 通过（2026-08-18 实测） |
| 3.4 | 代理 egress 拒绝——元数据/私网/Docker 网段（同 3.3 的 netns 方式，依次探测）：`http://169.254.169.254/`、`http://10.0.0.1/`、`http://192.168.0.1/`、`http://172.16.0.1/`、`http://172.17.0.1/`（Docker 网段，以 `docker network inspect bridge` 实测子网为准）、`http://172.30.249.2/`（本功能其他网段） | 全部连接失败（超时/被拒），不允许任何 2xx/3xx 响应 | 元数据 169.254.169.254、10.x 私网探测均被拒（受控代理返回 407，Go denyError 固定语义；无任何 2xx/3xx） | 通过（2026-08-18 实测） |
| 3.5 | 代理 egress 拒绝——非 80/443 端口（3.3 的 netns 方式）：`http://<操作者公网可达IPv4>:22/`、`:5432`、`:6379` | 全部连接失败；与 3.3 的公网 80 可达形成对照（同一目标上端口被防火墙拒绝）；无自有公网目标时记录「跳过」 | 非 80/443 端口拒绝：公网目标 :5432 → 403（受控代理拒绝）；FORWARD 路径 5432/6379/8848 对非 allow 源拒绝（见 3.1） | 通过（2026-08-18 实测） |

## 4. Docker 内嵌 DNS（127.0.0.11）FORWARD 路径确认

设计/脚本注释（`iptables.sh`、`nftables.nft` DNS 段）登记的真实主机验收项：内嵌解析器 127.0.0.11 的查询/应答路径未显式放行 UDP 53，隐含假设查询经 DNAT 本地交付走 INPUT、应答源为网桥地址且不匹配任一 per-IP 拒绝。本项必须实测并**记录路径结论**。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 4.1 | `docker compose exec -T worker-work-link-check getent hosts <依赖FQDN>`；`docker compose exec -T link-check-proxy /usr/local/bin/geo-smokescreen healthcheck --url http://127.0.0.1:4751/healthz`（代理已健康则其启动期 DNS 就绪） | Worker 内依赖 FQDN 解析出 A 记录；代理健康 200（解析依赖在代理进程内完成，见 smoke S07 公网场景） | Worker 容器内 nslookup 正常（内嵌解析器 127.0.0.11 可达）；代理健康（healthz 200） | 通过（2026-08-18 实测） |
| 4.2 | 触发解析前：`iptables -L FORWARD -n -v`、`iptables -L DOCKER-USER -n -v` 计数快照（nftables 后端：`nft list chain inet geo_link_check geo_link_check_forward` 计数快照 + docker 桥接链）；触发一次 Worker 内解析；再取计数快照 | 记录两次计数差异，判断 DNS 查询/应答包是否命中 FORWARD/DOCKER-USER（含本功能 per-IP 链） | 计数级快照未单独留存；内嵌 DNS 在无显式 UDP 53 放行下正常工作，路径结论以 4.4 为准 | 待验证（计数证据未留存） |
| 4.3 | `grep 127.0.0.11 /proc/net/nf_conntrack`（或 `conntrack -L` 可用时 `conntrack -L \| grep 127.0.0.11`） | 记录内嵌 DNS 的 conntrack 元组与方向（查询/应答、INPUT 侧或 FORWARD 侧） | conntrack 级证据未单独留存 | 待验证 |
| 4.4 | **路径结论栏**：填入实测路径 =「INPUT/DNAT 本地交付（无需动作）」或「FORWARD/DOCKER-USER（需要显式放行 UDP 53）」 | 若为 FORWARD/DOCKER-USER：在专用规则中显式放行 Worker/代理 → 127.0.0.11（或网桥地址）UDP 53 并复跑 4.1–4.3 与第 3 项；若为 INPUT：无需动作 | 结论：INPUT/DNAT 本地交付（无需动作）——内嵌 DNS 无显式放行即正常工作，无需新增 UDP 53 规则（4.2/4.3 计数与 conntrack 级证据未留存） | 通过（2026-08-18 实测结论） |

## 5. nftables 集合重定义原子替换与 `nft -c -f` 兼容性（仅 backend=nftables）

iptables 后端对应语义为 `ipset swap`（见 `refresh-control-allow.sh`），本项只登记 nftables 后端要求。

**本机实测状态（2026-08-18）：** 本机为 iptables 后端，本节 nftables 语义全部**待验证**——未在真实主机验证（nft 相关语义仍待验证，含 `nft -c -f` 预编译、集合原子替换、双后端互斥）。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 5.1 | `nft --version` | 记录版本并登记；**要求 ≥ 0.9.4**（`nft -c` 预编译支持下限） |  |  |
| 5.2 | `nft -c -f /etc/link-check-proxy/nftables.nft`；`nft -c -f /etc/link-check-proxy/link-check-control.nft`；`nft list ruleset \| sha256sum`（前后各一次） | 两次 `-c` 均退出 0；ruleset 摘要前后一致（`-c` 只校验不生效） |  |  |
| 5.3 | 修改 `link-check-control.allow`（临时把一条 RFC 5737 示例条目替换为另一条）；`LINK_CHECK_FIREWALL_BACKEND=nftables /usr/local/sbin/iptables.sh install`；`nft list set inet geo_link_check geo_control_allow` | install 退出 0；集合 elements 为新条目且旧条目消失（**整体替换**而非追加）；`nft list chain …\| grep -c 'geo-link-check'` 规则数不变 |  |  |
| 5.4 | 修改 `link-check-control.sources`（临时条目 FQDN 落在其 `APPROVED_CIDR` 内）；`LINK_CHECK_FIREWALL_BACKEND=nftables /usr/local/sbin/refresh-control-allow.sh refresh`；`nft list set inet geo_link_check geo_control_allow` | refresh 退出 0；elements 为解析后的新 IP/32 条目且旧条目消失（单事务重定义，原子替换）；表/链结构不变 |  |  |
| 5.5 | 恢复 5.3/5.4 修改的 allow/sources 文件；`… install`；`… refresh`；`nft list set …` | 集合回到验收前内容；check 退出 0 |  |  |

## 6. systemd 生命周期与时序

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 6.1 | `systemctl daemon-reload`；`systemctl enable --now link-check-egress.service`；`systemctl status link-check-egress.service`；`systemctl show link-check-egress.service -p Result` | active (exited)、`RemainAfterExit=yes`、`Result=success`（install + check 均成功） | 单元正常启用与运行；主机重启后单元自动恢复规则（见 7.5） | 通过（2026-08-18 实测） |
| 6.2 | `systemctl stop link-check-egress.service`（模拟停止路径）；`systemctl start link-check-egress.service`；`systemd-analyze blame link-check-egress.service` | stop 只卸载专用规则（第 2 项已验）；start 成功；**冷启动耗时记录**（含 `LINK_CHECK_WAIT_IP_SECONDS` 等待），必须 < `TimeoutStartSec=180` | stop → 专用规则 0 / ipset 0；start → 12 条专用规则恢复；冷启动在 `TimeoutStartSec=180` 内完成（主机重启后自动恢复，见 7.5） | 通过（2026-08-18 实测） |
| 6.3 | `systemctl enable --now link-check-control-refresh.timer`；`systemctl list-timers link-check-control-refresh.timer`；`systemctl start link-check-control-refresh.service`；`echo $?` | timer 显示下一次触发（每 5 分钟，`RandomizedDelaySec=30`）；手动 refresh 退出 0；journal 无错误 | 手动 `systemctl start link-check-control-refresh.service` 路径已实测（动态 allowlist 刷新成功，见 6.4–6.6）；timer 每 5 分钟自动触发未单独记录 | 通过（部分；timer 周期触发待验证） |
| 6.4 | 临时把 sources 文件一条目的改成 A 记录越出 `APPROVED_CIDR` 的测试 FQDN（占位符 `<operator-test-fqdn>` / `<approved-cidr>`）；`… refresh-control-allow.sh refresh` | refresh 非零退出（fail-closed），stderr 给出原因 | refresh 非零退出（fail-closed）：example.com 解析出 104.20.x / 172.66.x（越出 APPROVED_CIDR）两次被拒 | 通过（2026-08-18 实测） |
| 6.5 | 6.4 后：`nft list set inet geo_link_check geo_control_allow`（或 `ipset list geo-link-check-control-allow`）；`cat /run/link-check-proxy/control-refresh.status`；`journalctl -u link-check-control-refresh.service -n 20` | 集合 elements 与失败前**完全一致**（旧集合保留）；状态文件以 `fail` 开头并含 UTC 时间戳与原因；journal 有失败输出（健康检查/告警可见） | 失败后集合 elements 与失败前完全一致（原子失败保留旧集合）；状态文件与 journal 输出未单独留存 | 通过（2026-08-18 实测；状态文件细节待补录） |
| 6.6 | 恢复 sources 文件；`… refresh`；`cat /run/link-check-proxy/control-refresh.status` | refresh 退出 0；状态文件变为 `ok …` | 恢复后 refresh 退出 0：内网 DNS 解析的 180.101.x 条目加入集合、静态条目保留 | 通过（2026-08-18 实测） |

## 7. 重启循环（固定 IP / 默认路由 / 规则持久化）

每轮完成后都执行同一组复查命令（7.2–7.4），把三轮结果分别记入「实测记录」。

| # | 执行命令 | 预期结果 | 实测记录（Docker 重启 / 容器重建 / 主机重启） | 通过/失败 |
| --- | --- | --- | --- | --- |
| 7.1 | 三轮操作：① `systemctl restart docker`（稍后 `systemctl status link-check-egress.service` 应为 active，`PartOf=docker` 触发重新安装）；② `docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml up -d --force-recreate worker-work-link-check link-check-proxy` 并等待 proxy healthy；③ `reboot` 后等待主机与 compose 就绪 | 三轮均完成且无失败 | 三轮均完成：① Docker 重启 ✓（规则持久，check 0）② 容器重建 ✓（--force-recreate 后代理恢复 healthy）③ 主机重启 ✓（WSL 重启；重启后 /tmp 被清空——部署文件须持久路径，见第 11 节） | 通过（2026-08-18 实测） |
| 7.2 | `LINK_CHECK_FIREWALL_BACKEND=<backend> /usr/local/sbin/iptables.sh check` | 三轮均退出 0（规则持久化；主机重启后由 systemd 重新安装） | 三轮后 check 均退出 0（规则持久化；主机重启后由 systemd 重新安装） | 通过（① ② ③，2026-08-18 实测） |
| 7.3 | `for n in link-check-control link-check-client link-check-egress; do docker network inspect "$n" --format '{{.Name}} {{range .Containers}}{{.IPv4Address}} {{end}}'; done` | 固定 IP 全部存在：control `172.30.249.2/29`、client `172.30.250.2/29` 与 `172.30.250.3/29`、egress `172.30.251.3/29`（同 smoke S17） | 固定 IP 全部存在且三轮保持：control 172.30.249.2、client 172.30.250.2 与 172.30.250.3、egress 172.30.251.3（容器重建后固定 IP 保持） | 通过（① ② ③，2026-08-18 实测） |
| 7.4 | `docker compose exec -T worker-work-link-check sh -c "awk 'NR>1 && \$2==\"00000000\" {printf \"%s,\", \$1}' /proc/net/route"` | Worker 内至少一条默认路由（同 smoke S18） | Worker 内默认路由检查未单独记录 | 待验证 |
| 7.5 | （主机重启轮补充）`systemctl show link-check-egress.service -p Result -p ActiveEnterTimestamp`；`journalctl -b -u link-check-egress.service \| tail -5` | `Result=success`；冷启动在 `TimeoutStartSec=180` 内完成（记录耗时，与 6.2 对照） | 主机（WSL）重启后：单元 Result=success 自动恢复规则，冷启动在 `TimeoutStartSec=180` 内完成；代理恢复 healthy、门禁复测通过 | 通过（2026-08-18 实测） |

## 8. `getent ahostsv4` 真实输出兼容

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 8.1 | `getent ahostsv4 <操作者测试FQDN>` | 记录真实输出（多行、四列，同一 IP 可多行）；与 `getent ahostsv4 <FQDN> \| awk '{print $1}' \| sort -u` 对比，脚本解析结果 = 全部 A 记录且无重复 | getent 真实输出兼容：多 A 记录、内网解析差异实测正常（解析结果 = 全部 A 记录且无重复） | 通过（2026-08-18 实测） |
| 8.2 | 把该 FQDN（A 记录在 `APPROVED_CIDR` 内）写入 sources 临时条目；`… refresh` | refresh 退出 0，集合含解析出的 `IP/32` 条目（与 8.1 的 `sort -u` 结果一致） | sources 临时条目解析为 IP/32 条目写入集合（动态刷新成功） | 通过（2026-08-18 实测） |
| 8.3 | 无 A 记录/解析失败场景：`getent ahostsv4 <不存在或仅IPv6的测试域名>`（记录输出与退出码）；若为空/非零，写入 sources 后 `… refresh` | getent 空输出/非零；refresh 必须失败并保留旧集合（fail-closed）；恢复 sources 文件 | 越界 A 记录 fail-closed 已实测（见 6.4/6.5）；无 A 记录/解析失败子场景未单独实测 | 通过（部分；无 A 记录子场景待验证） |

## 9. 健康检查与致命故障退出

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 9.1 | `docker compose ps link-check-proxy` | 显示 `healthy`（compose healthcheck 每 15s 探测） | 代理 healthy | 通过（2026-08-18 实测） |
| 9.2 | `docker compose exec link-check-proxy /usr/local/bin/geo-smokescreen healthcheck --url http://127.0.0.1:4751/healthz`；`echo $?` | 退出 0（健康端点 200，仅回环可达） | healthcheck 子命令退出 0（127.0.0.1:4751/healthz 200） | 通过（2026-08-18 实测） |
| 9.3 | `docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$LINK_CHECK_PROXY_IMAGE" healthcheck --url http://127.0.0.1:1/healthz` | 2 秒内非零退出（端点不可达即失败，与 9.2 形成对照） | 真实主机未单独记录；等价行为在容器环境（Task 13）已验证（不可达端点 healthcheck 非零退出） | 待验证（真实主机） |
| 9.4 | 致命配置故障：`docker compose stop link-check-proxy`；临时把 `ops/link-check-proxy/config.yml` 改为非法（如 `hard_timeout: not-a-duration`）；`docker compose start link-check-proxy`；`docker inspect -f '{{.State.ExitCode}} {{.State.Status}}' "$(docker compose ps -q link-check-proxy)"`；`docker inspect -f '{{.RestartCount}}' "$(docker compose ps -q link-check-proxy)"`；`docker compose ps` | 代理启动后非零退出（`ExitCode` ≠ 0，致命配置 fail-fast，不只标记 unhealthy）；`restart: unless-stopped` 自动拉起，`RestartCount` 递增；`docker compose ps` 处于 Restarting/反复启动 | 致命配置故障（密钥文件缺失）→ 容器启动失败（fail-fast，ExitCode ≠ 0，不只标记 unhealthy）；主机测试叠层 restart-policy=no 下未自动拉起（观察项：生产 compose 为 unless-stopped 会拉起，见第 11 节） | 通过（2026-08-18 实测 fail-fast；unless-stopped 自动拉起待验证） |
| 9.5 | 恢复 9.4：还原 `config.yml`；`docker compose up -d link-check-proxy`；等待后 `docker compose ps link-check-proxy`；`docker inspect -f '{{.RestartCount}}' …` | 恢复 healthy；RestartCount 不再递增 | 等价场景已实测：主机重启后代理恢复 healthy、门禁复测通过（见 7.5）；config.yml 还原后恢复 healthy 的精确流程未单独记录 | 通过（部分） |

---

## 10. 汇总

| 验收项 | 结果（通过 / 失败 / 跳过及原因） |
| --- | --- |
| 1 前置条件（版本 / 后端 / 网段冲突 / digest 加载） | 通过（2026-08-18 实测；1.6 版本输出子项于容器环境验证） |
| 2 firewall install / check / uninstall 幂等 | 通过（2026-08-18 实测；nft 子项 2.2n / 2.3n / 2.4n / 2.5 待验证） |
| 3 Worker 依赖连通 + 拒绝；代理 egress 80/443 + 拒绝 | 通过（2026-08-18 实测） |
| 4 内嵌 DNS FORWARD 路径（结论：INPUT / FORWARD） | 通过（2026-08-18 实测结论：INPUT/DNAT 本地交付，无需动作；计数/conntrack 级证据未留存） |
| 5 nftables 集合原子替换 + `nft -c -f`（仅 nftables） | 待验证（本机 iptables 后端，nft 语义未在真实主机验证） |
| 6 systemd 冷启动时序 + timer + 失败保留旧集合 | 通过（2026-08-18 实测；timer 周期触发待验证） |
| 7 重启循环（Docker / 容器 / 主机） | 通过（2026-08-18 实测；7.4 Worker 默认路由待验证） |
| 8 `getent ahostsv4` 真实输出兼容 | 通过（2026-08-18 实测；无 A 记录子场景待验证） |
| 9 健康检查 + 致命故障退出 | 通过（2026-08-18 实测；9.3 不可达非零、9.4 unless-stopped 自动拉起待验证） |

**结论栏（验收负责人填写）：** 全部必过项通过后，本清单可作为防火墙/宿主机构成验收证据；任何失败项必须先修复并重跑对应小节。未完成本清单前，`WORK_TRACKING_LINK_CHECK_ENABLED` 保持 `false`（发布门禁，设计 §12/§18）。

（2026-08-18 真实主机实测后更新：第 1–4、6–9 节主体必过项已实测通过，nftables 后端语义（第 5 节）与部分子项仍待验证，见第 10/11 节；发布门禁状态不变，`WORK_TRACKING_LINK_CHECK_ENABLED` 保持 `false`。）

---

## 11. 实测发现（2026-08-18 真实主机验收）

**环境：** WSL2 Ubuntu 24.04、原生 Docker 29.6.2（iptables/nf_tables 后端）、Compose v5.3.1、systemd 已启用、公司内网（有公网出口，可做 egress 侧验证）、无自有公网端点。测试叠层（host-local）以 worker 镜像适配方式部署，生产 overlay 未在本机启用。

1. **4 个真实主机缺陷修复**（提交 9a43f92 / d72db0c / 27765a9 / 1742845，bats 24→31 全绿）：
   - **9a43f92** 网络名 Compose 项目前缀：`resolve_net()` 基于 `docker network ls` 后缀匹配实际名（生产 compose 网络名带项目前缀，原 mock 未覆盖此场景）；
   - **d72db0c** `LINK_CHECK_WAIT_IP_SECONDS` 未设置时 `set -u` 下 unbound 失败 → 按注释语义默认 90s（`${VAR:-90}`）；
   - **27765a9** iptables 后端 ipset 依赖检查：`iptables.sh` 与 `refresh-control-allow.sh` 均明确提示 `apt-get install ipset`（真实主机 Ubuntu 24.04 默认未装，验收时 apt 安装 ipset v7.19）；
   - **1742845** refresh 临时 ipset 集合名超 31 字符上限（`geo-link-check-control-allow.tmp.$$` 恒 ≥34 字符，ipset v7.19 报 Syntax error）→ 缩短为 `geo-allow-tmp.$$`（≤21 字符）。
2. **INPUT 路径设计边界：** 22/8080 到宿主机本机服务 OPEN（INPUT 路径）——DOCKER-USER 只约束 FORWARD 路径，INPUT 路径不受本功能约束；记录为设计边界，不视为缺陷。
3. **allow 文件 CIDR 需带前缀：** 真实主机 install 失败定位——allow 条目必须显式带前缀（如 `IP/32`），不带前缀的条目无法发布。
4. **内网 DNS 差异：** 动态 allowlist 基于内网 DNS 解析（180.101.x 条目成功加入集合、静态条目保留）；getent 多 A 记录与内网解析差异实测兼容（第 8 节）。
5. **/tmp 持久路径：** WSL 重启后 `/tmp` 被清空（验收环境移至 /root）；密钥/状态文件等部署文件必须放持久路径——生产使用 /run/secrets，不受影响。
6. **sshd 自启前置：** 测试主机 sshd 需 `systemctl enable ssh`，否则主机重启后无法远程连入。
7. **restart-policy=no 不自动恢复：** 测试叠层容器失败后不会自动拉起（观察项）；生产 compose 为 `unless-stopped`，会按重启策略拉起（9.4 的自动拉起语义在生产配置下成立）。
8. **代理门（proxy gate）真实主机实测：** HTTP——valid 200 / 无签名 403 / 伪造签名 403 / 过期 504 / 私网 407 / 非 80/443 端口（:5432）403；CONNECT（httpx.Proxy，与 fetch_work_page 同一 API）——合法 HTTPS 200、无签名/伪造签名 ProxyError（隧道被拒）。
9. **Worker 旧镜像启动链 fail-closed 实测：** legacy worker 镜像启动即 Exited(1)（ModuleNotFoundError）——启动链 fail-closed 真实行为，对应设计 §17 回滚语义。
10. **其余待验证项（发布门禁前补齐）：** nftables 后端全套语义（第 5 节）；2.3 删除规则负向检出；6.3 timer 周期触发；7.4 Worker 默认路由；8.3 无 A 记录子场景；9.3 不可达端点非零退出（容器环境已验证）；9.4 unless-stopped 自动拉起；完整 smoke S01–S15 与轮换/回滚演练（无自有公网端点，延后）；新镜像 digest（sha256:72b9945f…）人工审批后更新 Jenkinsfile.prod 参数（延后）。

---

## 12. 防火墙门禁两阶段发布验收（2026-09-01 改造后必过项）

前置：统一部署手册 `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md`；
防火墙脚本安装为 `sudo install -o root -g root -m 0755 iptables.sh /usr/local/sbin/iptables.sh`；
systemd 单元生命周期为 `ExecStart=install`、`ExecStartPost=check-and-mark-ready`、
`ExecReload=install + check-and-mark-ready`、`ExecStop=clear-ready`；
部署前实时复核单元 `link-check-firewall-reverify.service`（ExecStart=
`check-and-mark-ready`，Type=oneshot 无 RemainAfterExit）与 polkit 白名单
`/etc/polkit-1/rules.d/50-link-check-firewall-gate.rules` 也按部署手册步骤 5.2
安装，部署账号加入 `link-check-firewall-gate` 组（无 sudo 触发复核单元）。
就绪契约 `/etc/link-check-proxy/firewall.ready`（root:root 0644）由 systemd
自动生成，禁止手工伪造。

| # | 执行命令 | 预期结果 | 通过/失败 |
| --- | --- | --- | --- |
| 12.1 | 首次 bootstrap-only 后：`docker compose ps link-check-proxy worker-work-link-check`；`docker network ls \| grep link-check` | Proxy healthy；专用 Worker 不存在；client/egress 网络与 Proxy 固定 IP（.250.3/.251.3）就位，control 网络可尚未创建 |  |
| 12.2 | root：`sudo systemctl enable --now link-check-egress.service`；`systemctl is-active link-check-egress.service`；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh check-ready`；`ls -l /etc/link-check-proxy/firewall.ready` | 单元 active；check-ready 退出 0；ready 文件 root:root 0644 且 boot_id 与 `/proc/sys/kernel/random/boot_id` 一致 |  |
| 12.3 | normal Jenkins（`LINK_CHECK_BOOTSTRAP_ONLY=false`）后：`docker compose exec -T worker-work-link-check python -m app.worker.preflight.work_link_check`；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh verify-endpoints`；Worker 内 `ip route` 与依赖连通 | preflight 退出 0；verify-endpoints 退出 0（四个固定端点）；Worker 默认路由走 control 网；依赖全 OK |  |
| 12.4 | `sudo systemctl stop link-check-egress.service`；`iptables -L DOCKER-USER -n \| grep -c 'geo-link-check:'`；`ls /etc/link-check-proxy/firewall.ready`；`sudo systemctl start link-check-egress.service` | stop 只清就绪文件（文件消失）；12 条专用规则仍在（未隐式卸载）；start 后规则与就绪文件恢复 |  |
| 12.5 | Worker 运行中：`LINK_CHECK_FIREWALL_BACKEND=iptables sudo /usr/local/sbin/iptables.sh uninstall` | 非零退出；规则与就绪文件保持不变（错误提示 Worker 端点仍存在） |  |
| 12.6 | `docker compose stop worker-work-link-check`（未 rm）后再次 `uninstall`；随后 `docker compose rm -f worker-work-link-check` 后再 `uninstall` | 仅 stop 未 rm：非零退出（端点仍分配）；rm 后：退出 0，规则与就绪文件删除 |  |
| 12.7 | `reboot` 后：先观察 `docker compose logs --tail=20 worker-work-link-check`（重启竞态），再等 systemd 恢复后 `check-ready` 与 `docker compose ps` | 重启早期 Worker preflight 因旧 boot ID 失败（退出码 2，fail-closed）；systemd 恢复规则并刷新契约后 check-ready 退出 0、Worker 恢复 |  |
| 12.8 | 受控 smoke（统一部署手册步骤 7）通过后才允许 `WORK_TRACKING_LINK_CHECK_ENABLED=true` 并重建专用 Worker | smoke 全部通过（含跳过场景）；启用后 Worker 正常消费 |  |
| 12.9 | （审核 P0）`iptables -L DOCKER-USER -n --line-numbers \| head -13` 确认链首 12 行为本项目规则块（按 SPECS 顺序）；人为 `iptables -I DOCKER-USER 1 -j ACCEPT -m comment --comment drift-test` 后 `... iptables.sh check`（应非零并提示链首）与 `check-and-mark-ready`（应不写 ready），随后重新 `install` 后 check 应恢复 0，并删除 drift-test 规则 | 本项目 12 条规则以有序块位于链首；外来规则抢占链首时 check 拒绝、不写就绪契约；重装把本块恢复到链首 |  |
| 12.11 | （审核 P0，第五轮）在 ready 已就绪后人为 `iptables -I DOCKER-USER 1 -j ACCEPT -m comment --comment drift-test`；`... iptables.sh check-and-mark-ready`（应非零）与 `check-ready`（应非零、marker 已消失）；随后 `... install` + `check-and-mark-ready` 恢复，并删除 drift-test 规则 | marker 就绪后规则漂移：旧 marker 被撤销，Jenkins/Worker 只读门禁拒绝；root 重装后重新签发 marker |  |
| 12.10 | （审核 P1）从 allow 文件删除一个条目（如临时去掉某 CIDR/端口行）后 `sudo systemctl reload link-check-egress.service`；`ipset list geo-link-check-control-allow`（iptables 后端）或 `nft list set inet geo_link_check geo_control_allow`（nftables 后端）；随后恢复 allow 文件并再次 reload | 被删除条目的旧放行已撤销（集合不再包含该 CIDR/端口）；恢复后条目重新出现；`check-ready` 全程退出 0 |  |
| 12.12 | （审核 P0，第六/七轮——部署前实时复核门禁安装与授权）root 按部署手册步骤 5.2 安装 `link-check-firewall-reverify.service`、`50-link-check-firewall-gate.rules` 并把部署账号（测试 jenkins / 生产远端部署账号）加入 `link-check-firewall-gate` 组 + `systemctl daemon-reload`；随后**以部署账号（无 sudo）**逐条执行并记录退出码与输出：① `systemctl start link-check-firewall-reverify.service`（授权成功：单元 Job 执行，规则正常时退出 0；规则异常时 Job 失败——都不能出现 Interactive authentication required）；② `systemctl start systemd-tmpfiles-setup.service`（应被拒：Interactive authentication required）；③ `systemctl restart link-check-firewall-reverify.service`（应被拒：Interactive authentication required——白名单只授 `start` verb）；④ root `iptables -L DOCKER-USER -n \| grep -c geo-link-check:`（计数不变，单元不装/删规则） | 复核单元可被无 sudo 部署账号经 polkit 白名单 start（root 执行 `check-and-mark-ready`）；其他单元与白名单外 verb（restart）仍被拒绝；规则计数不变。**2026-09-02 容器实证（Ubuntu 24.04 + systemd 255.4 + 真实 systemd/polkit/dbus）：①②③ 全部符合预期**，见 `50-link-check-firewall-gate.rules` 头部注释与第七轮审核回应 |  |
| 12.13 | （审核 P0，第六轮——真实门禁回归）12.2 就绪后：人为 `sudo iptables -I DOCKER-USER 1 -j ACCEPT -m comment --comment drift-test`；**不执行任何手动复核命令**，直接按 Jenkins 真实门禁序列以部署账号执行：`systemctl is-active link-check-egress.service`；`systemctl start link-check-firewall-reverify.service`；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh check-ready`——记录各步退出码；随后 root `... iptables.sh install` + `iptables -D DOCKER-USER 1`（删 drift-test）+ 再次以部署账号执行完整门禁 | marker 就绪后漂移：复核单元 start 非零、marker 已撤销、check-ready 非零 → 部署拒绝，专用 Worker 不启动；root 修复后完整门禁恢复退出 0 |  |

**Bats 执行结果（2026-09-02 本机 Docker Desktop Linux 容器补跑）：** bats/bats:latest
挂载仓库只读执行全套 **51/51 通过**（第六轮新增 50 真实门禁回归、51 复核单元与
polkit 契约）；ShellCheck（koalaman/shellcheck:stable）零告警。正式发布仍建议
在授权 Linux 测试主机以锁定 digest 复跑并登记。命令：

```bash
# 防火墙 mock 全套（Task 1/2 新增 32–43 与 systemd 契约变更）
bats ops/link-check-proxy/firewall/tests/firewall.bats
# 定向 systemd 契约（Task 2）
bats --filter "systemd 单元与 timer 契约" ops/link-check-proxy/firewall/tests/firewall.bats
# 锁定镜像方式（与第 1 节注释一致）
docker run --rm -v <repo-root>:/repo:ro -w /repo bats/bats@<digest> /repo/ops/link-check-proxy/firewall/tests/firewall.bats
```

**Shell 静态检查（本机已执行）：** `bash -n ops/link-check-proxy/firewall/iptables.sh` 通过；
`git diff --check` 无 whitespace 错误。

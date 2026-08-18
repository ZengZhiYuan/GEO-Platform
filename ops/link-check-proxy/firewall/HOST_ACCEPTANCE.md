# 链接验活受控代理 Linux 主机验收清单（HOST_ACCEPTANCE）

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
| 测试主机（内部代号，不写地址） |  |
| 验收日期 |  |
| Docker Engine 版本 |  |
| Docker Compose 版本（要求 ≥ 2.33.1） |  |
| Docker firewall backend（iptables / nftables） |  |
| `LINK_CHECK_PROXY_IMAGE`（已批准 digest，仅记录是否存在） | 已加载 / 未加载 |
| nft 版本（nftables 后端时） |  |
| 操作者/审核人 |  |

---

## 1. 前置条件

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 1.1 | `docker compose version --short` | ≥ `2.33.1`（输出记录到登记表；`gw_priority` 支持下限） |  |  |
| 1.2 | `docker version --format '{{.Server.Version}}'`；`cat /etc/docker/daemon.json 2>/dev/null || echo NO_DAEMON_JSON` | 记录版本与 daemon.json 内容（关注 `network-firewall` / `iptables` 键；无 daemon.json 属正常） |  |  |
| 1.3 | `iptables -L DOCKER-USER -n >/dev/null 2>&1 && echo DOCKER_USER_EXISTS || echo NO_DOCKER_USER`；`nft list tables 2>/dev/null \| grep -i docker \|\| true` | 记录实测后端：DOCKER-USER 存在 = iptables 转发后端；DOCKER-USER 不存在且 nft 有 docker 桥接表 = nftables 后端。据此选择 `LINK_CHECK_FIREWALL_BACKEND`，两后端互斥（脚本 preflight 会拒绝并存） |  |  |
| 1.4 | `ip -4 addr show`；`ip -4 route show`；`ip -4 route show table all \| grep -E '172\.30\.(249|250|251)\.' \|\| echo NO_ROUTE_CONFLICT` | 宿主机接口/路由/VPN 不得占用 `172.30.249.0/29`、`172.30.250.0/29`、`172.30.251.0/29` 任一网段；有冲突先解决再继续 |  |  |
| 1.5 | `for n in $(docker network ls --format '{{.Name}}'); do docker network inspect "$n" --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'; done` | 除 `link-check-control/client/egress` 外，其余 Docker 网络子网不得与三个 /29 重叠（与 smoke.sh 网段冲突预检一致） |  |  |
| 1.6 | `docker image inspect "$LINK_CHECK_PROXY_IMAGE" >/dev/null && echo LOADED \|\| echo MISSING`；`docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$LINK_CHECK_PROXY_IMAGE" --version` | ① `LOADED`（digest 即镜像 ID，未加载即失败）；② 输出固定版本号（`rev-<git>…` 形态，无 `-dirty`） |  |  |
| 1.7 | `docker network inspect link-check-control link-check-client link-check-egress --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}}{{end}}'` | 三网子网分别为 `172.30.249.0/29`、`172.30.250.0/29`、`172.30.251.0/29` |  |  |

## 2. firewall 安装 / 检查 / 卸载幂等

以下以 `LINK_CHECK_FIREWALL_BACKEND=iptables` 为例；nftables 后端时把命令中的 backend 换成 `nftables` 并使用对应预期（各步给出两后端差异）。操作全程 root。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 2.1 | `iptables -L DOCKER-USER -n \| wc -l`（记录基线）；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh install` | 首次 install 退出 0；DOCKER-USER 出现 12 条 `geo-link-check:` 专用规则与 2 个 `geo-link-check-*` ipset |  |  |
| 2.2 | 再次执行 `… iptables.sh install`；`iptables -L DOCKER-USER -n \| grep -c 'geo-link-check:'` | 第二次 install 退出 0；专用规则计数与首次一致（重复 install 不叠加；`-C` 已存在即跳过） |  |  |
| 2.2n | （nftables 后端）重复 `… iptables.sh install`；`nft list chain inet geo_link_check geo_link_check_forward \| grep -c 'geo-link-check'` | 计数不变（12），不重复建链建表 |  |  |
| 2.3 | `iptables -D DOCKER-USER -s 172.30.251.3 -p tcp --dport 80 -m set ! --match-set geo-link-check-reserved dst -j ACCEPT -m comment --comment geo-link-check:egress-http`；`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh check` | check 非零退出，stderr 列出缺失规则；恢复：重新 `install` 后 check 退出 0 |  |  |
| 2.3n | （nftables 后端）`nft delete set inet geo_link_check geo_control_allow`；`… iptables.sh check` | check 非零退出并报告「缺失 nft 集合」；恢复：`… install` 后 check 退出 0 |  |  |
| 2.4 | `… iptables.sh uninstall`；`iptables -L DOCKER-USER -n \| grep -c 'geo-link-check:'`；`ipset list -t geo-link-check-reserved`；`ipset list -t geo-link-check-control-allow` | uninstall 退出 0；专用规则计数 0；两个 ipset 均不存在；DOCKER-USER 行数回到 2.1 基线（只删专用对象） |  |  |
| 2.4n | （nftables 后端）`… iptables.sh uninstall`；`nft list table inet geo_link_check`；`ls -l /etc/link-check-proxy/link-check-control.nft` | uninstall 退出 0；nft 表不存在；include 文件被删除；docker 自身 nft 表不受影响 |  |  |
| 2.5 | （nftables 后端）`LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh install` | 在 nftables 后端已启用（存在 `inet geo_link_check` 表）时报错退出 1，两后端不得并存 |  |  |
| 2.6 | 恢复：`… install`；`… check` | 规则恢复且 check 退出 0（后续项的前提） |  |  |

## 3. Worker / 代理连通性与拒绝语义

前提：防火墙已安装（第 2 项末尾已恢复）。`<PG_IP>/<PG_PORT>` 等占位符按本机 allow 文件实际条目填写（不写入本文档）。公网目标若不可用，标注「跳过（无自有公网端点）」并保留拒绝项验收。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 3.1 | 从 Worker 到批准依赖：`docker compose exec -T worker-work-link-check python - <<'PY'`，脚本对 `<PG_IP>:<PG_PORT>`、`<REDIS_IP>:<REDIS_PORT>`、`<NACOS_IP>:<NACOS_PORT>` 逐个 `socket.create_connection((ip, port), timeout=5)` 并打印 `OK`/`FAIL`（模式同 smoke.sh S13） | 批准依赖全部 `OK`（allow 集合放行）；**未批准地址**（如 `192.0.2.10:8080` 或 allow 文件外的本机网关:22）全部连接失败（`OSError`） |  |  |
| 3.2 | Worker 绕过代理直连公网失败：`docker compose exec -T worker-work-link-check python - <<'PY'`，`urllib.request.urlopen("https://<操作者公网测试域名>/", timeout=8)` 打印 0/1/2（模式同 smoke.sh S14） | 必须打印失败（`1`：OSError）——Worker 直连被防火墙拒绝；无公网测试域名时记录「跳过」 |  |  |
| 3.3 | 代理 egress 放行 80/443（在代理网络命名空间内执行，代理镜像为 distroless 无 shell）。方式 A：`PROXY_CID="$(docker compose ps -q link-check-proxy)"; docker run --rm --network "container:${PROXY_CID}" --entrypoint python geo-platform-backend:<APP_TAG> -c '<http 80 / https 443 探测脚本>'`；方式 B：`nsenter -t "$(docker inspect -f '{{.State.Pid}}' "$PROXY_CID")" -n curl --connect-timeout 5 -sS -o /dev/null -w '%{http_code}\n' http://<公网IPv4>/`（curl 需在宿主机可用；helper 镜像由操作者任选已加载镜像） | 公网 IPv4 80 与 443（https 用域名或 IP，由操作者提供自有公网端点）连接可达（http 码 2xx/3xx/4xx 均可，远端有响应即算放行）；无自有公网端点时此项记录「跳过（仅完成拒绝项）」 |  |  |
| 3.4 | 代理 egress 拒绝——元数据/私网/Docker 网段（同 3.3 的 netns 方式，依次探测）：`http://169.254.169.254/`、`http://10.0.0.1/`、`http://192.168.0.1/`、`http://172.16.0.1/`、`http://172.17.0.1/`（Docker 网段，以 `docker network inspect bridge` 实测子网为准）、`http://172.30.249.2/`（本功能其他网段） | 全部连接失败（超时/被拒），不允许任何 2xx/3xx 响应 |  |  |
| 3.5 | 代理 egress 拒绝——非 80/443 端口（3.3 的 netns 方式）：`http://<操作者公网可达IPv4>:22/`、`:5432`、`:6379` | 全部连接失败；与 3.3 的公网 80 可达形成对照（同一目标上端口被防火墙拒绝）；无自有公网目标时记录「跳过」 |  |  |

## 4. Docker 内嵌 DNS（127.0.0.11）FORWARD 路径确认

设计/脚本注释（`iptables.sh`、`nftables.nft` DNS 段）登记的真实主机验收项：内嵌解析器 127.0.0.11 的查询/应答路径未显式放行 UDP 53，隐含假设查询经 DNAT 本地交付走 INPUT、应答源为网桥地址且不匹配任一 per-IP 拒绝。本项必须实测并**记录路径结论**。

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 4.1 | `docker compose exec -T worker-work-link-check getent hosts <依赖FQDN>`；`docker compose exec -T link-check-proxy /usr/local/bin/geo-smokescreen healthcheck --url http://127.0.0.1:4751/healthz`（代理已健康则其启动期 DNS 就绪） | Worker 内依赖 FQDN 解析出 A 记录；代理健康 200（解析依赖在代理进程内完成，见 smoke S07 公网场景） |  |  |
| 4.2 | 触发解析前：`iptables -L FORWARD -n -v`、`iptables -L DOCKER-USER -n -v` 计数快照（nftables 后端：`nft list chain inet geo_link_check geo_link_check_forward` 计数快照 + docker 桥接链）；触发一次 Worker 内解析；再取计数快照 | 记录两次计数差异，判断 DNS 查询/应答包是否命中 FORWARD/DOCKER-USER（含本功能 per-IP 链） |  |  |
| 4.3 | `grep 127.0.0.11 /proc/net/nf_conntrack`（或 `conntrack -L` 可用时 `conntrack -L \| grep 127.0.0.11`） | 记录内嵌 DNS 的 conntrack 元组与方向（查询/应答、INPUT 侧或 FORWARD 侧） |  |  |
| 4.4 | **路径结论栏**：填入实测路径 =「INPUT/DNAT 本地交付（无需动作）」或「FORWARD/DOCKER-USER（需要显式放行 UDP 53）」 | 若为 FORWARD/DOCKER-USER：在专用规则中显式放行 Worker/代理 → 127.0.0.11（或网桥地址）UDP 53 并复跑 4.1–4.3 与第 3 项；若为 INPUT：无需动作 |  |  |

## 5. nftables 集合重定义原子替换与 `nft -c -f` 兼容性（仅 backend=nftables）

iptables 后端对应语义为 `ipset swap`（见 `refresh-control-allow.sh`），本项只登记 nftables 后端要求。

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
| 6.1 | `systemctl daemon-reload`；`systemctl enable --now link-check-egress.service`；`systemctl status link-check-egress.service`；`systemctl show link-check-egress.service -p Result` | active (exited)、`RemainAfterExit=yes`、`Result=success`（install + check 均成功） |  |  |
| 6.2 | `systemctl stop link-check-egress.service`（模拟停止路径）；`systemctl start link-check-egress.service`；`systemd-analyze blame link-check-egress.service` | stop 只卸载专用规则（第 2 项已验）；start 成功；**冷启动耗时记录**（含 `LINK_CHECK_WAIT_IP_SECONDS` 等待），必须 < `TimeoutStartSec=180` |  |  |
| 6.3 | `systemctl enable --now link-check-control-refresh.timer`；`systemctl list-timers link-check-control-refresh.timer`；`systemctl start link-check-control-refresh.service`；`echo $?` | timer 显示下一次触发（每 5 分钟，`RandomizedDelaySec=30`）；手动 refresh 退出 0；journal 无错误 |  |  |
| 6.4 | 临时把 sources 文件一条目的改成 A 记录越出 `APPROVED_CIDR` 的测试 FQDN（占位符 `<operator-test-fqdn>` / `<approved-cidr>`）；`… refresh-control-allow.sh refresh` | refresh 非零退出（fail-closed），stderr 给出原因 |  |  |
| 6.5 | 6.4 后：`nft list set inet geo_link_check geo_control_allow`（或 `ipset list geo-link-check-control-allow`）；`cat /run/link-check-proxy/control-refresh.status`；`journalctl -u link-check-control-refresh.service -n 20` | 集合 elements 与失败前**完全一致**（旧集合保留）；状态文件以 `fail` 开头并含 UTC 时间戳与原因；journal 有失败输出（健康检查/告警可见） |  |  |
| 6.6 | 恢复 sources 文件；`… refresh`；`cat /run/link-check-proxy/control-refresh.status` | refresh 退出 0；状态文件变为 `ok …` |  |  |

## 7. 重启循环（固定 IP / 默认路由 / 规则持久化）

每轮完成后都执行同一组复查命令（7.2–7.4），把三轮结果分别记入「实测记录」。

| # | 执行命令 | 预期结果 | 实测记录（Docker 重启 / 容器重建 / 主机重启） | 通过/失败 |
| --- | --- | --- | --- | --- |
| 7.1 | 三轮操作：① `systemctl restart docker`（稍后 `systemctl status link-check-egress.service` 应为 active，`PartOf=docker` 触发重新安装）；② `docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml up -d --force-recreate worker-work-link-check link-check-proxy` 并等待 proxy healthy；③ `reboot` 后等待主机与 compose 就绪 | 三轮均完成且无失败 |  |  |
| 7.2 | `LINK_CHECK_FIREWALL_BACKEND=<backend> /usr/local/sbin/iptables.sh check` | 三轮均退出 0（规则持久化；主机重启后由 systemd 重新安装） | ① ② ③ |  |
| 7.3 | `for n in link-check-control link-check-client link-check-egress; do docker network inspect "$n" --format '{{.Name}} {{range .Containers}}{{.IPv4Address}} {{end}}'; done` | 固定 IP 全部存在：control `172.30.249.2/29`、client `172.30.250.2/29` 与 `172.30.250.3/29`、egress `172.30.251.3/29`（同 smoke S17） | ① ② ③ |  |
| 7.4 | `docker compose exec -T worker-work-link-check sh -c "awk 'NR>1 && \$2==\"00000000\" {printf \"%s,\", \$1}' /proc/net/route"` | Worker 内至少一条默认路由（同 smoke S18） | ① ② ③ |  |
| 7.5 | （主机重启轮补充）`systemctl show link-check-egress.service -p Result -p ActiveEnterTimestamp`；`journalctl -b -u link-check-egress.service \| tail -5` | `Result=success`；冷启动在 `TimeoutStartSec=180` 内完成（记录耗时，与 6.2 对照） | ③ |  |

## 8. `getent ahostsv4` 真实输出兼容

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 8.1 | `getent ahostsv4 <操作者测试FQDN>` | 记录真实输出（多行、四列，同一 IP 可多行）；与 `getent ahostsv4 <FQDN> \| awk '{print $1}' \| sort -u` 对比，脚本解析结果 = 全部 A 记录且无重复 |  |  |
| 8.2 | 把该 FQDN（A 记录在 `APPROVED_CIDR` 内）写入 sources 临时条目；`… refresh` | refresh 退出 0，集合含解析出的 `IP/32` 条目（与 8.1 的 `sort -u` 结果一致） |  |  |
| 8.3 | 无 A 记录/解析失败场景：`getent ahostsv4 <不存在或仅IPv6的测试域名>`（记录输出与退出码）；若为空/非零，写入 sources 后 `… refresh` | getent 空输出/非零；refresh 必须失败并保留旧集合（fail-closed）；恢复 sources 文件 |  |  |

## 9. 健康检查与致命故障退出

| # | 执行命令 | 预期结果 | 实测记录 | 通过/失败 |
| --- | --- | --- | --- | --- |
| 9.1 | `docker compose ps link-check-proxy` | 显示 `healthy`（compose healthcheck 每 15s 探测） |  |  |
| 9.2 | `docker compose exec link-check-proxy /usr/local/bin/geo-smokescreen healthcheck --url http://127.0.0.1:4751/healthz`；`echo $?` | 退出 0（健康端点 200，仅回环可达） |  |  |
| 9.3 | `docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$LINK_CHECK_PROXY_IMAGE" healthcheck --url http://127.0.0.1:1/healthz` | 2 秒内非零退出（端点不可达即失败，与 9.2 形成对照） |  |  |
| 9.4 | 致命配置故障：`docker compose stop link-check-proxy`；临时把 `ops/link-check-proxy/config.yml` 改为非法（如 `hard_timeout: not-a-duration`）；`docker compose start link-check-proxy`；`docker inspect -f '{{.State.ExitCode}} {{.State.Status}}' "$(docker compose ps -q link-check-proxy)"`；`docker inspect -f '{{.RestartCount}}' "$(docker compose ps -q link-check-proxy)"`；`docker compose ps` | 代理启动后非零退出（`ExitCode` ≠ 0，致命配置 fail-fast，不只标记 unhealthy）；`restart: unless-stopped` 自动拉起，`RestartCount` 递增；`docker compose ps` 处于 Restarting/反复启动 |  |  |
| 9.5 | 恢复 9.4：还原 `config.yml`；`docker compose up -d link-check-proxy`；等待后 `docker compose ps link-check-proxy`；`docker inspect -f '{{.RestartCount}}' …` | 恢复 healthy；RestartCount 不再递增 |  |  |

---

## 10. 汇总

| 验收项 | 结果（通过 / 失败 / 跳过及原因） |
| --- | --- |
| 1 前置条件（版本 / 后端 / 网段冲突 / digest 加载） |  |
| 2 firewall install / check / uninstall 幂等 |  |
| 3 Worker 依赖连通 + 拒绝；代理 egress 80/443 + 拒绝 |  |
| 4 内嵌 DNS FORWARD 路径（结论：INPUT / FORWARD） |  |
| 5 nftables 集合原子替换 + `nft -c -f`（仅 nftables） |  |
| 6 systemd 冷启动时序 + timer + 失败保留旧集合 |  |
| 7 重启循环（Docker / 容器 / 主机） |  |
| 8 `getent ahostsv4` 真实输出兼容 |  |
| 9 健康检查 + 致命故障退出 |  |

**结论栏（验收负责人填写）：** 全部必过项通过后，本清单可作为防火墙/宿主机构成验收证据；任何失败项必须先修复并重跑对应小节。未完成本清单前，`WORK_TRACKING_LINK_CHECK_ENABLED` 保持 `false`（发布门禁，设计 §12/§18）。

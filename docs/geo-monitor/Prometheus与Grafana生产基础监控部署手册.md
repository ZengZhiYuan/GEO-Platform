# Prometheus 与 Grafana 生产基础监控部署手册

更新日期：2026-11-12。

## 1. 范围与当前部署状态

监控中心部署在测试机 WSL `193.1.2.20`。基础设施监控覆盖整台生产服务器 `121.40.156.97` 的系统资源和 Docker 容器；GEO 应用监控覆盖生产 API `121.40.156.97:8000` 的现有健康与就绪检查。系统、容器和应用 API 分别使用独立仪表盘；不修改应用业务代码，不采集付费平台接口，不接入业务队列或 LLM 指标。

| 项目 | 当前状态 |
| --- | --- |
| Prometheus、Grafana、Blackbox Exporter | 已在测试机部署 |
| 生产 API health / ready | 已配置，部署验收时两项均成功 |
| 生产 Node Exporter、cAdvisor | 已安装，两个指标端口仅监听生产机回环地址 |
| 生产主机 / 容器指标 | 已接入 SSH 隧道；覆盖整台服务器，容器默认 All，可按项目、容器筛选 |
| 基础告警规则 | 已加载 5 条，尚未配置外部通知渠道 |

监控中心目录为 `/opt/geo-observability`，生产采集目录为 `/opt/geo-production-exporters`，均独立于 GEO-Platform 的 Compose 项目。本文所述生产采集、专用 SSH 账号、隧道和目标接入已于 2026-11-11 执行；后文保留安装步骤供重建和审计，**现有环境不要重复执行创建账号、覆盖配置等命令**。后续变更前仍须核对系统、Docker 数据目录和端口。

### 1.1 监控中心的访问与配置

- Grafana：`http://193.1.2.20:3000`，用户名 `admin`。
- 初始随机密码：在测试机以 root 身份读取 `/opt/geo-observability/secrets/grafana-admin-password`。不要将密码写入 Git、本文或聊天记录。
- 仪表盘：保留用户命名的 `121.40.156.97 Production` 文件夹，内含「生产服务器 · 系统监控」「生产服务器 · 容器监控」「GEO 应用 · API 健康检查」三个独立仪表盘。
- Prometheus：仅监听测试机 `127.0.0.1:9090`，Grafana 通过容器网络访问。
- Blackbox Exporter：仅在 Compose 网络内提供服务，不映射宿主机端口。
- 镜像版本：Prometheus `3.16.0`、Grafana OSS `13.3.1`、Blackbox Exporter `0.29.1`；实际 Compose 已固定镜像 digest，记录见服务器 `image-versions.json`。
- 采集间隔 30 秒，指标保留 15 天，同时配置 20 GiB 的保留容量上限；两者先达到者生效。WAL、Head、压缩合并仍需额外空间。
- 容器资源上限：Prometheus 2 CPU / 4 GiB，Grafana 1 CPU / 1 GiB，Blackbox 0.5 CPU / 256 MiB。
- 三个服务均使用 `restart: unless-stopped`。另外配置了 `geo-observability.service` 检查数据盘后启动监控；Windows 登录任务负责重新附加 D 盘 VHDX。

测试机实测为 Ubuntu 24.04 / WSL2，24 个可用逻辑 CPU、约 11 GiB 可用内存，Docker 29.6.2、Compose 5.3.1，systemd 与 Docker 自启动已启用。WSL 虚拟磁盘在 C 盘：Linux 虽显示约 855 GiB 可用，部署时 Windows C 盘实际剩余约 87.6 GiB，应以宿主盘余量共同评估容量。

### 1.2 数据路径

```text
/opt/geo-observability/
├── compose.yml
├── image-versions.json
├── prometheus/
│   ├── prometheus.yml
│   ├── rules/infrastructure.yml
│   └── targets/
│       ├── hosts.json          # 已配置生产 Node Exporter 隧道端口
│       ├── containers.json     # 已配置生产 cAdvisor 隧道端口
│       ├── health.json         # 已配置生产 health URL
│       └── ready.json          # 已配置生产 ready URL
├── blackbox/blackbox.yml
├── grafana/provisioning/
├── grafana/dashboards/
│   ├── production-host.json
│   ├── production-containers.json
│   └── geo-production-api.json
└── secrets/grafana-admin-password
```

当前指标数据位于 `/srv/geo-observability-data/prometheus`；Grafana 用户、设置等位于 `/srv/geo-observability-data/grafana`。它们均为 D 盘 VHDX 内的 ext4 目录，使用禁止自动创建源目录的 bind mount。原 C 盘 Docker 卷 `geo-observability_prometheus-data`、`geo-observability_grafana-data` 已停止使用，暂留作迁移时点的回滚副本；原 Compose 备份路径见服务器 `storage-metadata.json`。

### 1.3 D 盘存储调整：已迁移

测试机 D 盘实际剩余约 308 GiB，可用于监控数据。推荐在 D 盘创建专用 ext4 VHDX，再将监控数据挂载到其中，避免直接将 Prometheus 数据库放到 `/mnt/d` 对应的 NTFS/9p 路径。Prometheus 本地存储要求可靠的 POSIX 文件系统。

已由 Windows 管理员执行 `D:\GEO-Monitoring\Prepare-DataDisk.ps1` 创建并附加新 VHDX，再核对挂载前后的设备清单、确认新增空盘后创建 ext4 文件系统。首次创建命令如下，**本机已经执行，不要重复运行或重新格式化**：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File D:\GEO-Monitoring\Prepare-DataDisk.ps1
```

脚本可先通过文本编辑器查看。它检查管理员身份和 D 盘余量，拒绝覆盖已存在的目标 VHDX，创建 `D:\GEO-Monitoring\monitoring-data.vhdx`（最大 64 GiB、动态增长），并使用 `wsl --mount --vhd ... --bare` 附加到 WSL。它记录挂载前后的块设备列表；不格式化磁盘，不停止当前服务，不迁移数据。如果 VHDX 创建成功但挂载失败，应保留文件并报告错误，不要重复创建或删除文件。

实际挂载点为 `/srv/geo-observability-data`，文件系统 UUID 为 `e51e66e9-2e4e-4d7c-94a3-9e070fc5a40a`。已停止三个监控容器、复制原数据、修改绑定路径、重启并验收；没有停止其他业务服务。64 GiB 为虚拟盘最大容量，按写入动态增长，ext4 显示约 62 GiB 可用容量。

已放到 D 盘的数据包括 Prometheus TSDB、Grafana 数据库及监控组件自身运行日志：

| 数据 | WSL 路径 |
| --- | --- |
| Prometheus 指标、WAL | `/srv/geo-observability-data/prometheus` |
| Grafana 数据库、插件 | `/srv/geo-observability-data/grafana` |
| Prometheus 日志 | `/srv/geo-observability-data/logs/prometheus/prometheus.log` |
| Grafana 日志 | `/srv/geo-observability-data/logs/grafana/grafana.log` |
| Blackbox 日志 | `/srv/geo-observability-data/logs/blackbox/blackbox.log` |
| 迁移前 Docker 日志副本 | `/srv/geo-observability-data/logs/previous-docker` |

三个监控容器关闭 Docker 日志驱动，改为将组件日志写入上述目录；`docker compose logs` 不再是本监控的日志入口。Prometheus / Blackbox 日志按小时检查轮转，按天或达到 20 MiB 轮转，保留 7 份；Grafana 自带轮转，单文件阈值 16 MiB、按天轮转、保留 7 天。

Prometheus 不存储生产应用日志，本次没有部署 Loki 或生产日志集中采集。Docker 镜像、容器元数据、少量系统 journal 和其他应用继续保留原位置；不能把“监控数据在 D 盘”误写为整个 Docker 已迁移。

### 1.4 数据盘恢复与启动

Windows 管理员已执行以下注册脚本，创建 `GEO-Observability-Storage` 计划任务：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File D:\GEO-Monitoring\Register-Startup.ps1
```

任务在注册用户登录 Windows 后延迟 15 秒，以最高权限运行 `D:\GEO-Monitoring\Mount-MonitoringData.ps1`：检查 UUID 设备，必要时附加 VHDX，调用 Linux 数据盘检查脚本并启动监控。它不重启 Windows、WSL 或业务服务。不登录该用户时不会触发这一恢复任务；按本次约定接受停机期间无监控。

Linux `geo-observability.service` 启动前执行 `/opt/geo-observability/ensure-storage.py`，验证指定 UUID 与 ext4 文件系统；缺盘时拒绝启动并重试。数据绑定设置 `create_host_path: false`，避免缺盘时创建空目录写回 C 盘。

需要手工恢复时，在 Windows **管理员 PowerShell** 执行已有启动脚本，不要重复创建 VHDX：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File D:\GEO-Monitoring\Mount-MonitoringData.ps1
Get-ScheduledTaskInfo -TaskName GEO-Observability-Storage
```

Windows 任务日志为 `D:\GEO-Monitoring\startup.log`。Linux 侧检查：

```bash
python3 /opt/geo-observability/ensure-storage.py
findmnt -T /srv/geo-observability-data -o SOURCE,FSTYPE,UUID,SIZE,AVAIL
systemctl status geo-observability.service --no-pager
systemctl list-timers geo-observability-logrotate.timer
```

### 1.5 仪表盘拆分与指标命名（2026-11-12）

| 仪表盘 | 链接 | 范围 |
| --- | --- | --- |
| 生产服务器 · 系统监控 | [打开系统监控](http://193.1.2.20:3000/d/production-host) | 整机 CPU、内存、文件系统与网络 |
| 生产服务器 · 容器监控 | [打开容器监控](http://193.1.2.20:3000/d/production-containers) | 全服务器容器、资源汇总、CPU/内存前 10 和趋势；默认 All |
| GEO 应用 · API 健康检查 | [打开 API 健康检查](http://193.1.2.20:3000/d/geo-production-api) | GEO 的 health/ready 可用性、HTTP 状态码和探测耗时 |

主机和容器的 Prometheus `job` 分别为 `production-host`、`production-containers`；不再携带将其误归为 GEO 项目的 `service=geo-platform` 标签。采集可达性卡片以 job 命名显示，服务器地址在筛选器中单独展示。GEO API 的 `geo-production-health`、`geo-production-ready` 与应用 service 标签继续保留，因为它们确实属于该应用。

基础设施告警同步改为 `ProductionExporterDown`、`ProductionHostCpuHigh`、`ProductionHostMemoryLow`、`ProductionHostDiskLow`，归入 `production-infrastructure` 规则组；应用探针告警 `GeoApiProbeFailed` 单独归入 `geo-api-probes`。阈值、持续时间和级别保持原配置。

改名产生新的指标标签序列，原 `geo-production-host`、`geo-production-containers` 历史仍保留在原 TSDB 中，按既定 15 天 / 20 GiB 策略清理。新仪表盘趋势查询优先使用新 job；同一主机或容器在该时刻没有新序列时才回退到旧序列，避免交接期间重复相加。当前可达性和告警只使用新 job。

旧的混合仪表盘 `geo-production-infrastructure` 已退役，未保留第二套混合入口。修改前的配置、仪表盘和 live API 快照位于 D 盘 `/srv/geo-observability-data/backups/dashboard-split-20261112-104051`；详情见监控中心 `dashboard-split-state.json`。变更通过 Prometheus SIGHUP 和 Grafana provisioning reload 生效，不重启容器，不改动生产端采集组件或 SSH 隧道。

## 2. 推荐的生产连接方式

默认采用 SSH 本地转发，不新增生产公网指标端口：

```text
Prometheus 容器
  → 测试机 Docker host-gateway:19100 → SSH → 生产 127.0.0.1:9100（Node Exporter）
  → 测试机 Docker host-gateway:18088 → SSH → 生产 127.0.0.1:8088（cAdvisor）

Blackbox Exporter → http://121.40.156.97:8000/api/geo-monitoring/health
                 → http://121.40.156.97:8000/api/geo-monitoring/ready
```

Prometheus 已预置 `host.docker.internal:host-gateway`。SSH 隧道只绑定测试机 Docker 网关地址，不绑定 `0.0.0.0`；生产 Exporter 只监听回环地址。生产安全组无需放行 9100、8088。SSH 端口沿用现有受控访问策略。

有现成 VPN / 专网时也可直接采集，但必须将 Exporter 监听地址、生产防火墙来源限制和 Prometheus targets 一并改成实际私网方案，不要直接把指标端口开放到公网。

## 3. 生产服务器：安装两个 Exporter

以下命令在 **121.40.156.97 的生产 Linux 服务器**执行。先取得 root shell，例如执行 `sudo -i`。本文按普通 Linux、Docker Engine、Compose 插件编写，不适用于未经调整的 rootless Docker 或 Kubernetes。

### 3.1 只读检查

```bash
uname -a
nproc
free -h
df -hT /
docker version
docker compose version
docker info --format 'Root={{.DockerRootDir}} Driver={{.Driver}} Cgroups={{.CgroupVersion}}'
ss -lnt '( sport = :9100 or sport = :8088 )'
test -d /dev/disk && echo '/dev/disk exists'
test -c /dev/kmsg && echo '/dev/kmsg exists'
```

确认 9100、8088 未被占用；若已有 Exporter，应优先复用，不能覆盖其配置。若缺少 `/dev/disk`、`/dev/kmsg`，或 Docker 使用非标准存储驱动，先按实际环境调整 cAdvisor 挂载，不要创建伪设备凑齐命令。

生产端初始资源上限合计为 1.25 CPU / 768 MiB；不是资源预占，仍需确认业务高峰时有余量。安装过程不重启应用、Docker 或数据库。

### 3.2 创建独立配置

```bash
test ! -e /opt/geo-production-exporters || {
  echo '目录已存在，请先检查现有内容，停止本次安装。'
  exit 1
}
install -d -m 755 /opt/geo-production-exporters
cd /opt/geo-production-exporters
docker info --format 'DOCKER_ROOT_DIR={{.DockerRootDir}}' > .env
chmod 600 .env
cat > compose.yml <<'YAML'
name: geo-production-exporters
x-common: &common
  restart: unless-stopped
  init: true
  logging:
    driver: json-file
    options:
      max-size: "10m"
      max-file: "3"
services:
  node-exporter:
    <<: *common
    image: quay.io/prometheus/node-exporter:v1.12.1
    network_mode: host
    pid: host
    command:
      - --path.rootfs=/host
      - --web.listen-address=127.0.0.1:9100
      - --collector.filesystem.mount-points-exclude=^/(dev|proc|sys|run|var/lib/docker/.+|var/lib/kubelet/.+)($|/)
    volumes:
      - /:/host:ro,rslave
    read_only: true
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    mem_limit: 256m
    cpus: "0.5"
  cadvisor:
    <<: *common
    image: ghcr.io/google/cadvisor:0.60.6
    ports:
      - "127.0.0.1:8088:8080"
    privileged: true
    devices:
      - /dev/kmsg:/dev/kmsg
    volumes:
      - /:/rootfs:ro
      - /var/run:/var/run:ro
      - /sys:/sys:ro
      - ${DOCKER_ROOT_DIR:?DockerRootDir must be set}:${DOCKER_ROOT_DIR}:ro
      - /dev/disk:/dev/disk:ro
    command:
      - --docker_only=true
      - --housekeeping_interval=30s
      - --store_container_labels=false
      - --whitelisted_container_labels=com.docker.compose.project,com.docker.compose.service
    mem_limit: 512m
    cpus: "0.75"
YAML
docker compose config -q
docker compose pull
```

版本为本文编写时核对的官方发布版本。cAdvisor 的 GHCR 标签没有 `v` 前缀。实际已在 Ubuntu 24.04.4、Docker 29.5.3 / Compose 5.1.4、cgroup v2、overlayfs 环境运行并验收。生产机资源为 8 个逻辑 CPU、约 14 GiB 内存；部署前可用内存约 8.8 GiB、根盘剩余约 58 GiB。

本次生产机直接拉取 cAdvisor 超时，而测试机成功从官方 GHCR 拉取同版本；因此经 SSH 传输 `docker image save` 生成的镜像归档，校验归档 SHA-256 和导入后的镜像 ID 一致，再使用官方 RepoDigest 固定运行。未更改生产 Docker 镜像源或网络配置。部署参考记录在生产机 `image-versions.json`、`deployment-metadata.json`，不应降级成未知来源镜像。

Node Exporter 使用宿主网络、PID 命名空间和宿主根目录只读挂载，以采集宿主机指标。cAdvisor 使用上游容器部署所需的宿主资源挂载及特权访问；只在受控生产主机运行，不挂载应用 `.env`。Compose 标签仅导出项目、服务两项，避免不必要的标签膨胀和信息暴露。

建议拉取成功后固定实际 digest，避免后续同标签镜像变化：

```bash
docker image inspect quay.io/prometheus/node-exporter:v1.12.1 --format '{{index .RepoDigests 0}}'
docker image inspect ghcr.io/google/cadvisor:0.60.6 --format '{{index .RepoDigests 0}}'
```

将上述两行实际输出分别替换到 `compose.yml` 的两个 `image:` 字段，然后再次执行 `docker compose config -q`。

### 3.3 启动并本机验收

```bash
cd /opt/geo-production-exporters
docker compose up -d --pull never
docker compose ps
docker compose logs --tail=80
curl -fsS http://127.0.0.1:9100/metrics -o /tmp/geo-node-metrics.txt
curl -fsS http://127.0.0.1:8088/metrics -o /tmp/geo-container-metrics.txt
grep '^node_memory_MemAvailable_bytes ' /tmp/geo-node-metrics.txt
grep '^node_cpu_seconds_total{' /tmp/geo-node-metrics.txt | head -n 3
grep '^container_memory_working_set_bytes{' /tmp/geo-container-metrics.txt | head -n 3
grep '^container_cpu_usage_seconds_total{' /tmp/geo-container-metrics.txt | head -n 3
grep 'container_label_com_docker_compose_project=' /tmp/geo-container-metrics.txt | head -n 3
ss -lnt '( sport = :9100 or sport = :8088 )'
```

容器指标允许等待 30～60 秒再检查。验收应看到真实应用容器名称与 Compose 项目标签，不能只有 cAdvisor 自身或根 cgroup。如果使用新版 Docker/containerd 存储且缺少名称、标签或容器数据，检查 cAdvisor 日志及其对应版本的 Docker 支持，不要把 HTTP 200 当成完整成功。

监听应为 `127.0.0.1:9100`、`127.0.0.1:8088`，不应出现这两个端口的公网监听。

## 4. 测试机：准备专用 SSH 密钥

以下命令在 **193.1.2.20 的 WSL** 中以 root 执行。不要把生产密码写入文件，自动隧道使用专用密钥。

```bash
install -d -m 700 /opt/geo-observability/ssh
test ! -e /opt/geo-observability/ssh/production_metrics_ed25519 && \
  ssh-keygen -t ed25519 -N '' -C 'geo-metrics-monitor' \
    -f /opt/geo-observability/ssh/production_metrics_ed25519
chmod 600 /opt/geo-observability/ssh/production_metrics_ed25519
cat /opt/geo-observability/ssh/production_metrics_ed25519.pub
```

将最后一条输出的**公钥**用于下一节。私钥只留在测试机受限目录，不上传生产机，不进入仓库。

## 5. 生产服务器：创建只允许指标转发的账号

以下回到 **生产服务器**执行。本节使用 OpenSSH 主配置末尾的专用用户块，避免不同发行版的 Include 路径和 Match 上下文差异。

```bash
id geo-metrics
```

若账号已存在，先核实用途，不能覆盖。若不存在，创建：

```bash
useradd --create-home --shell /bin/bash geo-metrics
usermod --password '*' geo-metrics
install -d -m 700 -o geo-metrics -g geo-metrics /home/geo-metrics/.ssh
install -m 600 -o geo-metrics -g geo-metrics /dev/null /home/geo-metrics/.ssh/authorized_keys
```

`*` 是不可用的密码字段，不是登录口令。用编辑器在 `authorized_keys` 写入**一整行**，将占位公钥替换为第 4 节生成的实际公钥：

```text
command="/bin/false",restrict,port-forwarding,permitopen="127.0.0.1:9100",permitopen="127.0.0.1:8088" ssh-ed25519 REPLACE_WITH_PUBLIC_KEY geo-metrics-monitor
```

配置专用用户的 sshd 限制；先检查是否已有同名用户规则，并备份主配置。专用块追加到文件末尾，不覆盖已有全局配置：

```bash
grep -n 'geo-metrics' /etc/ssh/sshd_config
cp -a /etc/ssh/sshd_config "/etc/ssh/sshd_config.backup-$(date +%Y%m%d-%H%M%S)"
cat >> /etc/ssh/sshd_config <<'CONF'

# BEGIN GEO METRICS TUNNEL
Match User geo-metrics
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding local
    AllowStreamLocalForwarding no
    PermitOpen 127.0.0.1:9100 127.0.0.1:8088
    X11Forwarding no
    AllowAgentForwarding no
    PermitTTY no
    ForceCommand /bin/false
Match all
# END GEO METRICS TUNNEL
CONF
/usr/sbin/sshd -t
```

若上述 grep 已发现已有配置，先检查并复用，不要重复追加。只有 `sshd -t` 通过后才 reload，保留当前管理 SSH 会话。在 Ubuntu/Debian 通常执行 `systemctl reload ssh`，其他发行版可能是 `systemctl reload sshd`，选择实际存在的服务。无需重启服务器。以后新增全局 sshd 指令应放在 Match 块之前。

可检查配置实际生效情况：

```bash
/usr/sbin/sshd -T -C user=geo-metrics,host=localhost,addr=127.0.0.1 | \
  grep -E 'authenticationmethods|allowtcpforwarding|permitopen|forcecommand|passwordauthentication'
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

记录最后一条显示的主机公钥指纹，供测试机核对。该账号只能使用公钥建立到指定两个本机端口的 TCP 转发，不能取得交互 shell，不需要加入 Docker 组。

本次已对修改前后的 `admin` 用户完整 sshd 生效策略作相等性检查，并确认仅新增 `geo-metrics` 用户的限制。生产 SSH 仅执行 reload，没有 restart。专用账号的远程 `id` 命令返回拒绝；向 `127.0.0.1:8000` 的转发被 `administratively prohibited` 拒绝，两个指标端口的转发正常。

## 6. 测试机：验证并持久化 SSH 隧道

### 6.1 核对主机指纹

以下在 **测试机 WSL** 执行。示例 SSH 端口为 22，若生产使用其他端口，所有相关命令和配置都要同步调整。

```bash
ssh-keyscan -p 22 -t ed25519 121.40.156.97 \
  > /opt/geo-observability/ssh/known_hosts.candidate
ssh-keygen -lf /opt/geo-observability/ssh/known_hosts.candidate
```

与生产控制台上一节输出的指纹核对一致后再采用。`ssh-keyscan` 本身不提供可信身份验证，不要直接关闭主机校验。

```bash
test ! -e /opt/geo-observability/ssh/known_hosts || exit 1
mv /opt/geo-observability/ssh/known_hosts.candidate /opt/geo-observability/ssh/known_hosts
chmod 600 /opt/geo-observability/ssh/known_hosts
cd /opt/geo-observability
MONITOR_BIND_IP=$(docker compose exec -T prometheus \
  awk '$2 == "host.docker.internal" {print $1; exit}' /etc/hosts)
printf 'Docker host-gateway: %s\n' "$MONITOR_BIND_IP"
ip -4 address show | grep -F "$MONITOR_BIND_IP"
```

确认这是测试机本地 Docker 网关地址，而非 `0.0.0.0` 或公网地址；`ip` 检查应匹配本机接口。若没有输出，先确认当前 Compose 中 Prometheus 的 `extra_hosts` 已生效。

### 6.2 前台试连

保持以下命令运行，在第二个测试机终端进行检查：

```bash
ssh -NT -p 22 \
  -i /opt/geo-observability/ssh/production_metrics_ed25519 \
  -o IdentitiesOnly=yes -o BatchMode=yes \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile=/opt/geo-observability/ssh/known_hosts \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
  -L "${MONITOR_BIND_IP}:19100:127.0.0.1:9100" \
  -L "${MONITOR_BIND_IP}:18088:127.0.0.1:8088" \
  geo-metrics@121.40.156.97
```

第二个终端重新获取 `MONITOR_BIND_IP`，然后验证：

```bash
cd /opt/geo-observability
MONITOR_BIND_IP=$(docker compose exec -T prometheus \
  awk '$2 == "host.docker.internal" {print $1; exit}' /etc/hosts)
curl -fsS "http://${MONITOR_BIND_IP}:19100/metrics" -o /tmp/geo-tunnel-node.txt
curl -fsS "http://${MONITOR_BIND_IP}:18088/metrics" -o /tmp/geo-tunnel-containers.txt
grep '^node_memory_MemAvailable_bytes ' /tmp/geo-tunnel-node.txt
grep '^container_memory_working_set_bytes{' /tmp/geo-tunnel-containers.txt | head -n 3
```

如果出现 `administratively prohibited`，检查公钥限制、sshd 的 `PermitOpen` / `AllowTcpForwarding` 和服务端日志。若是 `Connection refused`，先检查生产两个 Exporter 的回环监听。通过后在第一个终端按 Ctrl+C 结束试连，再建立 systemd 服务，避免端口冲突。

### 6.3 systemd 自动重连

在测试机 root shell 设置环境文件；SSH 端口按实际修改：

```bash
cd /opt/geo-observability
MONITOR_BIND_IP=$(docker compose exec -T prometheus \
  awk '$2 == "host.docker.internal" {print $1; exit}' /etc/hosts)
test -n "$MONITOR_BIND_IP" || exit 1
printf 'MONITOR_BIND_IP=%s\nPRODUCTION_SSH_PORT=22\n' "$MONITOR_BIND_IP" \
  > /opt/geo-observability/ssh/tunnel.env
chmod 600 /opt/geo-observability/ssh/tunnel.env
test ! -e /etc/systemd/system/geo-production-metrics-tunnel.service || exit 1
cat > /etc/systemd/system/geo-production-metrics-tunnel.service <<'UNIT'
[Unit]
Description=GEO production metrics SSH transport
Wants=network-online.target
After=network-online.target docker.service
Requires=docker.service
PartOf=docker.service
StartLimitIntervalSec=0

[Service]
Type=simple
User=root
EnvironmentFile=/opt/geo-observability/ssh/tunnel.env
ExecStart=/usr/bin/ssh -NT -p ${PRODUCTION_SSH_PORT} -i /opt/geo-observability/ssh/production_metrics_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/opt/geo-observability/ssh/known_hosts -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ConnectTimeout=10 -L ${MONITOR_BIND_IP}:19100:127.0.0.1:9100 -L ${MONITOR_BIND_IP}:18088:127.0.0.1:8088 geo-metrics@121.40.156.97
Restart=always
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
systemd-analyze verify /etc/systemd/system/geo-production-metrics-tunnel.service
systemctl daemon-reload
systemctl enable --now geo-production-metrics-tunnel.service
systemctl status geo-production-metrics-tunnel.service --no-pager
ss -lnt '( sport = :19100 or sport = :18088 )'
```

后续 Docker 网关地址变化时，重新获取地址、更新 `tunnel.env` 并重启此服务。WSL 停机期间不会采集和告警，按本次约定接受此限制。

本次已启用该 systemd 服务并验证单独重启后的重连。测试机实际绑定地址为 `10.200.0.1`，不向测试机 LAN 地址开放转发端口。生产两个指标端口从测试机访问其公网地址均不可达。

## 7. 测试机：接入 Prometheus 与 Grafana

确认隧道和生产指标均正常后，在 **测试机**执行：

```bash
cd /opt/geo-observability
cp -a prometheus/targets "prometheus/targets.backup-$(date +%Y%m%d-%H%M%S)"
cat > prometheus/targets/hosts.json.tmp <<'JSON'
[
  {
    "targets": ["host.docker.internal:19100"],
    "labels": {"environment":"production","instance":"121.40.156.97"}
  }
]
JSON
cat > prometheus/targets/containers.json.tmp <<'JSON'
[
  {
    "targets": ["host.docker.internal:18088"],
    "labels": {"environment":"production","instance":"121.40.156.97"}
  }
]
JSON
python3 -m json.tool prometheus/targets/hosts.json.tmp > /dev/null
python3 -m json.tool prometheus/targets/containers.json.tmp > /dev/null
mv prometheus/targets/hosts.json.tmp prometheus/targets/hosts.json
mv prometheus/targets/containers.json.tmp prometheus/targets/containers.json
```

这是基础设施 JSON 检查，使用服务器 Python，不运行项目后端。file_sd 自动发现目标，通常在约 1 分钟内生效；无需重启生产服务或 Prometheus。

查询采集状态与实际数据：

```bash
curl -fsSG http://127.0.0.1:9090/api/v1/query \
  --data-urlencode 'query=up{job=~"production-host|production-containers"}'
curl -fsSG http://127.0.0.1:9090/api/v1/query \
  --data-urlencode 'query=node_memory_MemAvailable_bytes{job="production-host"}'
curl -fsSG http://127.0.0.1:9090/api/v1/query \
  --data-urlencode 'query=count(container_memory_working_set_bytes{job="production-containers",image!=""})'
curl -fsSG http://127.0.0.1:9090/api/v1/query \
  --data-urlencode 'query=probe_success{job=~"geo-production-health|geo-production-ready"}'
```

预期两类 Exporter 的 `up=1`，主机内存指标为实际数值，容器计数大于 0，两个 HTTP `probe_success=1`。CPU 的 `rate(...[5m])` 面板需要积累样本再观察。

打开「生产服务器 · 容器监控」，“Compose 项目”和“容器”默认均为 `All`，覆盖生产宿主机上的全部 Docker 容器，包括没有 Compose 项目标签的容器。需要只看 GEO 项目时，选择 `geo-platform-backend`；也可进一步选择单个或多个容器。主机指标和 GEO API 探针分别在其他两个仪表盘中查看。

## 8. 健康探测与告警语义

- `health` 要求 HTTP 200，且响应中存在 `status: ok`。
- `ready` 要求 HTTP 200，且响应中存在 `status: ready` 或 `degraded`，与当前应用的 HTTP 可用性行为对齐。
- `up=1` 只证明 Prometheus 成功抓取 Blackbox 指标；判断 API 正常还必须看 `probe_success=1`。
- 只探测现有健康接口，不调用创建 Run、采集、文章生成等接口。
- 已有规则：Exporter 不可达持续 2 分钟、API 探测失败持续 2 分钟、主机 CPU 超过 85% 持续 10 分钟、可用内存低于 10% 持续 10 分钟、文件系统可用容量低于 10% 持续 10 分钟。
- 规则由 Prometheus 评估。当前未配置 Alertmanager 或 Grafana 通知目标，**不会自动发邮件或聊天消息**；需后续明确通知渠道再接入。
- 当前 cAdvisor 仪表盘展示资源和采集状态，未建立完整的预期容器清单；容器消失时不能仅依赖资源曲线判断，应结合 Docker 状态和后续按实际服务建立的缺失告警。

部署验收时生产 `health` 返回的 `env` 为 `local`。本次未修改此配置；这与生产环境要求的 `APP_ENV=prod` 存在待核对项，应由应用维护者另行确认，不影响本文健康探测连通性结论。

## 9. 运维、故障排查与停止

### 9.1 日常检查

测试机：

```bash
cd /opt/geo-observability
docker compose ps
tail -n 100 /srv/geo-observability-data/logs/prometheus/prometheus.log
tail -n 100 /srv/geo-observability-data/logs/grafana/grafana.log
tail -n 100 /srv/geo-observability-data/logs/blackbox/blackbox.log
docker stats --no-stream $(docker compose ps -q)
df -h / /srv/geo-observability-data
curl -fsS http://127.0.0.1:9090/-/ready
curl -fsS http://193.1.2.20:3000/api/health
systemctl status geo-production-metrics-tunnel.service --no-pager
journalctl -u geo-production-metrics-tunnel.service -n 60 --no-pager
```

生产机：

```bash
cd /opt/geo-production-exporters
docker compose ps
docker compose logs --tail=100
```

在 Windows 上还需查看 D 盘实际余量及 C 盘系统余量，不能只看 WSL 的 `df`。不要在磁盘压力下执行不加区分的 Docker prune 或删除业务卷。监控启动诊断看 `journalctl -u geo-observability.service`；组件运行日志看 D 盘上述文件。

### 9.2 常见情况

| 现象 | 检查顺序 |
| --- | --- |
| Grafana 页面打不开 | 测试机容器状态 → `193.1.2.20:3000` 监听 → 本机 curl → WSL/Windows 防火墙与网络 |
| Grafana 能打开但无指标 | 数据源健康 → Prometheus targets → 对应生产 Exporter → SSH 隧道 |
| Blackbox 的 up=1，但 API 红色 | 查询 probe_success → 从测试机 curl 生产 health/ready → 查看 Blackbox 日志 |
| SSH 隧道不停重启 | 主机指纹、密钥权限、SSH 端口、网关绑定地址、19100/18088 冲突、服务端转发限制 |
| Exporter up=1，但容器面板空 | cAdvisor 是否有真实容器名称/image 标签、Compose 标签白名单、Grafana 项目筛选 |
| CPU 曲线刚接入为空 | 等待多个 30 秒样本，检查时间同步与查询窗口 |
| Exporter OOM 或频繁重启 | Docker inspect 的 OOMKilled/RestartCount → 指标量 → 对应容器资源上限 |

### 9.3 停止与卸载

只停止监控中心，保留历史数据：

```bash
cd /opt/geo-observability
systemctl stop geo-observability.service
```

停止生产采集组件，保留文件：

```bash
cd /opt/geo-production-exporters
docker compose stop
```

停用测试机 SSH 隧道：

```bash
systemctl disable --now geo-production-metrics-tunnel.service
```

随后在生产 targets 中删除对应目标，避免持续告警。若要移除容器但保留配置和数据，可在对应独立目录执行 `docker compose down`，**不要添加 `-v`**。不操作 GEO 应用的 Compose 项目。

彻底撤销生产访问时，先停用隧道，再删除专用公钥及主配置中 `BEGIN/END GEO METRICS TUNNEL` 标记之间的专用块；`sshd -t` 通过后 reload。删除账号前确认它仅用于本监控，且没有其他任务依赖。监控历史或卷的永久删除需要单独确认。

### 9.4 备份

配置备份包含 `/opt/geo-observability` 中除 `secrets/`、`ssh/` 外的配置，以及 Windows 的挂载脚本和任务定义。密码、SSH 私钥需单独加密备份，不能打包进普通文档或仓库。Grafana 数据目录应在停止 Grafana 后备份；Prometheus 数据目录应按其备份流程取得一致性副本。复制整个 VHDX 前必须先停监控并安全卸载、分离该 VHDX，不能复制正在写入的虚拟盘作为一致性备份。只备份 Compose 文件不能恢复用户设置或历史指标。

## 10. 参考与验证边界

- [项目运行与部署入口](../../README.md)
- [Prometheus Docker 安装](https://prometheus.io/docs/prometheus/latest/installation/)
- [Prometheus 存储与保留策略](https://prometheus.io/docs/prometheus/latest/storage/)
- [Prometheus 安全模型](https://prometheus.io/docs/operating/security/)
- [Grafana Docker 安装](https://grafana.com/docs/grafana/latest/setup-grafana/installation/docker/)
- [Node Exporter 容器部署](https://github.com/prometheus/node_exporter#docker)
- [cAdvisor 容器部署](https://github.com/google/cadvisor#quick-start-running-cadvisor-in-a-docker-container)
- [cAdvisor 0.60.6 发布记录](https://github.com/google/cadvisor/releases/tag/v0.60.6)
- [Blackbox 配置](https://github.com/prometheus/blackbox_exporter/blob/master/CONFIGURATION.md)

监控中心已验证 Compose / Prometheus 配置、告警语法、实际服务端点、Grafana 数据源及仪表盘 API、全部面板查询、生产两个 HTTP 探针、D 盘文件系统及容器绑定、三个组件日志实际落盘。Windows 登录任务已注册并立即运行；未通过重启 Windows/WSL 做破坏当前会话的验证。

生产已安装 Node Exporter 1.12.1、cAdvisor 0.60.6，通过回环监听和受限 SSH 隧道接入。已验证主机身份与 8 个 CPU、真实项目 12 个容器的 CPU/内存指标，并确认与 Docker 实际容器清单一致。专用账号的远程命令执行与非指标端口转发均被拒绝；原 admin 账号的 sshd 生效策略未变。以部署前容器 ID、启动时间和重启次数作对比，本项目 12 个原有容器均未重建或重启。

Prometheus 现有 6 个抓取目标均为 up：自身、Blackbox、生产主机、生产容器、生产 health、生产 ready。两项 API 的 `probe_success=1`。Grafana 容器页默认范围为全服务器 `All`；主机、容器数据均通过实际查询验收。生产配置和镜像引用记录在 `/opt/geo-production-exporters`，操作入口为该目录的 `README.md`。

生产变更仅为独立采集组件、专用转发账号及其 SSH 限制；没有修改业务代码、应用环境变量、数据库或生产 API 配置，没有执行真实采集、LLM 调用或付费 smoke。外部通知渠道仍未配置。

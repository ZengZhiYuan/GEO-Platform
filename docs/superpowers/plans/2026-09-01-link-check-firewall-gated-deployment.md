# 作品引用链接验活防火墙门禁发布 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为测试与生产建立 root 管理防火墙、Jenkins 只读门禁、专用 Worker fail-closed 的两阶段发布闭环。

**Architecture:** Proxy-only bootstrap 先创建代理网络端点；root-owned systemd 安装并验证规则后写入带 boot ID 的严格就绪契约；正常 Jenkins 在停止其他服务前只读校验该契约，Worker preflight 在启动 Dramatiq 前再次校验。防火墙卸载要求 Worker 固定 IP 端点已移除，主机重启后旧 boot ID 自动失效。

**Tech Stack:** Bash、Bats、systemd、Docker Compose v2.33.1+、Python 3.11、Pydantic、pytest、Jenkins Declarative Pipeline、iptables/ipset、nftables。

**Spec:** docs/superpowers/specs/2026-09-01-link-check-firewall-gated-deployment-design.md

## Global Constraints

- Jenkins 不获得 sudo；防火墙 install/reload/uninstall 只由 root 运维执行。
- 防火墙未就绪时不得启动 worker-work-link-check 的 Dramatiq 消费进程。
- 测试和生产首次部署均为 bootstrap-only → root firewall → normal deploy。
- 正常门禁必须发生在停止任何后台服务之前。
- 生产代理只接受测试环境批准的 sha256 不可变 digest。
- 固定拓扑保持 control 172.30.249.0/29、client 172.30.250.0/29、egress 172.30.251.0/29，Worker 为 .249.2/.250.2，Proxy 为 .250.3/.251.3，端口 4750。
- 就绪文件固定为 /etc/link-check-proxy/firewall.ready，root:root 0644；容器内固定为 /run/link-check-firewall/firewall.ready。
- 所有后端 Python/pytest 命令显式使用 backend/.venv/Scripts/python.exe。
- 不执行真实付费 smoke；真实 iptables/nftables 操作只在用户授权的 Linux 主机执行。
- 不自动 commit、push、merge 或创建 PR；每个任务以测试和 diff 审查检查点结束。

---

### Task 1: 防火墙脚本的拓扑拆分、就绪契约与卸载保护

**Files:**
- Modify: ops/link-check-proxy/firewall/iptables.sh
- Modify: ops/link-check-proxy/firewall/tests/firewall.bats
- Modify: ops/link-check-proxy/firewall/tests/mocks/docker

**Interfaces:**
- Produces: iptables.sh install、check、check-and-mark-ready、check-ready、clear-ready、uninstall、verify-endpoints、show-constants。
- Produces: LINK_CHECK_FIREWALL_READY_FILE，默认 /etc/link-check-proxy/firewall.ready。
- Produces: LINK_CHECK_BOOT_ID_FILE，默认 /proc/sys/kernel/random/boot_id，仅用于可测试地读取 boot ID。
- Consumes: 现有 LINK_CHECK_FIREWALL_BACKEND、allow/nft 路径与固定拓扑常量。

- [x] **Step 1: 写失败的 Bats 测试**

在 firewall.bats 的 setup 中加入：

    export LINK_CHECK_FIREWALL_READY_FILE="$MOCK_STATE/firewall.ready"
    export LINK_CHECK_BOOT_ID_FILE="$MOCK_STATE/boot_id"
    printf '%s\n' 'boot-a' >"$LINK_CHECK_BOOT_ID_FILE"

把旧 Compose 路径断言改为仓库根 docker-compose.yml，并新增以下行为测试：

    @test "install 允许 Worker 端点尚未出现" {
      write_allow "tcp 10.1.0.0/24 5432 pg"
      export MOCK_DOCKER_IPS="link-check-client=172.30.250.3/29;link-check-egress=172.30.251.3/29"
      export MOCK_DOCKER_NETWORK_NAMES="link-check-client;link-check-egress"
      export MOCK_DOCKER_SUBNETS="link-check-client=172.30.250.0/29;link-check-egress=172.30.251.0/29"
      run "$IPTABLES_SCRIPT" install
      [ "$status" -eq 0 ]
    }

    @test "install 仍拒绝 Proxy 端点缺失" {
      write_allow "tcp 10.1.0.0/24 5432 pg"
      export MOCK_DOCKER_IPS="link-check-client=172.30.250.2/29;link-check-egress=172.30.251.3/29"
      run "$IPTABLES_SCRIPT" install
      [ "$status" -ne 0 ]
      [[ "$output" == *"172.30.250.3"* ]]
    }

    @test "ready 契约绑定当前 boot ID 和拓扑" {
      write_allow "tcp 10.1.0.0/24 5432 pg"
      run "$IPTABLES_SCRIPT" install
      [ "$status" -eq 0 ]
      run "$IPTABLES_SCRIPT" check-and-mark-ready
      [ "$status" -eq 0 ]
      grep -qx 'contract_version=1' "$LINK_CHECK_FIREWALL_READY_FILE"
      grep -qx 'boot_id=boot-a' "$LINK_CHECK_FIREWALL_READY_FILE"
      run "$IPTABLES_SCRIPT" check-ready
      [ "$status" -eq 0 ]
      printf '%s\n' 'boot-b' >"$LINK_CHECK_BOOT_ID_FILE"
      run "$IPTABLES_SCRIPT" check-ready
      [ "$status" -ne 0 ]
      [[ "$output" == *"boot_id"* ]]
    }

    @test "Worker 固定 IP 端点存在时拒绝 uninstall" {
      write_allow "tcp 10.1.0.0/24 5432 pg"
      run "$IPTABLES_SCRIPT" install
      [ "$status" -eq 0 ]
      run "$IPTABLES_SCRIPT" check-and-mark-ready
      [ "$status" -eq 0 ]
      run "$IPTABLES_SCRIPT" uninstall
      [ "$status" -ne 0 ]
      [ -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
      [ -s "$MOCK_STATE/iptables.rules" ]
    }

另增加参数化/辅助函数覆盖：未知字段、重复字段、缺字段、错误 backend、错误权限、
规则缺失时 `check-and-mark-ready` 不写 marker，以及 `clear-ready` 不修改规则。

- [ ] **Step 2: 运行 Bats，确认新测试因缺少子命令和旧 IP 约束而失败**

Run:

    bats ops/link-check-proxy/firewall/tests/firewall.bats

Expected: 新增测试 FAIL，至少出现 check-and-mark-ready 未知子命令，以及 Worker IP 缺失导致 install 失败。

- [x] **Step 3: 最小实现严格就绪契约**

在 iptables.sh 增加：

    FIREWALL_CONTRACT_VERSION="1"
    FIREWALL_READY_FILE_DEFAULT="/etc/link-check-proxy/firewall.ready"
    BOOT_ID_FILE_DEFAULT="/proc/sys/kernel/random/boot_id"

    ready_file() {
      printf '%s' "${LINK_CHECK_FIREWALL_READY_FILE:-$FIREWALL_READY_FILE_DEFAULT}"
    }

    current_boot_id() {
      local file="${LINK_CHECK_BOOT_ID_FILE:-$BOOT_ID_FILE_DEFAULT}"
      [[ -r "$file" ]] || die "boot ID 文件不可读: $file"
      tr -d '\r\n' <"$file"
    }

实现 write_ready_contract，使用 mktemp、chmod 0644、chown root:root 与 mv 原子替换；字段和值严格采用规格第 4.2 节。实现 parse_ready_contract，拒绝空行以外的未知字段、重复字段、缺失字段、错误权限、非 root owner、旧 boot ID、错误 backend/version/拓扑。

增加主流程：

    check-and-mark-ready)
      require_backend
      check_backend_rules
      write_ready_contract
      ;;
    check-ready)
      require_backend
      validate_ready_contract
      ;;
    clear-ready)
      rm -f -- "$(ready_file)"
      ;;

其中 check_backend_rules 委托现有 check_iptables 或 check_nftables。

- [x] **Step 4: 拆分安装拓扑与运行端点验证**

把现有 preflight_networks 拆为：

    preflight_proxy_networks
    verify_all_fixed_endpoints

preflight_proxy_networks 必须验证 client/egress 网络及 Proxy .250.3/.251.3；control 网络不存在时允许继续，存在时必须是 172.30.249.0/29。verify_all_fixed_endpoints 保留现有四个固定 IP 检查，并由新子命令 verify-endpoints 调用。

uninstall 首先调用 worker_endpoints_absent；只要 control/client 网络中仍出现 .249.2 或 .250.2，就 die 并保持规则和 ready 文件不变。端点均不存在后才执行 backend uninstall 与 clear-ready。

- [x] **Step 5: 扩展 docker mock**

保持现有 network ls/inspect 行为，并允许 MOCK_DOCKER_NETWORK_NAMES 不包含 control。network inspect 不存在项继续返回非零，以覆盖 optional control 和必需 proxy 网络两种路径。

> 适配说明：审查现有 `tests/mocks/docker` 后确认其已满足全部要求（`network ls` 只输出注入的 MOCK_DOCKER_NETWORK_NAMES，control 未注入时 `resolve_net` 返回空即跳过；inspect 对缺失项返回非零），未做任何修改。

- [ ] **Step 6: 运行 Bats 并确认通过**

Run:

    bats ops/link-check-proxy/firewall/tests/firewall.bats

Expected: 全部 PASS；原有幂等、backend 互斥、nft 原子替换和输入契约测试仍通过。

> 环境限制：本机（Windows 开发机）无 bats，Docker Desktop daemon 未运行无法用锁定 bats 容器执行；命令保留至 HOST_ACCEPTANCE.md，由授权 Linux 测试主机补跑。

- [x] **Step 7: 审查检查点**

Run:

    git diff --check
    git diff -- ops/link-check-proxy/firewall/iptables.sh ops/link-check-proxy/firewall/tests

Expected: 无 whitespace error；ready 文件不含密钥、URL或 allowlist 内容。

---

### Task 2: systemd 生命周期改为保留规则、原子刷新就绪状态

**Files:**
- Modify: ops/link-check-proxy/firewall/link-check-egress.service
- Modify: ops/link-check-proxy/firewall/tests/firewall.bats

**Interfaces:**
- Consumes: Task 1 的 install、check-and-mark-ready、clear-ready、uninstall。
- Produces: systemctl start/reload 形成有效 ready；systemctl stop 只清 ready、不卸载规则。

- [x] **Step 1: 修改 systemd 契约测试使其先失败**

将 firewall.bats 的 systemd 断言替换为：

    grep -q 'ExecStart=/usr/local/sbin/iptables.sh install' "$unit"
    grep -q 'ExecStartPost=/usr/local/sbin/iptables.sh check-and-mark-ready' "$unit"
    grep -q 'ExecReload=/usr/local/sbin/iptables.sh install' "$unit"
    grep -q 'ExecReload=/usr/local/sbin/iptables.sh check-and-mark-ready' "$unit"
    grep -q 'ExecStop=/usr/local/sbin/iptables.sh clear-ready' "$unit"
    ! grep -q 'ExecStop=.*/iptables.sh uninstall' "$unit"

- [ ] **Step 2: 运行定向 Bats 并确认失败**

Run:

    bats --filter "systemd 单元与 timer 契约" ops/link-check-proxy/firewall/tests/firewall.bats

Expected: FAIL，仍看到旧 ExecStartPost check 与 ExecStop uninstall。

> 环境限制：本机无 bats、Docker daemon 未运行，无法执行；命令保留至 HOST_ACCEPTANCE.md。

- [x] **Step 3: 修改 systemd 单元**

保持 After/Requires/PartOf 和 TimeoutStartSec，改为：

    ExecStart=/usr/local/sbin/iptables.sh install
    ExecStartPost=/usr/local/sbin/iptables.sh check-and-mark-ready
    ExecReload=/usr/local/sbin/iptables.sh install
    ExecReload=/usr/local/sbin/iptables.sh check-and-mark-ready
    ExecStop=/usr/local/sbin/iptables.sh clear-ready

同步注释：reload 用于 allowlist 安全刷新；stop 不撤销规则；显式卸载必须先 remove Worker 再由 root 执行。

- [ ] **Step 4: 运行完整 Bats**

Run:

    bats ops/link-check-proxy/firewall/tests/firewall.bats

Expected: 全部 PASS。

> 环境限制：同 Step 2，命令保留至 HOST_ACCEPTANCE.md。

- [x] **Step 5: 审查检查点**

Run:

    git diff --check
    git diff -- ops/link-check-proxy/firewall/link-check-egress.service

Expected: systemd stop 不再隐式移除规则。

---

### Task 3: Python 严格解析防火墙就绪契约

**Files:**
- Create: backend/app/geo_monitoring/services/work_link_firewall_ready.py
- Create: backend/tests/geo_monitoring/test_work_link_firewall_ready.py

**Interfaces:**
- Produces: FirewallReadyContract dataclass。
- Produces: FirewallReadyError(ValueError)。
- Produces: load_firewall_ready_contract(path: str, *, boot_id_path: str = "/proc/sys/kernel/random/boot_id") -> FirewallReadyContract。
- Consumes: 与 Task 1 完全相同的 contract_version=1 和固定拓扑字段。

- [x] **Step 1: 写解析器失败测试**

测试文件定义公开、非敏感 marker helper，并覆盖：

    def test_load_accepts_current_boot_and_exact_topology(tmp_path):
        marker = tmp_path / "firewall.ready"
        boot = tmp_path / "boot_id"
        boot.write_text("boot-a\n", encoding="utf-8")
        marker.write_text(valid_marker("boot-a"), encoding="utf-8")
        marker.chmod(0o644)
        contract = load_firewall_ready_contract(str(marker), boot_id_path=str(boot))
        assert contract.backend == "iptables"
        assert contract.client_worker_ip == "172.30.250.2"

再用 pytest.mark.parametrize 覆盖缺文件、目录、未知字段、重复字段、缺字段、version/backend/拓扑错误、旧 boot ID、组/其他可写。错误断言只匹配规则名称，不回显完整文件内容。

> 适配说明：Windows 的 os.chmod 只支持只读位，stat() 的组/其他写位与 POSIX 不同，测试通过受控 st_mode/st_uid（patch_stat helper）验证权限逻辑；真实权限语义由 firewall.bats 与 Linux 主机验收覆盖。

- [x] **Step 2: 运行测试确认 import 失败**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_firewall_ready.py

Expected: FAIL，ModuleNotFoundError 指向 work_link_firewall_ready。

- [x] **Step 3: 实现最小严格解析器**

实现不可变 dataclass：

    @dataclass(frozen=True)
    class FirewallReadyContract:
        contract_version: str
        boot_id: str
        backend: str
        control_subnet: str
        control_worker_ip: str
        client_subnet: str
        client_worker_ip: str
        client_proxy_ip: str
        egress_subnet: str
        egress_proxy_ip: str
        proxy_port: str

EXPECTED_FIELDS 使用精确字典；解析逐行 split("=", 1)，拒绝重复/未知/缺失。使用 Path.is_file、stat.S_IMODE、st_uid 校验 regular file、root owner 与 mode & 0o022 == 0；读取 boot_id_path 并精确比较。所有异常包装为 FirewallReadyError，消息不包含 marker 全文。

- [x] **Step 4: 运行解析器测试**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_firewall_ready.py

Expected: PASS。（实测 15 passed）

- [x] **Step 5: 审查检查点**

Run:

    git diff --check
    git diff -- backend/app/geo_monitoring/services/work_link_firewall_ready.py backend/tests/geo_monitoring/test_work_link_firewall_ready.py

Expected: shell 与 Python 契约字段逐项一致，无 secret 读取逻辑。

---

### Task 4: Worker preflight 与 Compose 双重 fail-closed

**Files:**
- Modify: backend/app/core/config.py
- Modify: backend/app/worker/preflight/work_link_check.py
- Modify: backend/tests/worker/preflight/test_work_link_check.py
- Modify: docker-compose.yml
- Modify: backend/tests/test_link_check_proxy_deployment_contract.py
- Modify: backend/tests/test_deployment_contract.py

**Interfaces:**
- Consumes: Task 3 的 load_firewall_ready_contract。
- Produces: Settings.WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE。
- Produces: Worker 容器内 /run/link-check-firewall/firewall.ready 只读挂载。

- [x] **Step 1: 写 Worker preflight 失败测试**

扩展 _make_settings，显式接收 ready_file，并让现有成功用例写入有效 marker。新增：

    def test_validate_disabled_link_check_still_requires_firewall_ready(tmp_path):
        settings = _make_settings(
            tmp_path,
            link_check_enabled=False,
            keys_file=None,
            ready_file=str(tmp_path / "missing.ready"),
        )
        with pytest.raises(ValueError, match="firewall ready"):
            validate_work_link_check_worker_runtime(settings)

    def test_validate_disabled_with_ready_contract_does_not_read_key(tmp_path):
        ready = write_valid_ready(tmp_path)
        settings = _make_settings(
            tmp_path,
            link_check_enabled=False,
            keys_file=str(tmp_path / "missing-key.json"),
            ready_file=str(ready),
        )
        assert validate_work_link_check_worker_runtime(settings) is None

测试通过 monkeypatch 固定 Task 3 parser 的当前 boot ID；保留现有密钥非法、退出码 2 和敏感信息不回显断言。

- [x] **Step 2: 写 Compose 契约失败测试**

在 test_link_check_proxy_deployment_contract.py 新增：

    def test_only_link_check_worker_mounts_firewall_ready_contract():
        compose, proxy_block, worker_block = compose_and_blocks()
        assert "WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE=/run/link-check-firewall/firewall.ready" in worker_block
        assert "source: /etc/link-check-proxy/firewall.ready" in worker_block
        assert "target: /run/link-check-firewall/firewall.ready" in worker_block
        assert "read_only: true" in worker_block
        assert "create_host_path: false" in worker_block
        assert "firewall.ready" not in proxy_block
        for name, block in other_service_blocks(compose):
            assert "firewall.ready" not in block, name

- [x] **Step 3: 运行定向测试确认失败**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\worker\preflight\test_work_link_check.py backend\tests\test_link_check_proxy_deployment_contract.py

Expected: FAIL，缺 Settings 字段、preflight 门禁与 Compose bind。（实测 4 failed / 29 passed）

- [x] **Step 4: 实现 Settings、preflight 与 Compose**

config.py 新增：

    WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE: str = (
        "/run/link-check-firewall/firewall.ready"
    )

work_link_check.py 在业务开关判断前调用：

    load_firewall_ready_contract(
        settings.WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE
    )

Compose 为 Worker environment 显式设置容器路径，并在现有 volumes 中加入长语法 bind：

    - type: bind
      source: /etc/link-check-proxy/firewall.ready
      target: /run/link-check-firewall/firewall.ready
      read_only: true
      bind:
        create_host_path: false

不得向 Proxy、API、scheduler 或其他 Worker 挂载该文件。

- [x] **Step 5: 运行定向测试确认通过**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_firewall_ready.py backend\tests\worker\preflight\test_work_link_check.py backend\tests\test_link_check_proxy_deployment_contract.py backend\tests\test_deployment_contract.py

Expected: PASS。（实测 84 passed）

> 适配说明：Windows 下真实文件 stat 的组/其他写位与 POSIX 不同（0644 被报成 0666 一类），Worker 测试通过 fixed_contract_env fixture 固定 _current_boot_id 与受控 Path.stat；真实权限语义由 firewall.bats 与 Linux 主机验收覆盖。

- [x] **Step 6: Compose 解析验证**

在 PowerShell 中设置非敏感占位值后解析：

    $env:LINK_CHECK_PROXY_IMAGE='sha256:' + ('0' * 64)
    $env:LINK_CHECK_DEADLINE_KEYS_FILE='C:\non-secret-placeholder.json'
    docker compose config --quiet

Expected: Docker daemon不是必需条件；Compose 配置语法通过。若本机未安装 Compose，记录为环境限制并由 Linux 验收补足。（实测 exit=0 通过）

- [x] **Step 7: 审查检查点**

Run:

    git diff --check
    git diff -- backend/app/core/config.py backend/app/worker/preflight/work_link_check.py docker-compose.yml backend/tests

Expected: 防火墙门禁位于密钥/业务开关判断之前，bind 不泄露给其他服务。

---

### Task 5: 测试 Jenkins 的 bootstrap-only 与停服务前门禁

**Files:**
- Modify: Jenkinsfile
- Modify: backend/tests/test_deployment_contract.py

**Interfaces:**
- Consumes: Task 1 安装到 /usr/local/sbin/iptables.sh 的 check-ready。
- Produces: Jenkins 参数 LINK_CHECK_BOOTSTRAP_ONLY，默认 false。
- Produces: bootstrap-only 只启动 link-check-proxy；normal deploy 在 check_no_running_geo_tasks 和 compose stop 前完成 firewall gate。

- [x] **Step 1: 写失败的 Jenkins 契约测试**

新增测试：

    def test_jenkins_link_check_bootstrap_only_starts_proxy_without_restarting_app():
        text = read_root_file("Jenkinsfile")
        deploy = text.split("stage('Deploy')", 1)[1].split("post {", 1)[0]
        assert re.search(
            r"booleanParam\(\s*name: 'LINK_CHECK_BOOTSTRAP_ONLY',\s*defaultValue: false,",
            text,
        )
        branch = deploy.split('if [[ "$LINK_CHECK_BOOTSTRAP_ONLY" == "true" ]]', 1)[1]
        branch = branch.split("fi", 1)[0]
        assert "docker compose up -d --no-build link-check-proxy" in branch
        assert "docker compose stop $RESTART_BACKGROUND_SERVICES" not in branch
        assert "worker-work-link-check" not in branch

    def test_jenkins_firewall_gate_runs_before_any_background_stop():
        deploy = read_root_file("Jenkinsfile").split("stage('Deploy')", 1)[1].split("post {", 1)[0]
        assert "systemctl is-active --quiet link-check-egress.service" in deploy
        assert "/usr/local/sbin/iptables.sh check-ready" in deploy
        assert deploy.index("iptables.sh check-ready") < deploy.index("check_no_running_geo_tasks")
        assert deploy.index("iptables.sh check-ready") < deploy.index(
            "docker compose stop $RESTART_BACKGROUND_SERVICES"
        )

- [x] **Step 2: 运行契约测试确认失败**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py -k "bootstrap_only or firewall_gate"

Expected: FAIL，参数和门禁片段不存在。（实测 2 failed）

- [x] **Step 3: 实现 Jenkins 参数与 bootstrap 分支**

参数区加入：

    booleanParam(
        name: 'LINK_CHECK_BOOTSTRAP_ONLY',
        defaultValue: false,
        description: '首次部署仅同步配置并启动链接检查 Proxy；不重启其他服务、不启动专用 Worker。'
    )

Deploy 在 digest、密钥和 docker compose config 校验后执行：

    if [[ "$LINK_CHECK_BOOTSTRAP_ONLY" == "true" ]]; then
        docker compose up -d --no-build link-check-proxy
        docker compose ps link-check-proxy
        echo "Proxy-only bootstrap 完成；请由 root 安装防火墙后重跑正常部署"
        exit 0
    fi

> 适配说明：bootstrap 分支置于防火墙门禁之前（bootstrap 阶段防火墙尚未安装，门禁只属于正常部署路径；契约测试断言不受影响）。

- [x] **Step 4: 实现正常部署只读门禁**

在定义/调用 check_no_running_geo_tasks 以及 stop 之前读取 .env 的唯一 backend：

    FIREWALL_BACKEND="$(sed -n 's/^LINK_CHECK_FIREWALL_BACKEND=//p' .env | tail -n 1 | tr -d '"')"
    case "$FIREWALL_BACKEND" in
      iptables|nftables) ;;
      *) echo "ERROR: LINK_CHECK_FIREWALL_BACKEND 非法或缺失"; exit 1 ;;
    esac
    systemctl is-active --quiet link-check-egress.service || {
      echo "ERROR: link-check-egress.service 未 active，拒绝启动专用 Worker"
      exit 1
    }
    LINK_CHECK_FIREWALL_BACKEND="$FIREWALL_BACKEND" /usr/local/sbin/iptables.sh check-ready

门禁失败时不得执行 stop、migration 或 up Worker。

- [x] **Step 5: 运行 Jenkins 契约回归**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py

Expected: PASS，原有运行任务保护与发布顺序测试同步适配新 bootstrap 分支。（实测 38 passed）

- [x] **Step 6: 审查检查点**

Run:

    git diff --check
    git diff -- Jenkinsfile backend/tests/test_deployment_contract.py

Expected: bootstrap 分支不触碰其他服务；normal gate 明确早于任何 stop。

---

### Task 6: 生产 Jenkins 的批准 digest 两阶段远程部署

**Files:**
- Modify: Jenkinsfile.prod
- Modify: backend/tests/test_deployment_contract.py

**Interfaces:**
- Consumes: Task 5 同名参数和门禁语义。
- Produces: 生产 bootstrap 仍强制批准 digest、checksum、离线 load 和 Tag 对齐，但只启动 Proxy。
- Produces: 生产 normal deploy 通过无 sudo 的远程只读门禁后才停服务和启动 Worker。

- [x] **Step 1: 写失败的生产 Jenkins 契约测试**

新增：

    def test_prod_jenkins_bootstrap_preserves_digest_gates_and_starts_only_proxy():
        text = read_root_file("Jenkinsfile.prod")
        deploy = text.split("stage('Transfer and Deploy')", 1)[1].split("post {", 1)[0]
        assert "name: 'LINK_CHECK_BOOTSTRAP_ONLY'" in text
        assert 'docker image inspect "$LINK_CHECK_PROXY_IMAGE"' in deploy
        branch = deploy.split('if [[ "$LINK_CHECK_BOOTSTRAP_ONLY" == "true" ]]', 1)[1]
        branch = branch.split("fi", 1)[0]
        assert "docker compose up -d --no-build --pull never link-check-proxy" in branch
        assert "$RESTART_BACKGROUND_SERVICES" not in branch

    def test_prod_firewall_gate_precedes_running_task_guard_and_stop():
        deploy = read_root_file("Jenkinsfile.prod").split(
            "stage('Transfer and Deploy')", 1
        )[1].split("post {", 1)[0]
        assert "systemctl is-active --quiet link-check-egress.service" in deploy
        assert "/usr/local/sbin/iptables.sh check-ready" in deploy
        assert deploy.index("iptables.sh check-ready") < deploy.index(
            "check_no_running_geo_tasks"
        )
        assert deploy.index("iptables.sh check-ready") < deploy.index(
            "docker compose stop $RESTART_BACKGROUND_SERVICES"
        )
        assert "sudo " not in deploy

- [x] **Step 2: 运行定向测试确认失败**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py -k "prod and (bootstrap or firewall)"

Expected: FAIL，生产参数/分支/门禁不存在。（实测 2 failed）

- [x] **Step 3: 实现生产参数传播**

Jenkinsfile.prod 添加与测试流水线同名 booleanParam。SSH 命令使用 env 传递，不改变现有位置参数：

    env LINK_CHECK_PROXY_IMAGE="$LINK_CHECK_PROXY_IMAGE" \
        LINK_CHECK_BOOTSTRAP_ONLY="$LINK_CHECK_BOOTSTRAP_ONLY" \
        REMOTE_PROXY_PACKAGE="$REMOTE_PROXY_PACKAGE" \
        REMOTE_PROXY_CHECKSUM="$REMOTE_PROXY_CHECKSUM" \
      bash -s -- ...

保留 Validate Production Target 对 sha256:64hex 的校验和代理镜像离线 checksum/load 二次校验。

- [x] **Step 4: 实现远程 bootstrap 与 normal gate**

远程脚本在 Tag/镜像/digest/secret/Compose 校验后加入 bootstrap 分支：

    if [[ "$LINK_CHECK_BOOTSTRAP_ONLY" == "true" ]]; then
        docker compose up -d --no-build --pull never link-check-proxy
        docker compose ps link-check-proxy
        echo "生产 Proxy-only bootstrap 完成；防火墙门禁尚未放行 Worker"
        exit 0
    fi

normal 分支复用 Task 5 的 backend、systemd active、check-ready 三项门禁，并确保位于 check_no_running_geo_tasks、stop 和 migration 之前。不得加入 sudo。

> 适配说明：Jenkinsfile.prod 中 check_no_running_geo_tasks 函数定义原位于 cd "$PROD_DEPLOY_PATH" 之前；门禁需要先读 .env，因此将函数定义整体移动到门禁之后（契约测试按首次出现位置断言门禁 < 函数定义）。行为不变，仅位置机械调整。

- [x] **Step 5: 运行部署契约回归**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py

Expected: PASS；原有 Tag 对齐、镜像 checksum、运行任务保护和 load→stop→migration→start 顺序仍成立于 normal 分支。（实测 40 passed）

- [x] **Step 6: 审查检查点**

Run:

    git diff --check
    git diff -- Jenkinsfile.prod backend/tests/test_deployment_contract.py

Expected: 生产 bootstrap 不启动 Worker；normal gate 无 sudo 且早于停服务。

---

### Task 7: 统一测试/生产部署文档、变更记录与最终验证

**Files:**
- Modify: docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md
- Modify: docs/geo-monitor/作品引用链接验活受控代理开发设计.md
- Modify: docs/geo-monitor/作品引用追踪生产环境实施说明.md
- Modify: docs/change-notes/work-link-check-controlled-proxy.md
- Modify: README.md
- Modify: .env.example
- Modify: docs/superpowers/specs/2026-09-01-link-check-firewall-gated-deployment-design.md
- Create: ops/link-check-proxy/firewall/HOST_ACCEPTANCE.md

**Interfaces:**
- Consumes: Tasks 1-6 的最终命令、参数、文件路径和失败语义。
- Produces: 一个稳定路径下的测试/生产统一部署事实入口。

- [x] **Step 1: 重写部署手册总览与环境分流**

保留现有文件路径以避免链接失效，将标题和适用范围改为“测试与生产部署手册”。明确：

- Step 0 备份未跟踪 acceptance 文件并确认代码/Tag；
- 网段检查区分本项目合法复用与其他项目冲突；
- 正式密钥存在时禁止覆盖；
- 测试首次部署和生产首次部署分别列出参数来源；
- 两者都执行 bootstrap-only → root systemd → normal deploy；
- 后续升级只跑 normal deploy；
- 主机重启、allow reload、密钥轮换和回滚分别给出命令。

旧 acceptance 迁移检查必须包含 image、Mounts 和 Compose config_files，不输出密钥内容。

- [x] **Step 2: 写入可复制的 root 与 Jenkins 验收命令**

手册必须包含：

    sudo install -o root -g root -m 0755 ops/link-check-proxy/firewall/iptables.sh /usr/local/sbin/iptables.sh
    sudo systemctl enable --now link-check-egress.service
    sudo systemctl reload link-check-egress.service
    systemctl is-active link-check-egress.service
    LINK_CHECK_FIREWALL_BACKEND=iptables /usr/local/sbin/iptables.sh check-ready
    docker compose ps link-check-proxy worker-work-link-check
    docker compose exec -T worker-work-link-check python -m app.worker.preflight.work_link_check

回滚顺序必须是关闭业务开关 → stop Worker → rm Worker → root uninstall；禁止先卸载规则。

- [x] **Step 3: 同步 README、开发设计、生产实施说明与 change-note**

README 和开发设计 §14 改为两阶段状态机。生产实施说明引用批准 digest、bootstrap 参数、root 门禁和 normal rerun。change-note 记录：

- 新 Jenkins 参数；
- 新 Settings 与 marker 路径；
- systemd stop/reload/uninstall 行为变化；
- 首次部署、升级、重启和回滚影响；
- 自动化与真实主机验证命令；
- API/数据库/迁移均无变化。

.env.example 保持非敏感空值，补充 LINK_CHECK_FIREWALL_BACKEND 必填、ready 文件由 systemd 生成且不得手工伪造的注释。

- [x] **Step 4: 运行 focused 自动化测试**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_firewall_ready.py backend\tests\worker\preflight\test_work_link_check.py backend\tests\test_link_check_proxy_deployment_contract.py backend\tests\test_deployment_contract.py

Expected: PASS。（实测 88 passed）

- [ ] **Step 5: 运行防火墙 mock 回归**

Run on Bash-capable environment:

    bats ops/link-check-proxy/firewall/tests/firewall.bats

Expected: 全部 PASS。Windows 当前环境无 bats 时不得声称已通过，必须在授权 Linux 测试主机或锁定 Bats 容器补跑。

> 环境限制：本机无 bats、Docker daemon 未运行，未执行、不得视为已通过；命令保留至 HOST_ACCEPTANCE.md 第 12 节，由授权 Linux 测试主机补跑。本机已做等价静态验证：`bash -n` 语法通过、`git diff --check` 通过、43 个测试块括号平衡。

- [x] **Step 6: 运行后端完整回归**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests

Expected: PASS。（实测 4515 passed / 14 failed / 277 skipped；14 个失败均为既有环境问题——geo_generate/skeleton 行为断言 10 例、缺 pymupdf 依赖 1 例、cwd 依赖的 scheduler 源码检查 1 例、alembic SQL 渲染 2 例，与本次改动无交集，根因见交付报告）

- [x] **Step 7: 执行文档与敏感信息检查**

Run:

    rg -n "TBD|TODO|acceptance-[a-f0-9]+|test-deadline-keys|0\.0\.0\.0/0" docs/geo-monitor README.md .env.example
    git diff --check
    git status --short

Expected: 无占位内容；acceptance 标识只出现在迁移识别说明且不含 secret；allowlist 示例明确不得直接用于真实环境；无 whitespace error。

> 实测：`acceptance-` 仅命中迁移备份目录名 `/root/link-check-acceptance-backup-*`；`0.0.0.0/0` 仅命中「禁止」说明；无 TBD/TODO/test-deadline-keys；`git diff --check` 通过。

- [x] **Step 8: 按仓库状态同步 CodeGraph**

源码与流水线测试通过后，仅当仓库根存在 `.codegraph/` 时执行：

    if (Test-Path '.codegraph') {
        codegraph status
        codegraph sync
        codegraph status
    } else {
        Write-Output '未发现 .codegraph/，按仓库规则跳过索引同步'
    }

Expected: 当前工作树若仍无 `.codegraph/` 则明确跳过；存在时索引同步成功。索引失败
单独报告，不推翻测试结果。

> 实测：工作树无 `.codegraph/`，按仓库规则明确跳过索引同步。

- [ ] **Step 9: 真实 Linux 测试主机验收**

按统一部署手册依次验证：

1. bootstrap-only 后 Proxy healthy、Worker 不存在；
2. root install 后 systemd active、check-ready 返回 0；
3. normal Jenkins 后 Worker 固定 IP、默认路由和依赖连通正确；
4. systemctl stop 只清 marker、规则仍在；
5. Worker 端点存在时 uninstall 非零且规则仍在；
6. stop + rm Worker 后 uninstall 成功；
7. 主机重启时旧 boot ID 拒绝，systemd 刷新 marker 后 Worker 恢复；
8. 受控 smoke 通过后才启用业务开关。

真实主机命令与结果写入 HOST_ACCEPTANCE.md；不记录真实密钥、签名、私有 token 或完整业务 URL。

> 环境限制：当前为 Windows 开发机，未执行真实主机验收、未伪造结果；操作清单与命令已写入 HOST_ACCEPTANCE.md 第 12 节，待授权 Linux 测试主机补跑登记。

- [x] **Step 10: 最终 diff 审查**

Run:

    git diff --stat
    git diff --check
    git status --short

Expected: 只包含本计划列出的文件和设计/计划文件；无旧覆盖文件恢复、无敏感信息、无乱码。未经用户明确要求不 commit、不 push。

> 实测：18 个已跟踪文件修改 + 4 个未跟踪文件（2 个新增源码/测试 + 2 份原始设计/计划文档），全部在计划范围内；`git diff --check` 通过；未 commit / push / merge / 创建 PR。

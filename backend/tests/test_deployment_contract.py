import re
from pathlib import Path


ROOT = Path(__file__).parents[2]


def read_root_file(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def load_compose() -> dict:
    import yaml

    return yaml.safe_load(read_root_file("docker-compose.yml"))


CORE_BACKGROUND_SERVICES = (
    "worker-collection",
    "worker-work-tracking",
    "worker-analysis",
    "worker-report",
    "scheduler",
)
BACKGROUND_SERVICES = " ".join(CORE_BACKGROUND_SERVICES)


def assert_background_restarts_are_required(jenkinsfile: str, deploy_stage: str) -> None:
    # 所有 worker 与 scheduler 必须始终重启，不允许可选跳过。
    for param_name in (
        "RESTART_WORKER_COLLECTION",
        "RESTART_WORKER_ANALYSIS",
        "RESTART_WORKER_REPORT",
        "RESTART_WORKER_ANALYTICS_CACHE",
        "RESTART_SCHEDULER",
    ):
        assert param_name not in jenkinsfile

    assert "restartServices" in deploy_stage
    assert "worker-analytics-cache" in deploy_stage
    assert "worker-geo-generate" in deploy_stage
    assert "worker-skeleton-task" in deploy_stage
    assert "RESTART_BACKGROUND_SERVICES" in deploy_stage
    assert "check_no_running_geo_tasks" in deploy_stage
    assert "docker compose stop $RESTART_BACKGROUND_SERVICES" in deploy_stage
    for service in CORE_BACKGROUND_SERVICES:
        assert service in deploy_stage


def assert_running_task_guard_queries_active_work(deploy_stage: str) -> None:
    # Jenkins 守卫查询活跃 MonitorRun 阶段状态（事实模型下不再查 geo_observation.status）。
    for snippet in (
        "geo_monitor_run WHERE collection_status = 'running'",
        "geo_monitor_run WHERE analysis_status = 'running'",
        "geo_monitor_run WHERE report_status = 'running'",
        "检测到正在跑的采集/分析/报告任务",
        "sys.exit(1)",
    ):
        assert snippet in deploy_stage


def test_backend_dockerfile_builds_single_reusable_runtime_image():
    dockerfile = read_root_file("Dockerfile")

    assert "FROM ${GEO_PLAYWRIGHT_BASE_IMAGE}" in dockerfile
    assert "backend/requirements.txt" in dockerfile
    assert "COPY backend" in dockerfile
    user_instructions = [
        line.strip() for line in dockerfile.splitlines() if line.strip().startswith("USER ")
    ]
    assert user_instructions == []
    assert "REPORT_STORAGE_DIR=/app/backend/data/reports" in dockerfile
    assert "uvicorn" in dockerfile


def test_compose_imports_schedule_tasks_for_each_queue():
    """统一调度 Actor 模块必须随三业务队列 Worker 加载；maintenance 队列有独立消费者。"""
    compose = load_compose()
    assert (
        "app.worker.actors.schedule_tasks"
        in compose["services"]["worker-collection"]["command"]
    )
    assert (
        "app.worker.actors.schedule_tasks"
        in compose["services"]["worker-analysis"]["command"]
    )
    assert (
        "app.worker.actors.schedule_tasks"
        in compose["services"]["worker-work-tracking"]["command"]
    )
    # 精确匹配队列标志：maintenance 队列必须作为 -Q 显式消费方出现（T13 收紧）
    assert "-Q maintenance" in compose["services"]["worker-maintenance"]["command"]


def test_main_has_no_domain_settings_reload_hook():
    """Scheduler 主进程不得再安装领域 Settings reload hook（Task 11 已删除）。"""
    source = read_root_file("backend/app/scheduler/main.py")
    assert "install_scheduler_settings_reload_hook" not in source


def test_compose_starts_api_worker_and_scheduler_from_same_backend_image():
    compose = read_root_file("docker-compose.yml")

    for service_name in (
        "api:",
        "worker-collection:",
        "worker-work-tracking:",
        "worker-work-link-check:",
        "worker-analysis:",
        "worker-report:",
        "worker-analytics-cache:",
        "worker-geo-generate:",
        "worker-maintenance:",
        "scheduler:",
        "state-exporter:",
    ):
        assert service_name in compose

    assert "  worker:" not in compose
    assert "worker-optimization-analysis:" not in compose
    assert "worker-skeleton-analysis:" not in compose
    assert "worker-skeleton-task:" in compose
    assert compose.count("image: geo-platform-backend") == 12
    assert "postgres:" not in compose
    assert "redis:" not in compose
    assert "env_file:" in compose
    assert "- .env" in compose
    assert "alembic -c backend/alembic.ini upgrade head" in compose
    assert "uvicorn app.main:app" in compose
    assert "dramatiq app.worker.actors.collection" in compose
    assert "dramatiq app.worker.actors.work_tracking" in compose
    assert "dramatiq app.worker.actors.work_link_check" in compose
    assert "dramatiq app.worker.actors.analysis" in compose
    assert "dramatiq app.worker.actors.report" in compose
    assert "dramatiq app.worker.actors.analytics_cache" in compose
    assert "dramatiq app.worker.actors.optimization_analysis" in compose
    assert "app.worker.actors.skeleton_analysis" in compose
    assert "app.worker.actors.article_generation" in compose
    assert "-Q collection" in compose
    assert "-Q work_tracking" in compose
    assert "-Q work_link_check" in compose
    assert "-Q analysis" in compose
    assert "-Q report" in compose
    assert "-Q analytics_cache" in compose
    assert "-Q optimization_analysis skeleton_analysis article_generation" in compose
    assert "${COLLECTION_WORKER_PROCESSES:-4}" in compose
    assert "${COLLECTION_WORKER_THREADS:-2}" in compose
    assert "${WORK_TRACKING_WORKER_PROCESSES:-2}" in compose
    assert "${WORK_TRACKING_WORKER_THREADS:-4}" in compose
    assert "${WORK_LINK_CHECK_WORKER_PROCESSES:-1}" in compose
    assert "${WORK_LINK_CHECK_WORKER_THREADS:-4}" in compose
    assert "${ANALYSIS_WORKER_PROCESSES:-1}" in compose
    assert "${ANALYSIS_WORKER_THREADS:-1}" in compose
    assert "${REPORT_WORKER_PROCESSES:-1}" in compose
    assert "${REPORT_WORKER_THREADS:-1}" in compose
    assert "${ANALYTICS_CACHE_WORKER_PROCESSES:-1}" in compose
    assert "${ANALYTICS_CACHE_WORKER_THREADS:-1}" in compose
    assert "${GEO_GENERATE_WORKER_PROCESSES:-1}" in compose
    assert "${GEO_GENERATE_WORKER_THREADS:-1}" in compose
    assert "${GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES:-2}" in compose
    assert "${GEO_GENERATE_SKELETON_TASK_WORKER_THREADS:-1}" in compose
    assert "python -m app.scheduler.main" in compose
    assert "REPORT_STORAGE_DIR=/app/backend/data/reports" in compose
    assert "reports_data:/app/backend/data/reports" in compose


def test_compose_enables_init_reaper_for_backend_services():
    compose = read_root_file("docker-compose.yml")

    for service_name in (
        "api",
        "worker-collection",
        "worker-work-tracking",
        "worker-work-link-check",
        "worker-analysis",
        "worker-report",
        "worker-analytics-cache",
        "worker-geo-generate",
        "worker-skeleton-task",
        "worker-maintenance",
        "scheduler",
    ):
        pattern = rf"(?ms)^  {service_name}:\n(?:(?!^  [a-zA-Z0-9_-]+:).)*?^    init: true$"
        assert re.search(pattern, compose), f"{service_name} must enable init: true"


def test_projection_worker_queue_does_not_consume_link_check_actors():
    """投影队列只消费 work_tracking；独立 link-check Worker 只消费 work_link_check。"""
    compose = read_root_file("docker-compose.yml")
    projection_block = compose.split("worker-work-tracking:", 1)[1].split(
        "worker-work-link-check:", 1
    )[0]
    link_check_block = compose.split("worker-work-link-check:", 1)[1].split(
        "worker-analysis:", 1
    )[0]

    assert "-Q work_tracking" in projection_block
    assert "work_link_check" not in projection_block
    assert "-Q work_link_check" in link_check_block
    assert "work_tracking" not in link_check_block


def test_env_example_documents_work_worker_defaults_and_drops_old_keys():
    env_example = read_root_file(".env.example")

    assert "WORK_TRACKING_WORKER_PROCESSES=2" in env_example
    assert "WORK_TRACKING_WORKER_THREADS=4" in env_example
    assert "WORK_LINK_CHECK_WORKER_PROCESSES=1" in env_example
    assert "WORK_LINK_CHECK_WORKER_THREADS=4" in env_example
    assert "WORK_CITATION_PROJECTION_LEASE_SECONDS" not in env_example
    assert "WORK_TRACKING_LINK_CHECK_RECHECK_HOURS" not in env_example


def test_readme_documents_link_check_worker_and_connection_budget():
    readme = read_root_file("README.md")

    assert "worker-work-link-check" in readme
    assert "work_link_check" in readme
    assert "默认 2 进程/4 线程" in readme
    assert "默认 1 进程/4 线程" in readme
    assert "pool_size + max_overflow" in readme
    assert "max_connections" in readme


def test_compose_uses_app_debug_instead_of_global_debug_variable():
    compose = read_root_file("docker-compose.yml")

    assert "APP_DEBUG=" in compose
    assert " DEBUG=" not in compose
    assert "- DEBUG=" not in compose


def test_env_example_exposes_deployment_process_and_fallback_switches():
    env_example = read_root_file(".env.example")

    for name in (
        "BACKEND_HOST=0.0.0.0",
        "BACKEND_PORT=8000",
        "DRAMATIQ_BROKER=redis",
        "NACOS_ENABLED=false",
        "REPORT_STORAGE_DIR=./data/reports",
        "DOUBAO_ENABLED=false",
        "QWEN_ENABLED=false",
        "YUANBAO_ENABLED=false",
        "DEEPSEEK_ENABLED=false",
        "KIMI_ENABLED=false",
    ):
        assert name in env_example


def test_readme_documents_release_smoke_and_rollback_runbook():
    readme = read_root_file("README.md")

    for phrase in (
        "后端部署、发布与回滚",
        "docker compose build",
        "alembic -c backend/alembic.ini upgrade head",
        "启动拆分 worker/scheduler，最后切换 API",
        "config preflight",
        "run_production_smoke_test.py",
        "应用回滚优先回滚镜像，不自动 downgrade 数据库",
        "*_ENABLED=false",
        "NACOS_ENABLED=false",
        "备份数据库和报告目录",
    ):
        assert phrase in readme


def test_dockerignore_excludes_manual_scripts_and_dev_artifacts():
    dockerignore = read_root_file(".dockerignore")
    entries = {
        line.strip()
        for line in dockerignore.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }

    for entry in (
        "backend/app/test",
        "backend/scripts",
        "backend/tests",
        ".pytest-tmp",
        "data/",
    ):
        assert entry in entries, f"missing .dockerignore entry: {entry}"


def test_jenkins_uses_scm_tag_without_latest_tag_fallback():
    jenkinsfile = read_root_file("Jenkinsfile")

    assert "params.TAG?.trim()" in jenkinsfile
    assert 'branches: [[name: "refs/tags/${env.SELECTED_TAG}"]]' in jenkinsfile
    assert "userRemoteConfigs: scm.userRemoteConfigs" in jenkinsfile
    assert "extensions: [[$class: 'CleanCheckout']]" in jenkinsfile
    assert "git tag --sort=-version:refname" not in jenkinsfile
    assert "env.TAG_NAME?.trim()" not in jenkinsfile
    assert "env.BRANCH_NAME?.trim()" not in jenkinsfile
    assert "git show-ref --verify --quiet" not in jenkinsfile


def test_jenkins_ci_context_includes_tests_without_weakening_production_context():
    jenkinsfile = read_root_file("Jenkinsfile")
    production_ignore = read_root_file(".dockerignore")
    match = re.search(
        r"writeFile file: 'Dockerfile\.ci\.dockerignore', text: \"\"\"(.*?)\"\"\"",
        jenkinsfile,
        re.DOTALL,
    )

    assert match is not None
    ci_entries = {
        line.strip()
        for line in match.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "backend/tests" not in ci_entries
    assert "backend/app/test" in ci_entries
    assert "backend/scripts" in ci_entries
    assert "backend/tests" in production_ignore.splitlines()
    assert "rm -f Dockerfile.ci Dockerfile.ci.dockerignore" in jenkinsfile


def test_jenkins_ci_runs_the_complete_backend_regression_suite():
    for name in ("Jenkinsfile", "Jenkinsfile.prod"):
        jenkinsfile = read_root_file(name)
        assert 'CMD ["python", "-m", "pytest", "-q", "tests"]' in jenkinsfile
        assert '"tests/geo_monitoring"' not in jenkinsfile


def test_jenkins_test_stage_is_disabled_by_default_and_controls_cleanup():
    jenkinsfile = read_root_file("Jenkinsfile")
    test_stage = jenkinsfile.split("stage('Test')", 1)[1].split("stage('Build')", 1)[0]
    post_actions = jenkinsfile.split("post {", 1)[1]

    assert re.search(
        r"booleanParam\(\s*name: 'RUN_TESTS',\s*defaultValue: false,",
        jenkinsfile,
    )
    assert "expression { return !params.REFRESH_ONLY }" in test_stage
    assert "expression { return params.RUN_TESTS }" in test_stage
    assert "if (!params.REFRESH_ONLY && params.RUN_TESTS)" in post_actions
    assert 'docker rmi "$CI_IMAGE"' in post_actions
    assert "rm -f Dockerfile.ci Dockerfile.ci.dockerignore" in post_actions


def test_jenkins_tag_parameter_uses_single_scm_repo_and_prefers_latest_v_tag():
    jenkinsfile = read_root_file("Jenkinsfile")
    tag_parameter = jenkinsfile.split("gitParameter(", 1)[1].split(
        "booleanParam(", 1
    )[0]

    assert "tagFilter: 'v*'" in tag_parameter
    assert "selectedValue: 'TOP'" in tag_parameter
    assert "useRepository:" not in tag_parameter


def test_jenkins_tag_parameter_renders_as_standard_dropdown():
    jenkinsfile = read_root_file("Jenkinsfile")
    tag_parameter = jenkinsfile.split("gitParameter(", 1)[1].split(
        "booleanParam(", 1
    )[0]

    assert "quickFilterEnabled: false" in tag_parameter
    assert "listSize: '0'" in tag_parameter


def test_jenkins_refresh_only_skips_checkout_build_and_deploy():
    jenkinsfile = read_root_file("Jenkinsfile")
    assert "stage('Refresh Parameters')" in jenkinsfile

    refresh_stage = jenkinsfile.split("stage('Refresh Parameters')", 1)[1].split(
        "stage('Checkout')", 1
    )[0]
    checkout_stage = jenkinsfile.split("stage('Checkout')", 1)[1].split(
        "stage('Test')", 1
    )[0]
    build_stage = jenkinsfile.split("stage('Build')", 1)[1].split(
        "stage('Deploy')", 1
    )[0]
    deploy_stage = jenkinsfile.split("stage('Deploy')", 1)[1].split("post {", 1)[0]
    post_actions = jenkinsfile.split("post {", 1)[1]

    assert re.search(
        r"booleanParam\(\s*name: 'REFRESH_ONLY',\s*defaultValue: false,",
        jenkinsfile,
    )
    assert "skipDefaultCheckout(true)" in jenkinsfile
    assert "expression { return params.REFRESH_ONLY }" in refresh_stage
    assert "Jenkins 参数配置已刷新" in refresh_stage
    assert "expression { return !params.REFRESH_ONLY }" in checkout_stage
    assert "$class: 'GitSCM'" in checkout_stage
    assert 'branches: [[name: "refs/tags/${env.SELECTED_TAG}"]]' in checkout_stage
    assert "expression { return !params.REFRESH_ONLY }" in build_stage
    assert "expression { return !params.REFRESH_ONLY }" in deploy_stage
    assert "if (params.REFRESH_ONLY)" in post_actions


def test_jenkins_worker_and_scheduler_restarts_are_guarded_and_required():
    jenkinsfile = read_root_file("Jenkinsfile")
    deploy_stage = jenkinsfile.split("stage('Deploy')", 1)[1].split("post {", 1)[0]

    assert_background_restarts_are_required(jenkinsfile, deploy_stage)
    assert_running_task_guard_queries_active_work(deploy_stage)
    assert "docker compose up -d --no-build $RESTART_BACKGROUND_SERVICES" in deploy_stage
    assert "docker compose up -d --no-build api" in deploy_stage
    assert deploy_stage.index("check_no_running_geo_tasks") < deploy_stage.index(
        "docker compose stop $RESTART_BACKGROUND_SERVICES"
    )


def test_jenkins_requires_selected_tag_matches_origin_test():
    """审核 P1：镜像与部署代码必须同源（绑定构建时的实际提交）。

    测试流水线从所选 Tag 检出并构建镜像，Checkout 阶段记录不可变 BUILD_COMMIT；
    Deploy 显式 fetch 该 Tag，并校验「远端 Tag 提交 == origin/test == 构建
    提交」三者一致——部署目录本地 Tag 缺失/陈旧或被移动都会造成漂移。
    """
    jenkinsfile = read_root_file("Jenkinsfile")
    checkout_stage = jenkinsfile.split("stage('Checkout')", 1)[1].split(
        "stage('Test')", 1
    )[0]
    deploy_stage = jenkinsfile.split("stage('Deploy')", 1)[1].split("post {", 1)[0]

    # Checkout 记录构建提交（env.BUILD_COMMIT 跨阶段持久）
    assert "env.BUILD_COMMIT" in checkout_stage
    assert "git rev-parse HEAD" in checkout_stage
    # Deploy 显式 fetch 所选 Tag（不依赖部署目录本地 Tag）
    assert (
        'git fetch --no-tags origin "refs/tags/${SELECTED_TAG}:refs/tags/${SELECTED_TAG}"'
        in deploy_stage
    )
    assert 'TAG_COMMIT="$(git rev-parse "${SELECTED_TAG}^{commit}")"' in deploy_stage
    assert 'HEAD_COMMIT="$(git rev-parse HEAD)"' in deploy_stage
    assert '[[ -z "${BUILD_COMMIT:-}" || "$HEAD_COMMIT" != "$TAG_COMMIT" || "$HEAD_COMMIT" != "$BUILD_COMMIT" ]]' in deploy_stage
    assert deploy_stage.index("refs/tags/${SELECTED_TAG}:refs/tags/${SELECTED_TAG}") > (
        deploy_stage.index("git fetch --prune origin test")
    )
    assert deploy_stage.index("TAG_COMMIT=") > deploy_stage.index(
        "git reset --hard origin/test"
    )
    assert deploy_stage.index("TAG_COMMIT=") < deploy_stage.index(
        "docker compose config --quiet"
    )


def test_jenkins_deploy_sh_block_runs_under_bash():
    """Deploy 的 sh 块使用 bash-only 语法（[[ ... ]]），必须经 bash 执行。

    Jenkins sh 步骤默认用 /bin/sh -xe；Ubuntu 上 /bin/sh 是 dash，会把 [[
    当作外部命令（[[: not found）。if 条件里失败又因 set -e 不作用于条件而
    被静默吞掉（三路同源门禁、digest 校验形同虚设）；含 ! 的
    [[ -z ... || ! -f ... ]] 反而恒为真，密钥文件校验无条件报错（实测构建
    #148）。锁死块首 shebang，防止回归为默认 shell。
    """
    jenkinsfile = read_root_file("Jenkinsfile")
    deploy_stage = jenkinsfile.split("stage('Deploy')", 1)[1].split("post {", 1)[0]

    assert "sh '''#!/bin/bash\n" in deploy_stage


def test_jenkins_link_check_bootstrap_only_starts_proxy_without_restarting_app():
    """bootstrap-only：只启动 link-check-proxy，不停止/重启其他后台服务，
    不启动专用 Worker（设计 §7.1 / Task 5）。"""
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


def test_jenkins_uses_bash_proxy_build_without_powershell():
    """Ubuntu 构建入口必须是 Bash，且交付契约不再依赖 PowerShell。"""
    jenkinsfile = read_root_file("Jenkinsfile")
    proxy_stage = jenkinsfile.split("stage('Link Check Proxy Image')", 1)[1].split(
        "stage('Deploy')", 1
    )[0]
    build_script = ROOT / "ops" / "link-check-proxy" / "scripts" / "build.sh"

    assert build_script.is_file(), "Ubuntu proxy build entrypoint must exist"
    assert "bash scripts/build.sh" in proxy_stage
    assert "pwsh" not in proxy_stage
    assert "powershell" not in proxy_stage
    assert "build.ps1" not in proxy_stage


def test_link_check_proxy_bash_build_declares_required_gates():
    """Bash 构建入口必须静态声明全部供应链门禁、交付产物与参数契约
    （计划 Task 1 Step 1 / 审核修复补充；行为级覆盖见 scripts/tests/build.bats）。"""
    build_script = (ROOT / "ops" / "link-check-proxy" / "scripts" / "build.sh").read_text(
        encoding="utf-8"
    )

    for snippet in (
        "set -euo pipefail",
        "require_command bash",
        "require_command docker",
        "require_command git",
        "require_command tar",
        "require_command jq",
        "images.lock.json",
        "tools.lock.json",
        "go test -race -tags nointegration ./...",
        "go test -race ./cmd -count=1 -run",
        "TestInvalidUpstreamProxyConfiguration",
        "TestClientHalfCloseConnection",
        "TestCRLEnforcement",
        "TestGeoDeadlineGateThroughConfigFile",
        "go vet ./...",
        "govulncheck",
        "geo-smokescreen.sbom.json",
        "trivy-scan.json",
        "link-check-proxy-image.digest",
        "--contract-check-image",
    ):
        assert snippet in build_script, f"build.sh must declare: {snippet}"


def test_link_check_proxy_bats_runner_pins_the_acceptance_command():
    """Bats 验收命令必须可复现：固定运行镜像与 jq 安装步骤（bats/bats 镜像
    本身不含 jq，而 build.bats 真实执行 build.sh 需要 jq 解析 lock/govulncheck/
    trivy JSON）。计划 Task 2 Step 2/7 统一引用该包装脚本。"""
    runner = (
        ROOT / "ops" / "link-check-proxy" / "scripts" / "tests" / "run-bats.sh"
    ).read_text(encoding="utf-8")

    for snippet in (
        "bats/bats:1.11.1",  # 人类可读标识保留在说明中
        "bats/bats@sha256:",  # 实际运行镜像必须 digest-pinned（tag 可变）
        "jq=",  # jq 必须固定版本安装，禁止裸 apk add jq
        "build.bats",
    ):
        assert snippet in runner, f"run-bats.sh must pin: {snippet}"


def test_jenkins_firewall_gate_runs_before_any_background_stop():
    """正常部署的防火墙实时复核门禁必须发生在运行任务保护与任何 stop 之前
    （设计 §14 门禁顺序 / 安全不变量 3，Task 5 + 审核 P0 第六轮）。

    门禁 = egress 单元 active → systemctl start 复核单元（root 实时
    清 marker→实际规则检查→重签，见 link-check-firewall-reverify.service）→
    check-ready；无 sudo。任一失败即拒绝启动专用 Worker。"""
    deploy = read_root_file("Jenkinsfile").split("stage('Deploy')", 1)[1].split(
        "post {", 1
    )[0]
    assert "systemctl is-active --quiet link-check-egress.service" in deploy
    assert "systemctl start link-check-firewall-reverify.service" in deploy
    assert "/usr/local/sbin/iptables.sh check-ready" in deploy
    assert deploy.index("systemctl is-active --quiet link-check-egress.service") < (
        deploy.index("systemctl start link-check-firewall-reverify.service")
    )
    assert deploy.index(
        "systemctl start link-check-firewall-reverify.service"
    ) < deploy.index("iptables.sh check-ready")
    assert deploy.index("iptables.sh check-ready") < deploy.index(
        "check_no_running_geo_tasks"
    )
    assert deploy.index("iptables.sh check-ready") < deploy.index(
        "docker compose stop $RESTART_BACKGROUND_SERVICES"
    )


def test_jenkins_syncs_deploy_path_to_remote_test_before_compose_config():
    jenkinsfile = read_root_file("Jenkinsfile")
    deploy_stage = jenkinsfile.split("stage('Deploy')", 1)[1].split("post {", 1)[0]

    assert 'cd "$DEPLOY_PATH"' in deploy_stage
    assert "git fetch --prune origin test" in deploy_stage
    assert "git checkout -B test origin/test" in deploy_stage
    assert "git reset --hard origin/test" in deploy_stage
    assert deploy_stage.index('cd "$DEPLOY_PATH"') < deploy_stage.index(
        "git fetch --prune origin test"
    )
    assert deploy_stage.index("git reset --hard origin/test") < deploy_stage.index(
        "docker compose config --quiet"
    )


def test_jenkins_builds_fail_fast_when_local_playwright_base_is_missing():
    expected_image = "geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1"

    for filename in ("Jenkinsfile", "Jenkinsfile.prod"):
        jenkinsfile = read_root_file(filename)

        assert f"GEO_PLAYWRIGHT_BASE_IMAGE = '{expected_image}'" in jenkinsfile
        assert 'docker image inspect "$GEO_PLAYWRIGHT_BASE_IMAGE" >/dev/null 2>&1' in jenkinsfile
        assert (
            '--build-arg '
            'GEO_PLAYWRIGHT_BASE_IMAGE="$GEO_PLAYWRIGHT_BASE_IMAGE"'
        ) in jenkinsfile
        assert "missing local Playwright base image" in jenkinsfile


def test_prod_jenkins_is_manual_and_uses_bound_ssh_credentials():
    jenkinsfile = read_root_file("Jenkinsfile.prod")

    assert "pollSCM(" not in jenkinsfile
    assert "name: 'PROD_HOST'" in jenkinsfile
    assert "name: 'PROD_SSH_PORT'" in jenkinsfile
    assert "name: 'PROD_DEPLOY_PATH'" in jenkinsfile
    assert "credentialsId: 'geo-platform-prod-ssh'" in jenkinsfile
    assert "credentialsId: 'geo-platform-prod-known-hosts'" in jenkinsfile
    assert "StrictHostKeyChecking=yes" in jenkinsfile
    assert "stage('Validate Production Target')" in jenkinsfile
    assert "input message:" not in jenkinsfile


def test_prod_jenkins_transfers_verified_image_archive_without_registry():
    jenkinsfile = read_root_file("Jenkinsfile.prod")

    assert 'docker save "$IMAGE_NAME:$SELECTED_TAG" | gzip' in jenkinsfile
    assert 'sha256sum "$PACKAGE_PATH" > "$CHECKSUM_PATH"' in jenkinsfile
    assert "sftp" in jenkinsfile
    assert 'put "$PACKAGE_PATH" "$REMOTE_PACKAGE.part"' in jenkinsfile
    assert 'rename "$REMOTE_PACKAGE.part" "$REMOTE_PACKAGE"' in jenkinsfile
    assert 'sha256sum --check "$REMOTE_CHECKSUM"' in jenkinsfile
    assert 'gzip -dc "$REMOTE_PACKAGE" | docker load' in jenkinsfile
    assert "trap cleanup_remote_artifacts EXIT" in jenkinsfile
    assert 'rm -f "$1" "$2" "$1.part" "$2.part"' in jenkinsfile
    assert "docker push" not in jenkinsfile
    assert "docker compose pull" not in jenkinsfile


def test_prod_jenkins_worker_and_scheduler_restarts_are_guarded_and_required():
    jenkinsfile = read_root_file("Jenkinsfile.prod")
    deploy_stage = jenkinsfile.split("stage('Transfer and Deploy')", 1)[1].split(
        "post {", 1
    )[0]

    assert_background_restarts_are_required(jenkinsfile, deploy_stage)
    assert_running_task_guard_queries_active_work(deploy_stage)
    assert (
        "docker compose up -d --no-build --pull never $RESTART_BACKGROUND_SERVICES"
        in deploy_stage
    )
    assert "docker compose up -d --no-build --pull never api" in deploy_stage


def test_prod_jenkins_reconstructs_all_background_services_after_ssh_argument_splitting():
    jenkinsfile = read_root_file("Jenkinsfile.prod")
    deploy_stage = jenkinsfile.split("stage('Transfer and Deploy')", 1)[1].split(
        "post {", 1
    )[0]
    remote_deploy = deploy_stage.split("<<'REMOTE_DEPLOY'", 1)[1].split(
        "REMOTE_DEPLOY", 1
    )[0]

    assert 'RESTART_BACKGROUND_SERVICES="${*:6}"' in remote_deploy
    assert 'RESTART_BACKGROUND_SERVICES="$6"' not in remote_deploy


def test_prod_jenkins_syncs_deploy_path_to_selected_tag_before_compose_config():
    """生产 Compose 必须与本次构建镜像使用同一发布 Tag。"""
    jenkinsfile = read_root_file("Jenkinsfile.prod")
    deploy_stage = jenkinsfile.split("stage('Transfer and Deploy')", 1)[1].split(
        "post {", 1
    )[0]
    remote_deploy = deploy_stage.split("<<'REMOTE_DEPLOY'", 1)[1].split(
        "REMOTE_DEPLOY", 1
    )[0]

    for snippet in (
        'if ! [[ "$SELECTED_TAG" =~ ^v[0-9A-Za-z._-]+$ ]]; then',
        'git rev-parse --is-inside-work-tree >/dev/null',
        'git status --porcelain --untracked-files=no',
        'git fetch --no-tags origin "refs/tags/${SELECTED_TAG}:refs/tags/${SELECTED_TAG}"',
        'git checkout --detach "refs/tags/${SELECTED_TAG}"',
        'TAG_COMMIT="$(git rev-parse "${SELECTED_TAG}^{commit}")"',
        'HEAD_COMMIT="$(git rev-parse HEAD)"',
        'if [[ "$HEAD_COMMIT" != "$TAG_COMMIT" ]]; then',
    ):
        assert snippet in remote_deploy

    assert "git reset --hard" not in remote_deploy
    assert "git clean" not in remote_deploy
    assert remote_deploy.index('git checkout --detach "refs/tags/${SELECTED_TAG}"') < (
        remote_deploy.index("docker compose config --quiet")
    )


def test_prod_jenkins_bootstrap_preserves_digest_gates_and_starts_only_proxy():
    """生产 bootstrap-only：保留批准 digest、checksum、离线 load 与 Tag 对齐
    全部门禁，但只启动 Proxy（设计 §7.3 / Task 6）。"""
    text = read_root_file("Jenkinsfile.prod")
    deploy = text.split("stage('Transfer and Deploy')", 1)[1].split("post {", 1)[0]
    assert "name: 'LINK_CHECK_BOOTSTRAP_ONLY'" in text
    assert 'docker image inspect "$LINK_CHECK_PROXY_IMAGE"' in deploy
    branch = deploy.split('if [[ "$LINK_CHECK_BOOTSTRAP_ONLY" == "true" ]]', 1)[1]
    branch = branch.split("fi", 1)[0]
    assert "docker compose up -d --no-build --pull never link-check-proxy" in branch
    assert "$RESTART_BACKGROUND_SERVICES" not in branch


def test_prod_firewall_gate_precedes_running_task_guard_and_stop():
    """生产正常部署的实时复核门禁同样必须早于运行任务保护与 stop，且全程无
    sudo（设计 §14 / 安全不变量 3，Task 6 + 审核 P0 第六轮）。

    门禁 = egress 单元 active → systemctl start 复核单元（root 实时
    清 marker→实际规则检查→重签）→ check-ready；无 sudo。"""
    deploy = read_root_file("Jenkinsfile.prod").split(
        "stage('Transfer and Deploy')", 1
    )[1].split("post {", 1)[0]
    assert "systemctl is-active --quiet link-check-egress.service" in deploy
    assert "systemctl start link-check-firewall-reverify.service" in deploy
    assert "/usr/local/sbin/iptables.sh check-ready" in deploy
    assert deploy.index("systemctl is-active --quiet link-check-egress.service") < (
        deploy.index("systemctl start link-check-firewall-reverify.service")
    )
    assert deploy.index(
        "systemctl start link-check-firewall-reverify.service"
    ) < deploy.index("iptables.sh check-ready")
    assert deploy.index("iptables.sh check-ready") < deploy.index(
        "check_no_running_geo_tasks"
    )
    assert deploy.index("iptables.sh check-ready") < deploy.index(
        "docker compose stop $RESTART_BACKGROUND_SERVICES"
    )
    assert "sudo " not in deploy


def test_prod_jenkins_preserves_release_order_after_docker_load():
    jenkinsfile = read_root_file("Jenkinsfile.prod")

    load_image = jenkinsfile.index('gzip -dc "$REMOTE_PACKAGE" | docker load')
    check_running = jenkinsfile.index("check_no_running_geo_tasks")
    stop_workers = jenkinsfile.index(
        "docker compose stop $RESTART_BACKGROUND_SERVICES"
    )
    migrate = jenkinsfile.index(
        "docker compose run --rm -T api python -m alembic -c backend/alembic.ini upgrade head"
    )
    start_workers = jenkinsfile.index(
        "docker compose up -d --no-build --pull never $RESTART_BACKGROUND_SERVICES"
    )
    start_api = jenkinsfile.index(
        "docker compose up -d --no-build --pull never api"
    )

    assert load_image < check_running < stop_workers < migrate < start_workers < start_api


def test_legacy_workers_package_is_removed():
    workers_dir = ROOT / "backend" / "app" / "workers"
    assert not workers_dir.exists(), "app.workers 历史空入口应已移除，正式部署使用 app.worker.actors.*"


def test_compose_release_smoke_documents_preflight_and_ready():
    compose = read_root_file("docker-compose.yml")

    assert "preflight:" in compose
    assert "run_production_smoke_test.py" in compose
    assert "mock run" not in compose.lower()
    assert "/api/geo-monitoring/ready" in compose


def test_compose_has_geo_generate_worker():
    compose = read_root_file("docker-compose.yml")
    assert "worker-geo-generate:" in compose
    assert "app.worker.actors.optimization_analysis" in compose
    assert "app.worker.actors.skeleton_analysis" in compose
    assert "app.worker.actors.article_generation" in compose
    assert "-Q optimization_analysis skeleton_analysis article_generation" in compose


def test_compose_has_skeleton_task_worker():
    compose = read_root_file("docker-compose.yml")
    assert "worker-skeleton-task:" in compose
    assert "-Q skeleton_task" in compose
    assert "dramatiq app.worker.actors.skeleton_analysis" in compose
    assert "${GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES:-2}" in compose
    assert "${GEO_GENERATE_SKELETON_TASK_WORKER_THREADS:-1}" in compose
    assert "-Q optimization_analysis skeleton_analysis article_generation" in compose
    assert "DRAMATIQ_BROKER=${DRAMATIQ_BROKER:-redis}" in compose
    assert "DRAMATIQ_BROKER=stub" not in compose
    assert (
        "-Q optimization_analysis skeleton_analysis article_generation skeleton_task"
        not in compose
    )


def test_env_example_documents_skeleton_task_settings_and_compose_vars():
    env_example = read_root_file(".env.example")
    for name in (
        "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS=900",
        "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS=1200",
        "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS=1800",
        "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS=2100",
        "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS=2",
        "GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE=200",
        "GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE=50",
        "GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES=2",
        "GEO_GENERATE_SKELETON_TASK_WORKER_THREADS=1",
    ):
        assert name in env_example
    assert "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY" not in env_example
    assert "GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS" not in env_example
    assert "确定性" in env_example
    assert "Playwright" in env_example


def test_readme_starts_skeleton_workers_before_scheduler_and_api():
    readme = read_root_file("README.md")
    assert "worker-skeleton-task" in readme
    assert "worker-geo-generate" in readme
    assert "先 worker-geo-generate 与 worker-skeleton-task，再 Scheduler，最后切 API" in readme


def test_runtime_does_not_download_playwright_browser():
    requirements = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    dockerfile = read_root_file("Dockerfile")
    assert requirements.count("playwright==1.61.0") == 1
    assert "playwright install" not in dockerfile


def test_base_compose_embeds_link_check_proxy_topology():
    """链接检查网络拓扑、secret 与 preflight 启动链内置于基础编排。

    docker-compose.yml 直接定义代理、三张 /29 网络、deadline secret 与
    专用 Worker（原 docker-compose.link-check-proxy.yml 覆盖文件已于
    2026-09-01 并入并删除）；部署目录 .env 必配 LINK_CHECK_PROXY_IMAGE
    与 LINK_CHECK_DEADLINE_KEYS_FILE，缺失时 compose 解析 fail-fast。
    """
    compose = read_root_file("docker-compose.yml")

    assert "link-check-proxy:" in compose
    assert "${LINK_CHECK_PROXY_IMAGE:?immutable proxy image digest is required}" in compose
    assert "python -m app.worker.preflight.work_link_check" in compose
    assert "172.30.249.0/29" in compose
    assert "${LINK_CHECK_DEADLINE_KEYS_FILE:?deadline key file is required}" in compose
    assert "link_check_deadline_keys" in compose
    assert not (ROOT / "docker-compose.link-check-proxy.yml").exists()

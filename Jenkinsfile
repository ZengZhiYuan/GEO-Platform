// =============================================================================
// GEO-Platform Jenkinsfile（手动选择 Git Tag · 构建并本地部署）
// -----------------------------------------------------------------------------
// 场景：Jenkins 安装在 Ubuntu 系统上，用户通过 UI 选择 Git Tag 后，
//       拉取对应版本代码、构建 Docker 镜像，并在本机用 docker compose 部署。
//
// 构建流程：
//   刷新模式：仅刷新 Jenkins 参数配置
//   正常模式：用户选择 Tag → 检出代码 → 测试 → 构建 → 本机部署
//
// 前置依赖（需在 Jenkins 系统侧满足，Jenkinsfile 无法替代）：
//   1. Jenkins 系统已安装 Docker CLI 与 compose 插件（docker compose 可用），
//      运行 Jenkins 的用户有 docker 权限
//      （通常 sudo usermod -aG docker jenkins，然后重启 Jenkins）
//   2. Jenkins 插件：Git Parameter Plugin（用于动态列出 Git Tag 下拉列表）
//   3. 部署目录 /home/admin/project/GEO-Platform 需存在 docker-compose.yml 与
//      .env；.env 不进 git，需在服务器单独维护
//   4. Jenkins 系统可正常访问 Git 远程仓库
//
// 触发方式：
//   - 仅支持通过「Build with Parameters」手动选择 Tag 后构建
// =============================================================================

import groovy.json.JsonOutput

def notifyDingTalk(String status, String title) {
    def tag = params.TAG ?: '未选择'
    def payload = JsonOutput.toJson([
        msgtype: 'markdown',
        markdown: [
            title: "${env.JOB_NAME} ${status}",
            text: """### ${title}

- 项目：${env.JOB_NAME}
- 构建号：#${env.BUILD_NUMBER}
- Tag：${tag}
- 镜像：geo-platform-backend:${tag}
- 结果：${status}
- 地址：[查看 Jenkins 构建](${env.BUILD_URL})
"""
        ]
    ])

    withCredentials([string(credentialsId: 'dingtalk-geo-backend-webhook', variable: 'DINGTALK_WEBHOOK')]) {
        withEnv(["DINGTALK_PAYLOAD=${payload}"]) {
            def rc = sh(
                label: 'Notify DingTalk',
                returnStatus: true,
                script: '''
                    curl -sS -m 10 \
                      -H 'Content-Type: application/json' \
                      --data "$DINGTALK_PAYLOAD" \
                      "$DINGTALK_WEBHOOK" >/dev/null
                '''
            )
            if (rc != 0) {
                echo "钉钉通知发送失败，curl exit code: ${rc}"
            }
        }
    }
}

pipeline {
    agent any

    options {
        timestamps()
        timeout(time: 45, unit: 'MINUTES')
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '20'))
        // 刷新参数时禁止 Declarative Pipeline 自动检出工作区。
        skipDefaultCheckout(true)
    }

    environment {
        // 与 docker-compose.yml 的镜像名保持一致
        IMAGE_NAME = 'geo-platform-backend'
        // 无 Registry 环境下固定保存在当前 Jenkins 构建节点的 Playwright 运行时镜像
        GEO_PLAYWRIGHT_BASE_IMAGE = 'geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1'
        // CI 测试镜像临时名
        CI_IMAGE   = 'geo-platform-ci-test'
        // 本机持久部署目录（含 docker-compose.yml 与 .env）
        DEPLOY_PATH = '/home/admin/project/GEO-Platform'
    }

    parameters {
        // ─── Git Tag 动态下拉列表 ──────────────────────────────────────
        // 依赖插件：Git Parameter Plugin
        // 列出仓库所有 v 开头的 tag，并按版本排序显示为标准下拉框
        gitParameter(
            name: 'TAG',
            type: 'PT_TAG',
            defaultValue: '',
            description: '请选择要构建的 Git Tag。',
            sortMode: 'DESCENDING_SMART',
            quickFilterEnabled: false,
            listSize: '0',
            tagFilter: 'v*',
            selectedValue: 'TOP'
        )
        booleanParam(
            name: 'REFRESH_ONLY',
            defaultValue: false,
            description: '仅刷新 Jenkins 参数配置；跳过检出、测试、构建和部署。'
        )
        booleanParam(
            name: 'RUN_TESTS',
            defaultValue: false,
            description: '是否运行完整后端回归测试；临时默认关闭。'
        )
        booleanParam(
            name: 'LINK_CHECK_BOOTSTRAP_ONLY',
            defaultValue: false,
            description: '首次部署仅同步配置并启动链接检查 Proxy；不重启其他服务、不启动专用 Worker。'
        )
    }

    stages {

        stage('Refresh Parameters') {
            when {
                expression { return params.REFRESH_ONLY }
            }
            steps {
                echo 'Jenkins 参数配置已刷新；本次未执行检出、测试、构建和部署。'
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 检出：根据选择的 Tag 拉取对应版本代码
        // ──────────────────────────────────────────────────────────────
        stage('Checkout') {
            when {
                expression { return !params.REFRESH_ONLY }
            }
            steps {
                script {
                    def tag = params.TAG?.trim()

                    if (!tag) {
                        error '请选择要构建的 Git Tag。'
                    }

                    env.SELECTED_TAG = tag
                    echo "构建版本 Tag：${env.SELECTED_TAG}"

                    checkout([
                        $class: 'GitSCM',
                        branches: [[name: "refs/tags/${env.SELECTED_TAG}"]],
                        userRemoteConfigs: scm.userRemoteConfigs,
                        extensions: [[$class: 'CleanCheckout']]
                    ])

                    // 审核 P1：保存构建时的实际提交（不可变），Deploy 阶段据此
                    // 校验远端 Tag、origin/test 与本次构建三者同源，防止部署目录
                    // Tag 缺失/陈旧或 Tag 被移动造成镜像与部署代码漂移。
                    env.BUILD_COMMIT = sh(
                        script: 'git rev-parse HEAD',
                        returnStdout: true
                    ).trim()
                    echo "构建提交：${env.BUILD_COMMIT}"
                }
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 测试：构建 CI 镜像运行完整后端回归测试
        // ──────────────────────────────────────────────────────────────
        stage('Test') {
            when {
                allOf {
                    expression { return !params.REFRESH_ONLY }
                    expression { return params.RUN_TESTS }
                }
            }
            steps {
                writeFile file: 'Dockerfile.ci', text: """FROM python:3.11-slim
ENV PYTHONPATH=/app/backend \\
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \\
    PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn \\
    PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY backend/requirements.txt backend/requirements-dev.txt ./backend/
RUN pip install -r backend/requirements.txt -r backend/requirements-dev.txt
COPY backend ./backend
WORKDIR /app/backend
CMD ["python", "-m", "pytest", "-q", "tests"]
"""
                // Dockerfile 专属 ignore 仅供 CI 使用：包含自动化测试，继续排除
                // 手工脚本、开发环境和其他生产无关文件。
                writeFile file: 'Dockerfile.ci.dockerignore', text: """.git
.agents
.codex
.cursor
.pytest_cache
.vscode
.codegraph
backend/.venv
backend/.pytest_cache
backend/**/__pycache__
backend/**/*.pyc
backend/tests/_tmp_reports
backend/app/test
backend/scripts
frontend/node_modules
frontend/.next
frontend/dist
frontend/build
data/
docs/
scripts/
.pytest-tmp
pytest-tmp
.env
*.log
"""
                sh 'docker build -t "$CI_IMAGE" -f Dockerfile.ci .'
                sh 'docker run --rm "$CI_IMAGE"'
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 构建：生成生产 Docker 镜像
        // ──────────────────────────────────────────────────────────────
        stage('Build') {
            when {
                expression { return !params.REFRESH_ONLY }
            }
            steps {
                sh '''set -eu
if ! docker image inspect "$GEO_PLAYWRIGHT_BASE_IMAGE" >/dev/null 2>&1; then
    echo "ERROR: missing local Playwright base image: $GEO_PLAYWRIGHT_BASE_IMAGE"
    exit 1
fi
docker build \
    --build-arg GEO_PLAYWRIGHT_BASE_IMAGE="$GEO_PLAYWRIGHT_BASE_IMAGE" \
    -t "$IMAGE_NAME:$SELECTED_TAG" \
    .
'''
            }
        }
        // ──────────────────────────────────────────────────────────────
        // 代理镜像：构建最小 geo-smokescreen 镜像并执行供应链门禁
        // -----------------------------------------------------------------
        // ops/link-check-proxy/scripts/build.sh 固定顺序（设计 Task 9）：
        //   lock 校验 → pull + digest 验证 → 确定性 Go race/vet（含 cmd 本地安全用例，
        //   排除会直连第三方公网的 live probe）→ govulncheck
        //   （JSON 流门禁，0 affecting）→ 多阶段构建（digest-only FROM，
        //   -mod=vendor / CGO_ENABLED=0）→ 镜像契约检查（USER 65532，
        //   仅二进制 + CA 证书，无 shell/Go/git/源码/testdata）→ syft SBOM
        //   → trivy 漏洞门禁（0 HIGH/CRITICAL）→ 运行时验证（--version、
        //   healthcheck 非零、导出 fs 检查）→ 输出不可变
        //   LINK_CHECK_PROXY_IMAGE digest。
        // docker build 输出不可复现（每次注入构建身份/时间戳），digest 稳定靠
        // build.sh 的同 fork_rev 镜像复用实现：fork/锁引用未变且本机持同
        // fork_rev 镜像时跳过 docker build（build_mode=reused），否则 cold。
        // 任何门禁失败都会中止流水线，阻止 Deploy；构建产物（测试报告、
        // SBOM、漏洞扫描 JSON、digest）归档供审计。
        // 前置依赖：Ubuntu Jenkins Agent 已安装 bash、docker、git、tar 与 jq。
        // Go / govulncheck / Syft / Trivy 均在 lock 文件指定的容器中执行；若 Docker
        // daemon 配置了 HTTP(S) 代理，build.sh 仅将其传入需要联网的 govulncheck / Trivy
        // 容器（loopback 代理自动使用 host network），现有 restartServices 已包含
        // worker-work-link-check，此处不重复。
        // ──────────────────────────────────────────────────────────────
        stage('Link Check Proxy Image') {
            when {
                expression { return !params.REFRESH_ONLY }
            }
            steps {
                sh '''set -eu
cd ops/link-check-proxy
bash scripts/build.sh
'''
            }
            post {
                always {
                    archiveArtifacts artifacts: 'ops/link-check-proxy/artifacts/**', allowEmptyArchive: true
                }
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 部署：本机 docker compose 滚动更新
        // -----------------------------------------------------------------
        // 严格遵循 README「构建 → 停后台 → 迁移 → 起后台 → 切 API」固定顺序。
        // export 让 APP_IMAGE_TAG 对整条命令链生效（shell 的 VAR=value cmd
        // 只作用于首条），保证跑迁移的临时容器与所有服务都用 Build 阶段的镜像。
        // --no-build：镜像缺失即明确失败，禁止 compose 自行重新构建覆盖。
        // ──────────────────────────────────────────────────────────────
        stage('Deploy') {
            when {
                expression { return !params.REFRESH_ONLY }
            }
            steps {
                script {
                    // 代理容器不随 stop 列表停止（避免中断链接检查）；up 单独执行，
                    // 镜像 digest 未变化时 compose 视为 no-op，不重建不中断。
                    def restartServices = [
                        'worker-collection',
                        'worker-work-tracking',
                        'worker-work-link-check',
                        'worker-analysis',
                        'worker-report',
                        'worker-analytics-cache',
                        'worker-geo-generate',
                        'worker-skeleton-task',
                        'worker-maintenance',
                        'state-exporter',
                        'scheduler',
                    ]
                    env.RESTART_BACKGROUND_SERVICES = restartServices.join(' ')
                    echo "本次将重启后台服务：${env.RESTART_BACKGROUND_SERVICES}"
                }
                sh '''#!/bin/bash
# 本块使用 bash-only 语法（[[ ... ]]）；Jenkins sh 默认 /bin/sh（Ubuntu 为
# dash）会把 [[ 当外部命令，if 条件里的门禁被静默跳过、含 ! 的条件恒为真。
# 块首 shebang 使 Jenkins 以 bash 执行（prod 远端块经 ssh bash -s 无此问题）。
set -e
cd "$DEPLOY_PATH"
echo "同步部署目录代码：origin/test -> $DEPLOY_PATH"
git rev-parse --is-inside-work-tree >/dev/null
git fetch --prune origin test
# 审核 P1：显式拉取所选 Tag（覆盖部署目录 Tag 缺失/陈旧/被移动），以远端
# Tag 提交为准做三路同源比较
git fetch --no-tags origin "refs/tags/${SELECTED_TAG}:refs/tags/${SELECTED_TAG}"
git checkout -B test origin/test
git reset --hard origin/test

# 版本一致性门禁（审核 P1）：镜像在 Checkout 阶段按所选 Tag 检出并记录
# BUILD_COMMIT，此处要求远端 Tag 提交、origin/test 与构建提交三者一致——
# 任一不一致（误选旧 Tag、origin/test 前进、Tag 被移动）都会造成镜像代码与
# Compose/代码漂移，直接失败并提示选择与 origin/test 最新提交对应的 Tag。
TAG_COMMIT="$(git rev-parse "${SELECTED_TAG}^{commit}")"
HEAD_COMMIT="$(git rev-parse HEAD)"
if [[ -z "${BUILD_COMMIT:-}" || "$HEAD_COMMIT" != "$TAG_COMMIT" || "$HEAD_COMMIT" != "$BUILD_COMMIT" ]]; then
    echo "ERROR: 远端 Tag ${SELECTED_TAG}（${TAG_COMMIT}）、origin/test（${HEAD_COMMIT}）与构建提交（${BUILD_COMMIT:-<未记录>}）不一致；镜像与部署代码须同源，请选择与 origin/test 最新提交对应的 Tag"
    exit 1
fi
echo "部署代码已与构建提交对齐：${SELECTED_TAG} = ${BUILD_COMMIT}"

# 把本次构建产出的代理镜像不可变 digest 写入部署目录 .env（.env 不进 git，
# 由本流水线维护 LINK_CHECK_PROXY_IMAGE 行；docker-compose.yml 的
# image: ${LINK_CHECK_PROXY_IMAGE:?...} 缺失即 fail-fast）。
DIGEST_FILE="$WORKSPACE/ops/link-check-proxy/artifacts/link-check-proxy-image.digest"
if [[ ! -f "$DIGEST_FILE" ]]; then
    echo "ERROR: 代理镜像 digest 产物缺失：$DIGEST_FILE（Link Check Proxy Image 阶段未通过或产物未生成）"
    exit 1
fi
DIGEST_LINE="$(grep '^LINK_CHECK_PROXY_IMAGE=' "$DIGEST_FILE" | tail -n 1)"
if [[ "$DIGEST_LINE" != LINK_CHECK_PROXY_IMAGE=sha256:[a-f0-9][a-f0-9]* ]]; then
    echo "ERROR: digest 产物格式非法：$DIGEST_LINE"
    exit 1
fi
if grep -q '^LINK_CHECK_PROXY_IMAGE=' .env; then
    sed -i "s|^LINK_CHECK_PROXY_IMAGE=.*|$DIGEST_LINE|" .env
else
    echo "$DIGEST_LINE" >> .env
fi
echo "代理镜像 digest 已写入 .env：${DIGEST_LINE#*=}"

# 代理与专用 Worker 的 deadline 密钥文件必须已配置且存在（compose secret 挂载
# 要求；缺失时容器启动失败，提前给出清晰错误）。
if ! grep -q '^LINK_CHECK_DEADLINE_KEYS_FILE=' .env; then
    echo "ERROR: .env 缺少 LINK_CHECK_DEADLINE_KEYS_FILE（deadline 签名密钥文件路径），代理与专用 Worker 无法启动"
    exit 1
fi
KEYS_FILE="$(sed -n 's/^LINK_CHECK_DEADLINE_KEYS_FILE=//p' .env | tail -n 1 | tr -d '"')"
if [[ -z "$KEYS_FILE" || ! -f "$KEYS_FILE" ]]; then
    echo "ERROR: deadline 密钥文件不存在或不可读：${KEYS_FILE:-<empty>}（LINK_CHECK_DEADLINE_KEYS_FILE）"
    exit 1
fi

export APP_IMAGE_TAG="$SELECTED_TAG"
docker compose config --quiet

# bootstrap-only（设计 §7.1 / 首次部署阶段 1）：只启动 link-check-proxy 完成
# 网络与端点创建；不重启其他服务、不启动专用 Worker、不执行应用启用，也
# 不执行防火墙门禁（此时防火墙尚未安装）。root 安装防火墙并确认就绪契约
# 后，用 LINK_CHECK_BOOTSTRAP_ONLY=false 重跑正常部署。
if [[ "$LINK_CHECK_BOOTSTRAP_ONLY" == "true" ]]; then
    docker compose up -d --no-build link-check-proxy
    docker compose ps link-check-proxy
    echo "Proxy-only bootstrap 完成；请由 root 安装防火墙后重跑正常部署"
    exit 0
fi

# 防火墙实时复核门禁（设计 §14 / 安全不变量 3，无 sudo；必须在停止任何后台
# 服务之前）：1) egress 单元 active；2) systemctl start
# link-check-firewall-reverify.service —— 经 polkit 白名单（仓库分发的
# 50-link-check-firewall-gate.rules）触发 root 原子执行「清 marker → 实时检查
# 实际内核规则 → 通过才重签」；规则在 marker 签发后漂移时单元失败、旧 marker
# 被撤销，杜绝「marker 仍有效但实际未隔离」；3) .env 的 backend 与就绪契约
# 一致；4) check-ready 返回 0。任一失败即拒绝启动 worker-work-link-check，
# 且不触碰其他服务。
FIREWALL_BACKEND="$(sed -n 's/^LINK_CHECK_FIREWALL_BACKEND=//p' .env | tail -n 1 | tr -d '"')"
case "$FIREWALL_BACKEND" in
  iptables|nftables) ;;
  *) echo "ERROR: LINK_CHECK_FIREWALL_BACKEND 非法或缺失（.env 必须与就绪契约 backend 一致）"; exit 1 ;;
esac
systemctl is-active --quiet link-check-egress.service || {
  echo "ERROR: link-check-egress.service 未 active，拒绝启动专用 Worker（请先由 root 安装并启用防火墙）"
  exit 1
}
systemctl start link-check-firewall-reverify.service || {
  echo "ERROR: 防火墙实时复核失败（专用规则漂移/缺失、复核单元未安装，或部署账号未获 polkit 白名单授权——Interactive authentication required），拒绝启动专用 Worker（请由 root 检查 iptables.sh check / polkit 配置后重试）"
  exit 1
}
LINK_CHECK_FIREWALL_BACKEND="$FIREWALL_BACKEND" /usr/local/sbin/iptables.sh check-ready

check_no_running_geo_tasks() {
    docker compose run --rm -T api python - <<'CHECK_RUNNING_GEO_TASKS'
import os
import sys

from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"])
checks = [
    ("采集 Run", "SELECT COUNT(*) FROM geo_monitor_run WHERE collection_status = 'running' and is_deleted = false"),
    ("分析 Run", "SELECT COUNT(*) FROM geo_monitor_run WHERE analysis_status = 'running' and is_deleted = false"),
    ("报告 Run", "SELECT COUNT(*) FROM geo_monitor_run WHERE report_status = 'running' and is_deleted = false"),
]

with engine.connect() as connection:
    running = [(name, connection.execute(text(sql)).scalar_one()) for name, sql in checks]

blocked = [(name, count) for name, count in running if count]
if blocked:
    print("ERROR: 检测到正在跑的采集/分析/报告任务，拒绝重启 worker/scheduler。")
    for name, count in blocked:
        print(f"- {name}: {count}")
    print("请等待任务结束后重新触发 Jenkins 构建，或取消后台服务重启选项。")
    sys.exit(1)

print("未检测到正在跑的采集/分析/报告任务，可以重启后台服务。")
CHECK_RUNNING_GEO_TASKS
}

check_no_running_geo_tasks
docker compose stop $RESTART_BACKGROUND_SERVICES
docker compose run --rm api python -m alembic -c backend/alembic.ini upgrade head
# 先拉取代理（digest 变化才重建，未变化 no-op 不中断），再启动后台服务；
# worker-work-link-check 的 depends_on: link-check-proxy: service_healthy
# 保证代理健康后才启动专用 Worker。
docker compose up -d --no-build link-check-proxy
docker compose up -d --no-build $RESTART_BACKGROUND_SERVICES
docker compose up -d --no-build api
docker compose ps
'''
            }
        }
    }

    post {
        success {
            script {
                if (params.REFRESH_ONLY) {
                    echo '✅ Jenkins 参数配置刷新完成'
                } else {
                    echo "✅ 部署完成：${env.IMAGE_NAME}:${env.SELECTED_TAG}（本机 ${env.DEPLOY_PATH}）"
                    notifyDingTalk('SUCCESS', 'GEO 后端测试环境打包成功')
                }
            }
        }
        failure {
            echo "❌ 流水线失败，版本：${env.SELECTED_TAG ?: '未确定'}"
            script {
                notifyDingTalk('FAILURE', 'GEO 后端测试环境打包失败')
            }
        }
        always {
            script {
                if (!params.REFRESH_ONLY && params.RUN_TESTS) {
                    // 清理 CI 测试镜像与临时 Dockerfile，避免占用空间
                    sh 'docker rmi "$CI_IMAGE" 2>/dev/null || true'
                    sh 'rm -f Dockerfile.ci Dockerfile.ci.dockerignore'
                }
            }
        }
    }
}

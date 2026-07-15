// =============================================================================
// GEO-Platform Jenkinsfile（Poll SCM + Git Tag 选择 · 构建并本地部署）
// -----------------------------------------------------------------------------
// 场景：Jenkins 安装在 Ubuntu 系统上，用户通过 UI 选择 Git Tag 后，
//       拉取对应版本代码、构建 Docker 镜像，并在本机用 docker compose 部署。
//
// 构建流程：
//   刷新模式：仅刷新 Jenkins 参数配置
//   正常模式：pollSCM（每5分钟检测） → 用户选择 Tag → 检出代码 → 测试 → 构建 → 本机部署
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
// 触发时机：
//   - pollSCM 每 5 分钟检测远程仓库更新（含新 tag 对应的分支提交）
//   - Tag 子任务直接构建当前 SCM Tag，不重复检出
//   - 独立参数化任务通过「Build with Parameters」选择 Tag 后构建
// =============================================================================

pipeline {
    agent any

    triggers {
        // 每 5 分钟轮询 SCM；Jenkins 任务需勾选 Poll SCM 才生效
        pollSCM('H/5 * * * *')
    }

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
            description: '独立参数化任务请选择要构建的 Git Tag；Tag 子任务使用当前 SCM Tag。',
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
            description: '是否运行后端监测域回归测试；临时默认关闭。'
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
                // skipDefaultCheckout(true) 后，正常构建需显式检出触发本次任务的 SCM。
                checkout scm
                script {
                    // Tag 子任务优先使用 Jenkins Branch API 提供的当前 SCM Tag。
                    // 部分 Jenkins 版本只暴露 BRANCH_NAME，因此需确认它确实是 Tag。
                    def tag = env.TAG_NAME?.trim()
                    def tagSource = tag ? 'TAG_NAME' : null
                    def branchName = env.BRANCH_NAME?.trim()

                    if (!tag && branchName) {
                        def branchIsTag = withEnv(["TAG_CANDIDATE=${branchName}"]) {
                            sh(
                                script: 'git show-ref --verify --quiet "refs/tags/$TAG_CANDIDATE"',
                                returnStatus: true
                            ) == 0
                        }
                        if (branchIsTag) {
                            tag = branchName
                            tagSource = 'BRANCH_NAME'
                        }
                    }

                    // 独立参数化任务没有 SCM Tag 环境变量，才使用 Git Parameter。
                    def checkoutRequired = false
                    if (!tag) {
                        tag = params.TAG?.trim()
                        tagSource = tag ? '构建参数 TAG' : null
                        checkoutRequired = tag ? true : false
                    }

                    if (!tag) {
                        error '''无法确定要构建的 Git Tag。
请从 Jenkins Tag 子任务触发构建，或者在参数化任务中选择 TAG 后重试。'''
                    }

                    env.SELECTED_TAG = tag
                    echo "构建版本 Tag：${env.SELECTED_TAG}（来源：${tagSource}）"

                    if (checkoutRequired) {
                        checkout([
                            $class: 'GitSCM',
                            branches: [[name: "refs/tags/${env.SELECTED_TAG}"]],
                            userRemoteConfigs: scm.userRemoteConfigs,
                            extensions: [[$class: 'CleanCheckout']]
                        ])
                    } else {
                        echo "当前 SCM 已检出 Tag ${env.SELECTED_TAG}，跳过重复 Checkout"
                    }
                }
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 测试：构建 CI 镜像运行后端监测域回归测试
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
CMD ["python", "-m", "pytest", "-q", "tests/geo_monitoring"]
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
                sh '''set -e
cd "$DEPLOY_PATH"
export APP_IMAGE_TAG="$SELECTED_TAG"
docker compose config --quiet
docker compose stop worker-collection worker-analysis worker-report scheduler
docker compose run --rm api python -m alembic -c backend/alembic.ini upgrade head
docker compose up -d --no-build worker-collection worker-analysis worker-report scheduler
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
                }
            }
        }
        failure {
            echo "❌ 流水线失败，版本：${env.SELECTED_TAG ?: '未确定'}"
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

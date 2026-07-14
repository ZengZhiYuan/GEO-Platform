// =============================================================================
// GEO-Platform Jenkinsfile（Poll SCM + Git Tag 选择 · 构建并本地部署）
// -----------------------------------------------------------------------------
// 场景：Jenkins 安装在 Ubuntu 系统上，用户通过 UI 选择 Git Tag 后，
//       拉取对应版本代码、构建 Docker 镜像，并在本机用 docker compose 部署。
//
// 构建流程：
//   pollSCM（每5分钟检测） → 用户选择 Tag → 检出代码 → 测试 → 构建 → 本机部署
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
//   - 用户在 Jenkins 任务页面点「Build with Parameters」手动选择 Tag 后构建
//   - pollSCM 自动触发时 TAG 为空，将自动使用全仓库最新 tag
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
    }

    environment {
        // 与 docker-compose.yml 的镜像名保持一致
        IMAGE_NAME = 'geo-platform-backend'
        // CI 测试镜像临时名
        CI_IMAGE   = 'geo-platform-ci-test'
        // 本机持久部署目录（含 docker-compose.yml 与 .env）
        DEPLOY_PATH = '/home/admin/project/GEO-Platform'
    }

    parameters {
        // ─── Git Tag 动态下拉列表 ──────────────────────────────────────
        // 依赖插件：Git Parameter Plugin
        // 列出仓库所有 tag，按语义版本降序排列（v2.0.0 > v1.0.0），支持输入过滤
        gitParameter(
            name: 'TAG',
            type: 'PT_TAG',
            defaultValue: '',
            description: '选择要构建的 Git Tag。留空则自动使用全仓库最新 tag。',
            sortMode: 'DESCENDING_SMART',
            quickFilterEnabled: true,
            tagFilter: '*',
            selectedValue: 'NONE',
            useRepository: 'default'
        )
    }

    stages {

        // ──────────────────────────────────────────────────────────────
        // 检出：根据选择的 Tag 拉取对应版本代码
        // ──────────────────────────────────────────────────────────────
        stage('Checkout') {
            steps {
                script {
                    // 先拉取所有远程 tag，确保后续查询基于最新远端状态
                    sh 'git fetch --tags --force'

                    // TAG 为空时（pollSCM 自动触发）：取全仓库语义版本最新的 tag
                    def tag = params.TAG ?: sh(
                        script: 'git tag --sort=-version:refname | head -1',
                        returnStdout: true
                    ).trim()

                    if (!tag) {
                        error '''仓库中未找到任何 Git Tag。
请先打 Tag（如 git tag v1.0.0）并推送 git push --tags，
或者在构建参数中选择一个 Tag 后重试。'''
                    }

                    env.SELECTED_TAG = tag
                    echo "构建版本 Tag：${env.SELECTED_TAG}"

                    // 按 Tag 检出对应代码
                    checkout([
                        $class: 'GitSCM',
                        branches: [[name: "refs/tags/${env.SELECTED_TAG}"]],
                        userRemoteConfigs: scm.userRemoteConfigs,
                        extensions: [[$class: 'CleanCheckout']]
                    ])
                }
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 测试：构建 CI 镜像运行后端监测域回归测试
        // ──────────────────────────────────────────────────────────────
        stage('Test') {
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
                sh 'docker build -t "$CI_IMAGE" -f Dockerfile.ci .'
                sh 'docker run --rm "$CI_IMAGE"'
            }
        }

        // ──────────────────────────────────────────────────────────────
        // 构建：生成生产 Docker 镜像
        // ──────────────────────────────────────────────────────────────
        stage('Build') {
            steps {
                sh 'docker build -t "$IMAGE_NAME:$SELECTED_TAG" .'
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
            echo "✅ 部署完成：${env.IMAGE_NAME}:${env.SELECTED_TAG}（本机 ${env.DEPLOY_PATH}）"
        }
        failure {
            echo "❌ 流水线失败，版本：${env.SELECTED_TAG ?: '未确定'}"
        }
        always {
            // 清理 CI 测试镜像与临时 Dockerfile，避免占用空间
            sh 'docker rmi "$CI_IMAGE" 2>/dev/null || true'
            sh 'rm -f Dockerfile.ci'
        }
    }
}

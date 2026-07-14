// =============================================================================
// GEO-Platform Jenkinsfile（Poll SCM 触发 · 同机构建部署）
// -----------------------------------------------------------------------------
// 场景：Jenkins 运行在服务器 A 的 Docker 容器中，构建 FastAPI 镜像后，
//       在同一台服务器 A 上用 docker compose 部署运行。
//
// 关键前提（需在服务器 A / Jenkins 容器侧满足，Jenkinsfile 无法替代）：
//   1. Jenkins 容器共享宿主机 docker socket：
//        docker run ... -v /var/run/docker.sock:/var/run/docker.sock ...
//      这样容器内的 docker / docker compose 实际操作的是宿主机 A 的 Docker，
//      构建出的镜像直接落在宿主机，compose up 可直接复用，无需外部镜像仓库。
//   2. Jenkins 容器内已安装 docker CLI 与 compose 插件（docker compose 可用）。
//   3. 部署目录（DEPLOY_PATH，任务参数默认 /opt/geo-platform，可在 Jenkins 界面改）
//      需存在 .env（DATABASE_URL、REDIS_URL 等）与 docker-compose.yml；.env 不进 git，
//      需在服务器 A 单独维护。该目录还须挂载进 Jenkins 容器（如
//      -v /home/geo-platform:/opt/geo-platform，宿主机与容器路径可不同），
//      DEPLOY_PATH 填「容器内路径」，否则 Jenkins 容器内读不到 .env / compose 文件。
//   4. 发布版本由 git tag 决定：仓库无 tag 时流水线直接失败（不留假路径）。
//
// 触发：每 5 分钟 pollSCM 检查远程分支变化。注意 pollSCM 轮询的是「分支提交」，
//       打新 tag 后需伴随分支提交一起推送，否则不会因单纯新增 tag 而触发。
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
        IMAGE_NAME  = 'geo-platform-backend'
        // CI 测试镜像临时名
        CI_IMAGE    = 'geo-platform-ci-test'
    }

    parameters {
        // 服务器 A 上的持久部署目录。pollSCM 自动触发用此默认值；
        // 手动「Build with Parameters」时可在界面修改。
        string(
            name: 'DEPLOY_PATH',
            defaultValue: '/opt/geo-platform',
            description: '持久部署目录（填容器内路径），需含 .env 与 docker-compose.yml；该目录要挂载进 Jenkins 容器（宿主机/容器路径可不同）。'
        )
    }

    stages {

        stage('Checkout') {
            steps {
                checkout scm
                // 显式拉取 tag，保证 git describe 能解析到版本号
                sh 'git fetch --tags --force'
            }
        }

        stage('Resolve Tag') {
            steps {
                script {
                    // 取当前代码最近的 git tag 作为镜像版本号
                    env.IMAGE_TAG = sh(
                        script: 'git describe --tags --abbrev=0 2>/dev/null',
                        returnStdout: true
                    ).trim()
                    if (!env.IMAGE_TAG) {
                        error '仓库未找到任何 git tag，无法确定构建版本。请先打 tag（如 git tag v1.0.0）并推送。'
                    }
                    echo "构建版本（镜像 tag）：${env.IMAGE_TAG}"
                }
            }
        }

        stage('Test') {
            steps {
                // 用独立 CI 镜像跑后端监测域回归：
                //   - 不依赖 Jenkins 容器本机是否装了 python / uv；
                //   - 规避 Jenkins-in-Docker 共享 socket 下的卷挂载路径坑（build context 打包发送）；
                //   - pytest 默认 SQLite + Stub broker + mock，无需外部 PostgreSQL / Redis。
                // 若 reports 子目录测试依赖 chromium，需在此追加 playwright install 或调整范围。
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

        stage('Build') {
            steps {
                // 通过共享 socket，镜像构建在宿主机 A 上，部署阶段直接复用
                sh 'docker build -t "$IMAGE_NAME:$IMAGE_TAG" .'
            }
        }

        stage('Deploy') {
            steps {
                // 同机部署：严格遵循 README「构建 → 停后台 → 迁移 → 起后台 → 切 API」固定发布顺序。
                // export 让 APP_IMAGE_TAG 对整条命令链生效（shell 的 VAR=value cmd 只作用于首条），
                // 保证跑迁移的临时容器与所有服务都用 Build 阶段的 $IMAGE_TAG 镜像。
                // --no-build：镜像缺失即明确失败，禁止 compose 自行重新构建覆盖。
                sh '''cd "$DEPLOY_PATH"
export APP_IMAGE_TAG="$IMAGE_TAG"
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
            echo "✅ 部署完成：${env.IMAGE_NAME}:${env.IMAGE_TAG}（服务器 A）"
        }
        failure {
            echo "❌ 流水线失败，构建版本：${env.IMAGE_TAG ?: '未确定'}"
        }
        always {
            // 清理 CI 测试镜像与临时 Dockerfile，避免占用空间
            sh 'docker rmi "$CI_IMAGE" 2>/dev/null || true'
            sh 'rm -f Dockerfile.ci'
        }
    }
}

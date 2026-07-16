# Playwright 本地基础镜像运维手册

## 适用范围

本手册适用于没有内部镜像仓库、业务镜像由持久 Docker 构建节点生成的环境。基础镜像只服务于镜像构建，不是应用运行配置；`Jenkinsfile.prod` 的生产机只需加载最终 `geo-platform-backend:<tag>` 业务镜像。

当前固定版本：

```text
Playwright: 1.61.0
Chromium Headless Shell: 149.0.7827.55 / v1228
基础镜像: geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1
平台: linux/amd64
```

服务器冷构建实测总耗时为 `53m32s`，其中 Playwright CDN 下载单步耗时 `2979.1s`。基础镜像的目标是让该下载只发生在首次构建或 Playwright 升级时。

## 首次构建

确认构建节点使用持久的本地 Docker Engine：

```bash
uname -m
docker version
docker buildx ls
```

在仓库根目录执行：

```bash
export GEO_PLAYWRIGHT_BASE_IMAGE=geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1

docker build \
  --file backend/docker/Dockerfile.playwright-base \
  --build-arg PLAYWRIGHT_VERSION=1.61.0 \
  --build-arg APT_MIRROR=https://mirrors.aliyun.com/debian \
  --build-arg APT_SECURITY_MIRROR=https://mirrors.aliyun.com/debian-security \
  --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple \
  --build-arg PIP_TRUSTED_HOST=mirrors.aliyun.com \
  --tag "$GEO_PLAYWRIGHT_BASE_IMAGE" \
  backend/docker
```

基础镜像 Dockerfile 不复制仓库文件，因此使用 `backend/docker` 小上下文。首次构建仍需访问 Playwright CDN；不得把真实代理凭证写入 Dockerfile、`.env.example` 或构建日志。

## 基础镜像验证

验证镜像标签和 Playwright 版本：

```bash
docker image inspect "$GEO_PLAYWRIGHT_BASE_IMAGE" >/dev/null

docker run --rm \
  --entrypoint python \
  "$GEO_PLAYWRIGHT_BASE_IMAGE" \
  -c "import importlib.metadata as m; assert m.version('playwright') == '1.61.0'; print(m.version('playwright'))"
```

以运行用户启动 Headless Shell：

```bash
docker run --rm \
  --user appuser \
  --entrypoint python \
  "$GEO_PLAYWRIGHT_BASE_IMAGE" \
  -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--disable-crash-reporter']); print(b.version); b.close(); p.stop()"
```

验证中文字体：

```bash
docker run --rm \
  --entrypoint sh \
  "$GEO_PLAYWRIGHT_BASE_IMAGE" \
  -c "fc-list :lang=zh | head"
```

任何一步失败都必须停止，不得继续构建或部署业务镜像。

## 仓库外备份

镜像归档不得保存到仓库目录或其子目录，否则会扩大 `docker build .` 上下文。

```bash
export BASE_BACKUP_DIR=/home/admin/image-backups/geo-platform
export BASE_ARCHIVE=geo-platform-playwright-base-py3.11-pw1.61.0-bookworm-r1.tar.gz

mkdir -p "$BASE_BACKUP_DIR"
docker save "$GEO_PLAYWRIGHT_BASE_IMAGE" \
  | gzip \
  > "$BASE_BACKUP_DIR/$BASE_ARCHIVE"

cd "$BASE_BACKUP_DIR"
sha256sum "$BASE_ARCHIVE" > "$BASE_ARCHIVE.sha256"
sha256sum --check "$BASE_ARCHIVE.sha256"
```

归档和校验文件应再复制到另一块磁盘或备份服务器。只保存在同一 Docker 主机不能覆盖磁盘损坏风险。

## 日常业务构建

手工构建：

```bash
export GEO_PLAYWRIGHT_BASE_IMAGE=geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1
export APP_IMAGE_TAG=<release-tag>

docker image inspect "$GEO_PLAYWRIGHT_BASE_IMAGE" >/dev/null
docker compose config --quiet
docker compose build api
```

API、三个 worker 和 scheduler 使用同一个 `geo-platform-backend:${APP_IMAGE_TAG}`，只构建 `api` 即可。构建日志不应再出现：

```text
cdn.playwright.dev
Downloading Chrome Headless Shell
playwright install chromium-headless-shell
```

两条 Jenkins 流水线都会在 Build 阶段检查基础镜像并显式传入 `GEO_PLAYWRIGHT_BASE_IMAGE`。缺少镜像时流水线失败，不会自动构建基础镜像。

在当前 Docker 29.5.3 / BuildKit 0.30.0 服务器上，本地 tag 的 `FROM` 元数据解析实测约需 `175-176` 秒；随后业务层可正常使用本地镜像。首次业务候选镜像构建耗时 `3m53s`，完全缓存后的重复构建耗时 `2m57s`，均未访问 Playwright CDN。不要把 `GEO_PLAYWRIGHT_BASE_IMAGE` 改成裸 `sha256:<image-id>`：该 BuildKit 会把它解释为远端仓库名，而不是本地镜像 ID。

## 业务镜像验证

```bash
export APP_IMAGE=geo-platform-backend:${APP_IMAGE_TAG}

docker run --rm \
  --entrypoint python \
  "$APP_IMAGE" \
  -c "from app.geo_monitoring.reports.html_to_pdf import render_pdf_from_html; data=render_pdf_from_html('<html><body><h1>GEO 中文报告测试</h1></body></html>', timeout_ms=30000); assert data.startswith(b'%PDF'); print('pdf_bytes=', len(data))"
```

自动化真实浏览器 smoke 必须为 `PASSED`，`SKIPPED` 表示浏览器不可用，不能作为验收通过。

## 基础镜像恢复

```bash
cd /home/admin/image-backups/geo-platform
sha256sum --check geo-platform-playwright-base-py3.11-pw1.61.0-bookworm-r1.tar.gz.sha256
gzip -dc geo-platform-playwright-base-py3.11-pw1.61.0-bookworm-r1.tar.gz | docker load
docker image inspect geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1 >/dev/null
```

必须使用 `docker save/load`，不得使用 `docker export/import`。

## Playwright 升级

升级时创建新 tag，不覆盖旧基础镜像：

1. 更新 `backend/requirements.txt` 的精确 Playwright 版本。
2. 更新 `backend/docker/Dockerfile.playwright-base` 的 `PLAYWRIGHT_VERSION`。
3. 更新根 Dockerfile、Compose、Jenkins 和 `.env.example` 中的基础镜像 tag。
4. 使用新修订号构建基础镜像，例如 `py3.11-pw1.62.0-bookworm-r1`。
5. 完整执行基础镜像、中文 PDF 和业务镜像 smoke。
6. 生成新归档和 SHA-256；保留上一版基础镜像和业务镜像用于回滚。

## 清理限制

可以查看空间：

```bash
docker system df
docker image ls geo-platform-playwright-base
```

不得自动执行：

```text
docker image prune -a
docker system prune -a
```

上述命令可能删除未被容器引用但仍被后续构建依赖的本地基础镜像。执行任何清理前必须先验证仓库外备份及 SHA-256。

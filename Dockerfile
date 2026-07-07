FROM python:3.11-slim

ARG APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian
ARG APT_SECURITY_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian-security
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

# Chromium/crashpad 在容器内需要可写的 HOME 与 XDG 缓存/配置目录，否则启动期报
# chrome_crashpad_handler: --database is required / signal=SIGTRAP
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    REPORT_STORAGE_DIR=/app/backend/data/reports \
    TZ=Asia/Shanghai \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=100 \
    PIP_RETRIES=5 \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    REPORT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium \
    HOME=/home/appuser \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_CONFIG_HOME=/tmp/.config

WORKDIR /app

RUN set -eux; \
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i \
            -e "s|http://deb.debian.org/debian-security|${APT_SECURITY_MIRROR}|g" \
            -e "s|http://deb.debian.org/debian|${APT_MIRROR}|g" \
            /etc/apt/sources.list.d/debian.sources; \
    elif [ -f /etc/apt/sources.list ]; then \
        sed -i \
            -e "s|http://deb.debian.org/debian-security|${APT_SECURITY_MIRROR}|g" \
            -e "s|http://deb.debian.org/debian|${APT_MIRROR}|g" \
            /etc/apt/sources.list; \
    fi; \
    apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone

# 报告 HTML->PDF 主路径：安装 Chromium 与中文字体；运行期不联网下载浏览器
# 若目标镜像源无 chromium 包，可改用 chromium-browser 或通过 REPORT_CHROMIUM_EXECUTABLE_PATH 指定宿主浏览器
# fonts-wqy-microhei 提供 TrueType 轮廓的 /usr/share/fonts/truetype/wqy/wqy-microhei.ttc，
# ReportLab 的 TTFont 能正确注册；避免只装 fonts-noto-cjk（PostScript 轮廓 TTC）时 fallback 无可用 TTF 字体。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       chromium \
       fonts-noto-cjk \
       fonts-noto-color-emoji \
       fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

# appuser 主目录设为 /home/appuser；同时预建 Chromium 可写运行目录（HOME、XDG 缓存/配置），
# 避免 chrome_crashpad_handler 缺少 --database / 可写目录导致启动崩溃。
RUN groupadd --system appuser \
    && useradd --system --gid appuser --home-dir /home/appuser appuser \
    && mkdir -p /home/appuser /tmp/.cache /tmp/.config \
    && chown -R appuser:appuser /home/appuser /tmp/.cache /tmp/.config

COPY backend/requirements.txt backend/requirements.txt
RUN python -m pip install --upgrade pip setuptools wheel \
    && python -m pip install --prefer-binary -r backend/requirements.txt

# Respect .dockerignore: excludes backend/tests, backend/scripts, backend/app/test, data/, etc.
COPY backend backend
RUN mkdir -p /app/backend/data/reports \
    && chown -R appuser:appuser /app/backend/data

USER appuser
EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

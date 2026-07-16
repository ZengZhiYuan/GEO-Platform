# syntax=docker/dockerfile:1.7

ARG GEO_PLAYWRIGHT_BASE_IMAGE=geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1
FROM ${GEO_PLAYWRIGHT_BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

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
    HOME=/home/appuser \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_CONFIG_HOME=/tmp/.config \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

COPY backend/requirements.txt backend/requirements.txt
RUN python -m pip install --prefer-binary -r backend/requirements.txt

# Respect .dockerignore: excludes backend/tests, backend/scripts, backend/app/test, data/, etc.
COPY backend backend
RUN mkdir -p /app/backend/data/reports \
    && chown -R appuser:appuser /app/backend/data

# 容器入口：镜像以 root 启动，由 entrypoint 修复运行时挂载卷（REPORT_STORAGE_DIR）属主后，
# 再用 gosu 降权到 appuser 运行原 CMD。运行时 named volume / bind mount 会覆盖构建期 chown，
# 若仍以 appuser 启动则 write_report_file() 写临时文件会 PermissionError。backend/docker 未被
# .dockerignore 排除，可安全 COPY 进镜像。
COPY backend/docker/entrypoint.sh /usr/local/bin/geo-entrypoint.sh
# Windows checkout 可能带入 CRLF（容器内 /bin/sh 无法执行 \r），剥离后再授权可执行
RUN sed -i 's/\r$//' /usr/local/bin/geo-entrypoint.sh \
    && chmod +x /usr/local/bin/geo-entrypoint.sh

# 不设 USER appuser：镜像以 root 启动交由 entrypoint 降权，以便修复挂载卷权限后再运行应用
ENTRYPOINT ["/usr/local/bin/geo-entrypoint.sh"]
EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

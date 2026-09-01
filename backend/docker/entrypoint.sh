#!/bin/sh
# GEO-Platform 容器入口：报告直接上传 OSS；root 启动时先修复本地写盘目录属主，
# 再降权运行应用进程。
set -eu

APP_USER="${APP_USER:-appuser}"

if [ "$(id -u)" = "0" ]; then
    if ! getent passwd "$APP_USER" >/dev/null 2>&1; then
        echo "[entrypoint] APP_USER '$APP_USER' 不存在于 /etc/passwd，无法降权运行" >&2
        exit 1
    fi

    # named volume 首次挂载初始归 root；应用以 APP_USER 降权运行，
    # 必须在此处创建并修复属主，否则 agent 运行轨迹无法写盘
    mkdir -p /app/logs/geo-generate/article_agent_trace
    chown -R "$APP_USER" /app/logs/geo-generate/article_agent_trace

    if command -v gosu >/dev/null 2>&1; then
        set -- gosu "$APP_USER" "$@"
    elif command -v su-exec >/dev/null 2>&1; then
        set -- su-exec "$APP_USER" "$@"
    elif command -v runuser >/dev/null 2>&1; then
        set -- runuser -u "$APP_USER" -- "$@"
    else
        echo "[entrypoint] 未找到降权工具 (gosu/su-exec/runuser)，拒绝以 root 运行应用进程" >&2
        exit 1
    fi
fi

exec "$@"

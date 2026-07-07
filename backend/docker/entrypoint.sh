#!/bin/sh
# GEO-Platform 容器入口：初始化报告存储卷写权限后，降权运行应用进程。
#
# 背景：Dockerfile 构建期已对 /app/backend/data/reports 做 chown appuser，
# 但运行时 Docker named volume / bind mount 会覆盖该目录的属主与权限。
# 若容器仍以 appuser 启动，reports/storage.py 的 write_report_file() 在写
# 原子临时文件（temp_path.write_bytes）时会抛 PermissionError: [Errno 13]，
# 导致 PDF/HTML/MD 报告生成返回 500。
#
# 因此镜像以 root 启动，由本脚本在容器启动时修复 REPORT_STORAGE_DIR 的属主，
# 再降权到 appuser 运行原 CMD。非 root 启动（被强制 user 或 read-only root 场景）
# 时只能做写探测：不可写则清晰报错退出，提示修复宿主机挂载目录权限。
#
# 本脚本只对 REPORT_STORAGE_DIR 做 mkdir/chown/chmod 与写探测，绝不删除已有报告。
set -eu

REPORT_STORAGE_DIR="${REPORT_STORAGE_DIR:-/app/backend/data/reports}"
APP_USER="${APP_USER:-appuser}"

# 确保报告目录存在（不删除任何已有报告文件）
mkdir -p "$REPORT_STORAGE_DIR"

# 写权限探测：在报告目录下写一个临时探测文件再删除，仅触碰该临时文件。
write_probe() {
    _probe="$REPORT_STORAGE_DIR/.write-test.$$"
    if ( echo ok > "$_probe" ) 2>/dev/null; then
        rm -f "$_probe"
        return 0
    fi
    rm -f "$_probe" 2>/dev/null || true
    return 1
}

if [ "$(id -u)" = "0" ]; then
    # root 启动：修复挂载卷属主与权限，再降权运行原 CMD。
    if ! getent passwd "$APP_USER" >/dev/null 2>&1; then
        echo "[entrypoint] APP_USER '$APP_USER' 不存在于 /etc/passwd，无法降权运行" >&2
        exit 1
    fi

    # 只授权 REPORT_STORAGE_DIR，不触碰仓库其他目录
    chown -R "$APP_USER:$APP_USER" "$REPORT_STORAGE_DIR"
    chmod -R u+rwX "$REPORT_STORAGE_DIR"

    # 降权到 appuser 后再 exec 原 CMD（优先 gosu，Debian slim 可用）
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

    echo "[entrypoint] REPORT_STORAGE_DIR=$REPORT_STORAGE_DIR 已授权给 $APP_USER，降权运行应用"
else
    # 非 root 启动：无法 chown 挂载卷，只能做写探测。
    if ! write_probe; then
        echo "[entrypoint] REPORT_STORAGE_DIR is not writable by current user ($(id -un)): $REPORT_STORAGE_DIR" >&2
        echo "[entrypoint] 请在宿主机预先 chown/chmod 该挂载目录归属容器用户，或让容器以 root 启动以便 entrypoint 自动修复权限。" >&2
        exit 1
    fi
    echo "[entrypoint] REPORT_STORAGE_DIR writable: $REPORT_STORAGE_DIR (user=$(id -un))"
fi

exec "$@"

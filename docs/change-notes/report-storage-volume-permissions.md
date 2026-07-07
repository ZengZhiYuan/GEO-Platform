# 报告存储目录权限修复：容器挂载卷覆盖构建期 chown

- 分支：`feat/geo-report-export`
- 日期：2026-07-07
- 类型：bug 修复（线上 PDF 导出 500：报告存储目录写权限）
- 关联接口：`POST /api/geo-monitoring/runs/{run_id}/reports`（`formats=["pdf"]` 等）

## 问题现象

继上一轮字体修复（`docs/change-notes/pdf-dual-failure-font-chromium-fix.md`）后，日志中不再出现
`NotoSansCJK-Regular.ttc postscript outlines are not supported`，Chromium 仍失败并回退 ReportLab，
ReportLab 已走到文件写入阶段，但最终 500 的直接原因变成**报告存储目录写权限**：

```
PermissionError: [Errno 13] Permission denied:
'/app/backend/data/reports/189/19/.20.pdf.<uuid>.tmp'
```

报错位置：`backend/app/geo_monitoring/reports/storage.py` 的 `write_report_file()` → `temp_path.write_bytes(content)`。

## 根因

1. `Dockerfile` 构建期执行 `mkdir -p /app/backend/data/reports && chown -R appuser:appuser /app/backend/data`，
   属主在**镜像构建阶段**固定为 appuser。
2. `docker-compose.yml` 用 `reports_data`（named volume `geo_platform_reports_data`）在**运行时**挂载到
   `/app/backend/data/reports`。Docker 对已有内容的 named volume / bind mount 会**覆盖镜像内的属主与权限**，
   导致 appuser 对该目录无写权限。
3. 旧 Dockerfile 末尾 `USER appuser` 使容器进程以 appuser 启动，写临时文件时直接 `PermissionError`。

结论：当前硬错误不是 PDF 内容/字体问题，而是 `write_report_file()` 写临时文件时报告目录无写权限。

## 修复内容

### `backend/docker/entrypoint.sh`（新增容器入口）

- POSIX sh，`set -eu`；读取 `REPORT_STORAGE_DIR`（默认 `/app/backend/data/reports`），`mkdir -p` 但**绝不删除已有报告**。
- root 启动分支：`getent passwd "$APP_USER"` 校验用户存在 → 只对 `$REPORT_STORAGE_DIR` 做
  `chown -R appuser:appuser` 与 `chmod -R u+rwX`（不波及仓库其他目录）→ 经 `gosu`（优先，Debian slim）/ `su-exec` / `runuser`
  降权到 appuser 后 `exec "$@"` 运行原 CMD。
- 非 root 启动分支：仅做写探测（写一个 `.write-test.$$` 临时文件再删除），不可写时输出
  `REPORT_STORAGE_DIR is not writable by current user: <path>` 并 `exit 1`，提示修复宿主机挂载目录权限。
- 任何分支都不 `rm -rf` / `rmdir` 报告目录，删除仅限写探测临时文件。

### `Dockerfile`

- apt 安装新增 `gosu`（降权工具）。
- `COPY backend/docker/entrypoint.sh /usr/local/bin/geo-entrypoint.sh`；`backend/docker` 未被 `.dockerignore` 排除。
- `sed -i 's/\r$//'`（剥离 Windows checkout 可能带入的 CRLF）+ `chmod +x`。
- 新增 `ENTRYPOINT ["/usr/local/bin/geo-entrypoint.sh"]`；**移除 `USER appuser`**，镜像以 root 启动交由 entrypoint
  修复挂载卷权限后再降权。
- 保留既有 `fonts-wqy-microhei`、`HOME=/home/appuser`、`XDG_CACHE_HOME=/tmp/.cache`、`XDG_CONFIG_HOME=/tmp/.config`、
  chromium 安装与 `REPORT_STORAGE_DIR` ENV，未回退上一轮字体/Chromium 修复。
- `CMD` 保持原 `uvicorn` 启动命令不变；compose 的 `command:` 仍作为参数传给 entrypoint，最终由 `gosu appuser` 执行。

### `.gitattributes`（新增）

- `backend/docker/entrypoint.sh eol=lf`：Windows checkout 下强制 LF，避免容器内 `/bin/sh` 解析到 `\r`。
  Dockerfile 的 `sed` 作为兜底。

### `backend/app/geo_monitoring/reports/storage.py`

- `write_report_file()` 在 `temp_path.write_bytes` 抛 `PermissionError` 时，重新抛出包含
  `REPORT_STORAGE_DIR=<根目录>` 的可读 `PermissionError`（`raise ... from exc`）。
- **不吞异常、不在应用层 chmod/chown 目录、不改变原子写入逻辑**（仍 temp + `os.replace` + finally 清理）；
  仍以 `PermissionError` 类型抛出，由 `generate_report_content()` 的 `except` 将报告标记 `failed` 并记录 `error_message`，
  不会误标 `completed`。

### `docker-compose.yml`

- 未设置任何服务 `user:`，容器默认以 root 启动，交由 entrypoint 完成卷权限初始化与降权；无需 compose 改动即可生效。
- 若部署必须强制非 root（`user:` 指定 appuser，或只读 root），则 entrypoint 无法 `chown` 挂载卷，必须由宿主机预先
  `chown/chmod` 该目录归属容器用户（见下方排查命令）。

## 运行时行为

- 容器以 root 启动 → entrypoint 将 `REPORT_STORAGE_DIR` 授权给 appuser → 日志打印
  `[entrypoint] REPORT_STORAGE_DIR=... 已授权给 appuser，降权运行应用` → `gosu appuser` 运行 uvicorn/worker/scheduler。
- 非 root 启动且可写 → 日志打印 `[entrypoint] REPORT_STORAGE_DIR writable: ...`。
- 非 root 启动且不可写 → 日志打印 `REPORT_STORAGE_DIR is not writable by current user: ...`，容器 `exit 1`。

## 线上排查命令（容器内）

```sh
id
echo "$REPORT_STORAGE_DIR"
ls -ld /app/backend/data /app/backend/data/reports
touch /app/backend/data/reports/.permission-test && echo "writable" || echo "NOT writable"
```

## 测试

新增（`backend/.venv`，`--basetemp .pytest-tmp`）：

- `backend/tests/geo_monitoring/reports/test_report_volume_permissions.py`
  - entrypoint 静态/行为：POSIX sh、`set -eu`、`REPORT_STORAGE_DIR` + `mkdir -p`、写探测、root 分支 `chown/chmod` + 降权工具 + `exec "$@"`、
    非 root 不可写时清晰报错并 `exit 1`、不删除已有报告（无 `rm -rf`/`rmdir`）、`chown/chmod` 只作用于 `$REPORT_STORAGE_DIR`。
  - Dockerfile 静态：安装 `gosu`、COPY + `chmod` + `ENTRYPOINT`、无 `USER` 指令、仍创建 appuser、保留字体/HOME/XDG/chromium 修复。
  - `.gitattributes`：entrypoint 强制 `eol=lf`。
- `backend/tests/geo_monitoring/reports/test_storage.py`
  - `test_write_report_file_permission_error_names_storage_dir`：`Path.write_bytes` 抛 `PermissionError` 时，异常信息包含
    `REPORT_STORAGE_DIR` 与根目录，且不残留 `.tmp` 文件（原子写入 finally 仍生效）。
  - `test_generate_report_content_marks_report_failed_on_write_permission_error`：写盘 `PermissionError` 时
    `generate_report_content` 将报告标记 `failed` 并写入可读 `error_message`，不误标 `completed`。

Windows 下真实只读目录权限不稳定，按 AGENTS.md 建议用 `monkeypatch Path.write_bytes` 模拟。

回归验证既有报告测试（未改动行为）：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v `
  backend\tests\geo_monitoring\reports\test_html_to_pdf_engine.py `
  backend\tests\geo_monitoring\reports\test_api.py `
  backend\tests\geo_monitoring\reports\test_pdf_style_fonts.py `
  backend\tests\geo_monitoring\reports\test_html_to_pdf_launch_args.py `
  backend\tests\geo_monitoring\reports\test_report_volume_permissions.py `
  backend\tests\geo_monitoring\reports\test_storage.py `
  --basetemp .pytest-tmp
```

## 文档影响范围

- `docs/API接口文档.md`：**无变更**，接口契约（路径、入参 `formats`、响应结构、错误码）未变，按规范不在功能分支直接修改总文档。
- `docs/原型功能_API映射整合精简版.md`：**无变更**。
- `docs/API测试文档.md`：**无新增接口**，本次仅新增单元/回归测试与容器入口，无需追加 API 级联调条目。
- `docs/采集任务生命周期说明.md`：**无影响**。
- `.env.example`：**无变更**，未引入新环境变量（`REPORT_STORAGE_DIR` 为既有配置；entrypoint 新增 `APP_USER` 变量默认 `appuser`，仅在容器内生效，无需写入 `.env.example`）。
- README / Docker / 部署说明：在「后端部署、发布与回滚」节追加报告存储卷权限由 entrypoint 初始化的说明（见 README 同步）。

## 备注

- 该修复仅提升报告生成与容器运行的权限鲁棒性，不改变确定性指标口径，不涉及 LLM 生成或第三方采集链路。
- 单元/静态测试证明 entrypoint 逻辑与 Dockerfile 语义正确，**但无法证明目标宿主机挂载卷一定可写**——原始故障发生在容器运行时，
  上线前必须以下方容器 smoke 作为实证。

## 上线门禁（容器卷权限 + PDF smoke，必须通过）

> 本次原始故障为容器运行时卷权限，单元测试无法等价覆盖。上线/合并前**必须**在目标宿主机用实际挂载卷启动容器验证。

```bash
# 1. 构建当前 Dockerfile（同时验证 gosu 可安装、entrypoint 被正确 COPY/ENTRYPOINT）
docker build -t geo-platform:report-perm-smoke .

# 2. 用实际 named volume 启动 API，观察 entrypoint 日志
docker volume create geo_platform_reports_data 2>/dev/null || true
docker run -d --name geo-report-perm-smoke \
  -p 8000:8000 \
  -e APP_ENV=prod \
  -v geo_platform_reports_data:/app/backend/data/reports \
  geo-platform:report-perm-smoke
docker logs geo-report-perm-smoke 2>&1 | grep entrypoint
# 期望：[entrypoint] REPORT_STORAGE_DIR=/app/backend/data/reports 已授权给 appuser，降权运行应用

# 3. 容器内确认降权后仍可写
docker exec geo-report-perm-smoke sh -c 'id; ls -ld /app/backend/data/reports; touch /app/backend/data/reports/.permission-test && echo writable'

# 4. 走真实报告生成主路径（前置：项目/品牌/Prompt/Run 已分析完成）
curl -sS -X POST http://127.0.0.1:8000/api/geo-monitoring/runs/<run_id>/reports \
  -H 'Content-Type: application/json' -d '{"formats":["pdf"]}'
# 报告状态 completed，且能下载到 %PDF 开头的 PDF；即便 Chromium 仍 SIGTRAP，ReportLab fallback 也应成功落盘。

docker rm -f geo-report-perm-smoke
```

bind mount 场景（`-v /host/path:/app/backend/data/reports`）需先在宿主机执行
`chown -R <appuser-uid>:<appuser-uid> /host/path`（或让容器以 root 启动由 entrypoint 修复）。

通过判据：entrypoint 日志显示目录已授权/可写；`POST .../reports` 返回 `completed`；下载接口返回合法 PDF。

> 本变更工作区 Docker daemon 未运行，无法在此产出容器 smoke 实证；上述命令为上线前必须由具备 Docker
> 环境的 CI 或人工执行，证据归档后方可合并/发布。

"""报告存储卷权限初始化测试。

锁定容器启动期对 ``REPORT_STORAGE_DIR`` 的权限修复，避免 Docker named volume / bind mount
在运行时覆盖镜像构建期 ``chown``，导致 appuser 写报告临时文件时 ``PermissionError``。

- entrypoint 脚本：root 启动时 chown/chmod 报告目录并降权运行 app；非 root 启动时做写探测，
  不可写则清晰报错退出；任何分支都不得删除已有报告文件。
- Dockerfile：安装降权工具、COPY 并授权 entrypoint、设置 ENTRYPOINT，保留既有 HOME/XDG/中文字体
  修复，且不再以 ``USER appuser`` 作为镜像默认用户（改由 entrypoint 降权，以便修复挂载卷属主）。
"""

from __future__ import annotations

from pathlib import Path

# backend/tests/geo_monitoring/reports/test_report_volume_permissions.py -> 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]
ENTRYPOINT = REPO_ROOT / "backend" / "docker" / "entrypoint.sh"
DOCKERFILE = REPO_ROOT / "Dockerfile"
PLAYWRIGHT_BASE_DOCKERFILE = (
    REPO_ROOT / "backend" / "docker" / "Dockerfile.playwright-base"
)
GITATTRIBUTES = REPO_ROOT / ".gitattributes"


def _read(path: Path) -> str:
    assert path.exists(), f"missing expected file: {path}"
    return path.read_text(encoding="utf-8")


# --- entrypoint 脚本 ---


def test_entrypoint_script_exists_and_is_posix_sh():
    text = _read(ENTRYPOINT)
    assert text.startswith("#!/bin/sh"), "entrypoint 必须使用 POSIX sh 解释器"
    assert "set -eu" in text, "entrypoint 必须在错误时立即退出"


def test_entrypoint_initializes_report_storage_dir():
    text = _read(ENTRYPOINT)
    assert "REPORT_STORAGE_DIR" in text
    assert "mkdir -p" in text


def test_entrypoint_runs_write_probe():
    text = _read(ENTRYPOINT)
    # 写权限探测：写一个临时文件再删除，不破坏已有报告
    assert any(marker in text for marker in ("write-test", "write-probe", "permission-test"))


def test_entrypoint_fixes_ownership_when_root_and_drops_privilege():
    text = _read(ENTRYPOINT)
    # root 分支判定
    assert "id -u" in text
    assert '"0"' in text or "0 ]" in text
    # 修复挂载卷属主与权限
    assert "chown" in text
    assert "chmod" in text
    # 至少声明一种降权工具
    assert any(tool in text for tool in ("gosu", "su-exec", "runuser"))
    # 最终降权后 exec 原 CMD
    assert 'exec "$@"' in text


def test_entrypoint_non_root_branch_fails_clearly_when_not_writable():
    text = _read(ENTRYPOINT)
    # 非 root 分支：不可写时清晰报错并退出，提示修复宿主机挂载目录权限
    assert "not writable" in text
    assert "exit 1" in text


def test_entrypoint_does_not_delete_existing_reports():
    text = _read(ENTRYPOINT)
    # 不得对报告目录或其内容做破坏性删除
    assert "rm -rf" not in text
    assert "rmdir" not in text
    # 删除只能针对写探测自己创建的临时文件（变量名带 tmp/test/probe）
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("rm "):
            lower = stripped.lower()
            assert any(token in lower for token in ("tmp", "test", "probe")), (
                f"entrypoint 的 rm 只能删除写探测临时文件，疑似删除已有报告: {stripped}"
            )


def test_entrypoint_only_chowns_report_storage_dir():
    text = _read(ENTRYPOINT)
    # chown/chmod 只作用于 REPORT_STORAGE_DIR，不得波及仓库其他目录
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("chown ") or stripped.startswith("chmod "):
            assert "$REPORT_STORAGE_DIR" in stripped or '"$REPORT_STORAGE_DIR"' in stripped, (
                f"entrypoint 的 chown/chmod 只能作用于 REPORT_STORAGE_DIR: {stripped}"
            )


# --- Dockerfile ---


def test_dockerfile_installs_privilege_drop_tool():
    text = _read(PLAYWRIGHT_BASE_DOCKERFILE)
    # Debian slim 安装 gosu 作为降权工具（su-exec 仅 Alpine）
    assert "gosu" in text


def test_dockerfile_copies_and_enables_entrypoint():
    text = _read(DOCKERFILE)
    assert "entrypoint" in text
    assert "chmod" in text and ("+x" in text or "0755" in text or "0555" in text)
    assert "ENTRYPOINT" in text


def test_dockerfile_keeps_root_as_default_image_user():
    text = _read(DOCKERFILE)
    # 容器以 root 启动，由 entrypoint 修复挂载卷权限后降权；不得存在 USER 指令（注释提及不算）
    user_instructions = [
        line.strip() for line in text.splitlines() if line.strip().startswith("USER ")
    ]
    assert user_instructions == [], (
        "Dockerfile 不应设置 USER 指令（应由 entrypoint 降权到 appuser）: "
        f"{user_instructions}"
    )


def test_dockerfile_still_creates_appuser_for_privilege_drop():
    text = _read(PLAYWRIGHT_BASE_DOCKERFILE)
    # appuser 仍需创建，entrypoint 才能降权到它
    assert "useradd" in text and "appuser" in text


def test_dockerfile_preserves_prior_chromium_font_fixes():
    text = _read(PLAYWRIGHT_BASE_DOCKERFILE) + "\n" + _read(DOCKERFILE)
    for expected in (
        "fonts-wqy-microhei",
        "REPORT_STORAGE_DIR=/app/backend/data/reports",
        "HOME=/home/appuser",
        "XDG_CACHE_HOME=/tmp/.cache",
        "XDG_CONFIG_HOME=/tmp/.config",
        "chromium",
    ):
        assert expected in text, f"Dockerfile 回退了既有修复，缺失: {expected}"


# --- .gitattributes：保证 entrypoint 在 Windows checkout 下仍为 LF，避免容器内 \r 报错 ---


def test_gitattributes_forces_lf_on_entrypoint():
    text = _read(GITATTRIBUTES)
    assert "entrypoint.sh" in text
    assert "eol=lf" in text

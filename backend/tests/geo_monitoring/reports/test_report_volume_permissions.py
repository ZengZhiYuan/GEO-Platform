"""OSS 报告存储下的容器入口测试。

报告生成直接上传 OSS，不再写入本地 ``REPORT_STORAGE_DIR``。镜像与入口脚本不得创建、探测或
变更报告挂载目录权限；入口脚本仅负责创建 geo-generate 文章轨迹日志目录（非报告存储）、
将应用进程降权到 ``appuser``。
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


def test_entrypoint_does_not_touch_report_storage_dir():
    text = _read(ENTRYPOINT)
    # 报告直接上传 OSS：入口脚本不得出现报告存储目录或写探测
    assert "REPORT_STORAGE_DIR" not in text
    assert "write_probe" not in text
    # 允许的文件系统变更仅限 geo-generate 文章轨迹日志目录（非报告存储）：
    # 任何 mkdir/chown/chmod 行必须指向该轨迹目录。
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("mkdir ", "chown ", "chmod ")):
            assert "/app/logs/geo-generate/article_agent_trace" in stripped, (
                f"入口脚本不得对报告/非轨迹目录执行文件系统变更: {stripped}"
            )


def test_entrypoint_drops_privilege_without_volume_initialization():
    text = _read(ENTRYPOINT)
    assert "getent passwd" in text
    assert any(tool in text for tool in ("gosu", "su-exec", "runuser"))
    assert 'exec "$@"' in text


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


def test_dockerfile_does_not_grant_report_storage_permissions():
    text = _read(DOCKERFILE)
    assert "mkdir -p /app/backend/data/reports" not in text
    assert "chown -R appuser:appuser /app/backend/data" not in text


def test_dockerfile_keeps_root_as_default_image_user():
    text = _read(DOCKERFILE)
    # 容器以 root 启动，由 entrypoint 降权；不得存在 USER 指令（注释提及不算）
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

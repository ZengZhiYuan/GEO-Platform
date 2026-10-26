"""analysis 脚本的版本化输出目录工具。

输出目录下以 v1/v2/… 自增版本子目录存放每次运行的结果，避免覆盖历史；
本模块只做路径计算，不创建目录。供 analysis/ 目录各脚本复用。
"""

from __future__ import annotations

import re
from pathlib import Path

_VERSION_RE = re.compile(r"^v(\d+)$")


def _existing_versions(base: Path) -> list[int]:
    """列出 base 下形如 vN 的版本子目录序号（忽略文件与非法命名）。"""
    if not base.is_dir():
        return []
    versions: list[int] = []
    for child in base.iterdir():
        matched = _VERSION_RE.match(child.name)
        if matched and child.is_dir():
            versions.append(int(matched.group(1)))
    return versions


def next_version_dir(base: Path) -> Path:
    """计算 base 下一个自增版本子目录 vN（无历史版本则 v1），不实际创建目录。"""
    return base / f"v{max(_existing_versions(base), default=0) + 1}"


def latest_version_dir(base: Path) -> Path | None:
    """返回 base 下序号最大的版本子目录；无任何版本时返回 None。"""
    versions = _existing_versions(base)
    return base / f"v{max(versions)}" if versions else None

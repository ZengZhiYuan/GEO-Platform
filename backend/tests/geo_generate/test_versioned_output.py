"""analysis 脚本版本化输出目录工具（_versioned_output）。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "geo_generate"
    / "analysis"
    / "_versioned_output.py"
)
_SPEC = importlib.util.spec_from_file_location("_versioned_output", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mod
_SPEC.loader.exec_module(mod)


def test_next_version_empty_base_returns_v1(tmp_path: Path):
    assert mod.next_version_dir(tmp_path) == tmp_path / "v1"
    assert not (tmp_path / "v1").exists()  # 计算不创建


def test_next_version_increments_max(tmp_path: Path):
    (tmp_path / "v1").mkdir()
    (tmp_path / "v3").mkdir()
    (tmp_path / "not_version").mkdir()   # 非纯数字后缀
    (tmp_path / "vx").mkdir()
    (tmp_path / "v2.txt").touch()        # 文件而非目录
    assert mod.next_version_dir(tmp_path) == tmp_path / "v4"


def test_latest_version_none_when_absent(tmp_path: Path):
    assert mod.latest_version_dir(tmp_path) is None
    (tmp_path / "not_version").mkdir()
    assert mod.latest_version_dir(tmp_path) is None


def test_latest_version_returns_max(tmp_path: Path):
    (tmp_path / "v2").mkdir()
    (tmp_path / "v7").mkdir()
    assert mod.latest_version_dir(tmp_path) == tmp_path / "v7"

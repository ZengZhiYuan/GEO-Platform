"""抓取正文文件缓存（_fetch_file_cache）：防重复抓取触发反爬的本地缓存层。"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "geo_generate"
    / "analysis"
    / "_fetch_file_cache.py"
)
_SPEC = importlib.util.spec_from_file_location("_fetch_file_cache", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mod
_SPEC.loader.exec_module(mod)


_NOW = datetime(2026, 8, 31, 12, 0, 0, tzinfo=timezone.utc)
_URL = "https://example.com/article/1"


def _item(url: str = _URL, *, fetch_status: str = "not_attempted", body: str | None = None):
    return SimpleNamespace(
        cited=SimpleNamespace(normalized_url=url),
        fetch_status=fetch_status,
        fetch_method=None,
        body=body,
    )


def test_write_then_read_roundtrip(tmp_path: Path):
    mod.write_body(tmp_path, _URL, "正文内容", now=_NOW)
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=_NOW) == "正文内容"


def test_read_missing_returns_none(tmp_path: Path):
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=_NOW) is None


def test_read_expired_returns_none(tmp_path: Path):
    mod.write_body(tmp_path, _URL, "过期正文", now=_NOW)
    later = _NOW + timedelta(days=31)
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=later) is None


def test_ttl_zero_means_forever(tmp_path: Path):
    mod.write_body(tmp_path, _URL, "永久正文", now=_NOW)
    much_later = _NOW + timedelta(days=3650)
    assert mod.read_body(tmp_path, _URL, ttl_days=0, now=much_later) == "永久正文"


def test_read_corrupted_file_returns_none(tmp_path: Path):
    path = mod.cache_file(tmp_path, _URL)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=_NOW) is None


def test_read_url_mismatch_returns_none(tmp_path: Path):
    mod.write_body(tmp_path, "https://example.com/other", "他文正文", now=_NOW)
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=_NOW) is None


def test_write_ignores_blank_body(tmp_path: Path):
    mod.write_body(tmp_path, _URL, "   ", now=_NOW)
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=_NOW) is None


def test_apply_file_cache_hits_and_returns_remaining(tmp_path: Path):
    mod.write_body(tmp_path, _URL, "缓存正文", now=_NOW)
    hit, miss = _item(_URL), _item("https://example.com/article/2")
    remaining = mod.apply_file_cache([hit, miss], cache_dir=tmp_path, ttl_days=30, now=_NOW)
    assert remaining == [miss]
    assert hit.body == "缓存正文"
    assert hit.fetch_status == "cache"
    assert hit.fetch_method == "file_cache"
    assert miss.body is None


def test_persist_file_cache_only_writes_fetched(tmp_path: Path):
    fetched = _item(_URL, fetch_status="fetched", body="新抓正文")
    cached = _item("https://example.com/cached", fetch_status="cache", body="缓存正文")
    failed = _item("https://example.com/failed", fetch_status="fetch_failed")
    mod.persist_file_cache([fetched, cached, failed], cache_dir=tmp_path, now=_NOW)
    assert mod.read_body(tmp_path, _URL, ttl_days=30, now=_NOW) == "新抓正文"
    assert mod.read_body(tmp_path, cached.cited.normalized_url, ttl_days=30, now=_NOW) is None
    assert mod.read_body(tmp_path, failed.cited.normalized_url, ttl_days=30, now=_NOW) is None

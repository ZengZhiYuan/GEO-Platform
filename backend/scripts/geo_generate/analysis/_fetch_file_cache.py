"""抓取正文的本地文件缓存：跨脚本、跨运行复用，避免重复抓取触发反爬。

定位：数据库正文缓存表的有损替代与补充——目标库未执行 geo_generate 迁移时
表不可用，且多脚本反复跑同一批 URL 时数据库缓存之外仍会重复发请求。本模块
把成功抓取的正文按 normalized_url 落到本地文件，读取按 TTL 判过期。

约定：
- 缓存 key 为 normalized_url 的 sha256 前 40 位，内容为 JSON
  （url / fetched_at / body），url 字段用于人工核对与哈希冲突兜底；
- 只缓存抓取成功的非空正文；损坏、字段不符、过期一律视为未命中（静默降级）；
- 写入走临时文件 + 原子替换，避免并发运行时读到半截内容。

本模块只依赖标准库，供 analysis/ 目录各脚本复用。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

# backend/scripts/geo_generate/analysis/_fetch_file_cache.py → backend/ → 仓库根
REPO_ROOT = Path(__file__).resolve().parents[3].parent

DEFAULT_CACHE_DIR = REPO_ROOT / ".tmp" / "fetch-cache"
DEFAULT_TTL_DAYS = 30  # 正文新鲜度窗口；0 表示永久（重抓直接删缓存目录即可）


def cache_file(cache_dir: Path, normalized_url: str) -> Path:
    """返回 normalized_url 对应的缓存文件路径（不读写文件）。"""
    digest = hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()[:40]
    return Path(cache_dir) / f"{digest}.json"


def read_body(
    cache_dir: Path, normalized_url: str, *, ttl_days: int, now: datetime
) -> str | None:
    """读取缓存正文；未命中 / 过期 / 损坏一律返回 None。"""
    try:
        entry = json.loads(cache_file(cache_dir, normalized_url).read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(entry.get("fetched_at", ""))
    except (OSError, ValueError, TypeError):
        return None
    if entry.get("url") != normalized_url:
        return None
    if ttl_days > 0 and (now - fetched_at) > timedelta(days=ttl_days):
        return None
    body = entry.get("body")
    return body if isinstance(body, str) and body.strip() else None


def write_body(
    cache_dir: Path, normalized_url: str, body: str, *, now: datetime
) -> None:
    """写入缓存正文（原子替换）；空正文不写。"""
    if not body or not body.strip():
        return
    path = cache_file(cache_dir, normalized_url)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"url": normalized_url, "fetched_at": now.isoformat(), "body": body}
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def apply_file_cache(
    items: list, *, cache_dir: Path, ttl_days: int, now: datetime
) -> list:
    """真实抓取前的文件缓存层：命中的条目就地填充正文，返回仍需抓取的子列表。

    items 需暴露 cited.normalized_url / body / fetch_status / fetch_method
    （与 load_bodies_from_cache 的候选对象同构）。
    """
    remaining = []
    for item in items:
        body = read_body(
            cache_dir, item.cited.normalized_url, ttl_days=ttl_days, now=now
        )
        if body is not None:
            item.body = body
            item.fetch_status = "cache"
            item.fetch_method = "file_cache"
        else:
            remaining.append(item)
    return remaining


def persist_file_cache(items: list, *, cache_dir: Path, now: datetime) -> None:
    """把本次真实抓取成功的正文写入文件缓存（fetch_status == "fetched"）。"""
    for item in items:
        if item.fetch_status == "fetched" and item.body:
            write_body(cache_dir, item.cited.normalized_url, item.body, now=now)

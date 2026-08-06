"""规范化输入与 SHA-256 哈希。"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_sha256(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def material_input_hash(materials: list[Any]) -> tuple[list[int], str]:
    """按 material_id 升序规范化后计算 input_hash。"""
    ordered = sorted(materials, key=lambda m: m.id)
    payload = [
        {"material_id": m.id, "content_hash": m.content_hash} for m in ordered
    ]
    return [m.id for m in ordered], canonical_sha256(payload)

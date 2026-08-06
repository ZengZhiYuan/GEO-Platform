"""素材 OSS 下载：待 AI 中台提供下载端点后实现。"""

from __future__ import annotations


class UnsupportedMaterialSourceError(Exception):
    """AI 中台未提供素材 OSS 下载端点，无法获取文件字节。"""


def download_material_bytes(oss_id: str) -> bytes:
    """TODO: AI 中台素材下载端点未提供前，始终不可用。"""
    del oss_id
    raise UnsupportedMaterialSourceError(
        "material OSS download endpoint is not available from AI platform yet"
    )

"""素材 OSS 下载占位单测：AI 中台端点未就绪前始终不可用。"""

from __future__ import annotations

import pytest

from app.geo_generate.services.oss_download import (
    UnsupportedMaterialSourceError,
    download_material_bytes,
)


def test_download_material_bytes_raises_unsupported():
    with pytest.raises(UnsupportedMaterialSourceError):
        download_material_bytes("oss-placeholder-id")

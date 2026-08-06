"""生成域 API 依赖注入点（OSS confirm / delete / 素材下载）。"""

from __future__ import annotations


def get_oss_confirmer():
    """返回具备 confirm / confirm_batch 的对象；默认接生成域独立 OSSClient。"""
    from app.geo_monitoring.reports.oss_client import get_geo_generate_oss_client

    return get_geo_generate_oss_client()


def get_oss_deleter():
    """返回具备 delete / delete_many 协议的对象；默认接生成域独立 OSSClient。"""
    from app.geo_monitoring.reports.oss_client import get_geo_generate_oss_client

    return get_geo_generate_oss_client()


def get_material_downloader():
    """返回 `download_material_bytes(oss_id) -> bytes`；测试可覆盖。"""
    from app.geo_generate.services.oss_download import download_material_bytes

    return download_material_bytes


def get_generate_llm():
    """返回生成域 GenerateLlm；测试可覆盖为 Fake。"""
    from app.geo_generate.services.llm import GenerateLlm

    return GenerateLlm.from_settings()
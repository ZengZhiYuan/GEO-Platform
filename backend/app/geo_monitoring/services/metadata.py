"""平台端元数据与基础字典服务。"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import BusinessException
from app.geo_monitoring.models import AIPlatform
from app.geo_monitoring.repositories import platforms as platform_repo
from app.geo_monitoring.schemas import (
    MolizhishuRegionsOut,
    PlatformEndpointType,
    PlatformEndpointsOut,
    PromptTypesOut,
    SourceTypesOut,
)

_regions_cache: dict[str, Any] = {"expires_at": 0.0, "payload": None}

_ENDPOINT_ORDER = {"web": 0, "app": 1}
_AIDSO_CODE_PATTERN = re.compile(r"^aidso_(?P<base>.+)_(?P<endpoint>web|app)$")

_BASE_PLATFORM_LABELS = {
    "doubao": "豆包",
    "qwen": "通义千问",
    "yuanbao": "腾讯元宝",
    "deepseek": "DeepSeek",
    "kimi": "Kimi",
    "baidu": "百度 AI",
    "douyin": "抖音 AI",
    "wenxin": "文心一言",
    "qianwen": "通义千问",
    "quark": "夸克 AI",
    "baiduai": "百度文心",
    "weibo_zhisou": "微博智搜",
    "wenxinyiyan": "文心一言",
}

_ENDPOINT_TYPE_LABELS = {
    "web": "网页端",
    "app": "手机端",
}

_PROMPT_TYPES = (
    {
        "code": "brand_sentiment",
        "label": "品牌情绪",
        "compatible_values": ["brand_sentiment", "品牌情绪"],
    },
    {
        "code": "brand_info",
        "label": "品牌信息",
        "compatible_values": ["brand_info", "brand_visibility", "品牌信息", "品牌认知"],
    },
    {
        "code": "category_sentiment",
        "label": "品类情绪",
        "compatible_values": ["category_sentiment", "generic", "品类情绪"],
    },
    {
        "code": "competitor_comparison",
        "label": "竞品对比",
        "compatible_values": ["competitor_comparison", "comparison", "竞品对比", "对比"],
    },
    {
        "code": "category_recommendation",
        "label": "品类推荐",
        "compatible_values": [
            "category_recommendation",
            "recommendation",
            "品类推荐",
            "推荐",
        ],
    },
)

_SOURCE_TYPE_ITEMS = (
    {"code": "ota_travel", "label": "OTA/旅行平台"},
    {"code": "government_official", "label": "政府/权威机构官网"},
    {"code": "enterprise_official", "label": "企业/景区官网"},
    {"code": "news_media", "label": "新闻/行业媒体"},
    {"code": "content_social", "label": "内容社区/社交媒体"},
    {"code": "local_life", "label": "本地生活/消费决策"},
    {"code": "encyclopedia_qa", "label": "百科/知识问答"},
    {"code": "other", "label": "其他/未分类"},
)

_SOURCE_STORAGE_MAPPINGS = (
    {
        "storage_value": "web",
        "display_code": "news_media",
        "display_label": "新闻/行业媒体",
    },
    {
        "storage_value": "official",
        "display_code": "enterprise_official",
        "display_label": "企业/景区官网",
    },
    {
        "storage_value": "media",
        "display_code": "news_media",
        "display_label": "新闻/行业媒体",
    },
    {
        "storage_value": "social",
        "display_code": "content_social",
        "display_label": "内容社区/社交媒体",
    },
    {
        "storage_value": "video",
        "display_code": "content_social",
        "display_label": "内容社区/社交媒体",
    },
    {
        "storage_value": "ecommerce",
        "display_code": "local_life",
        "display_label": "本地生活/消费决策",
    },
)


def _coerce_extra_config(extra_config: dict[str, Any] | None) -> dict[str, Any]:
    return extra_config if isinstance(extra_config, dict) else {}


def _parse_aidso_platform_code(platform_code: str) -> tuple[str | None, str | None]:
    match = _AIDSO_CODE_PATTERN.match(platform_code)
    if not match:
        return None, None
    return match.group("base"), match.group("endpoint")


def _resolve_base_platform(platform: AIPlatform) -> str:
    extra = _coerce_extra_config(platform.extra_config)
    if base_platform := extra.get("base_platform"):
        return str(base_platform).strip()
    parsed_base, _ = _parse_aidso_platform_code(platform.platform_code)
    if parsed_base:
        return parsed_base
    return platform.platform_code


def _resolve_endpoint_type(platform: AIPlatform) -> PlatformEndpointType:
    extra = _coerce_extra_config(platform.extra_config)
    if endpoint_type := extra.get("endpoint_type"):
        normalized = str(endpoint_type).strip().lower()
        if normalized == "app":
            return PlatformEndpointType.APP
        return PlatformEndpointType.WEB
    _, parsed_endpoint = _parse_aidso_platform_code(platform.platform_code)
    if parsed_endpoint == "app":
        return PlatformEndpointType.APP
    return PlatformEndpointType.WEB


def _resolve_endpoint_label(platform: AIPlatform, *, endpoint_type: PlatformEndpointType) -> str:
    extra = _coerce_extra_config(platform.extra_config)
    if endpoint_label := extra.get("endpoint_label"):
        return str(endpoint_label).strip()
    if endpoint_type in _ENDPOINT_TYPE_LABELS:
        base_label = _BASE_PLATFORM_LABELS.get(
            _resolve_base_platform(platform), platform.platform_name
        )
        return f"{base_label} {_ENDPOINT_TYPE_LABELS[endpoint_type.value]}"
    return platform.platform_name


def _resolve_base_platform_label(base_platform: str, _endpoints: list[dict[str, Any]]) -> str:
    return _BASE_PLATFORM_LABELS.get(base_platform, base_platform)


def _serialize_endpoint(platform: AIPlatform) -> dict[str, Any]:
    extra = _coerce_extra_config(platform.extra_config)
    base_platform = _resolve_base_platform(platform)
    endpoint_type = _resolve_endpoint_type(platform)
    return {
        "platform_code": platform.platform_code,
        "platform_name": platform.platform_name,
        "base_platform": base_platform,
        "base_platform_label": _BASE_PLATFORM_LABELS.get(base_platform, platform.platform_name),
        "endpoint_type": endpoint_type,
        "endpoint_label": _resolve_endpoint_label(platform, endpoint_type=endpoint_type),
        "logo_url": extra.get("logo_url"),
        "thinking_mode": extra.get("thinking_mode"),
        "enabled": platform.enabled,
        "adapter_type": platform.adapter_type,
        "search_enabled": platform.search_enabled,
        "citation_supported": platform.citation_supported,
    }


def serialize_platform_endpoint_summary(platform: AIPlatform) -> dict[str, Any]:
    """序列化首页项目卡片所需的平台端摘要，口径与 platform-endpoints 一致。"""
    payload = _serialize_endpoint(platform)
    return {
        "platform_code": payload["platform_code"],
        "platform_name": payload["base_platform_label"],
        "base_platform": payload["base_platform"],
        "endpoint_type": payload["endpoint_type"],
        "endpoint_label": payload["endpoint_label"],
        "logo_url": payload["logo_url"],
        "enabled": payload["enabled"],
    }


def list_platform_endpoints(
    db: Session,
    *,
    enabled: bool | None = None,
) -> dict[str, Any]:
    platforms = platform_repo.list_all_platforms(db, enabled=enabled)
    endpoints = [_serialize_endpoint(platform) for platform in platforms]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for endpoint in endpoints:
        grouped.setdefault(endpoint["base_platform"], []).append(endpoint)

    groups = []
    for base_platform in sorted(grouped):
        group_endpoints = sorted(
            grouped[base_platform],
            key=lambda item: (
                _ENDPOINT_ORDER.get(item["endpoint_type"].value, 99),
                item["platform_code"],
            ),
        )
        groups.append(
            {
                "base_platform": base_platform,
                "base_platform_label": _resolve_base_platform_label(
                    base_platform, group_endpoints
                ),
                "endpoints": group_endpoints,
            }
        )
    return PlatformEndpointsOut(groups=groups).model_dump(mode="json")


def list_prompt_types() -> dict[str, Any]:
    return PromptTypesOut(items=[dict(item) for item in _PROMPT_TYPES]).model_dump(
        mode="json"
    )


def expand_prompt_type_compatible_values(prompt_type: str | None) -> list[str] | None:
    """将分析意图筛选值展开为存储层 ``prompt_type`` 匹配集。

    - ``None`` / 空白：不过滤（返回 ``None``）
    - 命中字典 ``code`` 或其 ``compatible_values``：返回该组全部兼容值
    - 未知值：返回空列表（调用方应得到空结果）
    """
    if prompt_type is None:
        return None
    needle = str(prompt_type).strip()
    if not needle:
        return None
    needle_lower = needle.lower()
    for item in _PROMPT_TYPES:
        aliases = [str(item["code"]), *[str(value) for value in item["compatible_values"]]]
        alias_lower = {alias.strip().lower() for alias in aliases}
        if needle in aliases or needle_lower in alias_lower:
            # code 与 compatible_values 一并返回，避免字典漏写 code 时筛丢官方存储值
            return list(
                dict.fromkeys(
                    [
                        str(item["code"]),
                        *[str(value) for value in item["compatible_values"]],
                    ]
                )
            )
    return []


_PROMPT_TYPE_LABEL_BY_VALUE: dict[str, str] = {}
for _item in _PROMPT_TYPES:
    _label = str(_item["label"])
    _PROMPT_TYPE_LABEL_BY_VALUE[str(_item["code"])] = _label
    for _alias in _item["compatible_values"]:
        _PROMPT_TYPE_LABEL_BY_VALUE[str(_alias).strip().lower()] = _label

_LEGACY_PROMPT_TYPE_LABELS = {
    "brand_recommendation": "品牌推荐",
    "category_explore": "品类探索",
}


def resolve_prompt_type_label(prompt_type: str | None) -> str:
    """将存储层 prompt_type 转为导出/展示用中文标签。"""
    if not prompt_type:
        return ""
    normalized = prompt_type.strip()
    if not normalized:
        return ""
    if normalized in _LEGACY_PROMPT_TYPE_LABELS:
        return _LEGACY_PROMPT_TYPE_LABELS[normalized]
    mapped = _PROMPT_TYPE_LABEL_BY_VALUE.get(normalized.lower())
    if mapped:
        return mapped
    return normalized


def list_source_types() -> dict[str, Any]:
    return SourceTypesOut(
        items=[dict(item) for item in _SOURCE_TYPE_ITEMS],
        storage_mappings=[dict(item) for item in _SOURCE_STORAGE_MAPPINGS],
    ).model_dump(mode="json")


_STORAGE_TO_DISPLAY = {
    mapping["storage_value"]: (
        mapping["display_code"],
        mapping["display_label"],
    )
    for mapping in _SOURCE_STORAGE_MAPPINGS
}
_DISPLAY_LABELS = {item["code"]: item["label"] for item in _SOURCE_TYPE_ITEMS}


def resolve_display_source_type(storage_value: str | None) -> tuple[str, str]:
    """将存储层信源类型映射为原型展示字典 code/label。"""
    if storage_value:
        normalized = storage_value.strip().lower()
        if normalized in _STORAGE_TO_DISPLAY:
            return _STORAGE_TO_DISPLAY[normalized]
        if normalized in _DISPLAY_LABELS:
            return normalized, _DISPLAY_LABELS[normalized]
    return "other", _DISPLAY_LABELS["other"]


def clear_molizhishu_regions_cache() -> None:
    """清空模力指数区域列表本地缓存（测试用）。"""
    _regions_cache["expires_at"] = 0.0
    _regions_cache["payload"] = None


def list_molizhishu_regions() -> dict[str, Any]:
    """代理模力指数免鉴权 city-info 接口，并做本地短缓存。"""
    cached = _get_cached_molizhishu_regions()
    if cached is not None:
        return cached
    upstream = _fetch_molizhishu_regions_upstream()
    items = _normalize_molizhishu_regions(upstream)
    payload = MolizhishuRegionsOut(items=items).model_dump(mode="json")
    _store_molizhishu_regions_cache(payload)
    return payload


def _get_cached_molizhishu_regions() -> dict[str, Any] | None:
    expires_at = float(_regions_cache.get("expires_at") or 0.0)
    if expires_at > time.monotonic():
        payload = _regions_cache.get("payload")
        if isinstance(payload, dict):
            return payload
    return None


def _store_molizhishu_regions_cache(payload: dict[str, Any]) -> None:
    ttl = max(int(settings.MOLIZHISHU_REGIONS_CACHE_SECONDS), 0)
    _regions_cache["payload"] = payload
    _regions_cache["expires_at"] = time.monotonic() + ttl if ttl else 0.0


def _fetch_molizhishu_regions_upstream() -> dict[str, Any]:
    url = settings.MOLIZHISHU_REGIONS_URL.strip()
    if not url:
        raise BusinessException(
            code=50210,
            message="模力指数区域列表暂不可用，请稍后重试",
        )
    timeout = max(float(settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS), 1.0)
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(url)
    except httpx.TimeoutException as exc:
        raise BusinessException(
            code=50210,
            message="模力指数区域列表请求超时，请稍后重试",
        ) from exc
    except httpx.RequestError as exc:
        raise BusinessException(
            code=50210,
            message="模力指数区域列表暂不可用，请稍后重试",
        ) from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise BusinessException(
            code=50210,
            message="模力指数区域列表返回无效响应",
        ) from exc
    if not isinstance(data, dict):
        raise BusinessException(
            code=50210,
            message="模力指数区域列表返回无效响应",
        )
    if response.status_code >= 400 or data.get("success") is not True or data.get("code") != 200:
        message = str(data.get("message") or data.get("msg") or "模力指数区域列表暂不可用")
        raise BusinessException(code=50210, message=message)
    return data


def _normalize_molizhishu_regions(upstream: dict[str, Any]) -> list[dict[str, str]]:
    raw_items = upstream.get("data")
    if not isinstance(raw_items, list):
        raise BusinessException(
            code=50210,
            message="模力指数区域列表返回无效数据",
        )

    items: list[dict[str, str]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        province = entry.get("province")
        region_codes = entry.get("regionCode")
        if not isinstance(province, str) or not province.strip():
            continue
        if not isinstance(region_codes, list) or not region_codes:
            continue
        region_code = region_codes[0]
        if not isinstance(region_code, str) or not region_code.strip():
            continue
        items.append(
            {
                "province": province.strip(),
                "region_code": region_code.strip(),
            }
        )

    if not items:
        raise BusinessException(
            code=50210,
            message="模力指数区域列表为空",
        )
    return items

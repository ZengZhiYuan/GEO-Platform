"""AI 平台配置服务。"""

import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import AIPlatform
from app.geo_monitoring.repositories import platforms as platform_repo
from app.geo_monitoring.schemas import AIPlatformUpdate

OFFICIAL_PLATFORMS = (
    {
        "platform_code": "doubao",
        "platform_name": "豆包",
        "adapter_type": "openai_compatible",
    },
    {
        "platform_code": "qwen",
        "platform_name": "通义千问",
        "adapter_type": "openai_compatible",
    },
    {
        "platform_code": "yuanbao",
        "platform_name": "腾讯元宝",
        "adapter_type": "tencent",
    },
    {
        "platform_code": "deepseek",
        "platform_name": "DeepSeek",
        "adapter_type": "openai_compatible",
    },
    {
        "platform_code": "kimi",
        "platform_name": "Kimi",
        "adapter_type": "openai_compatible",
    },
)

# 历史 Aidso 平台映射：不再写入 DEFAULT_PLATFORMS 种子；仅用于历史 Run 与 AIDSO_ENABLED 续跑
AIDSO_PLATFORM_MAPPINGS = {
    "aidso_doubao_web": {"aidso_name": "DB", "platform_name": "豆包 Web 端"},
    "aidso_doubao_app": {"aidso_name": "DOUBA", "platform_name": "豆包 App 端"},
    "aidso_deepseek_web": {"aidso_name": "DP", "platform_name": "DeepSeek Web 端"},
    "aidso_deepseek_app": {"aidso_name": "DPA", "platform_name": "DeepSeek App 端"},
    "aidso_kimi_web": {"aidso_name": "KIMI", "platform_name": "Kimi Web 端"},
    "aidso_yuanbao_web": {"aidso_name": "TXYB", "platform_name": "元宝 Web 端"},
    "aidso_yuanbao_app": {"aidso_name": "TXYBA", "platform_name": "元宝 App 端"},
    "aidso_qwen_web": {"aidso_name": "TYQW", "platform_name": "千问 Web 端"},
    "aidso_qwen_app": {"aidso_name": "TYQWA", "platform_name": "千问 App 端"},
    "aidso_baidu_web": {"aidso_name": "BDAI", "platform_name": "百度 AI"},
    "aidso_douyin_web": {"aidso_name": "DYAI", "platform_name": "抖音 AI"},
    "aidso_wenxin_web": {"aidso_name": "WXYY", "platform_name": "文心一言"},
}

AIDSO_PLATFORMS = tuple(
    {
        "platform_code": code,
        "platform_name": item["platform_name"],
        "adapter_type": "aidso",
        "model_name": f"aidso:{item['aidso_name']}",
        "search_enabled": True,
        "citation_supported": True,
        "extra_config": {"aidso_name": item["aidso_name"]},
    }
    for code, item in AIDSO_PLATFORM_MAPPINGS.items()
)

_MOLIZHISHU_SEARCH_MODES = ("standard", "search")
_MOLIZHISHU_REASONING_SEARCH_MODES = ("standard", "reasoning", "search", "reasoning_search")

MOLIZHISHU_PLATFORM_MAPPINGS = {
    "molizhishu_deepseek_web": {
        "molizhishu_platform": "deepseek",
        "platform_name": "DeepSeek 网页端",
        "base_platform": "deepseek",
        "endpoint_type": "web",
        "default_mode": "reasoning_search",
        "supported_modes": _MOLIZHISHU_REASONING_SEARCH_MODES,
    },
    "molizhishu_deepseek_mobile": {
        "molizhishu_platform": "deepseek_mobile",
        "platform_name": "DeepSeek 手机端",
        "base_platform": "deepseek",
        "endpoint_type": "app",
        "default_mode": "reasoning_search",
        "supported_modes": _MOLIZHISHU_REASONING_SEARCH_MODES,
    },
    "molizhishu_doubao_web": {
        "molizhishu_platform": "doubao",
        "platform_name": "豆包网页端",
        "base_platform": "doubao",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_doubao_mobile": {
        "molizhishu_platform": "doubao_mobile",
        "platform_name": "豆包手机端",
        "base_platform": "doubao",
        "endpoint_type": "app",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_yuanbao_web": {
        "molizhishu_platform": "yuanbao",
        "platform_name": "腾讯元宝",
        "base_platform": "yuanbao",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_kimi_web": {
        "molizhishu_platform": "kimi",
        "platform_name": "Kimi",
        "base_platform": "kimi",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_qianwen_web": {
        "molizhishu_platform": "qianwen",
        "platform_name": "通义千问",
        "base_platform": "qianwen",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_quark_web": {
        "molizhishu_platform": "quark",
        "platform_name": "夸克 AI",
        "base_platform": "quark",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_baiduai_web": {
        "molizhishu_platform": "baiduai",
        "platform_name": "百度 AI+",
        "base_platform": "baiduai",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_weibo_zhisou_web": {
        "molizhishu_platform": "weibo_zhisou",
        "platform_name": "微博智搜",
        "base_platform": "weibo_zhisou",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
    "molizhishu_wenxinyiyan_web": {
        "molizhishu_platform": "wenxinyiyan",
        "platform_name": "文心一言",
        "base_platform": "wenxinyiyan",
        "endpoint_type": "web",
        "default_mode": "search",
        "supported_modes": _MOLIZHISHU_SEARCH_MODES,
    },
}

MOLIZHISHU_PLATFORMS = tuple(
    {
        "platform_code": code,
        "platform_name": item["platform_name"],
        "adapter_type": "molizhishu",
        "model_name": f"molizhishu:{item['molizhishu_platform']}",
        "search_enabled": True,
        "citation_supported": True,
        "extra_config": {
            "molizhishu_platform": item["molizhishu_platform"],
            "base_platform": item["base_platform"],
            "endpoint_type": item["endpoint_type"],
            "default_mode": item["default_mode"],
            "supported_modes": list(item["supported_modes"]),
        },
    }
    for code, item in MOLIZHISHU_PLATFORM_MAPPINGS.items()
)

DEFAULT_PLATFORMS = (*OFFICIAL_PLATFORMS, *MOLIZHISHU_PLATFORMS)

PLATFORM_CODE_MAX_LENGTH = 32
_PLATFORM_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_]+$")

MolizhishuPlatformMapping = dict[str, str | tuple[str, ...]]


def _coerce_extra_config(extra_config: dict[str, Any] | None) -> dict[str, Any]:
    return extra_config if isinstance(extra_config, dict) else {}


def _normalize_supported_modes(value: Any, default_mode: str) -> tuple[str, ...]:
    if isinstance(value, (list, tuple, set)):
        modes = tuple(str(item).strip() for item in value if str(item).strip())
    else:
        modes = ()
    if modes:
        return modes
    if default_mode in {"reasoning", "reasoning_search"}:
        return _MOLIZHISHU_REASONING_SEARCH_MODES
    return _MOLIZHISHU_SEARCH_MODES


def _molizhishu_provider_code(platform: AIPlatform, extra_config: dict[str, Any]) -> str:
    configured = extra_config.get("molizhishu_platform")
    if configured is not None and str(configured).strip():
        return str(configured).strip()
    model_name = (platform.model_name or "").strip()
    if model_name.startswith("molizhishu:"):
        return model_name.split(":", 1)[1].strip()
    return platform.platform_code.removeprefix("molizhishu_")


def serialize_molizhishu_platform_mapping(platform: AIPlatform) -> MolizhishuPlatformMapping:
    """从 geo_ai_platform 行构建模力指数 provider 映射。"""
    extra = _coerce_extra_config(platform.extra_config)
    default_mode = str(extra.get("default_mode") or "search").strip() or "search"
    provider_code = _molizhishu_provider_code(platform, extra)
    return {
        "molizhishu_platform": provider_code,
        "platform_name": platform.platform_name,
        "base_platform": str(extra.get("base_platform") or provider_code).strip(),
        "endpoint_type": str(extra.get("endpoint_type") or "web").strip(),
        "default_mode": default_mode,
        "supported_modes": _normalize_supported_modes(
            extra.get("supported_modes"), default_mode
        ),
    }


def load_molizhishu_platform_mappings(
    db: Session,
    *,
    enabled: bool | None = None,
) -> dict[str, MolizhishuPlatformMapping]:
    """按 geo_ai_platform 表动态加载模力指数平台映射。"""
    platforms = platform_repo.list_all_platforms(db, enabled=enabled)
    return {
        platform.platform_code: serialize_molizhishu_platform_mapping(platform)
        for platform in platforms
        if platform.adapter_type == "molizhishu"
    }


def fetch_molizhishu_available_models() -> list[dict[str, Any]]:
    """调用模力指数远程接口获取可用模型列表。"""
    from app.geo_monitoring.adapters.molizhishu import get_available_models

    return get_available_models()


def _remote_model_identity(model: dict[str, Any]) -> tuple[str, str, str, str]:
    model_code = str(model["modelCode"]).strip()
    client_type = str(model.get("clientType") or "").strip().lower()
    is_mobile = client_type == "mobile" or model_code.endswith("_mobile")
    if is_mobile:
        platform_code = f"molizhishu_{model_code}"
        endpoint_type = "app"
        base_platform = (
            model_code[: -len("_mobile")]
            if model_code.endswith("_mobile")
            else model_code
        )
    else:
        platform_code = f"molizhishu_{model_code}_web"
        endpoint_type = "web"
        base_platform = model_code
    return platform_code, base_platform, endpoint_type, model_code


def _is_valid_platform_code(platform_code: str) -> bool:
    if not platform_code or len(platform_code) > PLATFORM_CODE_MAX_LENGTH:
        return False
    return _PLATFORM_CODE_PATTERN.fullmatch(platform_code) is not None


def _build_remote_sync_extra_config(
    *,
    model: dict[str, Any],
    platform_code: str,
    base_platform: str,
    endpoint_type: str,
    model_code: str,
    existing_extra: dict[str, Any] | None = None,
    is_new_platform: bool = False,
) -> dict[str, Any]:
    extra = dict(existing_extra or {})
    extra.update(
        {
            "molizhishu_platform": model_code,
            "base_platform": base_platform,
            "endpoint_type": endpoint_type,
            "provider_description": str(model.get("description") or ""),
            "provider_client_type": str(model.get("clientType") or "").strip() or None,
            "remote_available": True,
            "provider_synced": True,
        }
    )
    mapping = MOLIZHISHU_PLATFORM_MAPPINGS.get(platform_code)
    if is_new_platform:
        extra.setdefault("default_mode", "reasoning_search")
        extra.setdefault("supported_modes", list(_MOLIZHISHU_REASONING_SEARCH_MODES))
    elif mapping:
        extra.setdefault("default_mode", mapping["default_mode"])
        extra.setdefault("supported_modes", list(mapping["supported_modes"]))
    else:
        extra.setdefault("default_mode", "reasoning_search")
        extra.setdefault("supported_modes", list(_MOLIZHISHU_REASONING_SEARCH_MODES))
    return extra


def sync_molizhishu_platforms(
    db: Session, remote_models: list[dict[str, Any]]
) -> set[str]:
    """将模力指数远程模型列表同步到本地 AIPlatform 表，返回本次新写入的平台编码。"""
    synced_codes: set[str] = set()
    newly_created: set[str] = set()
    for model in remote_models:
        platform_code, base_platform, endpoint_type, model_code = _remote_model_identity(
            model
        )
        if not _is_valid_platform_code(platform_code):
            continue
        synced_codes.add(platform_code)
        platform_name = str(model["modelName"]).strip()
        model_name = f"molizhishu:{model_code}"
        existing = platform_repo.get_by_code(db, platform_code)
        if existing is None:
            extra_config = _build_remote_sync_extra_config(
                model=model,
                platform_code=platform_code,
                base_platform=base_platform,
                endpoint_type=endpoint_type,
                model_code=model_code,
                is_new_platform=True,
            )
            db.add(
                AIPlatform(
                    platform_code=platform_code,
                    platform_name=platform_name,
                    adapter_type="molizhishu",
                    model_name=model_name,
                    search_enabled=True,
                    citation_supported=True,
                    enabled=True,
                    extra_config=extra_config,
                )
            )
            newly_created.add(platform_code)
            continue

        if existing.adapter_type != "molizhishu":
            continue

        existing.platform_name = platform_name
        existing.model_name = model_name
        existing.extra_config = _build_remote_sync_extra_config(
            model=model,
            platform_code=platform_code,
            base_platform=base_platform,
            endpoint_type=endpoint_type,
            model_code=model_code,
            existing_extra=_coerce_extra_config(existing.extra_config),
        )

    for platform in platform_repo.list_molizhishu_platforms(db):
        extra = dict(_coerce_extra_config(platform.extra_config))
        if not extra.get("provider_synced"):
            continue
        if platform.platform_code in synced_codes:
            continue
        extra["remote_available"] = False
        extra["provider_synced"] = True
        platform.extra_config = extra

    db.commit()
    return newly_created


def refresh_molizhishu_platform_catalog(db: Session) -> set[str]:
    """先拉取远程模型列表，再写入本地 AIPlatform，返回本次新写入的平台编码。"""
    remote_models = fetch_molizhishu_available_models()
    return sync_molizhishu_platforms(db, remote_models)


# 按平台编码查询 AI 平台，不存在则抛业务异常
def get_platform(db: Session, platform_code: str) -> AIPlatform:
    platform = platform_repo.get_by_code(db, platform_code)
    if platform is None:
        raise BusinessException(message="AI 平台不存在", code=40400)
    return platform


# 分页列出 AI 平台配置
def list_platforms(
    db: Session,
    *,
    page: int,
    page_size: int,
    enabled: bool | None = None,
) -> tuple[list[AIPlatform], int]:
    return platform_repo.list_platforms(
        db, page=page, page_size=page_size, enabled=enabled
    )


# 更新 AI 平台配置字段
def update_platform(
    db: Session, platform_code: str, payload: AIPlatformUpdate
) -> AIPlatform:
    platform = get_platform(db, platform_code)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(platform, field, value)
    db.commit()
    db.refresh(platform)
    return platform

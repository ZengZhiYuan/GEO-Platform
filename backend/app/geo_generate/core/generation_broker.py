"""生成域 Dramatiq broker 可用性预检。"""

from __future__ import annotations

import dramatiq

from app.core.config import get_settings
from app.core.exceptions import BusinessException

_ALLOWED_GENERATION_BROKERS = frozenset({"stub", "redis"})


def ensure_generation_broker_available() -> None:
    """生成分发器不可用时抛 50343。

    判定：settings.DRAMATIQ_BROKER 属于 stub|redis，且 dramatiq.get_broker() 非 None。
    """
    broker_name = (get_settings().DRAMATIQ_BROKER or "").strip().lower()
    if broker_name not in _ALLOWED_GENERATION_BROKERS or dramatiq.get_broker() is None:
        raise BusinessException(
            message="生成分发器不可用",
            code=50343,
            status_code=503,
        )

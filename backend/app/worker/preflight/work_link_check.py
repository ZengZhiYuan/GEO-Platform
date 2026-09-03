"""链接检查 Worker 专用 preflight。

设计 §6 / §12：``worker-work-link-check`` 容器启动命令必须先执行本 preflight，
无论 ``WORK_TRACKING_LINK_CHECK_ENABLED`` 是否开启，都先严格校验宿主机
防火墙就绪契约（``/run/link-check-firewall/firewall.ready``，由 Compose 只读
bind 宿主 ``/etc/link-check-proxy/firewall.ready``）；链接检查开启时再实际
读取并校验 deadline 密钥文件。任一失败（退出码 2）则不启动 Dramatiq 消费
进程，主机重启后旧 boot ID 契约自动失效，Worker 保持 fail-closed 直到
systemd 恢复规则并刷新就绪文件。只有该 Worker 与代理挂载密钥 secret；
API、scheduler 与其他 Worker 可安全导入 Actor 或本模块投递消息，import 不
读取任何文件——只有显式调用 ``validate_work_link_check_worker_runtime`` 或
``main`` 才读取就绪契约与密钥文件。

``app.core.config`` 在 import 时会立即构造全局 ``Settings``（模块底部
``SettingsProxy(get_settings())``），配置非法时 import 即抛错。因此本模块
在模块级不导入 config，而是在 ``main`` 内部延迟导入：保证容器入口
``python -m app.worker.preflight.work_link_check`` 对已知配置错误统一走
退出码 2，而不是 import 阶段裸 traceback 退出码 1。
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from pydantic import ValidationError

from app.geo_monitoring.services.work_link_firewall_ready import (
    load_firewall_ready_contract,
)
from app.geo_monitoring.services.work_link_proxy_deadline import (
    DeadlineKeyRing,
    load_deadline_key_ring,
)

if TYPE_CHECKING:
    from app.core.config import Settings


def _sanitized_settings_errors(exc: ValidationError) -> str:
    """只取字段位置与错误描述，丢弃 pydantic 完整输入 dict（可能含密钥值）。"""
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
        for error in exc.errors()
    )


def validate_work_link_check_worker_runtime(
    settings: Settings,
) -> DeadlineKeyRing | None:
    """校验链接检查 Worker 的运行前置条件（设计 §6，顺序即安全不变量 1）。

    1. 宿主机防火墙就绪契约：无论业务开关是否开启，先严格校验
       ``WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE``（契约缺失、过期、
       格式错误、backend/版本/拓扑不符均 fail-closed）；
    2. 链接检查关闭：不读取任何文件，直接返回 ``None``；
    3. 开启时：``WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE`` 必须非空，
       且文件可读、格式合法（复用 deadline key ring loader，严格按设计 §6.4）；
    4. 所有失败均抛 ``ValueError``（含 ``FirewallReadyError`` /
       ``DeadlineKeyRingError``），异常文本不回显路径值与密钥内容。

    成功时返回 ``DeadlineKeyRing``，供启动方复用 active key 构造签名头。
    """
    load_firewall_ready_contract(
        settings.WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE
    )

    if not settings.WORK_TRACKING_LINK_CHECK_ENABLED:
        return None

    key_file = settings.WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE
    if not key_file:
        raise ValueError(
            "WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE is required "
            "when WORK_TRACKING_LINK_CHECK_ENABLED=true"
        )
    return load_deadline_key_ring(key_file)


def main(settings: Settings | None = None) -> int:
    """容器启动 preflight 入口；已知配置错误返回退出码 2。

    错误输出只含字段与规则描述，不含任何密钥内容：

    - ``ValidationError``（Settings 构造失败）只输出字段与错误摘要，丢弃
      pydantic 完整输入 dict（可能含 API Key 等密钥值）；
    - ``ValueError`` 覆盖 deadline key ring 解析错误（``DeadlineKeyRingError``）
      与 loader 裸 ``ValueError``，Task 1 保证其文本不回显输入与 secret。
    """
    try:
        if settings is None:
            from app.core.config import get_settings

            settings = get_settings()
        validate_work_link_check_worker_runtime(settings)
    except ValidationError as exc:
        # pydantic 错误文本含完整输入 dict（可能含 API Key 等密钥值），只输出摘要
        print(
            f"work link check worker preflight failed: settings invalid "
            f"({_sanitized_settings_errors(exc)})",
            file=sys.stderr,
        )
        return 2
    except ValueError as exc:
        print(f"work link check worker preflight failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

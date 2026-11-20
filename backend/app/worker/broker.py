"""Dramatiq broker 配置。"""

from __future__ import annotations

import logging
import os

import dramatiq
from dramatiq.brokers.redis import RedisBroker
from dramatiq.brokers.stub import StubBroker

from app.core.config import settings

logger = logging.getLogger(__name__)


# 根据配置创建 Dramatiq 消息代理（Redis 或内存 Stub）。
def create_broker() -> dramatiq.Broker:
    if settings.DRAMATIQ_BROKER == "stub":
        broker = StubBroker()
        broker.emit_after("process_boot")
        return broker
    return RedisBroker(url=settings.REDIS_URL)


broker = create_broker()
dramatiq.set_broker(broker)

# 在 create_broker() 之后注册：StubBroker 的 import 期 process_boot 不会触发本中间件。
from app.worker.id_generator_middleware import IdGeneratorMiddleware  # noqa: E402
from app.observability.worker_metrics import (  # noqa: E402
    WORKER_PROCESS_ENV,
    attach_worker_metrics_middleware,
)

broker.add_middleware(IdGeneratorMiddleware())
# Prometheus 中间件只挂载，不启动 HTTP 服务：exposition server 由 Dramatiq
# CLI 在 worker 子进程 boot 后按 middleware.forks 启动。只有 Compose Worker
# 入口（wrapper 设置 GEO_DRAMATIQ_WORKER=1）才挂载，避免 API/scheduler 导入
# broker 后因缺少 process_boot 初始化而在 enqueue 时刷错误日志。
if os.getenv(WORKER_PROCESS_ENV) == "1":
    attach_worker_metrics_middleware(broker)
elif settings.WORKER_METRICS_ENABLED:
    logger.info(
        "WORKER_METRICS_ENABLED ignored outside the worker entrypoint; "
        "start workers via app.observability.worker_metrics_bootstrap"
    )

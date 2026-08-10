"""Dramatiq 子进程号段游标生命周期中间件。"""

from __future__ import annotations

import dramatiq

from app.core.database import SessionLocal
from app.core.id_generator_runtime import initialize_id_generator, shutdown_id_generator


class IdGeneratorMiddleware(dramatiq.Middleware):
    """仅在 worker 子进程 boot 后初始化；父进程 import 不领取号段。"""

    def after_process_boot(self, broker: dramatiq.Broker) -> None:  # noqa: ARG002
        initialize_id_generator(SessionLocal)

    def before_worker_shutdown(
        self,
        broker: dramatiq.Broker,  # noqa: ARG002
        worker: object,  # noqa: ARG002
    ) -> None:
        # dramatiq 无 before_process_shutdown；在 worker 进程关闭前释放游标。
        shutdown_id_generator()

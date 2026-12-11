"""Compose Worker 的 ``python -m`` 入口。

实际逻辑在 :func:`app.observability.worker_metrics.main`：清理本实例的
Prometheus multiprocess 目录一次，然后 ``exec`` 原 Dramatiq 命令。本模块只
提供稳定的模块名，避免 Compose 命令依赖内部实现文件命名。
"""

from __future__ import annotations

from app.observability.worker_metrics import main

if __name__ == "__main__":
    raise SystemExit(main())

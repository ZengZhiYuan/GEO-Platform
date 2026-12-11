"""Dramatiq Worker 原生 Prometheus 中间件接入与 multiprocess 目录生命周期。

Dramatiq 2.x 的 ``Prometheus`` 中间件在 worker 子进程 ``process_boot`` 时读取
``dramatiq_prom_db`` / ``dramatiq_prom_host`` / ``dramatiq_prom_port`` 并导入
``prometheus_client``。因此环境变量必须在中间件模块导入、进程启动前设置。

目录清理只允许在整个 Worker 实例启动前执行一次：生产 Compose 用
``python -m app.observability.worker_metrics_bootstrap dramatiq ...`` 作为
入口；Dramatiq 子进程导入 broker 时只挂中间件，不再清理目录，避免多个子进程
互相删除正在写入的 mmap 文件。
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

_READY_ENV = "GEO_WORKER_METRICS_DIR_READY"
_SERVICE_ENV = "GEO_WORKER_SERVICE_NAME"
#: Compose 入口在 exec dramatiq 前设置；API/scheduler 不得继承该标记。
WORKER_PROCESS_ENV = "GEO_DRAMATIQ_WORKER"
_ALLOWED_FILE_PATTERN = re.compile(
    r"^(counter|gauge|histogram|summary)_.*\.db$|.*\.db\.tmp$"
)


def worker_metrics_dir() -> Path:
    """本 Worker 服务/副本独占的 multiprocess 目录。"""
    from app.core.config import settings

    configured = (settings.WORKER_METRICS_DB_DIR or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    service = (os.getenv(_SERVICE_ENV) or "default").strip() or "default"
    safe_service = re.sub(r"[^A-Za-z0-9_.-]", "_", service)
    return Path(tempfile.gettempdir()) / "geo-dramatiq-prometheus" / safe_service


def clean_metrics_dir(path: Path) -> int:
    """删除本实例目录中 Prometheus multiprocess 文件，保留无关文件。

    只在整个实例启动前调用；不删除目录本身，不清理其他服务目录。
    """
    resolved = path.expanduser().resolve()
    if resolved == Path(resolved.anchor):
        raise ValueError("refusing to clean filesystem root")
    if resolved == Path.home().resolve():
        raise ValueError("refusing to clean user home directory")
    resolved.mkdir(parents=True, exist_ok=True)
    removed = 0
    for entry in resolved.iterdir():
        if not entry.is_file():
            continue
        if not _ALLOWED_FILE_PATTERN.match(entry.name):
            logger.warning(
                "worker metrics dir contains unexpected file, keeping it: %s",
                entry,
            )
            continue
        try:
            entry.unlink()
        except FileNotFoundError:
            continue
        removed += 1
    return removed


def prepare_worker_metrics_environment(*, clean: bool = True) -> Path:
    """设置中间件读取的进程环境；返回实际目录。

    ``clean=True`` 只用于实例启动入口（wrapper）；broker import 路径必须传
    ``clean=False``，避免子进程重复清理。
    """
    path = worker_metrics_dir()
    if clean and os.environ.get(_READY_ENV) != "1":
        removed = clean_metrics_dir(path)
        if removed:
            logger.info(
                "cleaned %d stale dramatiq prometheus files from %s",
                removed,
                path,
            )
        os.environ[_READY_ENV] = "1"
    else:
        path.mkdir(parents=True, exist_ok=True)

    from app.core.config import settings

    os.environ["dramatiq_prom_db"] = str(path)
    os.environ["dramatiq_prom_host"] = settings.WORKER_METRICS_HOST
    os.environ["dramatiq_prom_port"] = str(settings.WORKER_METRICS_PORT)
    os.environ[WORKER_PROCESS_ENV] = "1"
    return path


def attach_worker_metrics_middleware(broker) -> bool:
    """按配置挂载 Dramatiq 原生 Prometheus 中间件；不启动 HTTP 服务。"""
    from app.core.config import settings

    if not settings.WORKER_METRICS_ENABLED:
        return False
    if settings.DRAMATIQ_BROKER.strip().lower() == "stub":
        logger.warning(
            "WORKER_METRICS_ENABLED ignored for stub broker; "
            "no metrics port will be opened"
        )
        return False

    db_dir = prepare_worker_metrics_environment(clean=False)
    # 只检查模块可发现性，绝不在此处 import prometheus_client：它会根据
    # PROMETHEUS_MULTIPROC_DIR 是否已设置决定单进程/多进程实现，必须留给
    # Dramatiq 在子进程 process_boot 后首次导入。
    if importlib.util.find_spec("prometheus_client") is None:
        raise RuntimeError(
            "WORKER_METRICS_ENABLED=true requires prometheus-client; "
            "install dramatiq[prometheus] or prometheus-client"
        )
    if "prometheus_client" in sys.modules:
        raise RuntimeError(
            "prometheus_client was imported before Dramatiq process_boot; "
            "worker metrics would silently fall back to single-process mode. "
            "Do not import prometheus_client in worker modules."
        )

    module = sys.modules.get("dramatiq.middleware.prometheus")
    if module is None:
        module = importlib.import_module("dramatiq.middleware.prometheus")
    module_db_path = Path(getattr(module, "DB_PATH", "")).expanduser().resolve()
    if module_db_path != db_dir:
        raise RuntimeError(
            "dramatiq prometheus middleware was already imported with a "
            f"different DB_PATH ({module_db_path}); "
            "ensure dramatiq_prom_db is set before importing the broker"
        )
    prometheus_middleware = module.Prometheus
    broker.add_middleware(prometheus_middleware())
    logger.info(
        "dramatiq prometheus middleware enabled dir=%s host=%s port=%s",
        db_dir,
        settings.WORKER_METRICS_HOST,
        settings.WORKER_METRICS_PORT,
    )
    return True


def main(argv: list[str] | None = None) -> int:
    """Compose 入口：清理本实例目录一次，然后 exec 原 Dramatiq 命令。"""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        print(
            "usage: python -m app.observability.worker_metrics_bootstrap "
            "<command> [args...]",
            file=sys.stderr,
        )
        return 2

    from app.core.config import settings

    if settings.WORKER_METRICS_ENABLED and settings.DRAMATIQ_BROKER.strip().lower() != "stub":
        try:
            path = prepare_worker_metrics_environment(clean=True)
        except Exception:
            logger.exception(
                "failed to prepare worker metrics directory; refusing to start"
            )
            return 1
        logger.info(
            "worker metrics bootstrap prepared dir=%s service=%s",
            path,
            os.getenv(_SERVICE_ENV) or "default",
        )
    else:
        logger.info("worker metrics disabled; starting command without metrics")

    os.execvp(args[0], args)
    return 0  # pragma: no cover - exec never returns

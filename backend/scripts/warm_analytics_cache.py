"""首次预热：为 active 项目投递 analytics cache warm 任务。

用法（在 backend/ 目录下，使用 .venv）::

    .venv\\Scripts\\python.exe scripts\\warm_analytics_cache.py
    .venv\\Scripts\\python.exe scripts\\warm_analytics_cache.py --dry-run

仅查询 active、未删除且 ``tenant_id`` 合法的项目，对每个项目取最新未删除
Run 作为 ``trigger_run_id``，调用 ``warm_project_analytics.send``。
不直接计算缓存、不调用 Provider / LLM。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

# 允许以 `python scripts/warm_analytics_cache.py` 直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.models import MonitorProject, MonitorRun  # noqa: E402
from app.worker import broker as _broker  # noqa: E402, F401
from app.worker.actors.analytics_cache import warm_project_analytics  # noqa: E402


def list_warm_targets(db: Session) -> list[tuple[int, int]]:
    """返回 (project_id, trigger_run_id)；无可用 Run 的项目跳过。"""
    project_ids = list(
        db.execute(
            select(MonitorProject.id)
            .where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
                MonitorProject.tenant_id.is_not(None),
            )
            .order_by(MonitorProject.id.asc())
        ).scalars()
    )

    targets: list[tuple[int, int]] = []
    for project_id in project_ids:
        run_id = db.execute(
            select(MonitorRun.id)
            .where(
                MonitorRun.project_id == project_id,
                MonitorRun.is_deleted.is_(False),
            )
            .order_by(MonitorRun.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if run_id is None:
            continue
        targets.append((int(project_id), int(run_id)))
    return targets


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Enqueue analytics cache warm jobs for active projects"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列出将入队的项目，不投递消息",
    )
    args = parser.parse_args()

    with SessionLocal() as db:
        targets = list_warm_targets(db)

    print(f"warm targets: {len(targets)}")
    for project_id, trigger_run_id in targets:
        if args.dry_run:
            print(
                f"  [dry-run] project_id={project_id} trigger_run_id={trigger_run_id}"
            )
            continue
        warm_project_analytics.send(project_id, trigger_run_id)
        print(f"  enqueued project_id={project_id} trigger_run_id={trigger_run_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

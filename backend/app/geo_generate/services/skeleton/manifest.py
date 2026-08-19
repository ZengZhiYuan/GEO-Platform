"""分类完成屏障后的四维 combo 清单生成。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton.dimensions import build_dimension_task_rows

logger = logging.getLogger(__name__)
_MANIFEST_VERSION = "skeleton_dimensions_v1"


def _identity(row: SkeletonTask) -> tuple:
    return (
        str(row.analysis_dimension),
        row.normalized_domain,
        row.article_type_code,
    )


def ensure_dimension_combo_manifest(
    session_factory: Callable[[], Session],
    run_id: int,
    *,
    now: datetime,
) -> list[int]:
    """分类全终态后创建四维清单；未到屏障或已终态时不提前收敛。"""
    db = session_factory()
    try:
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None or run.is_deleted or run.status != "running":
            db.rollback()
            return []
        if tasks_repo.has_non_terminal_classification(db, run_id=run_id):
            db.rollback()
            return []

        existing_rows = list(
            db.execute(
                select(SkeletonTask).where(
                    SkeletonTask.run_id == run_id,
                    SkeletonTask.kind == "combo",
                    SkeletonTask.is_deleted.is_(False),
                )
            ).scalars()
        )
        if (
            (run.params or {}).get("dimension_manifest_version") == _MANIFEST_VERSION
            and run.combo_total > 0
            and len(existing_rows) == int(run.combo_total)
        ):
            pending_ids = [
                int(task.id) for task in existing_rows if task.status == "pending"
            ]
            db.rollback()
            return pending_ids

        classification_tasks = list(
            db.execute(
                select(SkeletonTask).where(
                    SkeletonTask.run_id == run_id,
                    SkeletonTask.kind == "classification",
                    SkeletonTask.is_deleted.is_(False),
                )
            ).scalars()
        )
        snapshots = {
            str(task.normalized_domain): dict(task.input_snapshot or {})
            for task in classification_tasks
            if task.normalized_domain
        }
        classifications = list(
            db.execute(
                select(SkeletonUrlClassification).where(
                    SkeletonUrlClassification.run_id == run_id,
                    SkeletonUrlClassification.is_deleted.is_(False),
                )
            ).scalars()
        )
        candidate_rows = build_dimension_task_rows(
            run_id=run_id,
            tenant_id=run.tenant_id,
            params=dict(run.params or {}),
            classification_rows=classifications,
            classification_snapshots=snapshots,
            now=now,
        )
        existing = {_identity(row) for row in existing_rows}
        pending_rows = [
            row
            for row in candidate_rows
            if (
                row["analysis_dimension"],
                row["normalized_domain"],
                row["article_type_code"],
            )
            not in existing
        ]
        try:
            created = tasks_repo.insert_combo_tasks(db, pending_rows) if pending_rows else []
        except IntegrityError:
            # 并发 callback 以数据库唯一索引为最终防线；本次事务没有分类写入，
            # 回滚后读取已提交清单即可，下一次 reconciliation 会负责投递。
            db.rollback()
            return _existing_combo_ids(session_factory, run_id)

        # 同一短事务内读取当前 run 的 combo 行，作为父 run 的唯一总数来源。
        total = len(
            list(
                db.execute(
                    select(SkeletonTask.id).where(
                        SkeletonTask.run_id == run_id,
                        SkeletonTask.kind == "combo",
                        SkeletonTask.is_deleted.is_(False),
                    )
                ).scalars()
            )
        )
        run.combo_total = total
        run.params = {
            **dict(run.params or {}),
            "dimension_manifest_version": _MANIFEST_VERSION,
        }
        db.flush()
        skeleton_repo.try_finalize_run(db, run_id=run_id, now=now)
        ids = [int(row.id) for row in created]
        db.commit()
        return ids
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _existing_combo_ids(
    session_factory: Callable[[], Session], run_id: int
) -> list[int]:
    db = session_factory()
    try:
        return [
            int(task.id)
            for task in db.execute(
                select(SkeletonTask).where(
                    SkeletonTask.run_id == run_id,
                    SkeletonTask.kind == "combo",
                    SkeletonTask.status == "pending",
                    SkeletonTask.is_deleted.is_(False),
                )
            ).scalars()
        ]
    finally:
        db.close()


__all__ = ["ensure_dimension_combo_manifest"]

"""骨架分析 Stage A 同步初始化：冻结分类 task 清单，不跑分类 LLM。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.timezone import now_store
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories.skeleton_tasks import create_classification_tasks
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.skeleton.citations import SourceGroup, load_top_source_groups

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PreparationResult:
    run_id: int
    status: Literal["running", "succeeded", "failed", "skipped"]
    source_count: int
    url_total: int
    elapsed_ms: int


@dataclass(frozen=True, slots=True)
class _ClaimedRun:
    project_id: int
    tenant_id: int | None
    window_start: datetime
    window_end: datetime
    top_n: int
    params: dict


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _dispatch_classification_task_ids(
    task_ids: Sequence[int],
    *,
    session_factory: Callable[[], Session] | None = None,
) -> None:
    from app.geo_generate.services.skeleton.dispatch import dispatch_task_ids
    from app.worker.actors.skeleton_analysis import (
        analyze_skeleton_combo,
        classify_skeleton_source,
    )

    factory = session_factory or SessionLocal
    dispatch_task_ids(
        factory,
        task_ids,
        send_classification=classify_skeleton_source.send,
        send_combo=analyze_skeleton_combo.send,
    )


def _log_preparation(
    *,
    run_id: int,
    project_id: int | None,
    trigger_type: str,
    source_count: int,
    url_total: int,
    elapsed_ms: int,
    status: str,
) -> None:
    logger.info(
        "[骨架分析] 同步初始化完成 run_id=%s project_id=%s trigger_type=%s "
        "source_count=%s url_total=%s elapsed_ms=%s status=%s",
        run_id,
        project_id,
        trigger_type,
        source_count,
        url_total,
        elapsed_ms,
        status,
    )


def _input_snapshot(source: SourceGroup) -> dict:
    return {
        "source_metrics": {
            "citation_count": source.citation_count,
            "prompt_coverage_count": source.prompt_coverage_count,
            "platform_coverage_count": source.platform_coverage_count,
            "run_coverage_count": source.run_coverage_count,
        },
        "project_metrics": {
            "prompt_coverage_count": source.project_prompt_coverage_count,
            "platform_coverage_count": source.project_platform_coverage_count,
            "run_coverage_count": source.project_run_coverage_count,
        },
        "urls": [
            {
                "url": item.url,
                "normalized_url": item.normalized_url,
                "title": item.title,
                "citation_count": item.citation_count,
                "prompt_coverage_count": item.prompt_coverage_count,
                "run_coverage_count": item.run_coverage_count,
                "ai_platform_counts": dict(item.ai_platform_counts),
                "quoted_texts": list(item.quoted_texts),
            }
            for item in source.urls
        ],
    }


def _classification_row(
    *,
    run: SkeletonAnalysisRun,
    source: SourceGroup,
    now: datetime,
) -> dict:
    return {
        "run_id": int(run.id),
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": source.normalized_domain,
        "site_name": source.site_name,
        "input_snapshot": _input_snapshot(source),
        "status": "pending",
        "next_dispatch_at": now,
    }


def _fail_stage_a(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    now: datetime,
    exc: BaseException,
) -> None:
    db = session_factory()
    try:
        skeleton_repo.fail_pending_run(
            db,
            run_id=run_id,
            error_summary=build_error_summary(
                message="stage_a_failed",
                stage="pipeline",
                exc=exc,
            ),
            completed_at=now,
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "[骨架分析] 标记 Stage A 失败出错 run_id=%s",
            run_id,
        )
    finally:
        db.close()


def prepare_skeleton_run(
    session_factory: Callable[[], Session] | None,
    run_id: int,
    *,
    dispatch: Callable[[Sequence[int]], None] | None = None,
    settings: Any | None = None,
    trigger_type: str = "manual",
) -> PreparationResult:
    factory = session_factory or SessionLocal
    started = time.monotonic()
    now = now_store()
    if dispatch is not None:
        send = dispatch
    else:

        def send(task_ids: Sequence[int]) -> None:
            _dispatch_classification_task_ids(task_ids, session_factory=factory)

    db = factory()
    try:
        claimed = skeleton_repo.claim_pending_run_for_preparation(
            db, run_id=run_id, started_at=now
        )
        if claimed is None:
            existing = db.get(SkeletonAnalysisRun, run_id)
            source_count = int(existing.source_count) if existing is not None else 0
            url_total = int(existing.url_total) if existing is not None else 0
            project_id = int(existing.project_id) if existing is not None else None
            db.rollback()
            elapsed = _elapsed_ms(started)
            _log_preparation(
                run_id=run_id,
                project_id=project_id,
                trigger_type=trigger_type,
                source_count=source_count,
                url_total=url_total,
                elapsed_ms=elapsed,
                status="skipped",
            )
            return PreparationResult(
                run_id=run_id,
                status="skipped",
                source_count=source_count,
                url_total=url_total,
                elapsed_ms=elapsed,
            )
        claimed_run = _ClaimedRun(
            project_id=int(claimed.project_id),
            tenant_id=claimed.tenant_id,
            window_start=claimed.window_start,
            window_end=claimed.window_end,
            top_n=int(claimed.top_n),
            params=dict(claimed.params or {}),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    read_db = factory()
    try:
        try:
            sources = load_top_source_groups(
                read_db,
                project_id=claimed_run.project_id,
                window_start=claimed_run.window_start,
                window_end=claimed_run.window_end,
                top_n=claimed_run.top_n,
            )
        finally:
            read_db.close()
    except Exception as exc:
        _fail_stage_a(factory, run_id=run_id, now=now, exc=exc)
        elapsed = _elapsed_ms(started)
        _log_preparation(
            run_id=run_id,
            project_id=claimed_run.project_id,
            trigger_type=trigger_type,
            source_count=0,
            url_total=0,
            elapsed_ms=elapsed,
            status="failed",
        )
        return PreparationResult(
            run_id=run_id,
            status="failed",
            source_count=0,
            url_total=0,
            elapsed_ms=elapsed,
        )

    sources = sorted(sources, key=lambda item: item.normalized_domain)
    source_count = len(sources)
    url_total = sum(len(item.urls) for item in sources)
    frozen_params = dict(claimed_run.params)
    if sources:
        frozen_params.update(
            {
                "project_prompt_coverage_count": sources[0].project_prompt_coverage_count,
                "project_platform_coverage_count": sources[0].project_platform_coverage_count,
                "project_run_coverage_count": sources[0].project_run_coverage_count,
            }
        )
    task_ids: list[int] = []
    status: Literal["running", "succeeded", "skipped"] = (
        "running" if sources else "succeeded"
    )

    write_db = factory()
    try:
        run = write_db.get(SkeletonAnalysisRun, run_id)
        existing_tasks = 0
        if run is not None:
            existing_tasks = int(
                write_db.execute(
                    select(func.count())
                    .select_from(SkeletonTask)
                    .where(
                        SkeletonTask.run_id == run_id,
                        SkeletonTask.is_deleted.is_(False),
                    )
                ).scalar_one()
            )
        if run is None or run.status != "pending" or existing_tasks:
            write_db.rollback()
            elapsed = _elapsed_ms(started)
            persisted_source = int(run.source_count) if run is not None else source_count
            persisted_url = int(run.url_total) if run is not None else url_total
            _log_preparation(
                run_id=run_id,
                project_id=claimed_run.project_id,
                trigger_type=trigger_type,
                source_count=persisted_source,
                url_total=persisted_url,
                elapsed_ms=elapsed,
                status="skipped",
            )
            return PreparationResult(
                run_id=run_id,
                status="skipped",
                source_count=persisted_source,
                url_total=persisted_url,
                elapsed_ms=elapsed,
            )

        if sources:
            created = create_classification_tasks(
                write_db,
                [
                    _classification_row(run=run, source=source, now=now)
                    for source in sources
                ],
            )
            task_ids = [int(row.id) for row in created]
        else:
            run.completed_at = now

        skeleton_repo.commit_preparation_manifest(
            write_db,
            run,
            source_count=source_count,
            url_total=url_total,
            params=frozen_params,
            status=status,
        )
        write_db.commit()
    except Exception:
        write_db.rollback()
        raise
    finally:
        write_db.close()

    if task_ids:
        try:
            send(task_ids)
        except Exception:
            logger.exception(
                "[骨架分析] 分类清单投递异常 run_id=%s source_count=%s",
                run_id,
                source_count,
            )

    elapsed = _elapsed_ms(started)
    _log_preparation(
        run_id=run_id,
        project_id=claimed_run.project_id,
        trigger_type=trigger_type,
        source_count=source_count,
        url_total=url_total,
        elapsed_ms=elapsed,
        status=status,
    )
    return PreparationResult(
        run_id=run_id,
        status=status,
        source_count=source_count,
        url_total=url_total,
        elapsed_ms=elapsed,
    )


__all__ = [
    "PreparationResult",
    "prepare_skeleton_run",
]

"""信源文章骨架分析仓储：run 创建/抢占与分类、抓取、指南持久化。

所有函数仅 flush，不 commit；短事务边界由 pipeline 控制。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.services.error_summary import build_error_summary

_ALLOWED_COUNTER_FIELDS = frozenset(
    {
        "source_count",
        "url_total",
        "url_classified",
        "url_classification_failed",
        "combo_total",
        "combo_succeeded",
        "combo_skipped",
        "combo_failed",
    }
)


@dataclass(frozen=True, slots=True)
class SkeletonGuideRecord:
    """guide + 关联 combo task 的显式只读投影（无 ORM relationship）。"""

    guide: SkeletonArticleGuide
    task: SkeletonTask


@dataclass(frozen=True, slots=True)
class FetchOutcomeUpdate:
    """单条 URL 抓取结果更新。"""

    url_hash: str
    status: str
    method: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class ClassificationReuseHit:
    """同 project 下可复用的历史成功 URL 分类。"""

    article_type_code: str
    model_name: str | None
    source_run_id: int


def lookup_latest_successful_classifications(
    db: Session,
    *,
    project_id: int,
    url_hashes: Collection[str],
    prompt_version: int,
    exclude_run_id: int | None = None,
) -> dict[str, ClassificationReuseHit]:
    """按 url_hash 返回可复用命中；同一 hash 取最大 run_id。空 hashes 返回 {}。"""
    if not url_hashes:
        return {}

    stmt = (
        select(SkeletonUrlClassification)
        .where(
            SkeletonUrlClassification.project_id == project_id,
            SkeletonUrlClassification.url_hash.in_(list(url_hashes)),
            SkeletonUrlClassification.article_type_code.is_not(None),
            SkeletonUrlClassification.classification_prompt_version == prompt_version,
            SkeletonUrlClassification.is_deleted.is_(False),
        )
        .order_by(SkeletonUrlClassification.run_id.desc())
    )
    if exclude_run_id is not None:
        stmt = stmt.where(SkeletonUrlClassification.run_id != exclude_run_id)

    out: dict[str, ClassificationReuseHit] = {}
    for row in db.scalars(stmt).all():
        if row.url_hash in out:
            continue
        out[row.url_hash] = ClassificationReuseHit(
            article_type_code=str(row.article_type_code),
            model_name=row.model_name,
            source_run_id=int(row.run_id),
        )
    return out


def list_existing_classification_hashes(
    db: Session,
    *,
    run_id: int,
    url_hashes: Collection[str],
) -> set[str]:
    """本 run 已落库的 url_hash；失败路径用来跳过已有行，避免唯一约束冲突。"""
    if not url_hashes:
        return set()
    stmt = select(SkeletonUrlClassification.url_hash).where(
        SkeletonUrlClassification.run_id == run_id,
        SkeletonUrlClassification.url_hash.in_(list(url_hashes)),
        SkeletonUrlClassification.is_deleted.is_(False),
    )
    return set(db.scalars(stmt).all())


def create_run(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None,
    window_start: datetime,
    window_end: datetime,
    top_n: int,
    params: dict | None,
) -> SkeletonAnalysisRun:
    row = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=window_start,
        window_end=window_end,
        top_n=top_n,
        params=params,
    )
    db.add(row)
    db.flush()
    return row


def claim_pending_run(
    db: Session,
    *,
    run_id: int,
    started_at: datetime,
) -> SkeletonAnalysisRun | None:
    """条件抢占 pending → running；影响行数不为 1 时返回 None。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "pending",
        )
        .values(status="running", started_at=started_at)
    )
    if int(result.rowcount or 0) != 1:
        return None
    db.flush()
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is not None:
        # Core UPDATE 的 synchronize_session 可能不同步全部列；显式 refresh 保证返回值完整。
        db.refresh(run)
    return run


def claim_pending_run_for_preparation(
    db: Session, *, run_id: int, started_at: datetime
) -> SkeletonAnalysisRun | None:
    """条件写 started_at，父状态保持 pending；影响行数不为 1 时返回 None。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "pending",
            SkeletonAnalysisRun.started_at.is_(None),
        )
        .values(started_at=started_at)
    )
    if int(result.rowcount or 0) != 1:
        return None
    db.flush()
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is not None:
        db.refresh(run)
    return run


def commit_preparation_manifest(
    db: Session,
    run: SkeletonAnalysisRun,
    *,
    source_count: int,
    url_total: int,
    params: dict,
    status: Literal["running", "succeeded"],
) -> SkeletonAnalysisRun:
    """写入 Stage A 清单计数与冻结 params，并转为 running 或零信源 succeeded。"""
    run.source_count = source_count
    run.url_total = url_total
    run.params = params
    run.status = status
    db.add(run)
    db.flush()
    return run


def has_recent_non_failed_run(
    db: Session,
    *,
    project_id: int,
    since: datetime,
) -> bool:
    """项目在 since 之后是否存在非 failed run（pending/running/succeeded/partial_success）。"""
    stmt = (
        select(SkeletonAnalysisRun.id)
        .where(
            SkeletonAnalysisRun.project_id == project_id,
            SkeletonAnalysisRun.status != "failed",
            SkeletonAnalysisRun.created_at >= since,
        )
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none() is not None


def get_in_progress_run(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
) -> SkeletonAnalysisRun | None:
    """同项目未删除且 status∈{pending,running} 的最新一条（created_at desc, id desc）。"""
    stmt = (
        select(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.project_id == project_id,
            SkeletonAnalysisRun.status.in_(("pending", "running")),
            SkeletonAnalysisRun.is_deleted.is_(False),
        )
        .order_by(
            SkeletonAnalysisRun.created_at.desc(),
            SkeletonAnalysisRun.id.desc(),
        )
        .limit(1)
    )
    if tenant_id is not None:
        stmt = stmt.where(SkeletonAnalysisRun.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def fail_pending_run(
    db: Session,
    *,
    run_id: int,
    error_summary: dict,
    completed_at: datetime,
) -> bool:
    """条件置 pending → failed（用于投递失败清理孤儿 pending）；命中返回 True。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "pending",
        )
        .values(
            status="failed",
            error_summary=error_summary,
            completed_at=completed_at,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def bulk_insert_classifications(
    db: Session,
    rows: list[dict[str, Any]],
) -> list[SkeletonUrlClassification]:
    created = [SkeletonUrlClassification(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created


def bulk_update_fetch_outcomes(
    db: Session,
    *,
    run_id: int,
    outcomes: list[FetchOutcomeUpdate],
) -> None:
    """按 run_id + url_hash 更新抓取台账；succeeded 必须带 method，skipped 必须带 error。"""
    for outcome in outcomes:
        _validate_fetch_outcome(outcome)
        db.execute(
            update(SkeletonUrlClassification)
            .where(
                SkeletonUrlClassification.run_id == run_id,
                SkeletonUrlClassification.url_hash == outcome.url_hash,
                SkeletonUrlClassification.is_deleted.is_(False),
                *(
                    (SkeletonUrlClassification.fetch_status != "succeeded",)
                    if outcome.status == "skipped"
                    else ()
                ),
            )
            .values(
                fetch_status=outcome.status,
                fetch_method=outcome.method,
                fetch_error=outcome.error,
            )
        )
    db.flush()


def list_url_classification_ids(
    db: Session,
    *,
    run_id: int,
    url_hashes: Collection[str],
) -> dict[str, int]:
    """按 run_id + url_hash 反查分类行 id（组装 guide.llm_input_url_ids 用）。

    命中返回 ``{url_hash: id}``，未命中的 hash 不包含；空 hashes 返回 {}。
    行由 Stage B 同 run 批量写入，主键 id 为最终参与 LLM 的 URL 集合。
    """
    if not url_hashes:
        return {}
    stmt = (
        select(SkeletonUrlClassification.id, SkeletonUrlClassification.url_hash)
        .where(
            SkeletonUrlClassification.run_id == run_id,
            SkeletonUrlClassification.url_hash.in_(list(url_hashes)),
        )
        .order_by(SkeletonUrlClassification.id.asc())
    )
    return {url_hash: int(row_id) for row_id, url_hash in db.execute(stmt).all()}


def insert_guides(
    db: Session,
    rows: list[dict[str, Any]],
) -> list[SkeletonArticleGuide]:
    """批量写入 guide；run_id 由 skeleton_task_id 从 task 推导，不接受调用方传入。

    task 是批次归属的唯一事实来源（run_id 创建即固定）；task 不存在时
    fail-fast，避免写入无归属批次的孤儿 guide。
    """
    if not rows:
        return []
    if any("run_id" in fields for fields in rows):
        raise ValueError("run_id 由仓库按 skeleton_task_id 推导，不接受调用方传入")
    task_ids = {int(fields["skeleton_task_id"]) for fields in rows}
    run_id_by_task = dict(
        db.execute(
            select(SkeletonTask.id, SkeletonTask.run_id).where(
                SkeletonTask.id.in_(task_ids)
            )
        ).all()
    )
    missing = sorted(task_ids - run_id_by_task.keys())
    if missing:
        raise ValueError(f"unknown skeleton_task_id: {missing}")
    created = [
        SkeletonArticleGuide(
            run_id=run_id_by_task[int(fields["skeleton_task_id"])],
            **fields,
        )
        for fields in rows
    ]
    db.add_all(created)
    db.flush()
    return created


def finalize_run(
    db: Session,
    run: SkeletonAnalysisRun,
    *,
    status: str,
    counters: dict[str, int],
    completed_at: datetime,
    error_summary: dict | None = None,
) -> SkeletonAnalysisRun:
    unknown = set(counters) - _ALLOWED_COUNTER_FIELDS
    if unknown:
        raise ValueError(f"unsupported finalize counters: {sorted(unknown)}")
    run.status = status
    run.completed_at = completed_at
    run.error_summary = error_summary
    for key, value in counters.items():
        setattr(run, key, value)
    db.add(run)
    db.flush()
    return run


def atomic_increment_after_classification(
    db: Session,
    *,
    run_id: int,
    classified_delta: int,
    failed_delta: int,
    combo_delta: int,
) -> bool:
    """SQL 原子加分类计数；仅 status=running 时写入，影响 0 行返回 False。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
        )
        .values(
            url_classified=SkeletonAnalysisRun.url_classified + classified_delta,
            url_classification_failed=(
                SkeletonAnalysisRun.url_classification_failed + failed_delta
            ),
            combo_total=SkeletonAnalysisRun.combo_total + combo_delta,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def atomic_increment_after_combo(
    db: Session,
    *,
    run_id: int,
    succeeded_delta: int = 0,
    skipped_delta: int = 0,
    failed_delta: int = 0,
) -> bool:
    """SQL 原子加组合计数；每次调用恰好一个 delta 非零，仅 running 时写入。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
        )
        .values(
            combo_succeeded=SkeletonAnalysisRun.combo_succeeded + succeeded_delta,
            combo_skipped=SkeletonAnalysisRun.combo_skipped + skipped_delta,
            combo_failed=SkeletonAnalysisRun.combo_failed + failed_delta,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def try_finalize_run(db: Session, *, run_id: int, now: datetime) -> str | None:
    """分类全终态且 combo 计数收敛时 CAS 写父终态；否则返回 None。"""
    from app.geo_generate.repositories import skeleton_tasks as skeleton_tasks_repo

    run = db.execute(
        select(SkeletonAnalysisRun).where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
        )
    ).scalar_one_or_none()
    if run is None:
        return None
    if skeleton_tasks_repo.has_non_terminal_classification(db, run_id=run_id):
        return None
    combo_done = run.combo_succeeded + run.combo_skipped + run.combo_failed
    if combo_done != run.combo_total:
        return None

    if (
        run.combo_succeeded == run.combo_total
        and run.url_classification_failed == 0
        and run.combo_skipped == 0
        and run.combo_failed == 0
    ):
        terminal = "succeeded"
        error_summary = None
    elif run.combo_succeeded > 0:
        terminal = "partial_success"
        error_summary = build_error_summary(
            message="partial_success", stage="pipeline"
        )
    else:
        terminal = "failed"
        error_summary = build_error_summary(
            message="no_combo_succeeded", stage="pipeline"
        )

    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
            SkeletonAnalysisRun.combo_succeeded == run.combo_succeeded,
            SkeletonAnalysisRun.combo_skipped == run.combo_skipped,
            SkeletonAnalysisRun.combo_failed == run.combo_failed,
            SkeletonAnalysisRun.combo_total == run.combo_total,
            SkeletonAnalysisRun.url_classification_failed
            == run.url_classification_failed,
        )
        .values(status=terminal, completed_at=now, error_summary=error_summary)
    )
    db.flush()
    if int(result.rowcount or 0) != 1:
        return None
    return terminal


def clear_stale_planner_started_at(
    db: Session, *, run_id: int, cutoff: datetime
) -> bool:
    """CAS 清空超时未建 task 的 Planner started_at，父状态保持 pending。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "pending",
            SkeletonAnalysisRun.started_at.is_not(None),
            SkeletonAnalysisRun.started_at <= cutoff,
        )
        .values(started_at=None)
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def replace_running_counters(
    db: Session,
    *,
    run_id: int,
    counters: dict[str, int],
    expected: dict[str, int],
) -> bool:
    """仅当 running 且读到的计数未变时整表重写；未知字段拒绝。"""
    allowed = {
        "url_classified",
        "url_classification_failed",
        "combo_total",
        "combo_succeeded",
        "combo_skipped",
        "combo_failed",
    }
    unknown = (set(counters) | set(expected)) - allowed
    if unknown:
        raise ValueError(f"unsupported repair counters: {sorted(unknown)}")
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
            SkeletonAnalysisRun.url_classified == expected["url_classified"],
            SkeletonAnalysisRun.url_classification_failed
            == expected["url_classification_failed"],
            SkeletonAnalysisRun.combo_total == expected["combo_total"],
            SkeletonAnalysisRun.combo_succeeded == expected["combo_succeeded"],
            SkeletonAnalysisRun.combo_skipped == expected["combo_skipped"],
            SkeletonAnalysisRun.combo_failed == expected["combo_failed"],
        )
        .values(**counters)
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def _validate_fetch_outcome(outcome: FetchOutcomeUpdate) -> None:
    if outcome.status == "succeeded":
        if not outcome.method:
            raise ValueError("succeeded fetch outcome requires method")
        return
    if outcome.status == "skipped":
        if not outcome.error:
            raise ValueError("skipped fetch outcome requires controlled error code")
        return
    raise ValueError(f"unsupported fetch outcome status: {outcome.status!r}")


def get_latest_usable_run(
    db: Session,
    *,
    project_id: int,
) -> SkeletonAnalysisRun | None:
    stmt = (
        select(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.project_id == project_id,
            SkeletonAnalysisRun.status.in_(("succeeded", "partial_success")),
            SkeletonAnalysisRun.completed_at.is_not(None),
        )
        .order_by(
            SkeletonAnalysisRun.completed_at.desc(),
            SkeletonAnalysisRun.id.desc(),
        )
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def list_succeeded_guides(
    db: Session,
    *,
    project_id: int,
    run_id: int,
) -> list[SkeletonGuideRecord]:
    """单条 SQL 显式 JOIN guide → task → run，返回只读投影；无 N+1。"""
    stmt = (
        select(SkeletonArticleGuide, SkeletonTask)
        .join(
            SkeletonTask,
            SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
        )
        .join(SkeletonAnalysisRun, SkeletonAnalysisRun.id == SkeletonTask.run_id)
        .where(
            SkeletonAnalysisRun.project_id == project_id,
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.is_deleted.is_(False),
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
            SkeletonArticleGuide.status == "succeeded",
            SkeletonArticleGuide.is_deleted.is_(False),
        )
        .order_by(
            SkeletonArticleGuide.citation_count.desc(),
            SkeletonTask.normalized_domain.asc(),
            SkeletonTask.article_type_code.asc(),
        )
    )
    return [
        SkeletonGuideRecord(guide=guide, task=task)
        for guide, task in db.execute(stmt).all()
    ]


def get_current_succeeded_guide(
    db: Session,
    *,
    project_id: int,
    source_id: str,
    article_type_code: str,
) -> tuple[SkeletonAnalysisRun, SkeletonGuideRecord] | None:
    """先固定最新可用 run，再经 task 三列定位唯一 combo task 并 JOIN guide。"""
    run = get_latest_usable_run(db, project_id=project_id)
    if run is None:
        return None
    row = db.execute(
        select(SkeletonArticleGuide, SkeletonTask)
        .join(
            SkeletonTask,
            SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
        )
        .where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == source_id,
            SkeletonTask.article_type_code == article_type_code,
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
            SkeletonArticleGuide.status == "succeeded",
            SkeletonArticleGuide.is_deleted.is_(False),
        )
    ).one_or_none()
    if row is None:
        return None
    guide, task = row
    if guide is None or not (guide.guide_markdown or "").strip():
        # 骨架已单阶段化：只产出 guide_markdown，guide_json 不再生成；
        # 有非空 guide_markdown 即视为可用。
        return None
    return run, SkeletonGuideRecord(guide=guide, task=task)

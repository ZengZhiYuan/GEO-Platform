"""信源文章骨架分析仓储：run 创建/抢占与分类、抓取、指南持久化。

所有函数仅 flush，不 commit；短事务边界由 pipeline 控制。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonUrlClassification,
)

_ALLOWED_COUNTER_FIELDS = frozenset(
    {
        "source_count",
        "url_total",
        "url_classified",
        "url_classification_failed",
        "combo_total",
        "combo_succeeded",
        "combo_skipped",
    }
)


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
    created = [SkeletonArticleGuide(**fields) for fields in rows]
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


def finalize_run_guarded(
    db: Session,
    *,
    run_id: int,
    expected_started_at: datetime,
    status: str,
    counters: dict[str, int],
    completed_at: datetime,
    error_summary: dict | None = None,
) -> bool:
    """条件终态写（CAS）：仅当 run 仍由本次认领持有（status='running' 且
    started_at 与认领时一致）时更新终态字段。返回是否实际写入。

    长时间 await 后其他执行者可能已停止/回收/改写该 run；命中条件失败时
    不得覆盖新终态，调用方必须回滚本次业务写入（SPEC §8.1 终态守卫）。
    """
    unknown = set(counters) - _ALLOWED_COUNTER_FIELDS
    if unknown:
        raise ValueError(f"unsupported finalize counters: {sorted(unknown)}")
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
            SkeletonAnalysisRun.started_at == expected_started_at,
        )
        .values(
            status=status,
            completed_at=completed_at,
            error_summary=error_summary,
            **counters,
        )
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
) -> list[SkeletonArticleGuide]:
    stmt = (
        select(SkeletonArticleGuide)
        .where(
            SkeletonArticleGuide.project_id == project_id,
            SkeletonArticleGuide.run_id == run_id,
            SkeletonArticleGuide.status == "succeeded",
        )
        .order_by(
            SkeletonArticleGuide.citation_count.desc(),
            SkeletonArticleGuide.normalized_domain.asc(),
            SkeletonArticleGuide.article_type_code.asc(),
        )
    )
    return list(db.execute(stmt).scalars().all())


def get_current_succeeded_guide(
    db: Session,
    *,
    project_id: int,
    source_id: str,
    article_type_code: str,
) -> tuple[SkeletonAnalysisRun, SkeletonArticleGuide] | None:
    """先固定最新可用 run，再仅在该 run 内精确匹配 guide；无旧 run 回退。"""
    run = get_latest_usable_run(db, project_id=project_id)
    if run is None:
        return None
    guide = db.execute(
        select(SkeletonArticleGuide).where(
            SkeletonArticleGuide.project_id == project_id,
            SkeletonArticleGuide.run_id == run.id,
            SkeletonArticleGuide.normalized_domain == source_id,
            SkeletonArticleGuide.article_type_code == article_type_code,
            SkeletonArticleGuide.status == "succeeded",
        )
    ).scalar_one_or_none()
    if (
        guide is None
        or not (guide.guide_markdown or "").strip()
        or not guide.guide_json
    ):
        # 新生成链路只使用同时具备非空 guide_json 与非空 guide_markdown 的 guide；
        # 历史行只有 guide_markdown、guide_json 为 NULL 或空 dict 时视为不可用。
        return None
    return run, guide

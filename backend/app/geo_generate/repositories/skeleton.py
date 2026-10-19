"""信源文章骨架分析仓储：run 创建/抢占与分类、抓取、指南持久化。

所有函数仅 flush，不 commit；短事务边界由 pipeline 控制。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
    SkeletonUrlContent,
)
from app.geo_generate.services.error_summary import build_error_summary
from app.core.timezone import from_store

_ALLOWED_COUNTER_FIELDS = frozenset(
    {
        "source_count",
        "url_total",
        "url_fetch_succeeded",
        "url_fetch_failed",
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
    """同 project 下可复用的历史成功 URL 分类（version 匹配）。"""

    article_type_code: str
    # NULL = 无子类 / 未判出；非 NULL 时必须属于一级 children
    article_subtype_code: str | None
    model_name: str | None
    source_run_id: int


@dataclass(frozen=True, slots=True)
class ContentCacheHit:
    """正文缓存命中行（读取投影，不含 ORM 依赖）。"""

    id: int
    url: str
    normalized_url: str
    content: str
    content_chars: int
    fetch_method: str
    source_run_id: int
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class ContentUpsert:
    """单条正文缓存写入数据。"""

    url_hash: str
    url: str
    normalized_url: str
    content: str
    fetch_method: str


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
            article_subtype_code=row.article_subtype_code,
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
    """批量写入 guide；run_id / 叶子类型列由 skeleton_task_id 从 task 推导，不接受调用方传入。

    task 是批次归属的唯一事实来源（run_id 创建即固定、叶子类型写入即固定）；
    task 不存在时 fail-fast，避免写入无归属批次的孤儿 guide。
    """
    if not rows:
        return []
    if any(
        "run_id" in fields or "article_type_code" in fields or "article_subtype_code" in fields
        for fields in rows
    ):
        raise ValueError("run_id / article_type_code / article_subtype_code 由仓库按 skeleton_task_id 推导，不接受调用方传入")
    task_ids = {int(fields["skeleton_task_id"]) for fields in rows}
    task_rows = db.execute(
        select(
            SkeletonTask.id,
            SkeletonTask.run_id,
            SkeletonTask.article_type_code,
            SkeletonTask.article_subtype_code,
        ).where(SkeletonTask.id.in_(task_ids))
    ).all()
    by_task: dict[int, tuple[int, str | None, str]] = {
        int(row_id): (int(run_id), type_code, str(subtype_code or ""))
        for row_id, run_id, type_code, subtype_code in task_rows
    }
    missing = sorted(task_ids - by_task.keys())
    if missing:
        raise ValueError(f"unknown skeleton_task_id: {missing}")
    created = []
    for fields in rows:
        run_id, type_code, subtype_code = by_task[int(fields["skeleton_task_id"])]
        # type_code 为 None（异常关联到分类 task）时用空串占位：
        # 完整性检查需能落库此类异常行以便检测，不静默改判 combo 语义。
        created.append(
            SkeletonArticleGuide(
                run_id=run_id,
                article_type_code=type_code or "",
                article_subtype_code=subtype_code,
                **fields,
            )
        )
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
    fetch_succeeded_delta: int = 0,
    fetch_failed_delta: int = 0,
    classified_delta: int = 0,
    failed_delta: int = 0,
    combo_delta: int = 0,
) -> bool:
    """SQL 原子加分类计数（fetch/classified 两段口径）；仅 running 时写入。"""
    result = db.execute(
        update(SkeletonAnalysisRun)
        .where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.status == "running",
        )
        .values(
            url_fetch_succeeded=(
                SkeletonAnalysisRun.url_fetch_succeeded + fetch_succeeded_delta
            ),
            url_fetch_failed=SkeletonAnalysisRun.url_fetch_failed + fetch_failed_delta,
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

    # 新版 run（run_analysis_version=1）且有成功骨架时，同一事务创建唯一
    # run_analysis task：插入失败抛 IntegrityError 使整个事务（含父终态
    # 转换）回滚，不允许"父已终态但汇总任务未落库"的提交路径。
    if (
        (run.params or {}).get("run_analysis_version") == 1
        and run.combo_succeeded > 0
    ):
        skeleton_tasks_repo.insert_run_analysis_task(
            db, run_id=run_id, tenant_id=run.tenant_id, now=now
        )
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
        "url_fetch_succeeded",
        "url_fetch_failed",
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


def lookup_fresh_contents(
    db: Session,
    *,
    project_id: int,
    url_hashes: Collection[str],
    ttl_days: int,
    now: datetime,
) -> dict[str, ContentCacheHit]:
    """按 url_hash 返回新鲜正文缓存命中（fetched_at + ttl > now）。

    TTL 仅是复用新鲜度闸门：过期视为未命中，由下次重抓 upsert 覆盖；
    本函数不做任何删除与软删过滤。``now`` 与行内 fetched_at 均经
    ``from_store`` 归一化（兼容 SQLite 测试库读回 naive）。
    """
    if not url_hashes:
        return {}
    stmt = (
        select(SkeletonUrlContent)
        .where(
            SkeletonUrlContent.project_id == project_id,
            SkeletonUrlContent.url_hash.in_(list(url_hashes)),
        )
        .order_by(SkeletonUrlContent.fetched_at.desc())
    )
    now_utc = from_store(now)
    out: dict[str, ContentCacheHit] = {}
    for row in db.scalars(stmt).all():
        if row.url_hash in out:
            continue
        fetched_at = from_store(row.fetched_at)
        if fetched_at + timedelta(days=ttl_days) <= now_utc:
            continue
        out[row.url_hash] = ContentCacheHit(
            id=int(row.id),
            url=row.url,
            normalized_url=row.normalized_url,
            content=row.content,
            content_chars=int(row.content_chars or 0),
            fetch_method=row.fetch_method,
            source_run_id=int(row.source_run_id),
            fetched_at=row.fetched_at,
        )
    return out


def upsert_content(
    db: Session,
    *,
    project_id: int,
    url_hash: str,
    url: str,
    normalized_url: str,
    content: str,
    fetch_method: str,
    run_id: int,
    now: datetime,
) -> SkeletonUrlContent:
    """插入或覆盖单条正文缓存；兼容调用方，内部复用批量实现。"""
    return upsert_contents(
        db,
        project_id=project_id,
        items=[
            ContentUpsert(
                url_hash=url_hash,
                url=url,
                normalized_url=normalized_url,
                content=content,
                fetch_method=fetch_method,
            )
        ],
        run_id=run_id,
        now=now,
    )[url_hash]


def upsert_contents(
    db: Session,
    *,
    project_id: int,
    items: Collection[ContentUpsert],
    run_id: int,
    now: datetime,
) -> dict[str, SkeletonUrlContent]:
    """批量插入或覆盖正文缓存，一次查询并统一 flush。"""
    rows = list(items)
    if not rows:
        return {}
    url_hashes = [item.url_hash for item in rows]
    if len(set(url_hashes)) != len(url_hashes):
        raise ValueError("content upsert items contain duplicate url_hash")

    existing = {
        row.url_hash: row
        for row in db.scalars(
            select(SkeletonUrlContent).where(
                SkeletonUrlContent.project_id == project_id,
                SkeletonUrlContent.url_hash.in_(url_hashes),
            )
        ).all()
    }
    result: dict[str, SkeletonUrlContent] = {}
    for item in rows:
        row = existing.get(item.url_hash)
        if row is None:
            row = SkeletonUrlContent(
                project_id=project_id,
                tenant_id=None,
                url_hash=item.url_hash,
                url=item.url,
                normalized_url=item.normalized_url,
                content=item.content,
                content_chars=len(item.content),
                fetch_method=item.fetch_method,
                source_run_id=run_id,
                fetched_at=now,
            )
            db.add(row)
        else:
            row.url = item.url
            row.normalized_url = item.normalized_url
            row.content = item.content
            row.content_chars = len(item.content)
            row.fetch_method = item.fetch_method
            row.source_run_id = run_id
            row.fetched_at = now
        result[item.url_hash] = row
    db.flush()
    return result


def touch_content(
    db: Session,
    *,
    project_id: int,
    url_hashes: Collection[str],
    run_id: int,
    now: datetime,
) -> set[str]:
    """命中缓存行续期：更新 fetched_at 与 source_run_id；返回实际续期 hash 集。

    仅更新已存在行，未命中的 hash 静默忽略（调用方按返回集判断免抓）。
    """
    if not url_hashes:
        return set()
    stmt = (
        update(SkeletonUrlContent)
        .where(
            SkeletonUrlContent.project_id == project_id,
            SkeletonUrlContent.url_hash.in_(list(url_hashes)),
        )
        .values(fetched_at=now, source_run_id=run_id)
        .returning(SkeletonUrlContent.url_hash)
    )
    result = db.execute(stmt)
    touched = {url_hash for (url_hash,) in result.all()}
    db.flush()
    return touched


def lookup_contents_by_hashes(
    db: Session,
    *,
    project_id: int,
    url_hashes: Collection[str],
) -> dict[str, ContentCacheHit]:
    """按 url_hash 读取正文缓存行（Stage C 合成输入；不做 TTL 判定）。

    缓存行永不删除，TTL 只约束「下次 run 是否复用」，不约束「本次 run 内
    可读」（SPEC §7）；Stage C 读取即使行过期也直接使用。
    """
    if not url_hashes:
        return {}
    stmt = (
        select(SkeletonUrlContent)
        .where(
            SkeletonUrlContent.project_id == project_id,
            SkeletonUrlContent.url_hash.in_(list(url_hashes)),
        )
        .order_by(SkeletonUrlContent.fetched_at.desc())
    )
    out: dict[str, ContentCacheHit] = {}
    for row in db.scalars(stmt).all():
        if row.url_hash in out:
            continue
        out[row.url_hash] = ContentCacheHit(
            id=int(row.id),
            url=row.url,
            normalized_url=row.normalized_url,
            content=row.content,
            content_chars=int(row.content_chars or 0),
            fetch_method=row.fetch_method,
            source_run_id=int(row.source_run_id),
            fetched_at=row.fetched_at,
        )
    return out


def list_classification_fetch_ledger(
    db: Session,
    *,
    run_id: int,
    url_hashes: Collection[str],
) -> dict[str, tuple[str, str | None, str | None]]:
    """按 run_id + url_hash 聚合阶段 B 明细行的抓取台账（guide fetch_* 口径）。

    返回 ``{url_hash: (fetch_status, fetch_method, fetch_error)}``；仅统计
    succeeded / failed（not_attempted 未尝试不计入）。
    """
    if not url_hashes:
        return {}
    stmt = (
        select(
            SkeletonUrlClassification.url_hash,
            SkeletonUrlClassification.fetch_status,
            SkeletonUrlClassification.fetch_method,
            SkeletonUrlClassification.fetch_error,
        )
        .where(
            SkeletonUrlClassification.run_id == run_id,
            SkeletonUrlClassification.url_hash.in_(list(url_hashes)),
        )
    )
    out: dict[str, tuple[str, str | None, str | None]] = {}
    for url_hash, status, method, error in db.execute(stmt).all():
        if url_hash in out:
            continue
        out[str(url_hash)] = (str(status), method, error)
    return out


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
    """先固定最新可用 run，再按信源与叶子类型定位唯一可用 guide。"""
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
            or_(
                SkeletonArticleGuide.article_subtype_code == article_type_code,
                and_(
                    SkeletonArticleGuide.article_subtype_code == "",
                    SkeletonArticleGuide.article_type_code == article_type_code,
                ),
            ),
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
        # 可用性只看 guide_markdown：Stage C 由服务端渲染保证其非空；
        # guide_json（v4 契约）为附带产物，不参与可用性判定。
        return None
    return run, SkeletonGuideRecord(guide=guide, task=task)

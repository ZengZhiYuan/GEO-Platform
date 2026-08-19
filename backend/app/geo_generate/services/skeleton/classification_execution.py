"""单信源分类 Worker：认领、事务外 LLM、带 fencing 的成功/失败短事务。"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton.dimensions import source_scored_urls
from app.geo_generate.services.skeleton.manifest import ensure_dimension_combo_manifest
from app.geo_generate.services.skeleton.classification import (
    CLASSIFICATION_PROMPT_VERSION,
    classify_source_urls,
)
from app.geo_monitoring.models import MonitorProject

logger = logging.getLogger(__name__)

_DEFAULT_LEASE_SECONDS = 1200
_DEFAULT_MAX_ATTEMPTS = 2
_DEFAULT_BATCH_SIZE = 20


@dataclass(frozen=True, slots=True)
class _TaskContext:
    task_id: int
    run_id: int
    project_id: int | None
    tenant_id: int | None
    normalized_domain: str
    site_name: str | None
    article_type_code: str | None
    article_type_name: str | None
    snapshot: dict
    params: dict
    unauthorized: bool
    run_missing: bool


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _cfg(settings: Any | None) -> Any:
    """解析执行配置：调用方未注入（如 Actor 无参调用）时回退全局 Settings。

    与 combo_execution / pipeline._resolve_settings 语义一致；空 SimpleNamespace
    会让 LLM 构建路径访问 GEO_GENERATE_LLM_BASE_URL 时失败。
    """
    if settings is not None:
        return settings
    from app.core.config import get_settings

    return get_settings()


def _settings_int(settings: Any, name: str, default: int) -> int:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return int(value)


def _urls_from_snapshot(snapshot: dict) -> list[CitedUrl]:
    urls: list[CitedUrl] = []
    for item in snapshot.get("urls") or []:
        url = str(item["url"])
        urls.append(
            CitedUrl(
                url=url,
                normalized_url=str(item.get("normalized_url") or url),
                title=item.get("title"),
                citation_count=int(item.get("citation_count") or 0),
                ai_platform_counts=dict(item.get("ai_platform_counts") or {}),
                quoted_texts=list(item.get("quoted_texts") or []),
                prompt_coverage_count=int(item.get("prompt_coverage_count") or 0),
                run_coverage_count=int(item.get("run_coverage_count") or 0),
            )
        )
    return urls


def _source_from_context(ctx: _TaskContext) -> SourceGroup:
    """从 task 顶层身份字段重建分类输入，忽略 snapshot 根级历史同名键。"""
    return SourceGroup(
        normalized_domain=ctx.normalized_domain,
        site_name=ctx.site_name or ctx.normalized_domain,
        citation_count=int((ctx.snapshot.get("source_metrics") or {}).get("citation_count") or 0),
        urls=_urls_from_snapshot(ctx.snapshot),
        prompt_coverage_count=int((ctx.snapshot.get("source_metrics") or {}).get("prompt_coverage_count") or 0),
        platform_coverage_count=int((ctx.snapshot.get("source_metrics") or {}).get("platform_coverage_count") or 0),
        run_coverage_count=int((ctx.snapshot.get("source_metrics") or {}).get("run_coverage_count") or 0),
    )


def _claim(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime,
    settings: Any,
) -> tasks_repo.ClaimedSkeletonTask | None:
    lease_seconds = _settings_int(
        settings, "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS", _DEFAULT_LEASE_SECONDS
    )
    max_attempts = _settings_int(
        settings, "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS", _DEFAULT_MAX_ATTEMPTS
    )
    db = session_factory()
    try:
        claimed = tasks_repo.claim_pending_task(
            db,
            task_id,
            kind="classification",
            now=now,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            max_attempts=max_attempts,
        )
        if claimed is None:
            db.rollback()
            return None
        db.commit()
        return claimed
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _load_context(
    session_factory: Callable[[], Session],
    *,
    task_id: int,
    claimed_run_id: int,
) -> _TaskContext | None:
    db = session_factory()
    try:
        task = db.get(SkeletonTask, task_id)
        if task is None or task.is_deleted:
            return None
        snapshot = dict(task.input_snapshot or {})
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        run_missing = run is None or bool(run.is_deleted)
        unauthorized = task.kind != "classification"
        params: dict = {}
        project_id: int | None = None
        tenant_id = task.tenant_id
        if run_missing:
            unauthorized = True
        else:
            # URL classification 的 project_id 从有效 run 上下文获取，
            # 与 MonitorProject 存在性无关；project 软删仅置 unauthorized。
            project_id = int(run.project_id)
            params = dict(run.params or {})
            if int(run.id) != int(claimed_run_id):
                unauthorized = True
            if run.tenant_id is not None and task.tenant_id != run.tenant_id:
                unauthorized = True
            project = db.get(MonitorProject, int(run.project_id))
            if project is None or project.is_deleted:
                unauthorized = True
            else:
                tenant_id = project.tenant_id
        return _TaskContext(
            task_id=int(task.id),
            run_id=int(task.run_id),
            project_id=project_id,
            tenant_id=tenant_id,
            normalized_domain=str(task.normalized_domain or ""),
            site_name=task.site_name,
            article_type_code=task.article_type_code,
            article_type_name=task.article_type_name,
            snapshot=snapshot,
            params=params,
            unauthorized=unauthorized,
            run_missing=run_missing,
        )
    finally:
        db.close()


def _recover_context_from_claimed(
    session_factory: Callable[[], Session],
    claimed: tasks_repo.ClaimedSkeletonTask,
) -> _TaskContext | None:
    """认领后 _load_context 不可用时，仅在 task 行仍可 fencing 时重建上下文。"""
    db = session_factory()
    try:
        task = db.get(SkeletonTask, claimed.task_id)
        if task is None or task.is_deleted:
            return None
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        run_missing = run is None or bool(run.is_deleted)
        params = dict(run.params or {}) if run is not None and not run.is_deleted else {}
        return _TaskContext(
            task_id=int(task.id),
            run_id=int(task.run_id),
            project_id=(
                int(run.project_id)
                if run is not None and not run.is_deleted
                else None
            ),
            tenant_id=task.tenant_id,
            normalized_domain=str(task.normalized_domain or ""),
            site_name=task.site_name,
            article_type_code=task.article_type_code,
            article_type_name=task.article_type_name,
            snapshot=dict(task.input_snapshot or {}),
            params=params,
            unauthorized=True,
            run_missing=run_missing,
        )
    finally:
        db.close()


def _safe_source(ctx: _TaskContext) -> SourceGroup:
    try:
        return _source_from_context(ctx)
    except Exception:
        return SourceGroup(
            normalized_domain=ctx.normalized_domain,
            site_name=ctx.site_name or ctx.normalized_domain,
            citation_count=0,
            urls=[],
        )


def _lookup_reuse(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    url_hashes: Sequence[str],
    prompt_version: int,
) -> dict[str, skeleton_repo.ClassificationReuseHit]:
    db = session_factory()
    try:
        return skeleton_repo.lookup_latest_successful_classifications(
            db,
            project_id=project_id,
            url_hashes=url_hashes,
            prompt_version=prompt_version,
            exclude_run_id=run_id,
        )
    finally:
        db.close()


def _classification_row(
    *,
    ctx: _TaskContext,
    source: SourceGroup,
    cited: CitedUrl,
    code: str | None,
    model_name: str | None,
    prompt_version: int,
    scored: Any | None = None,
) -> dict[str, Any]:
    return {
        "run_id": ctx.run_id,
        "project_id": ctx.project_id,
        "tenant_id": ctx.tenant_id,
        "normalized_domain": source.normalized_domain,
        "site_name": source.site_name,
        "url": cited.url,
        "normalized_url": cited.normalized_url,
        "url_hash": _url_hash(cited.normalized_url),
        "title": cited.title,
        "article_type_code": code,
        "citation_count": int(cited.citation_count),
        "prompt_coverage_count": int(cited.prompt_coverage_count),
        "run_coverage_count": int(cited.run_coverage_count),
        "source_score": getattr(scored, "source_score", None),
        "source_score_breakdown": getattr(scored, "score_breakdown", None),
        "ai_platform_counts": dict(cited.ai_platform_counts),
        "quoted_texts": list(cited.quoted_texts),
        "model_name": model_name,
        "classification_prompt_version": prompt_version,
    }


def _combo_rows(
    *,
    ctx: _TaskContext,
    source: SourceGroup,
    codes: dict[str, str | None],
    now: datetime,
) -> list[dict[str, Any]]:
    snapshot = ctx.snapshot
    snap_by_url = {
        str(item["url"]): dict(item) for item in (snapshot.get("urls") or [])
    }
    grouped: dict[str, list[dict]] = defaultdict(list)
    for cited in source.urls:
        code = codes.get(cited.url)
        if not code:
            continue
        article_type = get_skeleton_article_type(code)
        if article_type is None:
            continue
        item = snap_by_url.get(cited.url)
        if item is None:
            continue
        grouped[code].append(item)

    rows: list[dict[str, Any]] = []
    for type_code, url_items in sorted(grouped.items()):
        article_type = get_skeleton_article_type(type_code)
        if article_type is None:
            continue
        rows.append(
            {
                "run_id": ctx.run_id,
                "tenant_id": ctx.tenant_id,
                "kind": "combo",
                "normalized_domain": source.normalized_domain,
                "site_name": source.site_name,
                "article_type_code": type_code,
                "article_type_name": article_type.name,
                "input_snapshot": {"urls": url_items},
                "status": "pending",
                "next_dispatch_at": now,
            }
        )
    return rows


def _persist_success(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    source: SourceGroup,
    codes: dict[str, str | None],
    model_name_by_url: dict[str, str | None],
    prompt_version: int,
    now: datetime,
) -> tuple[Literal["succeeded", "skipped"], list[int]]:
    scored_by_url = {
        item.normalized_url: item for item in source_scored_urls(source)
    }
    classification_rows = [
        _classification_row(
            ctx=ctx,
            source=source,
            cited=cited,
            code=codes.get(cited.url),
            model_name=model_name_by_url.get(cited.url),
            prompt_version=prompt_version,
            scored=scored_by_url.get(cited.normalized_url),
        )
        for cited in source.urls
    ]
    classified_delta = sum(1 for cited in source.urls if codes.get(cited.url))
    failed_delta = len(source.urls) - classified_delta
    db = session_factory()
    try:
        # fencing 必须先于业务行；迟到 attempt 整事务不写分类/combo/计数。
        if not tasks_repo.complete_running_attempt(
            db,
            ctx.task_id,
            claimed_attempt=claimed_attempt,
            status="succeeded",
            now=now,
        ):
            db.rollback()
            return "skipped", []
        skeleton_repo.bulk_insert_classifications(db, classification_rows)
        if not skeleton_repo.atomic_increment_after_classification(
            db,
            run_id=ctx.run_id,
            classified_delta=classified_delta,
            failed_delta=failed_delta,
            combo_delta=0,
        ):
            db.rollback()
            return "skipped", []
        db.commit()
        return "succeeded", []
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _persist_failure(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    source: SourceGroup,
    now: datetime,
    summary: dict,
) -> Literal["failed", "skipped"]:
    if ctx.run_missing:
        db = session_factory()
        try:
            if not tasks_repo.complete_running_attempt(
                db,
                ctx.task_id,
                claimed_attempt=claimed_attempt,
                status="failed",
                now=now,
                error_summary=summary,
            ):
                db.rollback()
                return "skipped"
            db.commit()
            ensure_dimension_combo_manifest(session_factory, ctx.run_id, now=now)
            return "failed"
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    db = session_factory()
    try:
        if not tasks_repo.complete_running_attempt(
            db,
            ctx.task_id,
            claimed_attempt=claimed_attempt,
            status="failed",
            now=now,
            error_summary=summary,
        ):
            db.rollback()
            return "skipped"
        if not _apply_classification_failure_rows(
            db, ctx=ctx, source=source, now=now
        ):
            db.rollback()
            return "skipped"
        db.commit()
        ensure_dimension_combo_manifest(session_factory, ctx.run_id, now=now)
        return "failed"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _apply_classification_failure_rows(
    db: Session,
    *,
    ctx: _TaskContext,
    source: SourceGroup,
    now: datetime,
) -> bool:
    hashes = [_url_hash(cited.normalized_url) for cited in source.urls]
    existing = skeleton_repo.list_existing_classification_hashes(
        db, run_id=ctx.run_id, url_hashes=hashes
    )
    scored_by_url = {
        item.normalized_url: item for item in source_scored_urls(source)
    }
    null_rows: list[dict[str, Any]] = []
    for cited in source.urls:
        url_hash = _url_hash(cited.normalized_url)
        if url_hash in existing:
            continue
        null_rows.append(
            _classification_row(
                ctx=ctx,
                source=source,
                cited=cited,
                code=None,
                model_name=None,
                prompt_version=int(
                    ctx.params.get("classification_prompt_version")
                    or CLASSIFICATION_PROMPT_VERSION
                ),
                scored=scored_by_url.get(cited.normalized_url),
            )
        )
    if null_rows:
        skeleton_repo.bulk_insert_classifications(db, null_rows)
    if not skeleton_repo.atomic_increment_after_classification(
        db,
        run_id=ctx.run_id,
        classified_delta=0,
        failed_delta=len(null_rows),
        combo_delta=0,
    ):
        return False
    return True


def persist_lease_exhausted_failure(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime,
) -> bool:
    """lease 耗尽：CAS 失败 task，补 NULL 分类行且不建 combo。"""
    db = session_factory()
    try:
        task = tasks_repo.get_by_id(db, task_id)
        if task is None or task.is_deleted or task.kind != "classification":
            db.rollback()
            return False
        ctx = _context_from_loaded_task(db, task)
        source = _safe_source(ctx)
        summary = build_error_summary(message="lease_exhausted", stage="pipeline")
        if not tasks_repo.fail_expired_task(
            db, task_id, now=now, error_summary=summary
        ):
            db.rollback()
            return False
        parent = db.get(SkeletonAnalysisRun, ctx.run_id)
        parent_running = (
            parent is not None
            and not bool(parent.is_deleted)
            and parent.status == "running"
        )
        if parent_running and not _apply_classification_failure_rows(
            db, ctx=ctx, source=source, now=now
        ):
            db.rollback()
            return False
        db.commit()
        if parent_running:
            ensure_dimension_combo_manifest(session_factory, ctx.run_id, now=now)
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _context_from_loaded_task(db: Session, task: SkeletonTask) -> _TaskContext:
    run = db.get(SkeletonAnalysisRun, int(task.run_id))
    run_missing = run is None or bool(run.is_deleted)
    params = dict(run.params or {}) if run is not None and not run.is_deleted else {}
    return _TaskContext(
        task_id=int(task.id),
        run_id=int(task.run_id),
        project_id=(
            int(run.project_id) if run is not None and not run.is_deleted else None
        ),
        tenant_id=task.tenant_id,
        normalized_domain=str(task.normalized_domain or ""),
        site_name=task.site_name,
        article_type_code=task.article_type_code,
        article_type_name=task.article_type_name,
        snapshot=dict(task.input_snapshot or {}),
        params=params,
        unauthorized=False,
        run_missing=run_missing,
    )


def _build_default_skeleton_classify_llm(
    cfg: Any,
    *,
    run_id: int,
    project_id: int,
    tenant_id: int | None,
    classify_model: str | None = None,
) -> Any:
    """骨架 URL 分类默认 LLM：必须携带 failure_context，避免无参 from_settings TypeError。"""
    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMFailureSource,
        build_llm_failure_sink,
    )
    from app.geo_generate.services.llm import GenerateLlm

    frozen_name = str(classify_model or "").strip()
    overlay = SimpleNamespace(
        GEO_GENERATE_LLM_MODEL=frozen_name
        or getattr(cfg, "GEO_GENERATE_LLM_MODEL", ""),
        GEO_GENERATE_LLM_BASE_URL=getattr(cfg, "GEO_GENERATE_LLM_BASE_URL", ""),
        GEO_GENERATE_LLM_API_KEY=getattr(cfg, "GEO_GENERATE_LLM_API_KEY", ""),
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=getattr(
            cfg, "GEO_GENERATE_LLM_TIMEOUT_SECONDS", 120
        ),
    )
    classify_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY,
        operation="classify_skeleton_urls",
        biz_type="skeleton_analysis_run",
        biz_id=str(run_id),
        project_id=project_id,
        run_id=run_id,
        tenant_id=tenant_id,
    )
    return GenerateLlm.from_settings(
        overlay,
        failure_context=classify_context,
        failure_sink=build_llm_failure_sink(),
    )


def _resolve_classify_llm(
    classify_llm_factory: Callable[[int, int, int | None], Any] | None,
    *,
    settings: Any | None,
    run_id: int,
    project_id: int,
    tenant_id: int | None,
    classify_model: str | None = None,
) -> Any:
    if classify_llm_factory is not None:
        return classify_llm_factory(run_id, project_id, tenant_id)
    from app.geo_generate.services.skeleton.pipeline import _resolve_settings

    return _build_default_skeleton_classify_llm(
        _resolve_settings(settings),
        run_id=run_id,
        project_id=project_id,
        tenant_id=tenant_id,
        classify_model=classify_model,
    )


def _dispatch_combo_ids(
    dispatch_combos: Callable[[Sequence[int]], None] | None,
    combo_ids: Sequence[int],
) -> None:
    if not combo_ids or dispatch_combos is None:
        return
    try:
        dispatch_combos(combo_ids)
    except Exception:
        logger.exception(
            "[骨架分析] 分类成功后投递 combo 失败 combo_ids=%s",
            list(combo_ids),
        )


def execute_classification_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    classify_llm_factory: Callable[[int, int, int | None], Any] | None = None,
    dispatch_combos: Callable[[Sequence[int]], None] | None = None,
    settings: Any | None = None,
) -> Literal["succeeded", "failed", "skipped"]:
    cfg = _cfg(settings)
    now = now_store()
    claimed = _claim(session_factory, task_id, now=now, settings=cfg)
    if claimed is None:
        return "skipped"

    ctx: _TaskContext | None = None
    source: SourceGroup | None = None
    codes: dict[str, str | None] = {}
    model_name_by_url: dict[str, str | None] = {}
    prompt_version = CLASSIFICATION_PROMPT_VERSION
    try:
        ctx = _load_context(
            session_factory, task_id=task_id, claimed_run_id=claimed.run_id
        )
        if ctx is None:
            ctx = _recover_context_from_claimed(session_factory, claimed)
            if ctx is None:
                return "skipped"
            return _persist_failure(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                source=_safe_source(ctx),
                now=now,
                summary=build_error_summary(
                    message="run_or_project_unavailable",
                    stage="context",
                ),
            )

        source = _source_from_context(ctx)
        if ctx.unauthorized:
            return _persist_failure(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                source=source,
                now=now,
                summary=build_error_summary(
                    message="run_or_project_unavailable",
                    stage="context",
                ),
            )

        prompt_version = int(
            ctx.params.get("classification_prompt_version")
            or CLASSIFICATION_PROMPT_VERSION
        )
        classify_model = str(ctx.params.get("classify_model") or "").strip() or None
        batch_size = int(ctx.params.get("classify_batch_size") or _DEFAULT_BATCH_SIZE)
        if batch_size < 1:
            batch_size = _DEFAULT_BATCH_SIZE

        hashes = [_url_hash(cited.normalized_url) for cited in source.urls]
        reuse_by_hash = _lookup_reuse(
            session_factory,
            project_id=ctx.project_id,
            run_id=ctx.run_id,
            url_hashes=hashes,
            prompt_version=prompt_version,
        )

        pending: list[CitedUrl] = []
        for cited in source.urls:
            hit = reuse_by_hash.get(_url_hash(cited.normalized_url))
            if hit is not None:
                codes[cited.url] = hit.article_type_code
                model_name_by_url[cited.url] = hit.model_name
            else:
                pending.append(cited)

        # LLM 必须在写事务外；复用命中的 URL 不进入 classify_source_urls。
        if pending:
            llm = _resolve_classify_llm(
                classify_llm_factory,
                settings=settings,
                run_id=ctx.run_id,
                project_id=ctx.project_id,
                tenant_id=ctx.tenant_id,
                classify_model=classify_model,
            )
            pending_source = SourceGroup(
                normalized_domain=source.normalized_domain,
                site_name=source.site_name,
                citation_count=source.citation_count,
                urls=pending,
            )
            new_codes = classify_source_urls(
                llm, source=pending_source, batch_size=batch_size
            )
            codes.update(new_codes)
            for cited in pending:
                model_name_by_url.setdefault(cited.url, classify_model)
    except Exception as exc:
        logger.exception(
            "[骨架分析] 信源分类基础设施失败 task_id=%s run_id=%s",
            claimed.task_id,
            claimed.run_id,
        )
        if ctx is None:
            ctx = _recover_context_from_claimed(session_factory, claimed)
            if ctx is None:
                return "skipped"
        if source is None:
            source = _safe_source(ctx)
        return _persist_failure(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            source=source,
            now=now,
            summary=build_error_summary(
                message="classification_failed",
                stage="context",
                exc=exc,
            ),
        )

    try:
        outcome, combo_ids = _persist_success(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            source=source,
            codes=codes,
            model_name_by_url=model_name_by_url,
            prompt_version=prompt_version,
            now=now,
        )
    except Exception as exc:
        logger.exception(
            "[骨架分析] 信源分类成功事务失败 task_id=%s run_id=%s",
            ctx.task_id,
            ctx.run_id,
        )
        summary = build_error_summary(
            message="classification_persist_failed",
            stage="persist",
            exc=exc,
        )
        return _persist_failure(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            source=source,
            now=now,
            summary=summary,
        )

    if outcome == "succeeded":
        combo_ids = ensure_dimension_combo_manifest(
            session_factory, ctx.run_id, now=now
        )
        _dispatch_combo_ids(dispatch_combos, combo_ids)
    return outcome

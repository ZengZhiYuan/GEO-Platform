"""单组合 Worker：认领、事务外 Agent/抓取、带 fencing 的成功/失败短事务。"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal

import httpx
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.skeleton.agents.chromium_process_runtime import (
    get_process_playwright_runtime,
    run_on_process_loop,
)
from app.geo_generate.skeleton.agents.doh_resolver import DohDnsResolver
from app.geo_generate.skeleton.agents.fetch_security import UrlSecurityPolicy
from app.geo_generate.skeleton.agents.fetch_tool import (
    FetchOutcome,
    TieredUrlFetcher,
    extract_with_trafilatura,
)
from app.geo_generate.skeleton.agents.playwright_runtime import PlaywrightRuntime
from app.geo_generate.skeleton.agents.skeleton_agent import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    analyze_combo,
    build_skeleton_chat_model,
)
from app.geo_generate.skeleton.article_types import get_skeleton_article_type
from app.geo_generate.skeleton.models import (
    SkeletonAnalysisRun,
    SkeletonTask,
)
from app.geo_generate.skeleton import repo_runs as skeleton_repo
from app.geo_generate.skeleton import repo_tasks as tasks_repo
from app.geo_generate.core.error_summary import build_error_summary
from app.geo_generate.skeleton.prompts import SKELETON_PROMPT_VERSION
from app.geo_monitoring.models import MonitorProject

logger = logging.getLogger(__name__)

FetcherFactory = Callable[..., Any]

_DEFAULT_LEASE_SECONDS = 2100
_DEFAULT_MAX_ATTEMPTS = 2
_DEFAULT_MAX_STEPS = 100
_DEFAULT_FETCH_TIMEOUT = 20
_DEFAULT_MAX_BYTES = 2_000_000
_DEFAULT_MAX_CHARS = 8000

_DNS_RESOLVER = DohDnsResolver()


@dataclass(frozen=True, slots=True)
class _TaskContext:
    task_id: int
    run_id: int
    project_id: int
    tenant_id: int | None
    snapshot: dict
    params: dict
    unauthorized: bool
    run_missing: bool


@dataclass
class _RecordingFetcher:
    """包装 fetcher，收集 per-URL 台账供落库。"""

    _inner: Any
    outcomes: list[FetchOutcome] = field(default_factory=list)

    async def fetch_once(self, url: str) -> FetchOutcome:
        outcome = await self._inner.fetch_once(url)
        self.outcomes.append(outcome)
        return outcome


async def _default_dns_resolver(host: str) -> list[str]:
    return await _DNS_RESOLVER.resolve(host)


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _cfg(settings: Any | None) -> Any:
    return settings if settings is not None else SimpleNamespace()


def _settings_int(settings: Any, name: str, default: int) -> int:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return int(value)


def _params_int(params: dict, name: str, default: int) -> int:
    value = params.get(name)
    if value is None:
        return default
    return int(value)


def _claim(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime,
    settings: Any,
) -> tasks_repo.ClaimedSkeletonTask | None:
    lease_seconds = _settings_int(
        settings, "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS", _DEFAULT_LEASE_SECONDS
    )
    max_attempts = _settings_int(
        settings, "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS", _DEFAULT_MAX_ATTEMPTS
    )
    db = session_factory()
    try:
        claimed = tasks_repo.claim_pending_task(
            db,
            task_id,
            kind="combo",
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
        unauthorized = task.kind != "combo"
        params: dict = {}
        project_id = int(task.project_id)
        tenant_id = task.tenant_id
        if run_missing:
            unauthorized = True
        else:
            params = dict(run.params or {})
            if int(run.id) != int(claimed_run_id):
                unauthorized = True
            if int(run.project_id) != int(task.project_id):
                unauthorized = True
            project = db.get(MonitorProject, int(run.project_id))
            if project is None or project.is_deleted:
                unauthorized = True
            else:
                project_id = int(project.id)
                tenant_id = project.tenant_id
        return _TaskContext(
            task_id=int(task.id),
            run_id=int(task.run_id),
            project_id=project_id,
            tenant_id=tenant_id,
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
            project_id=int(task.project_id),
            tenant_id=task.tenant_id,
            snapshot=dict(task.input_snapshot or {}),
            params=params,
            unauthorized=True,
            run_missing=run_missing,
        )
    finally:
        db.close()


def _combo_from_snapshot(snapshot: dict) -> ComboInput:
    type_code = str(snapshot.get("article_type_code") or "")
    article_type = get_skeleton_article_type(type_code)
    if article_type is None:
        raise ValueError(f"unknown article_type_code: {type_code}")
    domain = str(snapshot.get("normalized_domain") or "")
    urls: list[ComboUrlInput] = []
    for item in snapshot.get("urls") or []:
        url = str(item["url"])
        urls.append(
            ComboUrlInput(
                url=url,
                title=item.get("title"),
                citation_count=int(item.get("citation_count") or 0),
                ai_platform_counts=dict(item.get("ai_platform_counts") or {}),
                quoted_texts=list(item.get("quoted_texts") or []),
            )
        )
    return ComboInput(
        normalized_domain=domain,
        site_name=str(snapshot.get("site_name") or domain),
        article_type=article_type,
        urls=urls,
    )


def _resolve_agent_model(
    agent_model: Any | None,
    *,
    params: dict,
    settings: Any | None,
) -> Any:
    if agent_model is not None:
        return agent_model
    frozen_name = str(params.get("agent_model") or "").strip()
    cfg = settings if settings is not None else SimpleNamespace()
    overlay = SimpleNamespace(
        GEO_GENERATE_SKELETON_LLM_MODEL=frozen_name
        or getattr(cfg, "GEO_GENERATE_SKELETON_LLM_MODEL", ""),
        GEO_GENERATE_LLM_MODEL=getattr(cfg, "GEO_GENERATE_LLM_MODEL", ""),
        GEO_GENERATE_LLM_BASE_URL=getattr(cfg, "GEO_GENERATE_LLM_BASE_URL", ""),
        GEO_GENERATE_LLM_API_KEY=getattr(cfg, "GEO_GENERATE_LLM_API_KEY", ""),
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=getattr(
            cfg, "GEO_GENERATE_LLM_TIMEOUT_SECONDS", 120
        ),
    )
    return build_skeleton_chat_model(overlay)


def _normalize_method_counts(raw: dict[str, int] | None) -> dict[str, int]:
    counts = dict(raw or {})
    return {
        "trafilatura": int(counts.get("trafilatura", 0)),
        "playwright": int(counts.get("playwright", 0)),
    }


def _merge_platform_counts(urls: list[ComboUrlInput]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for item in urls:
        for platform, count in item.ai_platform_counts.items():
            merged[platform] = merged.get(platform, 0) + int(count)
    return merged


def _hash_by_url(snapshot: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in snapshot.get("urls") or []:
        url = str(item["url"])
        normalized = str(item.get("normalized_url") or url)
        mapping[url] = _url_hash(normalized)
    return mapping


def _fetch_outcome_updates(
    snapshot: dict, outcomes: list[FetchOutcome]
) -> list[skeleton_repo.FetchOutcomeUpdate]:
    hashes = _hash_by_url(snapshot)
    updates: list[skeleton_repo.FetchOutcomeUpdate] = []
    for outcome in outcomes:
        url_hash = hashes.get(outcome.url)
        if not url_hash:
            continue
        if outcome.ok and outcome.method:
            updates.append(
                skeleton_repo.FetchOutcomeUpdate(
                    url_hash=url_hash,
                    status="succeeded",
                    method=outcome.method,
                    error=None,
                )
            )
            continue
        error = outcome.fallback_error or outcome.primary_error or "fetch_failed"
        updates.append(
            skeleton_repo.FetchOutcomeUpdate(
                url_hash=url_hash,
                status="skipped",
                method=None,
                error=error[:64],
            )
        )
    return updates


def _guide_row(
    *,
    ctx: _TaskContext,
    combo: ComboInput,
    result: ComboResult,
) -> dict[str, Any]:
    summary = result.fetch_summary
    return {
        "run_id": ctx.run_id,
        "project_id": ctx.project_id,
        "tenant_id": ctx.tenant_id,
        "normalized_domain": combo.normalized_domain,
        "site_name": combo.site_name,
        "article_type_code": combo.article_type.code,
        "article_type_name": combo.article_type.name,
        "status": result.status,
        "skip_reason": result.skip_reason,
        "url_count": len(combo.urls),
        "citation_count": sum(int(item.citation_count) for item in combo.urls),
        "ai_platform_counts": _merge_platform_counts(combo.urls),
        "fetch_total": summary.total,
        "fetch_attempted": summary.attempted,
        "fetch_succeeded": summary.succeeded,
        "fetch_skipped": summary.skipped,
        "fetch_method_counts": _normalize_method_counts(summary.method_counts),
        "guide_markdown": result.markdown if result.status == "succeeded" else None,
        "model_name": str(ctx.params.get("agent_model") or "").strip() or None,
        "prompt_version": _params_int(
            ctx.params, "prompt_version", SKELETON_PROMPT_VERSION
        ),
    }


def _persist_success(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    combo: ComboInput,
    result: ComboResult,
    fetch_outcomes: list[FetchOutcome],
    now: datetime,
) -> Literal["succeeded", "skipped"]:
    updates = _fetch_outcome_updates(ctx.snapshot, fetch_outcomes)
    skipped = result.status != "succeeded"
    db = session_factory()
    try:
        if not tasks_repo.complete_running_attempt(
            db,
            ctx.task_id,
            claimed_attempt=claimed_attempt,
            status="succeeded",
            now=now,
        ):
            db.rollback()
            return "skipped"
        if updates:
            skeleton_repo.bulk_update_fetch_outcomes(
                db, run_id=ctx.run_id, outcomes=updates
            )
        skeleton_repo.insert_guides(db, [_guide_row(ctx=ctx, combo=combo, result=result)])
        increment_ok = skeleton_repo.atomic_increment_after_combo(
            db,
            run_id=ctx.run_id,
            succeeded_delta=0 if skipped else 1,
            skipped_delta=1 if skipped else 0,
        )
        if not increment_ok:
            db.rollback()
            return "skipped"
        skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        return "succeeded"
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
    now: datetime,
    summary: dict,
) -> Literal["failed", "skipped"]:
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
        if ctx.run_missing:
            db.commit()
            return "failed"
        if not skeleton_repo.atomic_increment_after_combo(
            db, run_id=ctx.run_id, failed_delta=1
        ):
            db.rollback()
            return "skipped"
        skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        return "failed"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def persist_lease_exhausted_failure(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime,
) -> bool:
    """lease 耗尽：CAS 失败 combo task 并计 combo_failed。"""
    db = session_factory()
    try:
        task = tasks_repo.get_by_id(db, task_id)
        if task is None or task.is_deleted or task.kind != "combo":
            db.rollback()
            return False
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        run_missing = run is None or bool(run.is_deleted)
        summary = build_error_summary(message="lease_exhausted", stage="pipeline")
        if not tasks_repo.fail_expired_task(
            db, task_id, now=now, error_summary=summary
        ):
            db.rollback()
            return False
        parent_running = (
            not run_missing and run is not None and run.status == "running"
        )
        if parent_running and not skeleton_repo.atomic_increment_after_combo(
            db, run_id=int(task.run_id), failed_delta=1
        ):
            db.rollback()
            return False
        if parent_running:
            skeleton_repo.try_finalize_run(db, run_id=int(task.run_id), now=now)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _fail_after_claim(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    now: datetime,
    message: str,
    stage: str,
    exc: BaseException | None = None,
) -> Literal["failed", "skipped"]:
    return _persist_failure(
        session_factory,
        ctx=ctx,
        claimed_attempt=claimed_attempt,
        now=now,
        summary=build_error_summary(message=message, stage=stage, exc=exc),
    )


async def _analyze_combo_async(
    *,
    combo: ComboInput,
    model: Any,
    runtime: PlaywrightRuntime,
    fetcher_factory: FetcherFactory | None,
    max_steps: int,
    fetch_timeout: float,
    max_bytes: int,
    max_chars: int,
    run_id: int,
) -> tuple[ComboResult, list[FetchOutcome]]:
    allowed = {item.url for item in combo.urls}
    policy = UrlSecurityPolicy(allowed, _default_dns_resolver)
    timeout = httpx.Timeout(fetch_timeout)
    async with httpx.AsyncClient(follow_redirects=False, timeout=timeout) as http_client:
        if fetcher_factory is not None:
            inner = fetcher_factory(
                runtime=runtime,
                security_policy=policy,
                http_client=http_client,
                allowed_urls=allowed,
            )
        else:
            inner = TieredUrlFetcher(
                http_client=http_client,
                extractor=extract_with_trafilatura,
                playwright_runtime=runtime,
                security_policy=policy,
                max_bytes=max_bytes,
                max_chars=max_chars,
            )
        fetcher = _RecordingFetcher(inner)
        result = await analyze_combo(
            combo=combo,
            model=model,
            fetcher=fetcher,
            max_steps=max_steps,
            run_id=run_id,
        )
        return result, list(fetcher.outcomes)


def execute_combo_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    agent_model: Any | None = None,
    fetcher_factory: FetcherFactory | None = None,
    chromium_provider: Callable[[], PlaywrightRuntime] | None = None,
    settings: Any | None = None,
) -> Literal["succeeded", "failed", "skipped"]:
    cfg = _cfg(settings)
    now = now_store()
    claimed = _claim(session_factory, task_id, now=now, settings=cfg)
    if claimed is None:
        return "skipped"

    ctx: _TaskContext | None = None
    combo: ComboInput | None = None
    result: ComboResult | None = None
    fetch_outcomes: list[FetchOutcome] = []
    try:
        ctx = _load_context(
            session_factory, task_id=task_id, claimed_run_id=claimed.run_id
        )
        if ctx is None:
            ctx = _recover_context_from_claimed(session_factory, claimed)
            if ctx is None:
                return "skipped"
            return _fail_after_claim(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                now=now,
                message="run_or_project_unavailable",
                stage="context",
            )
        if ctx.unauthorized:
            return _fail_after_claim(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                now=now,
                message="run_or_project_unavailable",
                stage="context",
            )

        combo = _combo_from_snapshot(ctx.snapshot)
        max_steps = _params_int(ctx.params, "agent_max_steps", _DEFAULT_MAX_STEPS)
        if max_steps < 1:
            max_steps = _DEFAULT_MAX_STEPS
        fetch_timeout = float(
            _params_int(ctx.params, "fetch_timeout_seconds", _DEFAULT_FETCH_TIMEOUT)
        )
        max_bytes = _params_int(ctx.params, "fetch_max_bytes", _DEFAULT_MAX_BYTES)
        max_chars = _params_int(ctx.params, "fetch_max_chars", _DEFAULT_MAX_CHARS)
        model = _resolve_agent_model(
            agent_model, params=ctx.params, settings=settings
        )
        provider = chromium_provider or (
            lambda: get_process_playwright_runtime(settings)
        )
        runtime = provider()
        result, fetch_outcomes = run_on_process_loop(
            _analyze_combo_async(
                combo=combo,
                model=model,
                runtime=runtime,
                fetcher_factory=fetcher_factory,
                max_steps=max_steps,
                fetch_timeout=fetch_timeout,
                max_bytes=max_bytes,
                max_chars=max_chars,
                run_id=ctx.run_id,
            )
        )
    except Exception as exc:
        logger.exception(
            "[骨架分析] 组合基础设施失败 task_id=%s run_id=%s",
            claimed.task_id,
            claimed.run_id,
        )
        if ctx is None:
            ctx = _recover_context_from_claimed(session_factory, claimed)
            if ctx is None:
                return "skipped"
        return _fail_after_claim(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            now=now,
            message="combo_failed",
            stage="context",
            exc=exc,
        )

    assert combo is not None
    assert result is not None
    try:
        return _persist_success(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            combo=combo,
            result=result,
            fetch_outcomes=fetch_outcomes,
            now=now,
        )
    except Exception as exc:
        logger.exception(
            "[骨架分析] 组合成功事务失败 task_id=%s run_id=%s",
            ctx.task_id,
            ctx.run_id,
        )
        return _fail_after_claim(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            now=now,
            message="combo_persist_failed",
            stage="persist",
            exc=exc,
        )

"""单信源分类 Worker：认领、正文抓取+缓存、事务外 LLM、带 fencing 的成功/失败短事务。

Stage B 全流程（SPEC §4）：查正文缓存 + 分类复用（双命中免抓免分类）→
未命中抓取（复用 combo 抓取设施）→ 单次两级分类 → 落库 + 按叶子建 combo。
LLM 与抓取均在写事务外；计数器为 fetch/classified 两段口径。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.timezone import now_store, store_to_utc
from app.geo_generate.article_types import (
    get_skeleton_article_subtype,
    get_skeleton_article_type,
)
from app.geo_generate.clients.chromium_process_runtime import (
    get_process_playwright_runtime,
)
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton.classification import (
    CLASSIFICATION_PROMPT_VERSION,
    classify_source_urls,
)
from app.geo_generate.services.skeleton.classification_fetch import (
    DEFAULT_FETCH_CONCURRENCY as _DEFAULT_FETCH_CONCURRENCY,
    DEFAULT_FETCH_MAX_BYTES as _DEFAULT_MAX_BYTES,
    DEFAULT_FETCH_MAX_CHARS as _DEFAULT_MAX_CHARS,
    DEFAULT_FETCH_TIMEOUT_SECONDS as _DEFAULT_FETCH_TIMEOUT,
    SOURCE_ROUTE_DB_CITATION,
    SOURCE_ROUTE_EVERYINFRA,
    FetchOptions,
    FetcherFactory,
    fetch_and_cache_contents,
    fetch_and_cache_db_citation_contents,
    fetch_and_cache_everyinfra_contents,
    lookup_fresh_contents as _lookup_fresh_contents,
    lookup_reuse as _lookup_reuse,
    resolve_content_source_route,
    touch_contents as _touch_contents,
    url_hash as _url_hash,
)
from app.geo_generate.services.skeleton.classification_types import (
    TaskContext as _TaskContext,
    UrlResult as _UrlResult,
)
from app.geo_monitoring.models import MonitorProject

logger = logging.getLogger(__name__)

_DEFAULT_LEASE_SECONDS = 1200
_DEFAULT_MAX_ATTEMPTS = 2
_DEFAULT_BATCH_SIZE = 200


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
            )
        )
    return urls


def _source_from_context(ctx: _TaskContext) -> SourceGroup:
    """从 task 顶层身份字段重建分类输入，忽略 snapshot 根级历史同名键。"""
    return SourceGroup(
        normalized_domain=ctx.normalized_domain,
        site_name=ctx.site_name or ctx.normalized_domain,
        citation_count=0,
        urls=_urls_from_snapshot(ctx.snapshot),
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
        window_start: datetime | None = None
        window_end: datetime | None = None
        if run_missing:
            unauthorized = True
        else:
            # URL classification 的 project_id 从有效 run 上下文获取，
            # 与 MonitorProject 存在性无关；project 软删仅置 unauthorized。
            project_id = int(run.project_id)
            params = dict(run.params or {})
            window_start = (
                store_to_utc(run.window_start)
                if run.window_start is not None
                else None
            )
            window_end = (
                store_to_utc(run.window_end) if run.window_end is not None else None
            )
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
            window_start=window_start,
            window_end=window_end,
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
        run_available = run is not None and not run.is_deleted
        params = dict(run.params or {}) if run_available else {}
        return _TaskContext(
            task_id=int(task.id),
            run_id=int(task.run_id),
            project_id=int(run.project_id) if run_available else None,
            tenant_id=task.tenant_id,
            normalized_domain=str(task.normalized_domain or ""),
            site_name=task.site_name,
            article_type_code=task.article_type_code,
            article_type_name=task.article_type_name,
            snapshot=dict(task.input_snapshot or {}),
            params=params,
            unauthorized=True,
            run_missing=run_missing,
            window_start=(
                store_to_utc(run.window_start) if run_available else None
            ),
            window_end=store_to_utc(run.window_end) if run_available else None,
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


def _classification_row(
    *,
    ctx: _TaskContext,
    source: SourceGroup,
    cited: CitedUrl,
    result: _UrlResult,
    prompt_version: int,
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
        "article_type_code": result.article_type_code,
        "article_subtype_code": result.article_subtype_code,
        "content_id": result.content_id,
        "citation_count": int(cited.citation_count),
        "ai_platform_counts": dict(cited.ai_platform_counts),
        "quoted_texts": list(cited.quoted_texts),
        "model_name": result.model_name,
        "classification_prompt_version": prompt_version,
        "fetch_status": result.fetch_status,
        "fetch_method": result.fetch_method,
        "fetch_error": result.fetch_error,
    }


def _combo_rows(
    *,
    ctx: _TaskContext,
    source: SourceGroup,
    url_results: dict[str, _UrlResult],
    now: datetime,
) -> list[dict[str, Any]]:
    """按叶子类型建 combo：键 (domain, article_type_code, coalesce(subtype, ''))。

    article_type_name 取叶子名（有二级存二级名）；无子类一级与二级判不出
    统一为一级粒度组（article_subtype_code = ''）。
    """
    snapshot = ctx.snapshot
    snap_by_url = {
        str(item["url"]): dict(item) for item in (snapshot.get("urls") or [])
    }
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for cited in source.urls:
        result = url_results.get(cited.url)
        if result is None or result.article_type_code is None:
            continue
        type_code = result.article_type_code
        subtype = result.article_subtype_code or ""
        item = snap_by_url.get(cited.url)
        if item is None:
            continue
        grouped[(type_code, subtype)].append(item)

    rows: list[dict[str, Any]] = []
    for (type_code, subtype), url_items in sorted(grouped.items()):
        parent = get_skeleton_article_type(type_code)
        if parent is None:
            continue
        if subtype:
            leaf = get_skeleton_article_subtype(type_code, subtype)
            leaf_name = leaf.name if leaf is not None else parent.name
        else:
            leaf_name = parent.name
        rows.append(
            {
                "run_id": ctx.run_id,
                "tenant_id": ctx.tenant_id,
                "kind": "combo",
                "normalized_domain": source.normalized_domain,
                "site_name": source.site_name,
                "article_type_code": type_code,
                "article_subtype_code": subtype,
                "article_type_name": leaf_name,
                "input_snapshot": {"urls": url_items},
                "status": "pending",
                "next_dispatch_at": now,
            }
        )
    return rows


def _counters(url_results: dict[str, _UrlResult]) -> dict[str, int]:
    """run 计数器两段口径：fetch 全量、classified 仅统计进入分类的 URL。"""
    fetch_succeeded = sum(
        1 for r in url_results.values() if r.fetch_status == "succeeded"
    )
    fetch_failed = sum(1 for r in url_results.values() if r.fetch_status == "failed")
    classified = sum(1 for r in url_results.values() if r.article_type_code is not None)
    classification_failed = sum(
        1
        for r in url_results.values()
        if r.fetch_status == "succeeded" and r.article_type_code is None
    )
    return {
        "fetch_succeeded_delta": fetch_succeeded,
        "fetch_failed_delta": fetch_failed,
        "classified_delta": classified,
        "failed_delta": classification_failed,
    }


def _persist_success(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    source: SourceGroup,
    url_results: dict[str, _UrlResult],
    prompt_version: int,
    now: datetime,
) -> tuple[Literal["succeeded", "skipped"], list[int]]:
    classification_rows = [
        _classification_row(
            ctx=ctx,
            source=source,
            cited=cited,
            result=url_results[cited.url],
            prompt_version=prompt_version,
        )
        for cited in source.urls
    ]
    combo_rows = _combo_rows(ctx=ctx, source=source, url_results=url_results, now=now)
    counters = _counters(url_results)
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
        created_combos = (
            tasks_repo.insert_combo_tasks(db, combo_rows) if combo_rows else []
        )
        if not skeleton_repo.atomic_increment_after_classification(
            db,
            run_id=ctx.run_id,
            combo_delta=len(created_combos),
            **counters,
        ):
            db.rollback()
            return "skipped", []
        terminal = skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        # 推送在事务提交后执行（外部 HTTP 不进事务）；异常自吞不影响返回值
        week_push.maybe_push_after_finalize(
            db, run_id=ctx.run_id, terminal=terminal, now=now
        )
        return "succeeded", [int(row.id) for row in created_combos]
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
    url_results: dict[str, _UrlResult] | None,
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
        terminal = _apply_failure_rows(
            db, ctx=ctx, source=source, url_results=url_results, now=now
        )
        if terminal is None:
            db.rollback()
            return "skipped"
        db.commit()
        week_push.maybe_push_after_finalize(
            db, run_id=ctx.run_id, terminal=terminal, now=now
        )
        return "failed"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _apply_failure_rows(
    db: Session,
    *,
    ctx: _TaskContext,
    source: SourceGroup,
    url_results: dict[str, _UrlResult] | None,
    now: datetime,
) -> str | None:
    """失败路径写 NULL 分类行（fetch 状态随 url_results 保留）并计 fetch/分类计数。

    - ``url_results`` 为 None（context 阶段失败，未抓取）：全部 URL 计 fetch_failed
      占位（NULL 行 fetch_status='failed'），分类计数为 0，保证计数器 ck
      ``classified + classification_failed <= fetch_succeeded`` 恒成立。
    - 抓取已完成但分类/落库失败：fetch 状态按真实结果保留，进入分类的 URL
      计 classification_failed。
    """
    hashes = [_url_hash(cited.normalized_url) for cited in source.urls]
    existing = skeleton_repo.list_existing_classification_hashes(
        db, run_id=ctx.run_id, url_hashes=hashes
    )
    null_rows: list[dict[str, Any]] = []
    null_succeeded_fetch = 0  # 已抓取成功但分类失败的 null 行数（计 classification_failed）
    for cited in source.urls:
        url_hash = _url_hash(cited.normalized_url)
        if url_hash in existing:
            continue
        result = url_results.get(cited.url) if url_results is not None else None
        if result is not None:
            # 已抓取：保留真实 fetch 状态，分类列置 NULL
            row_result = _UrlResult(
                fetch_status=result.fetch_status,
                fetch_method=result.fetch_method,
                fetch_error=result.fetch_error,
                content_id=result.content_id,
                article_type_code=None,
                article_subtype_code=None,
                model_name=None,
            )
            if result.fetch_status == "succeeded":
                null_succeeded_fetch += 1
        else:
            row_result = _UrlResult(
                fetch_status="failed",
                fetch_method=None,
                fetch_error=None,
                content_id=None,
                article_type_code=None,
                article_subtype_code=None,
                model_name=None,
            )
        null_rows.append(
            _classification_row(
                ctx=ctx,
                source=source,
                cited=cited,
                result=row_result,
                prompt_version=int(
                    ctx.params.get("classification_prompt_version")
                    or CLASSIFICATION_PROMPT_VERSION
                ),
            )
        )
    if null_rows:
        skeleton_repo.bulk_insert_classifications(db, null_rows)
    if url_results is None:
        # context 阶段失败（未抓取）：全部 URL 计 fetch_failed 占位，
        # 分类计数为 0，保证计数器 ck
        # ``classified + classification_failed <= fetch_succeeded`` 恒成立。
        fetch_succeeded_delta = 0
        fetch_failed_delta = len(null_rows)
        failed_delta = 0
    else:
        fetch_succeeded_delta = sum(
            1 for r in url_results.values() if r.fetch_status == "succeeded"
        )
        fetch_failed_delta = sum(
            1 for r in url_results.values() if r.fetch_status == "failed"
        )
        # classification_failed 仅统计已抓取成功但分类失败的 URL
        # （fetch 失败占位行从未进入分类，不计入）
        failed_delta = null_succeeded_fetch
    if not skeleton_repo.atomic_increment_after_classification(
        db,
        run_id=ctx.run_id,
        fetch_succeeded_delta=fetch_succeeded_delta,
        fetch_failed_delta=fetch_failed_delta,
        failed_delta=failed_delta,
    ):
        return None
    # 返回终态供调用方在 commit 后触发推送钩子（None = 计数冲突未落）
    return skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)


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
        terminal: str | None = None
        if parent_running:
            terminal = _apply_failure_rows(
                db, ctx=ctx, source=source, url_results=None, now=now
            )
            if terminal is None:
                db.rollback()
                return False
        db.commit()
        if parent_running:
            week_push.maybe_push_after_finalize(
                db, run_id=ctx.run_id, terminal=terminal, now=now
            )
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _context_from_loaded_task(db: Session, task: SkeletonTask) -> _TaskContext:
    run = db.get(SkeletonAnalysisRun, int(task.run_id))
    run_missing = run is None or bool(run.is_deleted)
    run_available = run is not None and not run.is_deleted
    params = dict(run.params or {}) if run_available else {}
    return _TaskContext(
        task_id=int(task.id),
        run_id=int(task.run_id),
        project_id=int(run.project_id) if run_available else None,
        tenant_id=task.tenant_id,
        normalized_domain=str(task.normalized_domain or ""),
        site_name=task.site_name,
        article_type_code=task.article_type_code,
        article_type_name=task.article_type_name,
        snapshot=dict(task.input_snapshot or {}),
        params=params,
        unauthorized=False,
        run_missing=run_missing,
        window_start=store_to_utc(run.window_start) if run_available else None,
        window_end=store_to_utc(run.window_end) if run_available else None,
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


def _default_everyinfra_client_factory(
    cfg: Any, *, max_chars: int
) -> Callable[[], Any]:
    """未注入工厂时按 settings.EVERYINFR_APIKEY 构造客户端（缺密钥运行期软降级）。"""

    def _factory() -> Any:
        from app.geo_generate.clients.everyinfra_client import EveryInfraClient

        return EveryInfraClient(
            api_key=str(getattr(cfg, "EVERYINFR_APIKEY", "") or ""),
            max_chars=max_chars,
        )

    return _factory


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
    fetcher_factory: FetcherFactory | None = None,
    chromium_provider: Callable[[], Any] | None = None,
    everyinfra_client_factory: Callable[[], Any] | None = None,
    settings: Any | None = None,
) -> Literal["succeeded", "failed", "skipped"]:
    cfg = _cfg(settings)
    now = now_store()
    claimed = _claim(session_factory, task_id, now=now, settings=cfg)
    if claimed is None:
        return "skipped"

    ctx: _TaskContext | None = None
    source: SourceGroup | None = None
    url_results: dict[str, _UrlResult] = {}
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
                url_results=None,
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
                url_results=None,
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
        max_batch_size = int(ctx.params.get("classify_batch_size") or _DEFAULT_BATCH_SIZE)
        if max_batch_size < 1:
            max_batch_size = _DEFAULT_BATCH_SIZE
        token_budget = _settings_int(
            cfg, "GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET", 256000
        )
        token_budget = int(ctx.params.get("classify_token_budget") or token_budget)
        ttl_days = _settings_int(
            cfg, "GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS", 7
        )
        fetch_concurrency = _settings_int(
            cfg, "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY", _DEFAULT_FETCH_CONCURRENCY
        )
        fetch_timeout = float(
            _settings_int(cfg, "GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS", _DEFAULT_FETCH_TIMEOUT)
        )
        max_bytes = _settings_int(cfg, "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES", _DEFAULT_MAX_BYTES)
        max_chars = _settings_int(cfg, "GEO_GENERATE_SKELETON_FETCH_MAX_CHARS", _DEFAULT_MAX_CHARS)

        hashes = [_url_hash(cited.normalized_url) for cited in source.urls]
        reuse_by_hash = _lookup_reuse(
            session_factory,
            project_id=ctx.project_id,
            run_id=ctx.run_id,
            url_hashes=hashes,
            prompt_version=prompt_version,
        )
        fresh_contents = _lookup_fresh_contents(
            session_factory,
            project_id=ctx.project_id,
            url_hashes=hashes,
            ttl_days=ttl_days,
            now=now,
        )

        # 复用绑定矩阵（D8）：双命中免抓免分类；仅正文命中用缓存正文分类；
        # 正文未中必抓必分类。
        pending_fetch: list[CitedUrl] = []
        pending_classify: list[CitedUrl] = []
        touch_hashes: set[str] = set()
        for cited in source.urls:
            url_hash = _url_hash(cited.normalized_url)
            reuse = reuse_by_hash.get(url_hash)
            content = fresh_contents.get(url_hash)
            if reuse is not None and content is not None:
                url_results[cited.url] = _UrlResult(
                    fetch_status="succeeded",
                    fetch_method="cache",
                    fetch_error=None,
                    content_id=content.id,
                    article_type_code=reuse.article_type_code,
                    article_subtype_code=reuse.article_subtype_code,
                    model_name=reuse.model_name,
                )
                touch_hashes.add(url_hash)
            elif content is not None:
                pending_classify.append(cited)
                touch_hashes.add(url_hash)
            else:
                pending_fetch.append(cited)

        if touch_hashes:
            _touch_contents(
                session_factory,
                project_id=ctx.project_id,
                url_hashes=touch_hashes,
                run_id=ctx.run_id,
                now=now,
            )

        # 正文来源：缓存命中或抓取成功 → {url: content}
        bodies: dict[str, str] = {}
        content_id_by_url: dict[str, int] = {}
        method_by_url: dict[str, str] = {}
        for cited in pending_classify:
            content = fresh_contents.get(_url_hash(cited.normalized_url))
            if content is not None:
                bodies[cited.url] = content.content
                content_id_by_url[cited.url] = content.id
                method_by_url[cited.url] = "cache"

        # 抓取段（事务外；失败 URL 直接落 failed 结果，不进分类）
        if pending_fetch:
            fetch_options = FetchOptions(
                timeout_seconds=fetch_timeout,
                max_bytes=max_bytes,
                max_chars=max_chars,
                concurrency=fetch_concurrency,
            )
            route = resolve_content_source_route(source.normalized_domain)
            if route == SOURCE_ROUTE_DB_CITATION:
                # 小红书：数据库直供，不初始化 Playwright、不消费 fetcher_factory。
                fetched = fetch_and_cache_db_citation_contents(
                    session_factory,
                    project_id=ctx.project_id,
                    run_id=ctx.run_id,
                    items=pending_fetch,
                    normalized_domain=source.normalized_domain,
                    window_start=ctx.window_start,
                    window_end=ctx.window_end,
                    options=fetch_options,
                    now=now,
                )
            elif route == SOURCE_ROUTE_EVERYINFRA:
                # 知乎/抖音：外部 API 批量获取，失败直接标 failed、不回退爬虫。
                client_factory = everyinfra_client_factory or (
                    _default_everyinfra_client_factory(cfg, max_chars=max_chars)
                )
                fetched = fetch_and_cache_everyinfra_contents(
                    session_factory,
                    project_id=ctx.project_id,
                    run_id=ctx.run_id,
                    items=pending_fetch,
                    client=client_factory(),
                    options=fetch_options,
                    now=now,
                )
            else:
                provider = chromium_provider or (
                    lambda: get_process_playwright_runtime(settings)
                )
                runtime = provider()
                fetched = fetch_and_cache_contents(
                    session_factory,
                    project_id=ctx.project_id,
                    run_id=ctx.run_id,
                    items=pending_fetch,
                    fetcher_factory=fetcher_factory,
                    runtime=runtime,
                    options=fetch_options,
                    now=now,
                )
            for cited in pending_fetch:
                prepared = fetched.prepared_by_url.get(cited.url)
                if prepared is not None:
                    bodies[cited.url] = prepared.content
                    content_id_by_url[cited.url] = prepared.content_id
                    method_by_url[cited.url] = prepared.fetch_method
                    pending_classify.append(cited)
                else:
                    outcome = fetched.outcome_by_url.get(cited.url)
                    error = (
                        outcome.fallback_error
                        or outcome.primary_error
                        or "fetch_failed"
                        if outcome is not None
                        else "fetch_failed"
                    )
                    url_results[cited.url] = _UrlResult(
                        fetch_status="failed",
                        fetch_method=None,
                        fetch_error=error[:64],
                        content_id=None,
                        article_type_code=None,
                        article_subtype_code=None,
                        model_name=None,
                    )

        # 分类（LLM 必须在写事务外；正文即抓取层产出的全文）。
        # 先为待分类 URL 建立 fetch 占位（状态已定），LLM 成功后回填分类字段，
        # 保证 LLM 基础设施失败时 fetch 状态不失真。
        for cited in pending_classify:
            url_results[cited.url] = _UrlResult(
                fetch_status="succeeded",
                fetch_method=method_by_url.get(cited.url),
                fetch_error=None,
                content_id=content_id_by_url.get(cited.url),
                article_type_code=None,
                article_subtype_code=None,
                model_name=None,
            )
        if pending_classify:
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
                urls=pending_classify,
            )
            new_codes = classify_source_urls(
                llm,
                source=pending_source,
                bodies=bodies,
                token_budget=token_budget,
                max_batch_size=max_batch_size,
            )
            for cited in pending_classify:
                code = new_codes.get(cited.url)
                if code is None:
                    # 分类失败保留 fetch 占位（计入 classification_failed）
                    continue
                type_code, subtype = code
                url_results[cited.url] = _UrlResult(
                    fetch_status="succeeded",
                    fetch_method=method_by_url.get(cited.url),
                    fetch_error=None,
                    content_id=content_id_by_url.get(cited.url),
                    article_type_code=type_code,
                    article_subtype_code=subtype,
                    model_name=classify_model,
                )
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
            url_results=url_results or None,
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
            url_results=url_results,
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
            url_results=url_results,
            now=now,
            summary=summary,
        )

    if outcome == "succeeded":
        _dispatch_combo_ids(dispatch_combos, combo_ids)
    return outcome

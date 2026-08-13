"""信源文章骨架分析编排：run 创建、状态机与短事务边界。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.agents.doh_resolver import DohDnsResolver
from app.geo_generate.agents.fetch_security import UrlSecurityPolicy
from app.geo_generate.agents.fetch_tool import FetchOutcome, TieredUrlFetcher, extract_with_trafilatura
from app.geo_generate.agents.playwright_runtime import PlaywrightRuntime
from app.geo_generate.agents.skeleton_agent import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    analyze_combo,
    build_skeleton_chat_model,
)
from app.geo_generate.services.prompts import SKELETON_PROMPT_VERSION
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.error_summary import (
    build_error_summary,
    project_error_summary_message,
)
from app.geo_generate.services.llm import GenerateLlm
from app.geo_generate.services.skeleton_citations import (
    CitedUrl,
    SourceGroup,
    load_top_source_groups,
)
from app.geo_generate.services.skeleton_classification import (
    CLASSIFICATION_PROMPT_VERSION,
    classify_source_urls,
)
from app.geo_monitoring.models import MonitorProject

SkeletonPipelineOutcome = Literal["succeeded", "failed", "skipped"]

logger = logging.getLogger(__name__)

FetcherFactory = Callable[..., Any]


async def _gather_combos_bounded(
    items: list[_ComboWork],
    worker: Callable[[_ComboWork], Any],
    *,
    limit: int,
) -> list[_ComboOutcome]:
    """受控并发执行 combo worker；等全部结束后再按输入顺序返回或抛出首个异常。

    与 ``gather_bounded`` 不同：使用 ``return_exceptions=True``，避免首个失败
    使调用方过早进入 finally 并关闭仍被兄弟 worker 使用的共享 runtime/httpx。
    """
    if limit <= 0:
        raise ValueError("limit must be a positive integer")
    semaphore = asyncio.Semaphore(limit)

    async def run_one(item: _ComboWork) -> _ComboOutcome:
        async with semaphore:
            return await worker(item)

    results = await asyncio.gather(
        *(run_one(item) for item in items),
        return_exceptions=True,
    )
    first_error: BaseException | None = None
    outcomes: list[_ComboOutcome] = []
    for item in results:
        if isinstance(item, BaseException):
            if first_error is None:
                first_error = item
            continue
        outcomes.append(item)
    if first_error is not None:
        raise first_error
    return outcomes


@dataclass(frozen=True, slots=True)
class _ComboWork:
    normalized_domain: str
    site_name: str | None
    article_type_code: str
    article_type_name: str
    urls: list[CitedUrl]
    classification_by_url: dict[str, str]  # url -> url_hash


@dataclass(frozen=True, slots=True)
class _ComboOutcome:
    work: _ComboWork
    result: ComboResult
    fetch_outcomes: list[FetchOutcome]
    model_name: str | None


def _settings_int(settings: Any, name: str, default: int) -> int:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return int(value)


def _settings_str(settings: Any, name: str, default: str = "") -> str:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return str(value)


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _resolve_settings(settings: Any | None) -> Any:
    if settings is not None:
        return settings
    from app.core.config import get_settings

    return get_settings()


def create_skeleton_run(
    db: Session,
    *,
    project_id: int,
    now: datetime | None = None,
    settings: Any | None = None,
) -> SkeletonAnalysisRun:
    """创建 pending run 并快照参数；flush 不 commit。"""
    project = db.get(MonitorProject, project_id)
    if project is None or project.is_deleted:
        raise BusinessException(message="项目不存在", code=40400)

    cfg = _resolve_settings(settings)
    moment = now or now_store()
    window_days = _settings_int(cfg, "GEO_GENERATE_SKELETON_WINDOW_DAYS", 30)
    top_n = _settings_int(cfg, "GEO_GENERATE_SKELETON_TOP_SOURCES", 20)
    window_end = moment
    window_start = moment - timedelta(days=window_days)

    classify_model = _settings_str(cfg, "GEO_GENERATE_LLM_MODEL", "").strip()
    agent_model = _settings_str(cfg, "GEO_GENERATE_SKELETON_LLM_MODEL", "").strip()
    if not agent_model:
        agent_model = classify_model

    params = {
        "classify_model": classify_model,
        "agent_model": agent_model,
        "agent_concurrency": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY", 5
        ),
        "classify_batch_size": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE", 20
        ),
        "agent_max_steps": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_AGENT_MAX_STEPS", 100
        ),
        # 每个 combo 最多入选并尝试抓取的 URL 数（快照冻结，combo Worker 只读）
        "select_k": _settings_int(cfg, "GEO_GENERATE_SKELETON_SELECT_K", 30),
        "fetch_timeout_seconds": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS", 20
        ),
        "playwright_timeout_seconds": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS", 30
        ),
        "playwright_concurrency": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY", 3
        ),
        "fetch_max_bytes": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES", 2_000_000
        ),
        "fetch_max_chars": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_FETCH_MAX_CHARS", 8000
        ),
        "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
        "prompt_version": SKELETON_PROMPT_VERSION,
        "window_days": window_days,
        "top_n": top_n,
    }

    return skeleton_repo.create_run(
        db,
        project_id=project_id,
        tenant_id=project.tenant_id,
        window_start=window_start,
        window_end=window_end,
        top_n=top_n,
        params=params,
    )


@dataclass
class SkeletonBatchEnqueueResult:
    """批次投递计数：入队 / 近期已有跳过 / 失败。"""

    enqueued: int = 0
    skipped_recent: int = 0
    failed: int = 0


def trigger_manual_skeleton_run(
    db: Session,
    *,
    project_id: int,
    dispatch: Callable[[int], None] | None = None,
    settings: Any | None = None,
    now: datetime | None = None,
) -> SkeletonAnalysisRun:
    """人工触发：建 pending run 并投递 analyze；绕过间隔天数幂等。

    同项目存在 pending/running 时拒绝新建（40948）。
    投递失败时 fail_pending_run 后抛 50343，避免孤儿 pending。
    """
    from app.geo_generate.services.generation_dispatch import (
        ensure_generation_broker_available,
    )
    from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access

    ensure_project_tenant_access(db, project_id)
    ensure_generation_broker_available()

    in_progress = skeleton_repo.get_in_progress_run(db, project_id=project_id)
    if in_progress is not None:
        logger.warning(
            "[骨架分析] 人工触发冲突 project_id=%s 进行中 id=%s status=%s",
            project_id,
            in_progress.id,
            in_progress.status,
        )
        raise BusinessException(
            message="骨架分析任务执行中",
            code=40948,
            status_code=409,
            data={"id": int(in_progress.id), "status": str(in_progress.status)},
        )

    if dispatch is None:
        from app.worker.actors.skeleton_analysis import analyze_skeleton_run

        dispatch = analyze_skeleton_run.send

    logger.info(
        "[骨架分析] 人工触发受理 project_id=%s 将创建 pending run",
        project_id,
    )
    run = create_skeleton_run(
        db, project_id=project_id, now=now, settings=settings
    )
    db.commit()
    run_id = int(run.id)

    try:
        dispatch(run_id)
    except Exception as exc:
        logger.error(
            "[骨架分析] 投递失败 project_id=%s run_id=%s stage=dispatch "
            "exc_type=%s",
            project_id,
            run_id,
            type(exc).__name__,
        )
        try:
            skeleton_repo.fail_pending_run(
                db,
                run_id=run_id,
                error_summary=build_error_summary(
                    message="dispatch_failed",
                    stage="dispatch",
                    exc=exc,
                ),
                completed_at=now_store(),
            )
            db.commit()
        except Exception as mark_exc:
            db.rollback()
            logger.error(
                "[骨架分析] 标记投递失败状态出错 run_id=%s stage=dispatch "
                "exc_type=%s",
                run_id,
                type(mark_exc).__name__,
            )
        raise BusinessException(
            message="生成分发器不可用",
            code=50343,
            status_code=503,
        ) from None

    logger.info(
        "[骨架分析] 投递成功 run_id=%s project_id=%s 队列=skeleton_analysis",
        run_id,
        project_id,
    )
    return run


def enqueue_skeleton_batch(
    db: Session,
    *,
    dispatch: Callable[[int], None],
    now: datetime | None = None,
    settings: Any | None = None,
) -> SkeletonBatchEnqueueResult:
    """扫 active 项目：间隔天数内存在非 failed run 则跳过，否则建 pending 并 dispatch。

    幂等以数据判定（created_at + status），调度器重启安全；单项目失败相互隔离。
    """
    cfg = _resolve_settings(settings)
    moment = now or now_store()
    interval_days = _settings_int(
        cfg, "GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS", 30
    )
    since = moment - timedelta(days=interval_days)
    result = SkeletonBatchEnqueueResult()

    projects = list(
        db.execute(
            select(MonitorProject).where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )

    for project in projects:
        project_id = int(project.id)
        try:
            if skeleton_repo.has_recent_non_failed_run(
                db, project_id=project_id, since=since
            ):
                result.skipped_recent += 1
                continue
            run = create_skeleton_run(
                db, project_id=project_id, now=moment, settings=cfg
            )
            db.commit()
            run_id = int(run.id)
        except Exception as exc:
            db.rollback()
            result.failed += 1
            logger.error(
                "[骨架分析] 批次创建 run 失败 project_id=%s stage=pipeline "
                "exc_type=%s",
                project_id,
                type(exc).__name__,
            )
            continue

        # 投递独立于建行事务：pending 已提交，rollback 无法撤销；
        # 投递失败时条件置 failed，避免孤儿 pending 屏蔽后续批次。
        try:
            dispatch(run_id)
        except Exception as exc:
            result.failed += 1
            logger.error(
                "[骨架分析] 批次投递失败 project_id=%s run_id=%s "
                "stage=dispatch exc_type=%s",
                project_id,
                run_id,
                type(exc).__name__,
            )
            try:
                skeleton_repo.fail_pending_run(
                    db,
                    run_id=run_id,
                    error_summary=build_error_summary(
                        message="dispatch_failed",
                        stage="dispatch",
                        exc=exc,
                    ),
                    completed_at=now_store(),
                )
                db.commit()
            except Exception as mark_exc:
                db.rollback()
                logger.error(
                    "[骨架分析] 批次标记投递失败状态出错 run_id=%s "
                    "stage=dispatch exc_type=%s",
                    run_id,
                    type(mark_exc).__name__,
                )
            continue
        result.enqueued += 1

    return result


def _build_default_skeleton_classify_llm(
    cfg: Any,
    *,
    run_id: int,
    project_id: int,
    tenant_id: int | None,
) -> GenerateLlm:
    """骨架 URL 分类默认 LLM：必须携带 failure_context，避免无参 from_settings TypeError。"""
    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMFailureSource,
        build_llm_failure_sink,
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
        cfg,
        failure_context=classify_context,
        failure_sink=build_llm_failure_sink(),
    )


def run_skeleton_pipeline(
    *,
    session_factory: Callable[[], Session],
    run_id: int,
    settings: Any | None = None,
    classify_llm: Any | None = None,
    agent_model: Any | None = None,
    fetcher_factory: FetcherFactory | None = None,
) -> SkeletonPipelineOutcome:
    """抢占 → Stage A/B → 组合分析 → 短事务落库；未捕获异常标记 failed 后原样抛出。

    返回 ``succeeded`` / ``failed`` / ``skipped``，供 Actor 正确记录终态日志
    （业务失败吞掉后不得误报 succeeded）。
    """
    cfg = _resolve_settings(settings)

    logger.info("[骨架分析] 开始执行 run_id=%s", run_id)
    claimed = _claim_run(session_factory, run_id=run_id)
    if claimed is None:
        logger.info(
            "[骨架分析] 认领跳过 run_id=%s 原因=无法抢占(非pending或已处理)",
            run_id,
        )
        return "skipped"

    logger.info(
        "[骨架分析] 认领成功 run_id=%s project_id=%s",
        run_id,
        int(claimed.project_id),
    )

    # Stage A/B 计数：Stage C+ 失败时回填，避免 finalize 后全 0。
    known_counters: dict[str, int] | None = None
    try:
        logger.info("骨架阶段A开始(聚合Top信源) run_id=%s", run_id)
        sources = _load_stage_a(session_factory, claimed)
        url_total_preview = sum(len(item.urls) for item in sources)
        logger.info(
            "骨架阶段A完成 run_id=%s 信源数=%s URL总数=%s",
            run_id,
            len(sources),
            url_total_preview,
        )
        if not sources:
            _finalize_empty_success(session_factory, run_id=run_id)
            logger.info(
                "骨架分析结束 run_id=%s 状态=succeeded 原因=窗口内无信源",
                run_id,
            )
            return "succeeded"

        batch_size = _settings_int(cfg, "GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE", 20)
        llm = classify_llm or _build_default_skeleton_classify_llm(
            cfg,
            run_id=int(run_id),
            project_id=int(claimed.project_id),
            tenant_id=getattr(claimed, "tenant_id", None),
        )
        classify_model_name = _settings_str(cfg, "GEO_GENERATE_LLM_MODEL", "").strip() or None
        source_total = len(sources)
        logger.info(
            "骨架阶段B开始(URL分类) run_id=%s 信源总数=%s 批大小=%s 模型=%s",
            run_id,
            source_total,
            batch_size,
            classify_model_name or "",
        )

        all_hashes = {
            _url_hash(cited.normalized_url)
            for source in sources
            for cited in source.urls
        }
        reuse_db = session_factory()
        try:
            reuse_by_hash = skeleton_repo.lookup_latest_successful_classifications(
                reuse_db,
                project_id=int(claimed.project_id),
                url_hashes=all_hashes,
                prompt_version=CLASSIFICATION_PROMPT_VERSION,
                exclude_run_id=int(claimed.id),
            )
        finally:
            reuse_db.close()

        code_by_source: list[tuple[SourceGroup, dict[str, str | None]]] = []
        model_name_by_url: dict[str, str | None] = {}
        reuse_hit = 0
        classify_requested = 0
        for index, source in enumerate(sources, start=1):
            logger.info(
                "骨架阶段B分类中 run_id=%s 进度=%s/%s 域名=%s URL数=%s",
                run_id,
                index,
                source_total,
                source.normalized_domain,
                len(source.urls),
            )
            codes: dict[str, str | None] = {}
            pending: list[CitedUrl] = []
            for cited in source.urls:
                hit = reuse_by_hash.get(_url_hash(cited.normalized_url))
                if hit is not None:
                    codes[cited.url] = hit.article_type_code
                    model_name_by_url[cited.url] = hit.model_name
                    reuse_hit += 1
                else:
                    pending.append(cited)
            if pending:
                pending_source = SourceGroup(
                    normalized_domain=source.normalized_domain,
                    site_name=source.site_name,
                    citation_count=source.citation_count,
                    urls=pending,
                )
                new_codes = classify_source_urls(
                    llm, source=pending_source, batch_size=batch_size
                )
                classify_requested += len(pending)
                codes.update(new_codes)
                for cited in pending:
                    model_name_by_url.setdefault(cited.url, classify_model_name)
            code_by_source.append((source, codes))
            classified = sum(1 for code in codes.values() if code)
            logger.info(
                "骨架阶段B分类完成 run_id=%s 进度=%s/%s 域名=%s "
                "成功=%s 失败=%s",
                run_id,
                index,
                source_total,
                source.normalized_domain,
                classified,
                len(codes) - classified,
            )

        classification_rows, counters, combos = _build_classification_plan(
            claimed=claimed,
            code_by_source=code_by_source,
            classify_model_name=classify_model_name,
            model_name_by_url=model_name_by_url,
        )
        known_counters = {
            **counters,
            "combo_total": 0,
            "combo_succeeded": 0,
            "combo_skipped": 0,
        }
        logger.info(
            "骨架阶段B汇总 run_id=%s URL总数=%s 分类成功=%s "
            "分类失败=%s 组合数=%s 复用命中=%s 送入LLM=%s",
            run_id,
            counters["url_total"],
            counters["url_classified"],
            counters["url_classification_failed"],
            len(combos),
            reuse_hit,
            classify_requested,
        )

        if counters["url_total"] > 0 and counters["url_classified"] == 0:
            _persist_all_classification_failed(
                session_factory,
                run_id=run_id,
                rows=classification_rows,
                counters=counters,
            )
            logger.info(
                "骨架分析结束 run_id=%s 状态=failed "
                "错误=all_url_classification_failed",
                run_id,
            )
            return "failed"

        _persist_classifications(session_factory, rows=classification_rows)
        logger.info(
            "骨架分类结果已落库 run_id=%s 行数=%s",
            run_id,
            len(classification_rows),
        )

        agent_model_name = _settings_str(
            cfg, "GEO_GENERATE_SKELETON_LLM_MODEL", ""
        ).strip() or classify_model_name
        combo_outcomes = _run_combos(
            combos=combos,
            settings=cfg,
            agent_model=agent_model,
            agent_model_name=agent_model_name,
            fetcher_factory=fetcher_factory,
            run_id=run_id,
        )
        final_status = _persist_combo_results(
            session_factory,
            run_id=run_id,
            claimed=claimed,
            counters=counters,
            combo_outcomes=combo_outcomes,
            classification_failed=counters["url_classification_failed"],
        )
        return "failed" if final_status == "failed" else "succeeded"
    except Exception as exc:
        _log_and_mark_pipeline_failed(
            session_factory,
            run_id=run_id,
            error=exc,
            counters=known_counters,
        )
        raise
    except BaseException as exc:
        # Dramatiq TimeLimitExceeded 继承 BaseException，须落库 failed，避免卡在 running。
        if type(exc).__name__ != "TimeLimitExceeded":
            raise
        _log_and_mark_pipeline_failed(
            session_factory,
            run_id=run_id,
            error=exc,
            counters=known_counters,
        )
        raise


def _log_and_mark_pipeline_failed(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    error: BaseException,
    counters: dict[str, int] | None,
) -> None:
    """记录异常并标记 failed；由调用方原样 re-raise。"""
    logger.error(
        "骨架分析异常 run_id=%s 异常类型=%s",
        run_id,
        type(error).__name__,
    )
    _mark_run_failed(
        session_factory,
        run_id=run_id,
        error=error,
        counters=counters,
    )


def _claim_run(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
) -> SkeletonAnalysisRun | None:
    db = session_factory()
    try:
        run = skeleton_repo.claim_pending_run(
            db, run_id=run_id, started_at=now_store()
        )
        if run is None:
            db.rollback()
            return None
        db.commit()
        db.refresh(run)
        return run
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _load_stage_a(
    session_factory: Callable[[], Session],
    run: SkeletonAnalysisRun,
) -> list[SourceGroup]:
    db = session_factory()
    try:
        return load_top_source_groups(
            db,
            project_id=int(run.project_id),
            window_start=run.window_start,
            window_end=run.window_end,
            top_n=int(run.top_n),
        )
    finally:
        db.close()


def _finalize_empty_success(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
) -> None:
    db = session_factory()
    try:
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None:
            return
        skeleton_repo.finalize_run(
            db,
            run,
            status="succeeded",
            counters={
                "source_count": 0,
                "url_total": 0,
                "url_classified": 0,
                "url_classification_failed": 0,
                "combo_total": 0,
                "combo_succeeded": 0,
                "combo_skipped": 0,
            },
            completed_at=now_store(),
            error_summary=None,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _build_classification_plan(
    *,
    claimed: SkeletonAnalysisRun,
    code_by_source: list[tuple[SourceGroup, dict[str, str | None]]],
    classify_model_name: str | None,
    model_name_by_url: dict[str, str | None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int], list[_ComboWork]]:
    rows: list[dict[str, Any]] = []
    url_total = 0
    url_classified = 0
    url_classification_failed = 0
    combo_bucket: dict[tuple[str, str], list[CitedUrl]] = defaultdict(list)
    site_by_domain: dict[str, str | None] = {}
    hash_by_url: dict[str, str] = {}
    model_map = model_name_by_url or {}

    for source, codes in code_by_source:
        site_by_domain[source.normalized_domain] = source.site_name
        for cited in source.urls:
            url_total += 1
            code = codes.get(cited.url)
            if code:
                url_classified += 1
                combo_bucket[(source.normalized_domain, code)].append(cited)
            else:
                url_classification_failed += 1
            url_hash = _url_hash(cited.normalized_url)
            hash_by_url[cited.url] = url_hash
            rows.append(
                {
                    "run_id": int(claimed.id),
                    "project_id": int(claimed.project_id),
                    "tenant_id": claimed.tenant_id,
                    "normalized_domain": source.normalized_domain,
                    "site_name": source.site_name,
                    "url": cited.url,
                    "normalized_url": cited.normalized_url,
                    "url_hash": url_hash,
                    "title": cited.title,
                    "article_type_code": code,
                    "citation_count": int(cited.citation_count),
                    "ai_platform_counts": dict(cited.ai_platform_counts),
                    "quoted_texts": list(cited.quoted_texts),
                    "model_name": model_map.get(cited.url, classify_model_name),
                    "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
                }
            )

    combos: list[_ComboWork] = []
    for (domain, type_code), urls in sorted(combo_bucket.items()):
        article_type = get_skeleton_article_type(type_code)
        if article_type is None:
            continue
        combos.append(
            _ComboWork(
                normalized_domain=domain,
                site_name=site_by_domain.get(domain),
                article_type_code=type_code,
                article_type_name=article_type.name,
                urls=urls,
                classification_by_url={u.url: hash_by_url[u.url] for u in urls},
            )
        )

    counters = {
        "source_count": len(code_by_source),
        "url_total": url_total,
        "url_classified": url_classified,
        "url_classification_failed": url_classification_failed,
    }
    return rows, counters, combos


def _persist_classifications(
    session_factory: Callable[[], Session],
    *,
    rows: list[dict[str, Any]],
) -> None:
    db = session_factory()
    try:
        skeleton_repo.bulk_insert_classifications(db, rows)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _persist_all_classification_failed(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    rows: list[dict[str, Any]],
    counters: dict[str, int],
) -> None:
    db = session_factory()
    try:
        skeleton_repo.bulk_insert_classifications(db, rows)
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None:
            db.rollback()
            return
        skeleton_repo.finalize_run(
            db,
            run,
            status="failed",
            counters={
                **counters,
                "combo_total": 0,
                "combo_succeeded": 0,
                "combo_skipped": 0,
            },
            completed_at=now_store(),
            error_summary=build_error_summary(
                message="all_url_classification_failed",
                stage="pipeline",
            ),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


class _RecordingFetcher:
    """包装 fetcher，收集 per-URL 台账供落库。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.outcomes: list[FetchOutcome] = []

    async def fetch_once(self, url: str) -> FetchOutcome:
        outcome = await self._inner.fetch_once(url)
        self.outcomes.append(outcome)
        return outcome


# 模块级 DoH 解析器单例：跨 run 共享 TTL 缓存；解析经 HTTPS 直连
# AliDNS，不受本机代理 fake-ip DNS 劫持影响（失败回退系统 getaddrinfo）。
_DNS_RESOLVER = DohDnsResolver()


async def _default_dns_resolver(host: str) -> list[str]:
    """默认 DoH 解析：绕开系统 DNS 的 fake-ip 劫持，失败自动回退 getaddrinfo。"""
    return await _DNS_RESOLVER.resolve(host)


def _run_combos(
    *,
    combos: list[_ComboWork],
    settings: Any,
    agent_model: Any | None,
    agent_model_name: str | None,
    fetcher_factory: FetcherFactory | None,
    run_id: int,
) -> list[_ComboOutcome]:
    if not combos:
        logger.info(
            "骨架阶段C跳过 run_id=%s 原因=无有效组合",
            run_id,
        )
        return []
    return asyncio.run(
        _run_combos_async(
            combos=combos,
            settings=settings,
            agent_model=agent_model,
            agent_model_name=agent_model_name,
            fetcher_factory=fetcher_factory,
            run_id=run_id,
        )
    )


async def _run_combos_async(
    *,
    combos: list[_ComboWork],
    settings: Any,
    agent_model: Any | None,
    agent_model_name: str | None,
    fetcher_factory: FetcherFactory | None,
    run_id: int,
) -> list[_ComboOutcome]:
    concurrency = _settings_int(settings, "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY", 5)
    max_steps = _settings_int(settings, "GEO_GENERATE_SKELETON_AGENT_MAX_STEPS", 100)
    fetch_timeout = float(
        _settings_int(settings, "GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS", 20)
    )
    playwright_timeout = float(
        _settings_int(settings, "GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS", 30)
    )
    playwright_concurrency = _settings_int(
        settings, "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY", 3
    )
    max_bytes = _settings_int(settings, "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES", 2_000_000)
    max_chars = _settings_int(settings, "GEO_GENERATE_SKELETON_FETCH_MAX_CHARS", 8000)
    executable = _settings_str(
        settings, "GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH", ""
    ).strip() or None

    model = agent_model or build_skeleton_chat_model(settings)
    combo_total = len(combos)
    logger.info(
        "骨架阶段C开始(组合骨架抽取) run_id=%s 组合数=%s 并发=%s 模型=%s",
        run_id,
        combo_total,
        concurrency,
        agent_model_name or "",
    )

    # run 级 Chromium：网络 SSRF 策略挂全量 URL；组合白名单仍由各 combo fetcher 强制。
    run_urls = {item.url for work in combos for item in work.urls}
    runtime_policy = UrlSecurityPolicy(run_urls, _default_dns_resolver)
    runtime = PlaywrightRuntime(
        timeout_seconds=playwright_timeout,
        concurrency=playwright_concurrency,
        executable_path=executable,
        max_html_bytes=max_bytes,
        security_policy=runtime_policy,
    )

    timeout = httpx.Timeout(fetch_timeout)
    completed = 0
    progress_lock = asyncio.Lock()
    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=timeout,
        ) as http_client:

            async def worker(work: _ComboWork) -> _ComboOutcome:
                nonlocal completed
                article_type = get_skeleton_article_type(work.article_type_code)
                assert article_type is not None
                allowed = {item.url for item in work.urls}
                policy = UrlSecurityPolicy(allowed, _default_dns_resolver)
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
                combo = ComboInput(
                    normalized_domain=work.normalized_domain,
                    site_name=work.site_name or work.normalized_domain,
                    article_type=article_type,
                    urls=[
                        ComboUrlInput(
                            url=item.url,
                            title=item.title,
                            citation_count=item.citation_count,
                            ai_platform_counts=dict(item.ai_platform_counts),
                            quoted_texts=list(item.quoted_texts),
                        )
                        for item in work.urls
                    ],
                )
                result = await analyze_combo(
                    combo=combo,
                    model=model,
                    fetcher=fetcher,
                    max_steps=max_steps,
                    run_id=run_id,
                )
                async with progress_lock:
                    completed += 1
                    progress = completed
                summary = result.fetch_summary
                logger.info(
                    "骨架阶段C组合完成 run_id=%s 进度=%s/%s "
                    "域名=%s 类型=%s 状态=%s URL数=%s "
                    "skip_reason=%s fetch_ok=%s/%s/%s",
                    run_id,
                    progress,
                    combo_total,
                    work.normalized_domain,
                    work.article_type_code,
                    result.status,
                    len(work.urls),
                    result.skip_reason or "-",
                    summary.succeeded,
                    summary.attempted,
                    summary.total,
                )
                return _ComboOutcome(
                    work=work,
                    result=result,
                    fetch_outcomes=list(fetcher.outcomes),
                    model_name=agent_model_name,
                )

            outcomes = await _gather_combos_bounded(
                combos, worker, limit=concurrency
            )
            logger.info(
                "骨架阶段C完成 run_id=%s 组合数=%s",
                run_id,
                combo_total,
            )
            return outcomes
    finally:
        await runtime.aclose()


def _normalize_method_counts(raw: dict[str, int] | None) -> dict[str, int]:
    counts = dict(raw or {})
    return {
        "trafilatura": int(counts.get("trafilatura", 0)),
        "playwright": int(counts.get("playwright", 0)),
    }


def _merge_platform_counts(urls: list[CitedUrl]) -> dict[str, int]:
    merged: dict[str, int] = defaultdict(int)
    for item in urls:
        for platform, count in item.ai_platform_counts.items():
            merged[platform] += int(count)
    return dict(merged)


def _fetch_outcome_updates(
    work: _ComboWork,
    outcomes: list[FetchOutcome],
) -> list[skeleton_repo.FetchOutcomeUpdate]:
    updates: list[skeleton_repo.FetchOutcomeUpdate] = []
    for outcome in outcomes:
        url_hash = work.classification_by_url.get(outcome.url)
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
    claimed: SkeletonAnalysisRun,
    outcome: _ComboOutcome,
) -> dict[str, Any]:
    work = outcome.work
    result = outcome.result
    summary = result.fetch_summary
    guide_markdown = result.markdown if result.status == "succeeded" else None
    return {
        "run_id": int(claimed.id),
        "project_id": int(claimed.project_id),
        "tenant_id": claimed.tenant_id,
        "normalized_domain": work.normalized_domain,
        "site_name": work.site_name,
        "article_type_code": work.article_type_code,
        "article_type_name": work.article_type_name,
        "status": result.status,
        "skip_reason": result.skip_reason,
        "url_count": len(work.urls),
        "citation_count": sum(int(u.citation_count) for u in work.urls),
        "ai_platform_counts": _merge_platform_counts(work.urls),
        "fetch_total": summary.total,
        "fetch_attempted": summary.attempted,
        "fetch_succeeded": summary.succeeded,
        "fetch_skipped": summary.skipped,
        "fetch_method_counts": _normalize_method_counts(summary.method_counts),
        "guide_markdown": guide_markdown,
        "model_name": outcome.model_name,
        "prompt_version": SKELETON_PROMPT_VERSION,
    }


def _resolve_run_status(
    *,
    classification_failed: int,
    combo_succeeded: int,
    combo_skipped: int,
    combo_total: int,
) -> str:
    if combo_total == 0 or combo_succeeded == 0:
        return "failed"
    if classification_failed > 0 or combo_skipped > 0:
        return "partial_success"
    return "succeeded"


def _persist_combo_results(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    claimed: SkeletonAnalysisRun,
    counters: dict[str, int],
    combo_outcomes: list[_ComboOutcome],
    classification_failed: int,
) -> str:
    fetch_updates: list[skeleton_repo.FetchOutcomeUpdate] = []
    guide_rows: list[dict[str, Any]] = []
    combo_succeeded = 0
    combo_skipped = 0
    for item in combo_outcomes:
        if item.result.status == "succeeded":
            combo_succeeded += 1
        else:
            combo_skipped += 1
        fetch_updates.extend(_fetch_outcome_updates(item.work, item.fetch_outcomes))
        guide_rows.append(_guide_row(claimed=claimed, outcome=item))

    combo_total = len(combo_outcomes)
    status = _resolve_run_status(
        classification_failed=classification_failed,
        combo_succeeded=combo_succeeded,
        combo_skipped=combo_skipped,
        combo_total=combo_total,
    )

    db = session_factory()
    try:
        if fetch_updates:
            skeleton_repo.bulk_update_fetch_outcomes(
                db, run_id=run_id, outcomes=fetch_updates
            )
        if guide_rows:
            skeleton_repo.insert_guides(db, guide_rows)
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None:
            db.rollback()
            return status
        error_summary = (
            None
            if status != "failed"
            else build_error_summary(
                message="no_combo_succeeded",
                stage="pipeline",
            )
        )
        skeleton_repo.finalize_run(
            db,
            run,
            status=status,
            counters={
                **counters,
                "combo_total": combo_total,
                "combo_succeeded": combo_succeeded,
                "combo_skipped": combo_skipped,
            },
            completed_at=now_store(),
            error_summary=error_summary,
        )
        db.commit()
        logger.info(
            "骨架分析结束 run_id=%s 状态=%s "
            "分类成功=%s 分类失败=%s "
            "组合总数=%s 组合成功=%s 组合跳过=%s 错误=%s",
            run_id,
            status,
            counters.get("url_classified", 0),
            classification_failed,
            combo_total,
            combo_succeeded,
            combo_skipped,
            project_error_summary_message(error_summary) or "",
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return status


def _controlled_error_message(error: BaseException) -> str:
    if type(error).__name__ == "TimeLimitExceeded":
        return "骨架分析执行超时"
    name = error.__class__.__name__
    detail = str(error).strip().replace("\n", " ")
    if detail:
        summary = f"{name}: {detail}"
    else:
        summary = name
    return summary[:500]


def _mark_run_failed(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    error: BaseException,
    counters: dict[str, int] | None = None,
) -> None:
    """标记 run 失败；若 Stage A/B 已算出计数则回填，避免全 0。"""
    failed_counters = {
        "source_count": 0,
        "url_total": 0,
        "url_classified": 0,
        "url_classification_failed": 0,
        "combo_total": 0,
        "combo_succeeded": 0,
        "combo_skipped": 0,
    }
    if counters:
        for key in failed_counters:
            if key in counters:
                failed_counters[key] = int(counters[key])

    db = session_factory()
    try:
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None:
            db.rollback()
            return
        skeleton_repo.finalize_run(
            db,
            run,
            status="failed",
            counters=failed_counters,
            completed_at=now_store(),
            error_summary=build_error_summary(
                message=_controlled_error_message(error),
                stage="pipeline",
                exc=error,
            ),
        )
        db.commit()
        logger.info(
            "骨架分析已标记失败 run_id=%s 状态=failed",
            run_id,
        )
    except Exception as mark_exc:
        db.rollback()
        logger.error(
            "[骨架分析] 标记失败状态出错 run_id=%s stage=pipeline "
            "exc_type=%s",
            run_id,
            type(mark_exc).__name__,
        )
    finally:
        db.close()


__all__ = [
    "SkeletonBatchEnqueueResult",
    "SkeletonPipelineOutcome",
    "create_skeleton_run",
    "enqueue_skeleton_batch",
    "run_skeleton_pipeline",
    "trigger_manual_skeleton_run",
]

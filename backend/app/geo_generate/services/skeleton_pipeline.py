"""信源文章骨架分析编排：run 创建、状态机与短事务边界。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.core.timezone import now_store
from app.geo_generate.agents.doh_resolver import DohDnsResolver
from app.geo_generate.agents.fetch_security import UrlSecurityPolicy
from app.geo_generate.agents.fetch_tool import (
    FetchOutcome,
    TieredUrlFetcher,
    fetch_url_safely,
)
from app.geo_generate.agents.playwright_runtime import PlaywrightRuntime
from app.geo_generate.agents.skeleton_agent import (
    ComboInput,
    ComboResult,
    FetchSummary,
)
from app.geo_generate.services.prompts import (
    SKELETON_PROMPT_VERSION,
    SKELETON_SYNTHESIZE_PROMPT_VERSION,
    build_skeleton_synthesize_json_request,
    build_skeleton_synthesize_markdown_request,
)
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.error_summary import (
    build_error_summary,
    project_error_summary_message,
)
from app.geo_generate.services.llm import (
    AsyncGenerateLlm,
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
)
from app.geo_generate.services.skeleton_citations import (
    CitedUrl,
    SourceGroup,
    load_top_source_groups,
)
from app.geo_generate.services.skeleton_classification import (
    CLASSIFICATION_PROMPT_VERSION,
    classify_source_urls,
)
from app.geo_generate.services.skeleton_context_budget import fit_urls_to_context_budget
from app.geo_generate.services.skeleton_selection import select_combo_urls
from app.geo_generate.services.skeleton_synthesize import synthesize_combo
from app.geo_monitoring.models import MonitorProject

SkeletonPipelineOutcome = Literal["succeeded", "failed", "skipped"]

logger = logging.getLogger(__name__)

FetcherFactory = Callable[..., Any]

# 上下文预算上限常量（字符）：SPEC §7 兜底淘汰依据，暂不开放配置。
# 说明：SPEC §14 只定义 SELECT_K 与 MAX_ATTEMPTS 两个配置；本常量为
# JSON/Markdown 两阶段 prompt 长度预算，默认 60_000 字符量级，覆盖
# 每 combo 至多 30 个 URL 的中等正文场景，避免极长正文把全部 URL 挤到
# 预算外（YAGNI：超规格就淘汰，不做配置化）。
_DEFAULT_MAX_PROMPT_CHARS = 60_000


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
    # 最终实际参与 JSON / Markdown 两阶段 LLM 输入的 URL 的 url_hash 集合
    # （selection 排序顺序）；用于短事务内反查 SkeletonUrlClassification.id
    # 组装 guide.llm_input_url_ids。
    llm_url_hashes: list[str]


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
        # 保留兼容快照：ReAct 路径已删除，pipeline 不再消费；保留以保证
        # 历史 params 一致性（config 校验清单覆盖该键）。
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


async def _build_default_skeleton_classify_llm(
    cfg: Any,
    *,
    failure_context: LLMCallContext,
) -> AsyncGenerateLlm:
    """骨架 URL 分类默认 LLM：failure_context 由 pipeline 在认领后构造并传入。

    failure_context 同时用于客户端初始化失败审计与每次分类调用，保证
    LLM await 与失败审计使用同一调用上下文；客户端由调用方 async with 关闭。
    """
    from app.core.llm_failure_log import build_llm_failure_sink

    return await AsyncGenerateLlm.from_settings(
        cfg,
        failure_context=failure_context,
        failure_sink=build_llm_failure_sink(),
    )


def _skeleton_synthesize_model_name(cfg: Any) -> str:
    """合成 LLM 模型名：GEO_GENERATE_SKELETON_LLM_MODEL 优先，回退 GEO_GENERATE_LLM_MODEL。

    与 guide 行 model_name 使用同一解析逻辑（run_skeleton_pipeline 的
    agent_model_name），保证「记录 model_name = 实际调用模型」。
    """
    return (
        _settings_str(cfg, "GEO_GENERATE_SKELETON_LLM_MODEL", "").strip()
        or _settings_str(cfg, "GEO_GENERATE_LLM_MODEL", "").strip()
    )


async def _build_default_skeleton_synthesize_llm(
    cfg: Any,
    *,
    run_id: int,
    project_id: int,
    tenant_id: int | None,
) -> AsyncGenerateLlm:
    """骨架组合两阶段合成的默认 LLM：failure_context 与分类 LLM 同款，生产强制配置。

    模型解析走 ``_skeleton_synthesize_model_name``（SKELETON_LLM_MODEL 优先、
    回退 GEO_GENERATE_LLM_MODEL），与 guide 行 model_name 保持一致；
    base_url / api_key / model 缺任一即视为未配置（与 from_settings 同语义，
    failure_sink 上报后抛 GenerateLlmNotConfiguredError）。
    """
    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMCallFailureRecord,
        LLMFailureSource,
        build_llm_failure_sink,
    )

    synthesize_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
        operation="synthesize_combo",
        biz_type="skeleton_analysis_run",
        biz_id=str(run_id),
        project_id=project_id,
        run_id=run_id,
        tenant_id=tenant_id,
    )
    failure_sink = build_llm_failure_sink()
    base_url = _settings_str(cfg, "GEO_GENERATE_LLM_BASE_URL", "").strip()
    api_key = _settings_str(cfg, "GEO_GENERATE_LLM_API_KEY", "").strip()
    model = _skeleton_synthesize_model_name(cfg)
    if not base_url or not api_key or not model:
        message = (
            "GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
            "GEO_GENERATE_SKELETON_LLM_MODEL(GEO_GENERATE_LLM_MODEL) must be configured"
        )
        if failure_sink is not None:
            failure_sink(
                LLMCallFailureRecord.from_context(
                    synthesize_context,
                    failure_stage="setup",
                    error_category="config",
                    error_code="missing_configuration",
                    error_message=message,
                    attempts=0,
                )
            )
        raise GenerateLlmNotConfiguredError(message)
    return AsyncGenerateLlm(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_seconds=float(_settings_int(cfg, "GEO_GENERATE_LLM_TIMEOUT_SECONDS", 120)),
        failure_context=synthesize_context,
        failure_sink=failure_sink,
    )


async def run_skeleton_pipeline(
    *,
    session_factory: Callable[[], Session],
    run_id: int,
    settings: Any | None = None,
    classify_llm: Any | None = None,
    # 已废弃：ReAct 组合路径删除后 Stage C 使用 GEO_GENERATE_LLM_MODEL 的
    # synthesize LLM，本参数保留仅为兼容既有 Actor/测试调用方，不再注入。
    agent_model: Any | None = None,
    fetcher_factory: FetcherFactory | None = None,
) -> SkeletonPipelineOutcome:
    """抢占 → Stage A/B → 组合分析 → 短事务落库；未捕获异常标记 failed 后原样抛出。

    async 核心：Stage A 与所有持久化仍使用同步短 Session，LLM await 期间不持有
    任何数据库事务；Stage B 分类与 Stage C 合成直接 await，共享调用方传入的
    运行中事件循环。返回 ``succeeded`` / ``failed`` / ``skipped``，供 Actor 正确
    记录终态日志（业务失败吞掉后不得误报 succeeded）。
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
            _finalize_empty_success(
                session_factory,
                run_id=run_id,
                expected_started_at=claimed.started_at,
            )
            logger.info(
                "骨架分析结束 run_id=%s 状态=succeeded 原因=窗口内无信源",
                run_id,
            )
            return "succeeded"

        batch_size = _settings_int(cfg, "GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE", 20)
        # Stage B 分类与 Stage C 合成共享同一 LLM 请求预算（GEO_GENERATE_LLM_MAX_ATTEMPTS）
        max_attempts = _settings_int(cfg, "GEO_GENERATE_LLM_MAX_ATTEMPTS", 3)
        # run 级分类上下文：客户端初始化审计与每次分类调用共用（不跨 loop 共享客户端）
        classify_context = LLMCallContext.new(
            source=LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY,
            operation="classify_skeleton_urls",
            biz_type="skeleton_analysis_run",
            biz_id=str(run_id),
            project_id=int(claimed.project_id),
            run_id=run_id,
            tenant_id=getattr(claimed, "tenant_id", None),
        )
        if classify_llm is not None:
            llm = classify_llm
        else:
            llm = await _build_default_skeleton_classify_llm(
                cfg,
                failure_context=classify_context,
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

        # 分类客户端在阶段 B 结束时关闭；异常 / 提前返回路径同样经 __aexit__ 关闭
        async with llm:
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
                    new_codes = await classify_source_urls(
                        llm,
                        source=pending_source,
                        batch_size=batch_size,
                        max_attempts=max_attempts,
                        failure_context=classify_context,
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
                    expected_started_at=claimed.started_at,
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

        # guide 行 model_name 记录实际合成模型（SKELETON_LLM_MODEL 优先、
        # 回退 GEO_GENERATE_LLM_MODEL），与 _build_default_skeleton_synthesize_llm
        # 同一解析逻辑。
        agent_model_name = _skeleton_synthesize_model_name(cfg) or classify_model_name
        # 两阶段合成 LLM：与分类 LLM 同款 failure_context / failure_sink；
        # 在本 run 阶段结束时关闭，异常路径同样经 __aexit__ 关闭
        synthesize_llm = await _build_default_skeleton_synthesize_llm(
            cfg,
            run_id=int(run_id),
            project_id=int(claimed.project_id),
            tenant_id=getattr(claimed, "tenant_id", None),
        )
        select_k = int((claimed.params or {}).get("select_k") or _settings_int(
            cfg, "GEO_GENERATE_SKELETON_SELECT_K", 30
        ))
        async with synthesize_llm:
            combo_outcomes = await _run_combos(
                combos=combos,
                settings=cfg,
                agent_model_name=agent_model_name,
                fetcher_factory=fetcher_factory,
                llm=synthesize_llm,
                select_k=select_k,
                max_attempts=max_attempts,
                max_prompt_chars=_DEFAULT_MAX_PROMPT_CHARS,
                run_id=run_id,
                project_id=int(claimed.project_id),
                tenant_id=getattr(claimed, "tenant_id", None),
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
            expected_started_at=claimed.started_at,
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
            expected_started_at=claimed.started_at,
            error=exc,
            counters=known_counters,
        )
        raise


def _log_and_mark_pipeline_failed(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    expected_started_at: Any,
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
        expected_started_at=expected_started_at,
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
    expected_started_at: Any,
) -> None:
    db = session_factory()
    try:
        if not skeleton_repo.finalize_run_guarded(
            db,
            run_id=run_id,
            expected_started_at=expected_started_at,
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
        ):
            db.rollback()
            logger.info(
                "[骨架分析] 终态写被 claim 守卫拦截 run_id=%s 状态=succeeded",
                run_id,
            )
            return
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
    expected_started_at: Any,
    rows: list[dict[str, Any]],
    counters: dict[str, int],
) -> None:
    db = session_factory()
    try:
        skeleton_repo.bulk_insert_classifications(db, rows)
        if not skeleton_repo.finalize_run_guarded(
            db,
            run_id=run_id,
            expected_started_at=expected_started_at,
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
        ):
            db.rollback()
            logger.info(
                "[骨架分析] 终态写被 claim 守卫拦截 run_id=%s 状态=failed",
                run_id,
            )
            return
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


class _RecordingFetcher:
    """包装 fetcher，记录已隔离后的 per-URL outcome 供落库；透传 quoted_texts。

    异常隔离只发生在 ``fetch_url_safely`` 内：``BaseException``（取消 /
    Dramatiq 超时）向外传播，普通异常转成 ``FetchOutcome`` 失败后再记录。
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.outcomes: list[FetchOutcome] = []

    async def fetch_once(
        self,
        url: str,
        *,
        quoted_texts: tuple[str, ...] = (),
    ) -> FetchOutcome:
        outcome = await fetch_url_safely(
            self._inner,
            url=url,
            quoted_texts=quoted_texts,
        )
        self.outcomes.append(outcome)
        return outcome


# 模块级 DoH 解析器单例：跨 run 共享 TTL 缓存；解析经 HTTPS 直连
# AliDNS，不受本机代理 fake-ip DNS 劫持影响（失败回退系统 getaddrinfo）。
_DNS_RESOLVER = DohDnsResolver()


async def _default_dns_resolver(host: str) -> list[str]:
    """默认 DoH 解析：绕开系统 DNS 的 fake-ip 劫持，失败自动回退 getaddrinfo。"""
    return await _DNS_RESOLVER.resolve(host)


def _combo_url_snapshot(item: CitedUrl) -> dict[str, Any]:
    """CitedUrl → selection 快照 dict（含 selection 需要的全部字段）。"""
    return {
        "url": item.url,
        "normalized_url": item.normalized_url,
        "title": item.title,
        "citation_count": item.citation_count,
        "ai_platform_counts": dict(item.ai_platform_counts),
        "quoted_texts": list(item.quoted_texts),
    }


def _build_fetch_summary(
    outcomes: list[FetchOutcome],
) -> FetchSummary:
    """从真实抓取台账聚合 guide 行 fetch_* 字段（SPEC §6 服务端台账事实）。

    - total = 入选并尝试抓取的 URL 数（fetcher.outcomes 条数，含成功与失败）；
    - attempted / succeeded / skipped 从 outcome.ok 统计；
    - method_counts 按 outcome.method 聚合（succeeded 必带 method）。
    未入选 URL 未尝试（not_attempted），不计入任何计数。
    """
    succeeded = sum(1 for outcome in outcomes if outcome.ok)
    total = len(outcomes)
    method_counts: dict[str, int] = defaultdict(int)
    for outcome in outcomes:
        if outcome.ok and outcome.method:
            method_counts[outcome.method] += 1
    return FetchSummary(
        total=total,
        attempted=total,
        succeeded=succeeded,
        skipped=total - succeeded,
        method_counts=dict(method_counts),
    )


async def _execute_combo(
    work: _ComboWork,
    *,
    select_k: int,
    fetcher: _RecordingFetcher,
    llm: AsyncGenerateLlm,
    max_attempts: int,
    max_prompt_chars: int,
    agent_model_name: str | None,
    run_id: int,
    project_id: int | None = None,
    tenant_id: int | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> _ComboOutcome:
    """组合事务外执行：选 N → 只抓入选 → 预算淘汰 → 两阶段合成。

    可测中间层：Stage C worker 调用本函数，测试直接注入 stub fetcher / Fake LLM。
    - 未入选 URL 不抓取（fetch_status 保持 not_attempted，由落库端不改动）。
    - 抓取失败或正文为空不入 bodies；预算淘汰从低优先级尾部剔除，
      被淘汰 URL 不标失败（台账仍记抓取成功，不进最终 URL 集）。
    - 0 最终 URL / JSON invalid_output / 非 retryable LLM 错误均落到
      ComboResult.status ∈ {succeeded, skipped}（models 约束仅这两态）。
    """
    # 1) 选 N：CitedUrl 快照 → select_combo_urls（纯快照，不抓取、不调 LLM）。
    #    返回 SelectedComboUrl 值对象：selection_rank 即最终优先级，
    #    顺序 = 六级排序/标题近重复去重/回填后的最终顺序。
    selected = select_combo_urls(
        [_combo_url_snapshot(item) for item in work.urls],
        select_k=select_k,
    )
    # 分类 url_hash 按 raw URL 反查（_build_classification_plan 已按
    # normalized_url 计算），最终 llm_url_hashes 顺序与选择顺序一致
    url_hash_by_url = work.classification_by_url

    # 2) 只抓入选 URL：quoted_texts 透传供正文抽取加权；抓取顺序=选择顺序
    bodies: dict[str, str] = {}
    for item in selected:
        outcome = await fetcher.fetch_once(
            item.value.url,
            quoted_texts=tuple(item.value.quoted_texts),
        )
        if outcome.ok and outcome.text and outcome.text.strip():
            bodies[item.value.url] = outcome.text

    # 3) 预算淘汰：JSON / Markdown 两阶段使用同一最终 URL 集；
    #    预算保持选择顺序，只过滤空正文并从尾部淘汰（不二次排序）；
    #    回调返回真实 PreparedLlmRequest（budget 与执行共用 prompts builders）。
    article_type = get_skeleton_article_type(work.article_type_code)
    assert article_type is not None
    combo = ComboInput(
        normalized_domain=work.normalized_domain,
        site_name=work.site_name or work.normalized_domain,
        article_type=article_type,
        urls=[item.value for item in selected],
    )
    final_selected = fit_urls_to_context_budget(
        selected,
        bodies,
        build_json_request=lambda urls: build_skeleton_synthesize_json_request(
            combo=combo, urls=[u.value for u in urls], bodies=bodies
        ),
        build_markdown_request=lambda urls: build_skeleton_synthesize_markdown_request(
            combo=combo, urls=[u.value for u in urls], bodies=bodies
        ),
        max_prompt_chars=max_prompt_chars,
    )
    # JSON URL 集在进入 synthesize 前冻结：final_selected 原样传给 synthesize，
    # 修正重试不重选 URL。
    synthesize_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
        operation="synthesize_combo",
        biz_type="skeleton_analysis_run",
        biz_id=str(run_id),
        project_id=project_id,
        run_id=run_id,
        tenant_id=tenant_id,
    )

    # 4) 两阶段合成；非 retryable LLM 错误映射为 skipped（models 仅允许
    #    succeeded/skipped，SPEC §13「failed 或现有等价失败态」）。
    #    fetch_summary 用真实抓取台账（含失败），guide 行 fetch_* 保持台账事实。
    llm_url_hashes: list[str] = []
    fetch_summary = _build_fetch_summary(list(fetcher.outcomes))
    try:
        result = await synthesize_combo(
            combo=combo,
            final_selected=final_selected,
            bodies=bodies,
            llm=llm,
            failure_context=synthesize_context,
            max_attempts=max_attempts,
            fetch_summary=fetch_summary,
            sleep=sleep,
        )
    except GenerateLlmError as exc:
        logger.warning(
            "骨架阶段C组合LLM失败 run_id=%s 域名=%s 类型=%s code=%s "
            "message=%s 已映射为 skipped/llm_error",
            run_id,
            work.normalized_domain,
            work.article_type_code,
            exc.code,
            str(exc)[:200],
        )
        result = ComboResult(
            status="skipped",
            skip_reason="llm_error",
            markdown=None,
            fetch_summary=fetch_summary,
        )
    if result.status == "succeeded":
        llm_url_hashes = [
            url_hash_by_url[item.value.url]
            for item in final_selected
            if url_hash_by_url.get(item.value.url)
        ]

    return _ComboOutcome(
        work=work,
        result=result,
        fetch_outcomes=list(fetcher.outcomes),
        model_name=agent_model_name,
        llm_url_hashes=llm_url_hashes,
    )


async def _run_combos(
    *,
    combos: list[_ComboWork],
    settings: Any,
    agent_model_name: str | None,
    fetcher_factory: FetcherFactory | None,
    llm: AsyncGenerateLlm,
    select_k: int,
    max_attempts: int,
    max_prompt_chars: int,
    run_id: int,
    project_id: int,
    tenant_id: int | None,
) -> list[_ComboOutcome]:
    """受控并发执行全部 combo；取消/超时经 pipeline/Actor 既有处理继续向上传播。"""
    if not combos:
        logger.info(
            "骨架阶段C跳过 run_id=%s 原因=无有效组合",
            run_id,
        )
        return []
    concurrency = _settings_int(settings, "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY", 5)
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
                        playwright_runtime=runtime,
                        security_policy=policy,
                        max_bytes=max_bytes,
                        max_chars=max_chars,
                    )
                fetcher = _RecordingFetcher(inner)
                outcome = await _execute_combo(
                    work,
                    select_k=select_k,
                    fetcher=fetcher,
                    llm=llm,
                    max_attempts=max_attempts,
                    max_prompt_chars=max_prompt_chars,
                    agent_model_name=agent_model_name,
                    run_id=run_id,
                    project_id=project_id,
                    tenant_id=tenant_id,
                )
                async with progress_lock:
                    completed += 1
                    progress = completed
                result = outcome.result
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
                return outcome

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
    url_id_by_hash: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """组装 guide 行；guide_json / llm_input_url_ids 仅 succeeded 时有值。"""
    work = outcome.work
    result = outcome.result
    summary = result.fetch_summary
    guide_markdown = result.markdown if result.status == "succeeded" else None
    guide_json = result.guide_json if result.status == "succeeded" else None
    llm_input_url_ids: list[int] | None = None
    if result.status == "succeeded" and url_id_by_hash:
        llm_input_url_ids = [
            url_id_by_hash[url_hash]
            for url_hash in outcome.llm_url_hashes
            if url_hash in url_id_by_hash
        ]
        if not llm_input_url_ids:
            llm_input_url_ids = None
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
        "guide_json": guide_json,
        "llm_input_url_ids": llm_input_url_ids,
        "model_name": outcome.model_name,
        "prompt_version": SKELETON_SYNTHESIZE_PROMPT_VERSION,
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
    combo_succeeded = 0
    combo_skipped = 0
    for item in combo_outcomes:
        if item.result.status == "succeeded":
            combo_succeeded += 1
        else:
            combo_skipped += 1
        fetch_updates.extend(_fetch_outcome_updates(item.work, item.fetch_outcomes))

    combo_total = len(combo_outcomes)
    status = _resolve_run_status(
        classification_failed=classification_failed,
        combo_succeeded=combo_succeeded,
        combo_skipped=combo_skipped,
        combo_total=combo_total,
    )

    db = session_factory()
    try:
        # 短事务内反查最终 URL 的 classification id，组装 guide.llm_input_url_ids
        url_id_by_hash: dict[str, int] = {}
        if combo_succeeded:
            all_llm_hashes = [
                url_hash
                for item in combo_outcomes
                if item.result.status == "succeeded"
                for url_hash in item.llm_url_hashes
            ]
            if all_llm_hashes:
                url_id_by_hash = skeleton_repo.list_url_classification_ids(
                    db, run_id=run_id, url_hashes=all_llm_hashes
                )
        guide_rows = [
            _guide_row(claimed=claimed, outcome=item, url_id_by_hash=url_id_by_hash)
            for item in combo_outcomes
        ]
        if fetch_updates:
            skeleton_repo.bulk_update_fetch_outcomes(
                db, run_id=run_id, outcomes=fetch_updates
            )
        if guide_rows:
            skeleton_repo.insert_guides(db, guide_rows)
        error_summary = (
            None
            if status != "failed"
            else build_error_summary(
                message="no_combo_succeeded",
                stage="pipeline",
            )
        )
        # 终态守卫（SPEC §8.1）：长时间 await 后 run 必须仍由本次认领持有
        # （status='running' 且 started_at 一致），否则回滚本次 fetch/guide 写入，
        # 不得覆盖其他执行者写下的新终态。
        if not skeleton_repo.finalize_run_guarded(
            db,
            run_id=run_id,
            expected_started_at=claimed.started_at,
            status=status,
            counters={
                **counters,
                "combo_total": combo_total,
                "combo_succeeded": combo_succeeded,
                "combo_skipped": combo_skipped,
            },
            completed_at=now_store(),
            error_summary=error_summary,
        ):
            db.rollback()
            logger.info(
                "[骨架分析] 终态写被 claim 守卫拦截 run_id=%s 状态=%s",
                run_id,
                status,
            )
            return status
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
    expected_started_at: Any,
    error: BaseException,
    counters: dict[str, int] | None = None,
) -> None:
    """标记 run 失败；若 Stage A/B 已算出计数则回填，避免全 0。

    终态写带 claim 守卫：失去认领（被停止/回收/其他执行者改写）时不再覆盖。
    """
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
        if not skeleton_repo.finalize_run_guarded(
            db,
            run_id=run_id,
            expected_started_at=expected_started_at,
            status="failed",
            counters=failed_counters,
            completed_at=now_store(),
            error_summary=build_error_summary(
                message=_controlled_error_message(error),
                stage="pipeline",
                exc=error,
            ),
        ):
            db.rollback()
            logger.info(
                "[骨架分析] 终态写被 claim 守卫拦截 run_id=%s 状态=failed",
                run_id,
            )
            return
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

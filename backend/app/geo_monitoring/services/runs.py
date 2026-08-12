"""监测运行与查询任务扇出服务。"""

from collections import Counter
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorProject, MonitorRun, ProviderBatch
from app.geo_monitoring.repositories import platforms as platform_repo
from app.geo_monitoring.repositories import prompts as prompt_repo
from app.geo_monitoring.repositories import runs as run_repo
from app.geo_monitoring.schemas import RunCreate, RunDetailRead, RunProgressOut
from app.geo_monitoring.services.projects import require_active_project, require_monitoring_not_paused
from app.geo_monitoring.services.platforms import MolizhishuPlatformMapping
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    list_tenant_filter,
    stamp_tenant_fields,
)

RUN_TERMINAL_STATUSES = frozenset(
    {"completed", "partial_success", "failed", "cancelled"}
)


# 生成带时间戳与随机后缀的运行编号
def _new_run_no() -> str:
    timestamp = now_store().strftime("%Y%m%dT%H%M%S")
    return f"RUN-{timestamp}-{uuid4().hex[:8].upper()}"


# 解析指定或项目内 active 提示词集
def _resolve_prompt_set(db: Session, project_id: int, prompt_set_id: int | None):
    prompt_set = prompt_repo.resolve_active_prompt_set(
        db, project_id, prompt_set_id
    )
    if prompt_set is None:
        raise BusinessException(message="项目没有可用的激活提示词集", code=40030)
    return prompt_set


# 加载提示词集中已启用的提示词，空集则拒绝
def _enabled_prompts(db: Session, prompt_set_id: int):
    prompts = prompt_repo.list_enabled_prompts(db, prompt_set_id)
    if not prompts:
        raise BusinessException(
            message="激活提示词集没有可用提示词",
            code=40901,
            status_code=409,
        )
    return prompts


# 判断平台是否属于当前采集源
def _platform_matches_collection_source(platform, collection_source: str) -> bool:
    adapter_type = platform.adapter_type
    if collection_source == "aidso":
        return adapter_type == "aidso"
    if collection_source == "molizhishu":
        return adapter_type == "molizhishu"
    return adapter_type not in {"aidso", "molizhishu"}


# 解析并校验可用的 AI 平台列表
def _resolve_platforms(
    db: Session,
    platform_codes: list[str] | None,
    *,
    collection_source: str = "molizhishu",
):
    rows = platform_repo.list_candidates(db, platform_codes)
    by_code = {platform.platform_code: platform for platform in rows}

    if platform_codes is None:
        # 未指定时取全部已启用平台
        platforms = sorted(
            (
                platform
                for platform in rows
                if platform.enabled
                and _platform_matches_collection_source(platform, collection_source)
            ),
            key=lambda item: item.id,
        )
    else:
        # 按请求顺序校验每个平台可用
        platforms = []
        for code in platform_codes:
            platform = by_code.get(code)
            if (
                platform is None
                or not platform.enabled
                or not _platform_matches_collection_source(platform, collection_source)
            ):
                raise BusinessException(message=f"AI 平台不可用: {code}", code=40031)
            platforms.append(platform)
    if not platforms:
        raise BusinessException(
            message="没有可用的 AI 平台",
            code=40902,
            status_code=409,
        )
    return platforms


def _validate_provider_mode_for_resolved_platforms(
    payload: RunCreate,
    resolved_platform_codes: list[str],
    molizhishu_mappings: dict[str, MolizhishuPlatformMapping],
) -> None:
    if not payload.provider_mode_by_platform:
        return
    outside = set(payload.provider_mode_by_platform) - set(resolved_platform_codes)
    if outside:
        raise BusinessException(
            message="provider_mode_by_platform 只能配置本次 platform_codes 内的平台",
            code=422,
        )
    for platform_code, mode in payload.provider_mode_by_platform.items():
        mapping = molizhishu_mappings.get(platform_code)
        if mapping is None:
            raise BusinessException(
                message="provider_mode_by_platform 包含无效模力指数平台编码",
                code=422,
            )
        if mode not in mapping["supported_modes"]:
            raise BusinessException(
                message=f"provider_mode_by_platform[{platform_code}] 不支持模式 {mode}",
                code=422,
            )


def prepare_run_create(db: Session, payload: RunCreate):
    """校验并解析创建运行所需的项目、问题集、提示词与平台，不落库。"""
    project = require_active_project(db, payload.project_id)
    require_monitoring_not_paused(project)
    prompt_set = _resolve_prompt_set(db, project.id, payload.prompt_set_id)
    prompts = _enabled_prompts(db, prompt_set.id)
    platform_codes = payload.platform_codes
    if platform_codes is None and project.default_platform_codes:
        platform_codes = list(project.default_platform_codes)
    platforms = _resolve_platforms(
        db,
        platform_codes,
        collection_source=payload.collection_source.value,
    )
    resolved_platform_codes = [platform.platform_code for platform in platforms]
    from app.geo_monitoring.services.platforms import load_molizhishu_platform_mappings

    molizhishu_mappings = load_molizhishu_platform_mappings(db)
    _validate_provider_mode_for_resolved_platforms(
        payload, resolved_platform_codes, molizhishu_mappings
    )
    from app.geo_monitoring.adapters.registry import validate_resolved_platforms_runtime
    from app.geo_monitoring.services.collection import get_runtime

    runtime = get_runtime()
    validate_resolved_platforms_runtime(
        platforms,
        collection_source=payload.collection_source.value,
        runtime_settings=runtime.settings,
        adapter_registry=runtime.adapter_registry,
        key_pool=runtime.key_pool,
    )
    return project, prompt_set, prompts, platforms, resolved_platform_codes


# 将 MonitorRun 转为含进度率的详情 DTO
def _to_run_detail(run: MonitorRun) -> RunDetailRead:
    total_tasks = run.total_tasks or run.expected_query_count
    finished = run.succeeded_tasks + run.failed_tasks + run.cancelled_tasks
    progress = (
        Decimal(finished) / Decimal(total_tasks)
        if total_tasks > 0
        else Decimal("0")
    )
    return RunDetailRead.model_validate(run).model_copy(
        update={"progress_rate": progress.quantize(Decimal("0.0001"))}
    )


# 将运行终态映射为采集阶段状态
def _map_collection_status(run_status: str) -> str:
    if run_status == "completed":
        return "completed"
    if run_status == "partial_success":
        return "partial_success"
    if run_status == "failed":
        return "failed"
    if run_status == "cancelled":
        return "cancelled"
    return "running"


# 根据各终态任务数量推断运行自然终态
def _resolve_natural_terminal_status(counts: Counter[str]) -> str:
    success = counts.get("success", 0)
    failed = counts.get("failed", 0)
    cancelled = counts.get("cancelled", 0)
    if success > 0 and failed == 0 and cancelled == 0:
        return "completed"
    if success == 0 and failed > 0 and cancelled == 0:
        return "failed"
    if success == 0 and failed == 0 and cancelled > 0:
        return "cancelled"
    if success > 0 and failed > 0:
        return "partial_success"
    if success > 0 and cancelled > 0 and failed == 0:
        return "partial_success"
    if success > 0:
        return "partial_success"
    return "failed"


def _load_run_fact_aggregation(
    db: Session, run_id: int
) -> tuple[Counter[str], int, str | None]:
    """按整个 Run 的 Observation 当前事实重新统计计数、有效答案与错误摘要。"""
    from app.geo_monitoring.repositories import observations as observation_repo

    # 本会话可能持有未 flush 的事实修改（autoflush=False）；聚合必须基于当前
    # 会话最新事实，先 flush 落库再查询（与 refresh_batch_counters 同模式）。
    db.flush()
    counts = observation_repo.count_observations_by_status(db, run_id)
    valid_count = observation_repo.count_valid_observations(db, run_id)
    error_summary = observation_repo.build_observation_error_summary(db, run_id)
    return counts, valid_count, error_summary


def _apply_run_fact_counts(
    run: MonitorRun,
    *,
    counts: Counter[str],
    valid_count: int,
    error_summary: str | None,
) -> None:
    """把事实计数统一写回 Run 聚合字段（单一赋值点，禁止在旧值上增减）。"""
    success = counts.get("success", 0)
    failed = counts.get("failed", 0)
    cancelled = counts.get("cancelled", 0)
    total_tasks = run.total_tasks or run.expected_query_count

    run.succeeded_tasks = success
    run.failed_tasks = failed
    run.cancelled_tasks = cancelled
    run.success_query_count = success
    run.failed_query_count = failed
    run.valid_answer_count = valid_count
    run.data_completeness_rate = (
        (Decimal(valid_count) / Decimal(total_tasks)).quantize(Decimal("0.0001"))
        if total_tasks > 0
        else Decimal("0")
    )
    run.error_summary = error_summary


def refresh_run_aggregation(db: Session, run: MonitorRun) -> MonitorRun:
    """按 Observation 事实矩阵统计并刷新运行聚合（读取回退单一化）。"""
    counts, valid_count, error_summary = _load_run_fact_aggregation(db, run.id)

    in_progress = sum(
        counts.get(status, 0) for status in ("pending", "queued", "running")
    )
    total_tasks = run.total_tasks or run.expected_query_count

    # 同步任务计数与有效答案完整率
    _apply_run_fact_counts(
        run,
        counts=counts,
        valid_count=valid_count,
        error_summary=error_summary,
    )

    # 非终态运行：采集中或全部任务完成后写入终态（不依赖完整性门禁）
    if run.status not in RUN_TERMINAL_STATUSES:
        if in_progress > 0:
            if run.status == "pending":
                run.status = "collecting"
            run.collection_status = "running"
        elif total_tasks > 0 and in_progress == 0:
            now = now_store()
            terminal_status = _resolve_natural_terminal_status(counts)
            run.status = terminal_status
            run.collection_status = _map_collection_status(terminal_status)
            run.completed_at = now
            run.finished_at = now

    db.flush()
    return run


def get_run_for_update(db: Session, run_id: int) -> MonitorRun:
    """带租户门禁的 Run 行锁查询（补录认领/对账专用，避免丢失更新）。"""
    visible = get_run(db, run_id)
    locked = db.execute(
        select(MonitorRun)
        .where(MonitorRun.id == visible.id, MonitorRun.is_deleted.is_(False))
        .with_for_update()
    ).scalar_one_or_none()
    if locked is None:
        raise BusinessException(message="监测运行不存在", code=40400, status_code=404)
    return locked


def refresh_run_aggregation_after_backfill(
    db: Session, run: MonitorRun
) -> MonitorRun:
    """补录专用终态恢复聚合：全量事实重算计数并收敛自然终态。

    只允许本设计范围内的终态、未删除模力指数 Run；不修改原 completed_at/
    finished_at，避免补录执行时间改变历史 Run 的周期归属。
    """
    if run.is_deleted or run.collection_source != "molizhishu":
        raise ValueError("run is not eligible for collection backfill aggregation")
    if run.status not in RUN_TERMINAL_STATUSES or run.status == "cancelled":
        raise ValueError("run is not a recoverable terminal run")
    counts, valid_count, error_summary = _load_run_fact_aggregation(db, run.id)
    _apply_run_fact_counts(
        run,
        counts=counts,
        valid_count=valid_count,
        error_summary=error_summary,
    )
    terminal_status = _resolve_natural_terminal_status(counts)
    run.status = terminal_status
    run.collection_status = _map_collection_status(terminal_status)
    db.flush()
    return run


def on_observation_terminal(db: Session, run_id: int) -> None:
    """Observation 进入终态后刷新 Run 计数与聚合状态。"""
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        run is None
        or run.status == "cancelled"
        or run.workflow_finalized_at is not None
    ):
        db.rollback()
        return
    refresh_run_aggregation(db, run)
    db.commit()


def retrigger_run_analysis_after_recovery(db: Session, run_id: int) -> bool:
    """补录恢复有效答案后，对已收尾的终态 Run 强制重排分析。"""
    run = run_repo.get_by_id(db, run_id)
    if (
        run is None
        or run.is_deleted
        or run.workflow_mode != "full"
        or run.workflow_finalized_at is None
        or run.status not in RUN_TERMINAL_STATUSES
        or (run.valid_answer_count or 0) <= 0
    ):
        return False

    from app.worker.actors.analysis import maybe_enqueue_run_analysis

    return maybe_enqueue_run_analysis(run_id, force=True, db=db)


def _start_observation_collection(db: Session, run_id: int) -> None:
    """新 schema：标记采集中并入队 Observation actor。"""
    from app.geo_monitoring.services import collection as collection_service

    run = get_run(db, run_id)
    now = now_store()
    run.status = "collecting"
    run.collection_status = "running"
    run.started_at = now
    db.commit()
    collection_service.enqueue_run_observations(run_id, db=db)


def _resolve_run_provider_modes(
    project: MonitorProject,
    payload: RunCreate,
    resolved_platform_codes: list[str],
    molizhishu_mappings: dict[str, MolizhishuPlatformMapping],
) -> dict[str, str]:
    if payload.provider_mode_by_platform:
        return dict(payload.provider_mode_by_platform)
    if payload.collection_source.value != "molizhishu":
        return {}
    from app.geo_monitoring.services.platform_collection_options import (
        build_provider_mode_by_platform,
    )

    return build_provider_mode_by_platform(
        resolved_platform_codes,
        deep_thinking_by_platform=project.deep_thinking_enabled_by_platform or {},
        search_enabled_by_platform=project.search_enabled_by_platform or {},
        molizhishu_mappings=molizhishu_mappings,
    )


def _resolve_run_provider_screenshot(
    payload: RunCreate, project: MonitorProject
) -> int:
    # 三级优先级：显式运行级传值 > 项目 monitor-setup 值 > schema 校验器回填的全局默认。
    # 仅 molizhishu 运行继承项目级截图策略；official 等其他来源固定为 0。
    # apply_molizhishu_default_screenshot 校验器用 object.__setattr__ 回填全局默认，不写入
    # model_fields_set，因此此处仍能区分「客户端显式传值」与「校验器兜底」。
    if "provider_screenshot" in payload.model_fields_set:
        return payload.provider_screenshot
    if (
        payload.collection_source.value == "molizhishu"
        and project.provider_screenshot is not None
    ):
        return project.provider_screenshot
    return payload.provider_screenshot


# 创建监测运行：恒走 Observation 事实路径（无开关单一路径）
def create_run(db: Session, payload: RunCreate) -> MonitorRun:
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
    )
    from app.geo_monitoring.repositories import brand_facts as brand_fact_repo
    from app.geo_monitoring.repositories import observations as observation_repo
    from app.geo_monitoring.services.platforms import load_molizhishu_platform_mappings
    from app.geo_monitoring.services.prompts import (
        freeze_prompt_target_brand_match,
        load_prompt_contains_brand_match_context,
    )

    project, prompt_set, prompts, platforms, resolved_platform_codes = prepare_run_create(
        db, payload
    )
    project = db.execute(
        select(MonitorProject)
        .where(
            MonitorProject.id == project.id,
            MonitorProject.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if project is None:
        raise BusinessException(message="监测项目不存在", code=40400)
    blocking_run = find_blocking_project_run(db, project.id)
    if blocking_run is not None:
        raise BusinessException(
            message="同一项目存在未结束的运行",
            code=40910,
            status_code=409,
        )
    molizhishu_mappings = load_molizhishu_platform_mappings(db)
    provider_mode_by_platform = _resolve_run_provider_modes(
        project, payload, resolved_platform_codes, molizhishu_mappings
    )
    provider_screenshot = _resolve_run_provider_screenshot(payload, project)
    task_count = len(prompts) * len(platforms)
    run = MonitorRun(
        run_no=_new_run_no(),
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        trigger_type="manual",
        status="pending",
        collection_status="pending",
        analysis_status="skipped",
        workflow_mode="collection_only",
        citation_tracking_status="pending",
        report_status="skipped",
        collection_source=payload.collection_source.value,
        aidso_thinking_enabled_by_platform={},
        provider_mode_by_platform=provider_mode_by_platform,
        provider_screenshot=provider_screenshot,
        region_code=payload.region_code,
        provider_callback_url=payload.provider_callback_url,
        platform_codes=resolved_platform_codes,
        expected_query_count=task_count,
        total_tasks=task_count,
    )
    run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
    run.normalization_version = CURRENT_NORMALIZATION_VERSION
    run.metric_version = CURRENT_METRIC_VERSION
    run.fact_integrity_status = None
    stamp_tenant_fields(run)
    try:
        run_repo.add_run(db, run)
        db.flush()
        brand_fact_repo.freeze_run_brand_scope(db, run)
        target, aliases = load_prompt_contains_brand_match_context(
            db, project_id=run.project_id
        )
        matches = {
            prompt.id: freeze_prompt_target_brand_match(
                prompt.prompt_text,
                manual_contains_brand=bool(prompt.contains_brand),
                canonical_name=target.brand_name if target else None,
                aliases=aliases,
                normalization_version=run.normalization_version
                or CURRENT_NORMALIZATION_VERSION,
            )
            for prompt in prompts
        }
        observation_repo.create_observation_matrix(
            db,
            run,
            prompts,
            platforms,
            matches,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(run)
    # ProviderBatch 由 enqueue_run_observations 在入队阶段创建，这里不重复建批
    _start_observation_collection(db, run.id)
    db.refresh(run)
    return run


# 按 ID 查询监测运行，不存在则抛业务异常
def get_run(db: Session, run_id: int) -> MonitorRun:
    run = run_repo.get_by_id(db, run_id)
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)
    ensure_project_tenant_access(db, run.project_id)
    return run


# 获取运行详情并刷新最新聚合状态
def get_run_detail(db: Session, run_id: int) -> RunDetailRead:
    run = get_run(db, run_id)
    refresh_run_aggregation(db, run)
    db.commit()
    db.refresh(run)
    return _to_run_detail(run)


# 轻量查询运行采集进度：只读当前记录，不触发采集/分析/报告刷新
def get_run_progress(db: Session, run_id: int) -> RunProgressOut:
    run = get_run(db, run_id)
    total_tasks = run.total_tasks or run.expected_query_count
    finished = run.succeeded_tasks + run.failed_tasks + run.cancelled_tasks
    progress = (
        Decimal(finished) / Decimal(total_tasks)
        if total_tasks > 0
        else Decimal("0")
    )
    return RunProgressOut.model_validate(run).model_copy(
        update={"progress_rate": progress.quantize(Decimal("0.0001"))}
    )


# 分页列出监测运行，支持项目与状态筛选
def list_runs(
    db: Session,
    *,
    page: int,
    page_size: int,
    project_id: int | None = None,
    status: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
) -> tuple[list[MonitorRun], int]:
    if project_id is not None:
        ensure_project_tenant_access(db, project_id)
    conditions = [MonitorRun.is_deleted.is_(False)]
    if project_id is not None:
        conditions.append(MonitorRun.project_id == project_id)
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        tenant_project_ids = select(MonitorProject.id).where(
            MonitorProject.is_deleted.is_(False),
            MonitorProject.tenant_id == tenant_id,
        )
        conditions.append(MonitorRun.project_id.in_(tenant_project_ids))
    if status:
        conditions.append(MonitorRun.status == status)
    if created_after is not None:
        conditions.append(MonitorRun.created_at >= created_after)
    if created_before is not None:
        conditions.append(MonitorRun.created_at <= created_before)
    total = db.execute(
        select(func.count()).select_from(MonitorRun).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(MonitorRun)
            .where(*conditions)
            .order_by(MonitorRun.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


def _active_run_workflow_condition():
    """Single SQL predicate for a Run that still owns its project's workflow slot."""
    return or_(
        MonitorRun.status.notin_(RUN_TERMINAL_STATUSES),
        MonitorRun.analysis_status.in_(("pending", "running")),
    )


def find_blocking_project_run(
    db: Session,
    project_id: int,
    *,
    exclude_run_id: int | None = None,
) -> MonitorRun | None:
    """Return the project Run whose workflow still owns the active slot."""
    conditions = [
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
        _active_run_workflow_condition(),
    ]
    if exclude_run_id is not None:
        conditions.append(MonitorRun.id != exclude_run_id)
    return db.execute(
        select(MonitorRun)
        .where(*conditions)
        .order_by(MonitorRun.created_at.desc(), MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


# 旧查询任务模型已由 Observation 事实矩阵取代；恒空存根（保留 run 存在性校验）
def list_query_tasks(
    db: Session,
    *,
    run_id: int,
    page: int,
    page_size: int,
    status: str | None = None,
    platform_code: str | None = None,
) -> tuple[list, int]:
    get_run(db, run_id)
    return [], 0


def cancel_active_runs_for_project(
    db: Session,
    project_id: int,
    *,
    now,
) -> list[tuple[int, dict[str, list[str | None]]]]:
    """Close every active project workflow without committing.

    The caller already owns the Project row lock. This function locks all Runs
    selected by the same full-workflow predicate used by Run creation, in a
    deterministic order, before touching any child collection rows.
    """
    from app.geo_monitoring.services import collection as collection_service
    from app.geo_monitoring.services.run_citation_tracking import (
        mark_tracking_skipped,
    )

    runs = list(
        db.execute(
            select(MonitorRun)
            .where(
                MonitorRun.project_id == project_id,
                MonitorRun.is_deleted.is_(False),
                or_(
                    _active_run_workflow_condition(),
                    MonitorRun.citation_tracking_status.in_(("pending", "running")),
                ),
            )
            .order_by(MonitorRun.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    stop_jobs: list[tuple[int, dict[str, list[str | None]]]] = []
    for run in runs:
        collection_active = run.status not in RUN_TERMINAL_STATUSES
        stop_targets: dict[str, list[str | None]] = {}
        if collection_active and run.collection_source == "molizhishu":
            stop_targets = collection_service.collect_molizhishu_run_stop_targets(
                db, run.id
            )
        if collection_active:
            terminal_batch_statuses = collection_service.TERMINAL_BATCH_STATUSES
            active_batches = list(
                db.execute(
                    select(ProviderBatch)
                    .where(
                        ProviderBatch.run_id == run.id,
                        ProviderBatch.status.notin_(terminal_batch_statuses),
                        ProviderBatch.is_deleted.is_(False),
                    )
                    .order_by(ProviderBatch.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .all()
            )
            for batch in active_batches:
                batch.status = "cancelled"
                batch.completed_at = now

            run.status = "cancelled"
            run.collection_status = "cancelled"
            run.completed_at = now
            run.finished_at = now
            db.flush()
            refresh_run_aggregation(db, run)

        if run.analysis_status in {"pending", "running"}:
            run.analysis_status = "skipped"
        if run.citation_tracking_status in {"pending", "running"}:
            mark_tracking_skipped(db, run, "run_cancelled")
        if stop_targets:
            stop_jobs.append((run.id, stop_targets))
    db.flush()
    return stop_jobs


# 取消运行：置 Run/ProviderBatch 终态并刷新聚合
def cancel_run(db: Session, run_id: int) -> MonitorRun:
    visible_run = get_run(db, run_id)
    project = db.execute(
        select(MonitorProject)
        .where(
            MonitorProject.id == visible_run.project_id,
            MonitorProject.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if project is None:
        raise BusinessException(message="监测项目不存在", code=40400)
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.project_id == project.id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)

    if run.status == "cancelled" or (
        run.status in RUN_TERMINAL_STATUSES
        and run.workflow_finalized_at is not None
    ):
        refresh_run_aggregation(db, run)
        db.commit()
        db.refresh(run)
        return run

    from app.geo_monitoring.services.run_citation_tracking import (
        mark_tracking_skipped,
    )

    if run.status in RUN_TERMINAL_STATUSES:
        now = now_store()
        run.status = "cancelled"
        run.analysis_status = "skipped"
        run.report_status = "skipped"
        mark_tracking_skipped(db, run, "run_cancelled")
        result_json = dict(run.result_json or {})
        result_json["workflow_cancel"] = {"cancelled_at": now.isoformat()}
        run.result_json = result_json
        db.commit()
        db.refresh(run)
        return run

    stop_targets: dict[str, list[str | None]] = {}
    if run.collection_source == "molizhishu":
        from app.geo_monitoring.services import collection as collection_service

        stop_targets = collection_service.collect_molizhishu_provider_stop_targets(
            db, run_id
        )

    now = now_store()
    run.status = "cancelled"
    run.collection_status = "cancelled"
    run.analysis_status = "skipped"
    run.report_status = "skipped"
    mark_tracking_skipped(db, run, "run_cancelled")
    run.completed_at = now
    run.finished_at = now
    db.flush()
    refresh_run_aggregation(db, run)
    db.commit()
    db.refresh(run)

    if stop_targets:
        from app.geo_monitoring.services import collection as collection_service

        collection_service.schedule_molizhishu_provider_stop(run_id, stop_targets)

    return run


# 停止监测：阻断采集/分析/报告，软删除 run 及关联数据，后台停止第三方任务
def stop_monitoring(db: Session, run_id: int) -> dict:
    """停止采集中的模力指数 run：取消未完成任务、软删除 run 及关联数据、后台 stop 第三方。

    与 ``cancel_run`` 的区别：
    - 仅允许 ``status=collecting`` 且 ``collection_status=running`` 的 run；
    - 仅允许 ``collection_source=molizhishu``；
    - 取消后对 run 及其全部关联数据软删除（``is_deleted=True``），不再进入分析与报告；
    - taskId 收集覆盖 ``ProviderBatch.provider_task_id``。
    """
    visible_run = get_run(db, run_id)
    project = db.execute(
        select(MonitorProject)
        .where(
            MonitorProject.id == visible_run.project_id,
            MonitorProject.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if project is None:
        raise BusinessException(message="监测项目不存在", code=40400)
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.project_id == project.id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)
    if not (run.status == "collecting" and run.collection_status == "running"):
        raise BusinessException(
            message="当前运行不在采集阶段，无法停止监测",
            code=40903,
            status_code=409,
        )
    if run.collection_source != "molizhishu":
        raise BusinessException(
            message="当前停止监测接口仅支持模力指数采集任务",
            code=40904,
            status_code=409,
        )

    from app.geo_monitoring.services import collection as collection_service

    now = now_store()
    terminal_batch_statuses = collection_service.TERMINAL_BATCH_STATUSES

    # 共同屏障顺序：Project -> Run -> ProviderBatch/Observation -> Attempt。
    batches = list(
        db.execute(
            select(ProviderBatch)
            .where(
                ProviderBatch.run_id == run_id,
                ProviderBatch.is_deleted.is_(False),
            )
            .order_by(ProviderBatch.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    observations = list(
        db.execute(
            select(Observation)
            .where(Observation.run_id == run_id)
            .order_by(Observation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    observation_by_id = {observation.id: observation for observation in observations}
    attempts = list(
        db.execute(
            select(CollectionAttempt)
            .where(CollectionAttempt.observation_id.in_(observation_by_id))
            .order_by(CollectionAttempt.observation_id, CollectionAttempt.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    ) if observation_by_id else []

    # 锁后收集 provider stop 目标，确保 worker-wins 时读取最新 taskId。
    targets: dict[str, list[str | None]] = {}
    for batch in batches:
        if (
            batch.status not in terminal_batch_statuses
            and isinstance(batch.provider_task_id, str)
            and batch.provider_task_id.strip()
        ):
            targets.setdefault(batch.provider_task_id.strip(), [])
    for attempt in attempts:
        observation = observation_by_id.get(attempt.observation_id)
        if (
            observation is not None
            and observation.status in {"pending", "running"}
            and isinstance(attempt.provider_task_id, str)
            and attempt.provider_task_id.strip()
        ):
            targets.setdefault(attempt.provider_task_id.strip(), []).append(
                attempt.provider_subtask_id
            )

    active_batches = [
        batch for batch in batches if batch.status not in terminal_batch_statuses
    ]
    for batch in active_batches:
        batch.status = "cancelled"
        batch.completed_at = now

    # 事实矩阵 Observation 不做软删除/状态改写：run 软删除即停止门禁，后续
    # worker / 轮询 / callback 一律按 run 软删除跳过写入（见 collection 写入路径守卫）。
    affected_observation_count = len(observations)

    # run 进入 cancelled，分析与报告阶段标记 skipped，不再推进
    run.status = "cancelled"
    run.collection_status = "cancelled"
    run.analysis_status = "skipped"
    run.report_status = "skipped"
    from app.geo_monitoring.services.run_citation_tracking import (
        mark_tracking_skipped,
    )

    mark_tracking_skipped(db, run, "run_cancelled")
    run.completed_at = now
    run.finished_at = now
    db.flush()

    # 软删除 run 关联数据（run 本身随后软删除）
    counts = _soft_delete_run_cascade(db, run_id, now)
    run.is_deleted = True
    run.deleted_at = now
    db.commit()

    # 事务提交后再后台调度模力指数 stop，不阻塞 API；失败仅记日志，本地状态不变
    provider_stop_scheduled = False
    if targets:
        provider_stop_scheduled = collection_service.schedule_molizhishu_provider_stop(
            run_id, targets
        )

    return {
        "run_id": run_id,
        "stopped": True,
        "soft_deleted": True,
        "provider_stop_scheduled": provider_stop_scheduled,
        "provider_task_ids": sorted(targets.keys()),
        "affected_observation_count": affected_observation_count,
        "affected_provider_batch_count": counts.get("provider_batch", 0),
        "message": (
            "已停止采集，该 run 不会进入数据分析与报告阶段；模力指数 assigned 子任务"
            "可能仍会完成并计费，但本地不再推进流程。"
        ),
    }


# 软删除 run 全部关联数据（仅 is_deleted/deleted_at，不物理删除）
def _soft_delete_run_cascade(db: Session, run_id: int, now: datetime) -> dict[str, int]:
    """软删除 run 关联数据，返回各表受影响行数。

    MonitorRun 本身由 ``stop_monitoring`` 软删除；事实矩阵 Observation/CollectionAttempt
    无 is_deleted 列，不参与软删除（run 软删除即停止门禁），此处覆盖 ProviderBatch，
    以及分析与报告阶段按 run_id 关联的 AgentExecution/GeoReport。二者分别在
    services.analysis 与 reports.storage 中定义，这些模块在顶层 import 本模块，
    故惰性 import 避免循环依赖。
    """
    from sqlalchemy import update

    from app.geo_monitoring.models import ProviderBatch

    counts: dict[str, int] = {}

    def _mark(model, *filters, label: str) -> None:
        result = db.execute(
            update(model)
            .where(model.is_deleted.is_(False), *filters)
            .execution_options(synchronize_session=False)
            .values(is_deleted=True, deleted_at=now)
        )
        counts[label] = int(result.rowcount or 0)

    _mark(ProviderBatch, ProviderBatch.run_id == run_id, label="provider_batch")

    # 分析/报告阶段实体（run_id 关联）
    from app.geo_monitoring.reports.storage import GeoReport
    from app.geo_monitoring.services.analysis import AgentExecution

    for model, label in (
        (AgentExecution, "agent_execution"),
        (GeoReport, "report"),
    ):
        _mark(model, model.run_id == run_id, label=label)

    return counts


# 旧查询任务模型已由 Observation 事实矩阵取代；恒 no-op 存根（保留取消校验）
def retry_failed_tasks(db: Session, run_id: int) -> tuple[MonitorRun, int]:
    run = get_run(db, run_id)
    if run.status == "cancelled":
        raise BusinessException(message="已取消的运行不可重试", code=40040)
    return run, 0

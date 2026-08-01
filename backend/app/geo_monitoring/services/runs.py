"""监测运行与查询任务扇出服务。"""

from collections import Counter
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import (
    Answer,
    MonitorProject,
    MonitorRun,
    ProviderBatch,
    QueryTask,
)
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
CANCELLABLE_TASK_STATUSES = frozenset({"pending", "queued", "running"})


# 读取采集任务最大尝试次数配置
def _collection_max_attempts() -> int:
    from app.geo_monitoring.services.collection import get_runtime

    return get_runtime().settings.COLLECTION_MAX_ATTEMPTS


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


# 按状态统计某次运行下的 QueryTask 数量
def _count_tasks_by_status(db: Session, run_id: int) -> Counter[str]:
    rows = db.execute(
        select(QueryTask.status, func.count())
        .where(
            QueryTask.run_id == run_id,
            QueryTask.is_deleted.is_(False),
        )
        .group_by(QueryTask.status)
    ).all()
    return Counter({status: count for status, count in rows})


# 统计某次运行下非空有效答案数量
def _count_valid_answers(db: Session, run_id: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.status == "success",
                QueryTask.is_deleted.is_(False),
                Answer.is_deleted.is_(False),
                func.length(func.trim(Answer.normalized_text)) > 0,
            )
        )
        or 0
    )


# 汇总失败任务的错误码与消息为单行摘要
def _build_error_summary(db: Session, run_id: int) -> str | None:
    rows = db.execute(
        select(QueryTask.error_code, QueryTask.error_message)
        .where(
            QueryTask.run_id == run_id,
            QueryTask.status == "failed",
            QueryTask.is_deleted.is_(False),
        )
        .order_by(QueryTask.id)
    ).all()
    if not rows:
        return None
    parts: list[str] = []
    for error_code, error_message in rows:
        code = error_code or "unknown"
        message = (error_message or "").strip()
        parts.append(f"{code}: {message}" if message else code)
    return "; ".join(parts)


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


def refresh_run_aggregation(db: Session, run: MonitorRun) -> MonitorRun:
    """按 fact_schema_version 选择 Observation 或 QueryTask 计数并刷新聚合。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.repositories import observations as observation_repo

    use_observations = run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    if use_observations:
        counts = observation_repo.count_observations_by_status(db, run.id)
        valid_count = observation_repo.count_valid_observations(db, run.id)
        error_summary = observation_repo.build_observation_error_summary(db, run.id)
    else:
        counts = _count_tasks_by_status(db, run.id)
        valid_count = _count_valid_answers(db, run.id)
        error_summary = _build_error_summary(db, run.id)

    success = counts.get("success", 0)
    failed = counts.get("failed", 0)
    cancelled = counts.get("cancelled", 0)
    in_progress = sum(
        counts.get(status, 0) for status in ("pending", "queued", "running")
    )
    total_tasks = run.total_tasks or run.expected_query_count

    # 同步任务计数与有效答案完整率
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


def on_query_task_terminal(db: Session, run_id: int) -> None:
    """QueryTask 进入终态后刷新 Run 计数与聚合状态。"""
    run = run_repo.get_by_id(db, run_id)
    if run is None or run.is_deleted:
        return
    previous_status = run.status
    refresh_run_aggregation(db, run)
    db.commit()
    # 运行首次进入终态时尝试入队分析任务
    if run.status in RUN_TERMINAL_STATUSES and previous_status not in RUN_TERMINAL_STATUSES:
        from app.worker.actors.analysis import maybe_enqueue_run_analysis

        maybe_enqueue_run_analysis(run_id, db=db)


def on_observation_terminal(db: Session, run_id: int) -> None:
    """Observation 进入终态后刷新 Run 计数与聚合状态。"""
    run = run_repo.get_by_id(db, run_id)
    if run is None or run.is_deleted:
        return
    previous_status = run.status
    refresh_run_aggregation(db, run)
    db.commit()
    if run.status in RUN_TERMINAL_STATUSES and previous_status not in RUN_TERMINAL_STATUSES:
        from app.worker.actors.analysis import maybe_enqueue_run_analysis

        maybe_enqueue_run_analysis(run_id, db=db)


def retrigger_run_analysis_after_recovery(db: Session, run_id: int) -> bool:
    """晚到结果回填后，对「已终态且已有有效答案」的 run 重新触发分析（force 重算）。

    与 ``on_query_task_terminal`` 的首次终态过渡入队互补：当第三方结果晚到（callback/
    repair）把因轮询上限误判 failed 的 QueryTask 恢复为 success 时，run 通常早已终态、
    分析已落 skipped/completed/partial_success，首次过渡不会再触发分析，因此需要 force
    重算刷新洞察。

    force 重算能力依赖 feat/geo-agent-analysis 的 ``maybe_enqueue_run_analysis(force=True)``
    改造（见 docs/change-notes/analysis-reliability-dashboard-non-null.md），尚未合入本分支；
    此处做版本兼容——签名支持 force 时带 ``force=True`` 调用，否则回退当前签名（对已分析
    过的 run 为 no-op）。不在本分支重复实现分析触发逻辑。
    """
    run = run_repo.get_by_id(db, run_id)
    if run is None or run.is_deleted:
        return False
    if run.status not in RUN_TERMINAL_STATUSES:
        return False
    if (run.valid_answer_count or 0) <= 0:
        return False
    from app.worker.actors.analysis import maybe_enqueue_run_analysis

    try:
        return maybe_enqueue_run_analysis(run_id, force=True, db=db)
    except TypeError as exc:
        # 仅吞掉 force 形参缺失的 TypeError；其他 TypeError 仍抛出。
        if "force" in str(exc):
            # TODO(analysis-reliability): geo-agent-analysis 合入 force 重算后移除兼容分支
            return maybe_enqueue_run_analysis(run_id, db=db)
        raise


# 将运行标记为采集中并入队全部 QueryTask
def _start_collection(db: Session, run_id: int) -> None:
    from app.geo_monitoring.services import collection as collection_service

    run = get_run(db, run_id)
    now = now_store()
    run.status = "collecting"
    run.collection_status = "running"
    run.started_at = now
    db.commit()
    collection_service.enqueue_run_query_tasks(run_id, db=db)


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


# 创建监测运行、扇出 QueryTask 并启动采集
def create_run(db: Session, payload: RunCreate) -> MonitorRun:
    from app.core.config import get_settings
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

    # 开关只在创建事务起点读取一次，禁止创建后按当前配置重判路径
    fact_write_enabled = bool(get_settings().GEO_FACT_WRITE_ENABLED)

    project, prompt_set, prompts, platforms, resolved_platform_codes = prepare_run_create(
        db, payload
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
    if fact_write_enabled:
        run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
        run.normalization_version = CURRENT_NORMALIZATION_VERSION
        run.metric_version = CURRENT_METRIC_VERSION
        run.fact_integrity_status = "pending"
    stamp_tenant_fields(run)
    try:
        run_repo.add_run(db, run)
        db.flush()
        if fact_write_enabled:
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
        else:
            # 按提示词 × 平台组合生成查询子任务
            run_repo.build_query_tasks(
                db,
                run,
                prompts,
                platforms,
                max_attempts=_collection_max_attempts(),
            )
            from app.geo_monitoring.services import collection as collection_service
            from app.geo_monitoring.services.provider_batches import (
                create_provider_batches_for_run,
                provider_batch_enabled,
            )

            if provider_batch_enabled(
                run.collection_source,
                runtime_settings=collection_service.get_runtime().settings,
            ):
                create_provider_batches_for_run(
                    db,
                    run,
                    runtime_settings=collection_service.get_runtime().settings,
                )
            db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(run)
    if fact_write_enabled:
        _start_observation_collection(db, run.id)
        db.refresh(run)
    else:
        _start_collection(db, run.id)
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


# 分页列出某次运行下的 QueryTask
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
    return run_repo.list_query_tasks(
        db,
        run_id=run_id,
        page=page,
        page_size=page_size,
        status=status,
        platform_code=platform_code,
    )


def cancel_active_runs_for_project(
    db: Session,
    project_id: int,
    *,
    now,
) -> list[tuple[int, dict[str, list[str | None]]]]:
    """取消项目下未终态运行（不提交），返回需在事务外调度的模力指数 stop 任务。"""
    from app.geo_monitoring.services import collection as collection_service

    runs = list(
        db.execute(
            select(MonitorRun)
            .where(
                MonitorRun.project_id == project_id,
                MonitorRun.is_deleted.is_(False),
                MonitorRun.status.notin_(RUN_TERMINAL_STATUSES),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    stop_jobs: list[tuple[int, dict[str, list[str | None]]]] = []
    for run in runs:
        stop_targets: dict[str, list[str | None]] = {}
        if run.collection_source == "molizhishu":
            stop_targets = collection_service.collect_molizhishu_run_stop_targets(
                db, run.id
            )
        tasks = list(
            db.execute(
                select(QueryTask)
                .where(
                    QueryTask.run_id == run.id,
                    QueryTask.status.in_(CANCELLABLE_TASK_STATUSES),
                    QueryTask.is_deleted.is_(False),
                )
                .with_for_update()
            )
            .scalars()
            .all()
        )
        for task in tasks:
            task.status = "cancelled"
            task.completed_at = now
            task.finished_at = now

        terminal_batch_statuses = collection_service.TERMINAL_BATCH_STATUSES
        active_batches = list(
            db.execute(
                select(ProviderBatch)
                .where(
                    ProviderBatch.run_id == run.id,
                    ProviderBatch.status.notin_(terminal_batch_statuses),
                    ProviderBatch.is_deleted.is_(False),
                )
                .with_for_update()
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
        if stop_targets:
            stop_jobs.append((run.id, stop_targets))
    return stop_jobs


# 取消运行并将可取消任务标记为 cancelled
def cancel_run(db: Session, run_id: int) -> MonitorRun:
    run = get_run(db, run_id)
    if run.status in RUN_TERMINAL_STATUSES:
        refresh_run_aggregation(db, run)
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
    # 锁定并取消所有 pending/queued/running 任务
    tasks = list(
        db.execute(
            select(QueryTask)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.status.in_(CANCELLABLE_TASK_STATUSES),
                QueryTask.is_deleted.is_(False),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    for task in tasks:
        task.status = "cancelled"
        task.completed_at = now
        task.finished_at = now

    run.status = "cancelled"
    run.collection_status = "cancelled"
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
    - taskId 收集覆盖 ``ProviderBatch.provider_task_id`` 与 ``QueryTask.provider_task_id``。
    """
    run = get_run(db, run_id)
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

    # 先收集 provider stop 目标（仅读 DB，不做外部 HTTP），再在事务内停止/软删除
    targets = collection_service.collect_molizhishu_run_stop_targets(db, run_id)

    now = now_store()
    terminal_batch_statuses = collection_service.TERMINAL_BATCH_STATUSES

    # 取消未终态 QueryTask
    cancellable_tasks = list(
        db.execute(
            select(QueryTask)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.status.in_(CANCELLABLE_TASK_STATUSES),
                QueryTask.is_deleted.is_(False),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    for task in cancellable_tasks:
        task.status = "cancelled"
        task.completed_at = now
        task.finished_at = now

    # 取消未终态 ProviderBatch
    active_batches = list(
        db.execute(
            select(ProviderBatch)
            .where(
                ProviderBatch.run_id == run_id,
                ProviderBatch.status.notin_(terminal_batch_statuses),
                ProviderBatch.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    for batch in active_batches:
        batch.status = "cancelled"
        batch.completed_at = now

    # run 进入 cancelled，分析与报告阶段标记 skipped，不再推进
    run.status = "cancelled"
    run.collection_status = "cancelled"
    run.analysis_status = "skipped"
    run.report_status = "skipped"
    run.completed_at = now
    run.finished_at = now
    db.flush()

    # 软删除 run 关联数据（run 本身随后软删除）
    counts = _soft_delete_run_cascade(db, run_id, now)
    run.is_deleted = True
    run.deleted_at = now
    db.commit()
    db.refresh(run)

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
        "affected_query_task_count": counts.get("query_task", 0),
        "affected_provider_batch_count": counts.get("provider_batch", 0),
        "message": (
            "已停止采集，该 run 不会进入数据分析与报告阶段；模力指数 assigned 子任务"
            "可能仍会完成并计费，但本地不再推进流程。"
        ),
    }


# 软删除 run 全部关联数据（仅 is_deleted/deleted_at，不物理删除）
def _soft_delete_run_cascade(db: Session, run_id: int, now: datetime) -> dict[str, int]:
    """软删除 run 关联数据，返回各表受影响行数。

    MonitorRun 本身由 ``stop_monitoring`` 软删除；此处覆盖 QueryTask、ProviderBatch、
    Answer 及其下属 AnswerCitation/AnswerBrandResult/AnswerReasoning，以及分析与报告
    阶段按 run_id 关联的 AgentExecution/PlatformAnalysis/MetricSnapshot/
    PromptCompetitiveness/SourceStat/GeoReport。后两类模型在 services.analysis 与
    reports.storage 中定义，二者在模块顶层 import 本模块，故惰性 import 避免循环依赖。
    """
    from sqlalchemy import update

    from app.geo_monitoring.models import (
        Answer,
        AnswerBrandResult,
        AnswerCitation,
        AnswerReasoning,
        ProviderBatch,
        QueryTask,
    )

    counts: dict[str, int] = {}

    def _mark(model, *filters, label: str) -> None:
        result = db.execute(
            update(model)
            .where(model.is_deleted.is_(False), *filters)
            .execution_options(synchronize_session=False)
            .values(is_deleted=True, deleted_at=now)
        )
        counts[label] = int(result.rowcount or 0)

    _mark(QueryTask, QueryTask.run_id == run_id, label="query_task")
    _mark(ProviderBatch, ProviderBatch.run_id == run_id, label="provider_batch")

    # Answer 经 QueryTask(run_id) 关联；引用/品牌/推理经 Answer(answer_id) 关联
    run_task_ids = select(QueryTask.id).where(QueryTask.run_id == run_id)
    _mark(Answer, Answer.task_id.in_(run_task_ids), label="answer")
    run_answer_ids = select(Answer.id).where(Answer.task_id.in_(run_task_ids))
    _mark(
        AnswerCitation,
        AnswerCitation.answer_id.in_(run_answer_ids),
        label="answer_citation",
    )
    _mark(
        AnswerBrandResult,
        AnswerBrandResult.answer_id.in_(run_answer_ids),
        label="answer_brand_result",
    )
    _mark(
        AnswerReasoning,
        AnswerReasoning.answer_id.in_(run_answer_ids),
        label="answer_reasoning",
    )

    # 分析/报告阶段实体（run_id 关联）
    from app.geo_monitoring.reports.storage import GeoReport
    from app.geo_monitoring.services.analysis import (
        AgentExecution,
        MetricSnapshot,
        PlatformAnalysis,
        PromptCompetitiveness,
        SourceStat,
    )

    for model, label in (
        (AgentExecution, "agent_execution"),
        (PlatformAnalysis, "platform_analysis"),
        (MetricSnapshot, "metric_snapshot"),
        (PromptCompetitiveness, "prompt_competitiveness"),
        (SourceStat, "source_stat"),
        (GeoReport, "report"),
    ):
        _mark(model, model.run_id == run_id, label=label)

    return counts


# 重置失败任务为 pending 并重新入队采集
def retry_failed_tasks(db: Session, run_id: int) -> tuple[MonitorRun, int]:
    run = get_run(db, run_id)
    if run.status == "cancelled":
        raise BusinessException(message="已取消的运行不可重试", code=40040)

    failed_tasks = list(
        db.execute(
            select(QueryTask)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.status == "failed",
                QueryTask.is_deleted.is_(False),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if not failed_tasks:
        refresh_run_aggregation(db, run)
        db.commit()
        db.refresh(run)
        return run, 0

    # 清空错误信息并将失败任务重置为 pending
    for task in failed_tasks:
        task.attempt_count += 1
        task.status = "pending"
        task.error_code = None
        task.error_message = None
        task.last_error_code = None
        task.last_error_message = None
        task.started_at = None
        task.queued_at = None
        task.completed_at = None
        task.finished_at = None

    run.status = "collecting"
    run.collection_status = "running"
    run.completed_at = None
    run.finished_at = None
    run.error_summary = None
    db.flush()
    refresh_run_aggregation(db, run)
    db.commit()

    from app.geo_monitoring.services import collection as collection_service

    collection_service.enqueue_run_query_tasks(run_id, db=db)
    db.refresh(run)
    return run, len(failed_tasks)

"""监测调度服务。"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import as_utc, get_store_timezone, now_store, to_store
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    MonitorSchedule,
    MonitorScheduleExecutionLog,
)
from app.geo_monitoring.repositories import runs as run_repo
from app.geo_monitoring.schemas import ScheduleCreate, ScheduleUpdate
from app.geo_monitoring.services.projects import (
    require_active_project,
    require_monitoring_not_paused,
)
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access


# 视为“运行中”的 Run 状态；同项目存在这些状态的 Run 时，调度触发将被跳过
# 解析时区名称，无效则抛业务异常
def get_zoneinfo(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise BusinessException(message=f"无效时区: {tz_name}", code=40051) from exc


# 校验 cron 表达式语法是否合法
def validate_cron_expr(cron_expr: str) -> str:
    try:
        CronTrigger.from_crontab(cron_expr, timezone=timezone.utc)
    except ValueError as exc:
        raise BusinessException(message=f"无效 cron 表达式: {cron_expr}", code=40050) from exc
    return cron_expr


# 根据调度 ID 与计划触发时间生成幂等键
def build_idempotency_key(schedule_id: int, planned_fire_time: datetime) -> str:
    # 内嵌数据表固定存储时区（Asia/Shanghai）墙钟时间，与 to_store/now_store 口径一致，
    # 便于运维直接从 idempotency_key 读取上海本地触发时刻。
    shanghai_time = planned_fire_time.astimezone(get_store_timezone())
    return f"schedule:{schedule_id}:{shanghai_time.isoformat()}"


# 计算 cron 在指定时区下的下一次触发时间（UTC）
def compute_next_fire_time(
    cron_expr: str,
    tz_name: str,
    *,
    after: datetime | None = None,
) -> datetime:
    validate_cron_expr(cron_expr)
    tz = get_zoneinfo(tz_name)
    reference = as_utc(after or now_store()).astimezone(tz)
    trigger = CronTrigger.from_crontab(cron_expr, timezone=tz)
    next_fire = trigger.get_next_fire_time(None, reference)
    if next_fire is None:
        raise BusinessException(message="无法计算下次运行时间", code=40052)
    if next_fire.tzinfo is None:
        next_fire = next_fire.replace(tzinfo=tz)
    return as_utc(next_fire)


# 调度静态配置五元组；集合比对忽略数组顺序、ID、运行态与审计字段
def _schedule_static_key(schedule: MonitorSchedule) -> tuple[str, str, str, bool, str]:
    return (
        schedule.name,
        schedule.cron_expr,
        schedule.timezone,
        schedule.enabled,
        schedule.misfire_policy,
    )


def _payload_static_key(payload: ScheduleCreate) -> tuple[str, str, str, bool, str]:
    return (
        payload.name,
        payload.cron_expr,
        payload.timezone,
        payload.enabled,
        payload.misfire_policy.value,
    )


# 校验频次项的 cron 语法与时区有效性
def _validate_frequency_payload(payload: ScheduleCreate) -> None:
    validate_cron_expr(payload.cron_expr)
    get_zoneinfo(payload.timezone)


# 根据频次项构建 MonitorSchedule 并加入会话（不提交），首次触发时间已计算
def _build_schedule_row(
    db: Session, project_id: int, payload: ScheduleCreate
) -> MonitorSchedule:
    schedule = MonitorSchedule(
        project_id=project_id,
        name=payload.name,
        cron_expr=payload.cron_expr,
        timezone=payload.timezone,
        enabled=payload.enabled,
        misfire_policy=payload.misfire_policy.value,
        next_run_at=to_store(
            compute_next_fire_time(payload.cron_expr, payload.timezone)
        ),
    )
    db.add(schedule)
    return schedule


# 软删除并禁用一条调度；旧行保留执行日志，不物理删除
def _soft_delete_schedule(schedule: MonitorSchedule) -> None:
    schedule.is_deleted = True
    schedule.deleted_at = now_store()
    schedule.enabled = False


# 无分页读取项目全部有效调度行
def _list_active_schedules(db: Session, project_id: int) -> list[MonitorSchedule]:
    return list(
        db.execute(
            select(MonitorSchedule).where(
                MonitorSchedule.project_id == project_id,
                MonitorSchedule.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


# 按 name ASC、id ASC 返回项目全部有效调度的五个静态配置字段
def list_project_monitor_frequencies(
    db: Session, project_id: int
) -> list[dict[str, str | bool]]:
    rows = db.execute(
        select(MonitorSchedule)
        .where(
            MonitorSchedule.project_id == project_id,
            MonitorSchedule.is_deleted.is_(False),
        )
        .order_by(MonitorSchedule.name.asc(), MonitorSchedule.id.asc())
    ).scalars().all()
    return [
        {
            "name": row.name,
            "cron_expr": row.cron_expr,
            "timezone": row.timezone,
            "enabled": row.enabled,
            "misfire_policy": row.misfire_policy,
        }
        for row in rows
    ]


# 以非空完整集合协调项目调度：静态配置相同返回 False（零写入）；
# 不同则在当前事务内软删除全部旧有效行后创建全部新行并返回 True
def reconcile_project_schedules(
    db: Session,
    project_id: int,
    payloads: list[ScheduleCreate],
) -> bool:
    require_active_project(db, project_id)
    # 先完整校验所有项，再锁定；任一项失败都不触碰现有行
    for payload in payloads:
        _validate_frequency_payload(payload)
    # 并发串行化：锁定项目行后再读取现状，避免两个事务基于同一旧快照
    # 软删除后各自插入新项形成并集（PostgreSQL FOR UPDATE；SQLite 忽略）。
    locked_project = db.execute(
        select(MonitorProject)
        .where(
            MonitorProject.id == project_id,
            MonitorProject.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if locked_project is None:
        raise BusinessException(message="监测项目未启用", code=40001)
    current = _list_active_schedules(db, project_id)
    incoming = sorted(_payload_static_key(payload) for payload in payloads)
    existing = sorted(_schedule_static_key(schedule) for schedule in current)
    if incoming == existing:
        return False
    for schedule in current:
        _soft_delete_schedule(schedule)
    db.flush()
    for payload in payloads:
        _build_schedule_row(db, project_id, payload)
    try:
        db.flush()
    except IntegrityError as exc:
        # 唯一键竞争：转换为既有同名调度错误；不回滚——事务归编排方
        # （monitor-setup / setup-project）统一持有，内部 rollback 会误撤无关写入。
        raise BusinessException(
            message="同一项目下调度名称已存在",
            code=40904,
            status_code=409,
        ) from exc
    return True


# 枚举时间窗口内所有 cron 触发时刻（UTC）
def _iter_cron_fire_times(
    cron_expr: str,
    tz_name: str,
    *,
    start: datetime,
    end: datetime,
) -> list[datetime]:
    tz = get_zoneinfo(tz_name)
    trigger = CronTrigger.from_crontab(cron_expr, timezone=tz)
    local_start = start.astimezone(tz)
    local_end = end.astimezone(tz)
    probe = local_start - timedelta(days=2)
    previous: datetime | None = None
    fire_times: list[datetime] = []
    while True:
        next_fire = trigger.get_next_fire_time(
            previous,
            probe if previous is None else previous + timedelta(seconds=1),
        )
        if next_fire is None or next_fire > local_end:
            break
        if next_fire >= local_start:
            fire_times.append(as_utc(next_fire))
        previous = next_fire
    return fire_times


# 将任意时刻对齐到不晚于该时刻的最近 cron 触发点
def align_planned_fire_time(
    schedule: MonitorSchedule, moment: datetime
) -> datetime:
    tz = get_zoneinfo(schedule.timezone)
    local_moment = moment.astimezone(tz)
    trigger = CronTrigger.from_crontab(schedule.cron_expr, timezone=tz)
    probe = local_moment - timedelta(days=2)
    previous: datetime | None = None
    aligned: datetime | None = None
    while True:
        next_fire = trigger.get_next_fire_time(
            previous,
            probe if previous is None else previous + timedelta(seconds=1),
        )
        if next_fire is None or next_fire > local_moment:
            break
        aligned = next_fire
        previous = next_fire
    if aligned is None:
        return as_utc(moment)
    return as_utc(aligned)


# 按 misfire 策略解析应补跑的最近一次计划触发时间
def resolve_missed_fire_time(
    schedule: MonitorSchedule,
    last_run_at: datetime | None,
    now: datetime,
) -> datetime | None:
    if schedule.misfire_policy == "ignore":
        return None
    upper_bound = align_planned_fire_time(
        schedule, now - timedelta(seconds=1)
    )
    # 上次运行已覆盖该窗口则无需补跑
    if last_run_at is not None and as_utc(last_run_at) >= upper_bound:
        return None
    start = (
        as_utc(last_run_at) + timedelta(seconds=1)
        if last_run_at is not None
        else upper_bound - timedelta(days=1)
    )
    fire_times = _iter_cron_fire_times(
        schedule.cron_expr,
        schedule.timezone,
        start=start,
        end=upper_bound,
    )
    if not fire_times:
        return None
    return fire_times[-1]


# 按幂等键查找已创建的调度运行；排除终态 failed 的 Run，使同一计划槽位在失败后可重试
def _find_run_by_idempotency_key(db: Session, key: str) -> MonitorRun | None:
    return db.execute(
        select(MonitorRun).where(
            MonitorRun.is_deleted.is_(False),
            MonitorRun.result_json["schedule_idempotency_key"].as_string() == key,
            MonitorRun.status != "failed",
        )
    ).scalar_one_or_none()


# 尝试获取 PostgreSQL 事务级 advisory 锁，非 PG 环境恒为 True
def _try_acquire_schedule_lock(db: Session, idempotency_key: str) -> bool:
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        lock_key = int.from_bytes(
            hashlib.sha256(idempotency_key.encode("utf-8")).digest()[:8],
            "big",
        ) & 0x7FFFFFFFFFFFFFFF
        return bool(
            db.execute(
                text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
                {"lock_key": lock_key},
            ).scalar()
        )
    return True


# 按 ID 查询监测调度，不存在则抛业务异常
def get_schedule(db: Session, schedule_id: int) -> MonitorSchedule:
    schedule = db.execute(
        select(MonitorSchedule).where(
            MonitorSchedule.id == schedule_id,
            MonitorSchedule.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise BusinessException(message="监测调度不存在", code=40400)
    ensure_project_tenant_access(db, schedule.project_id)
    return schedule


# 分页列出项目下的监测调度
def list_schedules(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
) -> tuple[list[MonitorSchedule], int]:
    require_active_project(db, project_id)
    conditions = [
        MonitorSchedule.project_id == project_id,
        MonitorSchedule.is_deleted.is_(False),
    ]
    total = db.scalar(
        select(func.count()).select_from(MonitorSchedule).where(*conditions)
    ) or 0
    items = list(
        db.execute(
            select(MonitorSchedule)
            .where(*conditions)
            .order_by(MonitorSchedule.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 分页列出项目下的调度执行日志，可按 schedule_id / status 过滤
def list_schedule_execution_logs(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
    schedule_id: int | None = None,
    status: str | None = None,
) -> tuple[list[MonitorScheduleExecutionLog], int]:
    require_active_project(db, project_id)
    conditions = [
        MonitorScheduleExecutionLog.project_id == project_id,
        MonitorScheduleExecutionLog.is_deleted.is_(False),
    ]
    if schedule_id is not None:
        conditions.append(MonitorScheduleExecutionLog.schedule_id == schedule_id)
    if status is not None:
        conditions.append(MonitorScheduleExecutionLog.status == status)
    total = db.scalar(
        select(func.count())
        .select_from(MonitorScheduleExecutionLog)
        .where(*conditions)
    ) or 0
    items = list(
        db.execute(
            select(MonitorScheduleExecutionLog)
            .where(*conditions)
            .order_by(MonitorScheduleExecutionLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 创建监测调度并计算首次 next_run_at
def create_schedule(
    db: Session, project_id: int, payload: ScheduleCreate
) -> MonitorSchedule:
    require_active_project(db, project_id)
    _validate_frequency_payload(payload)
    schedule = _build_schedule_row(db, project_id, payload)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException(
            message="同一项目下调度名称已存在",
            code=40904,
            status_code=409,
        ) from exc
    db.refresh(schedule)
    return schedule


# 更新调度配置，cron/时区变更时重算 next_run_at
def update_schedule(
    db: Session, schedule_id: int, payload: ScheduleUpdate
) -> MonitorSchedule:
    schedule = get_schedule(db, schedule_id)
    data = payload.model_dump(exclude_unset=True)
    if "misfire_policy" in data and data["misfire_policy"] is not None:
        data["misfire_policy"] = data["misfire_policy"].value
    for field, value in data.items():
        setattr(schedule, field, value)
    if {"cron_expr", "timezone"} & data.keys():
        validate_cron_expr(schedule.cron_expr)
        get_zoneinfo(schedule.timezone)
        schedule.next_run_at = to_store(
            compute_next_fire_time(
                schedule.cron_expr, schedule.timezone
            )
        )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException(
            message="同一项目下调度名称已存在",
            code=40904,
            status_code=409,
        ) from exc
    db.refresh(schedule)
    return schedule


# 软删除调度并禁用
def delete_schedule(db: Session, schedule_id: int) -> None:
    schedule = get_schedule(db, schedule_id)
    _soft_delete_schedule(schedule)
    db.commit()


# 启用或禁用调度，启用时重算 next_run_at
def set_schedule_enabled(
    db: Session, schedule_id: int, enabled: bool
) -> MonitorSchedule:
    schedule = get_schedule(db, schedule_id)
    schedule.enabled = enabled
    if enabled:
        schedule.next_run_at = to_store(
            compute_next_fire_time(
                schedule.cron_expr, schedule.timezone
            )
        )
    db.commit()
    db.refresh(schedule)
    return schedule


# 创建 schedule 触发的 MonitorRun 并启动采集
def _create_scheduled_run(
    db: Session,
    schedule: MonitorSchedule,
    *,
    idempotency_key: str,
    planned_fire_time_utc: datetime,
    commit: bool = True,
) -> MonitorRun:
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
    )
    from app.geo_monitoring.repositories import brand_facts as brand_fact_repo
    from app.geo_monitoring.repositories import observations as observation_repo
    from app.geo_monitoring.schemas import RunCreate, RunCreateCollectionSource
    from app.geo_monitoring.services.prompts import (
        freeze_prompt_target_brand_match,
        load_prompt_contains_brand_match_context,
    )
    from app.geo_monitoring.services.runs import (
        _new_run_no,
        _resolve_run_provider_modes,
        _resolve_run_provider_screenshot,
        _start_observation_collection,
        find_blocking_project_run,
        prepare_run_create,
    )
    from app.geo_monitoring.services.tenant_access import stamp_tenant_fields

    project = require_active_project(db, schedule.project_id)
    platform_codes = (
        list(project.default_platform_codes)
        if project.default_platform_codes
        else None
    )
    payload = RunCreate(
        project_id=project.id,
        collection_source=RunCreateCollectionSource.MOLIZHISHU,
        platform_codes=platform_codes,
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
    from app.geo_monitoring.services.platforms import load_molizhishu_platform_mappings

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
        trigger_type="schedule",
        triggered_by=schedule.id,
        status="pending",
        collection_status="pending",
        analysis_status="skipped",
        workflow_mode="full",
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
        result_json={
            "schedule_idempotency_key": idempotency_key,
            # 计划触发时刻保留 UTC instant，便于跨时区幂等与审计。
            "planned_fire_time": planned_fire_time_utc.astimezone(
                timezone.utc
            ).isoformat(),
        },
    )
    run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
    run.normalization_version = CURRENT_NORMALIZATION_VERSION
    run.metric_version = CURRENT_METRIC_VERSION
    run.fact_integrity_status = "pending"
    stamp_tenant_fields(run)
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
    now_store_at = now_store()
    # 更新调度上次/下次运行时间（next_run_at 为上海 naive 墙钟）
    schedule.last_run_at = now_store_at
    schedule.next_run_at = to_store(
        compute_next_fire_time(
            schedule.cron_expr,
            schedule.timezone,
            after=as_utc(now_store_at),
        )
    )
    if commit:
        db.commit()
        db.refresh(run)
        _start_observation_collection(db, run.id)
        db.refresh(run)
    else:
        db.flush()
    return run


# 按幂等键查询调度执行日志
def _get_execution_log_by_key(
    db: Session,
    idempotency_key: str,
) -> MonitorScheduleExecutionLog | None:
    return db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.idempotency_key == idempotency_key,
            MonitorScheduleExecutionLog.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 创建一条 status=started 的调度执行日志
def _create_execution_log(
    db: Session,
    schedule: MonitorSchedule,
    *,
    idempotency_key: str,
    planned_fire_time: datetime,
) -> MonitorScheduleExecutionLog:
    from app.geo_monitoring.services.tenant_access import stamp_tenant_fields

    log = MonitorScheduleExecutionLog(
        schedule_id=schedule.id,
        project_id=schedule.project_id,
        planned_fire_time=to_store(planned_fire_time),
        actual_fire_time=now_store(),
        status="started",
        idempotency_key=idempotency_key,
        details_json={},
    )
    stamp_tenant_fields(log)
    db.add(log)
    db.flush()
    return log


# 更新执行日志的终态字段（status/run_id/skip_reason/...）
def _finish_execution_log(
    log: MonitorScheduleExecutionLog,
    *,
    status: str,
    run_id: int | None = None,
    skip_reason: str | None = None,
    blocking_run_id: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    details_json: dict | None = None,
) -> None:
    log.status = status
    log.run_id = run_id
    log.skip_reason = skip_reason
    log.blocking_run_id = blocking_run_id
    log.error_code = error_code
    log.error_message = error_message
    log.details_json = details_json or log.details_json or {}
    log.finished_at = now_store()


# 跳过触发后，按当前时刻推进调度 next_run_at
def _advance_schedule_after_skip(schedule: MonitorSchedule) -> None:
    now_store_at = now_store()
    schedule.next_run_at = to_store(
        compute_next_fire_time(
            schedule.cron_expr,
            schedule.timezone,
            after=as_utc(now_store_at),
        )
    )


# 按计划触发时间幂等触发调度运行
def fire_schedule(
    db: Session,
    schedule_id: int,
    planned_fire_time: datetime,
) -> MonitorRun | None:
    """触发调度运行。

    ``planned_fire_time`` 为 UTC aware instant；``next_run_at`` 等字段为上海 naive 墙钟。
    返回创建/复用的 MonitorRun；若因同项目存在运行中 Run 而跳过，则返回 None 并写一条
    ``skipped`` 调度执行日志。
    """
    schedule = get_schedule(db, schedule_id)
    if not schedule.enabled:
        raise BusinessException(message="监测调度未启用", code=40053)
    project = require_active_project(db, schedule.project_id)
    require_monitoring_not_paused(project)
    normalized = align_planned_fire_time(schedule, planned_fire_time)
    idempotency_key = build_idempotency_key(schedule.id, normalized)
    # 已存在同幂等键运行则直接返回
    existing = _find_run_by_idempotency_key(db, idempotency_key)
    if existing is not None:
        return existing
    # 同幂等键已有 skipped 日志，保持跳过语义，直接返回 None
    existing_log = _get_execution_log_by_key(db, idempotency_key)
    if existing_log is not None and existing_log.status == "skipped":
        return None
    if not _try_acquire_schedule_lock(db, idempotency_key):
        existing = _find_run_by_idempotency_key(db, idempotency_key)
        if existing is not None:
            return existing
        raise BusinessException(message="调度触发正在处理中", code=40905, status_code=409)

    existing = _find_run_by_idempotency_key(db, idempotency_key)
    if existing is not None:
        return existing
    log = _get_execution_log_by_key(db, idempotency_key)
    if log is None:
        log = _create_execution_log(
            db,
            schedule,
            idempotency_key=idempotency_key,
            planned_fire_time=normalized,
        )
    elif log.status == "skipped":
        return None

    project = db.execute(
        select(MonitorProject)
        .where(
            MonitorProject.id == schedule.project_id,
            MonitorProject.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if project is None:
        raise BusinessException(message="监测项目不存在", code=40400)
    from app.geo_monitoring.services.runs import find_blocking_project_run

    blocking_run = find_blocking_project_run(db, schedule.project_id)
    if blocking_run is not None:
        _advance_schedule_after_skip(schedule)
        _finish_execution_log(
            log,
            status="skipped",
            skip_reason="running_run_exists",
            blocking_run_id=blocking_run.id,
            details_json={
                "blocking_run_status": blocking_run.status,
                "planned_fire_time": normalized.astimezone(timezone.utc).isoformat(),
            },
        )
        db.commit()
        return None

    committed = False
    run: MonitorRun | None = None
    try:
        run = _create_scheduled_run(
            db,
            schedule,
            idempotency_key=idempotency_key,
            planned_fire_time_utc=normalized,
            commit=False,
        )
        _finish_execution_log(log, status="success", run_id=run.id)
        db.commit()
        committed = True
        db.refresh(run)
        # _start_observation_collection 仅在事务提交后调用；与 services.runs 存在循环依赖，
        # 故沿用与 _create_scheduled_run 一致的惰性导入方式。
        from app.geo_monitoring.services.runs import _start_observation_collection

        _start_observation_collection(db, run.id)
        db.refresh(run)
        return run
    except Exception as exc:
        if committed and run is not None:
            # Run + success 日志已提交；_start_observation_collection 入队阶段失败（如 broker 不可用）。
            # 此时 _start_observation_collection 已把 Run 提交为 collecting，且部分 observation
            # 可能已进入 broker、会被 worker 消费并写入采集结果。因此不得把 Run 改成 failed
            #（否则出现“failed Run 仍在产生结果”的不一致）；保留 collecting 真实状态，
            # 仅在执行日志上记录入队失败供审计，由运行生命周期自然收尾。
            _finish_execution_log(
                log,
                status="failed",
                run_id=run.id,
                error_code=exc.__class__.__name__,
                error_message=str(exc),
            )
            db.commit()
        else:
            # 创建 Run 或提交事务失败：回滚已 flush 的 Run/任务/日志，再记录 failed 日志。
            # 同一计划槽位重复失败时复用已存在的日志，避免 idempotency_key 唯一约束冲突
            # 把真实异常掩盖成 IntegrityError。
            from app.geo_monitoring.services.tenant_access import stamp_tenant_fields

            db.rollback()
            failed_log = _get_execution_log_by_key(db, idempotency_key)
            if failed_log is None:
                failed_log = MonitorScheduleExecutionLog(
                    schedule_id=schedule.id,
                    project_id=schedule.project_id,
                    planned_fire_time=to_store(normalized),
                    actual_fire_time=now_store(),
                    status="failed",
                    idempotency_key=idempotency_key,
                )
                stamp_tenant_fields(failed_log)
                db.add(failed_log)
            failed_log.status = "failed"
            failed_log.finished_at = now_store()
            failed_log.error_code = exc.__class__.__name__
            failed_log.error_message = str(exc)
            failed_log.details_json = {
                "planned_fire_time": normalized.astimezone(timezone.utc).isoformat(),
            }
            db.commit()
        raise


# 立即手动触发一次调度运行（独立幂等键）
def trigger_schedule_now(db: Session, schedule_id: int) -> MonitorRun:
    schedule = get_schedule(db, schedule_id)
    project = require_active_project(db, schedule.project_id)
    require_monitoring_not_paused(project)
    now = now_store()
    manual_key = f"schedule:{schedule.id}:manual:{as_utc(now).isoformat()}"
    return _create_scheduled_run(
        db,
        schedule,
        idempotency_key=manual_key,
        planned_fire_time_utc=as_utc(now),
    )

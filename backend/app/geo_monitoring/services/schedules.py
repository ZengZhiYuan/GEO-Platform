"""监测调度服务。"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import as_utc, get_store_timezone, now_store, to_store
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.repositories import runs as run_repo
from app.geo_monitoring.schemas import (
    ScheduleCreate,
    ScheduleExecutionLogOut,
    ScheduleOut,
    ScheduleUpdate,
)
from app.geo_monitoring.services.project_configuration import (
    lock_project_configuration,
)
from app.geo_monitoring.services.projects import (
    require_active_project,
    require_monitoring_not_paused,
)
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.trigger import (
    InvalidScheduleConfig,
    ScheduleConfigView,
    compute_next_run_at,
)

logger = logging.getLogger(__name__)


# 视为“运行中”的 Run 状态；同项目存在这些状态的 Run 时，调度触发将被跳过
RUNNING_RUN_STATUSES = ("pending", "collecting", "analyzing", "reporting")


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
    # 内嵌 UTC 存储时刻，与 to_store/now_store 口径一致；调度自身时区已在此前归一。
    stored_time = planned_fire_time.astimezone(get_store_timezone())
    return f"schedule:{schedule_id}:{stored_time.isoformat()}"


# 调度静态配置五元组；集合比对忽略数组顺序、ID、运行态与审计字段
def _schedule_static_key(schedule: GeoSchedule) -> tuple[str, str, str, bool, str]:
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


# 项目调度可更新字段白名单：分类/作用域/触发等通用字段仅由服务端注入，
# 客户端 schema 继续只暴露五字段，未来新增内部字段也不会被透写
PROJECT_SCHEDULE_MUTABLE_FIELDS = frozenset(
    {"name", "cron_expr", "timezone", "enabled", "misfire_policy"}
)


# 项目调度的通用列过滤谓词（Release A §12.2/§16.2）：
# 滚动期旧行分类字段为 NULL（scope_id 为空临时回退 project_id），
# 按“NULL 或 project 分类”匹配；platform 行（scope_type/managed_by='platform'、
# code 非空、tenant_id=NULL）被显式排除，不依赖 project_id=NULL 的偶然 fail-closed
def project_schedule_predicate():
    return and_(
        GeoSchedule.is_deleted.is_(False),
        or_(GeoSchedule.scope_type.is_(None), GeoSchedule.scope_type == "project"),
        or_(GeoSchedule.managed_by.is_(None), GeoSchedule.managed_by == "project"),
        or_(GeoSchedule.task_type.is_(None), GeoSchedule.task_type == "monitor_run"),
    )


# 项目调度的 scope 匹配条件：scope_type='project' 的通用 scope_id
def project_schedule_scope_condition(project_id: int):
    return GeoSchedule.scope_id == project_id


# 组装项目通用字段 view 计算 provisional next_run_at（与同步器共用 trigger.py 纯函数）；
# cron 语法非法映射 40050、时区名非法映射 40051（存量非法行启用/更新时不得 500），
# 其余组合错误保持旧业务错误码 40052
def _provisional_next_run(view: ScheduleConfigView) -> datetime:
    try:
        return compute_next_run_at(view, now_store())
    except ZoneInfoNotFoundError as exc:
        raise BusinessException(
            message=f"无效时区: {view.timezone}", code=40051
        ) from exc
    except ValueError as exc:
        raise BusinessException(
            message=f"无效 cron 表达式: {view.cron_expr}", code=40050
        ) from exc
    except InvalidScheduleConfig as exc:
        raise BusinessException(message="无法计算下次运行时间", code=40052) from exc


# 根据频次项构建 GeoSchedule 并加入会话（不提交），首次触发时间已计算；
# 注入固定项目分类与空 payload，code 保持 None，使该项目行只作为项目调度存在
def _build_schedule_row(
    db: Session, project_id: int, payload: ScheduleCreate
) -> GeoSchedule:
    schedule = GeoSchedule(
        scope_id=project_id,
        scope_type="project",
        managed_by="project",
        task_class="business",
        task_type="monitor_run",
        trigger_type="cron",
        task_payload={},
        code=None,
        name=payload.name,
        cron_expr=payload.cron_expr,
        timezone=payload.timezone,
        enabled=payload.enabled,
        misfire_policy=payload.misfire_policy.value,
    )
    schedule.next_run_at = to_store(
        _provisional_next_run(ScheduleConfigView.from_model(schedule))
    )
    db.add(schedule)
    return schedule


# 软删除并禁用一条调度；旧行保留执行日志，不物理删除
def _soft_delete_schedule(schedule: GeoSchedule) -> None:
    schedule.is_deleted = True
    schedule.deleted_at = now_store()
    schedule.enabled = False


# 无分页读取项目全部有效调度行（仅项目谓词，平台行不进入）
def _list_active_schedules(db: Session, project_id: int) -> list[GeoSchedule]:
    return list(
        db.execute(
            select(GeoSchedule).where(
                project_schedule_scope_condition(project_id),
                project_schedule_predicate(),
            )
        )
        .scalars()
        .all()
    )


# 按 name ASC、id ASC 返回项目全部有效调度的五个静态配置字段
# （仅项目谓词：平台行不得被 monitor_frequency 读取）
def list_project_monitor_frequencies(
    db: Session, project_id: int
) -> list[dict[str, str | bool]]:
    rows = db.execute(
        select(GeoSchedule)
        .where(
            project_schedule_scope_condition(project_id),
            project_schedule_predicate(),
        )
        .order_by(GeoSchedule.name.asc(), GeoSchedule.id.asc())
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


# 按幂等键查找已创建的调度运行；排除终态 failed 的 Run，使同一计划槽位在失败后可重试
def find_non_failed_run_by_schedule_key(db: Session, key: str) -> MonitorRun | None:
    return db.execute(
        select(MonitorRun).where(
            MonitorRun.is_deleted.is_(False),
            MonitorRun.result_json["schedule_idempotency_key"].as_string() == key,
            MonitorRun.status != "failed",
        )
    ).scalar_one_or_none()


# 尝试获取 PostgreSQL 事务级 advisory 锁（旧 fire_schedule 同款）：以幂等键哈希为
# 锁键，串行化同槽位的「预检 + 创建 + subject 回填 + commit」事务，防止 dramatiq
# at-least-once 下同键消息并发消费双建 MonitorRun；非 PG 环境恒为 True。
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


# 按 ID 查询项目调度（仅项目谓词），不存在或非项目行一律业务 404；
# 显式守卫先于租户校验，platform 行不落入 project_id=NULL 的偶然 fail-closed 路径
def get_project_schedule(db: Session, schedule_id: int) -> GeoSchedule:
    schedule = db.execute(
        select(GeoSchedule).where(
            GeoSchedule.id == schedule_id,
            project_schedule_predicate(),
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise BusinessException(message="监测调度不存在", code=40400)
    ensure_project_tenant_access(db, require_project_scope_id(schedule))
    return schedule


# 按 ID 查询监测调度（兼容别名：调度触发/同步链路沿用旧名）
def get_schedule(db: Session, schedule_id: int) -> GeoSchedule:
    return get_project_schedule(db, schedule_id)


# 分页列出项目下的监测调度
def list_schedules(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
) -> tuple[list[GeoSchedule], int]:
    require_active_project(db, project_id)
    conditions = [
        project_schedule_scope_condition(project_id),
        project_schedule_predicate(),
    ]
    total = db.scalar(
        select(func.count()).select_from(GeoSchedule).where(*conditions)
    ) or 0
    items = list(
        db.execute(
            select(GeoSchedule)
            .where(*conditions)
            .order_by(GeoSchedule.id.desc())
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
) -> tuple[list[GeoScheduleExecutionLog], int]:
    require_active_project(db, project_id)
    # 固定使用 scope 索引谓词（§6.5）：scope_type='project' AND scope_id=:project_id，
    # 排序与 ix_geo_schedule_execution_log_scope_planned 一致
    conditions = [
        GeoScheduleExecutionLog.scope_type == "project",
        GeoScheduleExecutionLog.scope_id == project_id,
        GeoScheduleExecutionLog.is_deleted.is_(False),
    ]
    if schedule_id is not None:
        conditions.append(GeoScheduleExecutionLog.schedule_id == schedule_id)
    if status is not None:
        conditions.append(GeoScheduleExecutionLog.status == status)
    total = db.scalar(
        select(func.count())
        .select_from(GeoScheduleExecutionLog)
        .where(*conditions)
    ) or 0
    items = list(
        db.execute(
            select(GeoScheduleExecutionLog)
            .where(*conditions)
            .order_by(
                GeoScheduleExecutionLog.planned_fire_time.desc(),
                GeoScheduleExecutionLog.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 项目调度必须存在项目作用域：scope_type='project' 且 scope_id 非空
# （0052 后项目行分类列均 NOT NULL；其余分类行不得走项目 API 路径）
def require_project_scope_id(schedule: GeoSchedule) -> int:
    if schedule.scope_type != "project" or schedule.scope_id is None:
        raise BusinessException(message="监测调度缺少项目作用域", code=40400)
    return schedule.scope_id


# 项目调度对外输出：project_id 由通用 scope_id 映射，无旧列 fallback
def project_schedule_out(schedule: GeoSchedule) -> ScheduleOut:
    return ScheduleOut(
        id=schedule.id,
        project_id=require_project_scope_id(schedule),
        name=schedule.name,
        cron_expr=cast(str, schedule.cron_expr),
        timezone=cast(str, schedule.timezone),
        enabled=schedule.enabled,
        misfire_policy=schedule.misfire_policy,
        next_run_at=schedule.next_run_at,
        last_run_at=schedule.last_run_at,
        created_at=schedule.created_at,
        updated_at=schedule.updated_at,
    )


# 项目调度执行日志对外输出：project_id 取 scope_id，
# run_id/blocking_run_id 只认 subject_type='monitor_run' 的多态主体
def project_execution_log_out(log: GeoScheduleExecutionLog) -> ScheduleExecutionLogOut:
    return ScheduleExecutionLogOut(
        id=log.id,
        schedule_id=log.schedule_id,
        project_id=cast(int, log.scope_id),
        planned_fire_time=log.planned_fire_time,
        actual_fire_time=log.actual_fire_time,
        finished_at=log.finished_at,
        status=log.status,
        skip_reason=log.skip_reason,
        run_id=int(log.subject_id) if log.subject_type == "monitor_run" and log.subject_id else None,
        blocking_run_id=int(log.blocking_subject_id) if log.blocking_subject_type == "monitor_run" and log.blocking_subject_id else None,
        idempotency_key=log.idempotency_key,
        error_code=log.error_code,
        error_message=log.error_message,
        details_json=log.details_json,
        created_at=log.created_at,
        updated_at=log.updated_at,
    )


# 创建监测调度并计算首次 next_run_at
def create_schedule(
    db: Session, project_id: int, payload: ScheduleCreate
) -> GeoSchedule:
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
) -> GeoSchedule:
    schedule = get_schedule(db, schedule_id)
    data = payload.model_dump(exclude_unset=True)
    # 显式白名单交集：分类/作用域等通用字段即使未来进入 schema 也不可被客户端透写；
    # 显式 null 视为「不更新」并忽略，避免 setattr None 触发 NOT NULL IntegrityError
    # 后被统一误报为 40904「调度名称已存在」（错误码失真）
    data = {
        field: value
        for field, value in data.items()
        if field in PROJECT_SCHEDULE_MUTABLE_FIELDS and value is not None
    }
    if "misfire_policy" in data and data["misfire_policy"] is not None:
        data["misfire_policy"] = data["misfire_policy"].value
    for field, value in data.items():
        setattr(schedule, field, value)
    if {"cron_expr", "timezone"} & data.keys():
        validate_cron_expr(schedule.cron_expr)
        get_zoneinfo(schedule.timezone)
        schedule.next_run_at = to_store(
            _provisional_next_run(ScheduleConfigView.from_model(schedule))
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
) -> GeoSchedule:
    schedule = get_schedule(db, schedule_id)
    schedule.enabled = enabled
    if enabled:
        schedule.next_run_at = to_store(
            _provisional_next_run(ScheduleConfigView.from_model(schedule))
        )
    db.commit()
    db.refresh(schedule)
    return schedule


# 创建 schedule 触发的 MonitorRun 并启动采集
def _create_scheduled_run(
    db: Session,
    schedule: GeoSchedule,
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
        prepare_run_create,
    )
    from app.geo_monitoring.services.tenant_access import stamp_tenant_fields

    project = require_active_project(db, require_project_scope_id(schedule))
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
    run.target_scope_version = project.target_scope_version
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
    # 只更新调度上次运行时间（UTC 存储时刻）；next_run_at 由调度触发成功路径
    # 推进（Task 8：Executor 与 Actor 均不写 next_run_at，同步器权威校正）。
    schedule.last_run_at = now_store()
    if commit:
        db.commit()
        db.refresh(run)
        _start_observation_collection(db, run.id)
        db.refresh(run)
    else:
        db.flush()
    return run


# 查询同项目下“运行中”的最近一条 Run
def find_running_project_run(db: Session, project_id: int) -> MonitorRun | None:
    return db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.status.in_(RUNNING_RUN_STATUSES),
        )
        .order_by(MonitorRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


# 按 ID 加载项目（含非活动状态）；不存在或已删除返回 None
def load_project_including_inactive(db: Session, project_id: int) -> MonitorProject | None:
    project = db.get(MonitorProject, project_id)
    if project is None or project.is_deleted:
        return None
    return project


@dataclass(frozen=True, slots=True)
class MonitorPreflightResult:
    action: Literal["dispatch", "skip"]
    skip_reason: str | None = None
    blocking_run_id: int | None = None


# monitor_run 调度的只读预检（设计 §8）：项目暂停/非活动、同幂等键非失败 Run、
# 同项目运行中 Run 均跳过；查询复用已有项目/Run 索引并返回单行上限
def preflight_scheduled_monitor(
    db: Session, *, project_id: int, idempotency_key: str
) -> MonitorPreflightResult:
    project = load_project_including_inactive(db, project_id)
    if project is None:
        # 防御分支：Executor 已对缺失项目写 failed(scope_not_found)，此路径不可达
        return MonitorPreflightResult("skip", "project_inactive")
    if project.monitoring_paused:
        return MonitorPreflightResult("skip", "project_paused")
    if project.status != "active":
        return MonitorPreflightResult("skip", "project_inactive")
    existing = find_non_failed_run_by_schedule_key(db, idempotency_key)
    if existing is not None:
        return MonitorPreflightResult("skip", "running_run_exists", existing.id)
    running = find_running_project_run(db, project_id)
    if running is not None:
        return MonitorPreflightResult("skip", "running_run_exists", running.id)
    return MonitorPreflightResult("dispatch")


# 立即手动触发一次调度运行（独立幂等键）
def trigger_schedule_now(db: Session, schedule_id: int) -> MonitorRun:
    schedule = get_schedule(db, schedule_id)
    project = require_active_project(db, require_project_scope_id(schedule))
    require_monitoring_not_paused(project)
    now = now_store()
    manual_key = f"schedule:{schedule.id}:manual:{as_utc(now).isoformat()}"
    return _create_scheduled_run(
        db,
        schedule,
        idempotency_key=manual_key,
        planned_fire_time_utc=as_utc(now),
    )


# 回填执行日志的 subject 列（设计 §16.2-4）；不触碰状态/结束时间列，
# 与 Executor 终态写顺序可互换
def _backfill_monitor_subject(db: Session, execution_log_id: int, run_id: int) -> None:
    from app.scheduler.execution_store import backfill_subject

    backfill_subject(
        db,
        execution_log_id,
        subject_type="monitor_run",
        subject_id=str(run_id),
    )


# Worker 内执行被投递的 monitor_run 消息（Task 8）：重复只读预检后创建/复用
# MonitorRun 并回填执行日志 subject；竞态冲突只写领域日志并返回，不触发重试。
def execute_dispatched_monitor_run(
    session_factory,
    *,
    schedule_id: int,
    execution_log_id: int,
    planned_fire_time: datetime,
) -> MonitorRun | None:
    idempotency_key = build_idempotency_key(schedule_id, planned_fire_time)
    with session_factory() as db:
        schedule = db.get(GeoSchedule, schedule_id)
        if schedule is None or schedule.is_deleted:
            logger.warning(
                "monitor_run dispatch skipped: schedule %s not found", schedule_id
            )
            return None
        project_id = require_project_scope_id(schedule)
        # DB 级互斥（旧 fire_schedule 同款 advisory xact lock）：串行化同幂等键的
        # 「预检 + 创建 + subject 回填 + commit」事务，防止 at-least-once 下同键
        # 消息并发消费双建 MonitorRun。锁冲突说明同键正被另一 Worker 处理，
        # 重查复用已创建的 Run，不做二次创建。
        if not _try_acquire_schedule_lock(db, idempotency_key):
            existing = find_non_failed_run_by_schedule_key(db, idempotency_key)
            if existing is None:
                logger.warning(
                    "monitor_run dispatch skipped: schedule lock busy and no "
                    "existing run for key %s",
                    idempotency_key,
                )
                return None
            run = existing
            preflight_action = "skip"
            logger.warning(
                "monitor_run dispatch reused run %s after lock contention for "
                "key %s",
                run.id,
                idempotency_key,
            )
        else:
            preflight = preflight_scheduled_monitor(
                db, project_id=project_id, idempotency_key=idempotency_key
            )
            preflight_action = preflight.action
            if preflight.action == "skip":
                if (
                    preflight.skip_reason == "running_run_exists"
                    and preflight.blocking_run_id is not None
                ):
                    # 同幂等键非失败 Run 已存在（重复消息）：复用并回填，不新建；
                    # 否则为预检后出现的其他运行冲突，只写领域日志并返回。
                    existing = find_non_failed_run_by_schedule_key(
                        db, idempotency_key
                    )
                    if existing is not None:
                        run = existing
                        logger.warning(
                            "monitor_run dispatch reused existing run %s for "
                            "key %s (collection not restarted)",
                            run.id,
                            idempotency_key,
                        )
                    else:
                        logger.warning(
                            "monitor_run dispatch conflicted with running run %s",
                            preflight.blocking_run_id,
                        )
                        return None
                else:
                    logger.warning(
                        "monitor_run dispatch skipped: %s", preflight.skip_reason
                    )
                    return None
            else:
                try:
                    run = _create_scheduled_run(
                        db,
                        schedule,
                        idempotency_key=idempotency_key,
                        planned_fire_time_utc=planned_fire_time,
                        commit=False,
                    )
                except BusinessException as exc:
                    # 预检后项目状态竞态（暂停/停用/配置变化）：只写领域日志，
                    # 不触发 Broker 重试（与执行日志 success 状态保持一致）。
                    logger.warning(
                        "monitor_run dispatch aborted before run creation: %s", exc
                    )
                    return None
        _backfill_monitor_subject(db, execution_log_id, run.id)
        db.commit()
        db.refresh(run)
        # 仅新建路径启动采集；复用路径的运行已由首次创建启动（P2-4：锁冲突复用
        # 分支与 running_run_exists 复用分支一致，不重启采集，只留日志）
        if preflight_action == "dispatch":
            from app.geo_monitoring.services.runs import _start_observation_collection

            _start_observation_collection(db, run.id)
            db.refresh(run)
        return run

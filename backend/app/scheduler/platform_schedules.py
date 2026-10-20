"""十个平台调度规格与幂等迁移（Task 12，设计 §4.2/§4.3/§12.2/§16.4）。

平台调度是 ``managed_by=platform``、``tenant_id=NULL`` 的全局任务行，由
一次性、幂等的运维命令初始化（Alembic 只负责 schema 与原监测数据回填）。
本模块提供：

- :data:`PLATFORM_SCHEDULE_SPECS`：十个稳定 code 的完整规格（分类列与
  Trigger 静态默认值；Task 16 后已无旧 Settings 触发来源）；
- :func:`build_platform_task_registry` / :func:`validate_platform_task_registry`：
  生产注册表（五类业务含项目 ``monitor_run`` + 六类系统维护 = 十一个 task
  type）的构建与全量校验；
- :func:`migrate_platform_schedules`：三种模式（create-missing /
  migrate-legacy / legacy-rollback）的幂等迁移；0054 后 migrate-legacy
  抛 :class:`LegacyMigrationUnavailable`（Release A 已完成）。

写入纪律（§16.4）：所有写入先经生产 TaskRegistry、Trigger 与敏感 payload
校验；不写任何密钥；输出脱敏前后摘要；已存在有效 code 默认不覆盖；平台行
时间只由 CLI 的已落库值控制（create-missing 回退静态默认值）；软删同 code
不自动复活，冲突记入摘要并由 CLI 返回非零。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import as_utc
from app.models.schedule import GeoSchedule
from app.scheduler.task_registry import (
    InvalidTaskDefinition,
    TaskRegistry,
    register_business_task_definitions,
    register_system_maintenance_task_definitions,
    safe_error_message,
)
from app.scheduler.trigger import (
    ScheduleConfigView,
    build_schedule_trigger,
    compute_next_run_at,
)

#: 迁移支持的模式（CLI --mode 选择）。
MIGRATION_MODES = ("create-missing", "migrate-legacy", "legacy-rollback")

#: 唯一保留的旧 Settings 来源：两个系统清理任务时区仍由部署时区
#: （SCHEDULER_TIMEZONE）控制；Task 16 已删除六个旧触发键。
_SCHEDULER_TIMEZONE = "SCHEDULER_TIMEZONE"

#: create-missing 回退的已确认静态默认值（Task 16，0054 删除旧触发键后，
#: 平台行时间只由 CLI 的已落库值控制）：
#: skeleton.reconciliation / work_citation.projection_recovery 均为 60s；
#: work_citation.daily_maintenance 为 "0 4 * * *" Asia/Shanghai enabled=True。
_STATIC_SKELETON_RECONCILE_INTERVAL_SECONDS = 60
_STATIC_PROJECTION_RECOVERY_INTERVAL_SECONDS = 60
_STATIC_WORK_MAINTENANCE_CRON = "0 4 * * *"
_STATIC_WORK_MAINTENANCE_TIMEZONE = "Asia/Shanghai"


class LegacyMigrationUnavailable(RuntimeError):
    """0054 后旧触发 Settings 已删除，migrate-legacy 不再可用（Release A 已完成）。"""


@dataclass(frozen=True, slots=True)
class PlatformScheduleSpec:
    """平台任务稳定 code 的完整规格（设计 §4.2/§4.3）。

    Trigger 默认值两种来源：``cron_expr``/``timezone``/``interval_seconds``
    为固定默认（Task 16 后已无 interval/维护 的 Settings 来源）；
    ``settings_timezone`` 只保留给两个系统清理任务的部署时区来源。
    """

    code: str
    name: str
    task_class: str
    task_type: str
    trigger_type: Literal["cron", "interval"]
    cron_expr: str | None = None
    timezone: str | None = None
    interval_seconds: int | None = None
    task_payload: Mapping[str, object] = field(default_factory=dict)
    settings_timezone: str | None = None


#: 十个稳定平台 code 规格（bootstrap 的 REQUIRED_PLATFORM_SCHEDULE_CODES 与之同集合）。
PLATFORM_SCHEDULE_SPECS: tuple[PlatformScheduleSpec, ...] = (
    PlatformScheduleSpec(
        code="optimization_analysis.weekly",
        name="优化分析（每周）",
        task_class="business",
        task_type="optimization_analysis",
        trigger_type="cron",
        cron_expr="0 6 * * mon",
        timezone="Asia/Shanghai",
    ),
    PlatformScheduleSpec(
        code="skeleton_analysis.daily",
        name="骨架分析（每周）",
        task_class="business",
        task_type="skeleton_analysis",
        trigger_type="cron",
        cron_expr="0 22 * * sun",
        timezone="Asia/Shanghai",
    ),
    PlatformScheduleSpec(
        code="competitive_subscription.weekly",
        name="竞争订阅报告（每周）",
        task_class="business",
        task_type="competitive_subscription",
        trigger_type="cron",
        cron_expr="0 7 * * mon",
        timezone="Asia/Shanghai",
        task_payload={"report_type": "weekly"},
    ),
    PlatformScheduleSpec(
        code="skeleton.reconciliation",
        name="骨架调和",
        task_class="system",
        task_type="skeleton_reconciliation",
        trigger_type="interval",
        interval_seconds=_STATIC_SKELETON_RECONCILE_INTERVAL_SECONDS,
    ),
    PlatformScheduleSpec(
        code="monitoring.fact_integrity_audit",
        name="事实完整性巡检",
        task_class="system",
        task_type="fact_integrity_audit",
        trigger_type="interval",
        interval_seconds=900,
    ),
    PlatformScheduleSpec(
        code="monitoring.failed_collection_backfill",
        name="失败采集自动补录（每日）",
        task_class="system",
        task_type="failed_collection_backfill",
        trigger_type="cron",
        cron_expr="0 8 * * *",
        timezone="Asia/Shanghai",
    ),
    PlatformScheduleSpec(
        code="system.llm_failure_log_purge",
        name="LLM 失败日志清理",
        task_class="system",
        task_type="llm_failure_log_purge",
        trigger_type="cron",
        cron_expr="15 3 * * *",
        settings_timezone=_SCHEDULER_TIMEZONE,
    ),
    PlatformScheduleSpec(
        code="system.schedule_execution_log_purge",
        name="调度执行日志清理",
        task_class="system",
        task_type="schedule_execution_log_purge",
        trigger_type="cron",
        cron_expr="30 3 * * *",
        settings_timezone=_SCHEDULER_TIMEZONE,
    ),
    PlatformScheduleSpec(
        code="work_citation.projection_recovery",
        name="作品引用投影恢复",
        task_class="system",
        task_type="work_citation_projection_recovery",
        trigger_type="interval",
        interval_seconds=_STATIC_PROJECTION_RECOVERY_INTERVAL_SECONDS,
    ),
    PlatformScheduleSpec(
        code="work_citation.daily_maintenance",
        name="作品引用每日维护",
        task_class="system",
        task_type="work_citation_daily_maintenance",
        trigger_type="cron",
        cron_expr=_STATIC_WORK_MAINTENANCE_CRON,
        timezone=_STATIC_WORK_MAINTENANCE_TIMEZONE,
    ),
)


# ---------- 生产注册表构建与全量校验 ----------


def build_platform_task_registry() -> TaskRegistry:
    """生产注册表：五类业务（含项目 monitor_run）+ 六类系统维护 = 十一个 task type。

    与 ``app.scheduler.main.build_task_registry`` 完全一致；迁移命令不导入
    main（避免拉起 APScheduler 启动路径），因此在本模块内同一口径构建。
    """
    registry = TaskRegistry()
    register_business_task_definitions(registry)
    register_system_maintenance_task_definitions(registry)
    return registry


def validate_platform_task_registry(
    registry: TaskRegistry | None = None,
) -> TaskRegistry:
    """全注册表校验：十个平台 task_type + 项目 monitor_run 全部注册且 Handler 可调用。

    重复注册由 ``TaskRegistry.register`` 内建拒绝（§8）；任一缺失或 Handler
    不可调用抛 :class:`InvalidTaskDefinition`，保证迁移初始化时 11 个 task
    type 的真实进程内验证（Task 11 Important-2 验收口径）。
    """
    registry = registry if registry is not None else build_platform_task_registry()
    expected = {spec.task_type for spec in PLATFORM_SCHEDULE_SPECS} | {"monitor_run"}
    missing = expected - registry.task_types
    if missing:
        raise InvalidTaskDefinition(
            safe_error_message(
                f"platform task definitions missing: {sorted(missing)}"
            )
        )
    for task_type in expected:
        definition = registry.get_definition(task_type)
        if definition is None or not callable(definition.execute):
            raise InvalidTaskDefinition(
                safe_error_message(
                    f"task '{task_type}' has no callable execute handler"
                )
            )
    return registry


# ---------- spec 默认值解析 ----------


def _resolve_cron(spec: PlatformScheduleSpec, settings) -> tuple[str, str]:
    """固定 cron 与固定/部署时区（仅 TIMEZONE 类 Settings 来源）→ (cron_expr, timezone)。"""
    cron_expr = spec.cron_expr
    if spec.timezone is not None:
        timezone = spec.timezone
    else:
        timezone = str(getattr(settings, spec.settings_timezone))
    return cron_expr, timezone


def resolve_spec_values(spec: PlatformScheduleSpec, settings) -> dict[str, object]:
    """spec 静态默认值与当前 Settings 部署时区 → 平台行具体列值。

    不含 ``anchor_at``/``next_run_at``（由写入路径按迁移生效时刻计算）。
    Task 16 后无旧触发 Settings 来源：interval 一律取 spec 静态默认。
    """
    values: dict[str, object] = {
        "code": spec.code,
        "name": spec.name,
        "task_class": spec.task_class,
        "task_type": spec.task_type,
        "scope_type": "global",
        "scope_id": None,
        "managed_by": "platform",
        "tenant_id": None,
        "trigger_type": spec.trigger_type,
        "task_payload": dict(spec.task_payload),
        "enabled": True,
        "misfire_policy": "fire_once",
        "cron_expr": None,
        "interval_seconds": None,
        "timezone": None,
    }
    if spec.trigger_type == "interval":
        values["interval_seconds"] = spec.interval_seconds
    else:
        cron_expr, timezone = _resolve_cron(spec, settings)
        values["cron_expr"] = cron_expr
        values["timezone"] = timezone
    return values


# ---------- 行级校验与摘要 ----------


def _validate_row(
    row: GeoSchedule, registry: TaskRegistry, now: datetime
) -> datetime:
    """Trigger/注册表/payload 校验后返回 provisional next_run_at（与 Service 同源纯函数）。"""
    view = ScheduleConfigView.from_model(row)
    build_schedule_trigger(view)
    registry.resolve_and_validate(view)
    return compute_next_run_at(view, now)


_SNAPSHOT_FIELDS = (
    "id", "code", "name", "task_class", "task_type", "scope_type", "scope_id",
    "managed_by", "trigger_type", "cron_expr", "interval_seconds", "timezone",
    "anchor_at", "task_payload", "enabled", "misfire_policy", "next_run_at",
)


def _snapshot_row(row: GeoSchedule) -> dict[str, object]:
    """平台行脱敏快照：只含稳定列值与已验证的非敏感 payload（§16.4 摘要口径）。"""
    data: dict[str, object] = {}
    for field in _SNAPSHOT_FIELDS:
        value = getattr(row, field)
        if isinstance(value, datetime):
            value = as_utc(value).isoformat()
        data[field] = value
    return data


def _load_platform_rows(db: Session) -> list[GeoSchedule]:
    return list(
        db.scalars(
            select(GeoSchedule)
            .where(
                GeoSchedule.managed_by == "platform",
                GeoSchedule.is_deleted.is_(False),
            )
            .order_by(GeoSchedule.id)
        ).all()
    )


def _rows_by_code(db: Session, code: str) -> list[GeoSchedule]:
    """按 code 匹配平台行（Task 12 Minor-2 回归）。

    必须同时限定 ``managed_by='platform'``：带外非平台行（system/project）
    携平台 code 时，不得被静默视为平台行已存在，也不得被 migrate-legacy
    改写（活跃同 code 带外行受 ``uq_geo_schedule_active_code`` 部分唯一索引
    约束，迁移会以唯一键冲突响亮失败，不产生静默改写；IntegrityError 的
    优雅处理为 Task 12 quality Minor-2 独立项）。
    """
    return list(
        db.scalars(
            select(GeoSchedule)
            .where(
                GeoSchedule.code == code,
                GeoSchedule.managed_by == "platform",
            )
            .order_by(GeoSchedule.id)
        ).all()
    )


def _active_platform_codes(db: Session) -> tuple[str, ...]:
    return tuple(
        sorted(
            db.scalars(
                select(GeoSchedule.code)
                .where(
                    GeoSchedule.managed_by == "platform",
                    GeoSchedule.is_deleted.is_(False),
                    GeoSchedule.code.is_not(None),
                )
            ).all()
        )
    )


@dataclass(frozen=True, slots=True)
class MigrationSummary:
    """一次迁移执行的结果计数与脱敏前后摘要（§16.4 输出口径）。"""

    mode: str
    created: int = 0
    unchanged: int = 0
    disabled: int = 0
    platform_codes: tuple[str, ...] = ()
    rows_before: tuple[dict[str, object], ...] = ()
    rows_after: tuple[dict[str, object], ...] = ()
    conflicts: tuple[dict[str, object], ...] = ()

    def safe_dict(self) -> dict[str, object]:
        """脱敏摘要：只含稳定列值与非敏感 payload（写入前已由注册表校验）。"""
        return {
            "mode": self.mode,
            "created": self.created,
            "unchanged": self.unchanged,
            "disabled": self.disabled,
            "platform_codes": list(self.platform_codes),
            "rows_before": [dict(row) for row in self.rows_before],
            "rows_after": [dict(row) for row in self.rows_after],
            "conflicts": [dict(conflict) for conflict in self.conflicts],
        }


# ---------- 幂等迁移主体 ----------


def _insert_platform_row(
    db: Session,
    spec: PlatformScheduleSpec,
    settings,
    registry: TaskRegistry,
    now: datetime,
) -> None:
    values = resolve_spec_values(spec, settings)
    if spec.trigger_type == "interval":
        # Interval 锚点 = 迁移生效时刻（§6.1）
        values["anchor_at"] = as_utc(now)
    row = GeoSchedule(**values)
    db.add(row)
    db.flush()  # 先取得主键，再走同一套 Trigger/注册表/payload 校验
    row.next_run_at = _validate_row(row, registry, now)


def migrate_platform_schedules(
    db: Session,
    settings,
    mode: str,
    now: datetime,
) -> MigrationSummary:
    """按稳定 code 幂等初始化/迁移平台调度（§16.4）。

    三种模式：
    - ``create-missing``：只插入缺失的十个平台 code，存量行不覆盖；
    - ``migrate-legacy``：0054（Task 16）后不可用——旧触发 Settings 键已
      删除，调用抛 :class:`LegacyMigrationUnavailable`（Release A 已完成）；
    - ``legacy-rollback``：全部平台行 enabled=false、next_run_at=NULL，
      不删除调度与执行历史。

    所有写入先经生产 TaskRegistry、Trigger 与敏感 payload 校验；软删同 code
    不自动复活（避免历史行被静默复用），冲突写入 ``MigrationSummary.conflicts``，
    CLI 据此返回非零。函数内只 flush 不 commit，由调用方（CLI）决定提交。
    """
    if mode not in MIGRATION_MODES:
        raise ValueError(f"unsupported migration mode: {mode!r}")
    if mode == "migrate-legacy":
        raise LegacyMigrationUnavailable(
            "Release A 已完成：0054 已删除旧触发 Settings 键，"
            "migrate-legacy 不再可用；平台行时间只由已落库值控制"
        )
    registry = validate_platform_task_registry()
    before = tuple(_snapshot_row(row) for row in _load_platform_rows(db))

    if mode == "legacy-rollback":
        disabled = 0
        for row in _load_platform_rows(db):
            if bool(row.enabled):
                row.enabled = False
                disabled += 1
            if row.next_run_at is not None:
                row.next_run_at = None
        db.flush()
        return MigrationSummary(
            mode=mode,
            disabled=disabled,
            platform_codes=_active_platform_codes(db),
            rows_before=before,
            rows_after=tuple(_snapshot_row(row) for row in _load_platform_rows(db)),
        )

    created = unchanged = 0
    conflicts: list[dict[str, object]] = []
    for spec in PLATFORM_SCHEDULE_SPECS:
        rows = _rows_by_code(db, spec.code)
        active = [row for row in rows if not row.is_deleted]
        deleted = [row for row in rows if row.is_deleted]
        if len(active) > 1:
            conflicts.append(
                {
                    "code": spec.code,
                    "row_ids": [row.id for row in active],
                    "reason": "duplicate_active_rows",
                }
            )
            continue
        if not active:
            if deleted:
                conflicts.append(
                    {
                        "code": spec.code,
                        "row_ids": [row.id for row in deleted],
                        "reason": "soft_deleted_row_exists",
                    }
                )
                continue
            _insert_platform_row(db, spec, settings, registry, now)
            created += 1
            continue
        # 存量行：create-missing 不覆盖（migrate-legacy 已在入口拒绝、
        # legacy-rollback 已提前返回，此处只可能为 create-missing）
        unchanged += 1
    db.flush()
    return MigrationSummary(
        mode=mode,
        created=created,
        unchanged=unchanged,
        platform_codes=_active_platform_codes(db),
        rows_before=before,
        rows_after=tuple(_snapshot_row(row) for row in _load_platform_rows(db)),
        conflicts=tuple(conflicts),
    )

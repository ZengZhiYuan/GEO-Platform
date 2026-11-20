"""统一定时调度公共 ORM 模型（Release B：0053 物理改名后映射最终表名）。

本模块是调度层模型的单一事实来源，覆盖项目监测与平台维护两类任务。
0053 独立物理改名后映射最终物理表名 ``geo_schedule`` /
``geo_schedule_execution_log``；0054 已删除监测专用兼容列（schedule
``project_id``、log ``project_id/run_id/blocking_run_id``）与对应旧索引，
运行时代码与外部 API 一律只读通用 ``scope_*`` / ``subject_*`` 列。
0052 前的兼容阶段列允许 NULL（含兼容 server defaults）；0054 后
``task_payload`` / ``enabled`` / ``misfire_policy`` 已非空，其余通用列
保持可空，最终非空/检查约束（含 ``ck_geo_schedule_misfire_policy``）
由迁移在数据库层建立。
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel

JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")


class GeoSchedule(BaseModel):
    """通用调度配置：项目监测与平台维护任务共用的单一事实来源。"""

    __tablename__ = "geo_schedule"
    __table_args__ = (
        CheckConstraint(
            "misfire_policy IN ('fire_once', 'ignore')",
            name="ck_geo_schedule_misfire_policy",
        ),
        # §6.3 新索引（部分索引谓词与设计规范一致）
        Index(
            "uq_geo_schedule_active_code",
            "code",
            unique=True,
            postgresql_where=text("code IS NOT NULL AND is_deleted = false"),
            sqlite_where=text("code IS NOT NULL AND is_deleted = 0"),
        ),
        Index(
            "uq_geo_schedule_active_project_name",
            "scope_id",
            "name",
            unique=True,
            postgresql_where=text(
                "scope_type = 'project' AND scope_id IS NOT NULL "
                "AND is_deleted = false"
            ),
            sqlite_where=text(
                "scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = 0"
            ),
        ),
        Index(
            "ix_geo_schedule_sync_candidates",
            "task_type",
            "trigger_type",
            postgresql_where=text("enabled = true AND is_deleted = false"),
            sqlite_where=text("enabled = 1 AND is_deleted = 0"),
        ),
        Index(
            "ix_geo_schedule_project_enabled",
            "scope_id",
            "enabled",
            postgresql_where=text("scope_type = 'project' AND is_deleted = false"),
            sqlite_where=text("scope_type = 'project' AND is_deleted = 0"),
        ),
        Index(
            "ix_geo_schedule_class_managed_enabled",
            "task_class",
            "managed_by",
            "enabled",
        ),
    )

    code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    task_class: Mapped[str | None] = mapped_column(String(20), nullable=True)
    task_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scope_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    scope_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    managed_by: Mapped[str | None] = mapped_column(String(20), nullable=True)
    trigger_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cron_expr: Mapped[str | None] = mapped_column(String(100), nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    anchor_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    task_payload: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    misfire_policy: Mapped[str] = mapped_column(
        String(20), default="fire_once", server_default="fire_once", nullable=False
    )
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sync_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sync_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sync_error_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class GeoScheduleExecutionLog(BaseModel):
    """统一调度执行日志：调度触发结果与幂等/租约/多态引用快照。"""

    __tablename__ = "geo_schedule_execution_log"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_geo_schedule_execution_log_idempotency_key",
        ),
        CheckConstraint(
            "status IN ('started', 'success', 'skipped', 'failed')",
            name="ck_geo_schedule_execution_log_status",
        ),
        Index(
            "ix_geo_schedule_execution_log_schedule_planned",
            "schedule_id",
            "planned_fire_time",
        ),
        Index(
            "ix_geo_schedule_execution_log_planned_fire_time",
            "planned_fire_time",
        ),
        Index("ix_geo_schedule_execution_log_status", "status", "created_at"),
        # §6.5 新索引
        Index(
            "ix_geo_schedule_execution_log_scope_planned",
            "scope_id",
            text("planned_fire_time DESC"),
            text("id DESC"),
            postgresql_where=text("scope_type = 'project' AND is_deleted = false"),
            sqlite_where=text("scope_type = 'project' AND is_deleted = 0"),
        ),
        Index(
            "ix_geo_schedule_execution_log_finished",
            "finished_at",
            "id",
            postgresql_where=text("status IN ('success', 'skipped', 'failed')"),
            sqlite_where=text("status IN ('success', 'skipped', 'failed')"),
        ),
    )

    schedule_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_schedule.id", ondelete="CASCADE"),
        nullable=False,
    )
    planned_fire_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    actual_fire_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default="started",
        server_default="started",
        nullable=False,
    )
    skip_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[dict] = mapped_column(
        JSON_VALUE,
        default=dict,
        server_default=text("'{}'"),
        nullable=False,
    )
    schedule_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    task_class: Mapped[str | None] = mapped_column(String(20), nullable=True)
    task_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trigger_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    scope_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    scope_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    subject_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    subject_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    blocking_subject_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    blocking_subject_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 业务结果证据（核心业务结果监控）。新执行日志创建时写 ``pending``；
    # 旧日志保持 NULL，观测层据此区分“历史无证据”与“新任务处理中/超时”。
    # 调度日志 ``status`` 仍是投递/执行原始状态，二者不互相覆盖。
    business_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    business_finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    business_expected_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    business_error_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    business_detail: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )

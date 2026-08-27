"""geo_monitoring: Release A expand 统一定时调度表（旧物理表名上扩展）。

Revision ID: geo_monitoring_0051
Revises: geo_monitoring_0050
Create Date: 2026-08-26

Release A expand：在旧物理表 ``geo_monitor_schedule`` /
``geo_monitor_schedule_execution_log`` 上增加通用调度字段、日志快照/租约和
多态引用字段，并把旧 ``project_id`` / ``cron_expr`` / ``timezone`` 放宽为可空
（删除旧 ``timezone`` server default）。新列先允许 NULL；为兼容滚动期旧
INSERT，五个分类字段带临时 server defaults（Release B contract 再删除），
``task_payload`` 使用最终默认 ``{}``。

升级顺序固定为：增加新列 → 放宽旧列 → 删除旧 timezone default → 回填 schedule
→ 回填 execution log → 创建新索引。回填为幂等 COALESCE 表达式，可在滚动窗口
结束后重复执行。PostgreSQL 部分索引使用设计规范 §6.3/§6.5 的精确谓词。

downgrade 前检查平台/全局/Interval 数据，存在任一项时 ``RuntimeError`` 拒绝，
不静默删除平台调度或审计历史；只有纯项目监测数据才移除 0051 新列并恢复旧非空
约束。生产回滚以数据库备份/PITR 为准。

SQLite batch 路径的外键动作说明（质量审查 Important-1 复核结论）：
alembic batch 按反射结果重建外键。本仓库 0004/0018 的外键均为表级
``FOREIGN KEY (...) REFERENCES ... ON DELETE ...`` 子句（SQLAlchemy 对列级
``ForeignKey`` 也渲染为表级），SQLAlchemy 2.0.51 反射可解析 ON DELETE 动作，
实测本迁移在该栈升级/降级后四条外键（schedule.project_id CASCADE、
log.schedule_id CASCADE、log.project_id CASCADE、log.run_id SET NULL）动作均
保留；PostgreSQL 生产路径不受影响。已知平台限制：外键若以列内联
``REFERENCES`` 形式书写（非 SQLAlchemy 生成 DDL）或运行在反射不解析动作的旧
SQLAlchemy 上，batch 重建会退化为 NO ACTION；仓库外键无显式名称，同名重建
不可行，显式命名重建会生成重复外键（实验已证实），故不显式重建，由
``.superpowers/sdd/2026-08-26-unified-geo-schedule/verify-sqlite-migration.py``
断言防回归。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

try:
    from sqlalchemy.dialects import postgresql
except ImportError:  # pragma: no cover
    postgresql = None

revision = "geo_monitoring_0051"
down_revision = "geo_monitoring_0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schedule_expand_columns():
    return (
        sa.Column("code", sa.String(length=100), nullable=True),
        sa.Column("task_class", sa.String(length=20), server_default="business", nullable=True),
        sa.Column("task_type", sa.String(length=64), server_default="monitor_run", nullable=True),
        sa.Column("scope_type", sa.String(length=20), server_default="project", nullable=True),
        sa.Column("scope_id", sa.BigInteger(), nullable=True),
        sa.Column("managed_by", sa.String(length=20), server_default="project", nullable=True),
        sa.Column("trigger_type", sa.String(length=20), server_default="cron", nullable=True),
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
        sa.Column("anchor_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("task_payload", _json_type(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("sync_error_code", sa.String(length=64), nullable=True),
        sa.Column("sync_error_message", sa.Text(), nullable=True),
        sa.Column("sync_error_at", sa.DateTime(timezone=True), nullable=True),
    )


def _log_expand_columns():
    return (
        sa.Column("schedule_code", sa.String(length=100), nullable=True),
        sa.Column("task_class", sa.String(length=20), server_default="business", nullable=True),
        sa.Column("task_type", sa.String(length=64), server_default="monitor_run", nullable=True),
        sa.Column("trigger_type", sa.String(length=20), server_default="cron", nullable=True),
        sa.Column("scope_type", sa.String(length=20), server_default="project", nullable=True),
        sa.Column("scope_id", sa.BigInteger(), nullable=True),
        sa.Column("subject_type", sa.String(length=20), nullable=True),
        sa.Column("subject_id", sa.String(length=128), nullable=True),
        sa.Column("blocking_subject_type", sa.String(length=20), nullable=True),
        sa.Column("blocking_subject_id", sa.String(length=128), nullable=True),
        sa.Column("attempt_count", sa.Integer(), server_default="1", nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )


def _json_type():
    if op.get_context().dialect.name == "postgresql" and postgresql is not None:
        return postgresql.JSONB()
    return sa.JSON()

# 升级顺序固定；回填只在存在旧项目行时生效（幂等，可重复执行）。
# 固定表达式按 brief/§16.3 原文；SQLite 不支持 ::jsonb 强转，运行时替换字面量。
_SCHEDULE_BACKFILL_SQL = """
UPDATE geo_monitor_schedule
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    managed_by = COALESCE(managed_by, 'project'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    task_payload = COALESCE(task_payload, '{}'::jsonb)
WHERE project_id IS NOT NULL
"""

_LOG_BACKFILL_SQL = """
UPDATE geo_monitor_schedule_execution_log
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    subject_type = CASE WHEN run_id IS NOT NULL THEN 'monitor_run' ELSE subject_type END,
    subject_id = COALESCE(subject_id, CAST(run_id AS varchar)),
    blocking_subject_type = CASE WHEN blocking_run_id IS NOT NULL THEN 'monitor_run' ELSE blocking_subject_type END,
    blocking_subject_id = COALESCE(blocking_subject_id, CAST(blocking_run_id AS varchar)),
    attempt_count = COALESCE(attempt_count, 1)
WHERE project_id IS NOT NULL
"""

# downgrade 数据守卫（§16.5）：平台/全局/Interval 数据一律拒绝降级
_SCHEDULE_GUARD_SQL = sa.text(
    """
    SELECT COUNT(*) FROM geo_monitor_schedule
    WHERE (task_type IS NULL OR task_type <> 'monitor_run')
       OR (scope_type IS NULL OR scope_type <> 'project')
       OR (trigger_type IS NULL OR trigger_type <> 'cron')
    """
)
_LOG_GUARD_SQL = sa.text(
    """
    SELECT COUNT(*) FROM geo_monitor_schedule_execution_log
    WHERE (scope_type IS NULL OR scope_type <> 'project')
    """
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # SQLite batch 路径外键说明（见 docstring）：add_column 走原生 ALTER TABLE
        # （SQLite 3.35+，不重建表）；alter_column 需 batch 重建，外键按反射重建。
        # 本仓库 0004/0018 外键为表级 ON DELETE 子句，2.0.51 反射保留动作，实测
        # 升级后四条 FK 动作均保留；仓库外键无名，显式重建会生成重复外键，故不重建。
        with op.batch_alter_table("geo_monitor_schedule") as batch_op:
            for column in _schedule_expand_columns():
                batch_op.add_column(column)
        with op.batch_alter_table("geo_monitor_schedule_execution_log") as batch_op:
            for column in _log_expand_columns():
                batch_op.add_column(column)
        with op.batch_alter_table("geo_monitor_schedule") as batch_op:
            batch_op.alter_column(
                "project_id", existing_type=sa.BigInteger(), nullable=True
            )
            batch_op.alter_column(
                "cron_expr", existing_type=sa.String(length=100), nullable=True
            )
            batch_op.alter_column(
                "timezone",
                existing_type=sa.String(length=64),
                server_default=None,
                nullable=True,
            )
        with op.batch_alter_table("geo_monitor_schedule_execution_log") as batch_op:
            batch_op.alter_column(
                "project_id", existing_type=sa.BigInteger(), nullable=True
            )
    else:
        for column in _schedule_expand_columns():
            op.add_column("geo_monitor_schedule", column)
        for column in _log_expand_columns():
            op.add_column("geo_monitor_schedule_execution_log", column)
        op.alter_column("geo_monitor_schedule", "project_id", existing_type=sa.BigInteger(), nullable=True)
        op.alter_column("geo_monitor_schedule", "cron_expr", existing_type=sa.String(length=100), nullable=True)
        op.alter_column("geo_monitor_schedule", "timezone", existing_type=sa.String(length=64), server_default=None, nullable=True)
        op.alter_column("geo_monitor_schedule_execution_log", "project_id", existing_type=sa.BigInteger(), nullable=True)

    # 回填：schedule → execution log（幂等 COALESCE 表达式）
    schedule_backfill_sql = _SCHEDULE_BACKFILL_SQL
    if bind.dialect.name != "postgresql":
        schedule_backfill_sql = _SCHEDULE_BACKFILL_SQL.replace(
            "'{}'::jsonb", "'{}'"
        )
    op.execute(sa.text(schedule_backfill_sql))
    op.execute(sa.text(_LOG_BACKFILL_SQL))

    # 新索引（§6.3/§6.5）；PostgreSQL 使用规范精确谓词。
    # 表规模按项目数计为千级，未使用 CONCURRENTLY（消除对设计 §16.2(3) 的误读）；
    # 若未来大表生产升级，需另行评估 CONCURRENTLY 与失败重试窗口。
    op.create_index(
        "uq_geo_schedule_active_code",
        "geo_monitor_schedule",
        ["code"],
        unique=True,
        postgresql_where=sa.text("code IS NOT NULL AND is_deleted = false"),
        sqlite_where=sa.text("code IS NOT NULL AND is_deleted = 0"),
    )
    op.create_index(
        "uq_geo_schedule_active_project_name",
        "geo_monitor_schedule",
        ["scope_id", "name"],
        unique=True,
        postgresql_where=sa.text(
            "scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = false"
        ),
        sqlite_where=sa.text(
            "scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = 0"
        ),
    )
    op.create_index(
        "ix_geo_schedule_sync_candidates",
        "geo_monitor_schedule",
        ["task_type", "trigger_type"],
        postgresql_where=sa.text("enabled = true AND is_deleted = false"),
        sqlite_where=sa.text("enabled = 1 AND is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_schedule_project_enabled",
        "geo_monitor_schedule",
        ["scope_id", "enabled"],
        postgresql_where=sa.text("scope_type = 'project' AND is_deleted = false"),
        sqlite_where=sa.text("scope_type = 'project' AND is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_schedule_class_managed_enabled",
        "geo_monitor_schedule",
        ["task_class", "managed_by", "enabled"],
    )
    op.create_index(
        "ix_geo_schedule_execution_log_scope_planned",
        "geo_monitor_schedule_execution_log",
        ["scope_id", sa.text("planned_fire_time DESC"), sa.text("id DESC")],
        postgresql_where=sa.text("scope_type = 'project' AND is_deleted = false"),
        sqlite_where=sa.text("scope_type = 'project' AND is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_schedule_execution_log_finished",
        "geo_monitor_schedule_execution_log",
        ["finished_at", "id"],
        postgresql_where=sa.text("status IN ('success', 'skipped', 'failed')"),
        sqlite_where=sa.text("status IN ('success', 'skipped', 'failed')"),
    )


def _guard_platform_or_interval_data() -> None:
    bind = op.get_bind()
    # 离线 SQL 渲染（--sql）无法检查数据；数据守卫只在在线模式执行。
    if op.get_context().as_sql:
        return
    inspector = sa.inspect(bind)
    table_names = set(inspector.get_table_names())
    if "geo_monitor_schedule" in table_names:
        columns = {column["name"] for column in inspector.get_columns("geo_monitor_schedule")}
        if {"task_type", "scope_type", "trigger_type"} <= columns:
            count = bind.execute(_SCHEDULE_GUARD_SQL).scalar()
            if count:
                raise RuntimeError(
                    "0051 downgrade 拒绝回滚：检测到平台/全局/Interval 调度数据"
                    "（task_type/scope_type/trigger_type 超出纯项目 cron monitor_run"
                    " 集合，共 %s 行）。为保留平台调度与审计历史，禁止降级；"
                    "生产回滚请使用数据库备份/PITR。" % count
                )
    if "geo_monitor_schedule_execution_log" in table_names:
        columns = {
            column["name"]
            for column in inspector.get_columns("geo_monitor_schedule_execution_log")
        }
        if "scope_type" in columns:
            count = bind.execute(_LOG_GUARD_SQL).scalar()
            if count:
                raise RuntimeError(
                    "0051 downgrade 拒绝回滚：检测到全局平台任务执行历史"
                    "（执行日志 scope_type 超出纯项目集合，共 %s 行）。"
                    "为保留审计历史，禁止降级；生产回滚请使用数据库备份/PITR。"
                    % count
                )


def downgrade() -> None:
    _guard_platform_or_interval_data()

    for name in (
        "ix_geo_schedule_execution_log_finished",
        "ix_geo_schedule_execution_log_scope_planned",
        "ix_geo_schedule_class_managed_enabled",
        "ix_geo_schedule_project_enabled",
        "ix_geo_schedule_sync_candidates",
        "uq_geo_schedule_active_project_name",
        "uq_geo_schedule_active_code",
    ):
        table_name = (
            "geo_monitor_schedule_execution_log"
            if "execution_log" in name
            else "geo_monitor_schedule"
        )
        op.drop_index(name, table_name=table_name)

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # SQLite batch 重建同样按反射重建外键；升级路径保留动作（见 docstring），
        # 降级重建与升级对称，verify-sqlite-migration.py 在降级后断言 FK 动作恢复。
        with op.batch_alter_table("geo_monitor_schedule") as batch_op:
            for column in reversed(_schedule_expand_columns()):
                batch_op.drop_column(column.name)
            batch_op.alter_column(
                "project_id", existing_type=sa.BigInteger(), nullable=False
            )
            batch_op.alter_column(
                "cron_expr", existing_type=sa.String(length=100), nullable=False
            )
            batch_op.alter_column(
                "timezone",
                existing_type=sa.String(length=64),
                server_default="Asia/Shanghai",
                nullable=False,
            )
        with op.batch_alter_table("geo_monitor_schedule_execution_log") as batch_op:
            for column in reversed(_log_expand_columns()):
                batch_op.drop_column(column.name)
            batch_op.alter_column(
                "project_id", existing_type=sa.BigInteger(), nullable=False
            )
    else:
        for column in reversed(_schedule_expand_columns()):
            op.drop_column("geo_monitor_schedule", column.name)
        for column in reversed(_log_expand_columns()):
            op.drop_column("geo_monitor_schedule_execution_log", column.name)
        op.alter_column(
            "geo_monitor_schedule", "project_id",
            existing_type=sa.BigInteger(), nullable=False,
        )
        op.alter_column(
            "geo_monitor_schedule", "cron_expr",
            existing_type=sa.String(length=100), nullable=False,
        )
        op.alter_column(
            "geo_monitor_schedule", "timezone",
            existing_type=sa.String(length=64),
            server_default="Asia/Shanghai", nullable=False,
        )
        op.alter_column(
            "geo_monitor_schedule_execution_log", "project_id",
            existing_type=sa.BigInteger(), nullable=False,
        )

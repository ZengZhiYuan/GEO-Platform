"""geo_monitoring: Release B contract 最终约束与规范索引（旧物理表名上）。

Revision ID: geo_monitoring_0052
Revises: geo_monitoring_0051
Create Date: 2026-08-27

Release B contract：在 0051 通用列已回填的基础上建立最终数据完整性：

- 先重复 0051 幂等回填（滚动窗口结束后数据已稳定，重复执行无害）；
- 逐项校验八类计数必须为 0（五分类字段 NULL / scope 不一致 / trigger 互斥 /
  platform code NULL / project 行分类不一致 / 日志快照 NULL / 重复 active code /
  重复 active project name），否则 ``RuntimeError`` 且升级事务整体回滚；
- 删除五个分类字段临时 server defaults（保留 ``task_payload='{}'`` 最终默认），
  将 ``task_class/task_type/scope_type/managed_by/trigger_type``（及日志侧同名字段）
  设为 NOT NULL；
- 创建并验证最终 CHECK 约束（§6.2）与规范部分索引（§6.3/§6.5，0051 已建，
  此处按存在性验证，缺失才按同一规范补建——防御分支；离线 ``--sql`` 跳过，
  0051 已渲染过这些 DDL，保证离线渲染链仍可直接套用）；
- 删除被替代的三个旧索引（``uq_geo_monitor_schedule_project_name``、
  ``ix_geo_monitor_schedule_project_enabled``、
  ``ix_geo_schedule_execution_log_project_planned``）与仍带监测语义的约束
  （``ck_geo_monitor_schedule_misfire_policy``），删除兼容 ``project_id/run_id``
  外键但保留可空列（0051 已放宽）。物理表名保持不变（Release B 0053 再改名）。

SQLite 测试路径：batch 重建。本仓库旧外键无名，先以命名约定
``fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s`` 在反射阶段命名
（与 Task 14 实验结论一致），再按名删除；downgrade 以同一约定名重建（与升级
drop 名完全对称，可反复往返）。PostgreSQL 在线模式经 information_schema 定位
系统命名外键（``<table>_<column>_fkey``）后删除，离线 SQL 渲染直接使用该确定性
系统名。索引未使用 CONCURRENTLY（表规模按项目数计为千级，见 0051 docstring）。

downgrade 只放宽约束并恢复 Release A 所需旧索引/兼容外键/旧监测 CHECK，绝不
删除通用数据或新列；0051 已允许平台数据，因此 0052 downgrade 不带 0051 那样的
数据守卫——存在平台历史也可退回 0051。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0052"
down_revision = "geo_monitoring_0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 与 0051 同文的幂等回填（重复执行；SQLite 不支持 ::jsonb 强转，运行时替换字面量）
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

# 最终 CHECK 约束（§6.2）。scope/trigger/managed_by 用 NOT IN 逃逸分支保留
# 未来扩展类型（与 Task 14 设计一致）；task_class 白名单无逃逸，违约行在
# 约束创建阶段以响亮失败暴露。
_SCHEDULE_CHECK_CONSTRAINTS = (
    (
        "ck_geo_schedule_task_class",
        "task_class IN ('business', 'system')",
    ),
    (
        "ck_geo_schedule_scope",
        "(scope_type = 'project' AND scope_id IS NOT NULL) "
        "OR (scope_type = 'global' AND scope_id IS NULL) "
        "OR scope_type NOT IN ('project', 'global')",
    ),
    (
        "ck_geo_schedule_managed_by",
        "(managed_by = 'platform' AND code IS NOT NULL) "
        "OR (managed_by = 'project' AND scope_type = 'project' "
        "AND task_class = 'business' AND task_type = 'monitor_run' "
        "AND code IS NULL) "
        "OR managed_by NOT IN ('platform', 'project')",
    ),
    (
        "ck_geo_schedule_trigger",
        "(trigger_type = 'cron' AND cron_expr IS NOT NULL "
        "AND timezone IS NOT NULL AND interval_seconds IS NULL "
        "AND anchor_at IS NULL) "
        "OR (trigger_type = 'interval' AND interval_seconds IS NOT NULL "
        "AND interval_seconds > 0 AND anchor_at IS NOT NULL "
        "AND cron_expr IS NULL AND timezone IS NULL) "
        "OR trigger_type NOT IN ('cron', 'interval')",
    ),
    (
        "ck_geo_schedule_misfire_policy",
        "misfire_policy IN ('fire_once', 'ignore')",
    ),
)

# 分类字段：长度（SQLite/PG alter_column 的 existing_type）与 0051 临时默认
_CLASSIFICATION_LENGTHS = {
    "task_class": 20,
    "task_type": 64,
    "scope_type": 20,
    "managed_by": 20,
    "trigger_type": 20,
}
_CLASSIFICATION_DEFAULTS = {
    "task_class": "business",
    "task_type": "monitor_run",
    "scope_type": "project",
    "managed_by": "project",
    "trigger_type": "cron",
}
# 设 NOT NULL 的字段：调度五分类；日志 task/trigger/scope 分类（attempt_count
# 在 0051 已 NOT NULL，仅参与校验）
_SCHEDULE_NOT_NULL_COLUMNS = (
    "task_class",
    "task_type",
    "scope_type",
    "managed_by",
    "trigger_type",
)
_LOG_NOT_NULL_COLUMNS = ("task_class", "task_type", "trigger_type", "scope_type")

# 最终校验（brief Step 3）：每项计数必须为 0
_FINAL_VALIDATION_CHECKS = (
    (
        "五分类字段 NULL",
        """
        SELECT COUNT(*) FROM geo_monitor_schedule
        WHERE task_class IS NULL OR task_type IS NULL OR scope_type IS NULL
           OR managed_by IS NULL OR trigger_type IS NULL
        """,
    ),
    (
        "scope 不一致",
        """
        SELECT COUNT(*) FROM geo_monitor_schedule
        WHERE (scope_type = 'project' AND scope_id IS NULL)
           OR (scope_type = 'global' AND scope_id IS NOT NULL)
        """,
    ),
    (
        "trigger 互斥不一致",
        """
        SELECT COUNT(*) FROM geo_monitor_schedule
        WHERE (trigger_type = 'cron' AND (cron_expr IS NULL OR timezone IS NULL
              OR interval_seconds IS NOT NULL OR anchor_at IS NOT NULL))
           OR (trigger_type = 'interval' AND (interval_seconds IS NULL
              OR interval_seconds <= 0 OR anchor_at IS NULL
              OR cron_expr IS NOT NULL OR timezone IS NOT NULL))
        """,
    ),
    (
        "platform code NULL",
        """
        SELECT COUNT(*) FROM geo_monitor_schedule
        WHERE managed_by = 'platform' AND code IS NULL
        """,
    ),
    (
        "project 行分类不一致",
        """
        SELECT COUNT(*) FROM geo_monitor_schedule
        WHERE managed_by = 'project' AND NOT (
            scope_type = 'project' AND task_class = 'business'
            AND task_type = 'monitor_run' AND code IS NULL
        )
        """,
    ),
    (
        "日志快照 NULL",
        """
        SELECT COUNT(*) FROM geo_monitor_schedule_execution_log
        WHERE task_class IS NULL OR task_type IS NULL OR trigger_type IS NULL
           OR scope_type IS NULL OR attempt_count IS NULL
        """,
    ),
    (
        "重复 active code",
        """
        SELECT COUNT(*) FROM (
            SELECT code FROM geo_monitor_schedule
            WHERE code IS NOT NULL AND is_deleted = false
            GROUP BY code HAVING COUNT(*) > 1
        ) dup
        """,
    ),
    (
        "重复 active project name",
        """
        SELECT COUNT(*) FROM (
            SELECT scope_id, name FROM geo_monitor_schedule
            WHERE scope_type = 'project' AND scope_id IS NOT NULL
              AND is_deleted = false
            GROUP BY scope_id, name HAVING COUNT(*) > 1
        ) dup
        """,
    ),
)

# 规范索引（§6.3/§6.5）：0051 已创建，此处在线验证存在性，缺失按同一规范补建。
# ix_geo_schedule_execution_log_schedule_planned 为 0018 遗留，同样验证存在。
_GENERIC_INDEX_SPECS = (
    {
        "name": "uq_geo_schedule_active_code",
        "table_name": "geo_monitor_schedule",
        "columns": ["code"],
        "unique": True,
        "postgresql_where": sa.text("code IS NOT NULL AND is_deleted = false"),
        "sqlite_where": sa.text("code IS NOT NULL AND is_deleted = 0"),
    },
    {
        "name": "uq_geo_schedule_active_project_name",
        "table_name": "geo_monitor_schedule",
        "columns": ["scope_id", "name"],
        "unique": True,
        "postgresql_where": sa.text(
            "scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = false"
        ),
        "sqlite_where": sa.text(
            "scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = 0"
        ),
    },
    {
        "name": "ix_geo_schedule_sync_candidates",
        "table_name": "geo_monitor_schedule",
        "columns": ["task_type", "trigger_type"],
        "postgresql_where": sa.text("enabled = true AND is_deleted = false"),
        "sqlite_where": sa.text("enabled = 1 AND is_deleted = 0"),
    },
    {
        "name": "ix_geo_schedule_project_enabled",
        "table_name": "geo_monitor_schedule",
        "columns": ["scope_id", "enabled"],
        "postgresql_where": sa.text("scope_type = 'project' AND is_deleted = false"),
        "sqlite_where": sa.text("scope_type = 'project' AND is_deleted = 0"),
    },
    {
        "name": "ix_geo_schedule_class_managed_enabled",
        "table_name": "geo_monitor_schedule",
        "columns": ["task_class", "managed_by", "enabled"],
    },
    {
        "name": "ix_geo_schedule_execution_log_schedule_planned",
        "table_name": "geo_monitor_schedule_execution_log",
        "columns": ["schedule_id", "planned_fire_time"],
    },
    {
        "name": "ix_geo_schedule_execution_log_scope_planned",
        "table_name": "geo_monitor_schedule_execution_log",
        "columns": ["scope_id", sa.text("planned_fire_time DESC"), sa.text("id DESC")],
        "postgresql_where": sa.text("scope_type = 'project' AND is_deleted = false"),
        "sqlite_where": sa.text("scope_type = 'project' AND is_deleted = 0"),
    },
    {
        "name": "ix_geo_schedule_execution_log_finished",
        "table_name": "geo_monitor_schedule_execution_log",
        "columns": ["finished_at", "id"],
        "postgresql_where": sa.text("status IN ('success', 'skipped', 'failed')"),
        "sqlite_where": sa.text("status IN ('success', 'skipped', 'failed')"),
    },
)

# 被替代的旧索引（§16.2/§16.5：Release A 旧查询路径由新规范索引承担）
_DROPPED_OLD_INDEXES = (
    ("uq_geo_monitor_schedule_project_name", "geo_monitor_schedule"),
    ("ix_geo_monitor_schedule_project_enabled", "geo_monitor_schedule"),
    (
        "ix_geo_schedule_execution_log_project_planned",
        "geo_monitor_schedule_execution_log",
    ),
)

# 兼容 project_id/run_id 外键（保留可空列，仅删除约束；downgrade 恢复）
_DROPPED_COMPATIBILITY_FKS = (
    ("geo_monitor_schedule", "project_id"),
    ("geo_monitor_schedule_execution_log", "project_id"),
    ("geo_monitor_schedule_execution_log", "run_id"),
)

# SQLite batch 反射命名约定：无名外键按 <table>_<column>_<referred> 命名后删除
_SQLITE_NAMING_CONVENTION = {
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
}


def _validate_final_counts(bind) -> None:
    violations = []
    for label, sql in _FINAL_VALIDATION_CHECKS:
        count = bind.execute(sa.text(sql)).scalar()
        if count:
            violations.append(f"{label}：{count} 行")
    if violations:
        raise RuntimeError(
            "0052 契约校验未通过，升级中止（事务回滚）：" + "；".join(violations)
        )


def _drop_fk_postgresql(table_name: str, column: str) -> None:
    """PostgreSQL 外键删除：在线经 information_schema 定位，离线用系统名渲染。

    表所在 schema 用 ``current_schema()``（与 0044 对 ``sc_geo`` search_path 的
    强制断言一致），不得硬编码 ``public``——生产连接 search_path 为 ``sc_geo``，
    硬编码会使 FK 定位静默落空、删除被跳过，进而破坏 0052→0051 的回滚闸门
    （downgrade 重建同名约束时因约束仍在而报错）。在线定位不到即为异常，
    显式报错并整体回滚，不做静默跳过。
    """
    if op.get_context().as_sql:
        name = f"{table_name}_{column}_fkey"
    else:
        bind = op.get_bind()
        name = bind.execute(
            sa.text(
                """
                SELECT tc.constraint_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.constraint_schema = kcu.constraint_schema
                WHERE tc.table_schema = current_schema()
                  AND tc.table_name = :table_name
                  AND tc.constraint_type = 'FOREIGN KEY'
                  AND kcu.column_name = :column
                """
            ),
            {"table_name": table_name, "column": column},
        ).scalar_one_or_none()
    if name is None:
        raise RuntimeError(
            "0052 未找到兼容外键约束，无法按名删除："
            f"{table_name}.{column}（current_schema={op.get_bind().execute(sa.text('SELECT current_schema()')).scalar_one()}；"
            "请确认连接 search_path 指向表所在 schema，生产应为 sc_geo）"
        )
    op.drop_constraint(name, table_name, type_="foreignkey")


def _ensure_generic_indexes(bind) -> None:
    inspector = sa.inspect(bind)
    existing = set()
    for table_name in ("geo_monitor_schedule", "geo_monitor_schedule_execution_log"):
        existing.update(index["name"] for index in inspector.get_indexes(table_name))
    for spec in _GENERIC_INDEX_SPECS:
        if spec["name"] not in existing:
            op.create_index(
                spec["name"],
                spec["table_name"],
                spec["columns"],
                unique=spec.get("unique", False),
                postgresql_where=spec.get("postgresql_where"),
                sqlite_where=spec.get("sqlite_where"),
            )


def _recreate_legacy_indexes() -> None:
    """downgrade：恢复 Release A 所需旧索引（与 0050 期 0004/0018/0039 同形）。"""
    op.create_index(
        "uq_geo_monitor_schedule_project_name",
        "geo_monitor_schedule",
        ["project_id", "name"],
        unique=True,
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_monitor_schedule_project_enabled",
        "geo_monitor_schedule",
        ["project_id", "enabled"],
    )
    op.create_index(
        "ix_geo_schedule_execution_log_project_planned",
        "geo_monitor_schedule_execution_log",
        ["project_id", "planned_fire_time"],
    )


def _apply_sqlite_contract() -> None:
    with op.batch_alter_table(
        "geo_monitor_schedule",
        naming_convention=_SQLITE_NAMING_CONVENTION,
    ) as batch_op:
        for column in _SCHEDULE_NOT_NULL_COLUMNS:
            batch_op.alter_column(
                column,
                existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
                server_default=None,
                nullable=False,
            )
        for name, condition in _SCHEDULE_CHECK_CONSTRAINTS:
            batch_op.create_check_constraint(name, condition)
        batch_op.drop_constraint(
            "ck_geo_monitor_schedule_misfire_policy", type_="check"
        )
        batch_op.drop_constraint(
            "fk_geo_monitor_schedule_project_id_geo_monitor_project",
            type_="foreignkey",
        )
    with op.batch_alter_table(
        "geo_monitor_schedule_execution_log",
        naming_convention=_SQLITE_NAMING_CONVENTION,
    ) as batch_op:
        for column in _LOG_NOT_NULL_COLUMNS:
            batch_op.alter_column(
                column,
                existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
                server_default=None,
                nullable=False,
            )
        batch_op.drop_constraint(
            "fk_geo_monitor_schedule_execution_log_project_id_geo_monitor_project",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "fk_geo_monitor_schedule_execution_log_run_id_geo_monitor_run",
            type_="foreignkey",
        )


def _apply_postgresql_contract() -> None:
    for column in _SCHEDULE_NOT_NULL_COLUMNS:
        op.alter_column(
            "geo_monitor_schedule",
            column,
            existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
            server_default=None,
            nullable=False,
        )
    for name, condition in _SCHEDULE_CHECK_CONSTRAINTS:
        op.create_check_constraint(name, "geo_monitor_schedule", condition)
    op.drop_constraint(
        "ck_geo_monitor_schedule_misfire_policy",
        "geo_monitor_schedule",
        type_="check",
    )
    for column in _LOG_NOT_NULL_COLUMNS:
        op.alter_column(
            "geo_monitor_schedule_execution_log",
            column,
            existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
            server_default=None,
            nullable=False,
        )
    for table_name, column in _DROPPED_COMPATIBILITY_FKS:
        _drop_fk_postgresql(table_name, column)


def upgrade() -> None:
    bind = op.get_bind()

    # 1. 重复 0051 幂等回填（滚动窗口结束后数据稳定，重复执行无害）
    schedule_backfill_sql = _SCHEDULE_BACKFILL_SQL
    if bind.dialect.name != "postgresql":
        schedule_backfill_sql = schedule_backfill_sql.replace(
            "'{}'::jsonb", "'{}'"
        )
    op.execute(sa.text(schedule_backfill_sql))
    op.execute(sa.text(_LOG_BACKFILL_SQL))

    # 2. 最终校验（仅在线；离线 --sql 无法查询数据，直接渲染后续 DDL）
    if not op.get_context().as_sql:
        _validate_final_counts(bind)

    # 3. 删除临时默认、设 NOT NULL、建最终 CHECK、删旧监测 CHECK 与兼容外键
    if bind.dialect.name == "sqlite":
        _apply_sqlite_contract()
    else:
        _apply_postgresql_contract()

    # 4. 规范索引存在性验证，缺失补建（在线）；离线由 0051 已渲染的 DDL 覆盖
    if not op.get_context().as_sql:
        _ensure_generic_indexes(bind)

    # 5. 删除被替代的旧索引
    for name, table_name in _DROPPED_OLD_INDEXES:
        op.drop_index(name, table_name=table_name)


def downgrade() -> None:
    """只放宽约束/恢复 Release A 所需旧索引与兼容外键，绝不删除通用数据。

    0051 已允许平台数据，故无需 0051 那样的平台/全局/Interval 数据守卫。
    """
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(
            "geo_monitor_schedule",
            naming_convention=_SQLITE_NAMING_CONVENTION,
        ) as batch_op:
            for name, _ in _SCHEDULE_CHECK_CONSTRAINTS:
                batch_op.drop_constraint(name, type_="check")
            batch_op.create_check_constraint(
                "ck_geo_monitor_schedule_misfire_policy",
                "misfire_policy IN ('fire_once', 'ignore')",
            )
            for column in _SCHEDULE_NOT_NULL_COLUMNS:
                batch_op.alter_column(
                    column,
                    existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
                    server_default=_CLASSIFICATION_DEFAULTS[column],
                    nullable=True,
                )
            batch_op.create_foreign_key(
                "fk_geo_monitor_schedule_project_id_geo_monitor_project",
                "geo_monitor_project",
                ["project_id"],
                ["id"],
                ondelete="CASCADE",
            )
        with op.batch_alter_table(
            "geo_monitor_schedule_execution_log",
            naming_convention=_SQLITE_NAMING_CONVENTION,
        ) as batch_op:
            for column in _LOG_NOT_NULL_COLUMNS:
                batch_op.alter_column(
                    column,
                    existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
                    server_default=_CLASSIFICATION_DEFAULTS[column],
                    nullable=True,
                )
            batch_op.create_foreign_key(
                "fk_geo_monitor_schedule_execution_log_project_id_geo_monitor_project",
                "geo_monitor_project",
                ["project_id"],
                ["id"],
                ondelete="CASCADE",
            )
            batch_op.create_foreign_key(
                "fk_geo_monitor_schedule_execution_log_run_id_geo_monitor_run",
                "geo_monitor_run",
                ["run_id"],
                ["id"],
                ondelete="SET NULL",
            )
    else:
        for name, _ in _SCHEDULE_CHECK_CONSTRAINTS:
            op.drop_constraint(name, "geo_monitor_schedule", type_="check")
        op.create_check_constraint(
            "ck_geo_monitor_schedule_misfire_policy",
            "geo_monitor_schedule",
            "misfire_policy IN ('fire_once', 'ignore')",
        )
        for column in _SCHEDULE_NOT_NULL_COLUMNS:
            op.alter_column(
                "geo_monitor_schedule",
                column,
                existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
                server_default=_CLASSIFICATION_DEFAULTS[column],
                nullable=True,
            )
        for column in _LOG_NOT_NULL_COLUMNS:
            op.alter_column(
                "geo_monitor_schedule_execution_log",
                column,
                existing_type=sa.String(length=_CLASSIFICATION_LENGTHS[column]),
                server_default=_CLASSIFICATION_DEFAULTS[column],
                nullable=True,
            )
        op.create_foreign_key(
            "geo_monitor_schedule_project_id_fkey",
            "geo_monitor_schedule",
            "geo_monitor_project",
            ["project_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_foreign_key(
            "geo_monitor_schedule_execution_log_project_id_fkey",
            "geo_monitor_schedule_execution_log",
            "geo_monitor_project",
            ["project_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_foreign_key(
            "geo_monitor_schedule_execution_log_run_id_fkey",
            "geo_monitor_schedule_execution_log",
            "geo_monitor_run",
            ["run_id"],
            ["id"],
            ondelete="SET NULL",
        )

    _recreate_legacy_indexes()

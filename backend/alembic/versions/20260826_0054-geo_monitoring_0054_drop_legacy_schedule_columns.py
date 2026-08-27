"""geo_monitoring: Release B cleanup 删除监测专用兼容列。

Revision ID: geo_monitoring_0054
Revises: geo_monitoring_0053
Create Date: 2026-08-27

Task 16 cleanup：稳定观察后删除 schedule 的 ``project_id`` 与 execution log
的 ``project_id/run_id/blocking_run_id`` 兼容列（0052 已删除对应外键约束并
建立通用 ``scope_*/subject_*`` 多态列；0053 物理改名完成）。upgrade 先做
可审计数据校验，全部通过才删列：

- 所有 ``scope_type='project'`` 的 schedule 行 ``scope_id`` 非空；
- schedule 旧 ``project_id`` 与 ``scope_id`` 一致（project 行两者相等，
  非 project 行旧 ``project_id`` 必须为 NULL）；
- 所有非空 ``run_id`` / ``blocking_run_id`` 已正确映射到
  ``subject_*`` / ``blocking_subject_*``（``subject_type='monitor_run'``
  且 ``subject_id`` 非空且 CAST 后等于该 run id）。

任一不一致即 ``RuntimeError`` 且升级事务整体回滚（生产先修数据再升级）。
校验只在线执行；离线 ``--sql`` 直接渲染 DDL（与 0052 同模式）。

downgrade 只重建可空兼容列并从通用列确定性回填，绝不删除通用数据：
- ``scope_type='project'`` → ``project_id = scope_id``（其余保持 NULL）；
- ``subject_type='monitor_run'`` → ``run_id = CAST(subject_id AS BIGINT)``；
- ``blocking_subject_type='monitor_run'`` → ``blocking_run_id`` 同理；
- 全局/平台与其他 subject 类型保持 NULL，不产生伪造的监测引用。

SQLite batch 重建保留全部行与 id；PostgreSQL ``DROP/ADD COLUMN`` 不重建表。
0054 之后运行时代码与外部 API 一律只读通用列（``project_id`` 由
``scope_id`` 映射，``run_id`` 仅从 ``monitor_run`` 主体映射）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0054"
down_revision = "geo_monitoring_0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 最终校验（brief Step 3）：每项计数必须为 0；CAST 在 SQLite/PG 均可解析
# （SQLite 对未知 CAST 类型名按列类型声明解析，BIGINT 含 INT 取 INTEGER 亲和）。
_FINAL_VALIDATION_CHECKS = (
    (
        "project 行 scope_id 缺失",
        """
        SELECT COUNT(*) FROM geo_schedule
        WHERE scope_type = 'project' AND scope_id IS NULL
        """,
    ),
    (
        "旧 project_id 与 scope_id 不一致",
        """
        SELECT COUNT(*) FROM geo_schedule
        WHERE scope_type = 'project'
          AND project_id IS NOT NULL AND project_id <> scope_id
        """,
    ),
    (
        "非 project 行残留 project_id",
        """
        SELECT COUNT(*) FROM geo_schedule
        WHERE scope_type <> 'project' AND project_id IS NOT NULL
        """,
    ),
    (
        "run_id 未映射到 subject_*",
        """
        SELECT COUNT(*) FROM geo_schedule_execution_log
        WHERE run_id IS NOT NULL AND NOT (
            subject_type = 'monitor_run' AND subject_id IS NOT NULL
            AND CAST(subject_id AS BIGINT) = run_id
        )
        """,
    ),
    (
        "blocking_run_id 未映射到 blocking_subject_*",
        """
        SELECT COUNT(*) FROM geo_schedule_execution_log
        WHERE blocking_run_id IS NOT NULL AND NOT (
            blocking_subject_type = 'monitor_run'
            AND blocking_subject_id IS NOT NULL
            AND CAST(blocking_subject_id AS BIGINT) = blocking_run_id
        )
        """,
    ),
)

# 删除的兼容列（0052 已删除其外键与旧索引，drop 无附带对象）
_DROPPED_SCHEDULE_COLUMNS = ("project_id",)
_DROPPED_LOG_COLUMNS = ("project_id", "run_id", "blocking_run_id")

# downgrade 确定性回填（只回填可解析的监测引用，其余保持 NULL）
_BACKFILL_SCHEDULE_PROJECT_ID = """
UPDATE geo_schedule
SET project_id = scope_id
WHERE scope_type = 'project' AND scope_id IS NOT NULL
"""

_BACKFILL_LOG_PROJECT_ID = """
UPDATE geo_schedule_execution_log
SET project_id = scope_id
WHERE scope_type = 'project' AND scope_id IS NOT NULL
"""

_BACKFILL_LOG_RUN_ID = """
UPDATE geo_schedule_execution_log
SET run_id = CAST(subject_id AS BIGINT)
WHERE subject_type = 'monitor_run' AND subject_id IS NOT NULL
"""

_BACKFILL_LOG_BLOCKING_RUN_ID = """
UPDATE geo_schedule_execution_log
SET blocking_run_id = CAST(blocking_subject_id AS BIGINT)
WHERE blocking_subject_type = 'monitor_run' AND blocking_subject_id IS NOT NULL
"""


def _validate_cleanup_invariants() -> None:
    bind = op.get_bind()
    # 离线 SQL 渲染（--sql）无法检查数据；数据校验只在在线模式执行。
    if op.get_context().as_sql:
        return
    violations = []
    for label, sql in _FINAL_VALIDATION_CHECKS:
        count = bind.execute(sa.text(sql)).scalar()
        if count:
            violations.append(f"{label}：{count} 行")
    if violations:
        raise RuntimeError(
            "0054 清理校验未通过，升级中止（事务回滚）：" + "；".join(violations)
        )


def _drop_columns_sqlite() -> None:
    with op.batch_alter_table("geo_schedule") as batch_op:
        for column in _DROPPED_SCHEDULE_COLUMNS:
            batch_op.drop_column(column)
    with op.batch_alter_table("geo_schedule_execution_log") as batch_op:
        for column in _DROPPED_LOG_COLUMNS:
            batch_op.drop_column(column)


def _drop_columns_postgresql() -> None:
    for column in _DROPPED_SCHEDULE_COLUMNS:
        op.drop_column("geo_schedule", column)
    for column in _DROPPED_LOG_COLUMNS:
        op.drop_column("geo_schedule_execution_log", column)


def _add_columns_sqlite() -> None:
    with op.batch_alter_table("geo_schedule") as batch_op:
        batch_op.add_column(sa.Column("project_id", sa.BigInteger(), nullable=True))
    with op.batch_alter_table("geo_schedule_execution_log") as batch_op:
        for column in _DROPPED_LOG_COLUMNS:
            batch_op.add_column(sa.Column(column, sa.BigInteger(), nullable=True))


def _add_columns_postgresql() -> None:
    op.add_column("geo_schedule", sa.Column("project_id", sa.BigInteger(), nullable=True))
    for column in _DROPPED_LOG_COLUMNS:
        op.add_column(
            "geo_schedule_execution_log",
            sa.Column(column, sa.BigInteger(), nullable=True),
        )


def upgrade() -> None:
    bind = op.get_bind()
    _validate_cleanup_invariants()
    if bind.dialect.name == "sqlite":
        _drop_columns_sqlite()
    else:
        _drop_columns_postgresql()


def downgrade() -> None:
    """重建可空兼容列并确定性回填；绝不删除通用数据（brief Step 3 downgrade 语义）。"""
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        _add_columns_sqlite()
    else:
        _add_columns_postgresql()
    op.execute(sa.text(_BACKFILL_SCHEDULE_PROJECT_ID))
    op.execute(sa.text(_BACKFILL_LOG_PROJECT_ID))
    op.execute(sa.text(_BACKFILL_LOG_RUN_ID))
    op.execute(sa.text(_BACKFILL_LOG_BLOCKING_RUN_ID))

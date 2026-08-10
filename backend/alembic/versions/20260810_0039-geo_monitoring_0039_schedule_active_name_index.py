"""Replace the plain unique (project_id, name) index with a partial unique index on active rows.

monitor-setup 频次替换在软删除旧调度后插入同名新行：普通唯一索引会让该重建失败。
改为仅对 is_deleted=false 的有效行唯一，旧行可保留调度执行日志且不参与名称唯一性。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0039"
down_revision = "geo_monitoring_0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(
        "uq_geo_monitor_schedule_project_name",
        table_name="geo_monitor_schedule",
    )
    op.create_index(
        "uq_geo_monitor_schedule_project_name",
        "geo_monitor_schedule",
        ["project_id", "name"],
        unique=True,
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )


def downgrade() -> None:
    # 安全守卫：部分唯一索引期间发生的同名替换会在有效行之外留下历史软删除行，
    # 或叠加多条历史行。恢复全量唯一索引前必须按全部行检查 (project_id, name) 重复，
    # 否则重建索引会直接抛唯一约束错误而非受控拒绝。
    conn = op.get_bind()
    duplicate_groups = conn.execute(
        sa.text(
            """
            SELECT project_id, name
            FROM geo_monitor_schedule
            GROUP BY project_id, name
            HAVING COUNT(*) > 1
            """
        )
    ).fetchall()
    if duplicate_groups:
        raise RuntimeError(
            "存在同项目同名称的多条调度行（有效行或历史软删除行），无法安全恢复"
            "普通唯一索引；请先处置历史数据（迁移或清理）后重试 downgrade。"
        )
    op.drop_index(
        "uq_geo_monitor_schedule_project_name",
        table_name="geo_monitor_schedule",
    )
    op.create_index(
        "uq_geo_monitor_schedule_project_name",
        "geo_monitor_schedule",
        ["project_id", "name"],
        unique=True,
    )

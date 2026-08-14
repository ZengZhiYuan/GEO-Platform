"""geo_generate: combo_failed + geo_skeleton_task.

Revision ID: geo_generate_0007
Revises: geo_monitoring_0042
Create Date: 2026-08-13

- geo_skeleton_analysis_run 新增 combo_failed（默认 0）及完整计数 check
- 新建 geo_skeleton_task（分类/组合子任务），无数据库外键
- online 升级若存在 pending/running 骨架 run 则拒绝
- 历史终态 run 不回填 task 行，combo_skipped 保持原值

downgrade 会删除 geo_skeleton_task 并丢掉 combo_failed 粒度；
不会恢复从未存在过的 combo_succeeded+combo_skipped<=combo_total 约束。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0007"
down_revision = "geo_monitoring_0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

COUNTERS_CHECK = (
    "source_count >= 0 AND url_total >= 0 AND url_classified >= 0"
    " AND url_classification_failed >= 0"
    " AND url_classified + url_classification_failed <= url_total"
    " AND combo_total >= 0 AND combo_succeeded >= 0"
    " AND combo_skipped >= 0 AND combo_failed >= 0"
    " AND combo_succeeded + combo_skipped + combo_failed <= combo_total"
)


def _refuse_in_progress_runs() -> None:
    """online 拒绝 pending/running；offline --sql 不读查询结果。"""
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0007 skips pending/running run guard in offline SQL mode; "
            "run this migration online to refuse in-progress skeleton runs."
        )
        return

    count = op.get_bind().execute(
        sa.text(
            "SELECT COUNT(*) FROM geo_skeleton_analysis_run "
            "WHERE is_deleted = :not_deleted "
            "AND status IN ('pending', 'running')"
        ),
        {"not_deleted": False},
    ).scalar()
    if count:
        raise RuntimeError(
            f"geo_generate_0007 拒绝升级：存在 {count} 条 pending/running 骨架分析 run。"
            "请先停止旧 analyze_skeleton_run 消费者并等待非终态 run 结束。"
        )


def _alter_run_table(*, upgrade_direction: bool) -> None:
    with op.batch_alter_table("geo_skeleton_analysis_run") as batch_op:
        if upgrade_direction:
            batch_op.add_column(
                sa.Column(
                    "combo_failed",
                    sa.Integer(),
                    server_default="0",
                    nullable=False,
                )
            )
            batch_op.create_check_constraint(
                "ck_geo_skeleton_analysis_run_counters",
                COUNTERS_CHECK,
            )
            return
        batch_op.drop_constraint(
            "ck_geo_skeleton_analysis_run_counters", type_="check"
        )
        batch_op.drop_column("combo_failed")


def _create_skeleton_task_table() -> None:
    op.create_table(
        "geo_skeleton_task",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_deleted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("normalized_domain", sa.String(length=255), nullable=False),
        sa.Column("article_type_code", sa.String(length=64), nullable=True),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("article_type_name", sa.String(length=64), nullable=True),
        sa.Column("input_snapshot", JSON_VALUE, nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.SmallInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "dispatch_attempt_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_dispatch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_summary", JSON_VALUE, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('classification','combo')",
            name="ck_geo_skeleton_task_kind",
        ),
        sa.CheckConstraint(
            "(kind = 'classification' AND article_type_code IS NULL)"
            " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
            name="ck_geo_skeleton_task_article_type_by_kind",
        ),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_skeleton_task_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_geo_skeleton_task_classification_domain",
        "geo_skeleton_task",
        ["run_id", "normalized_domain"],
        unique=True,
        postgresql_where=sa.text("kind = 'classification' AND is_deleted = false"),
        sqlite_where=sa.text("kind = 'classification' AND is_deleted = 0"),
    )
    op.create_index(
        "uq_geo_skeleton_task_combo_domain_type",
        "geo_skeleton_task",
        ["run_id", "normalized_domain", "article_type_code"],
        unique=True,
        postgresql_where=sa.text("kind = 'combo' AND is_deleted = false"),
        sqlite_where=sa.text("kind = 'combo' AND is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_skeleton_task_run_kind_status",
        "geo_skeleton_task",
        ["run_id", "kind", "status", "id"],
    )
    op.create_index(
        "ix_geo_skeleton_task_dispatch_due",
        "geo_skeleton_task",
        ["status", "next_dispatch_at", "id"],
    )
    op.create_index(
        "ix_geo_skeleton_task_lease_due",
        "geo_skeleton_task",
        ["status", "lease_expires_at", "id"],
    )
    op.create_index(
        "ix_geo_skeleton_task_tenant_project",
        "geo_skeleton_task",
        ["tenant_id", "project_id"],
    )


def upgrade() -> None:
    _refuse_in_progress_runs()
    _alter_run_table(upgrade_direction=True)
    _create_skeleton_task_table()


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_task_tenant_project", table_name="geo_skeleton_task"
    )
    op.drop_index(
        "ix_geo_skeleton_task_lease_due", table_name="geo_skeleton_task"
    )
    op.drop_index(
        "ix_geo_skeleton_task_dispatch_due", table_name="geo_skeleton_task"
    )
    op.drop_index(
        "ix_geo_skeleton_task_run_kind_status", table_name="geo_skeleton_task"
    )
    op.drop_index(
        "uq_geo_skeleton_task_combo_domain_type", table_name="geo_skeleton_task"
    )
    op.drop_index(
        "uq_geo_skeleton_task_classification_domain",
        table_name="geo_skeleton_task",
    )
    op.drop_table("geo_skeleton_task")
    _alter_run_table(upgrade_direction=False)

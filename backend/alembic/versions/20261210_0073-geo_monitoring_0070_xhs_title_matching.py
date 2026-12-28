"""geo_monitoring: 指定项目小红书作品引用标题匹配。

Revision ID: geo_monitoring_0070
Revises: geo_monitoring_0069
Create Date: 2026-12-10

- ``geo_tracked_work`` / ``geo_observation_citation`` 新增可空
  ``title_match_value`` TEXT：标题整理派生值；原 ``title`` 仍是事实，不修改；
- ``geo_work_citation_project_projection_state`` 新增匹配控制字段
  ``matching_policy_code``（url_v1/xhs_title_v1）、``matching_generation``、
  ``matching_published_generation``，旧行按 ``url_v1/0/0`` 初始化；
- 新增标题前缀部分索引，只帮助查找；匹配和唯一性仍比较完整标题；
- 结构迁移阶段不做大表标题回填；历史派生值由回填脚本分批补齐；
- 通用投影版本保持 2，通过项目匹配规则与代次区分新口径；
- PostgreSQL 使用并发建索引；downgrade 只删除本迁移对象，生产默认不 downgrade。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0070"
down_revision = "geo_monitoring_0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WORK_TABLE = "geo_tracked_work"
CITATION_TABLE = "geo_observation_citation"
PROJECT_STATE_TABLE = "geo_work_citation_project_projection_state"

WORK_TITLE_INDEX = "ix_geo_tracked_work_project_title_match"
CITATION_TITLE_INDEX = "ix_geo_observation_citation_title_match_observation"

_MATCHING_CHECKS = (
    (
        "ck_geo_work_citation_project_state_matching_policy",
        "matching_policy_code IN ('url_v1', 'xhs_title_v1')",
    ),
    (
        "ck_geo_work_citation_project_state_matching_generation",
        "matching_generation >= 0",
    ),
    (
        "ck_geo_work_citation_project_state_matching_published",
        "matching_published_generation >= 0 "
        "AND matching_published_generation <= matching_generation",
    ),
)


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _add_columns() -> None:
    op.add_column(
        WORK_TABLE, sa.Column("title_match_value", sa.Text(), nullable=True)
    )
    op.add_column(
        CITATION_TABLE, sa.Column("title_match_value", sa.Text(), nullable=True)
    )
    op.add_column(
        PROJECT_STATE_TABLE,
        sa.Column(
            "matching_policy_code",
            sa.String(32),
            server_default="url_v1",
            nullable=False,
        ),
    )
    op.add_column(
        PROJECT_STATE_TABLE,
        sa.Column(
            "matching_generation",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        PROJECT_STATE_TABLE,
        sa.Column(
            "matching_published_generation",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )


def _add_check_constraints() -> None:
    if _dialect_name() == "sqlite":
        with op.batch_alter_table(PROJECT_STATE_TABLE) as batch_op:
            for name, condition in _MATCHING_CHECKS:
                batch_op.create_check_constraint(name, condition)
        return
    for name, condition in _MATCHING_CHECKS:
        op.create_check_constraint(name, PROJECT_STATE_TABLE, condition)


def _drop_check_constraints() -> None:
    if _dialect_name() == "sqlite":
        with op.batch_alter_table(PROJECT_STATE_TABLE) as batch_op:
            for name, _condition in _MATCHING_CHECKS:
                batch_op.drop_constraint(name, type_="check")
        return
    for name, _condition in _MATCHING_CHECKS:
        op.drop_constraint(name, PROJECT_STATE_TABLE, type_="check")


def _create_indexes_sqlite() -> None:
    op.create_index(
        CITATION_TITLE_INDEX,
        CITATION_TABLE,
        [sa.text("substr(title_match_value, 1, 128)"), "observation_id"],
        unique=False,
        sqlite_where=sa.text("title_match_value IS NOT NULL"),
    )
    op.create_index(
        WORK_TITLE_INDEX,
        WORK_TABLE,
        ["project_id", sa.text("substr(title_match_value, 1, 128)"), "id"],
        unique=False,
        sqlite_where=sa.text(
            "is_deleted = 0 AND title_match_value IS NOT NULL"
        ),
    )


def _create_indexes_concurrently() -> None:
    op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {CITATION_TITLE_INDEX}"))
    op.execute(
        sa.text(
            "CREATE INDEX CONCURRENTLY "
            f"{CITATION_TITLE_INDEX} ON {CITATION_TABLE} "
            "(substr(title_match_value, 1, 128), observation_id) "
            "WHERE title_match_value IS NOT NULL"
        )
    )
    op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {WORK_TITLE_INDEX}"))
    op.execute(
        sa.text(
            "CREATE INDEX CONCURRENTLY "
            f"{WORK_TITLE_INDEX} ON {WORK_TABLE} "
            "(project_id, substr(title_match_value, 1, 128), id) "
            "WHERE is_deleted = false AND title_match_value IS NOT NULL"
        )
    )


def upgrade() -> None:
    _add_columns()
    _add_check_constraints()
    if _dialect_name() == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(sa.text("SET lock_timeout = '5s'"))
            op.execute(sa.text("SET statement_timeout = '30min'"))
            _create_indexes_concurrently()
            op.execute(sa.text("RESET statement_timeout"))
            op.execute(sa.text("RESET lock_timeout"))
    else:
        _create_indexes_sqlite()


def downgrade() -> None:
    if _dialect_name() == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(sa.text("SET lock_timeout = '5s'"))
            op.execute(sa.text("SET statement_timeout = '30min'"))
            op.execute(
                sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {CITATION_TITLE_INDEX}")
            )
            op.execute(
                sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {WORK_TITLE_INDEX}")
            )
            op.execute(sa.text("RESET statement_timeout"))
            op.execute(sa.text("RESET lock_timeout"))
        _drop_check_constraints()
        op.drop_column(PROJECT_STATE_TABLE, "matching_published_generation")
        op.drop_column(PROJECT_STATE_TABLE, "matching_generation")
        op.drop_column(PROJECT_STATE_TABLE, "matching_policy_code")
        op.drop_column(CITATION_TABLE, "title_match_value")
        op.drop_column(WORK_TABLE, "title_match_value")
        return

    op.drop_index(CITATION_TITLE_INDEX, table_name=CITATION_TABLE)
    op.drop_index(WORK_TITLE_INDEX, table_name=WORK_TABLE)
    with op.batch_alter_table(PROJECT_STATE_TABLE) as batch_op:
        for name, _condition in _MATCHING_CHECKS:
            batch_op.drop_constraint(name, type_="check")
        batch_op.drop_column("matching_published_generation")
        batch_op.drop_column("matching_generation")
        batch_op.drop_column("matching_policy_code")
    with op.batch_alter_table(CITATION_TABLE) as batch_op:
        batch_op.drop_column("title_match_value")
    with op.batch_alter_table(WORK_TABLE) as batch_op:
        batch_op.drop_column("title_match_value")

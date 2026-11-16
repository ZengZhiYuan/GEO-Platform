"""geo_monitoring: 作品引用总引用与实际引用双指标。

Revision ID: geo_monitoring_0068
Revises: geo_monitoring_0067
Create Date: 2026-11-14

- ``geo_work_citation_event`` 新增 ``actual_matched_citation_count``（实际命中来源
  条数），旧事件全部来自 true 匹配，故初始化等于原 ``matched_citation_count``；
- ``geo_work_citation_daily`` 新增 5 个实际口径字段，旧日桶的 actual 计数、
  Prompt 数与时间初始化为各自旧字段值（只保留旧实际基线，不代表已补齐总量）；
- ``geo_work_citation_work_projection_state`` 新增成功快照版本与覆盖上界；
  已有成功状态把 ``completed_projection_version`` 初始化为其旧版本，
  ``coverage_through_at`` 保持 NULL（未证实），不把旧数据声明为新口径完整快照；
- 来源 URL 哈希与 legacy URL 两项部分索引移除 ``is_citation = true`` 谓词，
  覆盖全部来源事实；SQLite 与 PostgreSQL 同步。
- 不修改原始 ``geo_observation_citation`` 数据，不升级 Observation 事实版本，
  不把旧 Run/Event/Daily/WorkState 的 ``projection_version`` 直接改成 2。
- 生产 PostgreSQL 使用并发建索引；downgrade 只删除本迁移新增对象与谓词扩展，
  不删除原始来源事实。生产默认不 downgrade 数据库。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0068"
down_revision = "geo_monitoring_0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EVENT_TABLE = "geo_work_citation_event"
DAILY_TABLE = "geo_work_citation_daily"
WORK_STATE_TABLE = "geo_work_citation_work_projection_state"
CITATION_TABLE = "geo_observation_citation"

HASH_INDEX_NAME = "ix_geo_observation_citation_match_hash_observation"
LEGACY_INDEX_NAME = "ix_geo_observation_citation_legacy_url_observation"

_EVENT_CHECKS = (
    (
        "ck_geo_work_citation_event_actual_matched_count",
        "actual_matched_citation_count >= 0",
    ),
    (
        "ck_geo_work_citation_event_actual_le_matched",
        "actual_matched_citation_count <= matched_citation_count",
    ),
)

_DAILY_CHECKS = (
    (
        "ck_geo_work_citation_daily_actual_counts",
        "actual_citation_count >= 0 "
        "AND actual_citation_count <= citation_count "
        "AND actual_matched_citation_count >= 0 "
        "AND actual_matched_citation_count <= matched_citation_count "
        "AND actual_daily_citing_prompt_count >= 0 "
        "AND actual_daily_citing_prompt_count <= daily_citing_prompt_count",
    ),
    (
        "ck_geo_work_citation_daily_actual_matched_ge_citation",
        "actual_matched_citation_count >= actual_citation_count",
    ),
    (
        "ck_geo_work_citation_daily_actual_times",
        "(actual_citation_count = 0 "
        "AND actual_first_cited_at IS NULL "
        "AND actual_last_cited_at IS NULL) "
        "OR (actual_citation_count > 0 "
        "AND actual_first_cited_at IS NOT NULL "
        "AND actual_last_cited_at IS NOT NULL "
        "AND actual_first_cited_at <= actual_last_cited_at)",
    ),
)


def _dialect_name() -> str:
    return op.get_context().dialect.name


def _add_columns() -> None:
    op.add_column(
        EVENT_TABLE,
        sa.Column(
            "actual_matched_citation_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        DAILY_TABLE,
        sa.Column(
            "actual_citation_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        DAILY_TABLE,
        sa.Column(
            "actual_matched_citation_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        DAILY_TABLE,
        sa.Column(
            "actual_daily_citing_prompt_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        DAILY_TABLE,
        sa.Column(
            "actual_first_cited_at", sa.DateTime(timezone=True), nullable=True
        ),
    )
    op.add_column(
        DAILY_TABLE,
        sa.Column(
            "actual_last_cited_at", sa.DateTime(timezone=True), nullable=True
        ),
    )
    op.add_column(
        WORK_STATE_TABLE,
        sa.Column("completed_projection_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        WORK_STATE_TABLE,
        sa.Column(
            "coverage_through_at", sa.DateTime(timezone=True), nullable=True
        ),
    )


def _initialize_old_values() -> None:
    # 旧事件/日桶全部来自 true 匹配：actual 基线等于旧实际字段，仅此一次。
    op.execute(
        sa.text(
            f"UPDATE {EVENT_TABLE} "
            "SET actual_matched_citation_count = matched_citation_count"
        )
    )
    op.execute(
        sa.text(
            f"UPDATE {DAILY_TABLE} SET "
            "actual_citation_count = citation_count, "
            "actual_matched_citation_count = matched_citation_count, "
            "actual_daily_citing_prompt_count = daily_citing_prompt_count, "
            "actual_first_cited_at = first_cited_at, "
            "actual_last_cited_at = last_cited_at"
        )
    )
    # 只记录旧成功快照的版本；coverage_through_at 保持 NULL，等待真实重建确认。
    op.execute(
        sa.text(
            f"UPDATE {WORK_STATE_TABLE} "
            "SET completed_projection_version = projection_version "
            "WHERE completed_generation > 0"
        )
    )


def _add_check_constraints() -> None:
    if _dialect_name() == "sqlite":
        for table, checks in (
            (EVENT_TABLE, _EVENT_CHECKS),
            (DAILY_TABLE, _DAILY_CHECKS),
        ):
            with op.batch_alter_table(table) as batch_op:
                for name, condition in checks:
                    batch_op.create_check_constraint(name, condition)
        return
    for table, checks in (
        (EVENT_TABLE, _EVENT_CHECKS),
        (DAILY_TABLE, _DAILY_CHECKS),
    ):
        for name, condition in checks:
            op.create_check_constraint(name, table, condition)


def _drop_check_constraints() -> None:
    if _dialect_name() == "sqlite":
        for table, checks in (
            (EVENT_TABLE, _EVENT_CHECKS),
            (DAILY_TABLE, _DAILY_CHECKS),
        ):
            with op.batch_alter_table(table) as batch_op:
                for name, _condition in checks:
                    batch_op.drop_constraint(name, type_="check")
        return
    for table, checks in (
        (EVENT_TABLE, _EVENT_CHECKS),
        (DAILY_TABLE, _DAILY_CHECKS),
    ):
        for name, _condition in checks:
            op.drop_constraint(name, table, type_="check")


def _drop_concurrent_index(index_name: str) -> None:
    op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"))


def _create_expanded_indexes(*, concurrently: bool) -> None:
    if concurrently:
        _drop_concurrent_index(HASH_INDEX_NAME)
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY "
                f"{HASH_INDEX_NAME} ON {CITATION_TABLE} "
                "(url_match_version, url_match_hash, observation_id) "
                "WHERE url_match_hash IS NOT NULL"
            )
        )
        _drop_concurrent_index(LEGACY_INDEX_NAME)
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY "
                f"{LEGACY_INDEX_NAME} ON {CITATION_TABLE} "
                "(substr(normalized_url, 1, 256), observation_id) "
                "WHERE url_match_version IS NULL AND url_match_hash IS NULL "
                "AND normalized_url IS NOT NULL"
            )
        )
        return
    op.drop_index(LEGACY_INDEX_NAME, table_name=CITATION_TABLE)
    op.drop_index(HASH_INDEX_NAME, table_name=CITATION_TABLE)
    op.create_index(
        HASH_INDEX_NAME,
        CITATION_TABLE,
        ["url_match_version", "url_match_hash", "observation_id"],
        unique=False,
        postgresql_where=sa.text("url_match_hash IS NOT NULL"),
        sqlite_where=sa.text("url_match_hash IS NOT NULL"),
    )
    op.create_index(
        LEGACY_INDEX_NAME,
        CITATION_TABLE,
        [sa.text("substr(normalized_url, 1, 256)"), "observation_id"],
        unique=False,
        postgresql_where=sa.text(
            "url_match_version IS NULL AND url_match_hash IS NULL "
            "AND normalized_url IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "url_match_version IS NULL AND url_match_hash IS NULL "
            "AND normalized_url IS NOT NULL"
        ),
    )


def _create_legacy_indexes(*, concurrently: bool) -> None:
    if concurrently:
        _drop_concurrent_index(HASH_INDEX_NAME)
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY "
                f"{HASH_INDEX_NAME} ON {CITATION_TABLE} "
                "(url_match_version, url_match_hash, observation_id) "
                "WHERE is_citation = true AND url_match_hash IS NOT NULL"
            )
        )
        _drop_concurrent_index(LEGACY_INDEX_NAME)
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY "
                f"{LEGACY_INDEX_NAME} ON {CITATION_TABLE} "
                "(substr(normalized_url, 1, 256), observation_id) "
                "WHERE is_citation = true "
                "AND url_match_version IS NULL AND url_match_hash IS NULL "
                "AND normalized_url IS NOT NULL"
            )
        )
        return
    op.drop_index(LEGACY_INDEX_NAME, table_name=CITATION_TABLE)
    op.drop_index(HASH_INDEX_NAME, table_name=CITATION_TABLE)
    op.create_index(
        HASH_INDEX_NAME,
        CITATION_TABLE,
        ["url_match_version", "url_match_hash", "observation_id"],
        unique=False,
        postgresql_where=sa.text(
            "is_citation = true AND url_match_hash IS NOT NULL"
        ),
        sqlite_where=sa.text("is_citation = 1 AND url_match_hash IS NOT NULL"),
    )
    op.create_index(
        LEGACY_INDEX_NAME,
        CITATION_TABLE,
        [sa.text("substr(normalized_url, 1, 256)"), "observation_id"],
        unique=False,
        postgresql_where=sa.text(
            "is_citation = true AND url_match_version IS NULL "
            "AND url_match_hash IS NULL AND normalized_url IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "is_citation = 1 AND url_match_version IS NULL "
            "AND url_match_hash IS NULL AND normalized_url IS NOT NULL"
        ),
    )


def upgrade() -> None:
    _add_columns()
    _initialize_old_values()
    _add_check_constraints()
    if _dialect_name() == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(sa.text("SET lock_timeout = '5s'"))
            op.execute(sa.text("SET statement_timeout = '30min'"))
            _create_expanded_indexes(concurrently=True)
            op.execute(sa.text("RESET statement_timeout"))
            op.execute(sa.text("RESET lock_timeout"))
    else:
        _create_expanded_indexes(concurrently=False)


def downgrade() -> None:
    if _dialect_name() == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(sa.text("SET lock_timeout = '5s'"))
            op.execute(sa.text("SET statement_timeout = '30min'"))
            _create_legacy_indexes(concurrently=True)
            op.execute(sa.text("RESET statement_timeout"))
            op.execute(sa.text("RESET lock_timeout"))
        _drop_check_constraints()
        op.drop_column(WORK_STATE_TABLE, "coverage_through_at")
        op.drop_column(WORK_STATE_TABLE, "completed_projection_version")
        op.drop_column(DAILY_TABLE, "actual_last_cited_at")
        op.drop_column(DAILY_TABLE, "actual_first_cited_at")
        op.drop_column(DAILY_TABLE, "actual_daily_citing_prompt_count")
        op.drop_column(DAILY_TABLE, "actual_matched_citation_count")
        op.drop_column(DAILY_TABLE, "actual_citation_count")
        op.drop_column(EVENT_TABLE, "actual_matched_citation_count")
        return

    _create_legacy_indexes(concurrently=False)
    with op.batch_alter_table(EVENT_TABLE) as batch_op:
        for name, _condition in _EVENT_CHECKS:
            batch_op.drop_constraint(name, type_="check")
        batch_op.drop_column("actual_matched_citation_count")
    with op.batch_alter_table(DAILY_TABLE) as batch_op:
        for name, _condition in _DAILY_CHECKS:
            batch_op.drop_constraint(name, type_="check")
        batch_op.drop_column("actual_last_cited_at")
        batch_op.drop_column("actual_first_cited_at")
        batch_op.drop_column("actual_daily_citing_prompt_count")
        batch_op.drop_column("actual_matched_citation_count")
        batch_op.drop_column("actual_citation_count")
    op.drop_column(WORK_STATE_TABLE, "coverage_through_at")
    op.drop_column(WORK_STATE_TABLE, "completed_projection_version")

"""geo_monitoring: build the citation match index without blocking writes.

Revision ID: geo_monitoring_0041
Revises: geo_monitoring_0040
Create Date: 2026-08-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0041"
down_revision = "geo_monitoring_0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HASH_INDEX_NAME = "ix_geo_observation_citation_match_hash_observation"
LEGACY_INDEX_NAME = "ix_geo_observation_citation_legacy_url_observation"
RECHECK_INDEX_NAME = "ix_geo_tracked_work_recheck"
RECHECK_REPLACEMENT_INDEX_NAME = "ix_geo_tracked_work_recheck_nulls_first"


def _drop_concurrent_index(index_name: str) -> None:
    op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"))


def _replace_recheck_index(*, nulls_first: bool) -> None:
    replacement_order = (
        "next_check_at ASC NULLS FIRST" if nulls_first else "next_check_at"
    )
    _drop_concurrent_index(RECHECK_REPLACEMENT_INDEX_NAME)
    op.execute(
        sa.text(
            "CREATE INDEX CONCURRENTLY "
            f"{RECHECK_REPLACEMENT_INDEX_NAME} ON geo_tracked_work "
            f"({replacement_order}, id) WHERE is_deleted = false"
        )
    )
    _drop_concurrent_index(RECHECK_INDEX_NAME)
    op.execute(
        sa.text(
            f"ALTER INDEX {RECHECK_REPLACEMENT_INDEX_NAME} "
            f"RENAME TO {RECHECK_INDEX_NAME}"
        )
    )


def _create_indexes(*, concurrently: bool) -> None:
    if concurrently:
        _drop_concurrent_index(HASH_INDEX_NAME)
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY "
                f"{HASH_INDEX_NAME} ON geo_observation_citation "
                "(url_match_version, url_match_hash, observation_id) "
                "WHERE is_citation = true AND url_match_hash IS NOT NULL"
            )
        )
        _drop_concurrent_index(LEGACY_INDEX_NAME)
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY "
                f"{LEGACY_INDEX_NAME} ON geo_observation_citation "
                "(substr(normalized_url, 1, 256), observation_id) "
                "WHERE is_citation = true "
                "AND url_match_version IS NULL AND url_match_hash IS NULL "
                "AND normalized_url IS NOT NULL"
            )
        )
        return
    op.create_index(
        HASH_INDEX_NAME,
        "geo_observation_citation",
        ["url_match_version", "url_match_hash", "observation_id"],
        unique=False,
        postgresql_concurrently=concurrently,
        postgresql_where=sa.text("is_citation = true AND url_match_hash IS NOT NULL"),
        sqlite_where=sa.text("is_citation = 1 AND url_match_hash IS NOT NULL"),
    )
    op.create_index(
        LEGACY_INDEX_NAME,
        "geo_observation_citation",
        [sa.text("substr(normalized_url, 1, 256)"), "observation_id"],
        unique=False,
        postgresql_concurrently=concurrently,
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
    context = op.get_context()
    if context.dialect.name != "postgresql":
        _create_indexes(concurrently=False)
        return

    with context.autocommit_block():
        op.execute(sa.text("SET lock_timeout = '3s'"))
        op.execute(sa.text("SET statement_timeout = '30min'"))
        _replace_recheck_index(nulls_first=True)
        _create_indexes(concurrently=True)
        op.execute(sa.text("RESET statement_timeout"))
        op.execute(sa.text("RESET lock_timeout"))


def downgrade() -> None:
    context = op.get_context()
    if context.dialect.name != "postgresql":
        op.drop_index(LEGACY_INDEX_NAME, table_name="geo_observation_citation")
        op.drop_index(HASH_INDEX_NAME, table_name="geo_observation_citation")
        return

    with context.autocommit_block():
        op.execute(sa.text("SET lock_timeout = '3s'"))
        op.execute(sa.text("SET statement_timeout = '30min'"))
        _replace_recheck_index(nulls_first=False)
        op.drop_index(
            LEGACY_INDEX_NAME,
            table_name="geo_observation_citation",
            postgresql_concurrently=True,
        )
        op.drop_index(
            HASH_INDEX_NAME,
            table_name="geo_observation_citation",
            postgresql_concurrently=True,
        )
        op.execute(sa.text("RESET statement_timeout"))
        op.execute(sa.text("RESET lock_timeout"))

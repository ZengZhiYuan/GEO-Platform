"""geo_monitoring: build the citation match index without blocking writes.

Revision ID: geo_monitoring_0039
Revises: geo_monitoring_0038
Create Date: 2026-08-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0039"
down_revision = "geo_monitoring_0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HASH_INDEX_NAME = "ix_geo_observation_citation_match_hash_observation"
LEGACY_INDEX_NAME = "ix_geo_observation_citation_legacy_url_observation"
RECHECK_INDEX_NAME = "ix_geo_tracked_work_recheck"
RECHECK_REPLACEMENT_INDEX_NAME = "ix_geo_tracked_work_recheck_nulls_first"


def _replace_recheck_index(*, nulls_first: bool) -> None:
    replacement_order = (
        "next_check_at ASC NULLS FIRST" if nulls_first else "next_check_at"
    )
    op.execute(
        sa.text(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            f"{RECHECK_REPLACEMENT_INDEX_NAME} ON geo_tracked_work "
            f"({replacement_order}, id) WHERE is_deleted = false"
        )
    )
    op.execute(
        sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {RECHECK_INDEX_NAME}")
    )
    op.execute(
        sa.text(
            f"ALTER INDEX {RECHECK_REPLACEMENT_INDEX_NAME} "
            f"RENAME TO {RECHECK_INDEX_NAME}"
        )
    )


def _create_indexes(*, concurrently: bool) -> None:
    if concurrently:
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
                f"{HASH_INDEX_NAME} ON geo_observation_citation "
                "(url_match_version, url_match_hash, observation_id) "
                "WHERE is_citation = true AND url_match_hash IS NOT NULL"
            )
        )
        op.execute(
            sa.text(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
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
        postgresql_where=sa.text(
            "is_citation = true AND url_match_hash IS NOT NULL"
        ),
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
        # 兼容曾执行过冲突 0037/0038 草稿 revision 的测试库；正式链路中为 no-op。
        op.execute(
            sa.text(
                "ALTER TABLE geo_prompt_set ADD COLUMN IF NOT EXISTS "
                "schema_fingerprint VARCHAR(64)"
            )
        )
        op.execute(
            sa.text(
                "ALTER TABLE geo_tracked_work ADD COLUMN IF NOT EXISTS "
                "link_check_dispatch_token VARCHAR(32)"
            )
        )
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

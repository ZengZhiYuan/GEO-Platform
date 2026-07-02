"""Backfill molizhishu provider fields on geo_query_task from request_json."""

from collections.abc import Sequence

from alembic import op

revision = "geo_monitoring_0016"
down_revision = "geo_monitoring_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_BACKFILL_STATEMENTS = (
    """
    UPDATE geo_query_task
    SET provider_name = 'molizhishu'
    WHERE provider_name IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_task_id' IS NOT NULL
      AND request_json->>'molizhishu_task_id' <> ''
    """,
    """
    UPDATE geo_query_task
    SET provider_task_id = request_json->>'molizhishu_task_id'
    WHERE provider_task_id IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_task_id' IS NOT NULL
      AND request_json->>'molizhishu_task_id' <> ''
    """,
    """
    UPDATE geo_query_task
    SET provider_subtask_id = request_json->>'molizhishu_subtask_id'
    WHERE provider_subtask_id IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_subtask_id' IS NOT NULL
      AND request_json->>'molizhishu_subtask_id' <> ''
    """,
    """
    UPDATE geo_query_task
    SET provider_request_id = request_json->>'molizhishu_subtask_id'
    WHERE provider_request_id IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_subtask_id' IS NOT NULL
      AND request_json->>'molizhishu_subtask_id' <> ''
    """,
    """
    UPDATE geo_query_task
    SET provider_platform_code = request_json->>'molizhishu_platform'
    WHERE provider_platform_code IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_platform' IS NOT NULL
      AND request_json->>'molizhishu_platform' <> ''
    """,
    """
    UPDATE geo_query_task
    SET provider_mode = request_json->>'molizhishu_mode'
    WHERE provider_mode IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_mode' IS NOT NULL
      AND request_json->>'molizhishu_mode' <> ''
    """,
    """
    UPDATE geo_query_task
    SET provider_status = request_json->>'molizhishu_status'
    WHERE provider_status IS NULL
      AND request_json IS NOT NULL
      AND request_json->>'molizhishu_status' IS NOT NULL
      AND request_json->>'molizhishu_status' <> ''
    """,
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for statement in _BACKFILL_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    """Data backfill is intentionally irreversible."""

"""geo_generate: migrate worker error_summary columns to JSON.

Revision ID: geo_generate_0006
Revises: geo_monitoring_0040
Create Date: 2026-08-11

三表失败摘要统一为可空 JSON/JSONB `error_summary`：
- geo_generate_article: error_message TEXT → error_summary JSON
- geo_skeleton_analysis_run: error_message TEXT → error_summary JSON
- geo_optimization_analysis: error_summary TEXT → JSON（列名不变）

旧非空 TEXT S → {"message": S[:500], "detail": null, "stage": null, "exc_type": null}
空/空白/NULL 保持 NULL。downgrade 仅取回 message，detail 丢弃可接受。

合并 origin/test 后监测侧已占用 0040（llm_repair_diagnostics），
本迁移文件名顺延为 0041，并接在 geo_monitoring_0040 之后以保持单链。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0006"
down_revision = "geo_monitoring_0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")
MESSAGE_MAX = 500

_RENAME_TABLES: tuple[tuple[str, str, str], ...] = (
    ("geo_generate_article", "error_message", "error_summary"),
    ("geo_skeleton_analysis_run", "error_message", "error_summary"),
)
_SAME_NAME_TABLES: tuple[str, ...] = ("geo_optimization_analysis",)


def _legacy_dict(text: str | None) -> dict[str, object] | None:
    """Mirror legacy_text_to_error_summary truncate/null semantics (no app import)."""
    if text is None:
        return None
    if not text.strip():
        return None
    return {
        "message": text[:MESSAGE_MAX],
        "detail": None,
        "stage": None,
        "exc_type": None,
    }


def _pg_text_to_jsonb_using(column: str) -> str:
    return (
        f"CASE WHEN {column} IS NULL OR btrim({column}) = '' THEN NULL "
        f"ELSE jsonb_build_object("
        f"'message', left({column}, {MESSAGE_MAX}), "
        f"'detail', NULL, 'stage', NULL, 'exc_type', NULL) END"
    )


def _pg_jsonb_to_text_using(column: str) -> str:
    return (
        f"CASE WHEN {column} IS NULL THEN NULL "
        f"ELSE {column}->>'message' END"
    )


def _upgrade_rename_postgresql(table: str, old_col: str, new_col: str) -> None:
    op.alter_column(table, old_col, new_column_name=new_col)
    op.alter_column(
        table,
        new_col,
        existing_type=sa.Text(),
        type_=JSON_VALUE,
        postgresql_using=_pg_text_to_jsonb_using(new_col),
        existing_nullable=True,
    )


def _upgrade_same_name_postgresql(table: str, col: str = "error_summary") -> None:
    op.alter_column(
        table,
        col,
        existing_type=sa.Text(),
        type_=JSON_VALUE,
        postgresql_using=_pg_text_to_jsonb_using(col),
        existing_nullable=True,
    )


def _downgrade_rename_postgresql(table: str, old_col: str, new_col: str) -> None:
    # new_col is JSON name (error_summary); old_col is restored TEXT name (error_message)
    op.alter_column(
        table,
        new_col,
        existing_type=JSON_VALUE,
        type_=sa.Text(),
        postgresql_using=_pg_jsonb_to_text_using(new_col),
        existing_nullable=True,
    )
    op.alter_column(table, new_col, new_column_name=old_col)


def _downgrade_same_name_postgresql(table: str, col: str = "error_summary") -> None:
    op.alter_column(
        table,
        col,
        existing_type=JSON_VALUE,
        type_=sa.Text(),
        postgresql_using=_pg_jsonb_to_text_using(col),
        existing_nullable=True,
    )


def _convert_text_column_sqlite(table: str, col: str) -> None:
    """In-place TEXT → JSON text payload for SQLite (affinity-flexible)."""
    conn = op.get_bind()
    rows = conn.execute(sa.text(f"SELECT id, {col} FROM {table}")).mappings().all()
    for row in rows:
        converted = _legacy_dict(row[col])
        payload = (
            json.dumps(converted, ensure_ascii=False) if converted is not None else None
        )
        conn.execute(
            sa.text(f"UPDATE {table} SET {col} = :payload WHERE id = :id"),
            {"payload": payload, "id": row["id"]},
        )


def _extract_message_column_sqlite(table: str, col: str) -> None:
    """In-place JSON → TEXT message for SQLite downgrade."""
    conn = op.get_bind()
    rows = conn.execute(sa.text(f"SELECT id, {col} FROM {table}")).mappings().all()
    for row in rows:
        raw = row[col]
        message: str | None = None
        if raw is None:
            message = None
        elif isinstance(raw, dict):
            value = raw.get("message")
            message = value if isinstance(value, str) else None
        elif isinstance(raw, str):
            stripped = raw.strip()
            if not stripped:
                message = None
            else:
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError:
                    message = stripped
                else:
                    if isinstance(parsed, dict):
                        value = parsed.get("message")
                        message = value if isinstance(value, str) else None
                    else:
                        message = stripped
        conn.execute(
            sa.text(f"UPDATE {table} SET {col} = :payload WHERE id = :id"),
            {"payload": message, "id": row["id"]},
        )


def _upgrade_rename_sqlite(table: str, old_col: str, new_col: str) -> None:
    _convert_text_column_sqlite(table, old_col)
    with op.batch_alter_table(table) as batch_op:
        batch_op.alter_column(
            old_col,
            new_column_name=new_col,
            existing_type=sa.Text(),
            type_=sa.JSON(),
            existing_nullable=True,
        )


def _upgrade_same_name_sqlite(table: str, col: str = "error_summary") -> None:
    _convert_text_column_sqlite(table, col)
    with op.batch_alter_table(table) as batch_op:
        batch_op.alter_column(
            col,
            existing_type=sa.Text(),
            type_=sa.JSON(),
            existing_nullable=True,
        )


def _downgrade_rename_sqlite(table: str, old_col: str, new_col: str) -> None:
    _extract_message_column_sqlite(table, new_col)
    with op.batch_alter_table(table) as batch_op:
        batch_op.alter_column(
            new_col,
            new_column_name=old_col,
            existing_type=sa.JSON(),
            type_=sa.Text(),
            existing_nullable=True,
        )


def _downgrade_same_name_sqlite(table: str, col: str = "error_summary") -> None:
    _extract_message_column_sqlite(table, col)
    with op.batch_alter_table(table) as batch_op:
        batch_op.alter_column(
            col,
            existing_type=sa.JSON(),
            type_=sa.Text(),
            existing_nullable=True,
        )


def _dialect_name() -> str:
    return op.get_bind().dialect.name


def upgrade() -> None:
    dialect = _dialect_name()
    if dialect == "postgresql":
        for table, old_col, new_col in _RENAME_TABLES:
            _upgrade_rename_postgresql(table, old_col, new_col)
        for table in _SAME_NAME_TABLES:
            _upgrade_same_name_postgresql(table)
        return

    # SQLite / tests: convert payloads then batch-alter rename/type
    for table, old_col, new_col in _RENAME_TABLES:
        _upgrade_rename_sqlite(table, old_col, new_col)
    for table in _SAME_NAME_TABLES:
        _upgrade_same_name_sqlite(table)


def downgrade() -> None:
    dialect = _dialect_name()
    if dialect == "postgresql":
        for table in _SAME_NAME_TABLES:
            _downgrade_same_name_postgresql(table)
        for table, old_col, new_col in _RENAME_TABLES:
            _downgrade_rename_postgresql(table, old_col, new_col)
        return

    for table in _SAME_NAME_TABLES:
        _downgrade_same_name_sqlite(table)
    for table, old_col, new_col in _RENAME_TABLES:
        _downgrade_rename_sqlite(table, old_col, new_col)

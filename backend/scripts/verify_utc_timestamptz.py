"""Emit deterministic, redacted checksums for the UTC timestamptz migration."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections.abc import Iterable

from sqlalchemy import create_engine, text


TARGET_SCHEMA = "sc_geo"
HISTORICAL_STORE_TIMEZONE = "Asia/Shanghai"


def _quote_identifier(value: str) -> str:
    return f'"{value.replace(chr(34), chr(34) * 2)}"'


def _primary_key_columns(connection, table_name: str) -> tuple[str, ...]:
    rows = connection.execute(
        text(
            """
            SELECT attribute.attname
            FROM pg_index index_def
            JOIN pg_class table_def ON table_def.oid = index_def.indrelid
            JOIN pg_namespace schema_def ON schema_def.oid = table_def.relnamespace
            JOIN unnest(index_def.indkey) WITH ORDINALITY AS keys(attnum, ordinality)
                ON true
            JOIN pg_attribute attribute
                ON attribute.attrelid = table_def.oid AND attribute.attnum = keys.attnum
            WHERE schema_def.nspname = :schema_name
              AND table_def.relname = :table_name
              AND index_def.indisprimary
            ORDER BY keys.ordinality
            """
        ),
        {"schema_name": TARGET_SCHEMA, "table_name": table_name},
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def _time_columns(connection) -> Iterable[tuple[str, str]]:
    rows = connection.execute(
        text(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = :schema_name
              AND udt_name = :udt_name
            ORDER BY table_name, ordinal_position
            """
        ),
        {"schema_name": TARGET_SCHEMA, "udt_name": "timestamp"},
    ).fetchall()
    return ((str(table), str(column)) for table, column in rows)


def _epoch_expression(column_name: str, *, stage: str) -> str:
    quoted = _quote_identifier(column_name)
    if stage == "before":
        return f"EXTRACT(EPOCH FROM {quoted} AT TIME ZONE '{HISTORICAL_STORE_TIMEZONE}')"
    return f"EXTRACT(EPOCH FROM {quoted})"


def _checksum_column(connection, *, table_name: str, column_name: str, stage: str) -> dict:
    primary_key_columns = _primary_key_columns(connection, table_name)
    if not primary_key_columns:
        raise RuntimeError(f"{TARGET_SCHEMA}.{table_name} has no primary key")
    qualified_table = f'{_quote_identifier(TARGET_SCHEMA)}.{_quote_identifier(table_name)}'
    key_select = ", ".join(_quote_identifier(name) for name in primary_key_columns)
    key_order = ", ".join(_quote_identifier(name) for name in primary_key_columns)
    epoch_expression = _epoch_expression(column_name, stage=stage)
    rows = connection.execute(
        text(
            f"SELECT {key_select}, {epoch_expression} AS epoch_seconds "
            f"FROM {qualified_table} ORDER BY {key_order}"
        )
    )

    digest = hashlib.sha256()
    row_count = 0
    null_count = 0
    minimum = None
    maximum = None
    for row in rows:
        primary_key = tuple(row[index] for index in range(len(primary_key_columns)))
        epoch = row[len(primary_key_columns)]
        encoded_epoch = None if epoch is None else str(epoch)
        digest.update(
            json.dumps(
                {"primary_key": primary_key, "epoch_seconds": encoded_epoch},
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        )
        digest.update(b"\n")
        row_count += 1
        if epoch is None:
            null_count += 1
        else:
            minimum = epoch if minimum is None or epoch < minimum else minimum
            maximum = epoch if maximum is None or epoch > maximum else maximum

    return {
        "table": table_name,
        "column": column_name,
        "rows": row_count,
        "nulls": null_count,
        "minimum_epoch_seconds": None if minimum is None else str(minimum),
        "maximum_epoch_seconds": None if maximum is None else str(maximum),
        "sha256": digest.hexdigest(),
    }


def _load_baseline(path: str) -> dict:
    with open(path, encoding="utf-8") as baseline_file:
        baseline = json.load(baseline_file)
    if baseline.get("stage") != "before":
        raise RuntimeError("--baseline must be generated with --stage before")
    if baseline.get("current_schema") != TARGET_SCHEMA:
        raise RuntimeError("--baseline was not generated for sc_geo")
    return baseline


def _baseline_columns(baseline: dict) -> tuple[tuple[str, str], ...]:
    return tuple(
        (str(entry["table"]), str(entry["column"]))
        for entry in baseline["time_columns"]
    )


def _validate_after_columns(connection, columns: tuple[tuple[str, str], ...]) -> None:
    rows = connection.execute(
            text(
                """
                SELECT table_name, column_name
                FROM information_schema.columns
                WHERE table_schema = :schema_name
                  AND udt_name = 'timestamptz'
                """
            ),
            {"schema_name": TARGET_SCHEMA},
        ).fetchall()
    actual = {(str(table), str(column)) for table, column in rows}
    missing = set(columns) - actual
    if missing:
        raise RuntimeError(
            "post-migration timestamptz columns missing: "
            + ", ".join(f"{table}.{column}" for table, column in sorted(missing))
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("before", "after"), required=True)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
        help="PostgreSQL URL; defaults to DATABASE_URL and is never echoed.",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="JSON report output path; contains hashes and metadata only.",
    )
    parser.add_argument(
        "--baseline",
        help="Required for --stage after; path generated by --stage before.",
    )
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or DATABASE_URL is required")
    if args.stage == "after" and not args.baseline:
        parser.error("--baseline is required with --stage after")
    if args.stage == "before" and args.baseline:
        parser.error("--baseline is only valid with --stage after")

    baseline = _load_baseline(args.baseline) if args.baseline else None

    engine = create_engine(args.database_url)
    with engine.connect() as connection:
        current_schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        if current_schema != TARGET_SCHEMA:
            raise RuntimeError(
                f"expected current_schema={TARGET_SCHEMA!r}, got {current_schema!r}"
            )
        columns = (
            tuple(_time_columns(connection))
            if args.stage == "before"
            else _baseline_columns(baseline)
        )
        if args.stage == "after":
            _validate_after_columns(connection, columns)
        result = {
            "stage": args.stage,
            "database": connection.execute(text("SELECT current_database()")).scalar_one(),
            "current_schema": current_schema,
            "time_columns": [
                _checksum_column(
                    connection,
                    table_name=table_name,
                    column_name=column_name,
                    stage=args.stage,
                )
                for table_name, column_name in columns
            ],
        }
    if baseline is not None:
        baseline_entries = {
            (entry["table"], entry["column"]): entry
            for entry in baseline["time_columns"]
        }
        result["matches_baseline"] = all(
            entry == baseline_entries[(entry["table"], entry["column"])]
            for entry in result["time_columns"]
        )
    with open(args.output, "w", encoding="utf-8", newline="\n") as output_file:
        json.dump(result, output_file, ensure_ascii=False, sort_keys=True, indent=2)
        output_file.write("\n")
    print(
        json.dumps(
            {
                "stage": args.stage,
                "output": args.output,
                "time_column_count": len(result["time_columns"]),
                "matches_baseline": result.get("matches_baseline"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

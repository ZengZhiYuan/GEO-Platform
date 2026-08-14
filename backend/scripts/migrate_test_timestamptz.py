"""将测试库（public schema、全 timestamp）的时间字段一次性转为 timestamptz。

背景
----
生产副本是 ``sc_geo``，其 142 个时间字段中 63 列已是 ``timestamptz``、79 列是
``timestamp without time zone``；仓库内的 ``geo_monitoring_0043`` 迁移只面向该生产
矩阵，会预检拒绝在测试库执行（测试库为 ``public`` 且 142 列全是 ``timestamp``）。

本脚本专用于测试库对齐：把测试库全部 142 个 ``timestamp`` 列转为 ``timestamptz``，
使新应用（``DateTime(timezone=True)`` + UTC 写入）能在测试库正确读写。

历史语义
--------
测试库数据由应用以 ``STORE_TIMEZONE=Asia/Shanghai`` 写入（naive 上海墙钟），因此统一
按 ``AT TIME ZONE 'Asia/Shanghai'`` 转换，与生产 79 列语义一致。若测试库存在外部直写
或导入的字段，执行前须人工确认其语义，否则可能出现 8 小时偏移。

安全
----
- 预检：``current_schema()`` 必须等于 ``--schema``（默认 ``public``）；``timestamp``
  列数必须恰好等于 ``--expected-count``（默认 142），否则中止，不做任何 DDL。
- 后检：转换后 ``timestamp`` 列必须为 0。
- 全程单事务：任一 ALTER 失败或后检不通过即整体回滚。
- ``--dry-run`` 只打印将转换的列清单，不执行 DDL。

版本对齐
--------
本脚本不修改 ``alembic_version``。测试库的推荐执行顺序：

1. ``alembic upgrade geo_generate_0007``  # 建 geo_skeleton_task（已为 timestamptz）
2. 运行本脚本                             # 142 列 timestamp -> timestamptz
3. ``alembic stamp geo_monitoring_0043``  # 跳过面向生产的 0043 迁移体，仅标记版本
"""

from __future__ import annotations

import argparse
import os

from sqlalchemy import create_engine, text

HISTORICAL_STORE_TIMEZONE = "Asia/Shanghai"
DEFAULT_SCHEMA = "public"
DEFAULT_EXPECTED_TIMESTAMP_COLUMN_COUNT = 142
LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "30min"


def _quote_identifier(value: str) -> str:
    return f'"{value.replace(chr(34), chr(34) * 2)}"'


def _time_columns(connection, *, schema: str, udt_name: str) -> list[tuple[str, str]]:
    rows = connection.execute(
        text(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = :schema
              AND udt_name = :udt_name
            ORDER BY table_name, ordinal_position
            """
        ),
        {"schema": schema, "udt_name": udt_name},
    ).fetchall()
    return [(str(table), str(column)) for table, column in rows]


def _alter_column(connection, *, schema: str, table: str, column: str) -> None:
    qualified_table = ".".join(
        (_quote_identifier(schema), _quote_identifier(table))
    )
    quoted_column = _quote_identifier(column)
    connection.execute(
        text(
            f"ALTER TABLE {qualified_table} ALTER COLUMN {quoted_column} "
            "TYPE TIMESTAMP WITH TIME ZONE "
            f"USING {quoted_column} AT TIME ZONE "
            f"'{HISTORICAL_STORE_TIMEZONE}'"
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="测试库 timestamp -> timestamptz 一次性转换")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
        help="PostgreSQL URL；默认取 DATABASE_URL，绝不回显。",
    )
    parser.add_argument(
        "--schema",
        default=DEFAULT_SCHEMA,
        help=f"目标 schema；默认 {DEFAULT_SCHEMA!r}。",
    )
    parser.add_argument(
        "--expected-count",
        type=int,
        default=DEFAULT_EXPECTED_TIMESTAMP_COLUMN_COUNT,
        help=f"预检期望的 timestamp 列数；默认 {DEFAULT_EXPECTED_TIMESTAMP_COLUMN_COUNT}。",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将转换的列清单，不执行任何 DDL。",
    )
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or DATABASE_URL is required")

    engine = create_engine(args.database_url)
    with engine.begin() as connection:
        current_schema = connection.execute(
            text("SELECT current_schema()")
        ).scalar_one()
        if current_schema != args.schema:
            raise RuntimeError(
                f"expected current_schema={args.schema!r}, got {current_schema!r}; "
                "set search_path or pass --schema"
            )

        timestamp_cols = _time_columns(
            connection, schema=args.schema, udt_name="timestamp"
        )
        if len(timestamp_cols) != args.expected_count:
            raise RuntimeError(
                f"precheck failed: expected {args.expected_count} timestamp columns "
                f"in {args.schema!r}, found {len(timestamp_cols)}; investigate schema "
                "drift before retrying"
            )

        if args.dry_run:
            for table, column in timestamp_cols:
                print(f"{args.schema}.{table}.{column}")
            print(f"dry-run: {len(timestamp_cols)} timestamp columns would be converted")
            return 0

        connection.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        connection.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))

        for table, column in timestamp_cols:
            _alter_column(
                connection, schema=args.schema, table=table, column=column
            )

        remaining = _time_columns(
            connection, schema=args.schema, udt_name="timestamp"
        )
        if remaining:
            raise RuntimeError(
                f"postcheck failed: {len(remaining)} timestamp columns remain in "
                f"{args.schema!r}"
            )

        timestamptz_count = len(
            _time_columns(connection, schema=args.schema, udt_name="timestamptz")
        )

    print(
        f"converted {len(timestamp_cols)} timestamp columns to timestamptz; "
        f"schema {args.schema!r} now has {timestamptz_count} timestamptz columns"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

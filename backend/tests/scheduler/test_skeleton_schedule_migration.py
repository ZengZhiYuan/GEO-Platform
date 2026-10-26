"""骨架分析周调度数据迁移：升级更新平台行，回滚恢复旧 cron。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20261020_0067-geo_generate_0014_skeleton_weekly_schedule.py"
)
_CODE = "skeleton_analysis.daily"


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "geo_generate_0014_skeleton_weekly_schedule", _MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_schedule_table(connection) -> sa.Table:
    metadata = sa.MetaData()
    table = sa.Table(
        "geo_schedule",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("code", sa.String(100), nullable=True),
        sa.Column("managed_by", sa.String(20), nullable=False),
        sa.Column("cron_expr", sa.String(100), nullable=True),
        sa.Column("timezone", sa.String(64), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
    )
    metadata.create_all(connection)
    return table


def test_skeleton_schedule_migration_updates_only_active_platform_row(monkeypatch):
    migration = _load_migration()
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        table = _create_schedule_table(connection)
        connection.execute(
            table.insert(),
            [
                {
                    "id": 1,
                    "code": _CODE,
                    "managed_by": "platform",
                    "cron_expr": "0 7 * * mon",
                    "timezone": "Asia/Shanghai",
                    "is_deleted": False,
                },
                {
                    "id": 2,
                    "code": _CODE,
                    "managed_by": "system",
                    "cron_expr": "0 7 * * mon",
                    "timezone": "Asia/Shanghai",
                    "is_deleted": False,
                },
                {
                    "id": 3,
                    "code": _CODE,
                    "managed_by": "platform",
                    "cron_expr": "0 7 * * mon",
                    "timezone": "Asia/Shanghai",
                    "is_deleted": True,
                },
            ],
        )
        monkeypatch.setattr(
            migration,
            "op",
            Operations(MigrationContext.configure(connection)),
        )

        migration.upgrade()

        rows = {
            int(row.id): row
            for row in connection.execute(sa.select(table).order_by(table.c.id))
        }
        assert rows[1].cron_expr == "0 22 * * sun"
        assert rows[1].timezone == "Asia/Shanghai"
        assert rows[2].cron_expr == "0 7 * * mon"
        assert rows[3].cron_expr == "0 7 * * mon"

        migration.downgrade()
        restored = connection.execute(
            sa.select(table.c.cron_expr).where(table.c.id == 1)
        ).scalar_one()
        assert restored == "0 7 * * mon"

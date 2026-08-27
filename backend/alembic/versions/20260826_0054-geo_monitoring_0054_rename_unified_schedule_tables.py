"""geo_monitoring: Release B 独立物理改名（geo_monitor_schedule* → geo_schedule*）。

Revision ID: geo_monitoring_0054
Revises: geo_monitoring_0053
Create Date: 2026-08-27

Release B 物理改名：0053 的契约（最终约束、规范索引、分类字段 NOT NULL）已在旧
物理表名上建立，本迁移只做独立命名变更，与业务列/数据无关：

- 固定顺序改名两张表：先 ``geo_monitor_schedule`` → ``geo_schedule``，
  再 ``geo_monitor_schedule_execution_log`` → ``geo_schedule_execution_log``；
- SQLite：SQLite 3.25+ 在 ALTER TABLE RENAME 时会把其他表 DDL 里的
  ``REFERENCES`` 目标改写为新表名，但外键约束名不会跟随；日志表 schedule FK
  用 batch 重建换名（``fk_geo_monitor_schedule_execution_log_schedule_id_
  geo_monitor_schedule`` → ``fk_geo_schedule_execution_log_schedule_id_
  geo_schedule``），batch 重建保留全部行与 id（id 即日志表主键，逐行回拷）；
- PostgreSQL：``ALTER TABLE ... RENAME TO`` 只改表名本身，不会带动索引、约束
  （含主键）与序列改名；序列需 ``ALTER SEQUENCE ... RENAME``、约束需
  ``ALTER TABLE ... RENAME CONSTRAINT`` 显式改名（``RENAME CONSTRAINT`` 会连带
  其底层索引一并改名——主键约束与其索引同名）。本迁移在两次表改名后按固定
  顺序显式改名五个对象（日志表 schedule 外键、两张表主键约束、两张表 id
  序列），离线 ``--sql`` 渲染同样包含这些语句。

downgrade 与升级完全对称地反向命名，只改表名与上述对象名，绝不删除或回填
任何数据；0054 之后不再存在 ``geo_monitor_schedule*`` 物理表名（历史迁移文本
里仍保留，供升级链回溯使用）。
"""

from collections.abc import Sequence

from alembic import op

revision = "geo_monitoring_0054"
down_revision = "geo_monitoring_0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite batch 反射命名约定（与 0052/0053 同文，保证换名可反复往返）
_SQLITE_NAMING_CONVENTION = {
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
}

# SQLite batch 路径换名对象（升级删旧名建最终名，downgrade 反向）
_SQLITE_OLD_LOG_FK = "fk_geo_monitor_schedule_execution_log_schedule_id_geo_monitor_schedule"
_SQLITE_FINAL_LOG_FK = "fk_geo_schedule_execution_log_schedule_id_geo_schedule"


def _rename_schedule_objects_postgresql(to_final: bool) -> None:
    """PostgreSQL 显式对象改名：主键约束、id 序列、日志表 schedule 外键。

    ``ALTER TABLE ... RENAME TO`` 只改表名本身，不会带动索引/约束/序列改名；
    ``RENAME CONSTRAINT`` 改名约束时会连同其底层索引一并改名（主键约束与其
    索引同名），故主键约束改名即覆盖索引，无需单独 ALTER INDEX。升级方向在
    两次表改名之后执行（约束名按表查找，ALTER TABLE 使用当前新表名）；
    downgrade 先反向改对象名（此时表仍为新名），再反序改回旧表名。
    """
    if to_final:
        statements = [
            "ALTER TABLE geo_schedule RENAME CONSTRAINT "
            "geo_monitor_schedule_pkey TO geo_schedule_pkey",
            "ALTER SEQUENCE geo_monitor_schedule_id_seq "
            "RENAME TO geo_schedule_id_seq",
            "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
            "geo_monitor_schedule_execution_log_pkey "
            "TO geo_schedule_execution_log_pkey",
            "ALTER SEQUENCE geo_monitor_schedule_execution_log_id_seq "
            "RENAME TO geo_schedule_execution_log_id_seq",
            "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
            "geo_monitor_schedule_execution_log_schedule_id_fkey "
            "TO geo_schedule_execution_log_schedule_id_fkey",
        ]
    else:
        statements = [
            "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
            "geo_schedule_execution_log_schedule_id_fkey "
            "TO geo_monitor_schedule_execution_log_schedule_id_fkey",
            "ALTER SEQUENCE geo_schedule_execution_log_id_seq "
            "RENAME TO geo_monitor_schedule_execution_log_id_seq",
            "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
            "geo_schedule_execution_log_pkey "
            "TO geo_monitor_schedule_execution_log_pkey",
            "ALTER SEQUENCE geo_schedule_id_seq "
            "RENAME TO geo_monitor_schedule_id_seq",
            "ALTER TABLE geo_schedule RENAME CONSTRAINT "
            "geo_schedule_pkey TO geo_monitor_schedule_pkey",
        ]
    for statement in statements:
        op.execute(statement)


def _swap_schedule_fk_sqlite(
    table_name: str, drop_name: str, create_name: str, referred_table: str
) -> None:
    """SQLite：batch 重建日志表换 schedule FK 名（保留行与 id，可反复往返）。

    删除与重建名完全对称：升级删 ``fk_..._geo_monitor_schedule`` 建
    ``fk_geo_schedule_execution_log_schedule_id_geo_schedule``（日志表改名之前
    batch 用当前旧表名）；downgrade 反向（日志表改名之前 batch 用当前新表名）。
    batch 重建先于日志表改名执行，且 schedule 表此时已改名（升级为 geo_schedule，
    降级为 geo_monitor_schedule），保证 FK 引用的父表在数据回拷阶段已存在
    （SQLite 外键启用时不致失败）。
    """
    with op.batch_alter_table(
        table_name,
        naming_convention=_SQLITE_NAMING_CONVENTION,
    ) as batch_op:
        batch_op.drop_constraint(drop_name, type_="foreignkey")
        batch_op.create_foreign_key(
            create_name,
            referred_table,
            ["schedule_id"],
            ["id"],
            ondelete="CASCADE",
        )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # SQLite：先改 schedule（日志表 REFERENCES 目标随之改写），再 batch 换
        # FK 名（此时日志表还叫旧名，数据回拷时 FK 父表 geo_schedule 已存在），
        # 最后改名日志表。
        op.rename_table("geo_monitor_schedule", "geo_schedule")
        _swap_schedule_fk_sqlite(
            table_name="geo_monitor_schedule_execution_log",
            drop_name=_SQLITE_OLD_LOG_FK,
            create_name=_SQLITE_FINAL_LOG_FK,
            referred_table="geo_schedule",
        )
        op.rename_table(
            "geo_monitor_schedule_execution_log", "geo_schedule_execution_log"
        )
    else:
        # PostgreSQL：固定顺序——先改两张表名，再显式改五个对象名
        # （表改名不会带动约束/序列跟随，见 _rename_schedule_objects_postgresql）。
        op.rename_table("geo_monitor_schedule", "geo_schedule")
        op.rename_table(
            "geo_monitor_schedule_execution_log", "geo_schedule_execution_log"
        )
        _rename_schedule_objects_postgresql(to_final=True)


def downgrade() -> None:
    """0054 downgrade：与升级完全对称的反向命名，不删数据、不回填、不碰业务列。

    SQLite：先改名 schedule（日志表 REFERENCES 目标随之回到旧名），再 batch 换
    日志 FK 约束名回 Release A 约定名（此时 schedule 已叫旧名，数据回拷时父表
    存在），最后改名日志表。PostgreSQL：先反序显式改五个对象名（此时表仍为
    新名），再反序改回两张旧表名。最终得到与升级前逐字节一致的
    ``geo_monitor_schedule*`` 结构。
    """
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.rename_table("geo_schedule", "geo_monitor_schedule")
        _swap_schedule_fk_sqlite(
            table_name="geo_schedule_execution_log",
            drop_name=_SQLITE_FINAL_LOG_FK,
            create_name=_SQLITE_OLD_LOG_FK,
            referred_table="geo_monitor_schedule",
        )
        op.rename_table(
            "geo_schedule_execution_log", "geo_monitor_schedule_execution_log"
        )
    else:
        # PostgreSQL：完全反序——先反序改五个对象名，再反序改两张表名。
        _rename_schedule_objects_postgresql(to_final=False)
        op.rename_table(
            "geo_schedule_execution_log", "geo_monitor_schedule_execution_log"
        )
        op.rename_table("geo_schedule", "geo_monitor_schedule")

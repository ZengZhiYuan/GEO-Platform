"""geo_monitoring: 周期报告跨格式逻辑版本唯一键 + 周期报告允许 html。

Revision ID: geo_monitoring_0064
Revises: geo_monitoring_0063
Create Date: 2026-09-17

原编号为 ``geo_monitoring_0063``；同步 ``origin/test`` 时该编号已被
「域名规范站点名」迁移占用，故本迁移顺延为 ``0064``，接在其后。

把 ``geo_report`` 的周期版本唯一键从「含 format 的七元组」改为不含 ``format``
的逻辑版本键：

1. 删除并重建 ``uq_geo_report_period``：
   ``project_id, report_type, period_start, period_end, template_code,
   generation_no``。版本序号跨格式连续——历史 ``generation_no=1 / pdf`` 与
   新的 ``generation_no=2 / html`` 属于同一版本链；同一逻辑周期不能用不同
   ``format`` 复用同一 ``generation_no``。
2. 替换 ``ck_geo_report_type_combo``：周期报告允许 ``format IN ('pdf','html')``
   （二期周报新生成报告首选 html，历史 pdf 保持合法）；``single_run`` 分支不变。
3. ``ck_geo_report_format`` 不变：``format IN ('md','html','pdf')`` 已允许 html。

设计约束：

- 只重建两个约束，不新建/删除表或列，不修改历史报告的 ``format``、
  ``file_name``、``generation_no``、``status``、``oss_id`` 或存储路径；
- PostgreSQL 使用直接 DDL；SQLite 测试路径使用 batch table rebuild；
- downgrade 精确恢复原约束（含 format 的七元组 + 仅允许 pdf 的周期组合检查）。
  恢复后含 html 周期报告的数据无法通过重建：生产应用回滚默认不 downgrade
  数据库，需先按业务确认处理这些行。
"""

from collections.abc import Sequence

from alembic import op

revision = "geo_monitoring_0064"
down_revision = "geo_monitoring_0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# 新逻辑版本键：不含 format
_LOGICAL_VERSION_COLUMNS = [
    "project_id",
    "report_type",
    "period_start",
    "period_end",
    "template_code",
    "generation_no",
]

# 0062 及之前的唯一键：含 format
_LEGACY_PERIOD_UNIQUE_COLUMNS = [
    "project_id",
    "report_type",
    "period_start",
    "period_end",
    "format",
    "template_code",
    "generation_no",
]

# 周期报告允许 html；single_run 分支与 0028 起的历史定义逐字一致
_PERIOD_FORMATS_CHECK = (
    "("
    "(report_type = 'single_run' AND run_id IS NOT NULL "
    " AND period_start IS NULL AND period_end IS NULL)"
    " OR "
    "(report_type IN ('weekly','monthly','quarterly','yearly') "
    " AND run_id IS NULL AND period_start IS NOT NULL "
    " AND period_end IS NOT NULL AND format IN ('pdf', 'html'))"
    ")"
)

# 0028 的历史定义：周期报告仅允许 pdf
_LEGACY_PERIOD_FORMATS_CHECK = (
    "("
    "(report_type = 'single_run' AND run_id IS NOT NULL "
    " AND period_start IS NULL AND period_end IS NULL)"
    " OR "
    "(report_type IN ('weekly','monthly','quarterly','yearly') "
    " AND run_id IS NULL AND period_start IS NOT NULL "
    " AND period_end IS NOT NULL AND format = 'pdf')"
    ")"
)


def _dialect_name() -> str:
    return op.get_bind().dialect.name


def _upgrade_postgresql() -> None:
    # 先删约束再按新定义重建同名约束；不触碰任何历史报告行
    op.drop_constraint("ck_geo_report_type_combo", "geo_report", type_="check")
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        _LOGICAL_VERSION_COLUMNS,
    )
    op.create_check_constraint(
        "ck_geo_report_type_combo",
        "geo_report",
        _PERIOD_FORMATS_CHECK,
    )


def _downgrade_postgresql() -> None:
    op.drop_constraint("ck_geo_report_type_combo", "geo_report", type_="check")
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        _LEGACY_PERIOD_UNIQUE_COLUMNS,
    )
    op.create_check_constraint(
        "ck_geo_report_type_combo",
        "geo_report",
        _LEGACY_PERIOD_FORMATS_CHECK,
    )


def _upgrade_sqlite() -> None:
    # SQLite 无法直接改约束，用 batch 模式重建表；行数据随重建原样复制。
    with op.batch_alter_table("geo_report") as batch_op:
        batch_op.drop_constraint("ck_geo_report_type_combo", type_="check")
        batch_op.drop_constraint("uq_geo_report_period", type_="unique")
        batch_op.create_unique_constraint(
            "uq_geo_report_period",
            _LOGICAL_VERSION_COLUMNS,
        )
        batch_op.create_check_constraint(
            "ck_geo_report_type_combo",
            _PERIOD_FORMATS_CHECK,
        )


def _downgrade_sqlite() -> None:
    with op.batch_alter_table("geo_report") as batch_op:
        batch_op.drop_constraint("ck_geo_report_type_combo", type_="check")
        batch_op.drop_constraint("uq_geo_report_period", type_="unique")
        batch_op.create_unique_constraint(
            "uq_geo_report_period",
            _LEGACY_PERIOD_UNIQUE_COLUMNS,
        )
        batch_op.create_check_constraint(
            "ck_geo_report_type_combo",
            _LEGACY_PERIOD_FORMATS_CHECK,
        )


def upgrade() -> None:
    if _dialect_name() == "postgresql":
        _upgrade_postgresql()
        return
    _upgrade_sqlite()


def downgrade() -> None:
    if _dialect_name() == "postgresql":
        _downgrade_postgresql()
        return
    _downgrade_sqlite()

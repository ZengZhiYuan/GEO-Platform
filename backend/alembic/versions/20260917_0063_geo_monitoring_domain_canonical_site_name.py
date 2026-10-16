"""geo_monitoring: 域名规范站点名（跨 provider 统一信源展示名）。

Revision ID: geo_monitoring_0063
Revises: geo_monitoring_0062
Create Date: 2026-09-17

为 ``geo_domain_source_type`` 新增三个可空列，给每个 domain 保存一个稳定的规范
展示名，避免同一 domain 被不同 provider 返回不同 ``siteName`` 时在
``GET /api/geo-monitoring/projects/{project_id}/source-analysis`` 的
``sites.items`` 中被拆成多条统计：

- ``canonical_site_name``：规范站点展示名。为空表示尚未归一化，读取侧回退原始
  ``geo_observation_citation.site_name``，再回退规范化 domain。
- ``canonical_site_name_source``：规范名来源，``provider`` 表示分析流程按同域名
  ``site_name`` 样本自动归一化，``manual`` 表示人工配置；自动归一化永不覆盖
  ``manual``。
- ``canonical_site_name_updated_at``：最近一次写入规范名的时间。

设计约束：

- ``ck_geo_domain_source_type_canonical_site_name`` 要求两个业务列同时为
  ``NULL`` 或同时有值（且来源为 ``manual`` / ``provider``）：人工配置必须显式
  写 ``manual``，漏写来源时会直接报错，而不是在下次分析时被静默覆盖。
- 只新增可空列，不 backfill 历史数据。既有行保持 ``NULL``，读取路径按回退链继续
  工作，升级期间不需要停写分析任务，也不需要重算历史 Run。
- ``geo_observation_citation.site_name`` 保持 provider 原始事实不变，规范名不回写
  引用事实表，仍可用于审计、回溯与将来重新归一化。
- 应用回滚到旧版本时新列被忽略，默认不 downgrade 数据库。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0063"
down_revision = "geo_monitoring_0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "geo_domain_source_type"
CANONICAL_SITE_NAME_CONSTRAINT = (
    "ck_geo_domain_source_type_canonical_site_name"
)
# 用 `IS NULL` 的成对比较而不是 OR 组合：后者在 NULL 参与时会算出 NULL，
# 而 SQL 的 CHECK 只在结果为 FALSE 时拒绝，NULL 会被静默放行（漏写来源即失效）。
CANONICAL_SITE_NAME_CONSISTENCY = (
    "(canonical_site_name IS NULL) = (canonical_site_name_source IS NULL) "
    "AND (canonical_site_name_source IS NULL "
    "OR canonical_site_name_source IN ('manual', 'provider'))"
)


def upgrade() -> None:
    op.add_column(
        TABLE_NAME,
        sa.Column("canonical_site_name", sa.String(length=255), nullable=True),
    )
    op.add_column(
        TABLE_NAME,
        sa.Column("canonical_site_name_source", sa.String(length=20), nullable=True),
    )
    op.add_column(
        TABLE_NAME,
        sa.Column(
            "canonical_site_name_updated_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        CANONICAL_SITE_NAME_CONSTRAINT,
        TABLE_NAME,
        CANONICAL_SITE_NAME_CONSISTENCY,
    )


def downgrade() -> None:
    op.drop_constraint(
        CANONICAL_SITE_NAME_CONSTRAINT, TABLE_NAME, type_="check"
    )
    op.drop_column(TABLE_NAME, "canonical_site_name_updated_at")
    op.drop_column(TABLE_NAME, "canonical_site_name_source")
    op.drop_column(TABLE_NAME, "canonical_site_name")

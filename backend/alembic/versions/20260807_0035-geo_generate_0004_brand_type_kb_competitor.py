"""geo_generate: allow geo_brand.brand_type kb_competitor.

Revision ID: geo_generate_0004
Revises: geo_generate_0003
Create Date: 2026-08-07

只改约束、不改数据：
- ck_geo_brand_type 增加 brand_type='kb_competitor'
"""

from collections.abc import Sequence

from alembic import op

revision = "geo_generate_0004"
down_revision = "geo_generate_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_geo_brand_type", "geo_brand", type_="check")
    op.create_check_constraint(
        "ck_geo_brand_type",
        "geo_brand",
        "brand_type IN ('target', 'competitor', 'candidate', 'kb_competitor')",
    )


def downgrade() -> None:
    # 若库中存在 brand_type='kb_competitor' 的行，PostgreSQL 重建旧 CHECK 会失败。
    # 需先清理或改类型后再执行 downgrade（不静默改数据）。
    op.drop_constraint("ck_geo_brand_type", "geo_brand", type_="check")
    op.create_check_constraint(
        "ck_geo_brand_type",
        "geo_brand",
        "brand_type IN ('target', 'competitor', 'candidate')",
    )
